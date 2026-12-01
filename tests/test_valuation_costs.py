"""Purchase cost line: noter tariff change, MTV December vs January, travel by distance."""

from __future__ import annotations

from datetime import date

from kelepir.config.settings import Settings
from kelepir.valuation.costs import CostBreakdown, format_cost_line, purchase_costs


def _line(breakdown: CostBreakdown, label: str) -> tuple[int, int] | None:
    for line in breakdown.lines:
        if line.label == label:
            return line.low_tl, line.high_tl
    return None


def test_december_purchase(settings: Settings) -> None:
    b = purchase_costs(1_150_000, purchase_date=date(2026, 12, 10), distance_km=276, settings=settings)
    assert _line(b, "Noter") == (4_000, 4_500)
    assert _line(b, "GÖS") == (244, 244)
    assert _line(b, "Ekspertiz") == (10_000, 12_000)
    assert _line(b, "SBM sorgusu") == (660, 660)
    assert _line(b, "Trafik sigortası") == (9_000, 38_000)
    assert _line(b, "Kasko") == (13_000, 13_000)
    assert _line(b, "MTV") == (12_800, 15_400)  # both 2027 instalments
    assert _line(b, "Yol") == (966, 1_932)
    mtv_note = next(line.note for line in b.lines if line.label == "MTV")
    assert mtv_note is not None and "2027" in mtv_note
    assert b.total_low == sum(line.low_tl for line in b.lines)
    assert b.total_high == sum(line.high_tl for line in b.lines)
    noter_note = next(line.note for line in b.lines if line.label == "Noter")
    assert noter_note is not None and "2.300" in noter_note  # binde 2 of 1.15M


def test_january_purchase_new_noter_tariff_and_one_mtv_instalment(settings: Settings) -> None:
    b = purchase_costs(1_150_000, purchase_date=date(2027, 1, 8), distance_km=0, settings=settings)
    assert _line(b, "Noter") == (5_120, 5_760)  # +28 %
    assert _line(b, "MTV") == (6_400, 7_700)
    assert _line(b, "Yol") is None  # Konya


def test_summer_purchase_and_unknown_distance(settings: Settings) -> None:
    b = purchase_costs(1_000_000, purchase_date=date(2027, 8, 1), distance_km=None, settings=settings)
    assert _line(b, "MTV") is None and _line(b, "Yol") is None


def test_format_cost_line(settings: Settings) -> None:
    b = purchase_costs(1_150_000, purchase_date=date(2026, 12, 10), distance_km=276, settings=settings)
    text = format_cost_line(b)
    low, high = round(b.total_low / 1000), round(b.total_high / 1000)
    assert text == f"Masraflar: ~{low}–{high} bin TL (noter, ekspertiz, sigorta, MTV, yol)"
    assert format_cost_line(CostBreakdown()) == "Masraflar: hesaplanmadı"
