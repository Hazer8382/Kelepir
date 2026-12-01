"""Resale ease (spec 6.5). Owner: C (rules).

Factors: tramer ratio, painted/replaced counts, km at resale, fleet/taxi history, colour,
gearbox reputation, family liquidity, owner count -> 'Satış: kolay/orta/zor — engeller: …'.

Score = sum of ``rules.resale.weights`` of the factors that apply (a factor missing from the
weights table falls back to :data:`DEFAULT_WEIGHTS`); ``score <= easy_max`` -> kolay,
``score >= hard_min`` -> zor, else orta. Factors with a positive weight are listed as
"engeller" (``rules.resale.labels`` may override their Turkish text). Weights are low-confidence
defaults (docs/research/damage_expert.json "Resale / price impact": replaced part median -9.6 %,
1-2 painted -3.2 %, roof work -15..-25 %); calibrate from outcomes.
"""

from __future__ import annotations

from typing import Literal

from pydantic import Field

from kelepir.config.schemas import ResaleRules
from kelepir.core.enums import GearboxClass
from kelepir.core.models import FactSheet, KModel, Listing, ModelMatch
from kelepir.rules._config import ResaleOptions
from kelepir.rules._text import contains_phrase
from kelepir.rules.damage import DamageAssessment
from kelepir.rules.labels import ratio_pct_text
from kelepir.rules.tramer import TramerAssessment

DEFAULT_WEIGHTS: dict[str, float] = {
    "x_damage": 1.5,
    "tramer_high": 1.5,
    "tramer_mid": 0.5,
    "painted_many": 1.0,
    "painted_some": 0.3,
    "replaced": 1.0,
    "km_very_high": 1.5,
    "km_high": 0.8,
    "fleet": 0.8,
    "taxi": 2.0,
    "color": 0.5,
    "gearbox_dry_dct": 0.7,
    "liquidity_low": 1.0,
    "liquidity_medium": 0.4,
    "liquidity_very_high": -0.5,
    "owners_many": 0.5,
}

_DEFAULT_LABELS: dict[str, str] = {
    "x_damage": "istisna niteliğinde kusur (direk/arka çamurluk)",
    "tramer_high": "yüksek tramer ({tramer})",
    "tramer_mid": "tramer kaydı ({tramer})",
    "painted_many": "{painted} boyalı parça",
    "painted_some": "{painted} boyalı parça",
    "replaced": "{replaced} değişen parça",
    "km_very_high": "satışta km çok yüksek (~{resale_km} bin)",
    "km_high": "satışta km yüksek (~{resale_km} bin)",
    "fleet": "filo/kiralık geçmişi",
    "taxi": "taksi/ticari geçmişi",
    "color": "az tercih edilen renk ({color})",
    "gearbox_dry_dct": "kuru çift kavramalı şanzıman",
    "liquidity_low": "düşük talep gören model",
    "liquidity_medium": "orta talep gören model",
    "owners_many": "çok sahipli ({owners})",
}


class ResaleAssessment(KModel):
    level: Literal["kolay", "orta", "zor"] = "orta"
    blockers: list[str] = Field(default_factory=list)
    line: str = ""
    # module-internal additions
    score: float = 0.0
    factors: list[str] = Field(default_factory=list)


def _owner_count(facts: FactSheet) -> int | None:
    value = facts.values.get("owner_count")
    try:
        return int(value) if value is not None else None
    except (TypeError, ValueError):
        return None


def _factors(
    listing: Listing,
    facts: FactSheet,
    damage: DamageAssessment,
    tramer: TramerAssessment,
    liquidity: str | None,
    opts: ResaleOptions,
) -> tuple[list[str], dict[str, str]]:
    factors: list[str] = []
    context: dict[str, str] = {}
    if damage.only_x:
        factors.append("x_damage")
    if tramer.known and tramer.ratio_high is not None:
        context["tramer"] = ratio_pct_text(tramer.ratio_high)
        if tramer.ratio_high >= opts.tramer_high:
            factors.append("tramer_high")
        elif tramer.ratio_high >= opts.tramer_mid:
            factors.append("tramer_mid")
    context["painted"] = str(damage.painted_count)
    context["replaced"] = str(damage.replaced_count)
    if damage.painted_count >= 3:
        factors.append("painted_many")
    elif damage.painted_count >= 1:
        factors.append("painted_some")
    if damage.replaced_count >= 1:
        factors.append("replaced")
    if listing.km is not None:
        resale_km = listing.km + opts.holding_km
        context["resale_km"] = str(round(resale_km / 1000))
        if resale_km >= opts.km_very_high:
            factors.append("km_very_high")
        elif resale_km >= opts.km_high:
            factors.append("km_high")
    if facts.fleet_rental is True:
        factors.append("fleet")
    if facts.taxi_commercial is True:
        factors.append("taxi")
    color = listing.color or facts.values.get("color")
    if isinstance(color, str) and any(contains_phrase(color, c) for c in opts.unpopular_colors):
        factors.append("color")
        context["color"] = color
    if listing.gearbox_class is GearboxClass.DCT_DRY:
        factors.append("gearbox_dry_dct")
    if liquidity in ("low", "medium", "very_high"):
        factors.append(f"liquidity_{liquidity}")
    owners = _owner_count(facts)
    if owners is not None and owners >= opts.owners_many:
        factors.append("owners_many")
        context["owners"] = str(owners)
    return factors, context


def assess_resale(
    listing: Listing,
    facts: FactSheet,
    damage: DamageAssessment,
    tramer: TramerAssessment,
    match: ModelMatch | None,
    *,
    liquidity: str | None,
    rules: ResaleRules,
    options: ResaleOptions | None = None,
) -> ResaleAssessment:
    """Resale level and blockers (Turkish line for the report)."""
    opts = options or ResaleOptions()
    factors, context = _factors(listing, facts, damage, tramer, liquidity, opts)
    weights = {**DEFAULT_WEIGHTS, **rules.weights}
    labels = {**_DEFAULT_LABELS, **rules.labels}
    score = sum(weights.get(f, 0.0) for f in factors)
    if score <= rules.easy_max:
        level: Literal["kolay", "orta", "zor"] = "kolay"
    elif score >= rules.hard_min:
        level = "zor"
    else:
        level = "orta"
    blockers: list[str] = []
    for factor in factors:
        if weights.get(factor, 0.0) <= 0:
            continue
        template = labels.get(factor, factor)
        try:
            blockers.append(template.format(**context))
        except (KeyError, IndexError, ValueError):
            blockers.append(template)
    line = f"Satış: {level}"
    if blockers:
        line += " — engeller: " + ", ".join(blockers)
    return ResaleAssessment(level=level, blockers=blockers, line=line, score=round(score, 3), factors=factors)
