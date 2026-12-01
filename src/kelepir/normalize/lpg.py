"""LPG detection (spec 5.4, F4). Owner: A (normalize).

Cues: LPG, LPG'li, LPG takılı, ruhsata işli, ECO-G, Bi-Fuel, otogaz, kit brands (BRC, Prins,
Landi Renzo, Atiker, Tomasetto, Lovato, Stag, KME, Zavoli, Romano, LPGTEC), fuel field
'Benzin & LPG' / 'LPG-Benzin', Honda 'Eco' trims (factory LPG). Negation-aware ('LPG yok',
'LPG'siz'). 'LPG söküldü/iptal' -> removed (F4 rejects it by default, configurable).
``none`` requires the fuel field to be exactly 'Benzin' (or a hybrid/diesel fuel) and no cue.

Strong cues (any token/brand of ``keywords.yaml: lpg`` except the weak ones) mean *present*;
a bare 'LPG' mention or a weak brand ('Stag', 'KME', 'Romano') only makes the state *unknown*
with the question 'LPG var mı / oldu mu?'. Trade-in boilerplate ('LPG'li araçlarla takas
yapılmaz') and 'LPG'ye uygun' are neutral (docs/research/review_evaluation_correctness.json).
"""

from __future__ import annotations

from dataclasses import dataclass
from functools import lru_cache

from pydantic import Field

from kelepir.config.schemas import LpgConfig, NegationConfig
from kelepir.core.enums import LpgState, Severity
from kelepir.core.models import KModel, Question
from kelepir.normalize.kwconfig import ContextExtras, LpgExtras, WordSet, norm_word
from kelepir.normalize.phrases import (
    Context,
    Hit,
    RuleSpec,
    Scanner,
    Stream,
    compact_pattern,
    find_compact,
    make_stream,
)
from kelepir.normalize.text import compact, fold

LPG_QUESTION = Question(code="lpg", text="LPG var mı, hiç takıldı mı? (Söküldüyse ruhsattan düşürüldü mü?)", priority=15)
LPG_REMOVED_QUESTION = Question(
    code="lpg_removed", text="LPG ne zaman söküldü, ruhsattan düşürüldü mü? (Belgesi var mı?)", priority=15
)

_COPULA = ["dir", "dur", "tir", "tur"]
_FIELD_TR = {"title": "Başlık", "description": "Açıklama", "package": "Paket"}
_REMOVED, _STRONG, _WEAK = 0, 1, 2


class LpgDecision(KModel):
    state: LpgState = LpgState.UNKNOWN
    evidence: list[str] = Field(default_factory=list)
    question: Question | None = None


@dataclass(frozen=True)
class _Detector:
    scanner: Scanner
    removal_words: WordSet
    window: int


@lru_cache(maxsize=16)
def _detector(cfg_json: str, negation_json: str, extras_json: str, context_json: str) -> _Detector:
    cfg = LpgConfig.model_validate_json(cfg_json)
    negation = NegationConfig.model_validate_json(negation_json)
    extras = LpgExtras.model_validate_json(extras_json)
    context = ContextExtras.model_validate_json(context_json)
    weak = {norm_word(w) for w in [*extras.weak_tokens, *extras.weak_brands]}
    neutral = WordSet.of(extras.neutral_words)
    rules = [
        RuleSpec(id="lpg_removed", group="lpg_removed", severity=Severity.R, order=0, neutral_words=neutral),
        RuleSpec(id="lpg_present", group="lpg", severity=Severity.R, order=1, neutral_words=neutral),
        RuleSpec(id="lpg_weak", group="lpg", severity=Severity.F2, order=2, neutral_words=neutral),
    ]
    phrases: list[tuple[int, str, list[str]]] = []
    phrases.extend((_REMOVED, p, _COPULA) for p in cfg.removed_phrases)
    for phrase in [*cfg.tokens, *cfg.brands]:
        if norm_word(phrase) in weak:
            phrases.append((_WEAK, phrase, extras.weak_suffixes))
        else:
            phrases.append((_STRONG, phrase, _COPULA))
    for phrase in [*extras.weak_tokens, *extras.weak_brands]:
        phrases.append((_WEAK, phrase, extras.weak_suffixes))
    scanner = Scanner(rules, phrases, context=Context(negation, context))
    return _Detector(scanner=scanner, removal_words=WordSet.of(extras.removal_words), window=negation.window_tokens)


def _fuel_kind(fuel: str | None, cfg: LpgConfig) -> str | None:
    """'lpg' | 'petrol' | 'diesel' | 'hybrid' | 'electric' | 'other' | None."""
    if not fuel or not fuel.strip():
        return None
    stream = make_stream(fuel)
    norms = {t.norm for t in stream.toks}
    folded = compact(fuel)
    if "lpg" in norms or any(compact(v) == folded for v in cfg.fuel_values) or "otogaz" in norms:
        return "lpg"
    if "hibrit" in norms or "hybrid" in norms:
        return "hybrid"
    if norms & {"dizel", "diesel", "motorin"}:
        return "diesel"
    if norms & {"elektrik", "elektrikli", "electric"}:
        return "electric"
    if fold(fuel).strip() in {"benzin", "benzinli", "petrol"}:
        return "petrol"
    return "other"


def _factory_trim(
    make: str | None, model: str | None, texts: list[str | None], cfg: LpgConfig
) -> str | None:
    if not make:
        return None
    folded_make = fold(make).strip()
    for trim in cfg.factory_trims:
        if fold(trim.make).strip() != folded_make:
            continue
        if trim.models and (model is None or fold(model).strip() not in {fold(m).strip() for m in trim.models}):
            continue
        patterns = [p for p in (compact_pattern(t) for t in trim.tokens) if p is not None]
        for text in texts:
            if text and find_compact(make_stream(text), patterns):
                return f"{trim.make} {', '.join(trim.tokens)} paketi (fabrika çıkışlı LPG)"
    return None


def _removal_follows(stream: Stream, hit: Hit, detector: _Detector) -> bool:
    """'LPG'li idi, söküldü': a removal word shortly after an LPG mention."""
    end = min(len(stream.toks), hit.j + 1 + detector.window)
    return any(stream.toks[k].norm in detector.removal_words for k in range(hit.j + 1, end))


def detect_lpg(
    *,
    fuel: str | None,
    title: str | None,
    description: str | None,
    package_text: str | None,
    make: str | None,
    model: str | None,
    cfg: LpgConfig,
    negation: NegationConfig,
    extras: LpgExtras | None = None,
    context: ContextExtras | None = None,
) -> LpgDecision:
    """Decide the LPG state; unknown for petrol cars yields the question 'LPG var mı / oldu mu?'.

    ``extras``/``context`` come from ``keywords.yaml: extensions`` (defaults otherwise).
    """
    ext = extras or LpgExtras()
    detector = _detector(
        cfg.model_dump_json(),
        negation.model_dump_json(),
        ext.model_dump_json(),
        (context or ContextExtras()).model_dump_json(),
    )
    removed: list[str] = []
    present: list[str] = []
    weak: list[str] = []
    absent: list[str] = []
    for field, text in (("title", title), ("description", description), ("package", package_text)):
        if not text or not text.strip():
            continue
        stream = make_stream(text, (), detector.scanner.context.abbreviations)
        for hit in detector.scanner.scan_stream(stream, field):
            label = f"{_FIELD_TR[field]}: “{hit.text}”"
            if hit.negated:
                if hit.rule.id != "lpg_removed" and hit.reason and hit.reason.startswith("olumsuz"):
                    absent.append(label)
                continue
            if hit.rule.id == "lpg_removed" and not hit.downgraded:
                removed.append(label)
            elif hit.rule.id == "lpg_present" and not hit.downgraded:
                (removed if _removal_follows(stream, hit, detector) else present).append(label)
            else:
                (removed if _removal_follows(stream, hit, detector) else weak).append(label)

    fuel_kind = _fuel_kind(fuel, cfg)
    trim_texts = {"title": title, "package": package_text, "model": model, "description": description}
    trim = _factory_trim(make, model, [trim_texts[f] for f in ext.trim_fields], cfg)

    if removed:
        return LpgDecision(state=LpgState.REMOVED, evidence=removed + present, question=LPG_REMOVED_QUESTION)
    if fuel_kind == "lpg":
        return LpgDecision(state=LpgState.PRESENT, evidence=[f"Yakıt: {fuel}", *present])
    if trim:
        return LpgDecision(state=LpgState.PRESENT, evidence=[trim, *present])
    if present:
        return LpgDecision(state=LpgState.PRESENT, evidence=present)
    if weak:
        return LpgDecision(state=LpgState.UNKNOWN, evidence=weak, question=LPG_QUESTION)
    if fuel_kind in ("petrol", "diesel", "hybrid", "electric"):
        return LpgDecision(state=LpgState.NONE, evidence=[f"Yakıt: {fuel}", *absent])
    evidence = [f"Yakıt: {fuel}"] if fuel and fuel.strip() else ["Yakıt bilgisi yok"]
    return LpgDecision(state=LpgState.UNKNOWN, evidence=evidence + absent, question=LPG_QUESTION)
