"""Verdict flags of the 2026-11-30 afternoon rules (U15-U19) and helpers to read them. Owner: C.

No new ``Category`` value and no DB migration: the flags live in ``Evaluation.scores.extra``
(written by :func:`kelepir.rules.decision.evaluate`) and the panel/Telegram read them through the
helpers below (``notify`` and ``ui`` may import ``rules``: layer 5 < 7/8).

=====================  ======================================================================
``scores.extra`` key   meaning
=====================  ======================================================================
``hidden``             U15: never in the panel's main lists nor on Telegram; the 'Elenenler'
                       page lists it with ``hidden_reason`` (any R, scam suspicion, only-X
                       defects without a very low price). F1-F4 rejects (``category=None``)
                       are hidden as before.
``hidden_reason``      Turkish one-liner, e.g. 'kesin kural: kaput değişen'.
``pending_detail``     U16: row-level listing (result row, damage unknown) shown as
                       '⏳ İnceleniyor' (category ARA, decision row 5) until its detail page is
                       read; never a Telegram card.
``firsat``             U17: '⭐ FIRSAT' (category ALINIR, price band ``firsat``).
``price_band``         U17 band of r vs the market ask: firsat | alinir | ara | ara_dusuk |
                       alinmaz (None without a market value).
``market_ask``         U17 market reference in TL (typical ask of comparable listings).
``offer``              U17 '🤝 Teklif' for every ✅/⭐/📞/⚠️: {opening, target, line, detail}.
``favourite``          U19 favourite group: {key, label, budget_ceiling, km_no_penalty_max}.
``olur``               U19 'olur ihtimali': {score 0-100, level yuksek|orta|dusuk, emoji, label}.
``maintenance_reserve`` U19 near-term maintenance reserve: {items, cost_tl, note, line, ...}.
``first_action``       U18: '📄 Ekspertiz raporu iste' when ✅ is given without a report.
``budget``             after-negotiation budget used for P(final <= budget) (favourite ceiling).
``verdict_label``      the label to show: '⭐ FIRSAT', '⏳ İnceleniyor' or the category label.
``r_market``           cash / market ask - 1 without the family's appeal (calibration).
``appeal``             the family's appeal factor (models.yaml ``extensions.appeal``; 1.0 =
                       market): r = cash / (market ask x appeal) - 1.
``authority``          U24 (2026-11-30 evening): who decides the shown category: ``kural``
                       (hard rules: hidden R/scam, row-level ⏳, a favourite's km ceiling),
                       ``inceleme`` (U25: the user decides) or ``yz`` (the AI decides; the
                       rules only compute facts and numbers, never ❌ for price/value).
``ai_pending``         U24: provisional '📞 ARA · 🤖 AI değerlendiriyor' until the AI decides.
``ai``                 U24: the AI decision in force {verdict, short_reason, strong, details}.
``ai_outage``          U24: the AI could not run (usage limit, login, failed job): no ❌ by
                       price; a rule-clear ✅ (decision row 6) is shown as ✅ meanwhile.
``inceleme``           U25: '🔍 İnceleme' {reason, source: kural|yz}: the user decides with one
                       click (category stays ARA, no Telegram card).
=====================  ======================================================================
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from kelepir.core.enums import Category
from kelepir.core.models import Evaluation

EXTRA_HIDDEN = "hidden"
EXTRA_HIDDEN_REASON = "hidden_reason"
EXTRA_PENDING_DETAIL = "pending_detail"
EXTRA_FIRSAT = "firsat"
EXTRA_PRICE_BAND = "price_band"
EXTRA_MARKET = "market_ask"
EXTRA_OFFER = "offer"
EXTRA_FAVOURITE = "favourite"
EXTRA_OLUR = "olur"
EXTRA_MAINTENANCE = "maintenance_reserve"
EXTRA_FIRST_ACTION = "first_action"
EXTRA_BUDGET = "budget"
EXTRA_VERDICT_LABEL = "verdict_label"
EXTRA_R_MARKET = "r_market"
EXTRA_APPEAL = "appeal"
EXTRA_AUTHORITY = "authority"
EXTRA_AI_PENDING = "ai_pending"
EXTRA_AI = "ai"
EXTRA_AI_OUTAGE = "ai_outage"
EXTRA_INCELEME = "inceleme"

# U24 decision authority (scores.extra['authority']).
AUTHORITY_RULES = "kural"
AUTHORITY_INCELEME = "inceleme"
AUTHORITY_AI = "yz"
# The AI's verdicts (ai/schema/analyze.json 'karar'); INCELE = the AI hands the car to the user (U25).
AI_VERDICT_INCELE = "INCELE"
AI_VERDICTS = ("ALINIR", "ARA", "RISKLI_UCUZ", "ALINMAZ", "DOLANDIRICILIK", AI_VERDICT_INCELE)
AI_PENDING_TEXT = "🤖 AI değerlendiriyor"
AI_OUTAGE_TEXT = "🤖 AI şu an yapılamıyor"
AI_DISABLED_TEXT = "🤖 yapay zekâ kapalı"  # release 1.1 profile ai.provider: none (rules only)
LABEL_INCELEME = "🔍 İnceleme"

BAND_FIRSAT = "firsat"
BAND_ALINIR = "alinir"
BAND_ARA = "ara"
BAND_ARA_LOW = "ara_dusuk"
BAND_ALINMAZ = "alinmaz"
GOOD_BANDS = frozenset({BAND_FIRSAT, BAND_ALINIR})
ARA_BANDS = frozenset({BAND_ARA, BAND_ARA_LOW})

LABEL_FIRSAT = "⭐ FIRSAT"
LABEL_PENDING = "⏳ İnceleniyor"
FIRST_ACTION_REPORT = "📄 Ekspertiz raporu iste"

OLUR_LABELS: dict[str, tuple[str, str]] = {
    "yuksek": ("🟢", "yüksek"),
    "orta": ("🟡", "orta"),
    "dusuk": ("🔴", "düşük"),
}


def _extra(evaluation: Evaluation | Mapping[str, Any] | None) -> Mapping[str, Any]:
    if evaluation is None:
        return {}
    if isinstance(evaluation, Mapping):
        return evaluation
    return evaluation.scores.extra or {}


def is_hidden(evaluation: Evaluation | None) -> bool:
    """U15: rejected by F1-F4 (no category) or flagged hidden by F5 (any R, scam, only X)."""
    if evaluation is None:
        return False
    return evaluation.category is None or bool(_extra(evaluation).get(EXTRA_HIDDEN))


def hidden_reason(evaluation: Evaluation | None) -> str | None:
    if evaluation is None:
        return None
    reason = _extra(evaluation).get(EXTRA_HIDDEN_REASON)
    if isinstance(reason, str) and reason:
        return reason
    if evaluation.category is None and evaluation.reasons:
        return evaluation.reasons[0].message
    return None


def is_pending_detail(evaluation: Evaluation | None) -> bool:
    """U16: '⏳ İnceleniyor' (row-level, detail page not read yet)."""
    return evaluation is not None and bool(_extra(evaluation).get(EXTRA_PENDING_DETAIL))


def is_firsat(evaluation: Evaluation | None) -> bool:
    """U17: '⭐ FIRSAT' (an ALINIR in the best price band)."""
    return (
        evaluation is not None
        and evaluation.category is Category.ALINIR
        and bool(_extra(evaluation).get(EXTRA_FIRSAT))
    )


def verdict_label(evaluation: Evaluation | None) -> str | None:
    """'⭐ FIRSAT', '⏳ İnceleniyor', '🔍 İnceleme' or the category label ('✅ ALINIR', '📞 ARA', ...)."""
    if evaluation is None or evaluation.category is None:
        return None
    if is_firsat(evaluation):
        return LABEL_FIRSAT
    if is_pending_detail(evaluation):
        return LABEL_PENDING
    if inceleme(evaluation) is not None:
        return LABEL_INCELEME
    return evaluation.category.label_tr


def offer(evaluation: Evaluation | None) -> dict[str, Any] | None:
    value = _extra(evaluation).get(EXTRA_OFFER)
    return dict(value) if isinstance(value, Mapping) else None


def offer_line(evaluation: Evaluation | None) -> str | None:
    """'🤝 Teklif: 1.050.000 TL' (the one extra card line, U17)."""
    value = offer(evaluation)
    line = value.get("line") if value else None
    return line if isinstance(line, str) and line else None


def olur(evaluation: Evaluation | None) -> dict[str, Any] | None:
    value = _extra(evaluation).get(EXTRA_OLUR)
    return dict(value) if isinstance(value, Mapping) else None


def favourite(evaluation: Evaluation | None) -> dict[str, Any] | None:
    value = _extra(evaluation).get(EXTRA_FAVOURITE)
    return dict(value) if isinstance(value, Mapping) else None


def favourite_line(evaluation: Evaluation | None) -> str | None:
    """'⭐ Favori · Olur: 🟢 yüksek' (the extra card line for favourites, U19)."""
    if favourite(evaluation) is None:
        return None
    score = olur(evaluation)
    if score and score.get("label"):
        return f"⭐ Favori · Olur: {score['label']}"
    return "⭐ Favori"


def olur_text(level: str) -> str:
    """'🟢 yüksek' for a level key."""
    emoji, text = OLUR_LABELS.get(level, ("", level))
    return f"{emoji} {text}".strip()


def authority(evaluation: Evaluation | Mapping[str, Any] | None) -> str | None:
    """U24 decision authority ('kural' | 'inceleme' | 'yz'); None for evaluations made before U24."""
    value = _extra(evaluation).get(EXTRA_AUTHORITY)
    return value if isinstance(value, str) and value else None


def is_ai_pending(evaluation: Evaluation | Mapping[str, Any] | None) -> bool:
    """U24: provisional '📞 ARA · 🤖 AI değerlendiriyor' (the AI has not decided yet)."""
    return bool(_extra(evaluation).get(EXTRA_AI_PENDING))


def ai_decision(evaluation: Evaluation | Mapping[str, Any] | None) -> dict[str, Any] | None:
    """U24: the AI decision in force ({verdict, short_reason, strong, details}) or None."""
    value = _extra(evaluation).get(EXTRA_AI)
    return dict(value) if isinstance(value, Mapping) and value.get("verdict") else None


def ai_short_reason(evaluation: Evaluation | Mapping[str, Any] | None) -> str | None:
    """The AI's one or two sentences (U24: the panel row and the card show it)."""
    decision = ai_decision(evaluation)
    text = decision.get("short_reason") if decision else None
    return text.strip() if isinstance(text, str) and text.strip() else None


def ai_details(evaluation: Evaluation | Mapping[str, Any] | None) -> dict[str, Any] | None:
    """The AI's details (why, ekspertiz checks, açılış/hedef/son sınır, seller questions): only for an
    AI ALINIR/ARA (U24: 'alınmaması için 2 cümlelik sebep varsa yaz geç; alınması gerekiyorsa detay dök')."""
    decision = ai_decision(evaluation)
    if not decision or decision.get("verdict") not in ("ALINIR", "ARA"):
        return None
    details = decision.get("details")
    return dict(details) if isinstance(details, Mapping) and details else None


def is_ai_outage(evaluation: Evaluation | Mapping[str, Any] | None) -> bool:
    return bool(_extra(evaluation).get(EXTRA_AI_OUTAGE))


def inceleme(evaluation: Evaluation | Mapping[str, Any] | None) -> dict[str, Any] | None:
    """U25 '🔍 İnceleme' ({reason, source}) or None."""
    value = _extra(evaluation).get(EXTRA_INCELEME)
    return dict(value) if isinstance(value, Mapping) else None


def is_inceleme(evaluation: Evaluation | None) -> bool:
    return evaluation is not None and evaluation.category is not None and inceleme(evaluation) is not None


def inceleme_reason(evaluation: Evaluation | Mapping[str, Any] | None) -> str | None:
    value = inceleme(evaluation)
    reason = value.get("reason") if value else None
    return reason if isinstance(reason, str) and reason else None


__all__ = [
    "AI_DISABLED_TEXT",
    "AI_PENDING_TEXT",
    "AI_VERDICTS",
    "AI_VERDICT_INCELE",
    "AUTHORITY_AI",
    "AUTHORITY_INCELEME",
    "AUTHORITY_RULES",
    "EXTRA_AI",
    "EXTRA_AI_OUTAGE",
    "EXTRA_AI_PENDING",
    "EXTRA_AUTHORITY",
    "EXTRA_INCELEME",
    "LABEL_INCELEME",
    "ai_decision",
    "ai_details",
    "ai_short_reason",
    "authority",
    "inceleme",
    "inceleme_reason",
    "is_ai_outage",
    "is_ai_pending",
    "is_inceleme",
    "ARA_BANDS",
    "BAND_ALINIR",
    "BAND_ALINMAZ",
    "BAND_ARA",
    "BAND_ARA_LOW",
    "BAND_FIRSAT",
    "EXTRA_APPEAL",
    "EXTRA_BUDGET",
    "EXTRA_FAVOURITE",
    "EXTRA_FIRSAT",
    "EXTRA_FIRST_ACTION",
    "EXTRA_HIDDEN",
    "EXTRA_HIDDEN_REASON",
    "EXTRA_MAINTENANCE",
    "EXTRA_MARKET",
    "EXTRA_OFFER",
    "EXTRA_OLUR",
    "EXTRA_PENDING_DETAIL",
    "EXTRA_PRICE_BAND",
    "EXTRA_R_MARKET",
    "EXTRA_VERDICT_LABEL",
    "FIRST_ACTION_REPORT",
    "GOOD_BANDS",
    "LABEL_FIRSAT",
    "LABEL_PENDING",
    "OLUR_LABELS",
    "favourite",
    "favourite_line",
    "hidden_reason",
    "is_firsat",
    "is_hidden",
    "is_pending_detail",
    "offer",
    "offer_line",
    "olur",
    "olur_text",
    "verdict_label",
]
