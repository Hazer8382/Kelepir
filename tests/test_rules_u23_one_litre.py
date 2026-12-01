"""U23 (2026-11-30, user decision): no car with a 1.0-litre engine is ever bought. Every 1.0 engine
of every brand is an F1 reject (hidden, no AI, no card) through config/models.yaml (x.engines
engine_10_litre, x.models for the always-1.0 models, tier X for the 1.0 families), and the Gözcü's
model list (extension/tools/make_whitelist.py) drops them. Owner: C (rules) with D (models.yaml)."""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

import pytest
from helpers_rules import AS_OF, CONFIG_DIR

from kelepir.config.loader import load_models
from kelepir.core.enums import GearboxClass, ListingSource, Tier, Visibility
from kelepir.core.models import Listing
from kelepir.normalize.generation import match_model
from kelepir.rules.filters import check_f1

CATALOG = load_models(cfg_dir=CONFIG_DIR)
REPO = Path(__file__).resolve().parents[1]


def _f1(make: str, model: str, version: str, title: str, gearbox: GearboxClass, year: int):  # type: ignore[no-untyped-def]
    listing = Listing(
        id=1, source=ListingSource.SAHIBINDEN, source_listing_id="1", visibility=Visibility.ALERT_ONLY, title=title,
        make=make, model=model, package_text=version, gearbox_class=gearbox, model_year=year, km=90_000,
    )
    match = match_model(listing, CATALOG, current_year=AS_OF.year)
    return check_f1(match, listing=listing, catalog=CATALOG)


@pytest.mark.parametrize(
    ("make", "model", "version", "title", "gearbox", "year"),
    [
        ("Renault", "Clio", "1.0 TCe Touch", "Renault Clio 1.0 TCe X-Tronic Touch", GearboxClass.CVT, 2022),
        ("Volkswagen", "Polo", "1.0 TSI Comfortline", "VW Polo 1.0 TSI DSG", GearboxClass.DCT_DRY, 2019),
        ("Hyundai", "i20", "1,0 T-GDI Style", "Hyundai i20 1,0 T-GDI DCT", GearboxClass.DCT_DRY, 2021),
        ("Renault", "Taliant", "Touch", "Renault Taliant Touch X-Tronic", GearboxClass.CVT, 2022),  # always 1.0
        ("Renault", "Clio", "Touch", "Renault Clio 5 Touch X-Tronic", GearboxClass.CVT, 2022),  # X-Tronic = 1.0
        ("Dacia", "Sandero", "Stepway Prestige", "Dacia Sandero Stepway CVT", GearboxClass.CVT, 2021),
        ("Ford", "Focus", "1.0 EcoBoost Trend X", "Ford Focus 1.0 EcoBoost Otomatik", GearboxClass.TORQUE_CONVERTER, 2020),
        ("Nissan", "Micra", "1.0 IG-T Tekna", "Nissan Micra 1.0 Xtronic", GearboxClass.CVT, 2020),
        ("Toyota", "Aygo", "x-play", "Toyota Aygo x-shift", GearboxClass.UNKNOWN, 2018),  # always 1.0
        ("Kia", "Picanto", "999 cc Cool", "Kia Picanto Otomatik", GearboxClass.TORQUE_CONVERTER, 2019),
    ],
)
def test_one_litre_cars_fail_f1(make: str, model: str, version: str, title: str, gearbox: GearboxClass,
                                year: int) -> None:
    result = _f1(make, model, version, title, gearbox, year)
    assert not result.passed and result.tier is Tier.X
    assert any("U23" in r.message for r in result.reasons), [r.message for r in result.reasons]


@pytest.mark.parametrize(
    ("make", "model", "version", "title", "gearbox", "year"),
    [
        ("Renault", "Clio", "1.3 TCe Icon", "Renault Clio 1.3 TCe EDC Icon", GearboxClass.DCT_WET, 2020),
        ("Toyota", "Corolla", "1.6 Vision", "Toyota Corolla 1.6 Vision Multidrive S", GearboxClass.CVT, 2019),
        ("Toyota", "Corolla", "1.8 Hybrid Dream", "Toyota Corolla 1.8 Hybrid Dream 10.000 km", GearboxClass.E_CVT, 2020),
        ("Renault", "Megane", "1.5 dCi Touch", "Renault Megane 1.5 dCi EDC 11.0 km/l, 1.05 bar", GearboxClass.DCT_DRY,
         2018),
        ("Toyota", "Corolla", "1.8 Hybrid Flame", "COROLLA HYBRID 1.000.000 TL", GearboxClass.E_CVT, 2019),
    ],
)
def test_other_engines_pass_f1(make: str, model: str, version: str, title: str, gearbox: GearboxClass,
                               year: int) -> None:
    result = _f1(make, model, version, title, gearbox, year)
    assert result.passed, [r.message for r in result.reasons]
    assert not any(r.code.startswith("x_") for r in result.reasons)


def test_one_litre_families_are_tier_x_and_not_favourites() -> None:
    for key in ("clio5_10tce_xtronic", "taliant_10tce_xtronic", "sandero3_10tce_cvt"):
        family = CATALOG.family(key)
        assert family is not None and family.tier is Tier.X, key
    groups = {g["key"]: g["families"] for g in CATALOG.extensions["favourites"]}
    assert groups["clio5"] == ["clio5_13tce"]
    assert not any(key in CATALOG.extensions.get("appeal", {}) for key in ("clio5_10tce_xtronic",
                                                                          "taliant_10tce_xtronic"))


def _whitelist_module():  # type: ignore[no-untyped-def]
    path = REPO / "extension" / "tools" / "make_whitelist.py"
    spec = importlib.util.spec_from_file_location("make_whitelist_u23", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    # never leave an extension/tools/__pycache__ behind (the extension folder is shipped as is)
    previous, sys.dont_write_bytecode = sys.dont_write_bytecode, True
    try:
        spec.loader.exec_module(module)
    finally:
        sys.dont_write_bytecode = previous
    return module


def test_goezcue_model_list_drops_one_litre_rows() -> None:
    wl = _whitelist_module()
    data = wl.build(REPO / "tests" / "fixtures" / "config_ref" / "models.yaml", REPO / "tests" / "fixtures" / "config_ref" / "settings.yaml")
    families = {e["family"] for e in data["entries"]}
    assert not families & {"clio5_10tce_xtronic", "taliant_10tce_xtronic", "sandero3_10tce_cvt", "megane4_12tce"}
    assert {"clio5_13tce", "corolla_e210_sedan_hybrid", "megane4_15dci_110"} <= families
    favourites = {e["family"] for e in data["entries"] if e["fav"]}
    assert favourites == {"corolla_e210_sedan_hybrid", "corolla_e210_hb_ts_hybrid", "clio5_13tce", "megane4_13tce",
                          "megane4_15bluedci", "megane4_15dci_110"}
    words = {w for item in data["exclude"] for w in item["words"]}
    assert {"1 0", "999 cc"} <= words
    assert not any(wl.has_words(e, "1 0") for entry in data["entries"] for e in entry["engines"])
    # Token-boundary matching: a 1.0 row is excluded, '11.0', '1.05' or '10.000 km' rows are not.
    folded = [wl.fold_words(t) for t in ("Clio 1.0 TCe Touch", "Megane 11.0 lt", "basınç 1.05", "10.000 km")]
    assert [any(wl.has_words(t, w) for w in ("1 0",)) for t in folded] == [True, False, False, False]
