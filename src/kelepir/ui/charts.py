"""Server-rendered price/km chart of the listing page. Owner: G (interface).

Inline SVG built here as plain numbers and rendered by the Jinja template (autoescaped); no
scripts (the panel's CSP is ``script-src 'none'``). Form: a scatter plot, x = km, y = cash price,
of the stored listings of the same family and model-year range. Encoding is emphasis, not
categories: the other listings are the gray context, this listing is the single highlighted mark
(accent colour, larger, 2px surface ring, direct label 'bu ilan'). Hover = the native SVG
``<title>`` (works without JS); every point links to its listing page and has a 24px hit area; the
template adds a table view (``<details>``) so no value depends on hovering.

Colours are CSS tokens in ``static/style.css`` (``--chart-*``), stepped separately for light and
dark mode and checked with the dataviz palette validator: accent vs context CVD ΔE 14.5 (light) /
15.8 (dark), normal vision ≥ 15, both ≥ 3:1 against the card surface.
"""

from __future__ import annotations

import math
from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Protocol

WIDTH = 360
HEIGHT = 256
MARGIN_LEFT = 62  # y ticks are full amounts ('1.150.000'): money looks the same everywhere in the panel
MARGIN_RIGHT = 14
MARGIN_TOP = 24  # room for the y-axis title above the plot
MARGIN_BOTTOM = 40
INSET = 8  # points never sit on the plot border (gridlines still span the whole width)
MIN_CONTEXT_POINTS = 3
LABEL_GAP = 10
_STEPS = (1.0, 2.0, 2.5, 5.0, 10.0)


class PointLike(Protocol):
    listing_id: int
    price: int
    km: int
    model_year: int | None
    city: str | None
    label: str


@dataclass(frozen=True)
class Tick:
    pos: float
    label: str


@dataclass(frozen=True)
class ChartPoint:
    cx: float
    cy: float
    listing_id: int
    price: int
    km: int
    model_year: int | None
    city: str | None
    label: str
    highlight: bool = False
    title: str = ""


@dataclass
class ScatterChart:
    """Everything the template needs to draw the chart (pixel positions in the viewBox)."""

    width: int = WIDTH
    height: int = HEIGHT
    left: float = MARGIN_LEFT
    right: float = WIDTH - MARGIN_RIGHT
    top: float = MARGIN_TOP
    bottom: float = HEIGHT - MARGIN_BOTTOM
    x_ticks: list[Tick] = field(default_factory=list)
    y_ticks: list[Tick] = field(default_factory=list)
    context: list[ChartPoint] = field(default_factory=list)
    subject: ChartPoint | None = None
    label_x: float = 0.0
    label_y: float = 0.0
    label_anchor: str = "start"
    title: str = ""
    desc: str = ""

    @property
    def count(self) -> int:
        return len(self.context)

    @property
    def rows(self) -> list[ChartPoint]:
        """Table view: every point, cheapest first."""
        points = [*self.context, *([self.subject] if self.subject is not None else [])]
        return sorted(points, key=lambda p: (p.price, p.km))


def thousands(value: float) -> str:
    """148000 -> '148.000'."""
    return f"{round(value):,}".replace(",", ".")


def nice_step(span: float, target: int = 4) -> float:
    """A 1/2/2.5/5 x 10^k step that gives about ``target`` intervals over ``span``."""
    if span <= 0:
        return 1.0
    raw = span / max(1, target)
    magnitude = 10 ** math.floor(math.log10(raw))
    for multiple in _STEPS:
        if raw <= multiple * magnitude + 1e-9:
            return multiple * magnitude
    return 10 * magnitude


def nice_domain(low: float, high: float, target: int = 4) -> tuple[float, float, float]:
    """(start, end, step) covering [low, high] with round bounds."""
    if high <= low:
        pad = max(abs(low) * 0.1, 1.0)
        low, high = low - pad, high + pad
    step = nice_step(high - low, target)
    start = math.floor(low / step) * step
    end = math.ceil(high / step) * step
    if end <= start:
        end = start + step
    return start, end, step


def _tick_values(start: float, end: float, step: float) -> list[float]:
    values: list[float] = []
    value = start
    while value <= end + step * 1e-6:
        values.append(round(value, 6))
        value += step
    return values


def million_label(value: float, step: float) -> str:
    """Price tick in millions with the step's precision: 1150000 (step 50k) -> '1,15 M'."""
    decimals = 0 if step >= 1_000_000 else 1 if step >= 100_000 else 2
    return f"{value / 1_000_000:.{decimals}f}".replace(".", ",") + " M"


def point_title(label: str, price: int, km: int, city: str | None, *, highlight: bool = False) -> str:
    parts = [label, f"{thousands(price)} TL", f"{thousands(km)} km"]
    if city:
        parts.append(city)
    text = " · ".join(parts)
    return f"Bu ilan: {text}" if highlight else text


def price_km_chart(
    points: Sequence[PointLike],
    subject_id: int | None,
    *,
    years: tuple[int, int] | None = None,
    min_context: int = MIN_CONTEXT_POINTS,
) -> ScatterChart | None:
    """Chart model, or None when fewer than ``min_context`` other listings can be compared."""
    unique: dict[int, PointLike] = {}
    for point in points:
        unique.setdefault(int(point.listing_id), point)
    context_raw = [p for lid, p in unique.items() if lid != subject_id]
    subject_raw = unique.get(int(subject_id)) if subject_id is not None else None
    if len(context_raw) < min_context:
        return None
    every = [*context_raw, *([subject_raw] if subject_raw is not None else [])]
    x0, x1, x_step = nice_domain(min(p.km for p in every), max(p.km for p in every), target=4)
    y0, y1, y_step = nice_domain(min(p.price for p in every), max(p.price for p in every), target=4)
    chart = ScatterChart()
    plot_w = chart.right - chart.left - 2 * INSET
    plot_h = chart.bottom - chart.top - 2 * INSET

    def sx(km: float) -> float:
        return round(chart.left + INSET + (km - x0) / (x1 - x0) * plot_w, 1)

    def sy(price: float) -> float:
        return round(chart.bottom - INSET - (price - y0) / (y1 - y0) * plot_h, 1)

    chart.x_ticks = [Tick(pos=sx(v), label=thousands(v)) for v in _tick_values(x0, x1, x_step)]
    chart.y_ticks = [Tick(pos=sy(v), label=thousands(v)) for v in _tick_values(y0, y1, y_step)]

    def make(point: PointLike, *, highlight: bool) -> ChartPoint:
        return ChartPoint(
            cx=sx(point.km), cy=sy(point.price), listing_id=int(point.listing_id), price=int(point.price),
            km=int(point.km), model_year=point.model_year, city=point.city, label=point.label,
            highlight=highlight,
            title=point_title(point.label, int(point.price), int(point.km), point.city, highlight=highlight),
        )

    chart.context = [make(p, highlight=False) for p in sorted(context_raw, key=lambda p: (p.price, p.km))]
    span = f"{years[0]}–{years[1]} model" if years else "benzer model yılları"
    chart.title = f"Fiyat ve km: aynı modelden {chart.count} ilan ({span})"
    if subject_raw is not None:
        chart.subject = make(subject_raw, highlight=True)
        near_right = chart.subject.cx > chart.right - 60
        chart.label_anchor = "end" if near_right else "start"
        chart.label_x = chart.subject.cx - LABEL_GAP if near_right else chart.subject.cx + LABEL_GAP
        chart.label_y = max(chart.top + 10, min(chart.bottom - 4, chart.subject.cy + 4))
        cheaper = sum(1 for p in context_raw if p.price < subject_raw.price)
        chart.desc = (f"Bu ilan {thousands(subject_raw.price)} TL ve {thousands(subject_raw.km)} km; "
                      f"karşılaştırılan {chart.count} ilanın {cheaper} tanesi daha ucuz.")
    else:
        chart.desc = f"Karşılaştırılan {chart.count} ilan; bu ilanın nakit fiyatı veya km'si bilinmiyor."
    return chart
