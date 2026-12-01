"""Release 1.1 profile → content files and filters: favourites → P1, show_risky X → P3 + warning,
makes allowlist, km limit / exemption (U26), automatic_only, year range, paint switches (U15/U25;
structural hiding stays), base city, catalog helpers (docs/release/CONTRACT-1.1.md §1)."""

from __future__ import annotations

from typing import Any

import pytest
from helpers_rules import (
    CONFIG_DIR,
    cash_price,
    clean_facts,
    context,
    dp,
    make_listing,
    real_materials,
    real_rules,
    real_settings,
    sheet,
)

from kelepir.config import profile as P
from kelepir.config.loader import load_cities, load_keywords, load_models
from kelepir.core.enums import Category, FilterStep, GearboxClass, Part, PartStatus, Severity, Tier
from kelepir.core.models import FactSheet, ModelMatch
from kelepir.normalize.generation import match_model
from kelepir.rules._config import rules_extensions
from kelepir.rules.decision import evaluate
from kelepir.rules.favourites import favourite_for
from kelepir.rules.filters import check_f3, run_filters
from kelepir.rules.verdict import is_hidden

SETTINGS = real_settings()
RULES = real_rules()
MATERIALS = real_materials()
CATALOG = load_models(cfg_dir=CONFIG_DIR)
KEYWORDS = load_keywords(cfg_dir=CONFIG_DIR)
CITIES = load_cities(cfg_dir=CONFIG_DIR)


def _profile(**filters: Any) -> P.Profile:
    return P.Profile.model_validate({"filters": {"base_city": "Konya", **filters}})


def _filters(listing: Any, catalog: Any = CATALOG, settings: Any = SETTINGS) -> Any:
    match = match_model(listing, catalog, current_year=2026)
    return match, run_filters(listing, FactSheet(), match, [], settings=settings, rules=RULES, catalog=catalog)


def _thp() -> Any:
    return make_listing(title="Peugeot 308 1.6 THP Allure", make="Peugeot", model="308", engine_text="1.6 THP",
                        package_text="Allure", fuel="Benzin", gearbox_raw="Otomatik",
                        gearbox_class=GearboxClass.TORQUE_CONVERTER, model_year=2015, family_key=None)


def _clio_xtronic() -> Any:
    return make_listing(title="Renault Clio 1.0 TCe X-Tronic Touch", make="Renault", model="Clio",
                        engine_text="1.0 TCe X-Tronic", package_text="Touch", fuel="Benzin",
                        gearbox_raw="Otomatik", gearbox_class=GearboxClass.CVT, model_year=2021, family_key=None)


# --------------------------------------------------------------------------- catalog helpers


def test_catalog_helpers_list_families_makes_and_risky_entries() -> None:
    families = {f.key: f for f in P.catalog_families(CATALOG)}
    corolla = families["corolla_e210_sedan_hybrid"]
    assert corolla.make == "Toyota" and corolla.model == "Corolla" and corolla.tier == "P1"
    assert "1.8" in corolla.engine and corolla.years and corolla.gearbox
    assert families["corolla_e210_sedan_15"].tier == "X"
    makes = P.catalog_makes(CATALOG)
    assert "Toyota" in makes and "Renault" in makes and "BMW" not in makes
    risky = {r.id: r for r in P.risky_entries(CATALOG)}
    thp = risky["psa_16_thp"]
    assert thp.label.startswith("Peugeot") and "1.6 THP" in thp.label and "zincir" in thp.label
    assert "—" in thp.label and thp.reason.startswith("1.6 THP") and thp.kind == "motor"
    assert risky["engine_10_litre"].families  # linked to the tier-X 1.0 families
    assert "clio5_10tce_xtronic" in risky["clio_xtronic_10"].families
    assert all(r.label and r.reason for r in risky.values())


def test_catalog_helpers_load_the_catalog_themselves(tmp_env: dict[str, str]) -> None:
    assert P.catalog_families() and P.risky_entries() and P.catalog_makes()


# --------------------------------------------------------------------------- favourites


def test_favourites_become_p1_with_the_favourite_badge() -> None:
    profile = _profile(favourites=["corolla_e210_sedan_hybrid", "captur_mk2_13tce"])
    models, warnings = P.apply_profile_to_models(CATALOG, profile)
    assert warnings == []
    assert models.family("captur_mk2_13tce").tier is Tier.P1
    corolla = favourite_for(models, "corolla_e210_sedan_hybrid")
    assert corolla is not None and corolla.budget_ceiling == 1_200_000  # the U19 group keeps its ceiling
    assert favourite_for(models, "corolla_e210_hb_ts_hybrid") is None  # not chosen
    assert favourite_for(models, "clio5_13tce") is None
    egea = favourite_for(models, "captur_mk2_13tce")
    assert egea is not None and egea.budget_ceiling == 2_000_000 and egea.km_no_penalty_max == 0
    assert CATALOG.family("captur_mk2_13tce").tier is not Tier.P1  # the original is untouched


def test_favourite_group_key_and_unknown_keys() -> None:
    models, warnings = P.apply_profile_to_models(CATALOG, _profile(favourites=["corolla_18_hybrid", "yok_boyle"]))
    assert favourite_for(models, "corolla_e210_hb_ts_hybrid") is not None
    assert any("yok_boyle" in w for w in warnings)


def test_an_x_family_never_becomes_a_favourite_p1() -> None:
    models, _ = P.apply_profile_to_models(CATALOG, _profile(favourites=["corolla_e210_sedan_15"]))
    assert models.family("corolla_e210_sedan_15").tier is Tier.X


# --------------------------------------------------------------------------- show_risky


def test_without_profile_the_thp_is_hidden() -> None:
    _match, result = _filters(_thp())
    assert not result.passed and result.failed_step is FilterStep.F1


def test_show_risky_shows_the_car_as_p3_with_the_reason_as_warning() -> None:
    models, _ = P.apply_profile_to_models(CATALOG, _profile(show_risky=["psa_16_thp"]))
    assert all(e.id != "psa_16_thp" for e in models.x.engines)
    assert any(e.id == "psa_16_thp" for e in CATALOG.x.engines)  # original untouched
    _match, result = _filters(_thp(), models)
    assert result.passed and result.tier in (Tier.P3, Tier.P4)
    warning = next(f for f in result.flags if f.code == "riskli_psa_16_thp")
    assert warning.severity is Severity.F1 and "zincir" in warning.message
    listed = {r.id: r for r in P.risky_entries(models)}  # Ayarlar still lists the shown entry
    assert listed["psa_16_thp"].kind == "motor" and list(listed) == [r.id for r in P.risky_entries(CATALOG)]


def test_show_risky_lifts_the_linked_x_family_to_p3() -> None:
    hidden_match, hidden = _filters(_clio_xtronic())
    assert not hidden.passed
    models, _ = P.apply_profile_to_models(CATALOG, _profile(show_risky=["engine_10_litre", "clio_xtronic_10"]))
    assert models.family("clio5_10tce_xtronic").tier is Tier.P3
    match, result = _filters(_clio_xtronic(), models)
    assert result.passed, result.reasons
    assert match.family_key == "clio5_10tce_xtronic" and result.tier is Tier.P3
    assert any(f.code.startswith("riskli_") for f in result.flags)


def test_a_p1_family_with_a_shown_risky_entry_is_capped_at_p3() -> None:
    models, _ = P.apply_profile_to_models(CATALOG, _profile(show_risky=["toyota_multimode"]))
    listing = make_listing(title="Toyota Corolla 1.8 Hybrid Dream MM", engine_text="1.8 Hybrid", package_text="Dream MM",
                           family_key=None)
    match, result = _filters(listing, models)
    assert match.tier is Tier.P1 and result.passed and result.tier is Tier.P3
    assert any(f.code == "riskli_toyota_multimode" for f in result.flags)


# --------------------------------------------------------------------------- makes


def test_makes_allowlist_hides_other_makes_only() -> None:
    models, _ = P.apply_profile_to_models(CATALOG, _profile(makes=["Renault", "Dacia"]))
    _m, toyota = _filters(make_listing(family_key=None), models)
    assert not toyota.passed and any(r.code == "x_marka_secim" for r in toyota.reasons)
    renault = make_listing(title="Renault Clio 1.3 TCe EDC Touch", make="Renault", model="Clio", engine_text="1.3 TCe EDC",
                           package_text="Touch", fuel="Benzin", gearbox_class=GearboxClass.DCT_WET, model_year=2021,
                           family_key=None)
    _m, ok = _filters(renault, models)
    assert ok.passed or all(r.code != "x_marka_secim" for r in ok.reasons)
    _m, unknown = _filters(make_listing(make=None, title="Corolla 1.8 Hybrid", family_key=None), models)
    assert all(r.code != "x_marka_secim" for r in unknown.reasons)  # an unknown make is not refused


# --------------------------------------------------------------------------- settings filters


def test_automatic_only_switch() -> None:
    assert not check_f3(GearboxClass.MANUAL).passed
    assert not check_f3(GearboxClass.AMT).passed
    manual = check_f3(GearboxClass.MANUAL, automatic_only=False)
    assert manual.passed and manual.flags[0].code == "f3_manuel_izinli" and manual.flags[0].severity is Severity.F1
    assert check_f3(GearboxClass.UNKNOWN, [GearboxClass.MANUAL, GearboxClass.CVT], automatic_only=False).questions == []
    settings, _ = P.apply_profile_settings(SETTINGS, _profile(automatic_only=False))
    listing = make_listing(gearbox_class=GearboxClass.MANUAL, gearbox_raw="Manuel")
    _m, result = _filters(listing, settings=settings)
    assert all(r.step is not FilterStep.F3 for r in result.reasons)


def test_year_range() -> None:
    settings, _ = P.apply_profile_settings(SETTINGS, _profile(year_min=2021, year_max=2024))
    _m, old = _filters(make_listing(model_year=2019, family_key=None), settings=settings)
    assert not old.passed and old.reasons[0].code == "f1_yil_araligi" and "2019" in old.reasons[0].message
    _m, unknown = _filters(make_listing(model_year=None, family_key=None), settings=settings)
    assert all(r.code != "f1_yil_araligi" for r in unknown.reasons)
    _m, today = _filters(make_listing(model_year=2019, family_key=None))  # no profile: no year rule
    assert all(r.code != "f1_yil_araligi" for r in today.reasons)


# --------------------------------------------------------------------------- km (U26)


def _corolla_eval(km: int, family: str, rules: Any) -> Any:
    listing = make_listing(km=km, model_year=2019, price=cash_price(1_100_000), family_key=family)
    match = ModelMatch(family_key=family, variant_key="hybrid_18", tier=Tier.P1, make="Toyota", model="Corolla",
                       generation="E210", gearbox_options=[GearboxClass.E_CVT])
    ctx = context(listing=listing, facts=clean_facts(), match=match, p50=1_300_000)
    return evaluate(ctx, settings=SETTINGS, rules=rules, materials=MATERIALS, catalog=CATALOG, rules_only=True)


def test_km_rules_follow_the_profile() -> None:
    rules, _ = P.apply_profile_to_rules(RULES, _profile(km_max=150_000, km_max_exempt=[]), models=CATALOG)
    calib = rules_extensions(rules).calibration
    assert calib.km_hide_above == 150_000 and calib.km_hide_exempt_families == []
    assert is_hidden(_corolla_eval(160_000, "corolla_e210_sedan_16", rules))
    assert is_hidden(_corolla_eval(210_000, "corolla_e210_sedan_hybrid", rules))  # exemption removed
    assert rules_extensions(RULES).calibration.km_hide_above == 200_000  # original untouched


def test_km_exemption_and_no_limit() -> None:
    exempt, _ = P.apply_profile_to_rules(RULES, _profile(km_max_exempt=["corolla_18_hybrid"]), models=CATALOG)
    assert rules_extensions(exempt).calibration.km_hide_exempt_families == [
        "corolla_e210_sedan_hybrid", "corolla_e210_hb_ts_hybrid"]
    assert not is_hidden(_corolla_eval(210_000, "corolla_e210_hb_ts_hybrid", exempt))
    assert is_hidden(_corolla_eval(210_000, "corolla_e210_sedan_16", exempt))
    unlimited, _ = P.apply_profile_to_rules(RULES, _profile(km_max=None), models=CATALOG)
    assert rules_extensions(unlimited).calibration.km_hide_above is None
    ev = _corolla_eval(260_000, "corolla_e210_sedan_16", unlimited)
    assert not any(r.code == "km_200_ustu" for r in ev.reasons)


def test_today_km_values_are_the_fallback() -> None:
    """No profile: >200,000 km hidden except Corolla 1.8 Hybrid (rules.yaml); a default profile
    reproduces exactly that."""
    assert is_hidden(_corolla_eval(210_000, "corolla_e210_sedan_16", RULES))
    assert not is_hidden(_corolla_eval(210_000, "corolla_e210_sedan_hybrid", RULES))
    default = P.Profile()
    rules, _ = P.apply_profile_to_rules(RULES, default.model_copy(update={"filters": default.filters.model_copy(
        update={"km_max_exempt": ["corolla_e210_sedan_hybrid", "corolla_e210_hb_ts_hybrid"]})}), models=CATALOG)
    assert rules == RULES


# --------------------------------------------------------------------------- paint (U15/U25)


def _hood_painted_eval(rules: Any, keywords_hits: Any = ()) -> Any:
    facts = sheet(dp(Part.HOOD, PartStatus.PAINTED), dp(Part.ROOF), heavy_damage=False)
    return evaluate(context(facts=facts), settings=SETTINGS, rules=rules, materials=MATERIALS, catalog=CATALOG,
                    rules_only=True)


def test_hood_roof_switch_turns_the_hide_into_a_warning() -> None:
    assert is_hidden(_hood_painted_eval(RULES))
    soft, _ = P.apply_profile_to_rules(RULES, _profile(paint={"hide_hood_roof": False}))
    assert soft.parts[Part.HOOD].statuses[PartStatus.PAINTED] is Severity.F2
    assert soft.parts[Part.HOOD].statuses[PartStatus.WELDED] is Severity.R
    assert soft.parts[Part.ROOF].statuses[PartStatus.REPLACED] is Severity.R  # sheet replacement stays hidden
    ev = _hood_painted_eval(soft)
    assert not is_hidden(ev) and ev.category is not Category.ALINIR  # shown, never ✅
    keywords = P.apply_profile_to_keywords(KEYWORDS, _profile(paint={"hide_hood_roof": False}))
    rule = next(r for rules in keywords.groups.values() for r in rules if r.id == "kaput_boyali")
    assert rule.severity is Severity.F2 and rule.question
    assert next(r for rs in KEYWORDS.groups.values() for r in rs if r.id == "kaput_boyali").severity is Severity.R


def test_heavy_paint_switch() -> None:
    soft, _ = P.apply_profile_to_rules(RULES, _profile(paint={"hide_heavy_paint": False}))
    damage = rules_extensions(soft).damage
    assert damage.hide_worked_min == damage.hide_replaced_min == P.HIDE_COUNT_OFF
    assert soft.patterns.full_repaint_otherwise is Severity.F2
    keywords = P.apply_profile_to_keywords(KEYWORDS, _profile(paint={"hide_heavy_paint": False}))
    assert next(r for rs in keywords.groups.values() for r in rs if r.id == "cok_parca_boyali").severity is Severity.F2


@pytest.mark.parametrize("paint", [{"hide_hood_roof": False, "hide_heavy_paint": False, "hide_structural": False}])
def test_structural_rules_never_change(paint: dict[str, bool]) -> None:
    soft, _ = P.apply_profile_to_rules(RULES, _profile(paint=paint))
    for part in (Part.A_PILLAR_LEFT, Part.B_PILLAR_RIGHT, Part.C_PILLAR_LEFT, Part.PODYE_LEFT, Part.CHASSIS_FRONT_LEFT,
                 Part.FLOOR, Part.TRUNK_FLOOR, Part.ROOF_RAIL_LEFT, Part.FRONT_BULKHEAD):
        assert soft.parts[part] == RULES.parts[part], part
    assert soft.patterns.door_with_pillar_or_sill_work is Severity.R
    facts = sheet(dp(Part.HOOD), dp(Part.ROOF), dp(Part.A_PILLAR_LEFT, PartStatus.REPLACED), heavy_damage=False)
    ev = evaluate(context(facts=facts), settings=SETTINGS, rules=soft, materials=MATERIALS, catalog=CATALOG,
                  rules_only=True)
    assert is_hidden(ev)


# --------------------------------------------------------------------------- base city


def test_base_city_moves_the_distance_reference() -> None:
    cities, warnings = P.apply_profile_to_cities(CITIES, _profile(base_city="izmir"))
    assert cities.base == "İzmir" and warnings == []
    same, _ = P.apply_profile_to_cities(CITIES, _profile(base_city="Konya"))
    assert same is CITIES
    unknown, warnings = P.apply_profile_to_cities(CITIES, _profile(base_city="Atlantis"))
    assert unknown is CITIES and warnings
