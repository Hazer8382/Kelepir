"""Notification outbox (spec 8). Owner: G (interface).

Dedupe key (listing/vehicle, category, price); store message_ids; re-alert only on material
change; restarts resend pending items. Quiet hours 23:00-08:00 for everything except ALINIR;
loud budget per day (presets az 4 / normal 8 / çok 15). Uses repo.outbox_* functions.

A verdict is queued as the simple card of U13 (``templates.listing_card``: photo + short caption
or one short message, one row of inline buttons '🔗 İlana git' + '📋 Detay'; the bot sends the full
analysis on demand):

- ✅ ALINIR keeps the rules' ``loud`` delivery; 📞 ARA, ⚠️ RİSKLİ AMA UCUZ and 🚨 DOLANDIRICILIK
  are silent cards (never bundled any more): :func:`card_delivery`.
- ❌ ALINMAZ gets no card unless the user sent the listing himself (``listing.extra['user_sent']``:
  Telegram, panel, CLI, extension click). The silent follow-up reply to an earlier card of U13 is
  off since D17 (:data:`ALINMAZ_FOLLOW_UP`).
- Minimal mode (``settings.telegram.minimal``, decisions.md U14 with the Telegram policy of
  2026-11-30 afternoon, U15-U21; the pipeline decides which verdicts qualify: :func:`automatic_card`,
  :func:`firsat_issues`): ⭐ FIRSAT and ✅ ALINIR loud, ⚠️ RİSKLİ AMA UCUZ silent, 📞 ARA silent only
  for a P1/P2 model at r <= -3 % (``telegram.firsat``) or a favourite with olur 🟢; never a card for
  ⏳ İnceleniyor (row level, U16) or a hidden listing (U15). A listing the user did not send gets one
  automatic card; another one only on an upgrade (📞 -> ✅/⭐, ✅ -> ⭐: :func:`upgrade_due`) or after its
  cash price fell at least :data:`REPEAT_CARD_DROP_PCT` % below the price on the last card
  (:func:`repeat_card_due`).

Delivery classes of the queued items:

- ``loud``: own message with sound. During quiet hours (except ✅ ALINIR), in silent mode, or
  once the daily loud budget is used up, it is sent without sound instead.
- ``silent``: own message without sound. ❌ ALINMAZ items queued by older versions beyond
  ``alinmaz_group_per_hour`` per hour are held (state ``notify.alinmaz_held``) and sent together
  as one grouped message once the first held item has waited an hour (or 20 are held); cards of
  user-sent listings and follow-ups are never grouped.
- ``bundle`` (items queued by older versions only): not sent by :func:`flush`;
  :func:`kelepir.notify.digests.hourly_bundle` (and the 07:45 digest) collect them.

Items older than ``EXPIRY_HOURS`` are marked failed instead of being sent late (e.g. after a long
downtime or when Telegram gets configured later). A sender signals errors with
:class:`DeliveryError` (``permanent=False`` = channel down: stop this round, retry later).
"""

from __future__ import annotations

import asyncio
import logging
import weakref
from collections.abc import Sequence
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Protocol

from kelepir.config.settings import Settings
from kelepir.core.enums import Category, Confidence, Delivery, Stage, Tier
from kelepir.core.hashing import short_hash
from kelepir.core.models import Evaluation, FactSheet, Listing, OutboxItem, Verdict
from kelepir.core.timeutil import from_db, now, to_db
from kelepir.db import repo
from kelepir.db.connection import Database
from kelepir.notify import actions, queries
from kelepir.notify import verdicts as vv
from kelepir.notify.templates import (
    CATEGORY_NAMES_TR,
    TELEGRAM_CAPTION_LIMIT,
    card_url,
    escape_html,
    format_number,
    format_pct,
    listing_card,
    r_phrase,
    split_html_lines,
)

log = logging.getLogger(__name__)

VERDICT_KIND = "verdict"
TEXT_KIND = "text"
GROUP_KIND = "group"
# Messages the bot sent outside the queue ('📋 Detay' answers), recorded so a reply to them is a
# note for the listing (queries.listing_for_message); never delivered by flush.
DETAIL_KIND = "detail"
# D17 (2026-11-30, supersedes the U13 exception): a ❌ ALINMAZ of a listing that already got a card
# is no longer sent as a silent follow-up reply (the user wants no such messages; Detay and the
# panel show the current verdict). True restores the U13 behaviour.
ALINMAZ_FOLLOW_UP = False
# U14 minimal mode: a listing the user did not send gets one automatic card; another one only when
# its cash price fell at least this many percent below the price on its last card (or on an upgrade).
REPEAT_CARD_DROP_PCT = 3.0
# Categories that need the opportunity filter (settings.telegram.firsat) for an automatic card: only
# 📞 ARA since the policy of 2026-11-30 afternoon (⚠️ RİSKLİ AMA UCUZ is always a silent card).
FIRSAT_CATEGORIES: tuple[Category, ...] = (Category.ARA,)
_EPS = 1e-9

EXPIRY_HOURS = 24
MAX_ATTEMPTS = 8
GROUP_WINDOW = timedelta(hours=1)
STATE_LOUD_BUDGET = "notify.loud_budget"
STATE_ALINMAZ_RECENT = "notify.alinmaz_recent"
STATE_ALINMAZ_HELD = "notify.alinmaz_held"
GROUP_MAX_ITEMS = 20
# Text items that may ring inside quiet hours: the morning digest (dedupe key of app.scheduler).
LOUD_IN_QUIET_PREFIXES: tuple[str, ...] = ("digest:morning:",)
# U34 (decisions.md): payload flag of a focus listing's message (its announcement card, its sale / price
# news) while settings.focus.notify_all is on: rings at once, inside the quiet hours too (only the
# silent mode mutes it); never counted in the daily loud budget.
FOCUS_PAYLOAD_KEY = "focus"
UNEXPECTED_DELIVERY_TR = "beklenmeyen gönderim hatası (ayrıntılar günlük dosyasında)"


class Sender(Protocol):
    """Delivers one outbox item and returns the platform message ids."""

    async def send(self, item: OutboxItem) -> Sequence[int]: ...


class DeliveryError(Exception):
    """Raised by a Sender. ``permanent=True``: give up on this item; False: channel unavailable."""

    def __init__(self, message: str, *, permanent: bool = False) -> None:
        super().__init__(message)
        self.permanent = permanent


def dedupe_key(listing_id: int, category: Category, price_cash: int | None, stage: Stage) -> str:
    """Stable key so the same verdict is never sent twice."""
    price = str(int(price_cash)) if price_cash is not None else "na"
    return f"verdict:{int(listing_id)}:{Category(category).value}:{price}:{Stage(stage).value}"


def card_delivery(verdict: Verdict) -> Delivery:
    """U13: ✅ ALINIR keeps a loud delivery; every other card is silent (and never bundled)."""
    if verdict.category is Category.ALINIR and verdict.delivery is Delivery.LOUD:
        return Delivery.LOUD
    return Delivery.SILENT


def _tier_of(evaluation: Evaluation) -> Tier:
    """The model tier the rules used (unknown -> P4, the 'not listed' tier)."""
    if evaluation.tier is not None and evaluation.tier is not Tier.X:
        return evaluation.tier
    try:
        tier = Tier(str(evaluation.scores.extra.get("tier") or Tier.P4.value))
    except ValueError:
        return Tier.P4
    return Tier.P4 if tier is Tier.X else tier


def _budget_probability(evaluation: Evaluation) -> float | None:
    """P(final price <= budget) as the rules used it (``scores.extra``), else the negotiation's."""
    value = evaluation.scores.extra.get("p_final_le_budget")
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return float(value)
    neg = evaluation.negotiation
    return neg.p_final_le_budget if neg is not None else None


def firsat_issues(evaluation: Evaluation, settings: Settings) -> list[str]:
    """Why a verdict of a listing the user did not send is no automatic Telegram card in minimal
    mode (the Telegram policy of 2026-11-30 afternoon, U15-U21); an empty list = it gets one.

    ⭐ FIRSAT / ✅ ALINIR and ⚠️ RİSKLİ AMA UCUZ always do; 📞 ARA only for a favourite with olur 🟢
    (U19) or when every condition of ``settings.telegram.firsat`` holds (model tier P1/P2, r at most
    -``min_discount_pct`` % (3), and the optional fair-value confidence / budget conditions); never a
    ⏳ İnceleniyor (U16), a hidden listing (U15), ❌ or a filtered one. Short Turkish texts
    (``scores.extra['card_skip']``, logs)."""
    category = evaluation.category
    if category is None:
        return ["elenen ilan: otomatik kart yok"]
    hidden = vv.hidden_reason(evaluation)
    if hidden:
        return [f"listede gösterilmiyor ({hidden}): kart yok"]
    if vv.is_pending(evaluation):
        return [f"{vv.PENDING_LABEL}: ilan detayı okunmadan kart yok"]
    if category in (Category.ALINIR, Category.RISKLI_UCUZ):
        return []
    if category not in FIRSAT_CATEGORIES:
        return [f"{CATEGORY_NAMES_TR[category]}: otomatik kart yok"]
    favourite = vv.favourite_of(evaluation)
    olur = vv.olur_of(evaluation)
    if favourite is not None and olur is not None and olur.band == "yuksek":
        return []
    firsat = settings.telegram.firsat
    issues: list[str] = []
    tier = _tier_of(evaluation)
    if tier not in firsat.tiers:
        issues.append(f"model önceliği {tier.value} (kart yalnız {', '.join(t.value for t in firsat.tiers)})")
    r = evaluation.scores.r
    if r is None:
        issues.append("piyasa değeri bilinmiyor")
    elif r > firsat.max_r + _EPS:
        issues.append(f"{r_phrase(r)} (en az %{format_number(firsat.min_discount_pct)} altı gerekir)")
    if firsat.min_confidence is not Confidence.LOW:
        confidence = evaluation.scores.price_confidence or (
            evaluation.fair_value.confidence if evaluation.fair_value is not None else None)
        if confidence is None or confidence.rank < firsat.min_confidence.rank:
            shown = confidence.label_tr if confidence is not None else "yok"
            issues.append(f"fiyat güveni {shown} (en az {firsat.min_confidence.label_tr})")
    if firsat.min_budget_p > _EPS:
        p = _budget_probability(evaluation)
        if p is None:
            issues.append("bütçeye girme olasılığı bilinmiyor")
        elif p < firsat.min_budget_p - _EPS:
            issues.append(f"bütçeye girme olasılığı {format_pct(p)} (en az {format_pct(firsat.min_budget_p)})")
    if issues and favourite is not None:
        issues.append(f"favori ama olur ihtimali {olur.text if olur is not None else 'bilinmiyor'} "
                      "(favoriye 🟢 gerekir)")
    return issues


def u24_card_issues(evaluation: Evaluation) -> list[str]:
    """Why a U24 verdict of a listing the user did not send gets no automatic Telegram card (empty =
    it gets one). U24 (decisions.md, 2026-11-30 evening): one card per listing, only for an AI ✅ ALINIR
    (loud) and an AI 📞 ARA that the AI marks strong or that is a favourite (silent); while the AI
    cannot run, only a rule-clear ✅ (loud). Never for '🤖 AI değerlendiriyor', '🔍 İnceleme' (U25),
    ⏳ İnceleniyor, ❌, ⚠️, 🚨 or a hidden/filtered listing."""
    category = evaluation.category
    if category is None:
        return ["elenen ilan: otomatik kart yok"]
    hidden = vv.hidden_reason(evaluation)
    if hidden:
        return [f"listede gösterilmiyor ({hidden}): kart yok"]
    if vv.is_pending(evaluation):
        return [f"{vv.PENDING_LABEL}: ilan detayı okunmadan kart yok"]
    if vv.is_inceleme(evaluation):
        return [f"{vv.INCELEME_LABEL}: kararı kullanıcı verir, kart yok"]
    if vv.is_ai_outage(evaluation) and category is Category.ALINIR:
        return []
    if vv.is_ai_pending(evaluation):
        return ["🤖 AI kararı bekleniyor: kart yapay zekâ karar verince"]
    if vv.ai_decision(evaluation) is None:
        return [f"{CATEGORY_NAMES_TR[category]}: otomatik kart yok (kesin kural)"]
    if category is Category.ALINIR:
        return []
    if category is Category.ARA and (vv.ai_strong(evaluation) or vv.favourite_of(evaluation) is not None):
        return []
    if category is Category.ARA:
        return ["📞 ARA: yapay zekâ güçlü aday demedi ve favori değil"]
    return [f"{CATEGORY_NAMES_TR[category]}: otomatik kart yok"]


def automatic_card(evaluation: Evaluation, settings: Settings) -> Delivery | None:
    """Minimal-mode card of a verdict of a listing the user did not send. U24 verdicts
    (``scores.extra['authority']``): AI ✅ ALINIR (and a rule-clear ✅ during an AI outage) loud, a
    strong or favourite AI 📞 ARA silent, nothing else (:func:`u24_card_issues`). Verdicts made before
    U24: ⭐ FIRSAT / ✅ ALINIR loud, ⚠️ RİSKLİ AMA UCUZ silent, 📞 ARA silent without
    :func:`firsat_issues`; nothing for ⏳ İnceleniyor, a hidden listing (U15), ❌, 🚨 or a filtered one."""
    if evaluation.scores.extra.get("authority") is not None:
        if u24_card_issues(evaluation):
            return None
        return Delivery.LOUD if evaluation.category is Category.ALINIR else Delivery.SILENT
    if firsat_issues(evaluation, settings):
        return None
    if evaluation.category is Category.ALINIR:
        return Delivery.LOUD
    return Delivery.SILENT


def card_issues(evaluation: Evaluation, settings: Settings) -> list[str]:
    """Why no automatic card (the pipeline's ``scores.extra['card_skip']``): U24 or the older policy."""
    if evaluation.scores.extra.get("authority") is not None:
        return u24_card_issues(evaluation)
    return firsat_issues(evaluation, settings)


def card_rank(category: Category | str | None, *, firsat: bool = False) -> int:
    """Order of the cards for the upgrade rule: 📞 / ⚠️ 1, ✅ 2, ⭐ 3, anything else 0."""
    try:
        value = Category(category) if category is not None else None
    except ValueError:
        return 0
    if value is Category.ALINIR:
        return 3 if firsat else 2
    if value in (Category.ARA, Category.RISKLI_UCUZ):
        return 1
    return 0


def upgrade_due(last: queries.CardRecord | None, category: Category | None, *, firsat: bool = False) -> bool:
    """A second automatic card on an upgrade (📞 -> ✅/⭐, ✅ -> ⭐) of a listing that already got one."""
    if last is None or category is None:
        return False
    return card_rank(category, firsat=firsat) > card_rank(last.category, firsat=last.firsat)


def repeat_card_due(last_price: int | None, price: int | None, *, drop_pct: float = REPEAT_CARD_DROP_PCT) -> bool:
    """Whether a listing that already got an automatic card may get another one (U14): its cash
    price is known and at least ``drop_pct`` % below the price on its last card."""
    if last_price is None or price is None or last_price <= 0:
        return False
    return price * 100 <= last_price * (100 - drop_pct) + _EPS


async def enqueue_verdict(
    db: Database,
    verdict: Verdict,
    *,
    chat_id: str | None,
    settings: Settings,
    photo: Path | None = None,
    listing: Listing | None = None,
    evaluation: Evaluation | None = None,
    facts: FactSheet | None = None,
    show_all: bool = False,
    focus: bool = False,
) -> tuple[int, bool]:
    """Queue the simple card of a verdict (U13; dedupe on listing, category, price and stage).

    ``show_all`` (decisions.md U33): the announcement of a new listing of a show-all source (Intercity
    Toyota): a loud card whatever the verdict - ❌ too, with its reason line - outside the minimal-mode
    one-card rule and the daily loud budget (quiet hours and the silent mode still mute it).
    ``focus`` (U34, with ``show_all``): the announcement of a new focus listing (Corolla Hybrid): the
    same card, ringing inside the quiet hours too (:data:`FOCUS_PAYLOAD_KEY`).

    ``listing``/``facts`` default to the stored listing and its merged facts; ``evaluation``
    (optional) gives the scam signals of a 🚨 card and whether the listing is row-level. ``photo``
    (an absolute path) wins; without one a quick card takes the listing's stored photo
    (:func:`queries.card_photo_refs`, resolved by the bot). Returns ``(item id, created)``, or
    ``(0, False)`` when no card is due: a ❌ ALINMAZ of a listing the user did not send (D17), or in
    minimal mode (U14) a new card of such a listing that already got one, unless it is an upgrade
    (:func:`upgrade_due`: 📞 -> ✅/⭐) or its cash price fell at least :data:`REPEAT_CARD_DROP_PCT` %
    since (:func:`repeat_card_due`). Which verdicts deserve a card at all is the caller's decision
    (pipeline: :func:`automatic_card`). A ⭐ FIRSAT card (``evaluation``) has its own dedupe key, so
    an ✅ card of the same price does not swallow it.
    """
    listing_id = verdict.listing_id
    if listing is None and listing_id is not None:
        listing = await repo.get_listing(db, listing_id)
    user_sent = bool(listing is not None and listing.extra.get("user_sent"))
    if evaluation is not None and evaluation.category is not verdict.category:
        evaluation = None  # built from another evaluation: no FIRSAT / offer / favourite from it
    firsat = vv.is_firsat(evaluation)
    follow_up = False
    if verdict.category is Category.ALINMAZ and not user_sent and not show_all:
        earlier = None
        if ALINMAZ_FOLLOW_UP and listing_id is not None:
            earlier = await queries.last_message_id(db, listing_id, chat_id=chat_id)
        if earlier is None:
            return 0, False
        follow_up = True
    key = dedupe_key(listing_id or 0, verdict.category, verdict.price_cash, verdict.stage)
    if firsat:
        key += ":firsat"
    if settings.telegram.minimal and not user_sent and not show_all and listing_id is not None:
        existing = await repo.outbox_get(db, key)
        if existing is None:  # the same card again is the plain dedupe below
            last = await queries.last_verdict_card(db, listing_id)
            if (last is not None and not repeat_card_due(last.price_cash, verdict.price_cash)
                    and not upgrade_due(last, verdict.category, firsat=firsat)):
                log.info("listing %s: no second Telegram card (last card %s %s TL, now %s %s TL)", listing_id,
                         last.category, last.price_cash, verdict.category.value, verdict.price_cash)
                return 0, False
    if facts is None and listing_id is not None:
        facts = await queries.fact_sheet(db, listing_id)
    if evaluation is None and verdict.category is Category.DOLANDIRICILIK and listing_id is not None:
        evaluation = await repo.latest_evaluation(db, listing_id)  # the 🚨 warning names the signal
    signals = evaluation.scores.extra.get("scam_signals") if evaluation is not None else None
    # 2026-12-01: the AI card of a listing the user sent by link is the one answer to that link
    # (kelepir.app.istek waits for it instead of sending a rules card first).
    request = None
    if verdict.stage is Stage.DEEP and listing_id is not None:
        from kelepir.notify import istek  # local: istek imports from this package

        request = await istek.take_pending_card(db, listing_id)
    extra_len = 160 if request is not None else 0
    card = listing_card(
        verdict,
        listing=listing,
        facts=facts,
        scam_signals=signals if isinstance(signals, list) else (),
        max_len=min(settings.telegram.caption_max, TELEGRAM_CAPTION_LIMIT) - extra_len,
        row_level=evaluation.scores.row_level if evaluation is not None else None,
        evaluation=evaluation,
        reason_line=show_all,
    )
    if request is not None:
        card = "\n".join([istek.REPLY_HEADER_HTML, card, *([istek.FOLLOW_LINE_HTML] if request.follow else [])])
    photo_refs: list[str] = []
    if photo is None and listing_id is not None and not follow_up and (
            verdict.stage is Stage.QUICK or await queries.last_verdict_card(db, listing_id) is None):
        # U24: the first automatic card usually comes with the AI's (deep) decision: it carries the photo too
        photo_refs = await queries.card_photo_refs(db, listing_id, screenshots=user_sent)
    payload: dict[str, Any] = {
        "category": verdict.category.value,
        "stage": verdict.stage.value,
        "delivery": Delivery.LOUD.value if show_all else card_delivery(verdict).value,
        "headline": verdict.headline,  # grouped/bundled lists, digests and logs
        "card": card,
        "caption": card,
        "texts": [card],
        "photo": str(photo) if photo is not None else None,
        "photo_refs": photo_refs,
        "buttons": listing_id is not None,
        "url": card_url(listing, verdict),  # the '🔗 İlana git' button
        "price_cash": verdict.price_cash,  # the U14 repeat rule compares with the last card's price
        "firsat": firsat,  # the upgrade rule (✅ -> ⭐)
        "user_sent": user_sent,
        "reply": follow_up,
    }
    if show_all:
        payload["show_all"] = True  # U33: rings outside the daily loud budget
        if focus:
            payload[FOCUS_PAYLOAD_KEY] = True  # U34: ... and inside the quiet hours
    if request is not None:
        payload["reply_to_message_id"] = request.message_id
        if request.chat_id:
            chat_id = request.chat_id
    return await repo.outbox_add(
        db,
        dedupe_key=key,
        kind=VERDICT_KIND,
        payload=payload,
        chat_id=chat_id,
        listing_id=listing_id,
    )


async def record_sent(
    db: Database,
    *,
    key: str,
    listing_id: int,
    chat_id: str | None,
    message_ids: Sequence[int],
    kind: str = DETAIL_KIND,
) -> None:
    """Store messages the bot sent outside the queue (the '📋 Detay' answer) as a delivered item:
    a reply to one of them then becomes a note for ``listing_id``."""
    ids = [int(i) for i in message_ids]
    if not ids:
        return
    async with _flush_lock(db):  # a flush must never pick the row up while it is still pending
        item_id, created = await repo.outbox_add(db, dedupe_key=key, kind=kind, payload={}, chat_id=chat_id,
                                                 listing_id=listing_id)
        if created:
            await repo.outbox_mark_sent(db, item_id, ids)


async def enqueue_text(
    db: Database,
    text: str,
    *,
    kind: str = TEXT_KIND,
    chat_id: str | None = None,
    key: str | None = None,
    silent: bool = True,
    listing_id: int | None = None,
    settings: Settings | None = None,
) -> tuple[int, bool]:
    """Queue an HTML text (digest, bundle, alert); split to the Telegram limit; deduped by key."""
    max_len = settings.telegram.text_max if settings is not None else 4096
    payload = {"texts": split_html_lines(text, max_len=max_len), "silent": silent}
    return await repo.outbox_add(
        db,
        dedupe_key=key or f"{kind}:{short_hash(text)}",
        kind=kind,
        payload=payload,
        chat_id=chat_id,
        listing_id=listing_id,
    )


# --------------------------------------------------------------------------- flush helpers


def _is_bundle(item: OutboxItem) -> bool:
    return item.kind == VERDICT_KIND and item.payload.get("delivery") == Delivery.BUNDLE.value


def _is_alinmaz_silent(item: OutboxItem) -> bool:
    """A ❌ ALINMAZ item that may be held for a grouped message (cards of user-sent listings and
    follow-up replies always go out on their own)."""
    return (
        item.kind == VERDICT_KIND
        and item.payload.get("category") == Category.ALINMAZ.value
        and item.payload.get("delivery") != Delivery.LOUD.value
        and not item.payload.get("user_sent")
        and not item.payload.get("reply")
    )


def _expired(item: OutboxItem, at: datetime) -> bool:
    return item.created_at < at - timedelta(hours=EXPIRY_HOURS)


class _LoudBudget:
    """Daily loud-notification budget kept in app_state (``{"day": ..., "used": n}``)."""

    def __init__(self, day: str, used: int, limit: int) -> None:
        self.day = day
        self.used = used
        self.limit = limit

    @classmethod
    async def load(cls, db: Database, at: datetime, settings: Settings) -> _LoudBudget:
        state = await repo.get_state(db, STATE_LOUD_BUDGET) or {}
        day = at.date().isoformat()
        used = int(state.get("used", 0)) if isinstance(state, dict) and state.get("day") == day else 0
        return cls(day, used, settings.notifications.loud_budget)

    @property
    def available(self) -> bool:
        return self.used < self.limit

    async def save(self, db: Database) -> None:
        await repo.set_state(db, STATE_LOUD_BUDGET, {"day": self.day, "used": self.used})


async def loud_used_today(db: Database, *, at: datetime | None = None) -> int:
    """Loud notifications already sent today (for the panel / digests)."""
    state = await repo.get_state(db, STATE_LOUD_BUDGET) or {}
    day = (at or now()).date().isoformat()
    return int(state.get("used", 0)) if isinstance(state, dict) and state.get("day") == day else 0


async def _recent_alinmaz(db: Database, at: datetime) -> list[datetime]:
    raw = await repo.get_state(db, STATE_ALINMAZ_RECENT) or []
    out = []
    for value in raw if isinstance(raw, list) else []:
        try:
            ts = from_db(value)
        except (TypeError, ValueError):
            continue
        if ts is not None and ts > at - GROUP_WINDOW:
            out.append(ts)
    return out


async def _held_alinmaz(db: Database) -> tuple[datetime | None, set[int]]:
    """Items already held for the next grouped message (never sent individually later)."""
    raw = await repo.get_state(db, STATE_ALINMAZ_HELD) or {}
    if not isinstance(raw, dict):
        return None, set()
    try:
        since = from_db(raw.get("since")) if raw.get("since") else None
    except (TypeError, ValueError):
        since = None
    return since, {int(i) for i in raw.get("ids", []) if isinstance(i, int)}


def _wants_sound(item: OutboxItem, *, quiet: bool, silent_mode: bool, budget: _LoudBudget) -> bool:
    """Sound decision (D5): silent mode mutes all; during quiet hours only ✅ ALINIR (and the 07:45
    morning digest, the message meant to start the day) ring; texts follow their own flag. U34: a focus
    listing's message (:data:`FOCUS_PAYLOAD_KEY`) rings inside the quiet hours too."""
    if silent_mode:
        return False
    if item.payload.get(FOCUS_PAYLOAD_KEY):
        if item.kind != VERDICT_KIND:
            return not bool(item.payload.get("silent", True))
        return item.payload.get("delivery") == Delivery.LOUD.value
    if item.kind != VERDICT_KIND:
        if quiet and not item.dedupe_key.startswith(LOUD_IN_QUIET_PREFIXES):
            return False  # e.g. a 03:00 operational alert arrives without sound
        return not bool(item.payload.get("silent", True))
    if item.payload.get("delivery") != Delivery.LOUD.value:
        return False
    if item.payload.get("category") == Category.ALINIR.value:
        return True
    if item.payload.get("show_all"):
        return not quiet  # U33: every new show-all listing rings (not counted in the loud budget)
    return not quiet and budget.available


def _group_text(items: Sequence[OutboxItem]) -> str:
    lines = [f"❌ <b>{len(items)} ilan ALINMAZ</b> (toplu bildirim)"]
    lines.extend(f"• {escape_html(str(i.payload.get('headline') or 'ilan'))}" for i in items)
    return "\n".join(lines)


async def _deliver(
    db: Database,
    sender: Sender,
    item: OutboxItem,
    *,
    silent: bool,
) -> tuple[bool, bool]:
    """Send one item. Returns ``(sent, channel_ok)``."""
    payload = dict(item.payload)
    payload["silent"] = silent
    replies = payload.get("stage") == Stage.DEEP.value or bool(payload.get("reply"))
    if item.kind == VERDICT_KIND and item.listing_id is not None and replies:
        reply_to = await queries.last_message_id(db, item.listing_id, chat_id=item.chat_id)
        if reply_to is not None:
            payload["reply_to_message_id"] = reply_to
    deliverable = item.model_copy(update={"payload": payload})
    try:
        ids = await sender.send(deliverable)
    except DeliveryError as exc:
        await repo.outbox_mark_failed(db, item.id, str(exc)[:500], final=exc.permanent)
        if not exc.permanent:
            log.warning("outbox: channel unavailable (%s); will retry", exc)
        return False, exc.permanent
    except Exception:  # unexpected sender bug: retry a few times, then give up
        final = item.attempts + 1 >= MAX_ATTEMPTS
        await repo.outbox_mark_failed(db, item.id, UNEXPECTED_DELIVERY_TR, final=final)  # Durum shows it
        log.exception("outbox: delivery of item %s failed", item.id)
        return False, True
    await repo.outbox_mark_sent(db, item.id, [int(i) for i in ids])
    return True, True


_FLUSH_LOCKS: weakref.WeakKeyDictionary[Database, asyncio.Lock] = weakref.WeakKeyDictionary()


def _flush_lock(db: Database) -> asyncio.Lock:
    lock = _FLUSH_LOCKS.get(db)
    if lock is None:
        lock = _FLUSH_LOCKS[db] = asyncio.Lock()
    return lock


async def flush(
    db: Database,
    sender: Sender,
    *,
    settings: Settings,
    limit: int = 20,
    at: datetime | None = None,
) -> int:
    """Deliver due pending items (respecting quiet hours and the loud budget); returns count.

    Calls are serialized per database (the bot after an intake, the scheduler every 30 s and the
    pipeline may flush at the same moment; a pending item must never be sent twice).
    """
    async with _flush_lock(db):
        return await _flush(db, sender, settings=settings, limit=limit, at=at)


async def _flush(
    db: Database,
    sender: Sender,
    *,
    settings: Settings,
    limit: int,
    at: datetime | None,
) -> int:
    at = at or now()
    quiet = settings.notifications.quiet_hours.contains(at.time())
    silent_mode = await actions.silent_until(db, at=at) is not None
    budget = await _LoudBudget.load(db, at, settings)
    recent = await _recent_alinmaz(db, at)
    held_since, held_ids = await _held_alinmaz(db)
    group_limit = settings.notifications.alinmaz_group_per_hour
    held: list[OutboxItem] = []
    visited: set[int] = set()
    sent = 0
    channel_ok = True

    for item in await repo.outbox_pending(db, limit=max(limit * 5, 100)):
        if sent >= limit:
            break
        visited.add(item.id)
        if item.kind == DETAIL_KIND:  # a record of messages already sent (record_sent), never a delivery
            await repo.outbox_mark_sent(db, item.id, item.message_ids)
            continue
        if _expired(item, at):
            await repo.outbox_mark_failed(db, item.id, "süresi doldu (gönderilmedi)", final=True)
            continue
        if _is_bundle(item):
            continue
        if _is_alinmaz_silent(item) and (item.id in held_ids or len(recent) >= group_limit):
            held.append(item)
            held_since = held_since or at
            continue
        loud = _wants_sound(item, quiet=quiet, silent_mode=silent_mode, budget=budget)
        ok, channel_ok = await _deliver(db, sender, item, silent=not loud)
        if not channel_ok:
            break
        if ok:
            sent += 1
            if loud and item.kind == VERDICT_KIND and not item.payload.get("show_all"):
                budget.used += 1
            if _is_alinmaz_silent(item):
                recent.append(at)

    due = held_since is not None and (at - held_since >= GROUP_WINDOW or len(held) >= GROUP_MAX_ITEMS)
    if channel_ok and held and due:
        key = f"group:alinmaz:{','.join(str(i.id) for i in held)}"
        await enqueue_text(
            db, _group_text(held), kind=GROUP_KIND, chat_id=held[0].chat_id, key=key, silent=True, settings=settings
        )
        for member in held:
            await repo.outbox_mark_sent(db, member.id, [])
        held = []
        group = await repo.outbox_get(db, key)
        if group is not None and group.state.value == "pending":
            ok, _ = await _deliver(db, sender, group, silent=True)
            if ok:
                sent += 1
                recent.append(at)

    await budget.save(db)
    await repo.set_state(db, STATE_ALINMAZ_RECENT, [to_db(t) for t in recent])
    keep_ids = sorted({i.id for i in held} | (held_ids - visited))  # unvisited held items stay held
    if keep_ids:
        await repo.set_state(db, STATE_ALINMAZ_HELD, {"since": to_db(held_since or at), "ids": keep_ids})
    else:
        await repo.delete_state(db, STATE_ALINMAZ_HELD)
    return sent
