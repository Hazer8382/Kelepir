"""Release 1.1 critical rule: **no profile.yaml = today's behaviour** (the owner's live server).

Without a profile file the loader must give exactly what the pre-1.1 loader gave (settings.yaml +
DB overrides, untouched content files), and the filters must behave as before. A profile derived
from the running configuration (wizard/Ayarlar defaults) must reproduce it unchanged."""

from __future__ import annotations

from pathlib import Path

from helpers_rules import make_listing

from kelepir.config import profile as P
from kelepir.config.loader import (
    apply_overrides,
    load_all,
    load_cities,
    load_keywords,
    load_models,
    load_rules,
    load_settings,
)
from kelepir.core.enums import FilterStep, GearboxClass
from kelepir.core.models import FactSheet
from kelepir.normalize.generation import match_model
from kelepir.rules.filters import check_f3, profile_scope, run_filters

CONFIG_DIR = Path(__file__).resolve().parents[1] / "tests" / "fixtures" / "config_ref"
DB_OVERRIDES = {"telegram.minimal": False, "sources.toyota.enabled": True, "price.band_max": 1_280_000}


def _pre_release_bundle() -> dict[str, object]:
    """What load_all produced before release 1.1 (settings.yaml + overrides, raw content files)."""
    settings, _errors = apply_overrides(load_settings(cfg_dir=CONFIG_DIR), DB_OVERRIDES)
    return {
        "settings": settings,
        "models": load_models(cfg_dir=CONFIG_DIR),
        "rules": load_rules(cfg_dir=CONFIG_DIR),
        "keywords": load_keywords(cfg_dir=CONFIG_DIR),
        "cities": load_cities(cfg_dir=CONFIG_DIR),
    }


def test_no_profile_file_loads_exactly_todays_configuration(tmp_env: dict[str, str]) -> None:
    assert not (Path(tmp_env["KELEPIR_DATA_DIR"]) / "profile.yaml").exists()
    bundle = load_all(CONFIG_DIR, overrides=DB_OVERRIDES)
    before = _pre_release_bundle()
    assert bundle.profile is None and bundle.warnings == ()
    assert bundle.settings == before["settings"]
    assert bundle.models == before["models"] and P.CATALOG_EXT_KEY not in bundle.models.extensions
    assert bundle.rules == before["rules"]
    assert bundle.keywords == before["keywords"]
    assert bundle.cities == before["cities"]
    assert load_all(CONFIG_DIR, overrides=DB_OVERRIDES, profile=None).settings == bundle.settings


def test_new_settings_defaults_are_todays_rules(tmp_env: dict[str, str]) -> None:
    settings = load_settings(cfg_dir=CONFIG_DIR)
    assert settings.filters.automatic_only is True
    assert settings.filters.year_min is None and settings.filters.year_max is None
    assert check_f3(GearboxClass.MANUAL).failed_step is FilterStep.F3  # manual still hidden


def test_filters_without_profile_behave_as_before(tmp_env: dict[str, str]) -> None:
    bundle = load_all(CONFIG_DIR)
    old = make_listing(model_year=2009, family_key=None)
    match = match_model(old, bundle.models, current_year=2026)
    assert profile_scope(old, bundle.models, match=match) == ([], [])  # no profile data on the catalog
    result = run_filters(old, FactSheet(), match, [], settings=bundle.settings, rules=bundle.rules,
                         catalog=bundle.models)
    assert all(r.code != "f1_yil_araligi" for r in result.reasons)
    thp = make_listing(title="Peugeot 308 1.6 THP", make="Peugeot", model="308", engine_text="1.6 THP",
                       package_text=None, family_key=None, gearbox_class=GearboxClass.TORQUE_CONVERTER)
    thp_result = run_filters(thp, FactSheet(), match_model(thp, bundle.models, current_year=2026), [],
                             settings=bundle.settings, rules=bundle.rules, catalog=bundle.models)
    assert not thp_result.passed and thp_result.failed_step is FilterStep.F1


def test_profile_derived_from_the_running_config_changes_nothing(tmp_env: dict[str, str]) -> None:
    """Wizard/Ayarlar defaults: saving the derived profile unchanged gives the same configuration."""
    today = load_all(CONFIG_DIR)
    derived = P.profile_from_config(today)
    assert derived.ai.provider == "claude_cli"  # today's AI path
    assert derived.filters.km_max == 200_000
    assert derived.filters.km_max_exempt == ["corolla_e210_sedan_hybrid", "corolla_e210_hb_ts_hybrid"]
    assert set(derived.filters.favourites) >= {"corolla_e210_sedan_hybrid", "clio5_13tce", "megane4_13tce"}
    data_dir = Path(tmp_env["KELEPIR_DATA_DIR"])
    P.save_profile(data_dir / "profile.yaml", derived)
    with_profile = load_all(CONFIG_DIR)
    assert with_profile.profile == derived
    assert with_profile.settings == today.settings
    assert with_profile.rules == today.rules
    assert with_profile.keywords == today.keywords
    assert with_profile.cities == today.cities
    assert with_profile.models.families == today.models.families and with_profile.models.x == today.models.x
    extensions = {k: v for k, v in with_profile.models.extensions.items() if k != P.CATALOG_EXT_KEY}
    assert extensions == today.models.extensions
    assert P.profile_from_config(with_profile) == derived  # stable round trip


def test_derived_profile_keeps_db_overrides_on_top(tmp_env: dict[str, str]) -> None:
    today = load_all(CONFIG_DIR, overrides=DB_OVERRIDES)
    derived = P.profile_from_config(today)
    with_profile = load_all(CONFIG_DIR, overrides=DB_OVERRIDES, profile=derived)
    assert with_profile.settings == today.settings
