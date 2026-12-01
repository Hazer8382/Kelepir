"""Motivated-seller score (spec 6.4; no price input). Owner: C (rules).

Signals: re-listing, price cuts (observation history), cues (acil, tayin, taşınma, nakit
ihtiyacı, borç). Feeds the negotiation prior and the report; never the category directly.

Sources: active keyword hits of the ``motivated`` group (keyword id = signal), the
``negotiation_firm`` group ('son fiyat', 'pazarlık yok' -> ``firm_price``), facts
``motivated_signals``, price cuts between consecutive observations, a listing older than
``long_listed_days`` (İlan Tarihi / first observation) and ``listing.extra['relisted']`` /
``['relist_count']`` set by the integration's identity matching. Weights come from
``rules.motivated.signals`` (unknown signals use ``extensions.motivated.default_weight``).
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import datetime

from pydantic import Field

from kelepir.config.schemas import MotivatedRules
from kelepir.core.enums import FactField, KeywordGroup
from kelepir.core.models import FactSheet, KeywordHit, KModel, Listing, Observation
from kelepir.core.timeutil import to_tr
from kelepir.rules._config import MotivatedOptions
from kelepir.rules._text import fold

SIGNAL_TR: dict[str, str] = {
    "acil": "acil satış",
    "tayin": "tayin",
    "tasinma": "taşınma",
    "nakit_ihtiyaci": "nakit ihtiyacı",
    "borc": "borç",
    "yeni_arac": "yeni araç aldı",
    "yurtdisi_cikis": "yurt dışına çıkış",
    "price_cut": "fiyat düşürdü",
    "relisted": "yeniden ilana koyulmuş",
    "long_listed": "uzun süredir ilanda",
}


class MotivatedAssessment(KModel):
    score: float = 0.0
    signals: list[str] = Field(default_factory=list)
    firm_price: bool = False
    # module-internal additions
    price_cuts: int = 0
    days_listed: int | None = None

    def signals_tr(self) -> list[str]:
        return [SIGNAL_TR.get(s, s) for s in self.signals]


def _code(text: str) -> str:
    return "_".join(fold(text).replace("-", " ").split())


def count_price_cuts(history: Sequence[Observation]) -> int:
    """Number of decreases of the cash price between consecutive observations."""
    prices = [o.price_cash for o in sorted(history, key=lambda o: o.observed_at) if o.price_cash is not None]
    return sum(1 for prev, cur in zip(prices, prices[1:], strict=False) if cur < prev)


def _days_listed(listing: Listing, history: Sequence[Observation], as_of: datetime | None) -> int | None:
    starts: list[datetime] = [to_tr(o.observed_at) for o in history]
    if listing.first_seen is not None:
        starts.append(to_tr(listing.first_seen))
    if listing.listing_date is not None:
        starts.append(to_tr(datetime.combine(listing.listing_date, datetime.min.time())))
    if not starts:
        return None
    if as_of is None:
        ends = [to_tr(o.observed_at) for o in history]
        if listing.last_seen is not None:
            ends.append(to_tr(listing.last_seen))
        if not ends:
            return None
        as_of = max(ends)
    return max(0, (to_tr(as_of) - min(starts)).days)


def assess_motivated(
    listing: Listing,
    facts: FactSheet,
    keyword_hits: Sequence[KeywordHit],
    history: Sequence[Observation],
    *,
    rules: MotivatedRules,
    options: MotivatedOptions | None = None,
    as_of: datetime | None = None,
) -> MotivatedAssessment:
    """Motivation score from cues and price history ('son fiyat' sets ``firm_price``)."""
    opts = options or MotivatedOptions()
    signals: list[str] = []
    firm = False
    # A hit that already produced a motivated_signal fact (evidence = matched text) counts once.
    counted = {fold(f.evidence) for f in facts.provenance.get(FactField.MOTIVATED_SIGNAL, ()) if f.evidence}
    for hit in keyword_hits:
        if not hit.active or (hit.group == KeywordGroup.MOTIVATED and fold(hit.matched_text) in counted):
            continue
        if hit.group == KeywordGroup.MOTIVATED:
            signals.append(_code(hit.keyword_id))
        elif hit.group == KeywordGroup.NEGOTIATION_FIRM:
            firm = True
    signals.extend(_code(s) for s in facts.motivated_signals)
    if listing.extra.get("relisted") or int(listing.extra.get("relist_count") or 0) > 0:
        signals.append("relisted")
    days = _days_listed(listing, history, as_of)
    if days is not None and days >= opts.long_listed_days:
        signals.append("long_listed")
    unique: list[str] = []
    for signal in signals:
        if signal and signal not in unique:
            unique.append(signal)
    cuts = count_price_cuts(history)
    score = sum(rules.signals.get(s, opts.default_weight) for s in unique)
    if cuts:
        unique.append("price_cut")
        score += rules.signals.get("price_cut", opts.default_weight) * min(cuts, opts.max_price_cuts)
    return MotivatedAssessment(
        score=round(score, 3), signals=unique, firm_price=firm, price_cuts=cuts, days_listed=days
    )
