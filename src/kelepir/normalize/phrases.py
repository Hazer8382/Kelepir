"""Phrase matching on Turkish token streams with negation/context analysis (spec 1.4, 5.5).

Shared by :mod:`kelepir.normalize.keywords`, :mod:`kelepir.normalize.lpg`,
:mod:`kelepir.normalize.gearbox` and :mod:`kelepir.normalize.generation`. Pure; no I/O.

Matching rules (never raw substrings):
- A phrase is a sequence of whole tokens; tokens of one phrase may only be separated by a *soft*
  gap (spaces, hyphen, colon, quotes) - never by a comma, newline or sentence end.
- Suffixes (keywords.yaml) are allowed on the LAST token only; '' is always allowed. A privative
  negation suffix glued to the last token ('LPG'siz', 'boyasız') makes the match negated.
- ``a|b`` in a phrase gives alternatives for one token; a hyphenated part ('eco-g') also matches
  its compact form ('ecog').

Context window (default 4 counted tokens after the hit; connectors and other hits are skipped,
fillers like 'araç', 'kaydı', 'hiçbir' are counted but do not make a cue "indirect"):
- negation: a word ('yok', 'değil', 'hayır'), a verb-negation morpheme in a window token
  ('görmemiş', 'yapılmaz', 'bulunmuyor', 'almayın') or a phrase; 'ne ... ne' before the hit;
- neutral: question particles ('mı', '?'), conditionals ('varsa', 'çıkarsa', 'ise', 'olsaydı'),
  trade-in words ('LPG'li araçlarla takas yapılmaz'), inquiry words ('sorgulatabilirsiniz'),
  generic statements about other cars ('… araçlar', 'almak isteyenler', 'alımı yapılır'),
  rule-specific neutral words ('LPG'ye uygun');
- a positive predicate ('var', 'mevcut', 'bulunmaktadır') closes the clause unless a question
  particle or a negation follows it at once ('mevcut değil');
- 'ama/fakat/ancak' and sentence ends stop the window.
A cue reached only after other content (or a trade-in word across a list comma without an
instrumental 'araçlarla/ile') is *indirect*: an R hit is downgraded to an active F2 (a question,
never a silent R), an F2 hit and strict groups (scam, price bait) are dropped, F1/info stay.
Hedges ('gibi', 'olabilir', 'denmiş') downgrade R to F2. Net effect: R only when nothing in the
window doubts the positive phrase (zero false R on tests/fixtures/texts_labelled.yaml).
"""

from __future__ import annotations

import itertools
import re
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from enum import IntEnum

from kelepir.config.schemas import NegationConfig, TextFix
from kelepir.core.enums import Severity
from kelepir.core.errors import ConfigError
from kelepir.normalize.kwconfig import EMPTY_WORDS, ContextExtras, WordSet, norm_word
from kelepir.normalize.text import MappedText, MatchToken, apply_fixes_mapped, fold_mapped, match_tokens

# --------------------------------------------------------------------------- token stream


class Gap(IntEnum):
    """Kind of text between two tokens (higher = stronger separation)."""

    SOFT = 0
    COMMA = 1
    LINE = 2
    SENTENCE = 3
    QUESTION = 4


_COMMA_CHARS = frozenset(",/|()[]{}<>•·*+&=#%")
_SENTENCE_CHARS = frozenset(".!;…")
_TIGHT_CHARS = frozenset(" \t-/:._'")


def classify_gap(gap: str, prev: MatchToken | None, abbreviations: WordSet = EMPTY_WORDS) -> Gap:
    """Classify the separator text between two tokens."""
    if "?" in gap:
        return Gap.QUESTION
    if any(c in _SENTENCE_CHARS for c in gap):
        only_dot = gap.count(".") == 1 and not any(c in "!;…\n\r" for c in gap)
        if only_dot and prev is not None and prev.norm in abbreviations:
            return Gap.COMMA
        return Gap.SENTENCE
    if "\n" in gap or "\r" in gap:
        return Gap.LINE
    if any(c in _COMMA_CHARS for c in gap):
        return Gap.COMMA
    return Gap.SOFT


@dataclass(frozen=True)
class Stream:
    """Tokens of one text with the kind and text of the gap before each token."""

    mapped: MappedText
    toks: tuple[MatchToken, ...]
    gaps: tuple[Gap, ...]
    gap_texts: tuple[str, ...]
    tail: Gap

    @property
    def original(self) -> str:
        return self.mapped.original

    def __len__(self) -> int:
        return len(self.toks)

    def surface(self, i: int, j: int) -> tuple[int, int, str]:
        """Original ``(start, end, text)`` of tokens ``i..j`` (inclusive)."""
        start = self.toks[i].token.start
        end = self.toks[j].token.end
        return start, end, self.mapped.original[start:end]

    def tight(self, k: int) -> bool:
        """True when the gap before token ``k`` is short and has no real separator (A/T, e-CVT)."""
        text = self.gap_texts[k]
        return len(text) <= 3 and all(c in _TIGHT_CHARS for c in text)


def make_stream(
    text: str | None,
    fixes: Sequence[TextFix] = (),
    abbreviations: WordSet = EMPTY_WORDS,
) -> Stream:
    """Fold, fix and tokenize ``text`` (offsets stay in the original text)."""
    mapped = fold_mapped(text)
    if fixes:
        mapped = apply_fixes_mapped(mapped, fixes)
    toks = match_tokens(mapped)
    gaps: list[Gap] = []
    gap_texts: list[str] = []
    prev: MatchToken | None = None
    prev_end = 0
    for tok in toks:
        gap_text = mapped.text[prev_end : tok.mstart]
        gap_texts.append(gap_text)
        gaps.append(Gap.SENTENCE if prev is None else classify_gap(gap_text, prev, abbreviations))
        prev, prev_end = tok, tok.mend
    tail_text = mapped.text[prev_end:]
    tail = classify_gap(tail_text, prev, abbreviations) if tail_text else Gap.SENTENCE
    return Stream(mapped=mapped, toks=tuple(toks), gaps=tuple(gaps), gap_texts=tuple(gap_texts), tail=tail)


# --------------------------------------------------------------------------- phrases

_MAX_VARIANTS = 512


def expand_phrase(phrase: str, fixes: Sequence[TextFix] = ()) -> list[tuple[str, ...]]:
    """Expand a configured phrase into token sequences.

    ``"lpg|lpgsi takılı|var"`` -> ``[('lpg', 'takili'), ('lpg', 'var'), ('lpgsi', 'takili'),
    ('lpgsi', 'var')]``; ``"eco-g"`` -> ``[('eco', 'g'), ('ecog',)]``.
    """
    per_part: list[list[tuple[str, ...]]] = []
    for part in phrase.split():
        variants: list[tuple[str, ...]] = []
        for alt in part.split("|"):
            alt = alt.strip()
            if not alt:
                continue
            toks = make_stream(alt, fixes).toks
            seq = tuple(t.norm for t in toks)
            if not seq:
                continue
            variants.append(seq)
            if len(seq) > 1:
                variants.append(("".join(t.compact for t in toks),))
        unique = list(dict.fromkeys(variants))
        if not unique:
            raise ConfigError(f"keywords.yaml: boş ifade parçası: {phrase!r}")
        per_part.append(unique)
    if not per_part:
        raise ConfigError(f"keywords.yaml: boş ifade: {phrase!r}")
    out: list[tuple[str, ...]] = []
    for combo in itertools.product(*per_part):
        out.append(tuple(tok for variant in combo for tok in variant))
        if len(out) > _MAX_VARIANTS:
            raise ConfigError(f"keywords.yaml: ifade çok fazla varyant üretiyor: {phrase!r}")
    return list(dict.fromkeys(out))


@dataclass(frozen=True)
class RuleSpec:
    """A matchable rule (keyword rule, LPG cue, ...) with its context options."""

    id: str
    group: str
    severity: Severity | None
    negatable: bool = True
    question: str | None = None
    order: int = 0
    not_followed_by: WordSet = EMPTY_WORDS
    not_preceded_by: WordSet = EMPTY_WORDS
    neutral_words: WordSet = EMPTY_WORDS
    fields: frozenset[str] | None = None


@dataclass(frozen=True)
class Phrase:
    rule: int
    tokens: tuple[str, ...]
    suffixes: frozenset[str]


@dataclass(frozen=True)
class RawMatch:
    rule: int
    i: int
    j: int
    neg_suffix: bool


@dataclass(frozen=True)
class Hit:
    """A resolved match: original span, negation state and effective severity."""

    rule: RuleSpec
    field: str
    i: int
    j: int
    start: int
    end: int
    text: str
    negated: bool
    downgraded: bool
    severity: Severity | None
    reason: str | None = None
    # Context result: ACTIVE / NEGATED (a real negation) / NEUTRAL (question, condition, trade-in,
    # generic statement ...) and whether the cue was direct (nothing else before it in the window).
    state: str = "active"
    direct: bool = True

    @property
    def active(self) -> bool:
        return not self.negated

    @property
    def truly_negated(self) -> bool:
        """A direct real negation ('LPG yok', 'pert değil', 'LPG'siz'), not a neutral context."""
        return self.negated and self.state == NEGATED and self.direct


def severity_rank(severity: Severity | None) -> int:
    return -1 if severity is None else severity.rank


# --------------------------------------------------------------------------- context window

ACTIVE, NEGATED, NEUTRAL = "active", "negated", "neutral"


class Context:
    """Negation/neutraliser analysis after a hit (built from NegationConfig + ContextExtras)."""

    def __init__(self, negation: NegationConfig, extras: ContextExtras) -> None:
        self.window = negation.window_tokens
        self.neg_words = WordSet.of(negation.words)
        suffixes = [norm_word(s) for s in negation.suffixes if s and norm_word(s)]
        # '-sız/-siz/-suz/-süz' (privative) glue to the keyword itself; the other morphemes
        # ('-mamış', '-madı', '-maz', '-mıyor', ...) are verb negations found in window tokens.
        self.privative = tuple(sorted({s for s in suffixes if s.startswith("s")}, key=len, reverse=True))
        verb = sorted({s for s in suffixes if not s.startswith("s")}, key=len, reverse=True)
        self.verb_neg = (
            re.compile(r"^[a-z0-9]{2,}(?:" + "|".join(re.escape(v) for v in verb) + r")[a-z]{0,6}$") if verb else None
        )
        self.neg_phrases = [
            tuple(t.norm for t in make_stream(p).toks) for p in negation.phrases if make_stream(p).toks
        ]
        self.connectors = WordSet.of(extras.connectors)
        self.fillers = WordSet.of(extras.fillers)
        self.but_words = WordSet.of(extras.but_words)
        self.pre_negators = WordSet.of(extras.pre_negators)
        self.questions = WordSet.of(extras.question_particles)
        self.conditional_words = WordSet.of(extras.conditional_words)
        self.conditional_patterns = [re.compile(p) for p in extras.conditional_patterns]
        self.hedges = WordSet.of(extras.hedges)
        self.trade_in = WordSet.of(extras.trade_in_prefixes)
        self.trade_in_groups = frozenset(extras.trade_in_groups)
        self.inquiry = WordSet.of(extras.inquiry_words)
        self.inquiry_groups = frozenset(extras.inquiry_groups)
        self.scoped = [(WordSet.of([word]), frozenset(groups)) for word, groups in extras.scoped_negators.items()]
        self.abbreviations = WordSet.of(extras.abbreviations)
        self.closers = WordSet.of(extras.closers)
        self.strict_groups = frozenset(extras.strict_groups)
        self.generic_words = WordSet.of(extras.generic_words)
        self.generic_patterns = [re.compile(p) for p in extras.generic_patterns]
        self.generic_groups = frozenset(extras.generic_groups)

    # -- predicates

    def privative_rest(self, rest: str) -> bool:
        """True when ``rest`` (what follows the keyword base) starts with a privative suffix."""
        return any(rest.startswith(p) for p in self.privative)

    def is_negation(self, token: str, group: str) -> bool:
        if token in self.neg_words:
            return True
        if self.verb_neg is not None and self.verb_neg.match(token):
            return True
        return any(token in words and group in groups for words, groups in self.scoped)

    def is_conditional(self, token: str) -> bool:
        return token in self.conditional_words or any(p.match(token) for p in self.conditional_patterns)

    def is_generic(self, token: str) -> bool:
        return token in self.generic_words or any(p.match(token) for p in self.generic_patterns)

    def neg_phrase_at(self, stream: Stream, k: int) -> bool:
        for phrase in self.neg_phrases:
            size = len(phrase)
            if k + size > len(stream.toks):
                continue
            if all(stream.toks[k + n].norm == phrase[n] for n in range(size)) and all(
                stream.gaps[k + n] <= Gap.COMMA for n in range(1, size)
            ):
                return True
        return False

    # -- analysis

    def _pre_negated(self, stream: Stream, i: int, chain: frozenset[int]) -> bool:
        """'ne pert ne (de) ağır hasar kaydı vardır': a 'ne' before the hit, possibly behind
        connectors ('de') or other hits of the same list."""
        toks, gaps = stream.toks, stream.gaps
        back = i - 1
        steps = 0
        while back >= 0 and steps < 4 and gaps[back + 1] <= Gap.COMMA:
            token = toks[back].norm
            if token in self.pre_negators:
                return True
            if token in self.connectors or back in chain:
                back -= 1
                steps += 1
                continue
            break
        return False

    def analyze(
        self,
        stream: Stream,
        i: int,
        j: int,
        chain: frozenset[int],
        rule: RuleSpec,
        neg_suffix: bool,
    ) -> tuple[str, bool, bool, str | None]:
        """Return ``(state, direct, hedge, reason)`` for the hit on tokens ``i..j``."""
        toks, gaps = stream.toks, stream.gaps
        group = rule.group
        if neg_suffix and rule.negatable:
            return NEGATED, True, False, "olumsuzluk eki"
        if rule.negatable and self._pre_negated(stream, i, chain):
            return NEGATED, True, False, "ne ... ne"
        count = 0
        content = False
        crossed = False
        hedge = False
        k = j + 1
        size = len(toks)
        while count < self.window:
            if k >= size:
                if stream.tail == Gap.QUESTION:
                    return NEUTRAL, not content, hedge, "soru"
                break
            gap = gaps[k]
            if gap == Gap.SENTENCE:
                break
            if gap == Gap.QUESTION:
                return NEUTRAL, not content, hedge, "soru"
            if gap in (Gap.COMMA, Gap.LINE):
                crossed = True
            token = toks[k].norm
            if rule.negatable and self.neg_phrase_at(stream, k):
                return NEGATED, not content, hedge, "olumsuzluk ifadesi"
            if k in chain or token in self.connectors:
                k += 1
                continue
            if token in self.but_words:
                break
            if rule.negatable and self.is_negation(token, group):
                return NEGATED, not content, hedge, f"olumsuz: {toks[k].token.text}"
            if token in self.questions:
                return NEUTRAL, not content, hedge, "soru"
            if self.is_conditional(token):
                return NEUTRAL, not content, hedge, "koşul"
            if group in self.generic_groups and self.is_generic(token):
                return NEUTRAL, not content, hedge, "genel ifade (başka araçlar)"
            if group in self.trade_in_groups and token in self.trade_in:
                # 'LPG'li, hasarlı araçlarla takas yapılmaz': an instrumental ('araçlarla', 'ile')
                # right before 'takas' marks the trade-in car even across list commas; without it
                # a comma separates clauses ('LPG'li araç, takas olur' -> only indirect).
                previous = toks[k - 1].norm if k > 0 else ""
                instrumental = previous == "ile" or previous.endswith(("la", "le"))
                return NEUTRAL, not content and (instrumental or not crossed), hedge, "takas bağlamı"
            if group in self.inquiry_groups and token in self.inquiry:
                return NEUTRAL, not content, hedge, "sorgu bağlamı"
            if token in rule.neutral_words:
                return NEUTRAL, not content, hedge, "bağlam"
            if token in self.closers:
                return self._after_closer(stream, k, rule, content, hedge)
            if token in self.hedges:
                hedge = True
            elif token not in self.fillers:
                content = True
            count += 1
            k += 1
        return ACTIVE, True, hedge, None

    def _after_closer(
        self, stream: Stream, k: int, rule: RuleSpec, content: bool, hedge: bool
    ) -> tuple[str, bool, bool, str | None]:
        """A positive predicate ('var', 'mevcut') closes the clause unless a question particle
        or a negation follows it immediately ('var mı', 'mevcut değil')."""
        nxt = k + 1
        if nxt >= len(stream.toks):
            if stream.tail == Gap.QUESTION:
                return NEUTRAL, not content, hedge, "soru"
            return ACTIVE, True, hedge, None
        if stream.gaps[nxt] == Gap.QUESTION:
            return NEUTRAL, not content, hedge, "soru"
        if stream.gaps[nxt] == Gap.SOFT:
            token = stream.toks[nxt].norm
            if token in self.questions:
                return NEUTRAL, not content, hedge, "soru"
            if rule.negatable and self.is_negation(token, rule.group):
                return NEGATED, not content, hedge, f"olumsuz: {stream.toks[nxt].token.text}"
        return ACTIVE, True, hedge, None


def resolve_state(
    rule: RuleSpec, state: str, direct: bool, hedge: bool, strict_groups: frozenset[str] = frozenset()
) -> tuple[bool, bool, Severity | None]:
    """Map a context result to ``(negated, downgraded, effective_severity)``.

    Direct cue -> negated. Indirect cue: R -> active F2 (question, never a silent R); F2 and
    strict groups (scam, price bait) -> negated; F1/info stay active. Hedge -> R becomes F2.
    """
    severity = rule.severity
    if state == ACTIVE:
        if hedge and severity is Severity.R:
            return False, True, Severity.F2
        return False, False, severity
    if direct:
        return True, False, severity
    if severity is Severity.R:
        return False, True, Severity.F2
    if severity is Severity.F2 or rule.group in strict_groups:
        return True, False, severity
    return False, False, severity


# --------------------------------------------------------------------------- scanner


class Scanner:
    """Compiled phrase set + context analysis. Build once, reuse for many texts."""

    def __init__(
        self,
        rules: Sequence[RuleSpec],
        phrases: Iterable[tuple[int, str, Iterable[str]]],
        *,
        context: Context,
        fixes: Sequence[TextFix] = (),
    ) -> None:
        """``phrases`` yields ``(rule_index, phrase_text, suffixes)``."""
        self.rules = list(rules)
        self.context = context
        self.fixes = list(fixes)
        self.single: dict[str, list[Phrase]] = {}
        self.multi: dict[str, list[Phrase]] = {}
        for rule_index, text, suffixes in phrases:
            allowed = frozenset({""} | {norm_word(s) for s in suffixes if s is not None})
            for seq in expand_phrase(text, self.fixes):
                phrase = Phrase(rule=rule_index, tokens=seq, suffixes=allowed)
                target = self.single if len(seq) == 1 else self.multi
                target.setdefault(seq[0], []).append(phrase)

    # -- matching

    def _accept(self, rule: RuleSpec, stream: Stream, i: int, j: int) -> bool:
        toks, gaps = stream.toks, stream.gaps
        if rule.not_preceded_by and i > 0 and gaps[i] == Gap.SOFT and toks[i - 1].norm in rule.not_preceded_by:
            return False
        if rule.not_followed_by and j + 1 < len(toks) and gaps[j + 1] == Gap.SOFT and (
            toks[j + 1].norm in rule.not_followed_by
        ):
            return False
        return True

    def _last_ok(self, rule: RuleSpec, phrase: Phrase, token: str) -> tuple[bool, bool]:
        """(matches, negated_by_suffix) for the last phrase token against a text token."""
        base = phrase.tokens[-1]
        if not token.startswith(base):
            return False, False
        rest = token[len(base) :]
        if rest in phrase.suffixes:
            return True, False
        if rule.negatable and rest and self.context.privative_rest(rest):
            return True, True
        return False, False

    def find(self, stream: Stream, field: str) -> list[RawMatch]:
        """All candidate matches (before overlap resolution)."""
        out: list[RawMatch] = []
        toks, gaps = stream.toks, stream.gaps
        size = len(toks)
        for i, tok in enumerate(toks):
            token = tok.norm
            for cut in range(len(token), 0, -1):
                for phrase in self.single.get(token[:cut], ()):
                    rule = self.rules[phrase.rule]
                    if rule.fields is not None and field not in rule.fields:
                        continue
                    ok, neg = self._last_ok(rule, phrase, token)
                    if ok and self._accept(rule, stream, i, i):
                        out.append(RawMatch(phrase.rule, i, i, neg))
            for phrase in self.multi.get(token, ()):
                rule = self.rules[phrase.rule]
                if rule.fields is not None and field not in rule.fields:
                    continue
                n = len(phrase.tokens)
                if i + n > size:
                    continue
                if any(gaps[i + off] != Gap.SOFT for off in range(1, n)):
                    continue
                if any(toks[i + off].norm != phrase.tokens[off] for off in range(1, n - 1)):
                    continue
                ok, neg = self._last_ok(rule, phrase, toks[i + n - 1].norm)
                if ok and self._accept(rule, stream, i, i + n - 1):
                    out.append(RawMatch(phrase.rule, i, i + n - 1, neg))
        return out

    def select(self, matches: Sequence[RawMatch]) -> list[RawMatch]:
        """Non-overlapping matches: longer first, explicit before suffix-negated, then severity."""

        def key(m: RawMatch) -> tuple[int, int, int, int, int]:
            rule = self.rules[m.rule]
            return (-(m.j - m.i), int(m.neg_suffix), -severity_rank(rule.severity), rule.order, m.i)

        taken: set[int] = set()
        chosen: list[RawMatch] = []
        for match in sorted(set(matches), key=key):
            span = range(match.i, match.j + 1)
            if any(k in taken for k in span):
                continue
            taken.update(span)
            chosen.append(match)
        return sorted(chosen, key=lambda m: (m.i, m.j))

    def scan_stream(self, stream: Stream, field: str) -> list[Hit]:
        selected = self.select(self.find(stream, field))
        covered = frozenset(k for m in selected for k in range(m.i, m.j + 1))
        hits: list[Hit] = []
        for match in selected:
            rule = self.rules[match.rule]
            chain = covered - frozenset(range(match.i, match.j + 1))
            state, direct, hedge, reason = self.context.analyze(
                stream, match.i, match.j, chain, rule, match.neg_suffix
            )
            negated, downgraded, severity = resolve_state(rule, state, direct, hedge, self.context.strict_groups)
            if downgraded and reason is None:
                reason = "belirsiz ifade"
            start, end, surface = stream.surface(match.i, match.j)
            hits.append(
                Hit(
                    rule=rule,
                    field=field,
                    i=match.i,
                    j=match.j,
                    start=start,
                    end=end,
                    text=surface,
                    negated=negated,
                    downgraded=downgraded,
                    severity=severity,
                    reason=reason,
                    state=state,
                    direct=direct,
                )
            )
        return hits

    def scan(self, text: str | None, field: str) -> list[Hit]:
        """Scan one text (title/description/note) and resolve every hit."""
        if not text or not text.strip():
            return []
        return self.scan_stream(make_stream(text, self.fixes, self.context.abbreviations), field)


# --------------------------------------------------------------------------- compact tokens


@dataclass(frozen=True)
class CompactPattern:
    """A technical token ('e-CVT', 'A/T', '1.8 Hybrid') matched by its compact form."""

    label: str
    compact: str
    max_tokens: int
    uppercase: bool = False


def compact_pattern(label: str, *, uppercase_only: bool = False) -> CompactPattern | None:
    toks = make_stream(label).toks
    if not toks:
        return None
    joined = "".join(t.compact for t in toks)
    return CompactPattern(label=label, compact=joined, max_tokens=max(2, len(toks) + 1), uppercase=uppercase_only)


def find_compact(
    stream: Stream, patterns: Sequence[CompactPattern]
) -> list[tuple[CompactPattern, int, int]]:
    """Non-overlapping occurrences of compact patterns (whole tokens, tight gaps only)."""
    by_compact: dict[str, list[CompactPattern]] = {}
    longest = 0
    max_tokens = 1
    for pattern in patterns:
        by_compact.setdefault(pattern.compact, []).append(pattern)
        longest = max(longest, len(pattern.compact))
        max_tokens = max(max_tokens, pattern.max_tokens)
    found: list[tuple[CompactPattern, int, int]] = []
    toks = stream.toks
    for i in range(len(toks)):
        acc = ""
        for j in range(i, min(len(toks), i + max_tokens)):
            if j > i and not stream.tight(j):
                break
            acc += toks[j].compact
            if len(acc) > longest:
                break
            for pattern in by_compact.get(acc, ()):
                if j - i + 1 > pattern.max_tokens:
                    continue
                if pattern.uppercase and not all(toks[k].upper for k in range(i, j + 1)):
                    continue
                found.append((pattern, i, j))
    found.sort(key=lambda f: (-(f[2] - f[1]), -len(f[0].compact), f[1]))
    taken: set[int] = set()
    chosen: list[tuple[CompactPattern, int, int]] = []
    for pattern, i, j in found:
        if any(k in taken for k in range(i, j + 1)):
            continue
        taken.update(range(i, j + 1))
        chosen.append((pattern, i, j))
    return sorted(chosen, key=lambda f: f[1])
