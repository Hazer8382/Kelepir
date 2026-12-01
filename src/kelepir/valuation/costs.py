"""Purchase costs line (spec 6.5). Owner: B (valuation).

noter ~4-4.5k (about +28 % from 1 Jan 2027), GÖS 244 TL, independent ekspertiz ~10-12k,
trafik sigortası 9-38k by step, kasko ~13k, MTV (December purchase: both 2027 instalments;
January: one), travel by distance. Values come from settings.costs.

Evidence (docs/research/tramer_legal_scams.json "Purchase process and noter cost", "Running
costs"): noter harç is binde 2 of the higher of price and kasko value plus fee and tescil
belgesi (~4,250-4,500 TL at 1.15M in 2026; fixed items +~28 % in 2027); MTV is paid in January
and July and the owner on 1 January owes the year (buy in December -> both instalments of the
next year; buy in January-June -> the July instalment); ``mtv_annual_tl`` holds the 2027
estimate for 1301-1600 cc cars registered after 2018. The budget gate uses the car price only
(spec 0); this line is shown separately.
"""

from __future__ import annotations

from datetime import date

from pydantic import Field

from kelepir.config.settings import Settings
from kelepir.core.models import KModel
from kelepir.valuation._text import format_tl

NOTER_TARIFF_CHANGE = date(2027, 1, 1)

# Short names for the one-line summary (labels not listed are folded into "diğer").
_SHORT = {
    "Noter": "noter",
    "Ekspertiz": "ekspertiz",
    "Trafik sigortası": "sigorta",
    "Kasko": "sigorta",
    "MTV": "MTV",
    "Yol": "yol",
}


class CostLine(KModel):
    label: str
    low_tl: int
    high_tl: int
    note: str | None = None


class CostBreakdown(KModel):
    lines: list[CostLine] = Field(default_factory=list)
    total_low: int = 0
    total_high: int = 0


def _noter_line(price: int, purchase_date: date, settings: Settings) -> CostLine:
    low, high = settings.costs.noter_tl
    note = f"harç: araç bedeli ile kasko değerinden yüksek olanın binde 2'si (≈{format_tl(price * 0.002)} TL) dahil"
    if purchase_date >= NOTER_TARIFF_CHANGE:
        factor = 1.0 + settings.costs.noter_increase_2027_pct / 100.0
        low, high = round(low * factor), round(high * factor)
        note += f"; {NOTER_TARIFF_CHANGE.year} tarifesi tahmini (+%{settings.costs.noter_increase_2027_pct:g})"
    return CostLine(label="Noter", low_tl=low, high_tl=high, note=note)


def _mtv_line(purchase_date: date, settings: Settings) -> CostLine | None:
    low, high = settings.costs.mtv_annual_tl
    if purchase_date.month == 12:
        year = purchase_date.year + 1
        return CostLine(
            label="MTV",
            low_tl=low,
            high_tl=high,
            note=f"Aralık alımı: {year} MTV'sinin iki taksiti (Ocak + Temmuz) alıcıya kalır (tahmini)",
        )
    if purchase_date.month <= 6:
        return CostLine(
            label="MTV",
            low_tl=round(low / 2),
            high_tl=round(high / 2),
            note=f"{purchase_date.year} Temmuz taksiti (Ocak taksitini satıcı öder; tahmini)",
        )
    return None


def _travel_line(distance_km: float | None, settings: Settings) -> CostLine | None:
    if distance_km is None or distance_km < 1:
        return None
    rate = settings.costs.travel_tl_per_km
    # No km in the text: the distance to the base city is never shown (user decision U21).
    return CostLine(
        label="Yol",
        low_tl=round(distance_km * rate),
        high_tl=round(2 * distance_km * rate),
        note="araçla dönüş yol masrafı (gidiş de araçla ise üst sınır; tahmini)",
    )


def purchase_costs(
    price: int,
    *,
    purchase_date: date,
    distance_km: float | None,
    settings: Settings,
) -> CostBreakdown:
    """Cost estimate on top of the car price (the budget gate uses the car price only)."""
    c = settings.costs
    lines = [
        _noter_line(price, purchase_date, settings),
        CostLine(label="GÖS", low_tl=c.gos_tl, high_tl=c.gos_tl, note="noter güvenli ödeme sistemi ücreti"),
        CostLine(label="Ekspertiz", low_tl=c.ekspertiz_tl[0], high_tl=c.ekspertiz_tl[1],
                 note="bağımsız, alıcının seçtiği ekspertiz"),
        CostLine(label="SBM sorgusu", low_tl=c.sbm_query_tl, high_tl=c.sbm_query_tl, note="TRAMER360 raporu"),
        CostLine(label="Trafik sigortası", low_tl=c.traffic_insurance_tl[0], high_tl=c.traffic_insurance_tl[1],
                 note="basamağa göre; noterden önce yapılır"),
        CostLine(label="Kasko", low_tl=c.kasko_tl, high_tl=c.kasko_tl, note="isteğe bağlı, tahmini"),
    ]
    for optional in (_mtv_line(purchase_date, settings), _travel_line(distance_km, settings)):
        if optional is not None:
            lines.append(optional)
    return CostBreakdown(
        lines=lines,
        total_low=sum(line.low_tl for line in lines),
        total_high=sum(line.high_tl for line in lines),
    )


def _thousands(amount: int) -> str:
    return f"{round(amount / 1000):d}"


def format_cost_line(breakdown: CostBreakdown) -> str:
    """One Turkish line, e.g. 'Masraflar: ~32–78 bin TL (noter, ekspertiz, sigorta, MTV, yol)'."""
    if not breakdown.lines:
        return "Masraflar: hesaplanmadı"
    names: list[str] = []
    for line in breakdown.lines:
        short = _SHORT.get(line.label)
        if short is not None and short not in names:
            names.append(short)
    low, high = _thousands(breakdown.total_low), _thousands(breakdown.total_high)
    amount = f"~{low} bin TL" if low == high else f"~{low}–{high} bin TL"
    return f"Masraflar: {amount} ({', '.join(names)})"
