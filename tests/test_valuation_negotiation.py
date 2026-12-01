"""Negotiation model: P(final <= budget) monotonicity, seller priors and signals, scenarios."""

from __future__ import annotations

from datetime import datetime, timedelta

import pytest
from helpers_valuation import corolla

from kelepir.config.settings import Settings
from kelepir.core.enums import Confidence, FactSource, KeywordGroup, Part, PartStatus, SellerType
from kelepir.core.models import DamagePart, FactSheet, FairValue, KeywordHit, Observation, TramerInfo
from kelepir.core.timeutil import tr_tz
from kelepir.valuation.negotiation import (
    count_price_cuts,
    estimate_negotiation,
    probability_final_le_budget,
)

BUDGET = 1_150_000
NOV = datetime(2026, 11, 20, 12, 0, tzinfo=tr_tz())


def _hit(group: KeywordGroup, text: str, *, negated: bool = False) -> KeywordHit:
    return KeywordHit(keyword_id=f"{group.value}_x", group=group.value, matched_text=text, negated=negated)


def _obs(days_ago: int, price: int) -> Observation:
    return Observation(listing_id=1, observed_at=NOV - timedelta(days=days_ago), price_cash=price, channel="imap")


def _fv(p50: int, spread: float = 0.06) -> FairValue:
    return FairValue(p25=round(p50 * (1 - spread)), p50=p50, p75=round(p50 * (1 + spread)), n=10,
                     confidence=Confidence.MEDIUM, method="comps_tsb")


# --------------------------------------------------------------------------- probability


def test_probability_monotone_in_ask_budget_and_range() -> None:
    asks = range(1_100_000, 1_400_001, 10_000)
    probs = [probability_final_le_budget(a, 2.5, 10.5, BUDGET) for a in asks]
    assert all(0.0 <= p <= 1.0 for p in probs)
    assert all(later <= earlier for earlier, later in zip(probs, probs[1:]))
    assert probs[0] == 1.0 and probs[-1] == 0.0
    budgets = [probability_final_le_budget(1_250_000, 2.5, 10.5, b) for b in range(1_100_000, 1_250_001, 10_000)]
    assert all(later >= earlier for earlier, later in zip(budgets, budgets[1:]))
    widths = [probability_final_le_budget(1_250_000, 2.0, high, BUDGET) for high in (8, 10, 12, 14)]
    assert all(later >= earlier for earlier, later in zip(widths, widths[1:]))


def test_probability_triangular_values() -> None:
    ask = round(BUDGET / 0.95)  # needs exactly ~5 % off
    assert probability_final_le_budget(ask, 0, 10, BUDGET) == pytest.approx(0.5, abs=1e-3)
    assert probability_final_le_budget(BUDGET, 0, 5, BUDGET) == 1.0
    assert probability_final_le_budget(1_000_000, 3, 3, BUDGET) == 1.0
    assert probability_final_le_budget(1_300_000, 3, 3, BUDGET) == 0.0
    assert probability_final_le_budget(1_200_000, 8, 2, BUDGET) == probability_final_le_budget(1_200_000, 2, 8,
                                                                                                BUDGET)
    with pytest.raises(ValueError):
        probability_final_le_budget(0, 1, 2, BUDGET)


def test_estimate_negotiation_probability_decreases_with_ask(settings: Settings) -> None:
    probs = []
    for ask in range(1_100_000, 1_350_001, 25_000):
        neg = estimate_negotiation(corolla(price=ask, seller_type=SellerType.PRIVATE), None, FactSheet(),
                                   keyword_hits=[], history=[], settings=settings, as_of=NOV)
        assert neg is not None
        probs.append(neg.p_final_le_budget)
    assert all(later <= earlier for earlier, later in zip(probs, probs[1:]))
    assert probs[0] == 1.0 and probs[-1] == 0.0


# --------------------------------------------------------------------------- priors and signals


def test_none_without_cash_price(settings: Settings) -> None:
    assert estimate_negotiation(corolla(), None, FactSheet(), keyword_hits=[], history=[], settings=settings) is None


def test_private_seller_prior_and_scenarios(settings: Settings) -> None:
    neg = estimate_negotiation(corolla(price=1_200_000, seller_type=SellerType.PRIVATE), None, FactSheet(),
                               keyword_hits=[], history=[], settings=settings, as_of=NOV)
    assert neg is not None
    assert neg.prior_range_pct == (5.0, 8.0) and neg.prior_pct == 6.5 and neg.floor_pct == 2.0
    assert neg.expected_final == 1_122_000 and neg.budget == BUDGET
    assert neg.required_discount_pct == pytest.approx(4.17, abs=0.01)
    names = [s.name for s in neg.scenarios]
    assert names == ["iyi", "olasi", "kotu"]
    finals = [s.final_price for s in neg.scenarios]
    assert finals == sorted(finals) and finals == [1_104_000, 1_122_000, 1_140_000]
    probabilities = [s.probability for s in neg.scenarios]
    assert probabilities[0] < probabilities[1] == 0.5 < probabilities[2]
    assert "bütçe içinde" in neg.scenarios[0].note
    assert any("Sahibinden" in n for n in neg.notes)


def test_corporate_fixed_price_is_tight(settings: Settings) -> None:
    neg = estimate_negotiation(corolla(price=1_200_000, seller_type=SellerType.CORPORATE_FIXED), None,
                               FactSheet(), keyword_hits=[_hit(KeywordGroup.MOTIVATED, "acil")],
                               history=[_obs(40, 1_260_000), _obs(20, 1_230_000), _obs(5, 1_200_000)],
                               settings=settings, as_of=NOV)
    assert neg is not None
    assert neg.prior_range_pct == (1.0, 3.0)  # 0-2 % + at most one point of signals


def test_firm_price_lowers_range_but_not_below_floor(settings: Settings) -> None:
    lst = corolla(price=1_200_000, seller_type=SellerType.PRIVATE)
    firm = estimate_negotiation(lst, None, FactSheet(), keyword_hits=[_hit(KeywordGroup.NEGOTIATION_FIRM,
                                                                            "son fiyat")],
                                history=[], settings=settings, as_of=NOV)
    negated = estimate_negotiation(lst, None, FactSheet(),
                                   keyword_hits=[_hit(KeywordGroup.NEGOTIATION_FIRM, "son fiyat", negated=True)],
                                   history=[], settings=settings, as_of=NOV)
    assert firm is not None and negated is not None
    assert firm.prior_range_pct == (2.0, 5.0)
    assert negated.prior_range_pct == (5.0, 8.0)
    assert firm.p_final_le_budget < negated.p_final_le_budget


def test_motivated_price_cuts_and_age_raise_range(settings: Settings) -> None:
    history = [_obs(45, 1_300_000), _obs(30, 1_260_000), _obs(10, 1_230_000), _obs(2, 1_230_000)]
    assert count_price_cuts(history) == 2
    neg = estimate_negotiation(corolla(price=1_230_000, seller_type=SellerType.GALLERY), None,
                               FactSheet(motivated_signals=["tayin"]), keyword_hits=[], history=history,
                               settings=settings, as_of=NOV)
    assert neg is not None
    assert neg.prior_range_pct == (8.0, 10.0)  # 3-5 % + 2 (motivated) + 2 (cuts) + 1 (45 days)
    assert any("2 kez fiyat düşürmüş" in lever for lever in neg.levers)
    assert any("45 gündür ilanda" in lever for lever in neg.levers)
    assert any("tayin" in lever for lever in neg.levers)


def test_underpriced_listing_keeps_the_spec_prior_and_only_gets_a_note(settings: Settings) -> None:
    """Decision D3: spec 6.5 priors; no 0-3 % cap for r <= -10 % (only a warning note)."""
    lst = corolla(price=1_080_000, seller_type=SellerType.PRIVATE)
    neg = estimate_negotiation(lst, _fv(1_250_000), FactSheet(), keyword_hits=[], history=[], settings=settings,
                               as_of=NOV)
    plain = estimate_negotiation(lst, None, FactSheet(), keyword_hits=[], history=[], settings=settings, as_of=NOV)
    assert neg is not None and plain is not None
    assert neg.prior_range_pct == (5.0, 8.0) == plain.prior_range_pct
    assert neg.p_final_le_budget == plain.p_final_le_budget == 1.0
    assert any("%14 altında" in n and "az yanaşabilir" in n for n in neg.notes)


def test_ask_under_fair_p25_does_not_zero_the_discount(settings: Settings) -> None:
    fv = _fv(1_200_000, spread=0.05)  # p25 = 1.140.000, ask 1.190.000 (r -0.8 %)
    neg = estimate_negotiation(corolla(price=1_190_000, seller_type=SellerType.PRIVATE), fv, FactSheet(),
                               keyword_hits=[], history=[], settings=settings, as_of=NOV)
    assert neg is not None
    assert neg.prior_range_pct == (5.0, 8.0)  # no cap at the fair p25
    assert neg.scenarios[0].final_price == round(1_190_000 * 0.92)
    assert not any("belirgin altında" in n or "alt çeyreğinin" in n for n in neg.notes)


@pytest.mark.parametrize(
    ("seller", "p50", "rng", "p_budget"),
    [
        # golden 026: gallery Corolla Hybrid 2022 at 1.200.000, market p50 1.520.000 (r -21 %):
        # gallery 3-5 %, 4.17 % needed -> 0.2 <= P < 0.5 -> decision row 8 "pazarlıkla bütçeye girebilir"
        (SellerType.GALLERY, 1_520_000, (3.0, 5.0), 0.446),
        # golden 025: private seller, market p50 1.444.000 (r -17 %): 5-8 % -> P >= 0.5 (row 6 possible)
        (SellerType.PRIVATE, 1_444_000, (5.0, 8.0), 0.9132),
    ],
)
def test_clearly_underpriced_corolla_can_still_reach_the_budget(settings: Settings, seller: SellerType, p50: int,
                                                                rng: tuple[float, float], p_budget: float) -> None:
    neg = estimate_negotiation(corolla(price=1_200_000, seller_type=seller, model_year=2022), _fv(p50),
                               FactSheet(), keyword_hits=[], history=[], settings=settings, as_of=NOV)
    assert neg is not None
    assert neg.prior_range_pct == rng
    assert neg.p_final_le_budget == pytest.approx(p_budget, abs=1e-3)
    assert neg.required_discount_pct == pytest.approx(4.17, abs=0.01)


def test_levers_from_facts_and_december(settings: Settings) -> None:
    facts = FactSheet(
        damage={Part.FRONT_LEFT_DOOR: DamagePart(part=Part.FRONT_LEFT_DOOR, status=PartStatus.PAINTED,
                                                 source=FactSource.REPORT),
                Part.FRONT_BUMPER: DamagePart(part=Part.FRONT_BUMPER, status=PartStatus.PAINTED,
                                              source=FactSource.REPORT)},
        tramer=TramerInfo(total_tl=42_000),
        mechanical=["DPF temizliği gerekli"],
    )
    neg = estimate_negotiation(corolla(price=1_250_000, seller_type=SellerType.PRIVATE), _fv(1_200_000), facts,
                               keyword_hits=[], history=[], settings=settings,
                               as_of=datetime(2026, 12, 3, 10, 0, tzinfo=tr_tz()))
    assert neg is not None
    joined = " | ".join(neg.levers)
    assert "1 boyalı parça" in joined  # the bumper does not count
    assert "Tramer kaydı 42.000 TL" in joined
    assert "Yakın masraf: DPF temizliği gerekli" in joined
    assert "2027 MTV" in joined
    assert "Benzer ilanların ortası 1.200.000 TL" in joined
