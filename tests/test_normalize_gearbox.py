"""normalize.gearbox (spec 5.3): variant table first, whole-word tokens, the field last."""

from __future__ import annotations

from collections.abc import Sequence

import pytest

from kelepir.config.schemas import GearboxTokens
from kelepir.core.enums import Confidence
from kelepir.core.enums import GearboxClass as G
from kelepir.normalize.gearbox import GearboxDecision, classify_gearbox, find_gearbox_tokens
from helpers_normalize import real_engine

ENGINE = real_engine()
TOKENS = ENGINE.cfg.gearbox
EXTRAS = ENGINE.extensions.gearbox


def classify(
    texts: Sequence[str | None],
    field: str | None = None,
    fuel: str | None = None,
    options: Sequence[G] = (),
    make: str | None = None,
) -> GearboxDecision:
    return classify_gearbox(
        texts=texts, gearbox_field=field, fuel=fuel, options=list(options), tokens=TOKENS, make=make, extras=EXTRAS
    )


# --------------------------------------------------------------------------- spec 10 table


def test_spec_examples() -> None:
    assert classify(["COROLLA 1.4 D-4D MM"]).gearbox_class is G.AMT
    assert classify(["500 1.0 HYBRID"]).gearbox_class is G.MANUAL
    assert classify(["YARIS 1.5 HYBRID COOL"]).gearbox_class is G.E_CVT
    assert find_gearbox_tokens("RENAULT CLIO STATION WAGON", TOKENS) == ([], [])
    assert find_gearbox_tokens("MEGANE LAUREATE", TOKENS) == ([], [])


@pytest.mark.parametrize(
    ("text", "accept", "reject"),
    [
        ("COROLLA 1.6 DREAM MULTIDRIVES", ["MULTIDRIVES"], []),
        ("Clio 1.0 TCe XTRONIC Joy", ["XTRONIC"], []),
        ("Yaris 1.5 e-CVT", ["e-CVT"], []),
        ("Corolla 1.4 D-4D M/M", [], ["M/M"]),
        ("Megane 1.5 dCi EDC", ["EDC"], []),
        ("Golf 1.4 TSI DSG", ["DSG"], []),
        ("Corsa 1.4 Easytronic", [], ["Easytronic"]),
        ("308 1.6 BlueHDi EAT6", ["EAT6"], []),
        ("diş derinliği 6 mm, e-CVT", ["e-CVT"], []),
        ("ACİL SATILIK MESAJ AT", [], []),
        ("İLANA GÖZ AT", [], []),
        ("A/T lastik takımı", [], []),
        ("x 1.6 at", [], []),
        ("X 1.6 AT", ["AT"], []),
    ],
)
def test_find_gearbox_tokens(text: str, accept: list[str], reject: list[str]) -> None:
    assert find_gearbox_tokens(text, TOKENS) == (accept, reject)


# --------------------------------------------------------------------------- variant table


def test_only_amt_exists_fails_f3() -> None:
    decision = classify(["YARIS 1.33"], field="Yarı Otomatik", options=[G.AMT, G.MANUAL])
    assert decision.gearbox_class is G.AMT and decision.gearbox_class.fails_f3
    only_amt = classify(["X"], options=[G.AMT])
    assert only_amt.gearbox_class is G.AMT and only_amt.confidence is Confidence.HIGH


def test_only_real_automatic_accepts_without_token() -> None:
    decision = classify(["Corolla 1.8 Dream"], field="Otomatik", options=[G.E_CVT])
    assert decision.gearbox_class is G.E_CVT and decision.confidence is Confidence.HIGH
    mislabeled = classify(["Corolla 1.8 Dream"], field="Manuel", options=[G.E_CVT])
    assert mislabeled.gearbox_class is G.E_CVT and mislabeled.question is None


def test_semi_automatic_is_not_an_amt_signal() -> None:
    # arabam lists Corolla 1.6 Multidrive S as 'Yarı Otomatik' (docs/research/damage_expert.json).
    decision = classify(["COROLLA 1.6 VISION"], field="Yarı Otomatik", options=[G.CVT, G.MANUAL])
    assert decision.gearbox_class is G.CVT


def test_otomatik_may_be_amt() -> None:
    decision = classify(["X 1.4"], field="Otomatik", options=[G.TORQUE_CONVERTER, G.AMT, G.MANUAL])
    assert decision.gearbox_class is G.UNKNOWN and decision.question is not None
    assert not decision.gearbox_class.fails_f3
    no_table = classify(["Passat 1.6 TDI"], field="Otomatik")
    assert no_table.gearbox_class is G.UNKNOWN and no_table.question is not None


def test_mixed_table_with_field() -> None:
    dct = classify(["Egea 1.6 Multijet"], field="Otomatik", options=[G.DCT_DRY, G.MANUAL])
    assert dct.gearbox_class is G.DCT_DRY
    manual = classify(["Egea 1.6 Multijet"], field="Manuel", options=[G.DCT_DRY, G.MANUAL])
    assert manual.gearbox_class is G.MANUAL


def test_table_conflicts_never_fail_f3() -> None:
    # Seller says automatic but the variant was manual-only (Egea 1.3 Multijet): ask, do not drop.
    no_auto = classify(["Egea 1.3 Multijet"], field="Otomatik", options=[G.MANUAL])
    assert no_auto.gearbox_class is G.UNKNOWN and no_auto.question is not None
    # AMT token on a variant without AMT: ask.
    odd = classify(["Corolla 1.8 MM"], options=[G.E_CVT])
    assert odd.gearbox_class is G.UNKNOWN and odd.question is not None
    # Real-automatic token on a variant without an automatic: ask.
    impossible = classify(["Egea 1.3 Multijet DCT"], options=[G.MANUAL])
    assert impossible.gearbox_class is G.UNKNOWN and impossible.question is not None


def test_token_with_table() -> None:
    decision = classify(["Megane 1.5 dCi EDC"], options=[G.DCT_WET, G.MANUAL])
    assert decision.gearbox_class is G.DCT_WET and decision.confidence is Confidence.HIGH
    assert decision.accept_tokens == ["EDC"]


def test_conflicting_tokens_ask() -> None:
    decision = classify(["Fiesta Durashift CVT"])
    assert decision.gearbox_class is G.UNKNOWN and decision.question is not None


# --------------------------------------------------------------------------- hybrids, EVs, guards


@pytest.mark.parametrize(
    ("texts", "make"),
    [
        (["Suzuki Swift 1.2 SHVS"], None),
        (["Hyundai i20 1.0 T-GDI iMT"], None),
        (["Puma 1.0 EcoBoost Hybrid mHEV"], "Ford"),
        (["Panda 1.0 Hybrid"], "Fiat"),
    ],
)
def test_mild_hybrids_are_manual(texts: list[str], make: str | None) -> None:
    assert classify(texts, make=make).gearbox_class is G.MANUAL


def test_mild_hybrid_rule_defers_to_a_variant_table_without_manual() -> None:
    # Egea 1.5 T4 Hybrid is a 48 V mild hybrid with a DCT only (models.yaml): never manual / F3 fail.
    decision = classify(["Egea 1.5 T4 Hybrid MHEV"], field="Otomatik", options=[G.DCT_DRY], make="Fiat")
    assert decision.gearbox_class is G.DCT_DRY
    assert classify(["Panda 1.0 Hybrid"], make="Fiat", options=[G.MANUAL]).gearbox_class is G.MANUAL


def test_full_hybrid_needs_full_hybrid_make() -> None:
    assert classify(["Corolla 1.8 Hybrid"], make="Toyota").gearbox_class is G.E_CVT
    assert classify(["C-HR 1.8"], fuel="Hibrit", make="Toyota").gearbox_class is G.E_CVT
    # Kia hybrid: 'HYBRID' is not an e-CVT token; the DCT token decides.
    assert classify(["Niro 1.6 Hybrid DCT"], make="Kia").gearbox_class is G.DCT_DRY
    assert classify(["Niro 1.6 Hybrid"], make="Kia").gearbox_class is G.UNKNOWN


def test_electric_and_manual_guards() -> None:
    ev = classify(["Tesla Model 3"], fuel="Elektrik")
    assert ev.gearbox_class is G.UNKNOWN and ev.question is None
    guarded = classify(["Golf 1.6 manuel klima"], field="Otomatik")
    assert guarded.gearbox_class is G.UNKNOWN  # 'manuel klima' is not a manual gearbox
    assert classify(["Clio 1.5 dCi"], field="Manuel").gearbox_class is G.MANUAL


def test_minimal_token_config() -> None:
    tokens = GearboxTokens.model_validate({"accept": [{"token": "CVT", "hint": "cvt"}], "reject": ["MMT"]})
    assert classify_gearbox(texts=["Auris CVT"], gearbox_field=None, fuel=None, options=[], tokens=tokens).gearbox_class is G.CVT
    assert classify_gearbox(texts=["Auris MMT"], gearbox_field=None, fuel=None, options=[], tokens=tokens).gearbox_class is G.AMT
