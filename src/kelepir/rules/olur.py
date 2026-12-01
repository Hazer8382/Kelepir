"""'Olur ihtimali' score 0-100 (user decision U19, 2026-11-30). Owner: C (rules).

How likely the car ends up as a buy for this user, from condition, price band, km and favourite
status (weights: config/rules.yaml ``extensions.olur``). Additive and explainable:

    base + favourite + condition (max minus painted/replaced panels) - open questions
         - hood/roof unknown - tramer + price band (capped when the price is unconfirmed)
         - budget + km

🟢 >= 70 'yüksek', 🟡 40-69 'orta', 🔴 < 40 'düşük'. A favourite has no km penalty up to its
``km_no_penalty_max`` (Corolla 1.8 Hybrid 220,000 km; Clio 5 / Megane 4 180,000 km) and its
documented bolt-on tramer up to ``tramer_ok_ratio`` of K costs nothing. Acceptance example (U19):
Corolla 1.8 Hybrid Dream 2019, 180,000 km, two painted panels, tramer year unknown, 📞 ARA band
-> 40 + 20 + 19 - 3 - 3 + 8 = 81 🟢.
"""

from __future__ import annotations

from typing import Literal

from pydantic import Field

from kelepir.core.enums import Severity
from kelepir.core.models import KModel
from kelepir.rules._config import OlurOptions
from kelepir.rules.tramer import TramerAssessment
from kelepir.rules.verdict import OLUR_LABELS

OlurLevel = Literal["yuksek", "orta", "dusuk"]


class OlurScore(KModel):
    score: int = Field(ge=0, le=100)
    level: OlurLevel
    emoji: str
    label: str  # '🟢 yüksek'
    parts: list[str] = Field(default_factory=list)  # Turkish explanation, largest effects first

    def to_extra(self) -> dict[str, object]:
        return {"score": self.score, "level": self.level, "emoji": self.emoji, "label": self.label,
                "parts": list(self.parts)}


def level_for(score: int, opts: OlurOptions) -> OlurLevel:
    if score >= opts.green_min:
        return "yuksek"
    if score >= opts.yellow_min:
        return "orta"
    return "dusuk"


def _tramer_points(tramer: TramerAssessment | None, *, tramer_ok: bool, opts: OlurOptions) -> tuple[int, str | None]:
    if tramer is None or not tramer.known or tramer.ratio_high is None:
        return 0, None
    if tramer.straddles:
        return -opts.tramer_straddle, "tramer yılı belirsiz"
    if tramer.ratio_high < 0.03 or tramer.severity is Severity.A or tramer_ok:
        return 0, None
    if tramer.ratio_high < 0.10:
        return -opts.tramer_mid, "tramer %3–10"
    return -opts.tramer_high, "tramer %10 üstü"


def olur_score(
    *,
    band: str | None,
    low_confidence: bool,
    favourite: bool,
    km_no_penalty_max: int = 0,
    painted: int,
    replaced: int,
    open_items: int,
    hood_roof_unknown: bool,
    tramer: TramerAssessment | None,
    tramer_ok: bool = False,
    p_budget: float | None,
    km: int | None,
    opts: OlurOptions,
) -> OlurScore:
    """The score of one evaluated listing (pure)."""
    effects: list[tuple[int, str]] = []

    def add(points: int, text: str) -> None:
        if points:
            effects.append((points, text))

    add(opts.favourite if favourite else 0, "favori model")
    condition = max(0, opts.condition_max - opts.per_painted * painted - opts.per_replaced * replaced)
    add(condition, "kondisyon" if painted or replaced else "temiz kondisyon")
    if open_items:
        add(-min(opts.open_items_max, opts.open_item * open_items), f"{open_items} açık soru")
    if hood_roof_unknown:
        add(-opts.hood_roof_unknown, "kaput/tavan bilinmiyor")
    points, text = _tramer_points(tramer, tramer_ok=tramer_ok, opts=opts)
    if text:
        add(points, text)
    if band is not None:
        band_points = opts.band_points.get(band, 0)
        if low_confidence:
            band_points = min(band_points, opts.low_confidence_band_cap)
        add(band_points, f"fiyat bandı: {band}" + (" (fiyat teyitsiz)" if low_confidence else ""))
    if p_budget is not None:
        if p_budget < 0.2:
            add(-opts.budget_out, "bütçeye inmesi zor")
        elif p_budget < 0.5:
            add(-opts.budget_tight, "bütçe sınırda")
    if km is not None:
        if favourite and km <= km_no_penalty_max:
            pass  # U19: no km penalty for a favourite up to its limit
        elif km > opts.km_very_high:
            add(-opts.km_very_high_points, "km çok yüksek")
        elif km > opts.km_high:
            add(-opts.km_high_points, "km yüksek")
        elif km < opts.km_low:
            add(opts.km_low_bonus, "düşük km")
    score = max(0, min(100, opts.base + sum(p for p, _ in effects)))
    level = level_for(score, opts)
    emoji, word = OLUR_LABELS[level]
    effects.sort(key=lambda e: -abs(e[0]))
    parts = [f"{'+' if p > 0 else '−'}{abs(p)} {t}" for p, t in effects]
    return OlurScore(score=score, level=level, emoji=emoji, label=f"{emoji} {word}", parts=parts)


__all__ = ["OlurLevel", "OlurScore", "level_for", "olur_score"]
