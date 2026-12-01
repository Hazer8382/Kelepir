"""Top-level schemas of the content YAML files that other workstreams fill.

| File                          | Owner (fills data)  | Schema              |
|-------------------------------|---------------------|---------------------|
| config/models.yaml            | D model data        | :class:`ModelsFile` |
| config/rules.yaml             | C rules             | :class:`RulesFile`  |
| config/panel_material.yaml    | C rules             | :class:`PanelMaterialFile` |
| config/keywords.yaml          | A normalize         | :class:`KeywordsFile` |
| config/cities.yaml            | B valuation         | :class:`CitiesFile` |
| config/kasko_ratio_prior.yaml | B valuation         | :class:`KaskoRatioPriorFile` |

Design notes (spec 5-6, docs/research/models_shortlist.json):
- Every schema rejects unknown keys. Each file has a free-form ``extensions`` mapping where the
  owner may keep extra data without a schema change (validate it in your own module).
- Defaults equal spec values where the spec fixes a number, so minimal files validate.
- Matching text (tokens, phrases, aliases) is compared after Turkish folding by the consumer
  (``kelepir.normalize.text.fold``); write it naturally in YAML.
"""

from __future__ import annotations

import re
from typing import Any, Literal, Self

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from kelepir.core.enums import (
    Confidence,
    GearboxClass,
    PanelMaterial,
    Part,
    PartStatus,
    SellerType,
    Severity,
    Tier,
)

_KEY_PATTERN = r"^[a-z0-9][a-z0-9_]*$"


class SchemaModel(BaseModel):
    model_config = ConfigDict(extra="forbid")


class YearRange(SchemaModel):
    """Inclusive model-year range; open ends allowed. ``contains(None)`` is False."""

    min: int | None = None
    max: int | None = None

    @model_validator(mode="after")
    def _ordered(self) -> Self:
        if self.min is not None and self.max is not None and self.min > self.max:
            raise ValueError(f"year range min {self.min} > max {self.max}")
        return self

    def contains(self, year: int | None) -> bool:
        if year is None:
            return False
        if self.min is not None and year < self.min:
            return False
        if self.max is not None and year > self.max:
            return False
        return True

    @property
    def is_open(self) -> bool:
        return self.min is None and self.max is None


def _unique(items: list[str], what: str) -> None:
    seen: set[str] = set()
    dupes: set[str] = set()
    for item in items:
        if item in seen:
            dupes.add(item)
        seen.add(item)
    if dupes:
        raise ValueError(f"duplicate {what}: {sorted(dupes)}")


# =========================================================================== models.yaml


class GearboxOption(SchemaModel):
    """One gearbox that existed for a variant in a model-year range (spec 5.3 primary signal)."""

    gearbox: GearboxClass
    years: YearRange = Field(default_factory=YearRange)
    label: str | None = None
    tokens: list[str] = Field(default_factory=list)
    tier: Tier | None = None
    note: str | None = None

    @field_validator("gearbox")
    @classmethod
    def _not_unknown(cls, value: GearboxClass) -> GearboxClass:
        if value is GearboxClass.UNKNOWN:
            raise ValueError("gearbox option cannot be 'unknown'")
        return value


class PriceHint(SchemaModel):
    """Observed asking-price range for a model year (research evidence, TL)."""

    model_year: int
    min_tl: int | None = None
    max_tl: int | None = None
    note: str | None = None
    source: str | None = None


class Variant(SchemaModel):
    """Engine variant of a family with its gearbox options per year range."""

    key: str = Field(pattern=_KEY_PATTERN)
    engine: str
    engine_tokens: list[str] = Field(default_factory=list)
    exclude_tokens: list[str] = Field(default_factory=list)
    fuel: list[str] = Field(default_factory=list)
    power_hp: list[int] = Field(default_factory=list)
    years: YearRange = Field(default_factory=YearRange)
    body: list[str] = Field(default_factory=list)
    gearbox_options: list[GearboxOption] = Field(min_length=1)
    tier: Tier | None = None
    extension_years: list[int] = Field(default_factory=list)
    tsb_type_patterns: list[str] = Field(default_factory=list)
    chronic_issues: list[str] = Field(default_factory=list)
    checklist: list[str] = Field(default_factory=list)
    price_hints: list[PriceHint] = Field(default_factory=list)
    notes: str | None = None

    def options_for_year(self, year: int | None) -> list[GearboxOption]:
        """Gearbox options whose year range contains ``year`` (all options if year unknown)."""
        if year is None:
            return list(self.gearbox_options)
        return [o for o in self.gearbox_options if o.years.is_open or o.years.contains(year)]


class Family(SchemaModel):
    """A model family/generation (e.g. Corolla E210 sedan) with its variants and tier."""

    key: str = Field(pattern=_KEY_PATTERN)
    tier: Tier
    make: str
    model: str
    model_aliases: list[str] = Field(default_factory=list)
    generation: str
    generation_label: str | None = None
    body: list[str] = Field(default_factory=list)
    years: YearRange
    extension_years: list[int] = Field(default_factory=list)
    tsb_brand_codes: list[int] = Field(default_factory=list)
    variants: list[Variant] = Field(min_length=1)
    chronic_issues: list[str] = Field(default_factory=list)
    checklist: list[str] = Field(default_factory=list)
    liquidity: Literal["very_high", "high", "medium", "low"] | None = None
    sources: list[str] = Field(default_factory=list)
    notes: str | None = None

    @model_validator(mode="after")
    def _unique_variants(self) -> Self:
        _unique([v.key for v in self.variants], f"variant keys in family {self.key}")
        return self

    def variant(self, key: str) -> Variant | None:
        return next((v for v in self.variants if v.key == key), None)


class XEntry(SchemaModel):
    """An exclusion (tier X) rule keyed by make/model/engine or gearbox tokens/years."""

    id: str = Field(pattern=_KEY_PATTERN)
    reason: str
    makes: list[str] = Field(default_factory=list)
    models: list[str] = Field(default_factory=list)
    tokens: list[str] = Field(default_factory=list)
    years: YearRange = Field(default_factory=YearRange)
    fuel: list[str] = Field(default_factory=list)
    gearbox_classes: list[GearboxClass] = Field(default_factory=list)


class XSection(SchemaModel):
    """Exclusion list: brands, problem engines (PureTech, THP, H5Ft...), gearboxes, models."""

    brands: list[str] = Field(default_factory=list)
    brand_reason: str = "Marka kapsam dışı (likidite/premium/belirsiz ikinci el)"
    engines: list[XEntry] = Field(default_factory=list)
    gearboxes: list[XEntry] = Field(default_factory=list)
    models: list[XEntry] = Field(default_factory=list)


class ImpossibleCombo(SchemaModel):
    """A combination that never existed (data error; flagged, never silently dropped)."""

    id: str = Field(pattern=_KEY_PATTERN)
    reason: str
    makes: list[str] = Field(default_factory=list)
    models: list[str] = Field(default_factory=list)
    tokens: list[str] = Field(default_factory=list)
    years: YearRange = Field(default_factory=YearRange)
    gearbox_classes: list[GearboxClass] = Field(default_factory=list)
    automatic: bool = False


class ModelsDefaults(SchemaModel):
    unlisted_tier: Tier = Tier.P4


class ModelsFile(SchemaModel):
    """``config/models.yaml``: families (P1-P3), the X section and data-error combinations."""

    version: int = 1
    defaults: ModelsDefaults = Field(default_factory=ModelsDefaults)
    families: list[Family] = Field(default_factory=list)
    x: XSection = Field(default_factory=XSection)
    impossible: list[ImpossibleCombo] = Field(default_factory=list)
    extensions: dict[str, Any] = Field(default_factory=dict)

    @model_validator(mode="after")
    def _unique_keys(self) -> Self:
        _unique([f.key for f in self.families], "family keys")
        x_ids = [e.id for e in (*self.x.engines, *self.x.gearboxes, *self.x.models)]
        _unique(x_ids, "x entry ids")
        _unique([c.id for c in self.impossible], "impossible combo ids")
        return self

    def family(self, key: str) -> Family | None:
        return next((f for f in self.families if f.key == key), None)


# =========================================================================== rules.yaml


class PartRule(SchemaModel):
    """Base severity per status of one part (spec 6.1 table). ``unknown`` = 'belirtilmemiş'."""

    group: Literal["bolt_on", "welded", "structural", "plastic", "glass", "light", "other"]
    statuses: dict[PartStatus, Severity] = Field(default_factory=dict)
    unknown: Severity = Severity.F2
    question: str | None = None

    @field_validator("statuses")
    @classmethod
    def _no_unknown_key(cls, value: dict[PartStatus, Severity]) -> dict[PartStatus, Severity]:
        if PartStatus.UNKNOWN in value:
            raise ValueError("use the 'unknown' field instead of statuses.unknown")
        return value

    def severity_for(self, status: PartStatus) -> Severity | None:
        """Severity of a status; ``None`` when the table does not cover it."""
        if status is PartStatus.UNKNOWN:
            return self.unknown
        return self.statuses.get(status)


class PatternRules(SchemaModel):
    """Cross-part patterns (spec 6.1 'Patterns' and conditional cells)."""

    painted_f1_min: int = 3
    painted_f2_min: int = 5
    replaced_f2_min: int = 3
    same_side_cluster: Severity = Severity.F2
    same_side_cluster_with_structure: Severity = Severity.R
    front_impact_cluster: Severity = Severity.F1
    full_repaint_hood_original: Severity = Severity.F2
    full_repaint_otherwise: Severity = Severity.R
    hail_pdr_roof: Severity = Severity.F2
    glass_roof_replaced: Severity = Severity.F2
    door_replaced_b_pillar_unknown: Severity = Severity.F2
    door_with_pillar_or_sill_work: Severity = Severity.R
    front_fender_replaced_podye_unknown: Severity = Severity.F2
    rear_fender_replaced_c_pillar_clean: Severity = Severity.X
    rear_fender_replaced_otherwise: Severity = Severity.R
    rear_fender_f2_microns: int = 400


class HoodMicronRule(SchemaModel):
    """Hood: R at >= r_min, or >= base+delta_over_base AND >= delta_over_fenders above both
    front fenders; declared original reading in [f2_min, f2_max) -> F2."""

    r_min: int = 250
    delta_over_base: int = 50
    delta_over_fenders: int = 40
    f2_min: int = 160
    f2_max: int = 250


class MicronRules(SchemaModel):
    """Paint micron bands (spec 6.2): factory <= max(factory_floor, base+factory_base_offset)
    (inclusive); then half-open bands local < local_max <= panel < panel_max <= putty < putty_max
    <= heavy (250 -> panel, 400 -> putty, 800 -> heavy)."""

    brand_priors: dict[str, tuple[int, int]] = Field(
        default_factory=lambda: {
            "Toyota": (70, 120),
            "Renault": (100, 145),
            "Dacia": (100, 145),
            "Fiat": (100, 145),
            "Hyundai": (90, 140),
            "Kia": (90, 140),
            "Volkswagen": (120, 180),
            "Skoda": (120, 180),
            "Seat": (120, 180),
            "Audi": (120, 180),
        }
    )
    factory_floor: int = 160
    factory_base_offset: int = 45
    local_max: int = 250
    panel_max: int = 400
    putty_max: int = 800
    sill_factory_max: int = 430
    film_uniform_range: tuple[int, int] = (170, 210)
    hood: HoodMicronRule = Field(default_factory=HoodMicronRule)


class TramerBand(SchemaModel):
    """Tramer ratio band (spec 6.3). ``max_ratio`` is an exclusive upper bound (None = open)."""

    max_ratio: float | None
    severity: Severity
    severity_if_not_bolt_on: Severity | None = None
    label: str
    question: str | None = None


def _default_tramer_bands() -> list[TramerBand]:
    return [
        TramerBand(max_ratio=0.03, severity=Severity.A, label="%3 altı"),
        TramerBand(
            max_ratio=0.10,
            severity=Severity.F1,
            label="%3-10",
            question="PARCA sorgusu ile hangi parçaların ödendiğini kontrol edin.",
        ),
        TramerBand(
            max_ratio=0.25,
            severity=Severity.F2,
            severity_if_not_bolt_on=Severity.F2,
            label="%10-25",
            question="Tramer hangi parçalar için ödendi? (PARCA sorgusu / ekspertiz)",
        ),
        TramerBand(
            max_ratio=None,
            severity=Severity.X,
            severity_if_not_bolt_on=Severity.R,
            label="%25 üstü",
            question="Tramer yalnızca sökülüp takılan parçalar için mi?",
        ),
    ]


class TramerRules(SchemaModel):
    """CPI fallback multipliers (year-end -> Nov 2026 TL) and ratio bands (spec 6.3)."""

    cpi_multipliers: dict[int, float] = Field(
        default_factory=lambda: {
            2019: 10.0,
            2020: 8.9,
            2021: 6.5,
            2022: 3.9,
            2023: 2.4,
            2024: 1.65,
            2025: 1.26,
            2026: 1.0,
        }
    )
    bands: list[TramerBand] = Field(default_factory=_default_tramer_bands)
    min_amount_tl: int = 500

    @field_validator("bands")
    @classmethod
    def _ascending(cls, bands: list[TramerBand]) -> list[TramerBand]:
        bounded = [b.max_ratio for b in bands if b.max_ratio is not None]
        if bounded != sorted(bounded):
            raise ValueError("tramer.bands must be ascending by max_ratio")
        if any(b.max_ratio is None for b in bands[:-1]):
            raise ValueError("only the last tramer band may be open-ended")
        return bands


class ScamRules(SchemaModel):
    """Weighted scam score (spec 6.4): one decisive signal or >= 2 soft signals -> high."""

    decisive_signals: list[str] = Field(
        default_factory=lambda: [
            "deposit_request",
            "foreign_number",
            "external_payment_link",
            "abroad_shipping",
            "safe_deposit",
            "notary_deposit",
        ]
    )
    soft_signals: list[str] = Field(default_factory=list)
    decisive_weight: float = 1.0
    soft_weight: float = 0.5
    high_threshold: float = 1.0
    medium_threshold: float = 0.5


class MotivatedRules(SchemaModel):
    """Motivated-seller score (no price input): signal -> weight; effects on negotiation."""

    signals: dict[str, float] = Field(default_factory=dict)
    negotiation_bonus_pct: float = 2.0
    firm_price_malus_pct: float = 2.0


class ResaleRules(SchemaModel):
    """Resale ease factors (spec 6.5) -> 'Satış: kolay/orta/zor — engeller: ...'."""

    weights: dict[str, float] = Field(default_factory=dict)
    easy_max: float = 1.0
    hard_min: float = 3.0
    labels: dict[str, str] = Field(default_factory=dict)


class F4Rules(SchemaModel):
    """F4 hard filters (spec 0): heavy damage, LPG, taxi/commercial, MA plate, ÖTV, proxy sale."""

    lpg_removed_rejects: bool = True
    otv_exempt_years: int = 5
    taxi_commercial_rejects: bool = True
    fleet_rental_severity: Severity = Severity.F1


def _default_gate_unknown() -> list[Part]:
    return [
        Part.HOOD,
        Part.ROOF,
        Part.PODYE_LEFT,
        Part.PODYE_RIGHT,
        Part.A_PILLAR_LEFT,
        Part.A_PILLAR_RIGHT,
        Part.B_PILLAR_LEFT,
        Part.B_PILLAR_RIGHT,
        Part.C_PILLAR_LEFT,
        Part.C_PILLAR_RIGHT,
    ]


class GateRules(SchemaModel):
    """ALINIR gate (spec 6.6 row 6/7)."""

    must_be_original_or_pdr: list[Part] = Field(default_factory=lambda: [Part.HOOD, Part.ROOF])
    unknown_to_ara: list[Part] = Field(default_factory=_default_gate_unknown)
    require_benzin_for_petrol: bool = True
    min_price_confidence: Confidence = Confidence.MEDIUM


class RulesFile(SchemaModel):
    """``config/rules.yaml``: damage table and F5 parameters (data, not code)."""

    version: int = 1
    parts: dict[Part, PartRule] = Field(default_factory=dict)
    patterns: PatternRules = Field(default_factory=PatternRules)
    microns: MicronRules = Field(default_factory=MicronRules)
    tramer: TramerRules = Field(default_factory=TramerRules)
    scam: ScamRules = Field(default_factory=ScamRules)
    motivated: MotivatedRules = Field(default_factory=MotivatedRules)
    resale: ResaleRules = Field(default_factory=ResaleRules)
    f4: F4Rules = Field(default_factory=F4Rules)
    gate: GateRules = Field(default_factory=GateRules)
    extensions: dict[str, Any] = Field(default_factory=dict)


# =========================================================================== keywords.yaml


class FactMapping(SchemaModel):
    """Fact emitted on a positive (non-negated) hit, e.g. ``{field: heavy_damage, value: true}``."""

    field: str
    value: Any = True


class KeywordRule(SchemaModel):
    """Phrase rule matched on token boundaries with optional suffixes (spec 1.4).

    ``suffixes`` are appended to the last token of each phrase ('' is always allowed).
    ``severity: R`` only for unambiguous positive phrases ('pert kayıtlı').
    """

    id: str = Field(pattern=_KEY_PATTERN)
    phrases: list[str] = Field(min_length=1)
    suffixes: list[str] = Field(default_factory=list)
    severity: Severity | None = None
    negatable: bool = True
    fact: FactMapping | None = None
    question: str | None = None
    note: str | None = None


class NegationConfig(SchemaModel):
    """Negation detection window after a hit ('ağır hasar kaydı yoktur', 'LPG yok')."""

    window_tokens: int = Field(default=4, ge=0, le=10)
    words: list[str] = Field(default_factory=list)
    suffixes: list[str] = Field(default_factory=list)
    phrases: list[str] = Field(default_factory=list)


class GearboxToken(SchemaModel):
    """Accept token; ``hint`` narrows the class (None = 'some real automatic')."""

    token: str
    hint: GearboxClass | None = None


class GearboxTokens(SchemaModel):
    """Gearbox tokens (spec 5.3). ``reject`` = single-clutch AMT tokens."""

    accept: list[GearboxToken] = Field(default_factory=list)
    reject: list[str] = Field(default_factory=list)
    manual: list[str] = Field(default_factory=list)
    weak_automatic: list[str] = Field(default_factory=list)


class LpgTrim(SchemaModel):
    """Factory-LPG trims (e.g. Honda 'Eco'), matched by make + tokens."""

    make: str
    tokens: list[str] = Field(min_length=1)
    models: list[str] = Field(default_factory=list)


class LpgConfig(SchemaModel):
    """LPG cues (spec 5.4): tokens, kit brands, fuel field values, removal phrases."""

    tokens: list[str] = Field(default_factory=list)
    brands: list[str] = Field(default_factory=list)
    fuel_values: list[str] = Field(default_factory=list)
    removed_phrases: list[str] = Field(default_factory=list)
    factory_trims: list[LpgTrim] = Field(default_factory=list)


class TextFix(SchemaModel):
    """Regex fix applied before matching (e.g. ``MULTIDRIVES`` -> ``MULTIDRIVE S``)."""

    pattern: str
    replace: str
    ignore_case: bool = True

    @field_validator("pattern")
    @classmethod
    def _compiles(cls, value: str) -> str:
        try:
            re.compile(value)
        except re.error as exc:
            raise ValueError(f"invalid regex {value!r}: {exc}") from exc
        return value


class KeywordsFile(SchemaModel):
    """``config/keywords.yaml``: keyword groups, negation, gearbox and LPG tokens, text fixes."""

    version: int = 1
    negation: NegationConfig = Field(default_factory=NegationConfig)
    groups: dict[str, list[KeywordRule]] = Field(default_factory=dict)
    gearbox: GearboxTokens = Field(default_factory=GearboxTokens)
    lpg: LpgConfig = Field(default_factory=LpgConfig)
    fixes: list[TextFix] = Field(default_factory=list)
    extensions: dict[str, Any] = Field(default_factory=dict)

    @model_validator(mode="after")
    def _unique_ids(self) -> Self:
        _unique([r.id for rules in self.groups.values() for r in rules], "keyword rule ids")
        return self


# =========================================================================== cities.yaml


class City(SchemaModel):
    """Province (il) with its centroid and distance to the road table's base city."""

    name: str
    plate: int = Field(ge=1, le=81)
    lat: float = Field(ge=35.0, le=43.0)
    lon: float = Field(ge=25.0, le=45.5)
    distance_km: float | None = Field(default=None, ge=0)
    aliases: list[str] = Field(default_factory=list)


class CitiesFile(SchemaModel):
    """``config/cities.yaml``: the 81 provinces (or a subset while being filled)."""

    version: int = 1
    base: str = "Konya"
    cities: list[City] = Field(default_factory=list)
    extensions: dict[str, Any] = Field(default_factory=dict)

    @model_validator(mode="after")
    def _check(self) -> Self:
        _unique([c.name for c in self.cities], "city names")
        _unique([str(c.plate) for c in self.cities], "plate codes")
        if self.cities and self.find(self.base) is None:
            raise ValueError(f"base city {self.base!r} is not in cities")
        return self

    def find(self, name: str | None) -> City | None:
        """Case-insensitive lookup by name or alias (Turkish İ/ı handled minimally)."""
        if not name:
            return None
        wanted = _simple_fold(name)
        for city in self.cities:
            if _simple_fold(city.name) == wanted or wanted in {_simple_fold(a) for a in city.aliases}:
                return city
        return None


_FOLD_TABLE = str.maketrans("İIıŞşĞğÇçÖöÜü", "iiissggccoouu")


def _simple_fold(text: str) -> str:
    return text.strip().translate(_FOLD_TABLE).lower()


# =========================================================================== kasko_ratio_prior.yaml


class RatioPrior(SchemaModel):
    """Ask/K ratio prior for a family (spec 6.5): ratio at ``reference_km``; km slope in K per 10k."""

    ratio_p50: float = Field(gt=0.2, lt=2.0)
    ratio_low: float | None = Field(default=None, gt=0.2, lt=2.0)
    ratio_high: float | None = Field(default=None, gt=0.2, lt=2.0)
    km_slope_per_10k: float = -0.02
    reference_km: int = 100_000
    by_model_year: dict[int, float] = Field(default_factory=dict)
    prior_weight: float = Field(default=8.0, gt=0)
    source: str | None = None

    @model_validator(mode="after")
    def _ordered(self) -> Self:
        if self.ratio_low is not None and self.ratio_low > self.ratio_p50:
            raise ValueError("ratio_low must be <= ratio_p50")
        if self.ratio_high is not None and self.ratio_high < self.ratio_p50:
            raise ValueError("ratio_high must be >= ratio_p50")
        return self


class DamagePriors(SchemaModel):
    """Fixed damage effects (fraction of value) until >= 30 detail rows per family (spec 6.5)."""

    painted_bolt_on: tuple[float, float] = (-0.015, -0.03)
    replaced_bolt_on: tuple[float, float] = (-0.05, -0.10)
    painted_rear_quarter: float = -0.05
    roof_work: tuple[float, float] = (-0.15, -0.25)


class KaskoRatioPriorFile(SchemaModel):
    """``config/kasko_ratio_prior.yaml``: per-family ask/K priors keyed by models.yaml family key."""

    version: int = 1
    default: RatioPrior = Field(default_factory=lambda: RatioPrior(ratio_p50=0.87, ratio_low=0.81, ratio_high=1.08))
    families: dict[str, RatioPrior] = Field(default_factory=dict)
    damage_priors: DamagePriors = Field(default_factory=DamagePriors)
    seller_offsets: dict[SellerType, float] = Field(default_factory=dict)
    extensions: dict[str, Any] = Field(default_factory=dict)

    def for_family(self, family_key: str | None) -> RatioPrior:
        """The family's prior, or the default for unlisted families."""
        if family_key is not None and family_key in self.families:
            return self.families[family_key]
        return self.default


# =========================================================================== panel_material.yaml


class PanelMaterialEntry(SchemaModel):
    """Material overrides for one make/model/generation (aluminium hoods etc.)."""

    make: str
    model: str | None = None
    generation: str | None = None
    years: YearRange = Field(default_factory=YearRange)
    panels: dict[Part, PanelMaterial] = Field(default_factory=dict)


def _default_materials() -> dict[Part, PanelMaterial]:
    return {
        Part.FRONT_BUMPER: PanelMaterial.PLASTIC,
        Part.REAR_BUMPER: PanelMaterial.PLASTIC,
        Part.WINDSHIELD: PanelMaterial.GLASS,
        Part.GLASS_ROOF: PanelMaterial.GLASS,
        Part.HEADLIGHT_LEFT: PanelMaterial.PLASTIC,
        Part.HEADLIGHT_RIGHT: PanelMaterial.PLASTIC,
    }


class PanelMaterialFile(SchemaModel):
    """``config/panel_material.yaml``. Parts not listed anywhere default to steel."""

    version: int = 1
    default: dict[Part, PanelMaterial] = Field(default_factory=_default_materials)
    models: list[PanelMaterialEntry] = Field(default_factory=list)
    extensions: dict[str, Any] = Field(default_factory=dict)

    def material_for(
        self,
        part: Part,
        *,
        make: str | None = None,
        model: str | None = None,
        generation: str | None = None,
        year: int | None = None,
    ) -> PanelMaterial:
        """Most specific matching entry wins; then ``default``; else steel."""
        best: tuple[int, PanelMaterial] | None = None
        for entry in self.models:
            if part not in entry.panels:
                continue
            if make is None or _simple_fold(entry.make) != _simple_fold(make):
                continue
            score = 1
            if entry.model is not None:
                if model is None or _simple_fold(entry.model) != _simple_fold(model):
                    continue
                score += 1
            if entry.generation is not None:
                if generation is None or _simple_fold(entry.generation) != _simple_fold(generation):
                    continue
                score += 1
            if not entry.years.is_open:
                if not entry.years.contains(year):
                    continue
                score += 1
            if best is None or score > best[0]:
                best = (score, entry.panels[part])
        if best is not None:
            return best[1]
        return self.default.get(part, PanelMaterial.STEEL)
