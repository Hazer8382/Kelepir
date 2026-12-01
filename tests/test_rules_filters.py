"""F1-F4 hard filters (rules.filters) incl. the user's 'not shown' examples (spec 10)."""

from __future__ import annotations

import pytest
from helpers_rules import (
    cash_price,
    clean_facts,
    corolla_match,
    kw,
    make_listing,
    models_catalog,
    real_rules,
    real_settings,
)

from kelepir.core.enums import (
    FilterStep,
    GearboxClass,
    KeywordGroup,
    LpgState,
    PriceStatus,
    Severity,
    Tier,
)
from kelepir.core.models import FactSheet, ModelMatch, Reason
from kelepir.rules._text import contains_phrase, fold, same_name
from kelepir.rules.filters import (
    check_f1,
    check_f2,
    check_f3,
    check_f4,
    fuel_has_lpg,
    run_filters,
)

SETTINGS = real_settings()
RULES = real_rules()
CATALOG = models_catalog()


def _codes(reasons: list[Reason]) -> set[str]:
    return {r.code for r in reasons}


# --------------------------------------------------------------------------- text helpers


def test_text_helpers_token_boundaries() -> None:
    assert fold("AĞIR HASAR KAYITLI İŞLEMLİ") == "agir hasar kayitli islemli"
    assert not contains_phrase("COROLLA 1.6 STATION", "at")
    assert not contains_phrase("LAUREATE", "at")
    assert contains_phrase("Peugeot 308 1,6 THP Allure", "1.6 thp")
    assert contains_phrase("C3 1.6THP", "1.6 thp")
    assert not contains_phrase("Clio 11.6 test", "1.6")
    assert not contains_phrase("16 valf", "1.6")
    assert contains_phrase("EASY R", "Easy-R") and contains_phrase("easyr", "easy-r")
    assert not contains_phrase("ekspertiz raporu", "pert")
    assert same_name("CITROËN", "Citroen") and same_name("Alfa-Romeo", "alfa romeo")
    assert not same_name(None, "x")


# --------------------------------------------------------------------------- F1


def test_f1_peugeot_16_thp_not_shown() -> None:
    """User example: Peugeot 1.6 THP -> not shown (X list keyed by make + engine token)."""
    listing = make_listing(
        make="Peugeot", model="308", engine_text="1.6 THP", title="Peugeot 308 1.6 THP Allure",
        fuel="Benzin", gearbox_class=GearboxClass.TORQUE_CONVERTER, family_key=None,
    )
    result = check_f1(None, listing=listing, catalog=CATALOG)
    assert not result.passed and result.failed_step is FilterStep.F1 and result.tier is Tier.X
    assert "x_thp_16" in _codes(result.reasons)
    assert any("THP" in r.message for r in result.reasons)
    assert all(r.severity is Severity.R and r.step is FilterStep.F1 for r in result.reasons)


def test_f1_x_from_model_match_without_catalog() -> None:
    reason = Reason(code="x_puretech_12", message="1.2 PureTech")
    match = ModelMatch(tier=Tier.X, x_reasons=[reason])
    result = check_f1(match)
    assert not result.passed and result.tier is Tier.X
    assert result.reasons[0].code == "x_puretech_12" and result.reasons[0].severity is Severity.R
    bare = check_f1(ModelMatch(tier=Tier.X))
    assert not bare.passed and _codes(bare.reasons) == {"x_model"}


@pytest.mark.parametrize("make", ["JEEP", "jeep", "Chevrolet", "ALFA ROMEO", "Alfa-Romeo"])
def test_f1_excluded_brand(make: str) -> None:
    listing = make_listing(make=make, model="X", title=f"{make} X", family_key=None)
    result = check_f1(None, listing=listing, catalog=CATALOG)
    assert not result.passed and "x_marka" in _codes(result.reasons)
    assert "marka kapsam dışı" in result.reasons[0].message


def test_f1_unlisted_automatic_is_p4_and_passes() -> None:
    listing = make_listing(make="Honda", model="Civic", engine_text="1.6 i-VTEC", title="Honda Civic 1.6 Eco Elegance",
                           gearbox_class=GearboxClass.CVT, family_key=None)
    result = check_f1(None, listing=listing, catalog=CATALOG)
    assert result.passed and result.tier is Tier.P4
    assert "f1_listede_yok" in _codes(result.flags)
    assert check_f1(None).tier is Tier.P4  # no catalog: P4 default too


def test_f1_listed_family_keeps_tier() -> None:
    result = check_f1(corolla_match(Tier.P1), listing=make_listing(), catalog=CATALOG)
    assert result.passed and result.tier is Tier.P1 and "f1_listede_yok" not in _codes(result.flags)


def test_f1_family_tier_x_from_catalog_even_if_match_says_otherwise() -> None:
    match = ModelMatch(family_key="megane_4_hb_x", variant_key="tce_12", tier=Tier.P2)
    listing = make_listing(make="Renault", model="Megane", engine_text="1.2 TCe", title="Renault Megane 1.2 TCe EDC",
                           model_year=2021, gearbox_class=GearboxClass.DCT_DRY)
    result = check_f1(match, listing=listing, catalog=CATALOG)
    assert not result.passed and "x_aile_megane_4_hb_x" in _codes(result.reasons)


def test_f1_gearbox_option_tier_x() -> None:
    match = ModelMatch(family_key="egea_sedan", variant_key="mjet_16", tier=Tier.P2)
    listing = make_listing(make="Fiat", model="Egea", engine_text="1.6 Multijet", title="Fiat Egea 1.6 Multijet",
                           model_year=2021, gearbox_class=GearboxClass.TORQUE_CONVERTER, fuel="Dizel")
    assert not check_f1(match, listing=listing, catalog=CATALOG).passed
    ok = listing.model_copy(update={"model_year": 2019, "gearbox_class": GearboxClass.DCT_DRY})
    assert check_f1(match, listing=ok, catalog=CATALOG).passed


@pytest.mark.parametrize(
    ("title", "engine", "expected_pass"),
    [
        ("Ford Focus 1.5 TDCi Powershift Titanium", "1.5 TDCi", False),
        ("Ford Focus 1.5 TDCi PWS", "1.5 TDCi", False),
        ("Ford Focus 1.5 EcoBlue 8AT Titanium", "1.5 EcoBlue", True),
    ],
)
def test_f1_x_gearbox_tokens(title: str, engine: str, expected_pass: bool) -> None:
    listing = make_listing(make="Ford", model="Focus", engine_text=engine, title=title, family_key=None,
                           gearbox_class=GearboxClass.UNKNOWN)
    assert check_f1(None, listing=listing, catalog=CATALOG).passed is expected_pass


def test_f1_description_is_not_searched() -> None:
    listing = make_listing(make="Peugeot", model="308", engine_text="1.6 BlueHDi", title="Peugeot 308 1.6 BlueHDi EAT6",
                           description="önceki aracım 1.6 THP idi, bu dizel", family_key=None)
    result = check_f1(None, listing=listing, catalog=CATALOG)
    assert result.passed and result.tier is Tier.P4


def test_f1_year_constrained_x_entry() -> None:
    base = make_listing(make="Renault", model="Megane", engine_text="1.2 TCe", title="Renault Megane 1.2 TCe EDC Touch",
                        gearbox_class=GearboxClass.DCT_DRY, family_key=None)
    assert not check_f1(None, listing=base.model_copy(update={"model_year": 2018}), catalog=CATALOG).passed
    assert check_f1(None, listing=base.model_copy(update={"model_year": 2021}), catalog=CATALOG).passed
    unknown_year = check_f1(None, listing=base.model_copy(update={"model_year": None}), catalog=CATALOG)
    assert unknown_year.passed  # cannot confirm -> question, never a silent drop
    assert {"x_olasi_h5ft_12_tce", "x_olasi_megane_3"} <= _codes(unknown_year.flags)
    assert all(f.severity is Severity.F2 for f in unknown_year.flags if f.code.startswith("x_olasi"))
    assert any(q.code == "soru_x_h5ft_12_tce" for q in unknown_year.questions)


def test_f1_gearbox_class_x_entry() -> None:
    listing = make_listing(make="Audi", model="A4", engine_text="2.0 TDI", title="Audi A4 2.0 TDI multitronic",
                           gearbox_class=GearboxClass.CVT, family_key=None, fuel="Dizel")
    assert "x_multitronic" in _codes(check_f1(None, listing=listing, catalog=CATALOG).reasons)
    unknown = listing.model_copy(update={"gearbox_class": GearboxClass.UNKNOWN})
    result = check_f1(None, listing=unknown, catalog=CATALOG)
    assert result.passed and "x_olasi_multitronic" in _codes(result.flags)


def test_f1_explicit_unknown_gearbox_class_matches() -> None:
    """models.yaml may list 'unknown' in gearbox_classes: an unknown gearbox then counts as X."""
    catalog = CATALOG.model_copy(deep=True)
    entry = next(e for e in catalog.x.gearboxes if e.id == "multitronic")
    entry.gearbox_classes = [GearboxClass.CVT, GearboxClass.UNKNOWN]
    listing = make_listing(make="Audi", model="A4", engine_text="2.0 TDI", title="Audi A4 2.0 TDI",
                           gearbox_class=GearboxClass.UNKNOWN, family_key=None, fuel="Dizel")
    result = check_f1(None, listing=listing, catalog=catalog)
    assert not result.passed and "x_multitronic" in _codes(result.reasons)
    dct = listing.model_copy(update={"gearbox_class": GearboxClass.DCT_WET})
    assert check_f1(None, listing=dct, catalog=catalog).passed


def test_f1_data_errors_never_fail() -> None:
    error = Reason(code="egea_2021_auto", message="2021 model otomatik Egea üretilmedi")
    match = ModelMatch(family_key="egea_sedan", tier=Tier.P2, data_errors=[error], extension_year=True)
    result = check_f1(match)
    assert result.passed and result.tier is Tier.P2
    flag = next(f for f in result.flags if f.code == "egea_2021_auto")
    assert flag.severity is Severity.F2 and flag.step is FilterStep.F1
    assert any(q.code == "soru_veri_egea_2021_auto" for q in result.questions)
    assert "f1_uzatma_yili" in _codes(result.flags)


# --------------------------------------------------------------------------- F2


@pytest.mark.parametrize(
    ("cash", "passed"),
    [(949_999, False), (950_000, True), (1_150_000, True), (1_300_000, True), (1_300_001, False),
     (1_400_000, False)],
)
def test_f2_band_boundaries(cash: int, passed: bool) -> None:
    result = check_f2(cash_price(cash), SETTINGS)
    assert result.passed is passed
    if not passed:
        assert result.failed_step is FilterStep.F2
        assert result.reasons[0].code in {"f2_bant_alti", "f2_bant_ustu"}


def test_f2_user_example_14m_not_shown() -> None:
    result = check_f2(cash_price(1_400_000), SETTINGS)
    assert not result.passed and "bant üstünde" in result.reasons[0].message and "1.400.000 TL" in result.reasons[0].message


@pytest.mark.parametrize(
    "price",
    [
        None,
        cash_price(None, PriceStatus.PESINAT, amount=400_000),
        cash_price(None, PriceStatus.KREDILI, amount=600_000),
        cash_price(None, PriceStatus.TAKASLI, amount=1_500_000),
        cash_price(None, PriceStatus.PLACEHOLDER, amount=1_111_111),
        cash_price(None, PriceStatus.BELIRSIZ, amount=1_000_000),
    ],
)
def test_f2_unknown_or_bait_price_passes(price) -> None:  # type: ignore[no-untyped-def]
    assert check_f2(price, SETTINGS).passed


def test_f2_kdv_haric_uses_cash_equivalent() -> None:
    ok = check_f2(cash_price(None, PriceStatus.KDV_HARIC, amount=1_050_000), SETTINGS)  # -> 1.26M
    assert ok.passed and "f2_kdv_haric" in _codes(ok.flags)
    over = check_f2(cash_price(None, PriceStatus.KDV_HARIC, amount=1_100_000), SETTINGS)  # -> 1.32M
    assert not over.passed


# --------------------------------------------------------------------------- F3


def test_f3_manual_and_amt_fail() -> None:
    manual = check_f3(GearboxClass.MANUAL)
    assert not manual.passed and manual.failed_step is FilterStep.F3 and manual.reasons[0].code == "f3_manuel"
    amt = check_f3(GearboxClass.AMT)
    assert not amt.passed and "manuel sayılır" in amt.reasons[0].message


@pytest.mark.parametrize(
    "gearbox",
    [GearboxClass.TORQUE_CONVERTER, GearboxClass.CVT, GearboxClass.E_CVT, GearboxClass.DCT_WET, GearboxClass.DCT_DRY],
)
def test_f3_real_automatics_pass(gearbox: GearboxClass) -> None:
    result = check_f3(gearbox)
    assert result.passed and not result.questions


def test_f3_unknown_resolved_by_options() -> None:
    only_amt = check_f3(GearboxClass.UNKNOWN, [GearboxClass.AMT])
    assert not only_amt.passed and only_amt.reasons[0].code == "f3_yalniz_robotize"
    assert not check_f3(GearboxClass.UNKNOWN, [GearboxClass.AMT, GearboxClass.MANUAL]).passed
    only_auto = check_f3(GearboxClass.UNKNOWN, [GearboxClass.CVT, GearboxClass.E_CVT])
    assert only_auto.passed and not only_auto.questions and not only_auto.flags
    mixed = check_f3(GearboxClass.UNKNOWN, [GearboxClass.CVT, GearboxClass.AMT])
    assert mixed.passed and mixed.questions[0].code == "soru_sanziman" and mixed.flags[0].severity is Severity.F2
    nothing = check_f3(GearboxClass.UNKNOWN)
    assert nothing.passed and nothing.questions


# --------------------------------------------------------------------------- F4


def _f4(facts: FactSheet | None = None, hits=(), listing=None, rules=RULES):  # type: ignore[no-untyped-def]
    return check_f4(listing or make_listing(), facts or FactSheet(), list(hits), rules, current_year=2026)


@pytest.mark.parametrize(
    ("facts", "code"),
    [
        (FactSheet(heavy_damage=True), "f4_agir_hasar"),
        (FactSheet(lpg=LpgState.PRESENT), "f4_lpg"),
        (FactSheet(lpg=LpgState.REMOVED), "f4_lpg_sokulmus"),
        (FactSheet(taxi_commercial=True), "f4_taksi_ticari"),
        (FactSheet(ma_plate=True), "f4_ma_plaka"),
        (FactSheet(otv_exempt_recent=True), "f4_otv_muaf"),
        (FactSheet(proxy_sale=True), "f4_vekaletle"),
    ],
)
def test_f4_fact_rejects(facts: FactSheet, code: str) -> None:
    result = _f4(facts)
    assert not result.passed and result.failed_step is FilterStep.F4 and code in _codes(result.reasons)


def test_flood_fire_is_not_an_f4_item() -> None:
    """D4 / spec 0 F4 list: flood/fire is an F5 record (R, shown as ALINMAZ), never hidden at F4."""
    assert _f4(FactSheet(flood_fire=True)).passed
    hit = kw(KeywordGroup.FLOOD_FIRE, "sel_hasarli", "sel hasarlı", severity=Severity.R)
    assert _f4(hits=[hit]).passed


def test_f4_clean_passes_and_unknowns_do_not_fail() -> None:
    assert _f4(FactSheet(heavy_damage=False, lpg=LpgState.NONE)).passed
    assert _f4(FactSheet()).passed  # unknown heavy damage / LPG are F5 gate questions, not F4


def test_f4_lpg_fuel_field() -> None:
    assert fuel_has_lpg("Benzin & LPG") and fuel_has_lpg("LPG-Benzin") and not fuel_has_lpg("Benzin")
    result = _f4(listing=make_listing(fuel="Benzin & LPG"))
    assert not result.passed and "f4_lpg_yakit" in _codes(result.reasons)


def test_f4_lpg_removed_is_configurable() -> None:
    lenient = RULES.model_copy(update={"f4": RULES.f4.model_copy(update={"lpg_removed_rejects": False})})
    result = _f4(FactSheet(lpg=LpgState.REMOVED), rules=lenient)
    assert result.passed and "f4_lpg_sokulmus" in _codes(result.flags)


def test_f4_keyword_hits() -> None:
    pert = kw(KeywordGroup.HEAVY_DAMAGE, "pert_kayitli", "pert kayıtlı", severity=Severity.R)
    assert not _f4(hits=[pert]).passed
    negated = kw(KeywordGroup.HEAVY_DAMAGE, "agir_hasar", "ağır hasar kaydı yoktur", severity=Severity.R, negated=True)
    assert _f4(hits=[negated]).passed
    soft = kw(KeywordGroup.HEAVY_DAMAGE, "pert", "pert", severity=Severity.F2)
    result = _f4(hits=[soft])
    assert result.passed and result.flags[0].severity is Severity.F2 and result.questions
    vekalet = kw(KeywordGroup.PROXY_SALE, "vekaletle", "vekaletle satılık", severity=Severity.R)
    assert not _f4(hits=[vekalet]).passed
    lpg_none = kw(KeywordGroup.LPG, "lpg", "LPG", severity=None)
    assert _f4(hits=[lpg_none]).passed  # keyword alone -> F2 question


@pytest.mark.parametrize(
    ("first_reg", "model_year", "expected"),
    [
        (2023, 2023, "fail"),   # 3 years
        (2022, 2022, "fail"),   # 4 years
        (2021, 2021, "ask"),    # exactly 5 calendar years: month unknown
        (2019, 2019, "pass"),   # 7 years
        (None, 2024, "fail"),   # model year only, clearly recent
        (None, 2018, "pass"),   # model year only, clearly old
        (None, 2022, "ask"),
        (None, None, "ask"),
    ],
)
def test_f4_otv_exempt_age(first_reg: int | None, model_year: int | None, expected: str) -> None:
    hit = kw(KeywordGroup.OTV_EXEMPT, "engelli_raporlu", "engelli raporlu", severity=Severity.R)
    result = _f4(hits=[hit], listing=make_listing(first_reg_year=first_reg, model_year=model_year))
    if expected == "fail":
        assert not result.passed
    elif expected == "pass":
        assert result.passed and not result.flags
    else:
        assert result.passed and result.flags[0].severity is Severity.F2 and result.questions


def test_f4_ambiguous_otv_hit_asks_instead_of_rejecting() -> None:
    hit = kw(KeywordGroup.OTV_EXEMPT, "otv", "ÖTV", severity=Severity.F2)
    recent = _f4(hits=[hit], listing=make_listing(first_reg_year=2023, model_year=2023))
    assert recent.passed and recent.flags[0].severity is Severity.F2 and recent.questions
    old = _f4(hits=[hit], listing=make_listing(first_reg_year=2018, model_year=2018))
    assert old.passed and not old.flags


def test_f4_fleet_rental_is_a_note_by_default() -> None:
    result = _f4(FactSheet(fleet_rental=True))
    assert result.passed and result.flags[0].severity is Severity.F1
    strict = RULES.model_copy(update={"f4": RULES.f4.model_copy(update={"fleet_rental_severity": Severity.R})})
    assert not _f4(FactSheet(fleet_rental=True), rules=strict).passed


# --------------------------------------------------------------------------- run_filters


def test_run_filters_stops_at_first_failure() -> None:
    listing = make_listing(make="Peugeot", model="308", engine_text="1.6 THP", title="Peugeot 308 1.6 THP",
                           price=cash_price(1_400_000), gearbox_class=GearboxClass.MANUAL, family_key=None)
    result = run_filters(listing, FactSheet(heavy_damage=True), None, [], settings=SETTINGS, rules=RULES,
                         catalog=CATALOG, current_year=2026)
    assert not result.passed and result.failed_step is FilterStep.F1 and result.tier is Tier.X


def test_run_filters_keeps_flags_of_passed_steps() -> None:
    listing = make_listing(make="Honda", model="Civic", title="Honda Civic 1.6", engine_text="1.6", family_key=None,
                           gearbox_class=GearboxClass.UNKNOWN,
                           price=cash_price(None, PriceStatus.KDV_HARIC, amount=1_000_000))
    result = run_filters(listing, clean_facts(), None, [], settings=SETTINGS, rules=RULES, catalog=CATALOG,
                         current_year=2026)
    assert result.passed and result.tier is Tier.P4
    assert {"f1_listede_yok", "f2_kdv_haric", "f3_sanziman_belirsiz"} <= _codes(result.flags)
    assert any(q.code == "soru_sanziman" for q in result.questions)


@pytest.mark.parametrize(
    ("overrides", "facts", "step"),
    [
        ({"price": cash_price(1_400_000)}, None, FilterStep.F2),                         # 1.4M -> not shown
        ({"gearbox_class": GearboxClass.MANUAL, "gearbox_raw": "Manuel"}, None, FilterStep.F3),  # manual
        ({}, FactSheet(heavy_damage=True), FilterStep.F4),                               # heavy damage
        ({}, FactSheet(lpg=LpgState.PRESENT), FilterStep.F4),                            # LPG
        ({"fuel": "Benzin & LPG"}, None, FilterStep.F4),                                 # LPG fuel field
    ],
)
def test_user_examples_not_shown(overrides: dict, facts: FactSheet | None, step: FilterStep) -> None:
    listing = make_listing(**overrides)
    result = run_filters(listing, facts or clean_facts(), corolla_match(), [], settings=SETTINGS, rules=RULES,
                         catalog=CATALOG, current_year=2026)
    assert not result.passed and result.failed_step is step


def test_run_filters_clean_corolla_passes() -> None:
    result = run_filters(make_listing(), clean_facts(), corolla_match(), [], settings=SETTINGS, rules=RULES,
                         catalog=CATALOG, current_year=2026)
    assert result.passed and result.tier is Tier.P1 and not result.reasons
