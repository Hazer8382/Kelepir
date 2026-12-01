"""Price/km chart model of the listing page (pure; rendered as inline SVG without scripts)."""

from __future__ import annotations

from dataclasses import dataclass

from kelepir.ui.charts import (
    MIN_CONTEXT_POINTS,
    million_label,
    nice_domain,
    nice_step,
    point_title,
    price_km_chart,
    thousands,
)


@dataclass(frozen=True)
class P:
    listing_id: int
    price: int
    km: int
    model_year: int | None = 2020
    city: str | None = "Konya"
    label: str = "Clio 1.0 TCe 2020"


def _points() -> list[P]:
    return [P(1, 1_150_000, 85_000), P(2, 1_050_000, 120_000), P(3, 1_250_000, 40_000), P(4, 980_000, 150_000),
            P(5, 1_100_000, 95_000, city=None)]


def test_nice_steps_and_labels() -> None:
    assert nice_step(110_000, 4) == 50_000 and nice_step(1_000, 4) == 250 and nice_step(0) == 1.0
    assert nice_domain(980_000, 1_250_000) == (900_000, 1_300_000, 100_000)
    assert nice_domain(5, 5)[0] < 5 < nice_domain(5, 5)[1]  # a single value gets a span
    assert million_label(1_150_000, 50_000) == "1,15 M" and million_label(900_000, 100_000) == "0,9 M"
    assert million_label(2_000_000, 1_000_000) == "2 M"
    assert thousands(148_000) == "148.000"
    assert point_title("Clio", 1_150_000, 85_000, "Konya", highlight=True) == "Bu ilan: Clio · 1.150.000 TL · 85.000 km · Konya"


def test_chart_highlights_the_listing_inside_the_plot() -> None:
    chart = price_km_chart(_points(), 1, years=(2019, 2021))
    assert chart is not None and chart.subject is not None and chart.count == 4
    assert chart.subject.highlight and not any(p.highlight for p in chart.context)
    for point in [*chart.context, chart.subject]:
        assert chart.left <= point.cx <= chart.right and chart.top <= point.cy <= chart.bottom
    cheap, dear = min(chart.context, key=lambda p: p.price), max(chart.context, key=lambda p: p.price)
    assert cheap.cy > dear.cy  # higher price = higher on the chart (smaller y)
    low_km, high_km = min(chart.context, key=lambda p: p.km), max(chart.context, key=lambda p: p.km)
    assert low_km.cx < high_km.cx
    assert [t.label for t in chart.y_ticks] == ["900.000", "1.000.000", "1.100.000", "1.200.000", "1.300.000"]
    assert chart.x_ticks[0].label == "0" and chart.x_ticks[-1].label == "150.000"
    assert "2019–2021" in chart.title and "4 ilan" in chart.title
    assert "1.150.000 TL" in chart.desc and "4 ilanın 3 tanesi daha ucuz" in chart.desc
    assert [p.price for p in chart.rows] == sorted(p.price for p in _points())  # table view, cheapest first
    assert chart.label_anchor in ("start", "end")
    assert chart.subject.title.startswith("Bu ilan:")


def test_label_moves_left_near_the_right_edge() -> None:
    points = [P(1, 1_000_000, 200_000), P(2, 1_100_000, 10_000), P(3, 1_050_000, 60_000), P(4, 990_000, 30_000)]
    chart = price_km_chart(points, 1)
    assert chart is not None and chart.subject is not None
    assert chart.label_anchor == "end" and chart.label_x < chart.subject.cx


def test_too_few_listings_or_no_subject_point() -> None:
    few = _points()[: MIN_CONTEXT_POINTS]  # the subject plus too few others
    assert price_km_chart(few, 1) is None
    chart = price_km_chart(_points()[1:], 99)  # this listing has no price/km: context only
    assert chart is not None and chart.subject is None and "bilinmiyor" in chart.desc
    duplicates = _points() + [P(2, 1, 1)]
    assert price_km_chart(duplicates, 1).count == 4  # type: ignore[union-attr]  # first point per listing wins
