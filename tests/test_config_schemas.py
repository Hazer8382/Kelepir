"""Content-file schemas (config/schemas.py) and the placeholder YAML files."""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml
from pydantic import ValidationError

from kelepir.config import loader
from kelepir.config.schemas import (
    CitiesFile,
    KaskoRatioPriorFile,
    KeywordsFile,
    ModelsFile,
    PanelMaterialFile,
    RulesFile,
    YearRange,
)
from kelepir.core.enums import GearboxClass, PanelMaterial, Part, PartStatus, Severity, Tier

CONFIG_DIR = Path(__file__).resolve().parents[1] / "tests" / "fixtures" / "config_ref"

FAMILY_YAML = """
families:
  - key: egea_sedan
    tier: P1
    make: Fiat
    model: Egea
    generation: phase1
    body: [sedan]
    years: {min: 2016, max: 2025}
    tsb_brand_codes: [100]
    variants:
      - key: mjet_16
        engine: "1.6 Multijet"
        engine_tokens: ["1.6 multijet", "1.6 m.jet"]
        fuel: [dizel]
        years: {min: 2016, max: 2025}
        gearbox_options:
          - {gearbox: dct_dry, years: {min: 2016, max: 2020}, label: "120 DCT", tier: P2}
          - {gearbox: dct_dry, years: {min: 2022, max: 2025}, label: "130 DCT"}
          - {gearbox: manual}
        price_hints:
          - {model_year: 2022, min_tl: 980000, max_tl: 1100000, source: "otokoc 2026-11"}
x:
  brands: [Jeep]
  engines:
    - {id: puretech_12, reason: "1.2 PureTech", makes: [Peugeot], tokens: ["1.2 puretech"]}
  gearboxes:
    - {id: powershift, reason: "PowerShift", tokens: [powershift]}
impossible:
  - {id: egea_2021_auto, reason: "2021 otomatik Egea yok", makes: [Fiat], models: [Egea],
     years: {min: 2021, max: 2021}, automatic: true}
"""


def test_placeholder_files_validate() -> None:
    """The real config files (placeholders now, filled by other workstreams) must validate."""
    loader.load_models(cfg_dir=CONFIG_DIR)
    loader.load_rules(cfg_dir=CONFIG_DIR)
    loader.load_keywords(cfg_dir=CONFIG_DIR)
    loader.load_cities(cfg_dir=CONFIG_DIR)
    loader.load_kasko_prior(cfg_dir=CONFIG_DIR)
    loader.load_panel_material(cfg_dir=CONFIG_DIR)


def test_year_range() -> None:
    r = YearRange(min=2019, max=2022)
    assert r.contains(2019) and r.contains(2022) and not r.contains(2023)
    assert not r.contains(None)
    assert YearRange(min=2020).contains(2030) and YearRange().is_open
    with pytest.raises(ValidationError):
        YearRange(min=2022, max=2019)


def test_models_file_family() -> None:
    models = ModelsFile.model_validate(yaml.safe_load(FAMILY_YAML))
    family = models.family("egea_sedan")
    assert family is not None and family.tier is Tier.P1
    variant = family.variant("mjet_16")
    assert variant is not None
    assert [o.label for o in variant.options_for_year(2018)] == ["120 DCT", None]
    assert [o.gearbox for o in variant.options_for_year(2021)] == [GearboxClass.MANUAL]
    assert len(variant.options_for_year(None)) == 3
    assert models.x.brands == ["Jeep"] and models.impossible[0].automatic
    assert models.defaults.unlisted_tier is Tier.P4


def test_models_file_rejects_bad_data() -> None:
    data = yaml.safe_load(FAMILY_YAML)
    dup = {"families": [data["families"][0], data["families"][0]]}
    with pytest.raises(ValidationError, match="duplicate family keys"):
        ModelsFile.model_validate(dup)
    bad_variant = yaml.safe_load(FAMILY_YAML)
    bad_variant["families"][0]["variants"].append(bad_variant["families"][0]["variants"][0])
    with pytest.raises(ValidationError, match="duplicate variant keys"):
        ModelsFile.model_validate(bad_variant)
    unknown_gb = yaml.safe_load(FAMILY_YAML)
    unknown_gb["families"][0]["variants"][0]["gearbox_options"] = [{"gearbox": "unknown"}]
    with pytest.raises(ValidationError):
        ModelsFile.model_validate(unknown_gb)
    bad_key = yaml.safe_load(FAMILY_YAML)
    bad_key["families"][0]["key"] = "Egea Sedan"
    with pytest.raises(ValidationError):
        ModelsFile.model_validate(bad_key)
    extra = yaml.safe_load(FAMILY_YAML)
    extra["families"][0]["colour"] = "white"
    with pytest.raises(ValidationError):
        ModelsFile.model_validate(extra)


def test_rules_file() -> None:
    rules = RulesFile.model_validate(
        {
            "parts": {
                "hood": {
                    "group": "bolt_on",
                    "statuses": {"original": "A", "pdr": "F1", "removed_refitted": "F2",
                                 "local_painted": "R", "painted": "R", "replaced": "R"},
                    "unknown": "F2",
                    "question": "Kaput orijinal mi?",
                },
                "front_bumper": {"group": "plastic", "unknown": "A"},
            }
        }
    )
    hood = rules.parts[Part.HOOD]
    assert hood.severity_for(PartStatus.PAINTED) is Severity.R
    assert hood.severity_for(PartStatus.UNKNOWN) is Severity.F2
    assert hood.severity_for(PartStatus.WELDED) is None
    assert rules.parts[Part.FRONT_BUMPER].severity_for(PartStatus.UNKNOWN) is Severity.A
    assert [b.max_ratio for b in rules.tramer.bands] == [0.03, 0.10, 0.25, None]
    assert rules.tramer.cpi_multipliers[2020] == pytest.approx(8.9)
    assert rules.microns.factory_floor == 160 and rules.microns.hood.r_min == 250
    assert rules.gate.must_be_original_or_pdr == [Part.HOOD, Part.ROOF]
    with pytest.raises(ValidationError):
        RulesFile.model_validate({"parts": {"hood": {"group": "bolt_on", "statuses": {"unknown": "F2"}}}})
    with pytest.raises(ValidationError):
        RulesFile.model_validate({"parts": {"kaput": {"group": "bolt_on"}}})
    with pytest.raises(ValidationError, match="ascending"):
        RulesFile.model_validate({"tramer": {"bands": [
            {"max_ratio": 0.2, "severity": "A", "label": "a"},
            {"max_ratio": 0.1, "severity": "F1", "label": "b"},
        ]}})


def test_keywords_file() -> None:
    kw = KeywordsFile.model_validate(
        {
            "negation": {"window_tokens": 4, "words": ["yok", "değildir"], "suffixes": ["sız", "siz"]},
            "groups": {
                "heavy_damage": [
                    {"id": "pert_kayitli", "phrases": ["pert kayıtlı"], "severity": "R",
                     "fact": {"field": "heavy_damage", "value": True}},
                    {"id": "pert", "phrases": ["pert"], "suffixes": ["li", "lik"], "severity": "F2"},
                ],
            },
            "gearbox": {"accept": [{"token": "e-CVT", "hint": "e_cvt"}, {"token": "EDC"}], "reject": ["M/M"]},
            "lpg": {"tokens": ["lpg"], "factory_trims": [{"make": "Honda", "tokens": ["eco"]}]},
            "fixes": [{"pattern": r"MULTIDRIVES\b", "replace": "MULTIDRIVE S"}],
        }
    )
    assert kw.groups["heavy_damage"][0].fact is not None
    assert kw.gearbox.accept[1].hint is None
    dup = {"groups": {"a": [{"id": "x", "phrases": ["p"]}], "b": [{"id": "x", "phrases": ["q"]}]}}
    with pytest.raises(ValidationError, match="duplicate keyword rule ids"):
        KeywordsFile.model_validate(dup)
    with pytest.raises(ValidationError, match="invalid regex"):
        KeywordsFile.model_validate({"fixes": [{"pattern": "([", "replace": ""}]})
    with pytest.raises(ValidationError):
        KeywordsFile.model_validate({"groups": {"a": [{"id": "x", "phrases": []}]}})


def test_cities_file() -> None:
    cities = CitiesFile.model_validate(
        {
            "base": "Konya",
            "cities": [
                {"name": "Konya", "plate": 42, "lat": 37.87, "lon": 32.48, "distance_km": 0},
                {"name": "İstanbul", "plate": 34, "lat": 41.01, "lon": 28.98, "aliases": ["istanbul"]},
                {"name": "Iğdır", "plate": 76, "lat": 39.92, "lon": 44.04},
            ],
        }
    )
    assert cities.find("konya").plate == 42  # type: ignore[union-attr]
    assert cities.find("ISTANBUL").plate == 34  # type: ignore[union-attr]
    assert cities.find("igdir").plate == 76  # type: ignore[union-attr]
    assert cities.find("Ankara") is None and cities.find(None) is None
    with pytest.raises(ValidationError, match="base city"):
        CitiesFile.model_validate({"base": "Konya", "cities": [{"name": "Ankara", "plate": 6, "lat": 39.9, "lon": 32.8}]})
    with pytest.raises(ValidationError):
        CitiesFile.model_validate({"cities": [{"name": "X", "plate": 99, "lat": 39.0, "lon": 32.0}]})


def test_kasko_ratio_prior() -> None:
    prior = KaskoRatioPriorFile.model_validate(
        {"families": {"corolla_e210_sedan": {"ratio_p50": 0.80, "ratio_low": 0.70, "ratio_high": 0.85}}}
    )
    assert prior.for_family("corolla_e210_sedan").ratio_p50 == pytest.approx(0.80)
    assert prior.for_family("unknown_family").ratio_p50 == pytest.approx(0.87)
    assert prior.for_family(None) is prior.default
    assert prior.damage_priors.painted_rear_quarter == pytest.approx(-0.05)
    with pytest.raises(ValidationError):
        KaskoRatioPriorFile.model_validate({"families": {"x": {"ratio_p50": 0.8, "ratio_low": 0.9}}})


def test_panel_material_lookup() -> None:
    pm = PanelMaterialFile.model_validate(
        {
            "models": [
                {"make": "Volkswagen", "panels": {"hood": "steel"}},
                {"make": "Volkswagen", "model": "Passat", "years": {"min": 2015}, "panels": {"hood": "aluminium"}},
            ]
        }
    )
    assert pm.material_for(Part.FRONT_BUMPER) is PanelMaterial.PLASTIC
    assert pm.material_for(Part.HOOD, make="Toyota") is PanelMaterial.STEEL
    assert pm.material_for(Part.HOOD, make="volkswagen", model="Passat", year=2017) is PanelMaterial.ALUMINIUM
    assert pm.material_for(Part.HOOD, make="Volkswagen", model="Passat", year=2012) is PanelMaterial.STEEL
    assert pm.material_for(Part.HOOD, make="Volkswagen", model="Golf", year=2017) is PanelMaterial.STEEL
