"""User calibration of 2026-11-30 (docs/kullanici-kalibrasyon.md) and the main session's decisions in
the rules: nominal tramer (tramer_nominal: all), a favourite's hard km limit, the report-required
Megane 1.5 dCi, the generation trim signal, the asking price within the budget (P7), the per-family
appeal, row-level P4 hidden (P12), a row without a queued detail read, and the 200,000 km hide
(U26) with the Corolla 1.8 Hybrid exemption."""

from __future__ import annotations

from helpers_rules import (
    AS_OF,
    CONFIG_DIR,
    cash_price,
    clean_facts,
    context,
    diagram,
    make_listing,
    real_materials,
    real_rules,
    real_settings,
)

from kelepir.config.loader import load_models
from kelepir.core.enums import Category, FactSource, GearboxClass, ListingSource, Severity, Tier, Visibility
from kelepir.core.models import Fact, FactSheet, Listing, ModelMatch, TramerInfo, TramerRecord
from kelepir.normalize.generation import match_model
from kelepir.rules._config import rules_extensions
from kelepir.rules.decision import evaluate, km_reading, report_required
from kelepir.rules.tramer import assess_tramer
from kelepir.rules.verdict import hidden_reason, is_hidden, is_pending_detail

SETTINGS = real_settings()
RULES = real_rules()
MATERIALS = real_materials()
CATALOG = load_models(cfg_dir=CONFIG_DIR)


def _evaluate(ctx):  # type: ignore[no-untyped-def]
    """The decision list's own verdict; since U24 the shown category of a car the hard rules do not
    decide is the AI's (tests/test_rules_u24_u25.py)."""
    return evaluate(ctx, settings=SETTINGS, rules=RULES, materials=MATERIALS, catalog=CATALOG, rules_only=True)


# --------------------------------------------------------------------------- tramer (nominal)


def test_tramer_is_read_nominally_for_every_model() -> None:
    assert rules_extensions(RULES).calibration.tramer_nominal == "all"
    info = TramerInfo(records=[TramerRecord(amount_tl=60_000)], total_tl=60_000)  # Corolla Flame 2019, #2
    cpi = assess_tramer(info, model_year=2019, current_k=1_434_438, k_history=None, rules=RULES.tramer,
                        current_year=2026)
    nominal = assess_tramer(info, model_year=2019, current_k=1_434_438, k_history=None, rules=RULES.tramer,
                            current_year=2026, nominal=True)
    assert cpi.straddles and cpi.severity is Severity.F2
    assert not nominal.straddles and nominal.ratio_high == 60_000 / 1_434_438 and nominal.severity is Severity.F1
    dated = TramerInfo(records=[TramerRecord(amount_tl=80_000, year=2019)], total_tl=80_000)  # Civic #9
    civic = assess_tramer(dated, model_year=2017, current_k=1_175_463, k_history={2019: 400_000},
                          rules=RULES.tramer, current_year=2026, nominal=True)
    assert civic.ratio_high == 80_000 / 1_175_463 and civic.severity is Severity.F1  # no CPI, no K history


def test_nominal_tramer_in_the_decision() -> None:
    facts = clean_facts(tramer=TramerInfo(records=[TramerRecord(amount_tl=95_000, year=2019)], total_tl=95_000))
    ev = _evaluate(context(facts=facts, p50=1_350_000, k=1_450_000))
    assert ev.scores.tramer_ratio == 95_000 / 1_450_000
    assert ev.category is Category.ALINIR  # F1 note only, never the straddle question


# --------------------------------------------------------------------------- favourites: km, report


def _megane_listing(km: int, **overrides) -> Listing:  # type: ignore[no-untyped-def]
    return make_listing(
        title="Renault Megane 1.5 dCi Touch EDC", make="Renault", model="Megane", engine_text="1.5 dCi",
        package_text="Touch EDC", fuel="Dizel", gearbox_class=GearboxClass.DCT_DRY, model_year=2018, km=km,
        price=cash_price(980_000), family_key="megane4_15dci_110", **overrides,
    )


def _megane_match() -> ModelMatch:
    return ModelMatch(family_key="megane4_15dci_110", variant_key="dci110_sedan", tier=Tier.P1, make="Renault",
                      model="Megane", generation="Megane IV", gearbox_options=[GearboxClass.DCT_DRY])


def _megane(km: int, **overrides):  # type: ignore[no-untyped-def]
    sheet = FactSheet(damage=diagram(), heavy_damage=False, tramer=TramerInfo(declared_none=True, total_tl=0))
    ctx = context(listing=_megane_listing(km, **overrides), facts=sheet, p50=1_102_000, k=1_175_090,
                  match=_megane_match())
    return _evaluate(ctx)


def test_favourite_over_its_km_limit_is_alinmaz() -> None:
    over = _megane(190_000)  # Megane 4 limit 180,000 km (calibration #6)
    assert over.category is Category.ALINMAZ and over.rule_row == 10
    assert any(r.code == "km_cok_yuksek" for r in over.reasons)
    assert over.scores.extra.get("hidden") is False  # a visible ❌, not a hidden hard rule


def test_km_from_alert_mail_text_is_asked_not_rejected() -> None:
    """U26: a km read from free text never eliminates; it is asked."""
    ev = _megane(190_000, provenance={"km": FactSource.ALERT_MAIL})
    assert ev.category is Category.ARA and any(r.code == "km_teyit" for r in ev.reasons)
    assert any(q.code == "soru_km" for q in ev.questions)


def test_report_required_family_needs_the_report() -> None:
    assert report_required(CATALOG, "megane4_15dci_110") and report_required(CATALOG, "megane4_15bluedci")
    assert not report_required(CATALOG, "megane4_13tce")
    ev = _megane(160_000)  # clean listing, no report: U18 does not apply to this family
    assert ev.category is Category.ARA and ev.rule_row == 7
    assert any(q.code.startswith("soru_ekspertiz") for q in ev.questions)
    assert any(r.code == "pazarlik_kozu" for r in ev.reasons)  # the clutch cost is a negotiation note


def test_trim_of_the_stated_generation_refutes_the_older_generation() -> None:
    listing = Listing(
        id=1, source=ListingSource.USER, source_listing_id="t", visibility=Visibility.USER_SUBMITTED,
        title="Corolla 1.6 Vision Multidrive S 2019", make="Toyota", model="Corolla", package_text="1.6 Vision Multidrive S",
        engine_text="1.6", fuel="Benzin", gearbox_raw="Otomatik", gearbox_class=GearboxClass.CVT, model_year=2019,
        km=110_000, body="Sedan",
    )
    match = match_model(listing, CATALOG, current_year=AS_OF.year)
    assert match.family_key == "corolla_e210_sedan_16"
    assert not [f for f in match.flags if f.code == "generation_unconfirmed"]


# --------------------------------------------------------------------------- U26: 200,000 km


def _corolla(km: int, *, family: str, **listing_overrides):  # type: ignore[no-untyped-def]
    listing = make_listing(km=km, model_year=2019, price=cash_price(1_100_000), family_key=family,
                           **listing_overrides)
    match = ModelMatch(family_key=family, variant_key="hybrid_18", tier=Tier.P1, make="Toyota", model="Corolla",
                       generation="E210", gearbox_options=[GearboxClass.E_CVT])
    return _evaluate(context(listing=listing, facts=clean_facts(), match=match, p50=1_300_000))


def test_more_than_200k_km_is_hidden_for_other_models() -> None:
    ev = _corolla(210_000, family="corolla_e210_sedan_16")  # not a Corolla 1.8 Hybrid
    assert ev.category is Category.ALINMAZ and ev.rule_row == 1 and is_hidden(ev)
    assert hidden_reason(ev) == "kesin kural: km 200.000 üstü (210.000 km)"
    assert _corolla(200_000, family="corolla_e210_sedan_16").category is Category.ALINIR  # exactly 200k passes


def test_corolla_hybrid_keeps_its_favourite_ceiling() -> None:
    """U26 correction: Corolla 1.8 Hybrid (sedan, HB/TS) up to its 220,000 km ceiling; above it a visible ❌."""
    fine = _corolla(210_000, family="corolla_e210_sedan_hybrid")  # calibration #2: 210k is fine
    assert fine.category is Category.ALINIR and not is_hidden(fine)
    over = _corolla(230_000, family="corolla_e210_hb_ts_hybrid")
    assert over.category is Category.ALINMAZ and over.rule_row == 10 and not is_hidden(over)
    assert any(r.code == "km_cok_yuksek" for r in over.reasons)


def test_report_km_counts_and_implausible_km_is_asked() -> None:
    report = Fact(field="km", value=215_000, source=FactSource.REPORT, confidence=0.9, evidence="rapor")
    facts = FactSheet(provenance={"km": [report]})
    listing = make_listing(km=None, model_year=2019)
    assert km_reading(listing, facts, current_year=2026) == (215_000, None)
    young = make_listing(km=250_000, model_year=2025)  # 250k in 1.5 years: implausible
    assert km_reading(young, FactSheet(), current_year=2026) == (None, 250_000)


# --------------------------------------------------------------------------- P7, P12, detail queue


def test_asking_price_over_the_budget_is_at_most_ara() -> None:
    """Decision P7: ✅/⭐ only when the asking price is within the budget (non-favourite 1,150,000)."""
    listing = make_listing(price=cash_price(1_180_000), family_key="corolla_e210_sedan_16")
    ev = _evaluate(context(listing=listing, p50=1_450_000))
    assert ev.category is Category.ARA and ev.rule_row == 8
    assert "sınırının üstünde" in ev.reasons[0].message and ev.scores.extra["price_band"] == "firsat"


def test_row_level_off_list_model_is_hidden() -> None:
    """Decision P12: no ⏳ İnceleniyor for a model off the user's list (P4)."""
    ev = _evaluate(context(facts=FactSheet(), row_level=True, user_sent=False, tier=Tier.P4,
                           match=ModelMatch(tier=Tier.P4, make="Toyota", model="Corolla")))
    assert ev.category is Category.ALINMAZ and ev.rule_row == 5 and is_hidden(ev) and not is_pending_detail(ev)


def test_row_without_a_queued_detail_read_is_hidden() -> None:
    """Round 5 (user, 2026-11-30): a listing that was not opened and read is never shown - a queued
    row waits (counted in '⏳ Okunuyor'), a row whose page nobody will read is hidden (never 📞/❌)."""
    queued = _evaluate(context(facts=FactSheet(), row_level=True, user_sent=False,
                               listing=make_listing(extra={"detail_queued": True})))
    assert queued.category is Category.ARA and is_pending_detail(queued)
    not_queued = _evaluate(context(facts=FactSheet(), row_level=True, user_sent=False,
                                   listing=make_listing(extra={"detail_queued": False})))
    assert not_queued.category is Category.ALINMAZ and not_queued.rule_row == 5
    assert not is_pending_detail(not_queued) and is_hidden(not_queued)
    assert not_queued.reasons[0].code == "satir_detay_yok"
    assert "açılıp okunmadı" in not_queued.reasons[0].message
