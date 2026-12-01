"""Free-text damage statements -> per-part statuses (spec 6.1; review B1/B2). Owner: A (normalize).

Used by :func:`kelepir.normalize.listing.normalize_listing` (listing title/description, body
panels only: the keyword engine keeps hood, roof and structure with its context analysis) and by
:func:`kelepir.ai.facts.facts_from_note` (user/seller notes, every part).

Grammar (matching on folded text; spans point into the original text):

- Sentences end at ``.``/``!``/``?``/``;`` or a contrast word (ama/fakat/ancak/lakin). Inside a
  sentence, items are separated by ``,``, a newline, ``:`` or parentheses.
- An item names parts ('sol ön kapı', 'sağ arka çamurluğu', 'sol kapılar', 'ön çamurluklar',
  'kapılar ve çamurluklar', 'bagaj kapağı') and/or a status ('boyalı', 'lokal boya', 'değişen',
  'macunlu', 'orijinal', 'boyasız göçük düzeltme' ...). Positive statuses win over 'orijinal'
  in one item ('değişti (orijinal parça)' = replaced).
- Negation right after a status word ('boyalı değil', 'değişen yok', 'boya ve değişen yok',
  '-sız/-memiş') turns paint into original and drops other statuses ('değişen yok' says nothing
  about paint). 'orijinal değil' means some paint work at least.
- A part-only item takes the status of the next item of the same line ('kaput, tavan orijinal';
  'sol ön çamurluk, sol kapılar değişen'); an item with other words ('sol arka kapıya hafif
  çarpma, lokal boyandı') carries only a work status, never 'orijinal'.
- A status-only header followed by ``:``, ``(`` or a line break ('Boyalı parçalar: ...',
  '2 parça boyalı (sağ ön kapı, bagaj)', a line 'Değişen' in a pasted diagram list) gives its
  status to the part-only items after it, until the sentence ends or another item interrupts.
- Ambiguous names ('sağ çamurluk', 'arka kapı', 'kapı') resolve to nothing (never guessed).
- Questions, conditions ('değişmişse', 'varsa'), hedges ('olabilir', 'gibi') and generic
  statements about other cars ('... araçlara dikkat') produce nothing.

Damage sections (round 5, listing 826): a marketplace damage section copied with the page ('Boya,
Değişen ve Ekspertiz Bilgisi') carries the diagram legend ('Orijinal Lokal Boyalı Boyalı
Değişen'), the diagram's marker letters (B / LB / D) and explicit lists ('Boyalı Parçalar' + part
lines). The legend's last word acted as a list header for the next part line (a fender 'değişen'
while the seller wrote 'SADECE SAĞ ÖN ÇAMURLUK BOYALI'). Such a section is read strictly by
:func:`damage_section_mentions` and hidden from the free-text grammar above: only an explicit
'<durum> Parçalar' list, a 'Parça: Durum' line and a part with its marker letter on the same line
say something; a legend, a lone marker letter, a lone status word and a lone part name say nothing.
"""

from __future__ import annotations

import re
from collections.abc import Collection, Iterable, Sequence
from dataclasses import dataclass, field
from functools import lru_cache

from kelepir.core.enums import FactSource, Part, PartStatus
from kelepir.core.models import Fact
from kelepir.normalize.kwconfig import ContextExtras, WordSet
from kelepir.normalize.text import MappedText, fold, fold_mapped

# Body panels read from listing text (hood/roof/structure stay with the keyword engine, which has
# the full context analysis for those R-level parts).
LISTING_TEXT_PARTS: frozenset[Part] = frozenset(
    {
        Part.TRUNK_LID,
        Part.FRONT_LEFT_FENDER,
        Part.FRONT_RIGHT_FENDER,
        Part.REAR_LEFT_FENDER,
        Part.REAR_RIGHT_FENDER,
        Part.FRONT_LEFT_DOOR,
        Part.FRONT_RIGHT_DOOR,
        Part.REAR_LEFT_DOOR,
        Part.REAR_RIGHT_DOOR,
        Part.FRONT_BUMPER,
        Part.REAR_BUMPER,
        Part.HEADLIGHT_LEFT,
        Part.HEADLIGHT_RIGHT,
    }
)

# --------------------------------------------------------------------------- patterns

_S = r"[\s\-/]+"  # separator between the words of a part name
_SIDES = {"sol": "left", "sag": "right"}
_FRONT_REAR = {"on": "front", "arka": "rear"}
# Words after a part noun that name an accessory, not the panel ('kapı kolu değişti').
_ACCESSORY = (
    r"(?!" + _S + r"(?:kol\w*|cam\w*|fitil\w*|dosem\w*|ayna\w*|kilit\w*|kilid\w*|mentese\w*|conta\w*"
    r"|tutamag\w*|davlumbaz\w*|braket\w*|bakalit\w*|sinyal\w*|izgara\w*|logo\w*|amortisor\w*|lamba\w*"
    r"|ampul\w*|spoiler\w*|bandi\w*|cita\w*|kaplama\w*)\b)"
)


def _both(prefix: str) -> tuple[Part, ...]:
    return (Part(f"{prefix}_left"), Part(f"{prefix}_right"))


def _part_patterns() -> list[tuple[re.Pattern[str], tuple[Part, ...]]]:
    """(pattern, parts) most specific first; an empty tuple marks an ambiguous name.

    Suffix runs are possessive (``\\w*+``) so the accessory lookahead cannot be dodged by
    backtracking ('kapısı kolu' must not match as 'kapıs').
    """
    pairs: list[tuple[str, tuple[Part, ...]]] = []
    fenders = r"camurlu\w*+"
    doors = r"kapi\w*+"
    for side_tr, side in _SIDES.items():
        for fr_tr, fr in _FRONT_REAR.items():
            for a, b in ((side_tr, fr_tr), (fr_tr, side_tr)):
                pairs.append((rf"\b{a}{_S}{b}{_S}{fenders}{_ACCESSORY}", (Part(f"{fr}_{side}_fender"),)))
                pairs.append((rf"\b{a}{_S}{b}{_S}{doors}{_ACCESSORY}", (Part(f"{fr}_{side}_door"),)))
                pairs.append((rf"\b{a}{_S}{b}{_S}sasi\w*", (Part(f"chassis_{fr}_{side}"),)))
                if fr == "front":
                    pairs.append((rf"\b{a}{_S}{b}{_S}far(?:i|lar\w*+)?\b{_ACCESSORY}", (Part(f"headlight_{side}"),)))
        # 'sol kapılar' / 'sağ çamurluklar' = both of that side
        pairs.append((rf"\b{side_tr}{_S}kapilar\w*+{_ACCESSORY}",
                      (Part(f"front_{side}_door"), Part(f"rear_{side}_door"))))
        pairs.append((rf"\b{side_tr}{_S}camurluklar\w*+{_ACCESSORY}",
                      (Part(f"front_{side}_fender"), Part(f"rear_{side}_fender"))))
        for letter in ("a", "b", "c", "d"):
            pairs.append((rf"\b{side_tr}{_S}{letter}{_S}direk\w*", (Part(f"{letter}_pillar_{side}"),)))
        pairs.append((rf"\b{side_tr}{_S}orta{_S}direk\w*", (Part(f"b_pillar_{side}"),)))
        pairs.append((rf"\b{side_tr}{_S}podye\w*", (Part(f"podye_{side}"),)))
        pairs.append((rf"\b{side_tr}{_S}marspiyel\w*", (Part(f"sill_{side}"),)))
        pairs.append((rf"\b{side_tr}{_S}tavan{_S}ray\w*", (Part(f"roof_rail_{side}"),)))
        pairs.append((rf"\b{side_tr}{_S}far(?:i|lar\w*+)?\b{_ACCESSORY}", (Part(f"headlight_{side}"),)))
        # 'sağ çamurluk' / 'sol kapı' without front/rear: ambiguous
        pairs.append((rf"\b{side_tr}{_S}(?:{fenders}|{doors})", ()))
    for fr_tr, fr in _FRONT_REAR.items():
        pairs.append((rf"\b{fr_tr}{_S}kapilar\w*+{_ACCESSORY}", (Part(f"{fr}_left_door"), Part(f"{fr}_right_door"))))
        pairs.append((rf"\b{fr_tr}{_S}camurluklar\w*+{_ACCESSORY}",
                      (Part(f"{fr}_left_fender"), Part(f"{fr}_right_fender"))))
    pairs += [
        (r"\b(?:bagaj|stepne)" + _S + r"havuz\w*", (Part.TRUNK_FLOOR,)),
        (r"\bbagaj" + _S + r"(?:kapag\w*+|kaput\w*+)" + _ACCESSORY + r"|\barka" + _S + r"kaput\w*+", (Part.TRUNK_LID,)),
        (r"\bbagaj(?:i|in)?\b" + _ACCESSORY, (Part.TRUNK_LID,)),
        (r"\b(?:motor|on)" + _S + r"kaput\w*+" + _ACCESSORY + r"|\bkaput\w*+" + _ACCESSORY, (Part.HOOD,)),
        (r"\b(?:cam|panoramik|acilir)" + _S + r"tavan\w*|\bsunroof\w*", (Part.GLASS_ROOF,)),
        (r"\btavan" + _S + r"ray\w*", _both("roof_rail")),
        (r"\btavan\w*", (Part.ROOF,)),
        (r"\bon" + _S + r"tampon\w*", (Part.FRONT_BUMPER,)),
        (r"\barka" + _S + r"tampon\w*", (Part.REAR_BUMPER,)),
        (r"\btamponlar\w*", (Part.FRONT_BUMPER, Part.REAR_BUMPER)),
        (r"\bon" + _S + r"panel\w*", (Part.FRONT_PANEL,)),
        (r"\barka" + _S + r"panel\w*", (Part.REAR_PANEL,)),
        (r"\bon" + _S + r"gogus\w*|\btorpido" + _S + r"sac\w*", (Part.FRONT_BULKHEAD,)),
        (r"\btaban\w*", (Part.FLOOR,)),
        (r"\borta" + _S + r"direk\w*", _both("b_pillar")),
        (r"\ba" + _S + r"direk\w*", _both("a_pillar")),
        (r"\bb" + _S + r"direk\w*", _both("b_pillar")),
        (r"\bc" + _S + r"direk\w*", _both("c_pillar")),
        (r"\bd" + _S + r"direk\w*", _both("d_pillar")),
        (r"\bdirek\w*", (*_both("a_pillar"), *_both("b_pillar"), *_both("c_pillar"))),
        (r"\bpodye\w*", _both("podye")),
        (r"\bmarspiyel\w*", _both("sill")),
        (r"\bsasi(?!\s*(?:no\b|numara))\w*", (Part.CHASSIS_FRONT_LEFT, Part.CHASSIS_FRONT_RIGHT,
                                              Part.CHASSIS_REAR_LEFT, Part.CHASSIS_REAR_RIGHT)),
        (r"\bkapilar\w*+" + _ACCESSORY, (Part.FRONT_LEFT_DOOR, Part.FRONT_RIGHT_DOOR, Part.REAR_LEFT_DOOR,
                                         Part.REAR_RIGHT_DOOR)),
        (r"\bcamurluklar\w*+" + _ACCESSORY, (Part.FRONT_LEFT_FENDER, Part.FRONT_RIGHT_FENDER,
                                             Part.REAR_LEFT_FENDER, Part.REAR_RIGHT_FENDER)),
        # singular without side: ambiguous (never guessed)
        (r"\b(?:on|arka)" + _S + r"(?:camurlu\w*|kapi\w*)", ()),
        (r"\b(?:camurlu\w*|kapi(?:si|yi|ya|da|daki|lari)?\b)", ()),
    ]
    return [(re.compile(p), parts) for p, parts in pairs]


_PART_PATTERNS = _part_patterns()

_STATUS_PATTERNS: list[tuple[re.Pattern[str], PartStatus]] = [
    (re.compile(r"\bbelirtilmemis\w*|\bbilinmiyor\w*"), PartStatus.UNKNOWN),
    (re.compile(r"boyasiz\s+gocuk(?:\s+duzelt\w*)?|gocuk\s+duzelt\w*|\bpdr\b|kuru\s+cekic\w*"), PartStatus.PDR),
    (re.compile(r"sokulup\s+takil\w*|\bsok\s*tak\w*|sokulmus\w*"), PartStatus.REMOVED_REFITTED),
    (re.compile(r"lokal\s+boya\w*|\blokal\w*|\brotus\w*"), PartStatus.LOCAL_PAINTED),
    (re.compile(r"\bmacun\w*"), PartStatus.PUTTY),
    (re.compile(r"\bkaynak\w*|\bislemli\w*|\bkesme\w*|cekme\s+yapil\w*"), PartStatus.WELDED),
    (re.compile(r"\bdegis(?:en|mis|ti|tiril|ik)\w*|\byenilen(?:di|mis)\w*"), PartStatus.REPLACED),
    (re.compile(r"\bduzeltme\w*|\bduzeltil\w*"), PartStatus.STRAIGHTENED),
    (re.compile(r"\bboyali\w*|\bboyanmis\w*|\bboyand\w*|\bboya\b|\bboyasi\b"), PartStatus.PAINTED),
    (re.compile(r"\bor(?:i?ji|i?gi)nal\w*|\bboyasiz\w*|\btemiz\w*|\bislemsiz\w*|\bhatasiz\w*|\bdokunulmamis\w*"
                r"|\bhasarsiz\w*|\bboyanmamis\w*"), PartStatus.ORIGINAL),
]
TOKEN_RE = re.compile(r"[a-z0-9]+")
NEG_TOKEN_RE = re.compile(
    r"^(?:degil\w*|yok\w*|olma\w*|bulunm\w*|hayir|hayirdir|temiz\w*"
    r"|\w+(?:mamis|memis|madi|medi|maz|mez|miyor|muyor|mayan|meyen)\w*)$"
)
NEG_SUFFIX_RE = re.compile(r"(?:siz|suz|mamis|memis|madi|medi)\w*$")
# Words after which a negation window stops (another subject starts).
STOP_TOKENS = frozenset(
    {"lpg", "otogaz", "tramer", "tramersiz", "km", "kmsi", "agir", "pert", "taksi", "kiralik", "filo",
     "vekalet", "vekaletle", "airbag", "sel", "selden", "yangin", "komple", "ama", "fakat", "ancak"}
)
CONNECTORS = frozenset({"ve", "veya", "ya", "da", "de", "ile", "hem", "ne"})
# Noun forms after which a list negation applies to every item: "boya değişen yok".
_NOUN_STATUS_WORDS = frozenset({"boya", "boyasi", "lokal", "macun", "kaynak", "degisen", "duzeltme", "rotus"})
_CLEAN_PHRASE = re.compile(r"\bislem\s+(?:yok|bulunm)\w*|\bhasar\s+(?:yok|bulunm)\w*")
_SENTENCE_RE = re.compile(r"[.!?;]+(?!\d)|\b(?:ama|fakat|ancak|lakin)\b")
_ITEM_SEP_RE = re.compile(r"[,\n:()\[\]]")
_HEADER_SEPS = frozenset({":", "(", "\n", "["})
# Words that do not make an item "say something else": counts, light verbs and adverbs
# ('2 parça boyalı', 'lokal boyandı', 'boyasız göçük düzeltme ile alındı').
_COUNT_WORDS = frozenset(
    {"parca", "parcasi", "parcalar", "parcalari", "parcada", "adet", "tane", "tek", "bir", "iki", "uc", "dort", "bes",
     "alti", "yedi", "sekiz", "dokuz", "on", "olan", "var", "vardir", "mevcut", "mevcuttur", "bulunmakta",
     "bulunmaktadir", "yapildi", "yapilmis", "yapilmistir", "durumda", "durumdadir", "ve", "ile", "de", "da",
     "listesi", "bilgisi", "alindi", "alinmis", "alinmistir", "giderildi", "giderilmis", "edildi", "edilmis",
     "edilmistir", "oldu", "olmus", "olmustur", "sadece", "yalnizca", "yalniz", "hafif", "ufak", "kucuk", "biraz",
     "az", "cok", "hepsi", "tamami", "tum", "butun", "diger", "dir", "dur", "tir", "tur", "orijinal", "orjinal",
     "original", "yedek"}
)
# 'orijinal parça' / 'orijinal yedek parça' (singular) is about an OEM part, not an untouched
# panel; 'Orijinal parçalar: ...' (plural) is a list header and keeps its meaning.
_OEM_AFTER_ORIGINAL = re.compile(r"^\W*(?:yedek\W+)?parca(?!lar)\w*")
_COND_EXTRA = re.compile(r"^.+(?:ys[ae]|ise|isa)$")


@dataclass(frozen=True)
class PartMention:
    """One part status read from free text, with the original span it came from."""

    part: Part
    status: PartStatus
    evidence: str
    start: int
    end: int


@dataclass
class _Item:
    start: int  # folded-text offsets
    end: int
    sep_after: str
    text: str
    parts: list[Part] = field(default_factory=list)
    ambiguous: bool = False
    status: PartStatus | None = None
    extra_words: bool = False
    guarded: bool = False


@dataclass(frozen=True)
class _Guards:
    questions: WordSet
    conditional_words: WordSet
    conditional_patterns: tuple[re.Pattern[str], ...]
    hedges: WordSet
    generic_words: WordSet
    generic_patterns: tuple[re.Pattern[str], ...]


def _build_guards(extras: ContextExtras) -> _Guards:
    return _Guards(
        questions=WordSet.of(extras.question_particles),
        conditional_words=WordSet.of(extras.conditional_words),
        conditional_patterns=(*(re.compile(p) for p in extras.conditional_patterns), _COND_EXTRA),
        hedges=WordSet.of(extras.hedges),
        generic_words=WordSet.of(extras.generic_words),
        generic_patterns=tuple(re.compile(p) for p in extras.generic_patterns),
    )


@lru_cache(maxsize=1)
def _default_guards() -> _Guards:
    return _build_guards(ContextExtras())


# Guards per configured ContextExtras object (keyed by identity; the engine keeps its object).
_GUARD_CACHE: dict[int, tuple[ContextExtras, _Guards]] = {}


def _guards(extras: ContextExtras | None) -> _Guards:
    if extras is None:
        return _default_guards()
    cached = _GUARD_CACHE.get(id(extras))
    if cached is None or cached[0] is not extras:
        if len(_GUARD_CACHE) > 16:
            _GUARD_CACHE.clear()
        cached = (extras, _build_guards(extras))
        _GUARD_CACHE[id(extras)] = cached
    return cached[1]


# --------------------------------------------------------------------------- mentions


def find_parts(clause: str) -> tuple[list[Part], bool, str]:
    """Parts named in a folded clause, whether an ambiguous name occurred, and the clause with
    the part names blanked out."""
    found: list[Part] = []
    ambiguous = False
    rest = clause
    for pattern, parts in _PART_PATTERNS:
        if not pattern.search(rest):
            continue
        if not parts:
            ambiguous = True
        for part in parts:
            if part not in found:
                found.append(part)
        rest = pattern.sub(lambda m: " " * len(m.group(0)), rest)
    return found, ambiguous, rest


def negated_after(text: str, end: int, *, window: int = 3) -> bool:
    """A negation token among the next ``window`` tokens (stopping at another keyword)."""
    for count, token in enumerate(TOKEN_RE.findall(text[end:])):
        if count >= window or token in STOP_TOKENS:
            return False
        if NEG_TOKEN_RE.match(token):
            return True
    return False


def status_mentions(rest: str) -> list[list[object]]:
    """Status mentions as [status, start, end, negated, word], in text order.

    A mention's negation window ends at the next mention ("kaput boyalı değişen yok": only
    'değişen' is negated). A negated noun-form item negates the noun items listed before it
    ("boya ve değişen yok", "boya değişen yok").
    """
    taken: list[tuple[int, int]] = []
    raw: list[tuple[PartStatus, int, int, str]] = []
    for pattern, status in _STATUS_PATTERNS:
        for match in pattern.finditer(rest):
            start, end = match.span()
            if any(start < e and end > s for s, e in taken):
                continue
            taken.append((start, end))
            if status is PartStatus.ORIGINAL and _OEM_AFTER_ORIGINAL.match(rest[end:]):
                continue  # 'değişti (orijinal parça)': an OEM part, not an original panel
            raw.append((status, start, end, match.group(0)))
    raw.sort(key=lambda m: m[1])
    found: list[list[object]] = []
    for idx, (status, start, end, word) in enumerate(raw):
        limit = raw[idx + 1][1] if idx + 1 < len(raw) else len(rest)
        negated = negated_after(rest[:limit], end, window=2)
        if status is not PartStatus.ORIGINAL and NEG_SUFFIX_RE.search(word):
            negated = True  # 'değişensiz', 'macunsuz', 'değişmemiş'
        found.append([status, start, end, negated, word])
    for idx in range(len(found) - 2, -1, -1):
        between = TOKEN_RE.findall(rest[int(found[idx][2]) : int(found[idx + 1][1])])  # type: ignore[call-overload]
        if found[idx + 1][3] and found[idx][4] in _NOUN_STATUS_WORDS and all(t in CONNECTORS for t in between):
            found[idx][3] = True
    return found


def status_from_mentions(rest: str) -> PartStatus | None:
    """The status a clause states (``UNKNOWN`` for 'belirtilmemiş'), or ``None``."""
    mentions = status_mentions(rest)
    if any(m[0] is PartStatus.UNKNOWN and not m[3] for m in mentions) and not any(
        m[0] not in (PartStatus.UNKNOWN,) and not m[3] for m in mentions
    ):
        return PartStatus.UNKNOWN
    positives = [m[0] for m in mentions if not m[3] and m[0] not in (PartStatus.ORIGINAL, PartStatus.UNKNOWN)]
    if positives:
        return max(positives, key=lambda s: s.rank or 0)  # type: ignore[union-attr,return-value]
    if any(m[0] is PartStatus.ORIGINAL and not m[3] for m in mentions):
        return PartStatus.ORIGINAL
    if any(m[0] is PartStatus.ORIGINAL and m[3] for m in mentions):
        return PartStatus.PAINTED  # 'orijinal değil' -> some paint work at least
    negated = {m[0] for m in mentions if m[3]}
    if negated & {PartStatus.PAINTED, PartStatus.LOCAL_PAINTED}:
        return PartStatus.ORIGINAL  # 'boya yok', 'boyalı değil' (and 'boya ve değişen yok')
    if _CLEAN_PHRASE.search(rest):
        return PartStatus.ORIGINAL
    return None


def _is_guarded(tokens: Iterable[str], guards: _Guards) -> bool:
    for token in tokens:
        if token in guards.questions or token in guards.hedges or token in guards.conditional_words:
            return True
        if token in guards.generic_words or any(p.match(token) for p in guards.generic_patterns):
            return True
        if any(p.match(token) for p in guards.conditional_patterns):
            return True
    return False


# --------------------------------------------------------------------------- items


def _split_items(mapped: MappedText) -> list[list[_Item]]:
    """Sentences -> items (folded offsets), each with the separator that follows it."""
    text = mapped.text
    sentences: list[list[_Item]] = []
    pos = 0
    bounds = [(m.start(), m.end()) for m in _SENTENCE_RE.finditer(text)] + [(len(text), len(text))]
    for s_start, s_end in bounds:
        segment_start, segment_end = pos, s_start
        pos = s_end
        if segment_end <= segment_start:
            continue
        items: list[_Item] = []
        cursor = segment_start
        question = "?" in text[s_start:s_end]
        for sep in _ITEM_SEP_RE.finditer(text, segment_start, segment_end):
            items.append(_Item(start=cursor, end=sep.start(), sep_after=sep.group(0), text=text[cursor : sep.start()]))
            cursor = sep.end()
        items.append(_Item(start=cursor, end=segment_end, sep_after=".", text=text[cursor:segment_end]))
        items = [i for i in items if i.text.strip()]
        if question:
            for item in items:
                item.guarded = True
        if items:
            sentences.append(items)
    return sentences


def _analyse(item: _Item, guards: _Guards) -> None:
    parts, ambiguous, rest = find_parts(item.text)
    item.parts = parts
    item.ambiguous = ambiguous
    item.status = status_from_mentions(rest)
    tokens = TOKEN_RE.findall(item.text)
    if _is_guarded(tokens, guards):
        item.guarded = True
    leftover = TOKEN_RE.findall(rest)
    status_words = {w for m in status_mentions(rest) for w in TOKEN_RE.findall(str(m[4]))}
    item.extra_words = any(
        t not in status_words and t not in _COUNT_WORDS and t not in CONNECTORS and not t.isdigit()
        and not NEG_TOKEN_RE.match(t)
        for t in leftover
    )


def _span_text(mapped: MappedText, start: int, end: int) -> tuple[int, int, str]:
    o_start, o_end = mapped.span(start, end)
    return o_start, o_end, " ".join(mapped.original[o_start:o_end].split())[:200]


# --------------------------------------------------------------------------- damage sections

# '<durum> Parçalar' list headers of a marketplace damage section ('Lokal Boyalı Parçalar', 'Boyalı
# Parçalar', 'Değişen Parçalar'), with the parts on the following lines or after ':' on the same
# line. 'Orijinal parça' (singular) is an OEM part, so only the plural opens an 'original' list.
_SECTION_HEADER_RE = re.compile(
    r"^(?P<status>lokal\s+boyali|lokal\s+boyanan|boyali|boyanan|degisen|degistirilen|degismis|macunlu"
    r"|sokulup\s+takilan|belirtilmemis|belirtilmeyen|orijinal(?=\s+parcalar)|orjinal(?=\s+parcalar))"
    r"\s+parca(?:lari|lar)?(?![a-z0-9])(?P<rest>.*)$"
)
_SECTION_STATUSES: dict[str, PartStatus] = {
    "lokal boyali": PartStatus.LOCAL_PAINTED,
    "lokal boyanan": PartStatus.LOCAL_PAINTED,
    "boyali": PartStatus.PAINTED,
    "boyanan": PartStatus.PAINTED,
    "degisen": PartStatus.REPLACED,
    "degistirilen": PartStatus.REPLACED,
    "degismis": PartStatus.REPLACED,
    "macunlu": PartStatus.PUTTY,
    "sokulup takilan": PartStatus.REMOVED_REFITTED,
    "belirtilmemis": PartStatus.UNKNOWN,
    "belirtilmeyen": PartStatus.UNKNOWN,
    "orijinal": PartStatus.ORIGINAL,
    "orjinal": PartStatus.ORIGINAL,
}
# The diagram's marker letters (sahibinden: B = boyalı, LB/L = lokal boyalı, D = değişen); they
# count only next to a part name on the same line, never on a line of their own.
_MARKERS: dict[str, PartStatus] = {
    "B": PartStatus.PAINTED, "LB": PartStatus.LOCAL_PAINTED, "L": PartStatus.LOCAL_PAINTED,
    "D": PartStatus.REPLACED,
}
# Words of the diagram legend ('Orijinal Lokal Boyalı Boyalı Değişen').
_LEGEND_TOKENS = frozenset({"orijinal", "orjinal", "original", "lokal", "boyali", "degisen", "degismis",
                            "belirtilmemis", "boyasiz", "ve"})
# A section title ('Boya, Değişen ve Ekspertiz Bilgisi', 'Boya-Değişen', 'Hasar Bilgisi').
_TITLE_TOKENS = frozenset({"boya", "degisen", "ve", "ekspertiz", "bilgisi", "bilgileri", "hasar", "durumu",
                           "parca", "parcalar", "sema", "semasi", "kaporta"})
# An empty list ('Değişen Parçalar: Yok', '-').
_EMPTY_TOKENS = frozenset({"yok", "yoktur", "bulunmamaktadir", "bulunmuyor", "hayir", "belirtilmemis", "none"})
_LIST_SPLIT_RE = re.compile(r"[,;]|\bve\b|\bile\b")


@dataclass
class _SectionLine:
    start: int  # original offsets (end excludes the line break)
    end: int
    raw: str
    folded: str


def _text_lines(text: str) -> list[_SectionLine]:
    out: list[_SectionLine] = []
    pos = 0
    for raw in text.split("\n"):
        out.append(_SectionLine(start=pos, end=pos + len(raw), raw=raw, folded=fold(raw).strip()))
        pos += len(raw) + 1
    return out


def _part_list(folded: str) -> list[Part] | None:
    """The parts of a line made only of part names ('sağ ön çamurluk, arka tampon ve bagaj
    kapağı'); None when the line says anything else or names an ambiguous part."""
    items = [i for i in _LIST_SPLIT_RE.split(folded) if i.strip(" .:-")]
    if not items:
        return None
    found: list[Part] = []
    for item in items:
        parts, ambiguous, rest = find_parts(item)
        if ambiguous or not parts or TOKEN_RE.findall(rest):
            return None
        found.extend(p for p in parts if p not in found)
    return found


def _status_only(folded: str) -> PartStatus | None:
    """The one status of a line made only of status words ('Değişen', 'Lokal Boyalı')."""
    if not folded or find_parts(folded)[0]:
        return None
    mentions = status_mentions(folded)
    words = {w for m in mentions for w in TOKEN_RE.findall(str(m[4]))}
    if not mentions or any(t not in words and t not in CONNECTORS for t in TOKEN_RE.findall(folded)):
        return None
    statuses = {m[0] for m in mentions if not m[3]}
    return next(iter(statuses)) if len(statuses) == 1 else None


def _is_legend(folded: str) -> bool:
    """'Orijinal Lokal Boyalı Boyalı Değişen': legend words only, naming at least two statuses (a
    line of status words with two statuses heads no list: which one would its parts have?)."""
    tokens = TOKEN_RE.findall(folded)
    if not tokens or any(t not in _LEGEND_TOKENS for t in tokens):
        return False
    return len({m[0] for m in status_mentions(folded)}) >= 2


def _is_title(folded: str) -> bool:
    tokens = TOKEN_RE.findall(folded)
    return bool(tokens) and all(t in _TITLE_TOKENS for t in tokens) and ("boya" in tokens or "degisen" in tokens) \
        and len(tokens) >= 2


def _is_marker(raw: str) -> bool:
    return raw.strip(" \t:-()") in _MARKERS


def _is_empty_list(folded: str) -> bool:
    """'Yok', '-', 'Bulunmamaktadır': an empty list."""
    tokens = TOKEN_RE.findall(folded)
    if not tokens:
        return bool(folded.strip()) and not folded.strip(" .:-")
    return all(t in _EMPTY_TOKENS for t in tokens)


def _pair(line: _SectionLine) -> tuple[list[Part], PartStatus, str] | None:
    """A part with its status on one line: 'Sağ Ön Çamurluk: Boyalı', 'Motor Kaputu Orijinal',
    'Sağ Ön Çamurluk B' (marker letter). None for anything else."""
    folded = line.folded
    parts, ambiguous, rest = find_parts(folded)
    if not parts or ambiguous:
        return None
    if TOKEN_RE.findall(rest):
        status = _status_only(rest.strip(" \t:-()"))
        if status is not None and status is not PartStatus.UNKNOWN:
            return parts, status, line.raw.strip()
    tokens = line.raw.split()
    for marker, rest_raw in ((tokens[-1], tokens[:-1]), (tokens[0], tokens[1:])) if len(tokens) > 1 else ():
        marker = marker.strip(" \t:-()")
        if marker in _MARKERS:
            named = _part_list(fold(" ".join(rest_raw)).strip(" :-"))
            if named:
                return named, _MARKERS[marker], line.raw.strip()
    return None


@dataclass
class _Sections:
    mentions: list[tuple[list[Part], PartStatus, str, int, int]] = field(default_factory=list)
    masked: list[tuple[int, int]] = field(default_factory=list)  # original line spans hidden from free text


def _read_sections(text: str) -> _Sections:
    """Strict reading of the damage sections of ``text`` (see the module docstring)."""
    out = _Sections()
    lines = _text_lines(text)
    in_section = False
    open_list: tuple[PartStatus, str] | None = None  # (status, header text) of an open '… Parçalar' list
    legend_run: list[int] = []  # consecutive single-status lines (a legend written one word per line)
    for index, line in enumerate(lines):
        folded = line.folded
        if not folded:
            continue
        header = _SECTION_HEADER_RE.match(folded)
        if header is not None:
            rest = header.group("rest").strip(" \t:-")
            if rest and not _part_list(rest) and not _is_empty_list(rest):
                header = None  # prose that starts like a list header: the free-text grammar reads it
        if _is_legend(folded) or _is_title(folded) or _is_marker(line.raw) or header is not None:
            in_section = True
        elif _status_only(folded) is not None and not in_section:
            legend_run.append(index)
            run = [lines[i] for i in legend_run]
            if len(run) >= 3 and any(_status_only(r.folded) is PartStatus.ORIGINAL for r in run):
                in_section = True
                out.masked.extend((r.start, r.end) for r in run)
            continue
        if not in_section:
            legend_run = []
            continue
        legend_run = []
        if header is not None:
            status = _SECTION_STATUSES[" ".join(header.group("status").split())]
            rest = header.group("rest").strip(" \t:-")
            open_list = (status, line.raw.strip().split(":")[0].strip())
            out.masked.append((line.start, line.end))
            if rest:
                named = _part_list(rest)
                if named:
                    out.mentions.append((named, status, line.raw.strip(), line.start, line.end))
                elif _is_empty_list(rest):
                    open_list = None
            continue
        if _is_legend(folded) or _is_title(folded) or _is_marker(line.raw) or _is_empty_list(folded):
            out.masked.append((line.start, line.end))
            open_list = None
            continue
        named = _part_list(folded)
        if named is not None:
            out.masked.append((line.start, line.end))
            if open_list is not None:  # an item of the open list
                evidence = f"{open_list[1]}: {line.raw.strip()}"
                out.mentions.append((named, open_list[0], evidence, line.start, line.end))
            # a part name alone outside a list says nothing (a diagram label, a table cell)
            continue
        pair = _pair(line)
        if pair is not None:
            out.masked.append((line.start, line.end))
            out.mentions.append((pair[0], pair[1], pair[2], line.start, line.end))
            open_list = None
            continue
        if _status_only(folded) is not None:  # a status word alone ('Değişen'): no header here
            out.masked.append((line.start, line.end))
            open_list = None
            continue
        in_section = False  # prose: the section ended
        open_list = None
    return out


def _masked_text(text: str, spans: Sequence[tuple[int, int]]) -> str:
    """``text`` with the given line spans blanked out; each starts with '.' so nothing carries
    across them (same length: evidence offsets of the rest stay valid)."""
    if not spans:
        return text
    chars = list(text)
    for start, end in spans:
        for i in range(start, end):
            chars[i] = " "
        if end > start:
            chars[start] = "."
    return "".join(chars)


def damage_section_mentions(text: str | None, *, parts: Collection[Part] | None = None) -> list[PartMention]:
    """Part statuses of the damage sections of ``text`` read strictly (module docstring): one
    mention per part and status. ``UNKNOWN`` lists ('Belirtilmemiş Parçalar') are never returned."""
    if not text or not text.strip():
        return []
    wanted = frozenset(parts) if parts is not None else None
    out: list[PartMention] = []
    seen: set[tuple[Part, PartStatus]] = set()
    for named, status, evidence, start, end in _read_sections(text).mentions:
        if status is PartStatus.UNKNOWN:
            continue
        for part in named:
            if (wanted is not None and part not in wanted) or (part, status) in seen:
                continue
            seen.add((part, status))
            out.append(PartMention(part=part, status=status, evidence=" ".join(evidence.split())[:200],
                                   start=start, end=end))
    return out


def parse_damage_text(
    text: str | None,
    *,
    parts: Collection[Part] | None = None,
    extras: ContextExtras | None = None,
    sections: bool = True,
) -> list[PartMention]:
    """Part statuses stated in free text (see the module docstring). ``parts`` limits the output.

    ``UNKNOWN`` ('belirtilmemiş') statuses are never returned (unknown is not a claim). Damage
    sections are read strictly and never by the free-text grammar; ``sections=False`` leaves their
    mentions out (a caller that reads them with :func:`damage_section_mentions` itself).
    """
    if not text or not text.strip():
        return []
    read = _read_sections(text)
    section_mentions = damage_section_mentions(text, parts=parts) if sections and read.mentions else []
    text = _masked_text(text, read.masked)
    mapped = fold_mapped(text)
    guards = _guards(extras)
    wanted = frozenset(parts) if parts is not None else None
    out: list[PartMention] = []

    def emit(targets: Iterable[Part], status: PartStatus, start: int, end: int) -> None:
        if status is PartStatus.UNKNOWN:
            return
        o_start, o_end, evidence = _span_text(mapped, start, end)
        for part in targets:
            if wanted is not None and part not in wanted:
                continue
            out.append(PartMention(part=part, status=status, evidence=evidence, start=o_start, end=o_end))

    for items in _split_items(mapped):
        for item in items:
            _analyse(item, guards)
        pending: list[tuple[_Item, Part]] = []
        header: tuple[_Item, PartStatus] | None = None
        for item in items:
            if item.guarded:
                pending, header = [], None
                continue
            if item.parts and item.status is not None:
                for p_item, part in pending:
                    if item.status is not PartStatus.ORIGINAL or not p_item.extra_words:
                        emit([part], item.status, p_item.start, item.end)
                pending = []
                emit(item.parts, item.status, item.start, item.end)
                header = None
            elif item.parts:  # part-only item
                if header is not None and not item.extra_words:
                    emit(item.parts, header[1], header[0].start, item.end)
                else:
                    header = None
                    pending.extend((item, p) for p in item.parts)
            elif item.ambiguous and item.status is None and not item.extra_words:
                pass  # 'sağ çamurluk' inside a list: resolves to nothing, keeps the list going
            elif item.status is not None and not item.ambiguous and not item.extra_words:  # status-only item
                if pending:
                    for p_item, part in pending:
                        if item.status is not PartStatus.ORIGINAL or not p_item.extra_words:
                            emit([part], item.status, p_item.start, item.end)
                    pending = []
                    header = None
                elif item.sep_after in _HEADER_SEPS:
                    header = (item, item.status)
                else:
                    header = None
            else:
                pending, header = [], None
            if item.sep_after == "\n":
                pending = []
    return [*section_mentions, *out]


def damage_facts_from_text(
    text: str | None,
    *,
    source: FactSource,
    parts: Collection[Part] | None = None,
    confidence: float = 1.0,
    extras: ContextExtras | None = None,
    evidence_prefix: str = "",
    sections: bool = True,
) -> list[Fact]:
    """:func:`parse_damage_text` as ``damage.<part>`` facts (one per part and status)."""
    return _facts(parse_damage_text(text, parts=parts, extras=extras, sections=sections), source=source,
                  confidence=confidence, evidence_prefix=evidence_prefix)


SECTION_EVIDENCE_PREFIX = "Sayfa hasar bölümü: "


def damage_section_facts(
    text: str | None,
    *,
    source: FactSource,
    parts: Collection[Part] | None = None,
    confidence: float = 1.0,
    evidence_prefix: str = SECTION_EVIDENCE_PREFIX,
) -> list[Fact]:
    """:func:`damage_section_mentions` as ``damage.<part>`` facts (one per part and status): the
    page's own lists, as certain as its paint diagram (every part, hood and roof included)."""
    return _facts(damage_section_mentions(text, parts=parts), source=source, confidence=confidence,
                  evidence_prefix=evidence_prefix)


def _facts(mentions: Iterable[PartMention], *, source: FactSource, confidence: float,
           evidence_prefix: str) -> list[Fact]:
    facts: list[Fact] = []
    seen: set[tuple[Part, PartStatus]] = set()
    for mention in mentions:
        key = (mention.part, mention.status)
        if key in seen:
            continue
        seen.add(key)
        facts.append(
            Fact.damage(mention.part, mention.status, source=source, confidence=confidence,
                        evidence=f"{evidence_prefix}{mention.evidence}")
        )
    return facts


__all__ = [
    "LISTING_TEXT_PARTS",
    "SECTION_EVIDENCE_PREFIX",
    "PartMention",
    "damage_facts_from_text",
    "damage_section_facts",
    "damage_section_mentions",
    "find_parts",
    "negated_after",
    "parse_damage_text",
    "status_from_mentions",
    "status_mentions",
]
