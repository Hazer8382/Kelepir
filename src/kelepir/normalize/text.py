"""Turkish text helpers for matching and parsing (spec 5.2, 1.4, 1.6). Owner: A (normalize).

Folding is for MATCHING ONLY; display text keeps its original form.

Design notes:
- :func:`fold` maps every character on its own (Turkish ``İ/I/ı -> i``, ``ş -> s`` ...), so
  :func:`fold_mapped` can keep, for every folded character, the span of the original character
  it came from. Fixes (``keywords.yaml: fixes``) are applied to the *folded* text and keep that
  mapping, so token offsets always point into the original text.
- Tokens are maximal runs of letters/digits. An apostrophe between letters is glued and dropped
  in the folded form (``LPG'li -> lpgli``); ``.``/``,`` between digits are kept (``1.235.000``,
  ``1,5 -> 1.5``). Hyphens, slashes, colons and spaces split tokens; the gap text between two
  tokens is available to matchers (phrase adjacency, negation windows).
"""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Sequence
from dataclasses import dataclass
from functools import lru_cache

from kelepir.config.schemas import TextFix

# --------------------------------------------------------------------------- folding

_TR_MAP: dict[str, str] = {
    "İ": "i",
    "I": "i",
    "ı": "i",
    "Ş": "s",
    "ş": "s",
    "Ğ": "g",
    "ğ": "g",
    "Ç": "c",
    "ç": "c",
    "Ö": "o",
    "ö": "o",
    "Ü": "u",
    "ü": "u",
    "Â": "a",
    "â": "a",
    "Î": "i",
    "î": "i",
    "Û": "u",
    "û": "u",
}
_APOSTROPHES = frozenset("'’‘`´ʼʹ′")
_DASHES = frozenset("‐‑‒–—―−")
_SPACES = frozenset("               　")


@lru_cache(maxsize=8192)
def _fold_char(ch: str) -> str:
    """Fold one character to at most one character ('' for a stray combining mark)."""
    mapped = _TR_MAP.get(ch)
    if mapped is not None:
        return mapped
    if ch in _APOSTROPHES:
        return "'"
    if ch in _DASHES:
        return "-"
    if ch in _SPACES:
        return " "
    low = ch.lower()
    if len(low) != 1:
        low = ch
    if low.isascii():
        return low
    if unicodedata.combining(low):
        return ""
    decomposed = unicodedata.normalize("NFKD", low)
    base = "".join(c for c in decomposed if not unicodedata.combining(c))
    if len(base) == 1:
        return base.lower() if len(base.lower()) == 1 else base
    return low


def fold(text: str | None) -> str:
    """Lower-case with Turkish rules and strip diacritics for matching.

    'İ', 'I', 'ı' -> 'i'; ş->s, ğ->g, ç->c, ö->o, ü->u. Example:
    ``fold("AĞIR HASAR KAYITLI") == "agir hasar kayitli"``. Typographic apostrophes and dashes
    become ``'`` and ``-``; ``None`` gives ``""``.
    """
    if not text:
        return ""
    return "".join(_fold_char(c) for c in text)


@dataclass(frozen=True)
class MappedText:
    """Folded (and optionally fixed) text with, per character, the original span it covers."""

    original: str
    text: str
    starts: tuple[int, ...]
    ends: tuple[int, ...]

    def span(self, start: int, end: int) -> tuple[int, int]:
        """Original ``[start, end)`` for the mapped range ``[start, end)`` (``end > start``)."""
        if end <= start:
            pos = self.starts[start] if start < len(self.starts) else len(self.original)
            return pos, pos
        return self.starts[start], self.ends[end - 1]


def fold_mapped(text: str | None) -> MappedText:
    """:func:`fold` keeping the original span of every folded character."""
    original = text or ""
    chars: list[str] = []
    starts: list[int] = []
    ends: list[int] = []
    for index, ch in enumerate(original):
        folded = _fold_char(ch)
        if folded:
            chars.append(folded)
            starts.append(index)
            ends.append(index + 1)
    return MappedText(original=original, text="".join(chars), starts=tuple(starts), ends=tuple(ends))


@lru_cache(maxsize=512)
def _compile(pattern: str, ignore_case: bool) -> re.Pattern[str]:
    return re.compile(pattern, re.IGNORECASE if ignore_case else 0)


def apply_fixes(text: str, fixes: Sequence[TextFix]) -> str:
    """Apply keywords.yaml regex fixes before matching.

    Examples: ``"1,5"`` -> ``"1.5"``, ``"MULTIDRIVES"`` -> ``"MULTIDRIVE S"``,
    ``"XTRONIC"`` -> ``"X-TRONIC"``, split run-together words. The matchers apply the fixes to
    *folded* text (see :func:`apply_fixes_mapped`), so YAML patterns are written in lower-case
    ASCII; ``ignore_case`` keeps them working on raw text too.
    """
    for fix in fixes:
        text = _compile(fix.pattern, fix.ignore_case).sub(fix.replace, text)
    return text


def apply_fixes_mapped(mapped: MappedText, fixes: Sequence[TextFix]) -> MappedText:
    """Apply fixes to ``mapped.text`` keeping the original-span mapping.

    Characters of a replacement map to the original span of the whole match when the length
    changes, otherwise position by position.
    """
    for fix in fixes:
        pattern = _compile(fix.pattern, fix.ignore_case)
        text = mapped.text
        pieces: list[str] = []
        starts: list[int] = []
        ends: list[int] = []
        last = 0
        changed = False
        for match in pattern.finditer(text):
            if match.end() == match.start():
                continue
            replacement = match.expand(fix.replace)
            if replacement == match.group(0):
                continue
            changed = True
            pieces.append(text[last : match.start()])
            starts.extend(mapped.starts[last : match.start()])
            ends.extend(mapped.ends[last : match.start()])
            span_start = mapped.starts[match.start()]
            span_end = mapped.ends[match.end() - 1]
            if len(replacement) == match.end() - match.start():
                starts.extend(mapped.starts[match.start() : match.end()])
                ends.extend(mapped.ends[match.start() : match.end()])
            else:
                starts.extend([span_start] * len(replacement))
                ends.extend([span_end] * len(replacement))
            pieces.append(replacement)
            last = match.end()
        if not changed:
            continue
        pieces.append(text[last:])
        starts.extend(mapped.starts[last:])
        ends.extend(mapped.ends[last:])
        mapped = MappedText(
            original=mapped.original, text="".join(pieces), starts=tuple(starts), ends=tuple(ends)
        )
    return mapped


# --------------------------------------------------------------------------- tokens


@dataclass(frozen=True)
class Token:
    """A word token with its folded form and character offsets in the original text."""

    text: str
    folded: str
    start: int
    end: int


# Letters/digits; an apostrophe between letters/digits is glued (dropped in the folded form);
# '.' or ',' between digits keeps numbers whole ("1.235.000", "1,5").
_TOKEN_RE = re.compile(r"[^\W_]+(?:(?:'|(?<=\d)[.,](?=\d))[^\W_]+)*")
_NUMERIC_TOKEN_RE = re.compile(r"\d+(?:[.,]\d+)+")


def normalize_token(folded: str) -> str:
    """Folded token text -> matching form: apostrophes removed, decimal/thousand ',' -> '.'."""
    out = folded.replace("'", "")
    if "," in out and _NUMERIC_TOKEN_RE.fullmatch(out):
        out = out.replace(",", ".")
    return out


@dataclass(frozen=True)
class MatchToken:
    """Internal token for matchers: public :class:`Token` data plus mapped offsets and gaps."""

    token: Token
    norm: str
    compact: str
    mstart: int
    mend: int
    upper: bool


def match_tokens(mapped: MappedText) -> list[MatchToken]:
    """Tokenize mapped (folded/fixed) text into :class:`MatchToken` objects."""
    out: list[MatchToken] = []
    for match in _TOKEN_RE.finditer(mapped.text):
        mstart, mend = match.start(), match.end()
        start, end = mapped.span(mstart, mend)
        surface = mapped.original[start:end]
        norm = normalize_token(match.group(0))
        letters = [c for c in surface if c.isalpha()]
        upper = bool(letters) and all(not c.islower() for c in letters)
        out.append(
            MatchToken(
                token=Token(text=surface, folded=norm, start=start, end=end),
                norm=norm,
                compact=compact(norm),
                mstart=mstart,
                mend=mend,
                upper=upper,
            )
        )
    return out


def tokenize(text: str) -> list[Token]:
    """Split into word tokens on boundaries, keeping '1.5', '1.235.000' and "LPG'li" intact.

    Hyphens/slashes split tokens ('e-CVT' -> 'e', 'cvt'); gearbox/engine matchers rejoin such
    parts by their compact form (:func:`compact`), so 'e-CVT', 'eCVT' and 'E CVT' all match.
    """
    return [mt.token for mt in match_tokens(fold_mapped(text))]


def compact(text: str) -> str:
    """Folded text without separators, for technical tokens: 'e-cvt' -> 'ecvt', '1.6 tdi' -> '1.6tdi'.

    A '.' between digits is kept so '1.6' never equals '16'.
    """
    folded = fold(text)
    folded = re.sub(r"(?<=\d),(?=\d)", ".", folded)
    kept: list[str] = []
    for index, ch in enumerate(folded):
        if ch.isalnum():
            kept.append(ch)
        elif ch == "." and 0 < index < len(folded) - 1 and folded[index - 1].isdigit() and folded[index + 1].isdigit():
            kept.append(ch)
    return "".join(kept)


def contains_word(text: str, word: str) -> bool:
    """Whole-token match after folding. ``contains_word("STATION", "AT")`` is False.

    A multi-word ``word`` must appear as consecutive tokens ('düz vites').
    """
    wanted = [t.folded for t in tokenize(word)]
    if not wanted:
        return False
    tokens = [t.folded for t in tokenize(text)]
    size = len(wanted)
    return any(tokens[i : i + size] == wanted for i in range(len(tokens) - size + 1))


# --------------------------------------------------------------------------- numbers

_NUMBER_RE = re.compile(r"(?<![\d.,])\d+(?:[.,]\d+)*")
_MULTIPLIER_RE = re.compile(r"\s*(milyon|mn|bin|k)(?![a-z])")
_MULTIPLIERS = {"milyon": 1_000_000, "mn": 1_000_000, "bin": 1_000, "k": 1_000}


def parse_number(token: str, *, multiplier: int = 1) -> float | None:
    """Parse one numeric token with Turkish separators.

    '1.235.000' -> 1235000; '1,5' -> 1.5; '1.235.000,50' -> 1235000.5; '1,250,000' -> 1250000.
    A single separator followed by exactly three digits is a thousands separator, unless the
    multiplier is a million ('1.150 milyon' -> 1.15 million).
    """
    token = token.strip()
    if not token or not token[0].isdigit():
        return None
    if not re.fullmatch(r"\d+(?:[.,]\d+)*", token):
        return None
    if "." not in token and "," not in token:
        return float(token)
    has_dot, has_comma = "." in token, "," in token
    if has_dot and has_comma:
        # Mixed separators: the last one is the decimal mark when 1-2 digits follow it
        # ('1.235.000,50', '1,235,000.50'); otherwise all are thousands separators.
        last = max(token.rfind("."), token.rfind(","))
        head, tail = token[:last], token[last + 1 :]
        groups = re.split(r"[.,]", token)
        if len(tail) == 3 and all(len(g) == 3 for g in groups[1:]):
            return float("".join(groups))
        return float(re.sub(r"[.,]", "", head) + "." + tail)
    sep = "." if has_dot else ","
    groups = token.split(sep)
    if len(groups) > 2:
        if all(len(g) == 3 for g in groups[1:]):
            return float("".join(groups))
        return None
    head, tail = groups
    if multiplier >= 1_000_000:
        return float(f"{head}.{tail}")
    if len(tail) == 3:
        return float(head + tail)
    return float(f"{head}.{tail}")


def find_number(folded_text: str, *, allow_m: bool = False) -> tuple[float, int, int] | None:
    """First number (with an optional 'bin'/'k'/'milyon' multiplier) in folded text.

    Returns ``(value, start, end)`` in folded-text offsets. ``allow_m`` also accepts 'm' as
    million (price texts such as '1.2M').
    """
    for match in _NUMBER_RE.finditer(folded_text):
        raw = match.group(0)
        end = match.end()
        multiplier = 1
        rest = folded_text[end:]
        mult = _MULTIPLIER_RE.match(rest)
        if mult:
            multiplier = _MULTIPLIERS[mult.group(1)]
            end += mult.end()
        elif allow_m:
            m_match = re.match(r"\s*m(?![a-z])", rest)
            if m_match:
                multiplier = 1_000_000
                end += m_match.end()
        value = parse_number(raw, multiplier=multiplier)
        if value is None:
            continue
        return value * multiplier, match.start(), end
    return None


def parse_int(text: str | None) -> int | None:
    """Parse Turkish-formatted integers: '1.250.000' -> 1250000, '148 bin' -> 148000.

    Also '148.000 km' -> 148000, '148,000' -> 148000, '1,5 milyon' -> 1500000. Non-integral
    values without a multiplier are rounded. Returns ``None`` when no number is present.
    """
    if not text:
        return None
    folded = fold(text)
    combined = re.search(r"(\d+(?:[.,]\d+)?)\s*milyon\s*(\d+(?:[.,]\d+)?)\s*bin", folded)
    if combined:
        millions = parse_number(combined.group(1), multiplier=1_000_000)
        thousands = parse_number(combined.group(2), multiplier=1_000)
        if millions is not None and thousands is not None:
            return int(round(millions * 1_000_000 + thousands * 1_000))
    found = find_number(folded)
    if found is None:
        return None
    return int(round(found[0]))


_YEAR_RE = re.compile(r"(?<![\d.,])(19[89]\d|20[0-3]\d)(?![\d]|[.,]\d)")


def parse_year(text: str | None) -> int | None:
    """First plausible model year (1980-2035) in the text, else None."""
    if not text:
        return None
    match = _YEAR_RE.search(fold(text))
    return int(match.group(1)) if match else None


# --------------------------------------------------------------------------- KVKK

_EMAIL_RE = re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+")
_IBAN_RE = re.compile(r"\b[A-Z]{2}\s?\d{2}(?:[ ]?[A-Z0-9]{4}){3,7}(?:[ ]?[A-Z0-9]{1,4})?\b", re.IGNORECASE)
# '+' or '00' glued to a non-Turkish country code; groups separated by space/dash only (never
# '.', so '+ 150.000 TL' is not a phone number); digit count is checked in the callback.
_FOREIGN_PHONE_RE = re.compile(r"(?<![\w+.,])(?:\+|00)(?!90)[1-9]\d{0,2}(?:[ -]?\(?\d{1,4}\)?){2,6}(?!\d|[.,]\d)")
_TR_PHONE_RE = re.compile(
    r"(?<![\d+])(?:(?:\+|00)\s?90[\s.-]?)?(?:\(?0\)?[\s.-]?)?\(?[2-5]\d{2}\)?[\s.-]?\d{3}[\s.-]?\d{2}[\s.-]?\d{2}(?!\d)"
)
_ENGINE_NO_RE = re.compile(
    r"(motor\s*(?:no|numaras[ıi]|seri\s*no(?:su)?)\s*[:.=]?\s*)([A-Z0-9][A-Z0-9-]{4,})", re.IGNORECASE
)

PII_PHONE = "[telefon]"
PII_FOREIGN_PHONE = "[yabancı telefon]"
PII_EMAIL = "[e-posta]"
PII_IBAN = "[IBAN]"
PII_ENGINE_NO = "[motor no]"
PII_NAME = "[gizlendi]"
# VIN (ISO 3779: 17 characters, no I/O/Q, letters and digits mixed): at most the last 4 stay
# (round 5: a pasted ekspertiz report kept the full chassis number in the description and metin.txt).
_VIN_TEXT_RE = re.compile(r"(?<![A-Za-z0-9*])([A-HJ-NPR-Z0-9]{13})([A-HJ-NPR-Z0-9]{4})(?![A-Za-z0-9])")
VIN_KEEP = 4
# Labels whose value is a person's name in pasted ekspertiz / dealer texts (folded, ':' removed):
# 'İş yeri yetkilisi: …', 'Eksper: …', 'Müşteri Adı Soyadı: …'. Seller/buyer labels are not here:
# 'Satıcı: Galeriden' is the seller type the parser needs (names of private sellers never reach a
# listing field).
_PERSON_LABELS = frozenset({
    "yetkili", "yetkilisi", "is yeri yetkilisi", "isyeri yetkilisi", "firma yetkilisi", "eksper", "eksper adi",
    "eksper adi soyadi", "ekspertiz yapan", "ekspertiz uzmani", "ekspertiz sorumlusu", "teknisyen", "kontrol eden",
    "hazirlayan", "raporu hazirlayan", "onaylayan", "musteri", "musteri adi", "musteri adi soyadi", "ad soyad",
    "adi soyadi", "ad soyadi", "imza", "yetkili imza",
})
_LABEL_LINE_RE = re.compile(r"^(\s*)([^:\n]{2,40}?)\s*:\s*(\S.*)$")


def _person_label(text: str) -> bool:
    key = " ".join(re.sub(r"\([^)]*\)", " ", fold(text)).replace(".", " ").split())
    return bool(key) and (key in _PERSON_LABELS or key.endswith((" yetkilisi", " ad soyad", " adi soyadi")))


def scrub_person_labels(text: str) -> str:
    """Values of person labels ('İş yeri yetkilisi: Ali Veli', or the label alone with the name on the
    next short line) become '[gizlendi]' (KVKK, every text intake)."""
    lines = text.split("\n")
    for index, line in enumerate(lines):
        match = _LABEL_LINE_RE.match(line)
        if match and _person_label(match.group(2)):
            lines[index] = f"{match.group(1)}{match.group(2).strip()}: {PII_NAME}"
            continue
        if _person_label(line.strip().rstrip(":")) and index + 1 < len(lines):
            following = lines[index + 1].strip()
            if following and len(following) <= 40 and not any(c.isdigit() for c in following) \
                    and ":" not in following and not _person_label(following):
                lines[index + 1] = PII_NAME
    return "\n".join(lines)


def _mask_vin_text(match: re.Match[str]) -> str:
    vin = match.group(0)
    if not (any(c.isdigit() for c in vin) and any(c.isalpha() for c in vin)):
        return vin
    return "*" * (len(vin) - VIN_KEEP) + vin[-VIN_KEEP:]


def mask_vins(text: str) -> str:
    """Every chassis number (VIN) in a text keeps at most its last 4 characters."""
    return _VIN_TEXT_RE.sub(_mask_vin_text, text)


def _looks_like_iban(value: str) -> bool:
    compacted = value.replace(" ", "")
    return 15 <= len(compacted) <= 34 and compacted[:2].isalpha() and compacted[2:4].isdigit() and sum(
        c.isdigit() for c in compacted
    ) >= 10


def _foreign_phone(match: re.Match[str]) -> str:
    digits = sum(c.isdigit() for c in match.group(0))
    return PII_FOREIGN_PHONE if 9 <= digits <= 15 else match.group(0)


def _engine_number(match: re.Match[str]) -> str:
    if not any(c.isdigit() for c in match.group(2)):
        return match.group(0)
    return match.group(1) + PII_ENGINE_NO


def scrub_pii(text: str) -> str:
    """KVKK (spec 1.6): remove phone numbers, e-mail addresses, IBANs, engine numbers, staff/expert
    names after their labels ('İş yeri yetkilisi: …') and chassis numbers (at most the last 4 VIN
    characters stay; round 5).

    Keeps everything else unchanged so keyword matching still works. Replacements are short
    Turkish placeholders; a foreign number becomes ``[yabancı telefon]`` (a scam signal the
    keyword engine recognises).
    """
    if not text:
        return text
    out = mask_vins(scrub_person_labels(text))
    out = _EMAIL_RE.sub(PII_EMAIL, out)
    out = _IBAN_RE.sub(lambda m: PII_IBAN if _looks_like_iban(m.group(0)) else m.group(0), out)
    out = _ENGINE_NO_RE.sub(_engine_number, out)
    out = _FOREIGN_PHONE_RE.sub(_foreign_phone, out)
    out = _TR_PHONE_RE.sub(PII_PHONE, out)
    return out
