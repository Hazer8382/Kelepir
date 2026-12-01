"""U15-U19 (2026-11-30 afternoon) and the user's calibration: bands, hidden/pending flags, offers,
favourites, olur score, report policy, appeal. Owner: C (rules)."""

from __future__ import annotations

import pytest
from helpers_rules import (
    AS_OF,
    CONFIG_DIR,
    cash_price,
    clean_facts,
    context,
    diagram,
    dp,
    make_listing,
    real_materials,
    real_rules,
    real_settings,
)

from kelepir.config.loader import load_models
from kelepir.config.schemas import ModelsFile
from kelepir.core.enums import Category, Confidence, Delivery, Part, PartStatus, Tier
from kelepir.core.errors import ConfigError
from kelepir.core.models import (
    Evaluation,
    FactSheet,
    FilterResult,
    ModelMatch,
    Negotiation,
    Reason,
    Scores,
    TramerInfo,
)
from kelepir.rules._config import OlurOptions
from kelepir.rules.decision import DecisionInputs, decide, edge_lifted, evaluate, price_band, report_required
from kelepir.rules.favourites import (
    appeal_factor,
    favourite_for,
    favourites,
    maintenance_reserve,
)
from kelepir.rules.olur import olur_score
from kelepir.rules.tramer import assess_tramer
from kelepir.rules.verdict import (
    favourite_line,
    hidden_reason,
    is_firsat,
    is_hidden,
    is_pending_detail,
    offer_line,
    verdict_label,
)

SETTINGS = real_settings()
RULES = real_rules()
MATERIALS = real_materials()
CATALOG = load_models(cfg_dir=CONFIG_DIR)
MEDIUM = Confidence.MEDIUM


def _inputs(**overrides) -> DecisionInputs:  # type: ignore[no-untyped-def]
    data = {"gate_ok": True, "r": -0.12, "p_final_le_budget": 0.9, "tier": Tier.P1, "price_confidence": MEDIUM,
            "distance_km": 0.0, "distance_pp": 0.0}
    data.update(overrides)
    return DecisionInputs(**data)


def _neg(p: float = 1.0, budget: int = 1_150_000) -> Negotiation:
    return Negotiation(prior_pct=6.5, prior_range_pct=(5.0, 8.0), floor_pct=2.0, p_final_le_budget=p, budget=budget,
                       expected_final=None)


def _match(family: str, tier: Tier = Tier.P1, **kw) -> ModelMatch:  # type: ignore[no-untyped-def]
    return ModelMatch(family_key=family, tier=tier, make=kw.pop("make", "Renault"), model=kw.pop("model", "Clio"), **kw)


def _ev(*, family: str, price: int, p50: int, facts: FactSheet | None = None, km: int = 100_000,
        make: str = "Renault", model: str = "Clio", fuel: str = "Benzin", u24: bool = False,
        **ctx) -> Evaluation:  # type: ignore[no-untyped-def]
    """The decision list's own verdict (U17/U19 acceptance of the rules' numbers); since U24 the shown
    category of these cars is the AI's (``u24=True``: tests/test_rules_u24_u25.py)."""
    listing = make_listing(make=make, model=model, title=f"{make} {model}", engine_text=None, package_text=None,
                           fuel=fuel, km=km, price=cash_price(price), family_key=family, model_year=2020)
    c = context(listing=listing, facts=facts if facts is not None else clean_facts(ekspertiz=None), p50=p50,
                match=_match(family, make=make, model=model), **ctx)
    c = c.model_copy(update={"negotiation": ctx.get("negotiation") or Negotiation(
        prior_pct=6.5, prior_range_pct=(5.0, 8.0), floor_pct=2.0, p_final_le_budget=1.0 if price <= 1_150_000 else 0.8,
        budget=1_150_000, expected_final=round(price * 0.935))})
    return evaluate(c, settings=SETTINGS, rules=RULES, materials=MATERIALS, catalog=CATALOG, rules_only=not u24)


# =========================================================================== bands (U17)


@pytest.mark.parametrize(
    ("r", "band"),
    [(-0.09, "firsat"), (-0.08, "firsat"), (-0.05, "alinir"), (-0.03, "alinir"), (0.0, "ara"), (0.05, "ara"),
     (0.07, "ara_dusuk"), (0.10, "ara_dusuk"), (0.11, "alinmaz")],
)
def test_bands_p1(r: float, band: str) -> None:
    assert price_band(_inputs(r=r)) == band


def test_p3_p4_shift_and_no_low_priority_band() -> None:
    assert price_band(_inputs(r=-0.16, tier=Tier.P3)) == "alinir"  # ✅ still only at -15 %
    assert price_band(_inputs(r=-0.10, tier=Tier.P4)) == "ara"
    assert price_band(_inputs(r=-0.05, tier=Tier.P4)) == "alinmaz"  # no low-priority 📞 for P3/P4


def test_distance_is_capped_at_two_points() -> None:
    assert price_band(_inputs(r=-0.04, distance_pp=6.0)) == "ara"  # -4 % + 2 = -2 %
    assert price_band(_inputs(r=-0.06, distance_pp=6.0)) == "alinir"  # +6 would have made it 0 %


def test_low_confidence_widens_upper_edges_and_never_gives_alinir() -> None:
    assert price_band(_inputs(r=0.07, price_confidence=Confidence.LOW)) == "ara"  # 5 + 2.5
    assert price_band(_inputs(r=0.12, price_confidence=Confidence.LOW)) == "ara_dusuk"  # 10 + 2.5
    decision = decide(_inputs(r=-0.20, price_confidence=Confidence.LOW), SETTINGS)
    assert decision.category is Category.ARA and decision.row == 9


def test_edge_tolerance_only_when_everything_is_clean() -> None:
    near = _inputs(r=-0.025)
    assert price_band(near) == "ara" and not edge_lifted(near)
    clean = near.model_copy(update={"clean_profile": True})
    assert price_band(clean) == "alinir" and edge_lifted(clean)
    assert price_band(clean.model_copy(update={"price_confidence": Confidence.LOW})) == "ara"


def test_ask_above_budget_is_never_alinir() -> None:
    """Calibration principle 1: ✅ only within the budget; above it 📞 'ara, teklif ver'."""
    above = _inputs(r=-0.20, ask_in_budget=False, p_final_le_budget=0.8)
    decision = decide(above, SETTINGS)
    assert decision.category is Category.ARA and decision.row == 8 and "teklif ver" in decision.reasons[0].message
    assert decide(above.model_copy(update={"p_final_le_budget": 0.1}), SETTINGS).category is Category.ALINMAZ


# =========================================================================== U17 acceptance (Clio 5 1.3 TCe)


@pytest.mark.parametrize(
    ("price", "category", "firsat", "opening"),
    [(1_100_000, Category.ARA, False, 1_065_000), (1_080_000, Category.ALINIR, False, 1_045_000),
     (1_030_000, Category.ALINIR, True, 995_000)],
)
def test_user_clio_example(price: int, category: Category, firsat: bool, opening: int) -> None:
    facts = clean_facts(ekspertiz=None, damage=diagram(front_left_door=PartStatus.LOCAL_PAINTED,
                                                       rear_left_door=PartStatus.LOCAL_PAINTED),
                        tramer=TramerInfo(declared_none=True, total_tl=0))
    ev = _ev(family="clio5_13tce", price=price, p50=1_120_000, facts=facts)
    assert ev.category is category and is_firsat(ev) is firsat
    assert ev.scores.extra["offer"]["opening"] == opening
    assert offer_line(ev) == f"🤝 Teklif: {opening:,} TL".replace(",", ".")
    assert ev.scores.extra["favourite"]["key"] == "clio5"
    if category is Category.ALINIR and not firsat:
        assert ev.scores.extra["first_action"] == "📄 Ekspertiz raporu iste"  # U18
    assert not any("pazarlığa gerek" in r.message for r in ev.reasons)


# =========================================================================== U15 / U16 flags


def test_r_is_hidden_with_its_reason() -> None:
    ev = evaluate(context(facts=clean_facts(damage=diagram(hood=PartStatus.REPLACED))), settings=SETTINGS,
                  rules=RULES, materials=MATERIALS)
    assert ev.category is Category.ALINMAZ and is_hidden(ev)
    assert hidden_reason(ev) == "kesin kural: kaput değişen" and ev.scores.extra["offer"] is None


def test_scam_and_filter_failures_are_hidden() -> None:
    scam = evaluate(context(facts=clean_facts(scam_signals=["deposit_request"])), settings=SETTINGS, rules=RULES,
                    materials=MATERIALS)
    assert scam.category is Category.DOLANDIRICILIK and is_hidden(scam)
    from kelepir.core.enums import FilterStep

    failed = FilterResult.fail(FilterStep.F1, [Reason(code="x_puretech", message="1.2 PureTech", step=FilterStep.F1)])
    ev = evaluate(context(filter_result=failed), settings=SETTINGS, rules=RULES, materials=MATERIALS)
    assert ev.category is None and is_hidden(ev) and hidden_reason(ev) == "1.2 PureTech"


def test_row_level_placeholder_price_is_pending_not_rejected() -> None:
    from kelepir.core.enums import PriceStatus

    listing = make_listing(price=cash_price(None, PriceStatus.PLACEHOLDER, amount=1_111_111))
    ev = evaluate(context(listing=listing, facts=FactSheet(), row_level=True, user_sent=False), settings=SETTINGS,
                  rules=RULES, materials=MATERIALS)
    assert ev.category is Category.ARA and ev.rule_row == 5 and is_pending_detail(ev)
    assert verdict_label(ev) == "⏳ İnceleniyor" and ev.delivery is Delivery.SILENT


# =========================================================================== U19 favourites


def test_favourite_ceiling_and_olur() -> None:
    facts = clean_facts(ekspertiz=None, damage=diagram(rear_right_door=PartStatus.PAINTED,
                                                       rear_right_fender=PartStatus.PAINTED),
                        tramer=TramerInfo(total_tl=35_000))
    kw = {"make": "Toyota", "model": "Corolla", "fuel": "Hibrit", "km": 180_000}
    asking = _ev(family="corolla_e210_sedan_hybrid", price=1_220_000, p50=1_250_000, facts=facts, **kw)
    assert asking.category is Category.ARA and asking.rule_row == 8
    assert asking.negotiation is not None and asking.negotiation.budget == 1_200_000
    assert asking.scores.extra["olur"]["level"] == "yuksek"
    assert favourite_line(asking) == "⭐ Favori · Olur: 🟢 yüksek"
    assert asking.scores.extra["tramer_band"] == "%3 altı"  # nominal 35k / K, no CPI straddle
    reserve = asking.scores.extra["maintenance_reserve"]
    assert reserve["cost_tl"] == [30_000, 50_000] and "invertör" in reserve["line"]
    cheaper = _ev(family="corolla_e210_sedan_hybrid", price=1_190_000, p50=1_250_000, facts=facts, **kw)
    assert cheaper.category is Category.ALINIR  # over 1.15 M but inside the Corolla Hybrid ceiling


def test_favourite_km_hard_limit() -> None:
    ev = _ev(family="megane4_13tce", price=980_000, p50=1_150_000, km=190_000, model="Megane")
    assert ev.category is Category.ALINMAZ and ev.reasons[0].code == "km_cok_yuksek" and not is_hidden(ev)
    ok = _ev(family="megane4_13tce", price=980_000, p50=1_150_000, km=160_000, model="Megane")
    assert ok.category is Category.ALINIR


def test_megane_dci_needs_a_report_and_gets_the_clutch_lever() -> None:
    ev = _ev(family="megane4_15dci_110", price=980_000, p50=1_090_000, model="Megane", fuel="Dizel")
    assert ev.category is Category.ARA and ev.rule_row == 7
    reason = next(r for r in ev.reasons if r.code == "ekspertiz_sart")
    assert "şart" in reason.message
    assert any(r.code == "pazarlik_kozu" and "kavrama" in r.message for r in ev.reasons)
    assert any(q.code == "soru_ekspertiz_sart" for q in ev.questions)


def test_appeal_factor_moves_the_band() -> None:
    """Calibration principle 2: Egea 1.6 MJ DCT is worth ~9 % under its market asks to the user."""
    ev = _ev(family="egea_16_mjet_130_dct", price=1_070_000, p50=1_124_000, make="Fiat", model="Egea", fuel="Dizel")
    assert ev.scores.extra["appeal"] == pytest.approx(0.91)
    assert ev.scores.extra["r_market"] == pytest.approx(1_070_000 / 1_124_000 - 1)  # -4.8 %: ✅ on the market
    assert ev.scores.r == pytest.approx(1_070_000 / (1_124_000 * 0.91) - 1)  # +4.6 % on the user's value
    assert ev.category is Category.ARA and ev.reasons[0].code == "ara_teklif"


def test_tramer_nominal_vs_cpi() -> None:
    info = TramerInfo(total_tl=95_000)
    cpi = assess_tramer(info, model_year=2019, current_k=1_481_372, k_history=None, rules=RULES.tramer)
    nominal = assess_tramer(info, model_year=2019, current_k=1_481_372, k_history=None, rules=RULES.tramer,
                            nominal=True)
    assert cpi.straddles and cpi.ratio_high > 0.6
    assert not nominal.straddles and nominal.ratio_high == pytest.approx(95_000 / 1_481_372)


def test_olur_score_example() -> None:
    from kelepir.rules.tramer import TramerAssessment

    straddle = TramerAssessment(known=True, ratio_low=0.02, ratio_high=0.24, straddles=True)
    score = olur_score(band="ara", low_confidence=False, favourite=True, km_no_penalty_max=220_000, painted=2,
                       replaced=0, open_items=1, hood_roof_unknown=False, tramer=straddle, p_budget=1.0,
                       km=180_000, opts=OlurOptions())
    assert score.score == 81 and score.label == "🟢 yüksek"
    poor = olur_score(band="alinmaz", low_confidence=False, favourite=False, painted=4, replaced=1, open_items=3,
                      hood_roof_unknown=True, tramer=None, p_budget=0.1, km=230_000, opts=OlurOptions())
    assert poor.level == "dusuk"


# =========================================================================== models.yaml data


def test_favourites_and_policies_in_models_yaml() -> None:
    specs = {s.key: s for s in favourites(CATALOG)}
    assert set(specs) == {"corolla_18_hybrid", "clio5", "megane4"}
    assert specs["corolla_18_hybrid"].budget_ceiling == 1_200_000 and specs["corolla_18_hybrid"].km_no_penalty_max == 220_000
    assert specs["clio5"].budget_ceiling == specs["megane4"].budget_ceiling == 1_170_000
    for spec in specs.values():
        for family in spec.families:
            assert CATALOG.family(family) is not None, family
            assert maintenance_reserve(CATALOG, family, km=100_000, model_year=2020, current_year=2026) is not None
    assert favourite_for(CATALOG, "megane4_12tce") is None  # P3 engine left out
    assert specs["clio5"].families == ["clio5_13tce"]  # U23: the 1.0 X-Tronic is never shown
    assert report_required(CATALOG, "megane4_15dci_110") and report_required(CATALOG, "megane4_15bluedci")
    assert not report_required(CATALOG, "megane4_13tce")
    assert appeal_factor(CATALOG, "egea_16_mjet_130_dct") == pytest.approx(0.91)
    assert appeal_factor(CATALOG, "chr_ax10_hybrid") == pytest.approx(0.97)
    assert appeal_factor(CATALOG, "clio5_10tce_xtronic") == 1.0  # U23: dropped with the family
    assert appeal_factor(CATALOG, "corolla_e210_sedan_hybrid") == 1.0


def test_invalid_favourites_raise() -> None:
    bad = ModelsFile.model_validate({"defaults": {"unlisted_tier": "P4"}, "families": [],
                                     "extensions": {"favourites": [{"key": "x", "label": "X", "families": []}]}})
    with pytest.raises(ConfigError):
        favourites(bad)


def test_verdict_helpers_on_plain_evaluations() -> None:
    ev = Evaluation(category=Category.ARA, scores=Scores(extra={"pending_detail": True}), created_at=AS_OF)
    assert verdict_label(ev) == "⏳ İnceleniyor" and offer_line(ev) is None and favourite_line(ev) is None
    assert verdict_label(Evaluation(category=Category.ALINIR, created_at=AS_OF)) == "✅ ALINIR"
    assert dp(Part.HOOD).part is Part.HOOD  # helper sanity
