"""Validated ``extensions:`` section of config/rules.yaml (owner C).

The shared RulesFile schema (kelepir.config.schemas) keeps a free-form ``extensions`` mapping
for owner-specific data. Workstream C stores a few extra knobs there and validates them here
(unknown keys are errors, so YAML typos surface instead of being ignored).
"""

from __future__ import annotations

from typing import Literal, Self

from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator

from kelepir.config.schemas import RulesFile
from kelepir.core.enums import FactSource, Part, Severity, Tier
from kelepir.core.errors import ConfigError

# docs/contracts.md section 3: image-read facts below this confidence count as unknown on
# hard-rule parts (same default as kelepir.ai.facts.LOW_CONFIDENCE, which rules cannot import).
LOW_CONFIDENCE = 0.6


class _Section(BaseModel):
    model_config = ConfigDict(extra="forbid")


class DamageOptions(_Section):
    """Damage-engine knobs that the shared schema does not cover."""

    count_local_paint: bool = True
    report_sources: list[FactSource] = Field(
        default_factory=lambda: [FactSource.REPORT, FactSource.CORPORATE_JSON]
    )
    low_confidence: float = Field(default=LOW_CONFIDENCE, ge=0.0, le=1.0)
    low_reading_abs: int = 60
    low_reading_below_base: int = 40
    # User decision U4 (docs/decisions.md): a replaced door next to a same-side sill that is only
    # painted (paint, local paint, putty, PDR, refit) asks whether the podye was repaired instead
    # of rejecting; sill cut/weld/replace/straighten and any pillar work stay R.
    door_sill_paint_severity: Severity = Severity.F2
    # U15 (2026-11-30): a largely painted/replaced body is hidden (R) for every model.
    hide_worked_min: int = Field(default=5, ge=2, le=13)  # painted + local + replaced body panels
    hide_replaced_min: int = Field(default=3, ge=2, le=13)  # replaced body panels, doors included


class ResaleOptions(_Section):
    """Resale-ease knobs (spec 6.5): km at resale, colours, tramer and owner limits."""

    holding_km: int = Field(default=45_000, ge=0)
    km_high: int = 150_000
    km_very_high: int = 200_000
    tramer_mid: float = 0.03
    tramer_high: float = 0.10
    owners_many: int = 3
    unpopular_colors: list[str] = Field(
        default_factory=lambda: ["sarı", "yeşil", "turuncu", "mor", "pembe", "kahverengi", "bordo", "altın"]
    )


class MotivatedOptions(_Section):
    """Motivated-seller knobs (spec 6.4)."""

    long_listed_days: int = 30
    max_price_cuts: int = 3
    default_weight: float = 0.5


def _default_structured_parts() -> list[Part]:
    return [Part.HOOD, Part.ROOF, Part.A_PILLAR_LEFT, Part.A_PILLAR_RIGHT, Part.B_PILLAR_LEFT, Part.B_PILLAR_RIGHT]


class GateOptions(_Section):
    """ALINIR gate knobs beyond the shared ``gate`` schema (decisions of 2026-11-30)."""

    # K12 (plan: 'ekspertiz yoksa 📞 ARA'): ALINIR needs report evidence - an ekspertiz document
    # (PDF / report images / a corporate platform's report document) or structured inspection
    # data of a corporate platform that covers ``structured_parts``.
    require_report: bool = True
    document_sources: list[FactSource] = Field(
        default_factory=lambda: [FactSource.REPORT, FactSource.CORPORATE_JSON]
    )
    structured_sources: list[FactSource] = Field(
        default_factory=lambda: [FactSource.CORPORATE_JSON, FactSource.REPORT]
    )
    structured_parts: list[Part] = Field(default_factory=_default_structured_parts)
    # A stored reserved/sold badge (Otokoç 'Rezerve Edildi', Toyota 'Rezerve'/'Satıldı') blocks
    # ALINIR with the question 'Araç hâlâ satışta mı?'.
    reserved_blocks_alinir: bool = True
    # U18 (2026-11-30, partly supersedes K12): a missing report no longer blocks ALINIR when hood,
    # roof and pillars are known clean from the listing (diagram/description); the first action is
    # then '📄 Ekspertiz raporu iste'. Unknown hood/roof/pillar status keeps the report question F2.
    report_optional_when_listing_clean: bool = True


class GenerationOptions(_Section):
    """K3: the price is a refuting generation signal (spec 10 'CLIO 1.2 TCE EDC 2025 @ 950k')."""

    price_refute_r: float = Field(default=-0.20, le=0.0)  # r at or below this asks for the generation
    year_window: int = Field(default=1, ge=0, le=3)  # another generation / X entry within +- years


def _default_tier_shift() -> dict[Tier, float]:
    # Decision P10 (2026-11-30): the 'Dikkat' group and unlisted models only when very cheap
    # (every edge 12 points stricter: ✅ only at -15 %).
    return {Tier.P3: -0.12, Tier.P4: -0.12}


class BandOptions(_Section):
    """U17 (2026-11-30) price bands. ``r = cash / market ask - 1`` (fractions; the market is the
    typical asking price of comparable listings, never lowered by a private-seller discount).

    ⭐ FIRSAT ``r <= firsat_max`` (confidence >= medium) · ✅ ALINIR ``<= alinir_max`` · 📞 ARA
    ``<= ara_max`` ('ara, teklif ver') · 📞 ARA (low priority) ``<= ara_low_max`` only for
    ``ara_low_tiers`` · ❌ above. Tiers outside the user's list move every edge by ``tier_shift``
    (negative = must be cheaper). The distance term makes r look ``min(distance pp,
    max_distance_pp)`` points dearer (never shown). With a low price confidence ✅/⭐ are never
    given on price alone (📞 'fiyatı teyit et') and the upper edges widen by
    ``low_confidence_widen``; a listing within ``edge_tolerance`` above an edge takes the better
    band only when everything else is clean. ⚠️ RİSKLİ AMA UCUZ: only-X defects and the price at
    least ``-risky_cheap_r`` under the clean market (U15)."""

    firsat_max: float = Field(default=-0.08, le=0.0)
    alinir_max: float = Field(default=-0.03, le=0.0)
    ara_max: float = 0.05
    ara_low_max: float = 0.10
    ara_low_tiers: list[Tier] = Field(default_factory=lambda: [Tier.P1, Tier.P2])
    tier_shift: dict[Tier, float] = Field(default_factory=_default_tier_shift)
    max_distance_pp: float = Field(default=2.0, ge=0.0, le=6.0)
    low_confidence_widen: float = Field(default=0.025, ge=0.0, le=0.05)
    edge_tolerance: float = Field(default=0.01, ge=0.0, le=0.03)
    risky_cheap_r: float = Field(default=-0.15, le=0.0)

    @model_validator(mode="after")
    def _ordered(self) -> Self:
        if not (self.firsat_max < self.alinir_max < self.ara_max < self.ara_low_max):
            raise ValueError("bands: firsat_max < alinir_max < ara_max < ara_low_max olmalı")
        if any(value > 0 for value in self.tier_shift.values()):
            raise ValueError("bands.tier_shift: kaydırma negatif (daha sıkı) olmalı")
        return self

    def shift_for(self, tier: Tier | None) -> float:
        """Edge shift of a tier (fraction <= 0); tier X never reaches F5 (treated as P4)."""
        key = Tier.P4 if tier in (None, Tier.X) else tier
        return float(self.tier_shift.get(key, 0.0))


class OlurOptions(_Section):
    """U19 'olur ihtimali' (0-100) weights: points added to ``base``. 🟢 >= ``green_min``,
    🟡 >= ``yellow_min``, 🔴 below. Condition = ``condition_max`` minus painted/replaced panels."""

    base: int = 40
    favourite: int = 20
    condition_max: int = 25
    per_painted: int = 3
    per_replaced: int = 6
    open_item: int = 3
    open_items_max: int = 9
    hood_roof_unknown: int = 8
    tramer_mid: int = 3  # 3-10 % of K (a favourite's bolt-on tramer up to 10 % costs nothing)
    tramer_high: int = 8  # above 10 %
    tramer_straddle: int = 3  # claim year unknown, the ratio straddles bands
    band_points: dict[str, int] = Field(
        default_factory=lambda: {"firsat": 20, "alinir": 15, "ara": 8, "ara_dusuk": 0, "alinmaz": -35}
    )
    low_confidence_band_cap: int = 8  # an unconfirmed price never adds more than this
    budget_tight: int = 10  # P(final <= budget) in 0.2-0.5
    budget_out: int = 30  # P < 0.2
    km_low: int = 80_000
    km_low_bonus: int = 3
    km_high: int = 150_000
    km_high_points: int = 5
    km_very_high: int = 200_000
    km_very_high_points: int = 10
    green_min: int = Field(default=70, ge=0, le=100)
    yellow_min: int = Field(default=40, ge=0, le=100)

    @model_validator(mode="after")
    def _levels(self) -> Self:
        if self.yellow_min > self.green_min:
            raise ValueError("olur: yellow_min, green_min'den büyük olamaz")
        return self


class CalibrationOptions(_Section):
    """The user's calibration answers (docs/kullanici-kalibrasyon.md, 2026-11-30) and the main
    session's decisions on them."""

    # Principle 1 'budget is the main cap' (decision P7): ✅/⭐ only when the asking price itself is
    # within the budget (a favourite's ceiling); above it at most 📞 'ara, teklif ver' while
    # negotiation can still reach the budget.
    alinir_needs_ask_in_budget: bool = True
    # Tramer ratio without the CPI uplift and without the claim-year straddle (amount / current
    # kasko): 'all' (main session decision: the user reads tramer amounts nominally, calibration
    # #9 Civic and #11 Egea E-torQ), 'favourites' (only U19 favourites), 'none' (spec 6.3).
    tramer_nominal: Literal["favourites", "all", "none"] = "all"
    # U26 (2026-11-30): a confidently read km above this hides the car (every model, favourites too;
    # exactly the limit passes). A km read from free text (alert mail) or an implausible km is asked.
    km_hide_above: int | None = Field(default=200_000, gt=0)
    # U26 correction: the Corolla 1.8 Hybrid families keep their favourite km ceiling (220,000,
    # above it a visible ❌) instead of the 200,000 hide.
    km_hide_exempt_families: list[str] = Field(
        default_factory=lambda: ["corolla_e210_sedan_hybrid", "corolla_e210_hb_ts_hybrid"]
    )


class RulesExtensions(_Section):
    damage: DamageOptions = Field(default_factory=DamageOptions)
    resale: ResaleOptions = Field(default_factory=ResaleOptions)
    motivated: MotivatedOptions = Field(default_factory=MotivatedOptions)
    gate: GateOptions = Field(default_factory=GateOptions)
    generation: GenerationOptions = Field(default_factory=GenerationOptions)
    bands: BandOptions = Field(default_factory=BandOptions)
    olur: OlurOptions = Field(default_factory=OlurOptions)
    calibration: CalibrationOptions = Field(default_factory=CalibrationOptions)


def _error_text(location: tuple[int | str, ...], message: str) -> str:
    return f"{'.'.join(str(p) for p in location)}: {message}"


def rules_extensions(rules: RulesFile) -> RulesExtensions:
    """Parse ``rules.extensions``; invalid content raises :class:`ConfigError`."""
    try:
        return RulesExtensions.model_validate(rules.extensions or {})
    except ValidationError as exc:
        details = "; ".join(_error_text(err["loc"], err["msg"]) for err in exc.errors())
        raise ConfigError(f"config/rules.yaml extensions geçersiz: {details}") from None
