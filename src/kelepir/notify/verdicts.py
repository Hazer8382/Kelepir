"""What the panel and Telegram show for a listing's verdict (decisions.md U15-U21). Owner: G.

Pure functions over a listing and its latest evaluation; the rules decide the category, this module
only decides how it is presented:

- **Hidden (U15):** a shown verdict that must never reach the panel's main lists or Telegram on
  its own: every R-level hard-rule failure (decision row 1, ``scores.extra['hard_rule_reject']``),
  a 🚨 scam suspicion, or anything the rules flag ``scores.extra['hidden']`` (with
  ``hidden_reason``). Such listings are listed on 'Elenenler' with the reason. Listings that failed
  F1-F4 (no category) are Elenenler anyway.
- **⏳ İnceleniyor (U16):** a shown verdict known only from a result row (``scores.row_level``, or
  ``scores.extra['pending_detail']``): never ❌ for its price, never a card; it waits for the detail
  page (Gözcü detail reading, or the user's capture). Exception: a row whose listing page is not
  coming (the Gözcü did not queue it, or its 24 h queue time passed: ``listing.extra['detail_queued']``
  False) gets the rules' visible row-level 📞 ARA (decision row 5 with ``pending_detail`` False), which
  follows the normal card policy.
- **⭐ FIRSAT (U17):** an ✅ ALINIR the rules mark ``scores.extra['firsat']`` (also
  ``price_band`` / ``band`` == 'firsat'); stored as ALINIR (no schema change).
- **🤝 Teklif (U17):** the rules' ``scores.extra['teklif'] = {'acilis': int, 'hedef': int}`` when
  given; else computed here: opening = price - max(25,000 TL, 3 %), rounded down to 5,000 TL, target
  = the negotiation's expected final price when it lies between the opening and the price.
- **Favourite and olur ihtimali (U19):** ``scores.extra['favourite']`` (``{key, label,
  budget_ceiling, km_no_penalty_max}``; a bare true also counts), ``scores.extra['olur']`` (``{score,
  level, emoji, label}`` or a number: 🟢 >= 70, 🟡 40-69, 🔴 < 40) and the near-term maintenance
  reserve ``scores.extra['maintenance_reserve']`` (``{items, cost_tl, note, line}``), all written by
  ``rules.decision`` (key names: ``kelepir.rules.verdict``).
- **First action (U18):** ``scores.extra['first_action']`` ('📄 Ekspertiz raporu iste' for an ✅ without a
  report).
- **Benim kararım (U21, U25):** the user's own mark ``listing.extra['benim_kararim']`` ('alinir' | 'ara' |
  'alinmaz'); the panel groups by it when set (it wins over the system verdict, the AI and every
  re-evaluation, also for a hidden listing the user wants back); his ❌ moves the car to 'Elenenler'
  ('Senin kararın').
- **U24 'AI karar verir' / U25 '🔍 İnceleme':** ``scores.extra['ai_pending']`` ('📞 ARA · 🤖 AI
  değerlendiriyor'), ``['ai']`` (the AI decision: verdict, short reason, details for ALINIR/ARA),
  ``['ai_outage']`` (a rule-clear ✅ while the AI cannot run) and ``['inceleme']`` (the user decides
  with one click; its own panel group and page, never a Telegram card).
- **🤖 AI incelemesi (U21):** done / waiting / failed / not done, from the ANALYZE job state and the
  latest deep evaluation (:func:`ai_review`).

The SQL mirror of :func:`group_key` / :func:`is_hidden` / :func:`is_pending` lives in
:mod:`kelepir.notify.queries` (tested against this module).
"""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from kelepir.core.enums import Category, Severity
from kelepir.core.models import Evaluation, Listing
from kelepir.core.timeutil import to_tr
from kelepir.normalize.text import fold

# --------------------------------------------------------------------------- labels

FIRSAT_EMOJI = "⭐"
FIRSAT_NAME = "FIRSAT"
FIRSAT_LABEL = f"{FIRSAT_EMOJI} {FIRSAT_NAME}"
PENDING_EMOJI = "⏳"
PENDING_NAME = "İnceleniyor"
PENDING_LABEL = f"{PENDING_EMOJI} {PENDING_NAME}"
PENDING_ACTION = "ilan detayı bekleniyor (Gözcü açınca ya da sen gönderince karar verilir)"
HIDDEN_DEFAULT_REASON = "kesin kural (hasar / kayıt)"
# The rules' decision row of a row-level listing (rules.decision row 5: ⏳, or the visible 📞 of a row
# whose listing page is not coming).
ROW_LEVEL_RULE_ROW = 5
SCAM_REASON = "🚨 Dolandırıcılık şüphesi"

# U17 opening offer: price - max(25,000 TL, 3 %), rounded down to 5,000 TL.
OFFER_MIN_TL = 25_000
OFFER_PCT = 3
OFFER_STEP_TL = 5_000
OFFER_CATEGORIES: tuple[Category, ...] = (Category.ALINIR, Category.ARA, Category.RISKLI_UCUZ)

# U19 olur ihtimali bands.
OLUR_HIGH = 70
OLUR_MID = 40

# U21 the user's own verdict (listing.extra).
USER_VERDICT_KEY = "benim_kararim"
USER_VERDICT_AT_KEY = "benim_kararim_at"
USER_VERDICT_LABELS: dict[str, str] = {"alinir": "Alınır", "ara": "Ara", "alinmaz": "Alınmaz"}
USER_VERDICT_EMOJI: dict[str, str] = {"alinir": "✅", "ara": "📞", "alinmaz": "❌"}

# Panel groups (U21 order + U25): ⭐/✅ Alınabilir, 📞 Aranacaklar, 🔍 İnceleme, ⏳ İnceleniyor, ❌ Alınmaz.
GROUP_ALINABILIR = "alinabilir"
GROUP_ARANACAKLAR = "aranacaklar"
GROUP_INCELEME = "inceleme"
GROUP_INCELENIYOR = "inceleniyor"
GROUP_ALINMAZ = "alinmaz"
# Round 5 (user, 2026-11-30): a listing that was not opened and read is never in a list - '⏳ İnceleniyor'
# rows are only counted ('⏳ Okunuyor: N'), so GROUP_INCELENIYOR is no panel group any more.
GROUP_KEYS: tuple[str, ...] = (GROUP_ALINABILIR, GROUP_ARANACAKLAR, GROUP_INCELEME, GROUP_ALINMAZ)
# U25: the user's ✅ / 📞 move the car to that group; his ❌ moves it to 'Elenenler' ('Senin kararın').
USER_VERDICT_GROUPS: dict[str, str | None] = {"alinir": GROUP_ALINABILIR, "ara": GROUP_ARANACAKLAR,
                                              "alinmaz": None}
USER_REJECT_REASON = "Senin kararın: ❌ Alınmaz"
# user_outcome rows of the user's own decisions (later calibration, U25): 'benim_kararim:<value>'.
USER_OUTCOME_PREFIX = "benim_kararim"
INCELEME_EMOJI = "🔍"
INCELEME_NAME = "İnceleme"
INCELEME_LABEL = f"{INCELEME_EMOJI} {INCELEME_NAME}"
AI_PENDING_LINE = "🤖 AI değerlendiriyor"
AI_OUTAGE_LINE = "🤖 AI şu an yapılamıyor; karar bekliyor"
# Groups whose listings are call candidates (Aranacaklar page, /bugun, /aranacaklar, /stok).
CALL_GROUPS: tuple[str, ...] = (GROUP_ALINABILIR, GROUP_ARANACAKLAR)
# U33 (listing.extra, written by the pipeline from sources.<name>.makes / show_all): 'show_all' = a
# listing of a source whose every listing is shown (a hidden verdict is a visible ❌ with its reason);
# 'out_of_scope' = a stored listing of a make the source no longer watches (never in a list).
SHOW_ALL_KEY = "show_all"
OUT_OF_SCOPE_KEY = "out_of_scope"
# U34: 'focus' = a listing of the focus families while settings.focus.notify_all is on (the pipeline
# writes it at each evaluation): shown and announced exactly like a 'show_all' listing.
FOCUS_KEY = "focus"
SHOW_ALL_NOTE = "kaynağın tüm ilanları gösteriliyor"

_TRUE_TEXTS = frozenset({"evet", "true", "1", "yes"})
_DISTANCE_RE = re.compile(r"\s*;?\s*uzakl[ıi]k\s*\+?\s*[\d.,]+\s*puan\s*;?", re.IGNORECASE)
_NO_NEGOTIATION_RE = re.compile(
    r"pazarl[ıi](?:ğ|g)a\s+gerek\s+(?:yok|kalmaz|olmayabilir)"
    r"|pazarl[ıi]k\s+(?:yapmaya\s+|yapmaya\s+pek\s+)?gerek\s+(?:yok|kalmaz|olmayabilir)"
    r"|pazarl[ıi]k\s+(?:gerekmez|gerekmiyor|yapılmamal[ıi])",
    re.IGNORECASE,
)
NEGOTIATE_ANYWAY = "pazarlık yine de yapılır (açılış teklifiyle başla)"
_CATEGORY_NAMES: dict[Category, str] = {
    Category.ALINIR: "ALINIR",
    Category.ARA: "ARA",
    Category.RISKLI_UCUZ: "RİSKLİ AMA UCUZ",
    Category.ALINMAZ: "ALINMAZ",
    Category.DOLANDIRICILIK: "DOLANDIRICILIK ŞÜPHESİ",
}


def _grouped(amount: int) -> str:
    """1050000 -> '1.050.000' (Turkish thousands separator)."""
    return f"{int(amount):,}".replace(",", ".")


def _extra(evaluation: Evaluation | None) -> Mapping[str, Any]:
    if evaluation is None:
        return {}
    extra = evaluation.scores.extra
    return extra if isinstance(extra, Mapping) else {}


def _true(value: Any) -> bool:
    """A flag the rules may write as JSON true / 1 / 'evet'."""
    if isinstance(value, bool):
        return value
    if isinstance(value, int) and not isinstance(value, bool):
        return value == 1
    return isinstance(value, str) and fold(value).strip() in _TRUE_TEXTS


def _int(value: Any) -> int | None:
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, (int, float)):
        return int(round(value))
    if isinstance(value, str):
        digits = re.sub(r"[^\d]", "", value)
        return int(digits) if digits else None
    return None


def _text(value: Any) -> str | None:
    if not isinstance(value, str):
        return None
    text = " ".join(value.split())
    return text or None


# --------------------------------------------------------------------------- hidden / pending / FIRSAT


def hidden_reason(evaluation: Evaluation | None) -> str | None:
    """Why a shown verdict is hidden from the main lists and Telegram (U15), None when it is not.

    Filtered listings (no category) are not 'hidden' here: they fail F1-F4 and live on Elenenler
    with their filter reason anyway."""
    if evaluation is None or evaluation.category is None:
        return None
    extra = _extra(evaluation)
    if evaluation.category is Category.DOLANDIRICILIK:
        signals = extra.get("scam_signals")
        first = next((_text(s) for s in signals if _text(s)), None) if isinstance(signals, list) else None
        return f"{SCAM_REASON}: {first}" if first else SCAM_REASON
    if _true(extra.get("hidden")) or _true(extra.get("hard_rule_reject")) or evaluation.rule_row == 1:
        given = _text(extra.get("hidden_reason"))
        if given:
            return clean_reason(given)
        for reason in evaluation.reasons:
            if reason.severity is Severity.R and reason.message.strip():
                return clean_reason(reason.message)
        first = next((r.message for r in evaluation.reasons if r.message.strip()), None)
        return clean_reason(first) if first else HIDDEN_DEFAULT_REASON
    return None


def is_hidden(evaluation: Evaluation | None) -> bool:
    return hidden_reason(evaluation) is not None


def is_pending(evaluation: Evaluation | None) -> bool:
    """⏳ İnceleniyor (U16): a shown, not hidden verdict known only from a result row, unless the
    rules gave the visible row-level 📞 of a row whose listing page is not coming (decision row 5 with
    ``pending_detail`` False)."""
    if evaluation is None or evaluation.category is None or is_hidden(evaluation):
        return False
    extra = _extra(evaluation)
    if _true(extra.get("pending_detail")):
        return True
    if evaluation.rule_row == ROW_LEVEL_RULE_ROW and extra.get("pending_detail") is False:
        return False
    return bool(evaluation.scores.row_level)


def inceleme(evaluation: Evaluation | None) -> Mapping[str, Any] | None:
    """U25 '🔍 İnceleme' ({reason, source: kural|yz}) of a shown, not hidden verdict, else None."""
    if evaluation is None or evaluation.category is None or is_hidden(evaluation):
        return None
    value = _extra(evaluation).get("inceleme")
    return value if isinstance(value, Mapping) else None


def is_inceleme(evaluation: Evaluation | None) -> bool:
    """U25: the user decides this car with one click (no automatic verdict, no Telegram card)."""
    return inceleme(evaluation) is not None


def inceleme_reason(evaluation: Evaluation | None) -> str | None:
    value = inceleme(evaluation)
    return _text(value.get("reason")) if value is not None else None


def is_ai_pending(evaluation: Evaluation | None) -> bool:
    """U24: '📞 ARA · 🤖 AI değerlendiriyor' (the AI has not decided yet; never ❌ for the price)."""
    return evaluation is not None and evaluation.category is not None and _true(_extra(evaluation).get("ai_pending"))


def ai_decision(evaluation: Evaluation | None) -> Mapping[str, Any] | None:
    """U24: the AI decision in force ({verdict, short_reason, strong, details}) or None."""
    value = _extra(evaluation).get("ai")
    return value if isinstance(value, Mapping) and value.get("verdict") else None


def ai_short_reason(evaluation: Evaluation | None) -> str | None:
    """The AI's one or two sentences (U24: the panel row, the card and the detail page show it)."""
    decision = ai_decision(evaluation)
    return _text(decision.get("short_reason")) if decision is not None else None


def ai_details(evaluation: Evaluation | None) -> Mapping[str, Any] | None:
    """The AI's details, only for an AI ALINIR/ARA that decided the category (U24)."""
    decision = ai_decision(evaluation)
    if decision is None or decision.get("verdict") not in ("ALINIR", "ARA") or is_inceleme(evaluation):
        return None
    details = decision.get("details")
    return details if isinstance(details, Mapping) and details else None


def ai_strong(evaluation: Evaluation | None) -> bool:
    decision = ai_decision(evaluation)
    return bool(decision is not None and decision.get("strong") is True)


def is_ai_outage(evaluation: Evaluation | None) -> bool:
    """U24: a rule-clear ✅ shown while the AI cannot run (it decides once it is back)."""
    return _true(_extra(evaluation).get("ai_outage"))


def summary_line(evaluation: Evaluation | None) -> str | None:
    """The one line under a panel row (U24/U25): the İnceleme reason, the AI's short reason, or
    '🤖 AI değerlendiriyor'; None when the verdict has none of them."""
    if evaluation is None or evaluation.category is None or is_hidden(evaluation):
        return None
    reason = inceleme_reason(evaluation)
    if reason:
        return f"{INCELEME_EMOJI} {reason}"
    if is_ai_pending(evaluation):
        first = evaluation.reasons[0].message if evaluation.reasons else ""
        return AI_OUTAGE_LINE if "yapılamıyor" in first else AI_PENDING_LINE
    short = ai_short_reason(evaluation)
    if short:
        return f"🤖 {short}"
    if is_ai_outage(evaluation):
        return "🤖 AI şu an yapılamıyor: kurallara göre ✅"
    return None


def is_firsat(evaluation: Evaluation | None) -> bool:
    """⭐ FIRSAT (U17): an ✅ ALINIR the rules marked as an exceptional price."""
    if evaluation is None or evaluation.category is not Category.ALINIR or is_hidden(evaluation):
        return False
    extra = _extra(evaluation)
    if _true(extra.get("firsat")) or _true(extra.get("is_firsat")):
        return True
    for key in ("price_band", "band", "fiyat_bandi", "verdict_band"):
        value = extra.get(key)
        if isinstance(value, str) and "firsat" in fold(value):
            return True
    return False


def display_name(evaluation: Evaluation | None) -> str:
    """'FIRSAT', 'İnceleniyor', 'ALINIR', 'ARA', ... (no emoji); 'Elendi' without a category."""
    if evaluation is None or evaluation.category is None:
        return "Elendi"
    if is_firsat(evaluation):
        return FIRSAT_NAME
    if is_pending(evaluation):
        return PENDING_NAME
    if is_inceleme(evaluation):
        return INCELEME_NAME
    return _CATEGORY_NAMES[evaluation.category]


def display_emoji(evaluation: Evaluation | None) -> str:
    if evaluation is None or evaluation.category is None:
        return "🚫"
    if is_firsat(evaluation):
        return FIRSAT_EMOJI
    if is_pending(evaluation):
        return PENDING_EMOJI
    if is_inceleme(evaluation):
        return INCELEME_EMOJI
    return evaluation.category.emoji


def display_label(evaluation: Evaluation | None) -> str:
    """'⭐ FIRSAT', '⏳ İnceleniyor', '🔍 İnceleme', '✅ ALINIR', ... ; 'Elendi' for a filtered evaluation."""
    if evaluation is None or evaluation.category is None:
        return "Elendi"
    if is_firsat(evaluation):
        return FIRSAT_LABEL
    if is_pending(evaluation):
        return PENDING_LABEL
    if is_inceleme(evaluation):
        return INCELEME_LABEL
    return evaluation.category.label_tr


def display_css(evaluation: Evaluation | None) -> str:
    """CSS suffix of the panel badge: 'firsat', 'inceleniyor', 'inceleme', 'alinir', 'ara', 'riskli', ..."""
    if evaluation is None or evaluation.category is None:
        return "elendi"
    if is_firsat(evaluation):
        return "firsat"
    if is_pending(evaluation):
        return "inceleniyor"
    if is_inceleme(evaluation):
        return "inceleme"
    return {Category.ALINIR: "alinir", Category.ARA: "ara", Category.RISKLI_UCUZ: "riskli",
            Category.ALINMAZ: "alinmaz", Category.DOLANDIRICILIK: "dolandiricilik"}[evaluation.category]


# --------------------------------------------------------------------------- the user's own verdict


def user_verdict(listing: Listing | None) -> str | None:
    """'alinir' | 'ara' | 'alinmaz' when the user marked the listing (U21), else None."""
    if listing is None:
        return None
    value = listing.extra.get(USER_VERDICT_KEY)
    return value if isinstance(value, str) and value in USER_VERDICT_LABELS else None


def user_verdict_label(listing: Listing | None) -> str | None:
    """'✅ Alınır' / '📞 Ara' / '❌ Alınmaz' of the user's mark, None without one."""
    mark = user_verdict(listing)
    return f"{USER_VERDICT_EMOJI[mark]} {USER_VERDICT_LABELS[mark]}" if mark else None


def user_hidden_reason(listing: Listing | None) -> str | None:
    """'Senin kararın: ❌ Alınmaz' when the user's own ❌ took the listing to 'Elenenler' (U25)."""
    return USER_REJECT_REASON if user_verdict(listing) == "alinmaz" else None


def shown_all(listing: Listing | None) -> bool:
    """U33: every listing of its source is shown (``listing.extra['show_all']``); U34: also every
    listing of the focus families (``listing.extra['focus']``)."""
    return listing is not None and (_true(listing.extra.get(SHOW_ALL_KEY)) or focused(listing))


def focused(listing: Listing | None) -> bool:
    """U34: a listing of the focus families, every one shown and announced (``listing.extra['focus']``)."""
    return listing is not None and _true(listing.extra.get(FOCUS_KEY))


def out_of_scope(listing: Listing | None) -> bool:
    """U33: a stored listing of a make its source no longer watches (``listing.extra['out_of_scope']``)."""
    return listing is not None and _true(listing.extra.get(OUT_OF_SCOPE_KEY))


def group_key(listing: Listing | None, evaluation: Evaluation | None) -> str | None:
    """Panel group of a listing (:data:`GROUP_KEYS`); None = not in the main lists (filtered at F1-F4,
    hidden by U15 without a mark of the user, or the user's own ❌: 'Elenenler', U25). The user's mark
    always wins (U21/U25), also over the AI and over re-evaluations. U33: a listing out of its
    source's scope is in no list; a hidden verdict of a ``show_all`` listing is a visible ❌."""
    if out_of_scope(listing):
        return None
    mark = user_verdict(listing)
    if mark:
        return USER_VERDICT_GROUPS[mark]
    if evaluation is None or evaluation.category is None:
        return None
    if is_hidden(evaluation):
        return GROUP_ALINMAZ if shown_all(listing) else None
    if is_pending(evaluation):
        return None  # round 5: never listed before its page is read; only counted ('⏳ Okunuyor')
    if is_inceleme(evaluation):
        return GROUP_INCELEME
    if evaluation.category is Category.ALINIR:
        return GROUP_ALINABILIR
    if evaluation.category in (Category.ARA, Category.RISKLI_UCUZ):
        return GROUP_ARANACAKLAR
    return GROUP_ALINMAZ


def is_call_candidate(listing: Listing | None, evaluation: Evaluation | None) -> bool:
    """In the 'Alınabilir' or 'Aranacaklar' group (Aranacaklar page, /bugun, digests)."""
    return group_key(listing, evaluation) in CALL_GROUPS


# --------------------------------------------------------------------------- offer (U17)


@dataclass(frozen=True)
class Offer:
    """🤝 Teklif: the opening offer and, when known, the target (expected final price)."""

    opening: int
    target: int | None = None
    computed: bool = True  # computed here (False: written by the rules)


def opening_offer(price: int) -> int:
    """U17: price - max(25,000 TL, 3 %), rounded down to 5,000 TL (integer arithmetic)."""
    cut_x100 = max(OFFER_MIN_TL * 100, int(price) * OFFER_PCT)
    value_x100 = int(price) * 100 - cut_x100
    return max(0, value_x100 // (OFFER_STEP_TL * 100) * OFFER_STEP_TL)


def _round_step(value: int) -> int:
    return int(round(value / OFFER_STEP_TL)) * OFFER_STEP_TL


def _rule_offer(extra: Mapping[str, Any]) -> tuple[int | None, int | None]:
    data = extra.get("teklif") if isinstance(extra.get("teklif"), Mapping) else extra.get("offer")
    opening = target = None
    if isinstance(data, Mapping):
        opening = _int(next((data[k] for k in ("acilis", "opening", "open", "teklif") if k in data), None))
        target = _int(next((data[k] for k in ("hedef", "target", "expected") if k in data), None))
    elif data is not None:
        opening = _int(data)
    if opening is None:
        opening = _int(next((extra[k] for k in ("teklif_acilis", "offer_open", "opening_offer") if k in extra), None))
    if target is None:
        target = _int(next((extra[k] for k in ("teklif_hedef", "offer_target", "target_price") if k in extra), None))
    return opening, target


def offer_for(evaluation: Evaluation | None, listing: Listing | None = None, *, price: int | None = None
              ) -> Offer | None:
    """The 🤝 Teklif of a ✅/⭐/📞/⚠️ verdict (U17: every one of them carries it); None for ❌, 🚨,
    ⏳ İnceleniyor, hidden or filtered verdicts and when the cash price is unknown."""
    if evaluation is None or evaluation.category not in OFFER_CATEGORIES:
        return None
    if is_hidden(evaluation) or is_pending(evaluation):
        return None
    if price is None and listing is not None and listing.price is not None:
        price = listing.price.cash
    rule_opening, rule_target = _rule_offer(_extra(evaluation))
    if rule_opening is not None and rule_opening > 0:
        opening, computed = rule_opening, False
    elif price:
        opening, computed = opening_offer(price), True
    else:
        return None
    target = rule_target
    if target is None and evaluation.negotiation is not None and evaluation.negotiation.expected_final:
        target = _round_step(int(evaluation.negotiation.expected_final))
    if target is not None and (target < opening or (price and target > price)):
        target = None  # an expected final below the opening offer is no target to aim for
    return Offer(opening=opening, target=target, computed=computed)


# --------------------------------------------------------------------------- favourites and olur (U19)


@dataclass(frozen=True)
class Olur:
    """Olur ihtimali 0-100 with its band (🟢 >= 70, 🟡 40-69, 🔴 < 40; the rules' level wins)."""

    score: int
    level: str | None = None  # 'yuksek' | 'orta' | 'dusuk' as the rules wrote it

    @property
    def band(self) -> str:
        if self.level in ("yuksek", "orta", "dusuk"):
            return self.level
        return "yuksek" if self.score >= OLUR_HIGH else "orta" if self.score >= OLUR_MID else "dusuk"

    @property
    def emoji(self) -> str:
        return {"yuksek": "🟢", "orta": "🟡", "dusuk": "🔴"}[self.band]

    @property
    def label_tr(self) -> str:
        return {"yuksek": "yüksek", "orta": "orta", "dusuk": "düşük"}[self.band]

    @property
    def text(self) -> str:
        """'🟢 yüksek'."""
        return f"{self.emoji} {self.label_tr}"


@dataclass(frozen=True)
class Favourite:
    """A favourite model of the user (U19): Toyota 1.8 Hybrid, Clio 5, Megane 4."""

    label: str | None = None
    ceiling: int | None = None
    km_free: int | None = None


def olur_of(evaluation: Evaluation | None) -> Olur | None:
    extra = _extra(evaluation)
    for key in ("olur", "olur_ihtimali", "olur_score", "olur_puani"):
        value = extra.get(key)
        level = None
        if isinstance(value, Mapping):
            raw_level = value.get("level") or value.get("seviye")
            level = fold(raw_level).replace(" ", "") if isinstance(raw_level, str) else None
            value = next((value[k] for k in ("score", "puan", "skor", "value", "deger") if k in value), None)
        score = _int(value)
        if score is not None:
            return Olur(score=max(0, min(100, score)), level=level)
    return None


def favourite_of(evaluation: Evaluation | None) -> Favourite | None:
    extra = _extra(evaluation)
    for key in ("favourite", "favorite", "favori", "is_favourite"):
        value = extra.get(key)
        if isinstance(value, Mapping):
            if value.get("favori") is False or value.get("favourite") is False:
                return None
            return Favourite(
                label=_text(next((value[k] for k in ("label", "ad", "name", "model") if k in value), None)),
                ceiling=_int(next((value[k] for k in ("budget_ceiling", "ceiling", "tavan", "budget", "butce")
                                   if k in value), None)),
                km_free=_int(next((value[k] for k in ("km_no_penalty_max", "km_free", "km_limit", "km_siniri")
                                   if k in value), None)),
            )
        if isinstance(value, str) and value.strip() and not _true(value) and fold(value) not in ("hayir", "false"):
            return Favourite(label=_text(value))
        if _true(value):
            return Favourite()
    return None


def favourite_line(evaluation: Evaluation | None) -> str | None:
    """'⭐ Favori · Olur: 🟢 yüksek' (the card's extra line for favourites, U19)."""
    if favourite_of(evaluation) is None:
        return None
    olur = olur_of(evaluation)
    return "⭐ Favori" + (f" · Olur: {olur.text}" if olur is not None else "")


def _pair(value: Any) -> tuple[int, int] | None:
    if isinstance(value, (list, tuple)) and len(value) == 2:
        low, high = _int(value[0]), _int(value[1])
        if low is not None and high is not None:
            return low, high
    return None


def reserve_of(evaluation: Evaluation | None) -> tuple[list[str], tuple[int, int] | None, str | None]:
    """(item lines, total range, note) of a favourite's near-term maintenance reserve (U19,
    ``scores.extra['maintenance_reserve']`` = ``{items: [str], cost_tl: [low, high], note, line}``; items
    may also be ``{item, cost_tl, when}`` mappings)."""
    extra = _extra(evaluation)
    data = extra.get("maintenance_reserve")
    if not isinstance(data, Mapping):
        data = extra.get("bakim_rezervi")
    if not isinstance(data, Mapping):
        return [], None, None
    lines: list[str] = []
    for item in data.get("items") or []:
        if isinstance(item, str) and item.strip():
            lines.append(" ".join(item.split()))
            continue
        if not isinstance(item, Mapping):
            continue
        name = _text(item.get("item"))
        if not name:
            continue
        cost = _pair(item.get("cost_tl"))
        when = _text(item.get("when"))
        amount = f"{_grouped(cost[0])}–{_grouped(cost[1])} TL" if cost is not None else ""
        lines.append(name + (f": {amount}" if amount else "") + (f" ({when})" if when else ""))
    total = _pair(data.get("cost_tl")) or _pair(data.get("toplam"))
    return lines, total, _text(data.get("note")) or _text(data.get("not"))


def first_action(evaluation: Evaluation | None) -> str | None:
    """The rules' first action (U18: '📄 Ekspertiz raporu iste'), None without one."""
    return _text(_extra(evaluation).get("first_action"))


# --------------------------------------------------------------------------- AI review (U21)


@dataclass(frozen=True)
class AiReview:
    """'🤖 AI incelemesi: yapıldı / bekliyor / yapılamadı / yapılmadı' with a short detail."""

    state: str  # 'yapildi' | 'bekliyor' | 'yapilamadi' | 'yok'
    detail: str | None = None

    @property
    def word(self) -> str:
        return {"yapildi": "yapıldı", "bekliyor": "bekliyor", "yapilamadi": "yapılamadı",
                "yok": "yapılmadı"}[self.state]

    @property
    def text(self) -> str:
        return f"🤖 AI incelemesi: {self.word}" + (f" ({self.detail})" if self.detail else "")

    @property
    def css(self) -> str:
        return {"yapildi": "ok", "bekliyor": "warn", "yapilamadi": "error", "yok": "off"}[self.state]


_ERROR_CLASS_TR = {
    "usage_limit": "Claude kullanım sınırı",
    "auth": "Claude oturumu geçersiz",
    "not_found": "Claude bulunamadı",
    "timeout": "zaman aşımı",
    "max_turns": "tur sınırı",
    "schema": "yanıt biçimi hatalı",
    "transient": "geçici bağlantı hatası",
}


def _job_error_tr(error: str | None) -> str | None:
    text = (error or "").strip()
    if not text:
        return None
    head = text.split(":", 1)[0].strip().lower()
    if head in _ERROR_CLASS_TR:
        return _ERROR_CLASS_TR[head]
    clean = re.sub(r"\(\s*[A-Za-z_][\w.]*(?:Error|Exception)\b[^)]*\)", "", text).strip()
    return (clean[:80].rstrip() + "…") if len(clean) > 80 else (clean or None)


def ai_review(
    listing: Listing | None,
    evaluation: Evaluation | None,
    *,
    job_state: str | None = None,
    job_error: str | None = None,
    job_at: datetime | None = None,
    deep_at: datetime | None = None,
) -> AiReview:
    """The AI review state of a listing (U21) from its newest ANALYZE job and newest deep evaluation."""
    state = (job_state or "").lower() or None
    if state == "running":
        return AiReview("bekliyor", "şu an çalışıyor")
    if state == "pending":
        return AiReview("bekliyor", "sırada")
    if state == "parked":
        return AiReview("bekliyor", _job_error_tr(job_error) or "Claude şu an kullanılamıyor; sonra denenecek")
    if deep_at is not None and (state in (None, "done") or job_at is None or deep_at >= job_at):
        return AiReview("yapildi", f"{to_tr(deep_at):%d.%m %H:%M}")
    if state == "failed":
        return AiReview("yapilamadi", _job_error_tr(job_error))
    if state == "done":
        return AiReview("yapilamadi", "sonuç kaydedilemedi")
    if evaluation is None or evaluation.category is None:
        return AiReview("yok", "filtrede elendi, gerek yok")
    if is_hidden(evaluation):
        return AiReview("yok", "kesin kurala takıldı, gerek yok")
    if is_pending(evaluation):
        return AiReview("bekliyor", "önce ilan detayı okunmalı")
    if _extra(evaluation).get("authority") == "kural":
        return AiReview("yok", "kuralın kararı kesin, gerek yok")
    if user_verdict(listing) == "alinmaz":
        return AiReview("yok", "senin kararın: alınmaz")
    if is_ai_pending(evaluation):
        return AiReview("bekliyor", "günlük sırada; sırası gelince karar verir")
    return AiReview("yok", "kuyruğa alınmadı; ilan sayfasından iste")


# --------------------------------------------------------------------------- text hygiene


def clean_reason(text: str) -> str:
    """A reason text without the distance term ('uzaklık +2 puan'): the distance to the base city is
    never shown (U21) and 'pazarlığa gerek yok' never appears (U17)."""
    cleaned = _DISTANCE_RE.sub("", text)
    cleaned = re.sub(r"\(\s*;\s*", "(", cleaned)
    cleaned = re.sub(r"\s*;\s*\)", ")", cleaned)
    cleaned = re.sub(r"\(\s*\)", "", cleaned)
    cleaned = _NO_NEGOTIATION_RE.sub(NEGOTIATE_ANYWAY, cleaned)
    return " ".join(cleaned.split())


def clean_reasons(texts: Sequence[str]) -> list[str]:
    return [c for c in (clean_reason(t) for t in texts) if c]


def fix_negotiation_text(text: str) -> str:
    """Replace 'pazarlığa gerek yok' (and its variants) in a longer text, keeping its layout (U17:
    always negotiate)."""
    return _NO_NEGOTIATION_RE.sub(NEGOTIATE_ANYWAY, text)
