"""Negotiation model (spec 6.5), separate from r. Owner: B (valuation).

Prior by source/seller (settings.valuation.negotiation: corporate_fixed 0-2 %, gallery 3-5 %,
private 5-8 % with a 2-4 % floor); + re-listing / price cuts / 'acil'; - 'son fiyat / pazarlık
yok'. Uncertainty band -> P(final <= budget). Scenarios iyi/olası/kötü. Calibrated later from
user outcome taps.

Adjustments (percentage points; starting values to calibrate, docs/research/valuation_market.json
recommendation "add 2-3 points if listed over 30 days or cut twice or more"):

- motivated cue ('acil', 'tayin', 'taşınma', ... keyword group ``motivated`` or
  ``facts.motivated_signals``): +2; each price cut: +1 (max +3); listed >= 30 days: +1;
  corporate fixed-price sellers get at most +1 in total.
- firm price ('son fiyat', 'pazarlık yok', keyword group ``negotiation_firm``): -3, never below
  the seller type's ``floor_pct``.

The expected range follows only the spec 6.5 priors and signals above (decision D3, 2026-11-29).
The fair value does not narrow it: the research ideas "if r <= -10 %, assume only 0-3 %" and
"never below the fair p25" are not in the spec and made every clearly underpriced car at
1.15-1.2 M 'bütçe dışı' (golden 025/026). An ask >= 10 % under the fair p50 only adds a note that
the seller may not bargain much; r above the p50 adds a negotiation lever.

The final discount is modelled as a triangular distribution on the expected range widened by an
uncertainty margin of ``1 + (high - low) / 2`` points on each side, with its mode at the middle.

Always negotiate (user decision U17, 2026-11-30): every ✅/⭐/📞 verdict carries an offer line.
The opening offer is ``price - max(25,000 TL, 3 %)`` rounded down to 5,000 TL
(:func:`opening_offer`); the target is the expected final price of this model, kept between the
opening offer and the asking price (:func:`offer_target`), since one never settles below one's own
opening offer. "Pazarlığa gerek yok" is never said. A favourite's own budget ceiling (U19) is
applied with :func:`with_budget` (or ``estimate_negotiation(..., budget=)``).
"""

from __future__ import annotations

import math
from collections.abc import Sequence
from datetime import datetime

from pydantic import Field

from kelepir.config.settings import Settings
from kelepir.core.enums import KeywordGroup, Part, PartStatus, SellerType
from kelepir.core.models import (
    FactSheet,
    FairValue,
    KeywordHit,
    KModel,
    Listing,
    Negotiation,
    Observation,
    Scenario,
)
from kelepir.core.timeutil import now, to_tr
from kelepir.valuation._text import format_pct, format_tl

MOTIVATED_BONUS_PCT = 2.0
PRICE_CUT_BONUS_PCT = 1.0
MAX_PRICE_CUT_BONUS_PCT = 3.0
LONG_LISTED_DAYS = 30
LONG_LISTED_BONUS_PCT = 1.0
CORPORATE_MAX_BONUS_PCT = 1.0
FIRM_PRICE_MALUS_PCT = 3.0
UNDERPRICED_R = -0.10  # informational note only (no cap on the range, spec 6.5 / decision D3)
MAX_DISCOUNT_PCT = 25.0
# U17 offer rule (user decision 2026-11-30): opening offer = price - max(25,000 TL, 3 %), rounded
# down to 5,000 TL (Clio 1,100,000 -> 1,065,000 'teklif ~1,070,000').
OFFER_MIN_CUT_TL = 25_000
OFFER_CUT_PCT = 3.0
OFFER_ROUND_TL = 5_000
_BUDGET_NOTE_PREFIXES = ("Bütçeye (", "İlan fiyatı zaten bütçe içinde")

_LEVER_PARTS_IGNORED = frozenset({Part.FRONT_BUMPER, Part.REAR_BUMPER, Part.HEADLIGHT_LEFT, Part.HEADLIGHT_RIGHT,
                                  Part.WINDSHIELD})
_PAINTED = frozenset({PartStatus.LOCAL_PAINTED, PartStatus.PAINTED, PartStatus.PUTTY, PartStatus.STRAIGHTENED})
_REPLACED = frozenset({PartStatus.REPLACED, PartStatus.WELDED})


def _triangular_cdf(x: float, low: float, mode: float, high: float) -> float:
    if x <= low:
        return 0.0
    if x >= high:
        return 1.0
    if x <= mode and mode > low:
        return (x - low) ** 2 / ((high - low) * (mode - low))
    return 1.0 - (high - x) ** 2 / ((high - low) * (high - mode))


def probability_final_le_budget(
    ask: int,
    low_pct: float,
    high_pct: float,
    budget: int,
    *,
    mode_pct: float | None = None,
) -> float:
    """P(final price <= budget) for a discount uniformly/triangularly distributed in [low, high] %.

    Triangular with its mode at ``mode_pct`` (default: the middle). Non-increasing in ``ask``,
    non-decreasing in ``budget`` and in the discount range.
    """
    if ask <= 0:
        raise ValueError("ask must be positive")
    if budget >= ask:
        return 1.0
    required = (1.0 - budget / ask) * 100.0
    low, high = sorted((max(0.0, float(low_pct)), max(0.0, float(high_pct))))
    if high - low < 1e-9:
        return 1.0 if low >= required else 0.0
    mode = (low + high) / 2.0 if mode_pct is None else min(max(float(mode_pct), low), high)
    return max(0.0, min(1.0, 1.0 - _triangular_cdf(required, low, mode, high)))


def count_price_cuts(history: Sequence[Observation]) -> int:
    """Number of cash-price decreases in the observation history."""
    prices = [o.price_cash for o in sorted(history, key=lambda o: o.observed_at) if o.price_cash]
    return sum(1 for before, after in zip(prices, prices[1:]) if after < before)


def days_listed(listing: Listing, history: Sequence[Observation], as_of: datetime) -> int | None:
    """Days since the earliest evidence of the listing (İlan Tarihi, first seen, first observation)."""
    starts = [to_tr(o.observed_at).date() for o in history]
    if listing.first_seen is not None:
        starts.append(to_tr(listing.first_seen).date())
    if listing.listing_date is not None:
        starts.append(listing.listing_date)
    if not starts:
        return None
    return max(0, (to_tr(as_of).date() - min(starts)).days)


def _damage_levers(facts: FactSheet) -> list[str]:
    painted = replaced = 0
    for part, dp in facts.damage.items():
        if Part(part) in _LEVER_PARTS_IGNORED:
            continue
        if dp.status in _PAINTED:
            painted += 1
        elif dp.status in _REPLACED:
            replaced += 1
    levers = []
    if painted or replaced:
        bits = [f"{painted} boyalı"] if painted else []
        if replaced:
            bits.append(f"{replaced} değişen")
        levers.append(f"{' / '.join(bits)} parça — fiyatı aşağı çekme gerekçesi")
    if facts.tramer is not None and facts.tramer.known_total:
        levers.append(f"Tramer kaydı {format_tl(facts.tramer.known_total)} TL")
    for item in facts.mechanical[:2]:
        levers.append(f"Yakın masraf: {item}")
    return levers


def _scenario(
    name: str,
    ask: int,
    discount_pct: float,
    band: tuple[float, float],
    mode: float,
    budget: int,
) -> Scenario:
    final = round(ask * (1.0 - discount_pct / 100.0))
    probability = 1.0 - _triangular_cdf(discount_pct, band[0], mode, band[1])
    status = "bütçe içinde" if final <= budget else f"bütçenin {format_tl(final - budget)} TL üstünde"
    return Scenario(
        name=name,  # type: ignore[arg-type]
        final_price=final,
        probability=round(max(0.0, min(1.0, probability)), 3),
        note=f"%{format_pct(discount_pct)} indirim → {format_tl(final)} TL ({status})",
    )


def estimate_negotiation(
    listing: Listing,
    fair_value: FairValue | None,
    facts: FactSheet,
    *,
    keyword_hits: Sequence[KeywordHit],
    history: Sequence[Observation],
    settings: Settings,
    as_of: datetime | None = None,
    budget: int | None = None,
) -> Negotiation | None:
    """Expected discount, scenarios and P(final <= budget); ``None`` without a cash price.

    Scenario ``probability`` = P(final price <= that scenario's price). ``budget`` overrides
    ``price.budget_after_negotiation`` (a favourite's ceiling, user decision U19).
    """
    price = listing.price
    if price is None or not price.cash:
        return None
    ask = int(price.cash)
    when = to_tr(as_of or now())
    budget = budget if budget is not None and budget > 0 else settings.price.budget_after_negotiation
    seller = listing.seller_type
    prior = settings.valuation.negotiation[seller]
    low, high, floor = float(prior.low_pct), float(prior.high_pct), float(prior.floor_pct)
    notes = [f"Satıcı: {seller.label_tr} — beklenen pazarlık %{format_pct(low)}–{format_pct(high)}"]
    levers: list[str] = []

    active = [h for h in keyword_hits if h.active]
    firm_hits = [h for h in active if h.group == KeywordGroup.NEGOTIATION_FIRM]
    motivated_hits = [h for h in active if h.group == KeywordGroup.MOTIVATED]

    bonus = 0.0
    if motivated_hits or facts.motivated_signals:
        bonus += MOTIVATED_BONUS_PCT
        cue = motivated_hits[0].matched_text if motivated_hits else facts.motivated_signals[0]
        levers.append(f"Satıcı acele ediyor: “{cue}”")
    cuts = count_price_cuts(history)
    if cuts:
        bonus += min(MAX_PRICE_CUT_BONUS_PCT, cuts * PRICE_CUT_BONUS_PCT)
        levers.append(f"İlan {cuts} kez fiyat düşürmüş")
    days = days_listed(listing, history, when)
    if days is not None and days >= LONG_LISTED_DAYS:
        bonus += LONG_LISTED_BONUS_PCT
        levers.append(f"{days} gündür ilanda")
    if seller is SellerType.CORPORATE_FIXED:
        bonus = min(bonus, CORPORATE_MAX_BONUS_PCT)
    if bonus:
        low += bonus
        high += bonus
        notes.append(f"Pazarlık sinyalleri: +{format_pct(bonus)} puan")
    if firm_hits:
        low = max(floor, low - FIRM_PRICE_MALUS_PCT)
        high = max(low, high - FIRM_PRICE_MALUS_PCT)
        notes.append("“Son fiyat / pazarlık yok” ifadesi: pazarlık payı düşük varsayıldı")

    if fair_value is not None and fair_value.p50 > 0:
        r = ask / fair_value.p50 - 1.0
        if r <= UNDERPRICED_R:
            # Spec 6.5 priors stay in force (decision D3); this is a warning, not a cap.
            notes.append(
                f"Fiyat piyasanın %{format_pct(-r * 100, digits=0)} altında: satıcı pazarlığa az yanaşabilir "
                "(olasılık satıcı tipinin pazarlık payıyla hesaplandı)"
            )
        if r > 0:
            levers.append(
                f"Benzer ilanların ortası {format_tl(fair_value.p50)} TL; bu ilan %{format_pct(r * 100)} üstünde"
            )

    low = max(0.0, min(low, MAX_DISCOUNT_PCT))
    high = max(low, min(high, MAX_DISCOUNT_PCT))
    mid = (low + high) / 2.0
    band = discount_band(low, high)
    probability = probability_final_le_budget(ask, band[0], band[1], budget, mode_pct=mid)
    required = max(0.0, (1.0 - budget / ask) * 100.0)
    notes.append(_budget_note(budget, required))
    levers.extend(_damage_levers(facts))
    if when.month == 12:
        levers.append(f"Aralık alımında {when.year + 1} MTV'sinin iki taksiti alıcıya kalır")

    return Negotiation(
        prior_pct=round(mid, 2),
        prior_range_pct=(round(low, 2), round(high, 2)),
        floor_pct=floor,
        expected_final=round(ask * (1.0 - mid / 100.0)),
        required_discount_pct=round(required, 2),
        p_final_le_budget=round(probability, 4),
        budget=budget,
        scenarios=[
            _scenario("iyi", ask, high, band, mid, budget),
            _scenario("olasi", ask, mid, band, mid, budget),
            _scenario("kotu", ask, low, band, mid, budget),
        ],
        levers=levers,
        notes=notes,
    )


def discount_band(low: float, high: float) -> tuple[float, float]:
    """The expected discount range widened by ``1 + (high - low) / 2`` points on each side."""
    margin = 1.0 + (high - low) / 2.0
    return max(0.0, low - margin), high + margin


def _budget_note(budget: int, required: float) -> str:
    if required > 0:
        return f"Bütçeye ({format_tl(budget)} TL) inmek için %{format_pct(required)} indirim gerekir"
    return "İlan fiyatı zaten bütçe içinde"


def with_budget(negotiation: Negotiation, ask: int, budget: int) -> Negotiation:
    """The same negotiation against another after-negotiation budget (U19 favourite ceiling):
    P(final <= budget), the required discount, the scenario notes and the budget note are
    recomputed from the stored discount range; the discount range itself does not change."""
    if ask <= 0 or budget <= 0 or negotiation.budget == budget:
        return negotiation
    if negotiation.prior_range_pct is not None:
        low, high = negotiation.prior_range_pct
    else:
        low = high = negotiation.prior_pct
    mid = negotiation.prior_pct
    band = discount_band(float(low), float(high))
    probability = probability_final_le_budget(ask, band[0], band[1], budget, mode_pct=mid)
    required = max(0.0, (1.0 - budget / ask) * 100.0)
    notes = [n for n in negotiation.notes if not n.startswith(_BUDGET_NOTE_PREFIXES)]
    notes.append(_budget_note(budget, required))
    discount_of = {"iyi": float(high), "olasi": float(mid), "kotu": float(low)}
    scenarios = [
        _scenario(sc.name, ask, discount_of.get(sc.name, float(mid)), band, mid, budget)
        for sc in negotiation.scenarios
    ]
    return negotiation.model_copy(
        update={
            "budget": budget,
            "p_final_le_budget": round(probability, 4),
            "required_discount_pct": round(required, 2),
            "notes": notes,
            "scenarios": scenarios,
        }
    )


class OfferPlan(KModel):
    """U17 '🤝 Teklif' line: opening offer and target (expected final) in TL."""

    price: int = Field(ge=0)
    opening: int = Field(ge=0)
    target: int = Field(ge=0)
    line: str
    detail: str

    def to_extra(self) -> dict[str, object]:
        return {"opening": self.opening, "target": self.target, "line": self.line, "detail": self.detail}


def _round_down(amount: float, step: int = OFFER_ROUND_TL) -> int:
    return int(math.floor(amount / step + 1e-9) * step)


def opening_offer(price: int) -> int:
    """Opening offer: ``price - max(25,000 TL, 3 %)`` rounded down to 5,000 TL (U17)."""
    if price <= 0:
        raise ValueError("price must be positive")
    cut = max(OFFER_MIN_CUT_TL, price * OFFER_CUT_PCT / 100.0)
    return max(0, _round_down(price - cut))


def offer_target(price: int, *, expected_final: int | None = None, opening: int | None = None) -> int:
    """Target price: the expected final price kept inside ``[opening offer, price]`` (one never
    settles below one's own opening offer), rounded down to 5,000 TL."""
    floor = opening if opening is not None else opening_offer(price)
    target = expected_final if expected_final is not None else floor
    target = min(price, max(floor, target))
    return max(floor, _round_down(target))


def offer_line(opening: int) -> str:
    """The one-line card text: '🤝 Teklif: 1.050.000 TL'."""
    return f"🤝 Teklif: {format_tl(opening)} TL"


def offer_plan(price: int, *, expected_final: int | None = None) -> OfferPlan:
    """Opening offer + target for an asking price (U17: every ✅/⭐/📞 gets one)."""
    opening = opening_offer(price)
    target = offer_target(price, expected_final=expected_final, opening=opening)
    if target > opening:
        detail = (
            f"Açılış teklifi {format_tl(opening)} TL; hedef {format_tl(target)} TL (beklenen son fiyat). "
            "Pazarlık her zaman yapılır."
        )
    else:
        detail = (
            f"Açılış teklifi {format_tl(opening)} TL; bu fiyata inmesi beklenir (hedef de bu). "
            "Pazarlık her zaman yapılır."
        )
    return OfferPlan(price=price, opening=opening, target=target, line=offer_line(opening), detail=detail)
