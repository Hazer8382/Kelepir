"""Gearbox classification (spec 5.3). Owner: A (normalize).

Signal order: (1) the models.yaml variant table (family + engine + model-year -> options),
(2) whole-word tokens in title/version/package, (3) the listing gearbox field (weakest;
'Yarı Otomatik' is NOT an AMT signal, 'Otomatik' may be an AMT). Mild hybrids are classified
by tokens only. Only AMT exists -> amt (F3 fails). Only AT/CVT exists -> accept without token.
Ambiguous -> unknown + question (does not fail F3).

Token matching uses compact forms on whole tokens ('e-CVT' ~ 'eCVT' ~ 'E CVT', 'MULTIDRIVES' ~
'Multidrive S'); short ambiguous tokens ('AT', 'MM', 'MT', 'A/T') must be upper case in the
original text, so 'mesaj at' or 'diş derinliği 6 mm' never count. Scan title/version/package
only, never the free description (docs/research/review_evaluation_correctness.json).
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass
from functools import lru_cache

from pydantic import Field

from kelepir.config.schemas import GearboxTokens
from kelepir.core.enums import Confidence, GearboxClass
from kelepir.core.models import KModel, Question
from kelepir.normalize.kwconfig import GearboxExtras, MildHybridRule, WordSet
from kelepir.normalize.phrases import CompactPattern, Stream, compact_pattern, find_compact, make_stream
from kelepir.normalize.text import compact, fold

GEARBOX_QUESTION = Question(
    code="gearbox_type",
    text=(
        "Vites kutusu tam otomatik mi (tork konvertörlü, CVT veya çift kavramalı), yoksa robotize "
        "(tek kavramalı, ör. MMT/Dualogic/Easytronic) mi? Paket/model adını teyit edin."
    ),
    priority=20,
)

_FIELD_MANUAL_RE = re.compile(r"duz(?:\s+(?:vites|sanziman))?")

_FAMILY: dict[GearboxClass, str] = {
    GearboxClass.TORQUE_CONVERTER: "tc",
    GearboxClass.CVT: "cvt",
    GearboxClass.E_CVT: "cvt",
    GearboxClass.DCT_WET: "dct",
    GearboxClass.DCT_DRY: "dct",
}


class GearboxDecision(KModel):
    """Result of :func:`classify_gearbox`."""

    gearbox_class: GearboxClass = GearboxClass.UNKNOWN
    confidence: Confidence = Confidence.LOW
    accept_tokens: list[str] = Field(default_factory=list)
    reject_tokens: list[str] = Field(default_factory=list)
    options: list[GearboxClass] = Field(default_factory=list)
    reasons: list[str] = Field(default_factory=list)
    question: Question | None = None


# --------------------------------------------------------------------------- compiled tokens


@dataclass(frozen=True)
class _Compiled:
    patterns: tuple[CompactPattern, ...]
    kind: dict[str, str]  # label -> accept | reject | manual | weak | semi
    hints: dict[str, GearboxClass | None]
    hybrid_tokens: frozenset[str]
    manual_guard: WordSet
    not_preceded: dict[str, WordSet]  # compact form -> guard
    not_followed: dict[str, WordSet]


@lru_cache(maxsize=16)
def _compile_cached(tokens_json: str, extras_json: str) -> _Compiled:
    tokens = GearboxTokens.model_validate_json(tokens_json)
    extras = GearboxExtras.model_validate_json(extras_json)
    upper = {compact(u) for u in extras.uppercase_only}
    patterns: list[CompactPattern] = []
    kind: dict[str, str] = {}
    hints: dict[str, GearboxClass | None] = {}

    def add(label: str, category: str, hint: GearboxClass | None = None) -> None:
        if label in kind:
            return
        pattern = compact_pattern(label, uppercase_only=compact(label) in upper)
        if pattern is None:
            return
        patterns.append(pattern)
        kind[label] = category
        hints[label] = hint

    for token in tokens.accept:
        add(token.token, "accept", token.hint)
    for label in tokens.reject:
        add(label, "reject")
    for label in tokens.manual:
        add(label, "manual")
    for label in tokens.weak_automatic:
        add(label, "weak")
    for label in extras.semi_automatic:
        add(label, "semi")
    return _Compiled(
        patterns=tuple(patterns),
        kind=kind,
        hints=hints,
        hybrid_tokens=frozenset(compact(t) for t in extras.full_hybrid_tokens),
        manual_guard=WordSet.of(extras.manual_not_followed_by),
        not_preceded={compact(k): WordSet.of(v) for k, v in extras.token_not_preceded_by.items()},
        not_followed={compact(k): WordSet.of(v) for k, v in extras.token_not_followed_by.items()},
    )


def _compile(tokens: GearboxTokens, extras: GearboxExtras) -> _Compiled:
    return _compile_cached(tokens.model_dump_json(), extras.model_dump_json())


@dataclass
class _Scan:
    accept: list[tuple[str, GearboxClass | None]]
    reject: list[str]
    manual: list[str]
    weak: list[str]
    semi: list[str]


def _guarded(stream: Stream, compiled: _Compiled, pattern: CompactPattern, i: int, j: int) -> bool:
    """Context guards: 'manuel klima', 'MESAJ AT', 'A/T lastik'."""
    toks = stream.toks
    nxt = toks[j + 1].norm if j + 1 < len(toks) else None
    prev = toks[i - 1].norm if i > 0 else None
    if compiled.kind[pattern.label] == "manual" and nxt is not None and nxt in compiled.manual_guard:
        return True
    before = compiled.not_preceded.get(pattern.compact)
    if before is not None and prev is not None and prev in before:
        return True
    after = compiled.not_followed.get(pattern.compact)
    return after is not None and nxt is not None and nxt in after


def _scan_stream(stream: Stream, compiled: _Compiled, scan: _Scan) -> None:
    for pattern, i, j in find_compact(stream, compiled.patterns):
        if _guarded(stream, compiled, pattern, i, j):
            continue
        category = compiled.kind[pattern.label]
        surface = stream.surface(i, j)[2]
        if category == "accept":
            if all(compact(surface) != compact(label) for label, _ in scan.accept):
                scan.accept.append((surface, compiled.hints[pattern.label]))
        else:
            bucket = getattr(scan, category)
            if all(compact(surface) != compact(existing) for existing in bucket):
                bucket.append(surface)


def _scan(texts: Sequence[str | None], compiled: _Compiled) -> _Scan:
    scan = _Scan(accept=[], reject=[], manual=[], weak=[], semi=[])
    for text in texts:
        if text and text.strip():
            _scan_stream(make_stream(text), compiled, scan)
    return scan


def find_gearbox_tokens(
    text: str | None,
    tokens: GearboxTokens,
    *,
    extras: GearboxExtras | None = None,
) -> tuple[list[str], list[str]]:
    """Return ``(accept_tokens, reject_tokens)`` found as whole words in ``text``.

    'AT' only as a whole word ('STATION', 'LAUREATE' must not match) and only in upper case.
    """
    scan = _scan([text], _compile(tokens, extras or GearboxExtras()))
    return [label for label, _ in scan.accept], list(scan.reject)


# --------------------------------------------------------------------------- context helpers


def _present(texts: Sequence[str | None], words: Sequence[str]) -> bool:
    """Any of ``words`` as whole (compact) tokens in the texts."""
    patterns = [p for p in (compact_pattern(w) for w in words) if p is not None]
    if not patterns:
        return False
    return any(find_compact(make_stream(text), patterns) for text in texts if text)


def _same_make(make: str | None, makes: Sequence[str]) -> bool:
    return make is not None and fold(make).strip() in {fold(m).strip() for m in makes}


def _is_full_hybrid(make: str | None, texts: Sequence[str | None], extras: GearboxExtras) -> bool:
    if _same_make(make, extras.full_hybrid_makes):
        return True
    if make is not None and fold(make).strip():
        return False
    return _present(texts, extras.full_hybrid_models)


def _mild_hybrid(make: str | None, texts: Sequence[str | None], rules: Sequence[MildHybridRule]) -> str | None:
    for rule in rules:
        if rule.makes and make is not None and fold(make).strip() and not _same_make(make, rule.makes):
            continue
        if rule.models and not _present(texts, rule.models):
            continue
        if rule.makes and (make is None or not fold(make).strip()) and not rule.models:
            continue
        if rule.tokens and not _present(texts, rule.tokens):
            continue
        if rule.requires and not _present(texts, rule.requires):
            continue
        if not (rule.makes or rule.models or rule.tokens):
            continue
        return rule.label
    return None


def _fuel_kind(fuel: str | None, extras: GearboxExtras) -> str | None:
    if not fuel or not fuel.strip():
        return None
    folded = compact(fuel)
    if any(compact(f) == folded or compact(f) in folded for f in extras.electric_fuels) and "hibrit" not in folded:
        return "electric"
    if any(compact(f) in folded for f in extras.hybrid_fuels):
        return "hybrid"
    return "other"


def _unique(options: Sequence[GearboxClass]) -> list[GearboxClass]:
    return list(dict.fromkeys(o for o in options if o is not GearboxClass.UNKNOWN))


def _family(cls: GearboxClass | None) -> str | None:
    return _FAMILY.get(cls) if cls is not None else None


def _label(cls: GearboxClass) -> str:
    return cls.label_tr


# --------------------------------------------------------------------------- decision


def _decision(
    cls: GearboxClass,
    confidence: Confidence,
    reasons: list[str],
    *,
    accept: Sequence[str],
    reject: Sequence[str],
    options: Sequence[GearboxClass],
    ask: bool = False,
) -> GearboxDecision:
    return GearboxDecision(
        gearbox_class=cls,
        confidence=confidence,
        accept_tokens=list(accept),
        reject_tokens=list(reject),
        options=list(options),
        reasons=reasons,
        question=GEARBOX_QUESTION if ask else None,
    )


def classify_gearbox(
    *,
    texts: Sequence[str | None],
    gearbox_field: str | None,
    fuel: str | None,
    options: Sequence[GearboxClass],
    tokens: GearboxTokens,
    make: str | None = None,
    extras: GearboxExtras | None = None,
) -> GearboxDecision:
    """Classify the gearbox from variant options, tokens and the gearbox field.

    Examples (spec 10): 'COROLLA 1.4 D-4D MM' -> amt; '500 1.0 HYBRID' -> manual;
    'YARIS 1.5 HYBRID COOL' -> e_cvt. ``texts`` are title/version/package (not the description);
    ``make`` and ``extras`` (keywords.yaml extensions.gearbox) are optional refinements.
    """
    ext = extras or GearboxExtras()
    compiled = _compile(tokens, ext)
    scan = _scan(texts, compiled)
    field_scan = _scan([gearbox_field], compiled)
    opts = _unique(options)
    reasons: list[str] = []

    full_hybrid = _is_full_hybrid(make, texts, ext)
    accept = [
        (label, hint)
        for label, hint in [*scan.accept, *field_scan.accept]
        if compact(label) not in compiled.hybrid_tokens or full_hybrid
    ]
    fuel_kind = _fuel_kind(fuel, ext)
    if full_hybrid and fuel_kind == "hybrid" and not accept and not scan.reject:
        accept.append(("Hibrit (tam hibrit, e-CVT)", GearboxClass.E_CVT))
    reject = list(dict.fromkeys([*scan.reject, *field_scan.reject]))
    accept_labels = list(dict.fromkeys(label for label, _ in accept))

    if field_scan.semi or scan.semi:
        field_kind: str | None = "semi"
    elif field_scan.manual or _FIELD_MANUAL_RE.fullmatch(fold(gearbox_field or "").strip()):
        field_kind = "manual"  # the gearbox field alone may say just 'Düz' (= manuel)
    elif field_scan.weak or field_scan.accept or scan.weak:
        field_kind = "automatic"
    else:
        field_kind = None

    def done(cls: GearboxClass, confidence: Confidence, *, ask: bool = False) -> GearboxDecision:
        return _decision(cls, confidence, reasons, accept=accept_labels, reject=reject, options=opts, ask=ask)

    real_opts = [o for o in opts if o.is_real_automatic]

    # 0. Electric cars have a single-speed reduction gear: not an AMT, not a question.
    if fuel_kind == "electric" and not accept and not reject:
        reasons.append("Elektrikli araç (tek vitesli redüktör)")
        return done(GearboxClass.UNKNOWN, Confidence.MEDIUM)

    # 1. Conflicting tokens.
    if accept and reject:
        reasons.append(f"Çelişkili belirteçler: tam otomatik {accept_labels}, robotize {reject}")
        return done(GearboxClass.UNKNOWN, Confidence.LOW, ask=True)

    # 2. Single-clutch AMT tokens.
    if reject:
        if opts and GearboxClass.AMT not in opts and real_opts:
            reasons.append(f"Robotize belirteci ({', '.join(reject)}) var ama bu varyantta robotize yok")
            return done(GearboxClass.UNKNOWN, Confidence.LOW, ask=True)
        reasons.append(f"Robotize (tek kavrama) belirteci: {', '.join(reject)}")
        return done(GearboxClass.AMT, Confidence.HIGH if GearboxClass.AMT in opts else Confidence.MEDIUM)

    # 3. Real-automatic tokens.
    if accept:
        hints = [hint for _, hint in accept if hint is not None]
        hint_families = {_family(h) for h in hints}
        reasons.append(f"Tam otomatik belirteci: {', '.join(accept_labels)}")
        if opts:
            compatible = [o for o in real_opts if _family(o) in hint_families]
            if compatible:
                chosen = next((h for h in hints if h in compatible), compatible[0])
                reasons.append(f"Varyant tablosu ile uyumlu: {_label(chosen)}")
                return done(chosen, Confidence.HIGH)
            if real_opts:
                distinct = _unique(real_opts)
                reasons.append("Belirteç tipi tablodaki şanzımanla uyuşmuyor; tablo esas alındı")
                if len(distinct) == 1:
                    return done(distinct[0], Confidence.MEDIUM)
                return done(GearboxClass.UNKNOWN, Confidence.MEDIUM)
            reasons.append("Varyant tablosuna göre bu araçta tam otomatik yok")
            return done(GearboxClass.UNKNOWN, Confidence.LOW, ask=True)
        if not hints:
            return done(GearboxClass.UNKNOWN, Confidence.LOW)
        if len(hint_families) == 1:
            return done(hints[0], Confidence.MEDIUM)
        reasons.append("Belirteçler farklı tam otomatik tiplerini gösteriyor")
        return done(GearboxClass.UNKNOWN, Confidence.MEDIUM)

    # 4. Mild hybrids are manual unless a token says otherwise (spec 5.3) — but only when the
    # variant table allows a manual (Egea 1.5 T4 Hybrid 'MHEV' is DCT only: the table decides).
    mild = _mild_hybrid(make, texts, ext.mild_hybrid_manual)
    if mild and (not opts or GearboxClass.MANUAL in opts):
        reasons.append(mild)
        return done(GearboxClass.MANUAL, Confidence.MEDIUM)

    # 5. Manual tokens.
    if scan.manual:
        reasons.append(f"Manuel belirteci: {', '.join(scan.manual)}")
        if opts and GearboxClass.MANUAL not in opts and len(real_opts) == len(opts):
            reasons.append("Varyant tablosuna göre bu araç yalnız otomatik üretildi")
            return done(GearboxClass.UNKNOWN, Confidence.LOW, ask=True)
        return done(GearboxClass.MANUAL, Confidence.HIGH if GearboxClass.MANUAL in opts else Confidence.MEDIUM)

    # 6. Variant table + gearbox field.
    if gearbox_field and gearbox_field.strip():
        note = {"semi": " (robotize olmayabilir; tek başına AMT işareti değil)",
                "automatic": " (robotize de olabilir)"}.get(field_kind or "", "")
        reasons.append(f"İlandaki vites alanı: {gearbox_field.strip()}{note}")
    if not opts:
        if field_kind == "manual":
            return done(GearboxClass.MANUAL, Confidence.LOW)
        reasons.append("Varyant tablosunda kayıt yok")
        return done(GearboxClass.UNKNOWN, Confidence.LOW, ask=True)

    reasons.append("Varyant tablosu: " + ", ".join(_label(o) for o in opts))
    has_amt = GearboxClass.AMT in opts
    has_manual = GearboxClass.MANUAL in opts
    if len(real_opts) == len(opts):
        distinct = _unique(real_opts)
        if field_kind == "manual":
            reasons.append("İlanda 'Manuel' yazıyor ama bu varyant yalnız otomatik; tablo esas alındı")
        if len(distinct) == 1:
            return done(distinct[0], Confidence.MEDIUM if field_kind == "manual" else Confidence.HIGH)
        return done(GearboxClass.UNKNOWN, Confidence.MEDIUM)
    if not real_opts:
        if has_amt and has_manual:
            if field_kind in ("automatic", "semi"):
                return done(GearboxClass.AMT, Confidence.MEDIUM)
            return done(GearboxClass.MANUAL, Confidence.MEDIUM)
        if has_amt:
            return done(GearboxClass.AMT, Confidence.HIGH)
        if field_kind in ("automatic", "semi"):
            reasons.append("Bu varyantın otomatiği üretilmedi (veri hatası olabilir)")
            return done(GearboxClass.UNKNOWN, Confidence.LOW, ask=True)
        return done(GearboxClass.MANUAL, Confidence.HIGH)
    # Mixed: real automatic(s) plus AMT and/or manual.
    if field_kind == "manual" and has_manual:
        return done(GearboxClass.MANUAL, Confidence.MEDIUM)
    if field_kind in ("automatic", "semi"):
        if has_amt:
            reasons.append("'Otomatik' bu varyantta robotize de olabilir")
            return done(GearboxClass.UNKNOWN, Confidence.LOW, ask=True)
        distinct = _unique(real_opts)
        if len(distinct) == 1:
            return done(distinct[0], Confidence.MEDIUM)
        return done(GearboxClass.UNKNOWN, Confidence.MEDIUM)
    return done(GearboxClass.UNKNOWN, Confidence.LOW, ask=True)
