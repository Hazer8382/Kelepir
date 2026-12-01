"""Decision list (spec 6.6): exhaustive grid, delivery, AI combine and end-to-end evaluate()."""

from __future__ import annotations

from collections.abc import Callable
from itertools import product

import pytest
from helpers_rules import (
    cash_price,
    clean_facts,
    context,
    corolla_match,
    diagram,
    dp,
    kw,
    make_listing,
    models_catalog,
    provenance,
    real_materials,
    real_rules,
    real_settings,
    report_fact,
    with_parts,
)

from kelepir.core.enums import (
    Category,
    Confidence,
    Delivery,
    FactSource,
    FilterStep,
    GearboxClass,
    KeywordGroup,
    LpgState,
    Part,
    PartStatus,
    PriceStatus,
    SellerType,
    Severity,
    Stage,
    Tier,
)
from kelepir.rules.verdict import BAND_ALINIR, BAND_ALINMAZ, BAND_FIRSAT
from kelepir.core.models import (
    EkspertizInfo,
    Fact,
    FactSheet,
    FilterResult,
    ModelMatch,
    Reason,
    TramerInfo,
    TramerRecord,
)
from kelepir.rules.decision import (
    price_band,
    ROW_PREDICATES,
    DecisionInputs,
    build_inputs,
    combine,
    combine_with_ai,
    decide,
    evaluate,
    low_confidence_threshold,
    risky_threshold,
)
from kelepir.rules.filters import run_filters

SETTINGS = real_settings()
RULES = real_rules()
MATERIALS = real_materials()
CATALOG = models_catalog()
MEDIUM = Confidence.MEDIUM

# =========================================================================== exhaustive grid

_DAMAGE = {
    "R": {"any_r": True, "only_x": False, "gate_ok": False, "gate_open_items": False},
    "X": {"any_r": False, "only_x": True, "gate_ok": False, "gate_open_items": False},
    "F2": {"any_r": False, "only_x": False, "gate_ok": False, "gate_open_items": True},
    "clean": {"any_r": False, "only_x": False, "gate_ok": True, "gate_open_items": False},
    "contradictory": {"any_r": False, "only_x": False, "gate_ok": True, "gate_open_items": True},
}
_INFO = {"detail": (False, True), "row": (True, False), "none": (False, False)}  # (row_level, detail_known)
_R = [0.12, 0.07, 0.02, -0.02, -0.05, -0.10, -0.20, -0.30]  # expensive -> cheap (None handled separately)
_TIER = [Tier.P1, Tier.P3]
_DIST = {0.0: 0.0, 250.0: 2.0, 700.0: 6.0}  # km -> pp (capped at +2 inside, U17)
_P = [0.1, 0.3, 0.7]  # low -> high (None handled separately)
_CONF = [None, Confidence.LOW, Confidence.MEDIUM, Confidence.HIGH]
_ROW_CATEGORIES = {
    1: {Category.ALINMAZ},
    2: {Category.ALINMAZ, Category.ARA},
    3: {Category.DOLANDIRICILIK},
    4: {Category.RISKLI_UCUZ},
    5: {Category.ARA, Category.ALINMAZ},  # round 5: a row the Gözcü never opens is hidden (ALINMAZ)
    6: {Category.ALINIR},
    7: {Category.ARA},
    8: {Category.ARA},
    9: {Category.ARA},
    10: {Category.ALINMAZ},
}


def _inputs(damage: str, bait: bool, scam: bool, user: bool, info: str, r: float | None, tier: Tier, km: float,
            p: float | None, conf: Confidence | None, seller: SellerType = SellerType.PRIVATE) -> DecisionInputs:
    row_level, detail = _INFO[info]
    return DecisionInputs.model_construct(
        **_DAMAGE[damage],
        price_bait=bait,
        user_sent=user,
        tracked=False,
        scam_high=scam,
        r=r,
        r_clean=None,
        r_threshold=None,
        row_level=row_level,
        detail_known=detail,
        p_final_le_budget=p,
        price_confidence=conf,
        distance_km=km,
        seller_type=seller,
        distance_pp=_DIST[km],
        tier=tier,
        extension_year=None,
        clean_profile=False,
        favourite=False,
        budget=None,
        ask_in_budget=None,
        km_over_limit=False,
        km_limit=None,
    )


def _grid() -> dict[tuple, Category]:
    results: dict[tuple, Category] = {}
    for key in product(_DAMAGE, (False, True), (False, True), (False, True), _INFO, [None, *_R], _TIER, _DIST,
                       [None, *_P], _CONF):
        inputs = _inputs(*key)
        decision = decide(inputs, SETTINGS)
        matches = [row for row, predicate in ROW_PREDICATES if predicate(inputs, SETTINGS, MEDIUM)]
        # exactly one category: the first matching row, with that row's category
        assert matches and matches[0] == decision.row, key
        assert decision.category in _ROW_CATEGORIES[decision.row], key
        assert sum(row in matches for row in (6, 7, 8, 9)) <= 1, key  # rows 6-9 are disjoint
        _check_invariants(key, inputs, decision.category, decision.row)
        results[key] = decision.category
    return results


def _check_invariants(key: tuple, i: DecisionInputs, category: Category, row: int) -> None:
    row_only = i.row_level or not i.detail_known
    if i.any_r:
        assert (row, category) == (1, Category.ALINMAZ), key
        return
    if i.price_bait and not row_only:
        assert row == 2 and (category is Category.ARA) is i.user_sent, key
        return
    if category is Category.ALINIR:
        assert i.detail_known and not i.row_level and i.gate_ok and not i.gate_open_items and not i.only_x, key
        assert not i.scam_high and price_band(i) in (BAND_FIRSAT, BAND_ALINIR), key
        assert i.p_final_le_budget is not None and i.p_final_le_budget >= 0.5, key
        assert i.price_confidence in (Confidence.MEDIUM, Confidence.HIGH), key  # never on an unconfirmed price
    if category is Category.RISKLI_UCUZ:
        assert i.only_x and i.r is not None and i.r <= risky_threshold(i, SETTINGS) + 1e-9, key
    if category is Category.DOLANDIRICILIK:
        assert i.scam_high, key
    if i.only_x:
        assert category in (Category.RISKLI_UCUZ, Category.ALINMAZ, Category.DOLANDIRICILIK), key
    if row_only and not i.only_x and not i.scam_high:
        # U16: never a visible ❌ before the detail; round 5: a row waits (⏳ ARA) only when its page will
        # be read - a P3/P4 row (the Gözcü never opens it) or one nobody will open is hidden (ALINMAZ)
        waits = i.tier in (Tier.P1, Tier.P2) and i.detail_expected
        assert (row, category) == (5, Category.ARA if waits else Category.ALINMAZ), key
    if row == 10 and i.r is not None and not i.only_x:
        # U17: ❌ only above the 📞 bands or with the budget out of reach
        assert price_band(i) == BAND_ALINMAZ or (i.p_final_le_budget or 0.0) < 0.2, key


@pytest.fixture(scope="module")
def grid() -> dict[tuple, Category]:
    return _grid()


def test_grid_exactly_one_category(grid: dict[tuple, Category]) -> None:
    assert len(grid) == 5 * 2 * 2 * 2 * 3 * 9 * 2 * 3 * 4 * 4
    assert set(grid.values()) == set(Category)  # every category is reachable


def _monotone(grid: dict[tuple, Category], axis: int, ordered: list, *, stricter_later: bool,
              where: Callable[[tuple], bool] | None = None) -> None:
    """Moving along ``ordered`` on one axis never makes the category less (or more) strict."""
    for key in grid:
        if key[axis] != ordered[0] or (where is not None and not where(key)):
            continue
        values = [grid[key[:axis] + (v,) + key[axis + 1:]].strictness for v in ordered]
        pairs = list(zip(values, values[1:], strict=False))
        if stricter_later:
            assert all(b >= a for a, b in pairs), (key, values)
        else:
            assert all(b <= a for a, b in pairs), (key, values)


def test_grid_cheaper_is_never_stricter(grid: dict[tuple, Category]) -> None:
    _monotone(grid, 5, _R, stricter_later=False)


def test_grid_higher_budget_probability_is_never_stricter(grid: dict[tuple, Category]) -> None:
    _monotone(grid, 8, _P, stricter_later=False)


def test_grid_low_confidence_never_gives_alinir(grid: dict[tuple, Category]) -> None:
    """U17: an unconfirmed price never gives ✅/⭐ on price alone (it widens the 📞 bands instead)."""
    for key, category in grid.items():
        if key[9] in (None, Confidence.LOW):
            assert category is not Category.ALINIR, key


def test_row9_low_confidence_never_gives_alinir_on_price() -> None:
    """U17: a low price confidence never gives ✅/⭐ on price alone -> 📞 'fiyatı teyit et'; the
    upper edges widen by 2.5 points (no ❌ inside the error margin)."""
    low = _detail_inputs(r=-0.13, distance_pp=0.0, price_confidence=Confidence.LOW, p_final_le_budget=0.9)
    decision = decide(low, SETTINGS)
    assert decision.row == 9 and decision.category is Category.ARA and decision.reasons[0].code == "ara_fiyat_teyidi"
    assert decide(low.model_copy(update={"price_confidence": MEDIUM}), SETTINGS).category is Category.ALINIR
    pricey = _detail_inputs(r=0.11, distance_pp=0.0, p_final_le_budget=0.9)
    assert decide(pricey, SETTINGS).category is Category.ALINMAZ
    widened = decide(pricey.model_copy(update={"price_confidence": Confidence.LOW}), SETTINGS)
    assert widened.row == 8 and widened.category is Category.ARA


def test_grid_farther_is_never_better(grid: dict[tuple, Category]) -> None:
    _monotone(grid, 7, [0.0, 250.0, 700.0], stricter_later=True)


def test_grid_clean_gate_is_never_worse_than_open_gate(grid: dict[tuple, Category]) -> None:
    for key, category in grid.items():
        if key[0] == "clean":
            assert category.strictness <= grid[("F2",) + key[1:]].strictness, key


@pytest.mark.parametrize("rule", list(Category))
@pytest.mark.parametrize("ai", [None, *Category])
def test_ai_can_never_upgrade(rule: Category, ai: Category | None) -> None:
    final = combine_with_ai(rule, ai)
    assert final.strictness >= rule.strictness
    assert final in (rule, ai)
    if ai is not None:
        assert final.strictness >= ai.strictness
    assert combine(rule, ai) is final


# =========================================================================== delivery and texts


def _detail_inputs(**overrides) -> DecisionInputs:  # type: ignore[no-untyped-def]
    data = {"gate_ok": True, "r": -0.12, "r_threshold": -0.08, "p_final_le_budget": 0.8, "tier": Tier.P1,
            "price_confidence": MEDIUM, "distance_km": 100.0, "distance_pp": 2.0, "seller_type": SellerType.PRIVATE}
    data.update(overrides)
    return DecisionInputs(**data)


@pytest.mark.parametrize(
    ("overrides", "delivery"),
    [
        ({}, Delivery.LOUD),
        ({"seller_type": SellerType.GALLERY}, Delivery.BUNDLE),
        ({"distance_km": 400.0}, Delivery.BUNDLE),
        ({"distance_km": None}, Delivery.BUNDLE),
        ({"r": -0.09}, Delivery.BUNDLE),
    ],
)
def test_ara_loud_rule(overrides: dict, delivery: Delivery) -> None:
    decision = decide(_detail_inputs(gate_ok=False, gate_open_items=True, **overrides), SETTINGS)
    assert decision.row == 7 and decision.delivery is delivery


def test_row_deliveries() -> None:
    assert decide(_detail_inputs(), SETTINGS).delivery is Delivery.LOUD  # row 6 ALINIR (⭐ band)
    assert decide(_detail_inputs(any_r=True), SETTINGS).delivery is Delivery.SILENT
    scam = _detail_inputs(scam_high=True)
    assert decide(scam, SETTINGS).delivery is Delivery.SILENT
    assert decide(scam.model_copy(update={"user_sent": True}), SETTINGS).delivery is Delivery.LOUD
    assert decide(scam.model_copy(update={"tracked": True}), SETTINGS).delivery is Delivery.LOUD
    risky = _detail_inputs(gate_ok=False, only_x=True, r=-0.30)  # ⚠️ is a silent card (2026-11-30 policy)
    assert decide(risky, SETTINGS).row == 4 and decide(risky, SETTINGS).delivery is Delivery.SILENT
    row = _detail_inputs(row_level=True, detail_known=False)  # ⏳ İnceleniyor never gets a card (U16)
    assert decide(row, SETTINGS).row == 5 and decide(row, SETTINGS).delivery is Delivery.SILENT


def test_thresholds_include_capped_distance() -> None:
    i = _detail_inputs(distance_pp=4.0)  # 450 km: capped at +2 points (U17/U21)
    assert risky_threshold(i, SETTINGS) == pytest.approx(-0.17)
    assert low_confidence_threshold(i, SETTINGS) == pytest.approx(-0.05)
    p3 = _detail_inputs(distance_pp=0.0, tier=Tier.P3)
    assert low_confidence_threshold(p3, SETTINGS) == pytest.approx(-0.15)  # P3: ✅ still only at -15 %


@pytest.mark.parametrize(
    ("overrides", "code"),
    [
        ({"r": 0.12}, "pahali"),
        ({"r": -0.05, "tier": Tier.P3}, "piyasa_fiyatinda"),
        ({"r": None, "tier": Tier.P3}, "adil_deger_yok"),
        ({"km": 190_000, "km_limit": 180_000}, "km_cok_yuksek"),
        ({"p_final_le_budget": 0.1}, "butce_disi"),
        ({"p_final_le_budget": None}, "butce_bilinmiyor"),
        ({"only_x": True, "gate_ok": False, "r": -0.15}, "x_yeterince_ucuz_degil"),
    ],
)
def test_row10_reasons(overrides: dict, code: str) -> None:
    decision = decide(_detail_inputs(**overrides), SETTINGS)
    assert decision.row == 10 and decision.category is Category.ALINMAZ and decision.reasons[0].code == code


# =========================================================================== evaluate()


def _eval(ctx, *, u24: bool = False, **kwargs):  # type: ignore[no-untyped-def]
    """The decision list's own verdict (``rules_only``): since U24 the shown category of a car the
    hard rules do not decide is the AI's (tests/test_rules_u24_u25.py); ``u24=True`` gives that."""
    return evaluate(ctx, settings=SETTINGS, rules=RULES, materials=MATERIALS, catalog=CATALOG,
                    rules_only=not u24, **kwargs)


def _codes(items) -> set[str]:  # type: ignore[no-untyped-def]
    return {i.code for i in items}


def _filters(listing, facts, match=None, hits=()):  # type: ignore[no-untyped-def]
    return run_filters(listing, facts, match or corolla_match(), list(hits), settings=SETTINGS, rules=RULES,
                       catalog=CATALOG, current_year=2026)


def test_user_example_clean_corolla_hybrid_12m_is_alinir() -> None:
    listing, facts = make_listing(), clean_facts()
    fr = _filters(listing, facts)
    assert fr.passed
    ev = _eval(context(listing=listing, facts=facts, filter_result=fr))
    assert ev.category is Category.ALINIR and ev.rule_row == 6 and ev.delivery is Delivery.LOUD
    assert ev.reasons[0].code == "firsat" and ev.tier is Tier.P1  # r -14.8 %: ⭐ FIRSAT band
    assert ev.scores.extra["firsat"] is True and ev.scores.extra["verdict_label"] == "⭐ FIRSAT"
    assert ev.scores.r == pytest.approx(1_150_000 / 1_350_000 - 1)
    assert ev.scores.r_threshold == pytest.approx(-0.03) and ev.scores.distance_pp == 0
    assert {"teyit_tramer", "teyit_yapisal"} <= _codes(ev.reasons)  # printed 'teyit edilecek'
    assert ev.scores.resale == "kolay" and ev.scores.extra["gate_ok"] is True
    assert ev.scores.extra["report_evidence"] == "belge"  # K12: the ekspertiz report is the evidence
    assert ev.scores.extra["offer"]["line"] == "🤝 Teklif: 1.115.000 TL"


def test_user_example_painted_hood_is_alinmaz_kaput_boyali() -> None:
    listing = make_listing(price=cash_price(1_150_000))
    facts = clean_facts(damage=diagram(hood=PartStatus.PAINTED))
    fr = _filters(listing, facts)
    assert fr.passed  # F1-F4 pass: the verdict is shown, silently
    ev = _eval(context(listing=listing, facts=facts, filter_result=fr))
    assert ev.category is Category.ALINMAZ and ev.rule_row == 1 and ev.delivery is Delivery.SILENT
    assert ev.reasons[0].message == "kaput boyalı"
    assert ev.scores.extra["hard_rule_reject"] is True and not ev.questions


@pytest.mark.parametrize(
    ("listing", "facts"),
    [
        (make_listing(make="Peugeot", model="308", engine_text="1.6 THP", title="Peugeot 308 1.6 THP",
                      family_key=None, fuel="Benzin"), clean_facts()),
        (make_listing(price=cash_price(1_400_000)), clean_facts()),
        (make_listing(gearbox_class=GearboxClass.MANUAL), clean_facts()),
        (make_listing(), clean_facts(heavy_damage=True)),
        (make_listing(), clean_facts(lpg=LpgState.PRESENT)),
    ],
    ids=["peugeot_16_thp", "price_14m", "manual", "heavy_damage", "lpg"],
)
def test_user_examples_not_shown(listing, facts) -> None:  # type: ignore[no-untyped-def]
    match = None if listing.make == "Peugeot" else corolla_match()
    fr = _filters(listing, facts, match=match)
    ev = _eval(context(listing=listing, facts=facts, filter_result=fr, match=match or ModelMatch()))
    assert not fr.passed and ev.category is None and not ev.shown


def test_gate_hood_unknown_r_minus_15_is_ara() -> None:
    facts = clean_facts(damage=diagram(hood=PartStatus.UNKNOWN))
    ev = _eval(context(facts=facts, p50=round(1_150_000 / 0.85)))
    assert ev.scores.r == pytest.approx(-0.15, abs=1e-4)
    assert ev.category is Category.ARA and ev.rule_row == 7
    assert ev.questions[0].code == "soru_hood"
    assert any(r.code == "hasar_hood_unknown" for r in ev.reasons)


def test_gate_two_same_side_doors_replaced_pillar_unknown_is_ara() -> None:
    facts = clean_facts(damage=diagram(front_left_door=PartStatus.REPLACED, rear_left_door=PartStatus.REPLACED))
    ev = _eval(context(facts=facts))
    assert ev.category is Category.ARA and ev.rule_row == 7
    assert any("door_replaced_b_pillar_unknown" in q.code for q in ev.questions)


def test_ai_alinir_with_painted_hood_is_alinmaz() -> None:
    """U24: a hard-rule (R) verdict is final; the AI's ALINIR never shows a hidden car."""
    facts = clean_facts(damage=diagram(hood=PartStatus.PAINTED))
    ev = _eval(context(facts=facts, stage=Stage.DEEP, ai_category=Category.ALINIR), u24=True)
    assert ev.category is Category.ALINMAZ and ev.ai_category is Category.ALINIR and ev.stage is Stage.DEEP
    assert ev.scores.extra["hidden"] is True and ev.scores.extra["authority"] == "kural"
    assert "kaput boyalı" in [r.message for r in ev.reasons]


def test_ai_decides_every_car_the_hard_rules_do_not() -> None:
    """U24 (2026-11-30 evening, replaces 'the AI can never upgrade'): the AI's verdict is the category
    of a car outside the hard rules - a downgrade as well as an upgrade; U25 İnceleme stays the user's."""
    down = _eval(context(stage=Stage.DEEP, ai_category=Category.ARA,
                         ai_reasons=[Reason(code="yz_kronik", message="kronik sorun: 12V akü")]), u24=True)
    assert down.category is Category.ARA and down.rule_row == 6 and down.scores.extra["authority"] == "yz"
    assert down.reasons[0].code == "yz_karari" and down.reasons[0].message == "kronik sorun: 12V akü"
    assert "alinir" not in _codes(down.reasons)
    up = _eval(context(p50=1_190_000, stage=Stage.DEEP, ai_category=Category.ALINIR), u24=True)
    assert up.category is Category.ALINIR and up.delivery is Delivery.LOUD  # rule ARA (r -3.4 % is ✅ too)
    unsure = _eval(context(facts=clean_facts(damage=diagram(hood=PartStatus.UNKNOWN)), stage=Stage.DEEP,
                           ai_category=Category.ALINIR), u24=True)
    assert unsure.category is Category.ARA and unsure.scores.extra["inceleme"]["source"] == "kural"
    scam = _eval(context(stage=Stage.DEEP, ai_category=Category.DOLANDIRICILIK), u24=True)
    assert scam.category is Category.DOLANDIRICILIK


def test_note_turns_ara_into_alinir() -> None:
    """Spec 10: note 'kaput orijinal, tramer 2023 12k, LPG yok' -> ARA becomes ALINIR; since U18 the
    missing report no longer blocks it once hood and roof are known clean (first action: the report)."""
    listing = make_listing(make="Renault", model="Clio", engine_text="1.0 TCe", package_text="Touch",
                           title="Renault Clio 1.0 TCe X-Tronic Touch", fuel=None,
                           gearbox_class=GearboxClass.CVT, price=cash_price(1_000_000), family_key=None)
    match = ModelMatch(family_key="clio_5_hb", tier=Tier.P1, make="Renault", model="Clio")
    before = FactSheet(damage=diagram(hood=PartStatus.UNKNOWN), heavy_damage=False)
    ev_before = _eval(context(listing=listing, facts=before, match=match, p50=1_150_000))
    assert ev_before.category is Category.ARA
    assert {"soru_hood", "soru_lpg", "soru_tramer"} <= _codes(ev_before.questions)

    hood_listing = Fact.damage(Part.HOOD, PartStatus.UNKNOWN, source=FactSource.LISTING)
    hood_seller = Fact.damage(Part.HOOD, PartStatus.ORIGINAL, source=FactSource.SELLER_PHONE, evidence="telefon")
    after_note = FactSheet(
        damage=with_parts(diagram(), dp(Part.HOOD, source=FactSource.SELLER_PHONE)),
        heavy_damage=False,
        lpg=LpgState.NONE,
        tramer=TramerInfo(records=[TramerRecord(amount_tl=12_000, year=2023)]),
        provenance=provenance(hood_listing, hood_seller),
    )
    ev_note = _eval(context(listing=listing, facts=after_note, match=match, p50=1_150_000))
    assert ev_note.category is Category.ALINIR and ev_note.rule_row == 6
    assert ev_note.scores.extra["first_action"] == "📄 Ekspertiz raporu iste"
    assert "ekspertiz_yok" not in _codes(ev_note.reasons) and "soru_ekspertiz" in _codes(ev_note.questions)
    after = after_note.model_copy(update={
        "ekspertiz": EkspertizInfo(present=True),
        "provenance": provenance(hood_listing, hood_seller, report_fact()),
    })
    ev_after = _eval(context(listing=listing, facts=after, match=match, p50=1_150_000))
    assert ev_after.category is Category.ALINIR and ev_after.rule_row == 6
    assert ev_after.scores.extra["first_action"] is None
    # Tramer is read nominally (rules.yaml calibration.tramer_nominal: all): amount / current K.
    assert ev_after.scores.tramer_ratio == pytest.approx(12_000 / 1_450_000)


def test_price_bait_row2() -> None:
    listing = make_listing(price=cash_price(None, PriceStatus.PLACEHOLDER, amount=1_111_111))
    user = _eval(context(listing=listing))
    assert user.category is Category.ARA and user.rule_row == 2 and user.delivery is Delivery.SILENT
    assert [q.code for q in user.questions] == ["soru_nakit_fiyat"]
    auto = _eval(context(listing=listing, user_sent=False))
    assert auto.category is Category.ALINMAZ and auto.rule_row == 2


def test_scam_row3() -> None:
    facts = clean_facts(scam_signals=["deposit_request"])
    ev = _eval(context(facts=facts))
    assert ev.category is Category.DOLANDIRICILIK and ev.delivery is Delivery.LOUD  # user-sent
    assert "kapora / ön ödeme isteniyor" in [r.message for r in ev.reasons]
    quiet = _eval(context(facts=facts, user_sent=False))
    assert quiet.delivery is Delivery.SILENT
    assert _eval(context(facts=facts, user_sent=False, tracked=True)).delivery is Delivery.LOUD


def test_risky_cheap_row4_only_for_c_pillar_exception() -> None:
    facts = clean_facts(damage=with_parts(diagram(), dp(Part.C_PILLAR_LEFT, PartStatus.LOCAL_PAINTED)))
    cheap = _eval(context(facts=facts, listing=make_listing(price=cash_price(1_000_000))))
    assert cheap.category is Category.RISKLI_UCUZ and cheap.delivery is Delivery.SILENT and cheap.rule_row == 4
    assert any(r.severity is Severity.X for r in cheap.reasons) and cheap.scores.extra["hidden"] is False
    not_cheap = _eval(context(facts=facts, listing=make_listing(price=cash_price(1_000_000)), p50=1_100_000))
    assert not_cheap.category is Category.ALINMAZ and not_cheap.reasons[0].code == "x_yeterince_ucuz_degil"
    # U24/U25: no longer hidden for its price; the C-pillar local paint is the user's call (İnceleme)
    assert not_cheap.scores.extra["hidden"] is False
    shown = _eval(context(facts=facts, listing=make_listing(price=cash_price(1_000_000)), p50=1_100_000), u24=True)
    assert shown.category is Category.ARA and shown.scores.extra["inceleme"]["reason"] == "sol C direği lokal boyalı"
    assert shown.scores.extra["hidden"] is False and shown.scores.extra["verdict_label"] == "🔍 İnceleme"


def test_row_level_row5() -> None:
    ctx = context(facts=FactSheet(), row_level=True, user_sent=False)
    ev = _eval(ctx)
    assert ev.category is Category.ARA and ev.rule_row == 5 and ev.delivery is Delivery.SILENT
    assert [q.code for q in ev.questions] == ["soru_ilan_detayi"]
    assert ev.scores.extra["pending_detail"] is True and ev.scores.extra["verdict_label"] == "⏳ İnceleniyor"
    assert ev.scores.extra["offer"] is None and ev.scores.extra["olur"] is None
    pricey = _eval(context(facts=FactSheet(), row_level=True, listing=make_listing(price=cash_price(1_250_000))))
    assert pricey.category is Category.ARA and pricey.rule_row == 5  # U16: never ❌ for the price unopened


def test_budget_reachable_by_negotiation_row8() -> None:
    ev = _eval(context(p_budget=0.35, listing=make_listing(price=cash_price(1_200_000))))
    assert ev.category is Category.ARA and ev.rule_row == 8 and ev.reasons[0].code == "ara_pazarlik"
    assert "teklif ver" in ev.reasons[0].message  # calibration: the ask is above the budget


def test_low_confidence_row9() -> None:
    ev = _eval(context(listing=make_listing(price=cash_price(1_150_000)), confidence=Confidence.LOW))
    assert ev.category is Category.ARA and ev.rule_row == 9 and ev.reasons[0].code == "ara_fiyat_teyidi"
    near = _eval(context(confidence=Confidence.LOW, p50=1_150_000))  # r 0 %: 'teklif ver', price unconfirmed
    assert near.category is Category.ARA and near.rule_row == 8 and "fiyat güveni düşük" in near.reasons[0].message


def test_row10_expensive_and_no_fair_value() -> None:
    assert _eval(context(p50=1_000_000)).reasons[0].code == "pahali"
    p3 = _eval(context(p50=1_200_000, tier=Tier.P3, match=corolla_match(Tier.P3)))
    assert p3.category is Category.ALINMAZ and p3.reasons[0].code == "piyasa_fiyatinda"
    none = _eval(context(p50=None))  # P1 without a market value: asked, never rejected for it
    assert none.category is Category.ARA and none.rule_row == 9 and none.reasons[0].code == "ara_fiyat_teyidi"
    none_p3 = _eval(context(p50=None, tier=Tier.P3, match=corolla_match(Tier.P3)))
    assert none_p3.category is Category.ALINMAZ and none_p3.reasons[0].code == "adil_deger_yok"


def test_distance_tightens_threshold() -> None:
    """U17/U21: the distance makes r look at most 2 points dearer and is never printed."""
    far = make_listing(city="İstanbul")
    ev = _eval(context(listing=far, distance_km=450.0))
    assert ev.scores.distance_pp == 2 and ev.scores.r_threshold == pytest.approx(-0.05)
    assert ev.category is Category.ALINIR
    edge = round(1_150_000 / 0.965)  # r -3.5 %
    assert _eval(context(p50=edge)).category is Category.ALINIR
    far_edge = _eval(context(listing=make_listing(city="İstanbul"), p50=edge, distance_km=450.0))
    assert far_edge.category is Category.ARA
    assert not any("uzaklık" in r.message for r in far_edge.reasons)
    unknown_city = make_listing(city=None)
    assert _eval(context(listing=unknown_city, distance_km=None)).scores.distance_pp == 2


def test_extension_year_uses_normal_threshold() -> None:
    """D1: an extension year keeps the tier bands; the row-10 text names the extension year."""
    ev = _eval(context(match=corolla_match(extension_year=True)))
    assert ev.scores.r_threshold == pytest.approx(-0.03) and ev.category is Category.ALINIR
    pricey = _eval(context(match=corolla_match(extension_year=True), p50=1_000_000))
    assert pricey.category is Category.ALINMAZ and pricey.rule_row == 10
    message = pricey.reasons[0].message
    assert pricey.reasons[0].code == "pahali" and "uzatma yılı" in message and "piyasanın %15 üstünde" in message


def test_lpg_gate_for_petrol_cars() -> None:
    petrol = {"make": "Renault", "model": "Clio", "engine_text": "1.0 TCe", "title": "Renault Clio 1.0 TCe",
              "gearbox_class": GearboxClass.CVT, "family_key": None}
    benzin = _eval(context(listing=make_listing(fuel="Benzin", **petrol)))
    assert benzin.category is Category.ALINIR  # fuel exactly 'Benzin' and no LPG cue
    unknown_fuel = _eval(context(listing=make_listing(fuel=None, **petrol)))
    assert unknown_fuel.category is Category.ARA and "soru_lpg" in _codes(unknown_fuel.questions)
    cue = kw(KeywordGroup.LPG, "lpg", "LPG", severity=Severity.F2)
    with_cue = _eval(context(listing=make_listing(fuel="Benzin", **petrol), keyword_hits=[cue]))
    assert with_cue.category is Category.ARA
    confirmed = _eval(context(listing=make_listing(fuel=None, **petrol), facts=clean_facts(lpg=LpgState.NONE)))
    assert confirmed.category is Category.ALINIR


def test_heavy_damage_unknown_is_ara() -> None:
    ev = _eval(context(facts=clean_facts(heavy_damage=None)))
    assert ev.category is Category.ARA and ev.questions[0].code == "soru_agir_hasar"


def test_late_heavy_damage_fact_rejects_deterministically() -> None:
    ev = _eval(context(facts=clean_facts(heavy_damage=True), stage=Stage.DEEP))
    assert ev.category is Category.ALINMAZ and ev.reasons[0].message == "ağır hasar kayıtlı"


def test_failed_filter_has_no_category() -> None:
    fr = FilterResult.fail(FilterStep.F3, [Reason(code="f3_manuel", message="manuel şanzıman")])
    ev = _eval(context(filter_result=fr))
    assert ev.category is None and not ev.shown and ev.reasons[0].code == "f3_manuel"


def test_tramer_bands_drive_category() -> None:
    high = clean_facts(tramer=TramerInfo(records=[TramerRecord(amount_tl=507_500, year=2026)]))
    ev = _eval(context(facts=high))
    assert ev.category is Category.ALINMAZ and any("tramer %35" in r.message for r in ev.reasons)
    mid = clean_facts(tramer=TramerInfo(records=[TramerRecord(amount_tl=217_500, year=2026)]))
    assert _eval(context(facts=mid)).category is Category.ARA
    low = clean_facts(tramer=TramerInfo(records=[TramerRecord(amount_tl=20_000, year=2026)]))
    assert _eval(context(facts=low)).category is Category.ALINIR


def test_mechanical_is_a_cost_note_and_legal_is_a_question() -> None:
    mech = _eval(context(facts=clean_facts(mechanical=["DPF temizliği gerekiyor"])))
    assert mech.category is Category.ALINIR and "yakin_masraf" in _codes(mech.reasons)
    legal = _eval(context(facts=clean_facts(legal=["rehinli"])))
    assert legal.category is Category.ARA and "soru_hukuki" in _codes(legal.questions)


def test_keyword_hits_in_f5() -> None:
    structural = kw(KeywordGroup.STRUCTURAL, "sasi_islemli", "şasi işlemli", severity=Severity.R)
    assert _eval(context(keyword_hits=[structural])).category is Category.ALINMAZ
    hood = kw(KeywordGroup.HOOD, "kaput_boya", "kaput boyalı olabilir")
    assert _eval(context(keyword_hits=[hood])).category is Category.ARA
    negated = kw(KeywordGroup.STRUCTURAL, "sasi_islemli", "şasi işlemi yoktur", severity=Severity.R, negated=True)
    assert _eval(context(keyword_hits=[negated])).category is Category.ALINIR


def test_filter_flags_block_alinir() -> None:
    error = Reason(code="egea_2021_auto", message="2021 otomatik Egea yok", severity=Severity.F2, step=FilterStep.F1)
    ev = _eval(context(filter_result=FilterResult.ok(tier=Tier.P1, flags=[error])))
    assert ev.category is Category.ARA
    listing = make_listing(gearbox_class=GearboxClass.UNKNOWN)
    match = corolla_match(gearbox_options=[GearboxClass.CVT, GearboxClass.AMT])
    fr = _filters(listing, clean_facts(), match=match)
    gearbox = _eval(context(listing=listing, filter_result=fr, match=match))
    assert gearbox.category is Category.ARA and "soru_sanziman" in _codes(gearbox.questions)


def test_build_inputs_and_determinism() -> None:
    ctx = context()
    inputs = build_inputs(ctx, settings=SETTINGS, rules=RULES, materials=MATERIALS, catalog=CATALOG)
    assert inputs.gate_ok and not inputs.any_r and inputs.distance_pp == 0
    first, second = _eval(ctx), _eval(ctx)
    assert first.model_dump() == second.model_dump()
    assert first.scores.scam_level == "low" and first.scores.motivated_score == 0
    assert first.scores.extra["rule_category"] == "ALINIR" and first.scores.extra["decision_row"] == 6
