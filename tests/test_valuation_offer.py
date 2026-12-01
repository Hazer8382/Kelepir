"""U17 offer line and the U19 budget override of the negotiation model. Owner: B (valuation)."""

from __future__ import annotations

import pytest

from kelepir.config.loader import load_settings
from kelepir.core.enums import ListingSource, PriceStatus, SellerType, Visibility
from kelepir.core.models import FactSheet, Listing, PriceInfo
from kelepir.valuation.negotiation import (
    estimate_negotiation,
    offer_line,
    offer_plan,
    offer_target,
    opening_offer,
    with_budget,
)

SETTINGS = load_settings()


@pytest.mark.parametrize(
    ("price", "opening"),
    [(1_100_000, 1_065_000), (1_080_000, 1_045_000), (1_220_000, 1_180_000), (1_250_000, 1_210_000),
     (800_000, 775_000), (833_000, 805_000)],
)
def test_opening_offer_formula(price: int, opening: int) -> None:
    """price - max(25,000 TL, 3 %), rounded down to 5,000 TL (U17; Clio 1.1 M -> ~1.07 M)."""
    assert opening_offer(price) == opening


def test_target_stays_between_opening_and_price() -> None:
    assert offer_target(1_100_000, expected_final=1_028_500) == 1_065_000  # never under the own opening offer
    assert offer_target(1_100_000, expected_final=1_090_000) == 1_090_000
    assert offer_target(1_100_000, expected_final=1_200_000) == 1_100_000
    plan = offer_plan(1_100_000, expected_final=1_090_000)
    assert plan.line == offer_line(1_065_000) == "🤝 Teklif: 1.065.000 TL"
    assert "hedef 1.090.000 TL" in plan.detail and "Pazarlık her zaman yapılır" in plan.detail
    assert plan.to_extra() == {"opening": 1_065_000, "target": 1_090_000, "line": plan.line, "detail": plan.detail}
    with pytest.raises(ValueError):
        opening_offer(0)


def _listing(price: int) -> Listing:
    return Listing(id=1, source=ListingSource.USER, source_listing_id="t", visibility=Visibility.USER_SUBMITTED,
                   seller_type=SellerType.PRIVATE,
                   price=PriceInfo(raw=f"{price} TL", status=PriceStatus.NAKIT, amount=price, cash=price))


def test_budget_override_and_with_budget() -> None:
    base = estimate_negotiation(_listing(1_220_000), None, FactSheet(), keyword_hits=[], history=[], settings=SETTINGS)
    assert base is not None and base.budget == 1_150_000
    fav = estimate_negotiation(_listing(1_220_000), None, FactSheet(), keyword_hits=[], history=[], settings=SETTINGS,
                               budget=1_200_000)
    assert fav is not None and fav.budget == 1_200_000 and fav.p_final_le_budget >= base.p_final_le_budget
    again = with_budget(base, 1_220_000, 1_200_000)
    assert again.budget == 1_200_000 and again.p_final_le_budget == pytest.approx(fav.p_final_le_budget)
    assert again.required_discount_pct == pytest.approx(fav.required_discount_pct)
    assert sum("Bütçeye" in n for n in again.notes) == 1 and "1.200.000" in again.notes[-1]
    assert [s.note for s in again.scenarios] == [s.note for s in fav.scenarios]
    assert with_budget(base, 1_220_000, 1_150_000) is base
