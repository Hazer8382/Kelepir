"""normalize.generation (spec 5.6, F1): family/variant/tier, X, data errors, years, generation."""

from __future__ import annotations

from typing import Any

from helpers_normalize import make_listing, sample_catalog
from kelepir.config.schemas import ModelsFile
from kelepir.core.enums import Confidence, Severity, Tier
from kelepir.core.enums import GearboxClass as G
from kelepir.core.models import ModelMatch
from kelepir.normalize.generation import (
    GenerationSignal,
    check_years,
    find_data_errors,
    find_x_hits,
    match_model,
    variant_available,
)

CATALOG = sample_catalog()


def match(**fields: Any) -> ModelMatch:
    extra = {k: fields.pop(k) for k in ("tsb_years", "availability", "extra_signals") if k in fields}
    return match_model(make_listing(**fields), CATALOG, current_year=2026, **extra)


def flag(m: ModelMatch, code: str) -> Severity | None:
    found = [f for f in m.flags if f.code == code]
    assert found, f"no flag {code}: {[f.code for f in m.flags]}"
    return found[0].severity


def codes(m: ModelMatch) -> set[str]:
    return {f.code for f in m.flags}


# --------------------------------------------------------------------------- years


def test_check_years_candidates_and_flags() -> None:
    assert check_years(2020, None, current_year=2026).candidate_years == [2020, 2019]
    assert check_years(2020, 2020, current_year=2026).candidate_years == [2020]
    inconsistent = check_years(2020, 2017, current_year=2026)
    assert inconsistent.flags[0].code == "year_inconsistent" and inconsistent.flags[0].severity is Severity.F2
    late = check_years(2018, 2021, current_year=2026)
    assert late.flags[0].code == "late_registration" and late.flags[0].severity is Severity.F1
    assert check_years(2030, None, current_year=2026).flags[0].code == "year_inconsistent"
    assert check_years(None, None).questions[0].code == "model_year"


def test_km_plausibility() -> None:
    ok = check_years(2020, None, km=120_000, current_year=2026)
    assert ok.km_plausible is True and not ok.flags
    implausible = check_years(2025, None, km=150_000, current_year=2026)
    assert implausible.km_plausible is False and implausible.flags[0].code == "km_year_implausible"


def test_variant_available() -> None:
    assert variant_available("f", "v", 2020, tsb_years={"122-1": {2019, 2020}}, tsb_key="122-1") is True
    assert variant_available("f", "v", 2021, tsb_years={"122-1": {2019, 2020}}, tsb_key="122-1") is False
    assert variant_available("f", "v", 2021, availability=lambda f, v, y: y < 2021) is False
    assert variant_available("f", "v", 2021) is None
    assert variant_available("f", "v", None, availability=lambda f, v, y: True) is None


# --------------------------------------------------------------------------- spec traps


def test_clio_2025_needs_confirmation_before_alinir() -> None:
    """Spec 10: 'CLIO 1.2 TCE EDC 2025 @ 950k' -> confirm, not ALINIR (Clio 4 1.2 TCe EDC is X)."""
    base = dict(make="Renault", model="Clio", title="CLIO 1.2 TCE EDC", engine_text="1.2 TCe",
                gearbox_class=G.DCT_WET, model_year=2025)
    unconfirmed = match(**base)
    assert unconfirmed.family_key == "clio_6" and unconfirmed.tier is Tier.P2
    assert flag(unconfirmed, "generation_unconfirmed") is Severity.F2
    assert any(q.code == "generation" for q in unconfirmed.questions)
    plausible_km = match(**base, km=15_000)
    assert "generation_unconfirmed" not in codes(plausible_km) and plausible_km.confidence is Confidence.HIGH
    high_km = match(**base, km=150_000)
    assert {"km_year_implausible", "generation_unconfirmed"} <= codes(high_km)
    confirmed_by_photo = match(**base, extra_signals=[GenerationSignal(family_key="clio_6", source="foto: C-LED")])
    assert "generation_unconfirmed" not in codes(confirmed_by_photo)


def test_clio_2015_is_x() -> None:
    m = match(make="Renault", model="Clio", title="CLIO 1.2 TCE EDC", engine_text="1.2 TCe",
              gearbox_class=G.DCT_WET, model_year=2015)
    assert m.tier is Tier.X and [r.code for r in m.x_reasons] == ["x_clio4_12tce_edc"]


def test_megane_2016_overlap() -> None:
    m = match(make="Renault", model="Megane", title="MEGANE 1.5 DCI EDC TOUCH", engine_text="1.5 dCi",
              gearbox_class=G.DCT_DRY, model_year=2016)
    assert m.family_key in {"megane_3", "megane_4_sedan"}
    assert flag(m, "generation_unconfirmed") is Severity.F2
    assert any(q.code == "body_type" for q in m.questions)


def test_corolla_2019_16_mds_overlap() -> None:
    m = match(make="Toyota", model="Corolla", title="COROLLA 1.6 MULTIDRIVE S", engine_text="1.6",
              gearbox_class=G.CVT, model_year=2019, fuel="Benzin")
    assert flag(m, "generation_unconfirmed") is Severity.F2
    assert set(m.candidates) & {"corolla_e170_sedan", "corolla_e210_sedan"}


def test_corolla_hybrid_confirmed_and_year_check() -> None:
    m = match(make="Toyota", model="Corolla", title="COROLLA 1.8 HYBRID DREAM", engine_text="1.8 Hybrid",
              gearbox_class=G.E_CVT, model_year=2020, fuel="Hibrit")
    assert (m.family_key, m.variant_key, m.tier) == ("corolla_e210_sedan", "hybrid_18", Tier.P1)
    assert m.gearbox_options == [G.E_CVT] and m.confidence is Confidence.HIGH and not m.flags
    near = match(make="Toyota", model="Corolla", title="COROLLA 1.8 HYBRID", engine_text="1.8 Hybrid",
                 gearbox_class=G.E_CVT, model_year=2018, fuel="Hibrit")
    assert near.family_key == "corolla_e210_sedan" and flag(near, "yil_teyit") is Severity.F2


def test_first_registration_confirms_the_year() -> None:
    m = match(make="Toyota", model="Corolla", title="COROLLA 1.6 MULTIDRIVE S", engine_text="1.6",
              gearbox_class=G.CVT, model_year=2020, first_reg_year=2020, fuel="Benzin")
    assert m.family_key == "corolla_e210_sedan" and "generation_unconfirmed" not in codes(m)


def test_data_errors_never_fail_f1() -> None:
    egea_2021 = match(make="Fiat", model="Egea", title="EGEA 1.6 MULTIJET", engine_text="1.6 Multijet",
                      gearbox_raw="Otomatik", gearbox_class=G.DCT_DRY, model_year=2021, fuel="Dizel")
    assert [e.code for e in egea_2021.data_errors] == ["data_error_egea_2021_auto"]
    assert egea_2021.tier is Tier.P1 and egea_2021.gearbox_options == [G.MANUAL]
    egea_13 = match(make="Fiat", model="Egea", title="EGEA 1.3 MULTIJET", engine_text="1.3 Multijet",
                    gearbox_raw="Otomatik", model_year=2019, fuel="Dizel")
    assert [e.code for e in egea_13.data_errors] == ["data_error_egea_13mj_auto"]
    manual = make_listing(make="Fiat", model="Egea", title="EGEA 1.3 MULTIJET", gearbox_raw="Manuel", model_year=2019)
    assert find_data_errors(manual, CATALOG) == []


def test_tsb_unavailable_is_a_data_error() -> None:
    m = match(make="Toyota", model="Corolla", title="COROLLA 1.8 HYBRID", engine_text="1.8 Hybrid",
              gearbox_class=G.E_CVT, model_year=2021, fuel="Hibrit", availability=lambda f, v, y: False)
    assert "tsb_unavailable" in {e.code for e in m.data_errors}


# --------------------------------------------------------------------------- X / unlisted / misc


def test_x_brand_engine_and_unlisted() -> None:
    assert match(make="Jeep", model="Renegade", title="RENEGADE 1.6", model_year=2019).tier is Tier.X
    puretech = make_listing(make="Peugeot", model="308", title="308 1.2 PureTech EAT6", model_year=2019)
    assert [r.code for r in find_x_hits(puretech, CATALOG)] == ["x_puretech_12"]
    unlisted = match(make="Hyundai", model="i20", title="I20 1.4 MPI AT", model_year=2019)
    assert unlisted.tier is Tier.P4 and unlisted.family_key is None


def test_model_names_and_make_inference() -> None:
    cross = match(make="Toyota", model="Corolla Cross", title="COROLLA CROSS 1.8 HYBRID", model_year=2022)
    assert cross.family_key is None
    inferred = match(title="TOYOTA COROLLA 1.8 HYBRID 2020", engine_text="1.8 Hybrid", model_year=2020, fuel="Hibrit")
    assert inferred.family_key == "corolla_e210_sedan" and inferred.make == "Toyota"


def test_extension_year_and_gearbox_tier() -> None:
    m = match(make="Toyota", model="Corolla", title="COROLLA 1.8 HYBRID", engine_text="1.8 Hybrid",
              gearbox_class=G.E_CVT, model_year=2023, fuel="Hibrit")
    assert m.extension_year is True


def test_fuel_only_x_entry_matches() -> None:
    catalog = ModelsFile.model_validate({"x": {"models": [{"id": "ev_fuel", "reason": "EV", "fuel": ["elektrik"]}]}})
    ev = make_listing(make="Renault", model="Zoe", title="ZOE", fuel="Elektrik")
    assert [r.code for r in find_x_hits(ev, catalog)] == ["x_ev_fuel"]
    petrol = make_listing(make="Renault", model="Clio", title="CLIO", fuel="Benzin")
    assert find_x_hits(petrol, catalog) == []


def test_years_only_x_entry_is_not_a_generation_alternative() -> None:
    data = sample_catalog().model_dump(mode="json")
    data["x"]["models"].append(
        {"id": "corolla_old", "reason": "eski nesil", "makes": ["Toyota"], "models": ["Corolla"],
         "years": {"min": 2007, "max": 2009}}
    )
    catalog = ModelsFile.model_validate(data)
    listing = make_listing(make="Toyota", model="Corolla", title="COROLLA 1.8 HYBRID", engine_text="1.8 Hybrid",
                           gearbox_class=G.E_CVT, model_year=2020, fuel="Hibrit")
    assert "generation_unconfirmed" not in {f.code for f in match_model(listing, catalog, current_year=2026).flags}
