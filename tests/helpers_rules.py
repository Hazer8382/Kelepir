"""Builders shared by the rules tests (owner: C). Not a test module (no ``test_`` prefix)."""

from __future__ import annotations

from datetime import datetime
from pathlib import Path
from typing import Any

import yaml

from kelepir.config.loader import load_panel_material, load_rules, load_settings
from kelepir.config.schemas import ModelsFile, PanelMaterialFile, RulesFile
from kelepir.config.settings import Settings
from kelepir.core.enums import (
    DIAGRAM_PARTS,
    Category,
    Confidence,
    FactSource,
    GearboxClass,
    ListingSource,
    LpgState,
    Part,
    PartStatus,
    PriceStatus,
    SellerType,
    Stage,
    Tier,
    Visibility,
)
from kelepir.core.models import (
    DamagePart,
    EkspertizInfo,
    EvaluationContext,
    Fact,
    FactSheet,
    FairValue,
    FilterResult,
    KeywordHit,
    Listing,
    ModelMatch,
    Negotiation,
    PriceInfo,
)
from kelepir.core.timeutil import tr_tz

CONFIG_DIR = Path(__file__).resolve().parents[1] / "tests" / "fixtures" / "config_ref"
AS_OF = datetime(2026, 12, 3, 10, 0, tzinfo=tr_tz())

# Small inline catalog (workstream D fills the real config/models.yaml in parallel).
MODELS_YAML = """
defaults: {unlisted_tier: P4}
families:
  - key: corolla_e210_sedan
    tier: P1
    make: Toyota
    model: Corolla
    generation: E210
    body: [sedan]
    years: {min: 2019, max: 2025}
    liquidity: very_high
    variants:
      - key: hybrid_18
        engine: "1.8 Hybrid"
        engine_tokens: ["1.8 hybrid"]
        fuel: [hibrit]
        gearbox_options: [{gearbox: e_cvt}]
      - key: mds_16
        engine: "1.6"
        gearbox_options:
          - {gearbox: cvt, years: {min: 2019, max: 2020}}
          - {gearbox: manual}
  - key: megane_4_hb_x
    tier: X
    make: Renault
    model: Megane
    generation: "4"
    years: {min: 2016, max: 2020}
    variants:
      - key: tce_12
        engine: "1.2 TCe"
        gearbox_options: [{gearbox: dct_dry}]
  - key: egea_sedan
    tier: P2
    make: Fiat
    model: Egea
    generation: phase1
    years: {min: 2016, max: 2025}
    liquidity: high
    variants:
      - key: mjet_16
        engine: "1.6 Multijet"
        gearbox_options:
          - {gearbox: dct_dry, years: {min: 2016, max: 2020}}
          - {gearbox: torque_converter, years: {min: 2021, max: 2021}, tier: X}
x:
  brands: [Jeep, Chevrolet, "Alfa Romeo"]
  brand_reason: "marka kapsam dışı"
  engines:
    - {id: thp_16, reason: "1.6 THP motor: zincir ve yakıt pompası sorunları",
       makes: [Peugeot, Citroen, Mini, DS], tokens: ["1.6 thp", "thp"]}
    - {id: puretech_12, reason: "1.2 PureTech: yağ içinde çalışan triger kayışı",
       makes: [Peugeot, Citroen, Opel], tokens: ["1.2 puretech", "puretech"]}
    - {id: h5ft_12_tce, reason: "1.2 TCe (H5Ft) yağ eksiltme riski", makes: [Renault, Dacia, Nissan],
       tokens: ["1.2 tce", "1.2 dig-t"], years: {min: 2012, max: 2019}}
  gearboxes:
    - {id: powershift, reason: "Ford PowerShift şanzıman", tokens: [powershift, pws]}
    - {id: multitronic, reason: "Audi multitronic CVT", makes: [Audi], gearbox_classes: [cvt]}
  models:
    - {id: megane_3, reason: "Megane 3: önceki nesil", makes: [Renault], models: [Megane], years: {max: 2015}}
"""


def models_catalog() -> ModelsFile:
    return ModelsFile.model_validate(yaml.safe_load(MODELS_YAML))


def real_settings() -> Settings:
    return load_settings(CONFIG_DIR / "settings.yaml")


def real_rules() -> RulesFile:
    return load_rules(cfg_dir=CONFIG_DIR)


def real_materials() -> PanelMaterialFile:
    return load_panel_material(cfg_dir=CONFIG_DIR)


def cash_price(cash: int | None, status: PriceStatus = PriceStatus.NAKIT, amount: int | None = None) -> PriceInfo:
    if status is PriceStatus.KDV_HARIC and amount is not None and cash is None:
        cash = round(amount * 1.2)
    return PriceInfo(
        raw=f"{amount or cash} TL" if (amount or cash) else None,
        status=status,
        amount=amount if amount is not None else cash,
        cash=cash if status.enters_band else None,
    )


def make_listing(**overrides: Any) -> Listing:
    data: dict[str, Any] = {
        "id": 1,
        "source": ListingSource.USER,
        "source_listing_id": "test-1",
        "visibility": Visibility.USER_SUBMITTED,
        "title": "Toyota Corolla 1.8 Hybrid Dream",
        "make": "Toyota",
        "model": "Corolla",
        "engine_text": "1.8 Hybrid",
        "package_text": "Dream",
        "fuel": "Hibrit",
        "gearbox_raw": "Otomatik",
        "gearbox_class": GearboxClass.E_CVT,
        "model_year": 2020,
        "km": 120_000,
        "color": "Beyaz",
        "city": "Konya",
        "seller_type": SellerType.PRIVATE,
        "price": cash_price(1_150_000),  # within the budget (calibration principle 1)
        "family_key": "corolla_e210_sedan",
    }
    data.update(overrides)
    return Listing(**data)


def dp(
    part: Part,
    status: PartStatus = PartStatus.ORIGINAL,
    *,
    microns: int | None = None,
    source: FactSource = FactSource.LISTING,
    confidence: float = 1.0,
) -> DamagePart:
    return DamagePart(part=part, status=status, microns=microns, source=source, confidence=confidence)


def diagram(source: FactSource = FactSource.LISTING, **statuses: PartStatus) -> dict[Part, DamagePart]:
    """The 13 diagram parts, original unless overridden by ``part_name=status``."""
    parts = {p: dp(p, source=source) for p in DIAGRAM_PARTS}
    for name, status in statuses.items():
        part = Part(name)
        parts[part] = dp(part, status, source=source)
    return parts


def sheet(*parts: DamagePart, **kwargs: Any) -> FactSheet:
    """FactSheet from explicit parts (hood/roof are NOT added automatically)."""
    return FactSheet(damage={p.part: p for p in parts}, **kwargs)


def with_parts(base: dict[Part, DamagePart], *parts: DamagePart) -> dict[Part, DamagePart]:
    out = dict(base)
    for p in parts:
        out[p.part] = p
    return out


def clean_facts(**kwargs: Any) -> FactSheet:
    """Diagram all original, heavy damage = Hayır, an ekspertiz report present (the usual clean
    listing; decision K12 needs report evidence for ALINIR). Pass ``ekspertiz=None`` for a
    listing without a report."""
    data: dict[str, Any] = {"damage": diagram(), "heavy_damage": False, "ekspertiz": EkspertizInfo(present=True)}
    data.update(kwargs)
    return FactSheet(**data)


def report_fact(evidence: str = "ekspertiz raporu (test)") -> Fact:
    """An ekspertiz document fact (source report): report evidence for decision K12."""
    return Fact(field="ekspertiz", value=EkspertizInfo(present=True).to_jsonable(), source=FactSource.REPORT,
                evidence=evidence)


def provenance(*facts: Fact) -> dict[str, list[Fact]]:
    out: dict[str, list[Fact]] = {}
    for fact in facts:
        out.setdefault(fact.field, []).append(fact)
    return out


def fair_value(p50: int, *, confidence: Confidence = Confidence.MEDIUM, k: int | None = 1_450_000, n: int = 12) -> FairValue:
    return FairValue(
        p25=round(p50 * 0.94), p50=p50, p75=round(p50 * 1.06), n=n, confidence=confidence, method="test", k=k
    )


def negotiation(p: float | None) -> Negotiation:
    return Negotiation(prior_pct=6.5, prior_range_pct=(5.0, 8.0), floor_pct=2.0, p_final_le_budget=p,
                       budget=1_150_000)


def corolla_match(tier: Tier = Tier.P1, **overrides: Any) -> ModelMatch:
    data: dict[str, Any] = {
        "family_key": "corolla_e210_sedan",
        "variant_key": "hybrid_18",
        "tier": tier,
        "make": "Toyota",
        "model": "Corolla",
        "generation": "E210",
        "gearbox_options": [GearboxClass.E_CVT],
        "confidence": Confidence.HIGH,
    }
    data.update(overrides)
    return ModelMatch(**data)


def kw(group: str, keyword_id: str, text: str, *, severity: Any = None, negated: bool = False,
       question: str | None = None) -> KeywordHit:
    return KeywordHit(keyword_id=keyword_id, group=group, severity=severity, matched_text=text, negated=negated,
                      question=question)


def context(
    *,
    listing: Listing | None = None,
    facts: FactSheet | None = None,
    p50: int | None = 1_350_000,
    confidence: Confidence = Confidence.MEDIUM,
    k: int | None = 1_450_000,
    p_budget: float | None = 0.9,
    distance_km: float | None = 0.0,
    tier: Tier = Tier.P1,
    filter_result: FilterResult | None = None,
    match: ModelMatch | None = None,
    **overrides: Any,
) -> EvaluationContext:
    lst = listing or make_listing()
    data: dict[str, Any] = {
        "listing": lst,
        "facts": facts if facts is not None else clean_facts(),
        "model_match": match if match is not None else corolla_match(tier),
        "filter_result": filter_result or FilterResult.ok(tier=tier),
        "fair_value": fair_value(p50, confidence=confidence, k=k) if p50 is not None else None,
        "negotiation": negotiation(p_budget) if p_budget is not None else None,
        "distance_km": distance_km,
        "user_sent": True,
        "stage": Stage.QUICK,
        "as_of": AS_OF,
    }
    data.update(overrides)
    return EvaluationContext(**data)


__all__ = [
    "AS_OF",
    "CONFIG_DIR",
    "Category",
    "LpgState",
    "clean_facts",
    "cash_price",
    "context",
    "corolla_match",
    "diagram",
    "dp",
    "fair_value",
    "kw",
    "make_listing",
    "models_catalog",
    "negotiation",
    "provenance",
    "real_materials",
    "real_rules",
    "real_settings",
    "report_fact",
    "sheet",
    "with_parts",
]
