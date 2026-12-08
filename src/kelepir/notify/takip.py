"""⭐ Takip: followed listings are watched for the user (2026-12-01). Owner: NOTIFY (used by app.istek, app.scheduler, ui.backend, the bot).

The user: "Takip ettiğim her ilanı saatte bir tara; takip ettiğim bir ilan satılmış, haber
vermedin." and "Alınır dediklerimi yapay zekâya sok." This module

- keeps every tracked sahibinden/arabam listing handed to the Gözcü (a U29 request with ``follow``
  on, re-opened every ``gozcu.request_followup_h`` hours by the user's own Chrome; the server never
  requests those sites): :func:`follow_listing` when the user tracks it (web or Telegram),
  :func:`unfollow_listing` when he stops, and :func:`sync_follows` (startup + periodic) for listings
  tracked without a request (the web '⭐ Takibe al' used to only insert a ``tracked`` row);
- watches every tracked listing (any source) for the news the user wants: sold / removed
  (``extra.removed_at`` or ``extra.sold``), a price change, a verdict change. Each event is told
  in Telegram (with sound outside the quiet hours) AND stored as a panel notice
  (:mod:`kelepir.notify.notice`): :func:`check_listing` / :func:`check_all`. The last seen state of
  each listing lives in ``app_state['takip_izleme']``; notice dedupe keys make every event one
  message even when the watcher and a Gözcü follow-up see it at the same time;
- puts the AI analysis of listings the user marked '✅ Alınır' or follows ahead of the automatic
  lane: a waiting lane-A ANALYZE job moves to lane U (within ``claude.caps.user_hourly``), a listing
  with a known detail page but no deep evaluation at all gets one in lane U
  (:func:`promote_user_ai`, :func:`catch_up_ai`). Hidden cars never reach the AI (U24).
"""

from __future__ import annotations

import asyncio
import logging
import weakref
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from kelepir.ai.queue import default_priority, wake_runners
from kelepir.core.context import AppContext
from kelepir.core.enums import JobKind, JobLane, Stage
from kelepir.core.hashing import short_hash
from kelepir.core.models import Evaluation, Listing
from kelepir.core.timeutil import now, to_tr
from kelepir.db import repo
from kelepir.db.connection import Database
from kelepir.notify import istek, notice
from kelepir.notify import verdicts as vv
from kelepir.notify.outbox import FOCUS_PAYLOAD_KEY
from kelepir.notify.outbox import flush as outbox_flush
from kelepir.notify.templates import card_title, card_url, escape_html, format_tl

log = logging.getLogger(__name__)

STATE_KEY = "takip_izleme"
CHECK_INTERVAL_MIN = 5  # scheduler job 'takip': follow sync, watcher, AI catch-up (all cheap)
_ACTIVE_JOB_STATES = ("pending", "parked", "running")
_LOCKS: weakref.WeakKeyDictionary[Any, asyncio.Lock] = weakref.WeakKeyDictionary()


BOT_KEY = "telegram_bot"  # ctx.extras key of the running bot (= kelepir.app.runtime.BOT_KEY)


def telegram_enabled(ctx: AppContext) -> bool:
    """Telegram switched on and token + chat id present (as kelepir.app.runtime.telegram_enabled)."""
    return bool(ctx.config.settings.telegram.enabled and ctx.config.secrets.telegram_configured)


def default_chat_id(ctx: AppContext) -> str | None:
    value = ctx.config.secrets.telegram.chat_id
    return str(value) if value is not None else None


async def flush_outbox(ctx: AppContext) -> int:
    """Deliver now when a bot runs in this process (else the outbox job does it)."""
    bot = ctx.extras.get(BOT_KEY)
    if bot is None or not getattr(bot, "running", False):
        return 0
    try:
        return await outbox_flush(ctx.db, bot, settings=ctx.config.settings)
    except Exception:  # noqa: BLE001 - a delivery problem must never break the caller
        log.exception("outbox flush failed")
        return 0


def _lock(db: Database) -> asyncio.Lock:
    lock = _LOCKS.get(db)
    if lock is None:
        lock = _LOCKS[db] = asyncio.Lock()
    return lock


# --------------------------------------------------------------------------- state of a listing


def gone_of(listing: Listing) -> bool:
    """No longer for sale: left the inventory / the Gözcü found the page gone, or a 'Satıldı' badge."""
    return bool(listing.extra.get("removed_at")) or listing.extra.get("sold") is True


def snapshot(listing: Listing, evaluation: Evaluation | None) -> dict[str, Any]:
    price = listing.price.cash if listing.price is not None else None
    removed = listing.extra.get("removed_at")
    return {"price": price, "verdict": istek.verdict_key(evaluation), "gone": gone_of(listing),
            "gone_at": str(removed) if removed else None}


def _price(value: Any) -> int | None:
    return int(value) if isinstance(value, int) and not isinstance(value, bool) else None


def _verdict(value: Any) -> str | None:
    """A verdict worth a message: not 'no evaluation yet' and not '⏳ İnceleniyor' (detail awaited)."""
    return value if isinstance(value, str) and value not in ("yok", vv.PENDING_LABEL) else None


@dataclass(frozen=True)
class Event:
    """One piece of news about a followed listing: ``text`` for the panel notice (plain)."""

    kind: str
    text: str
    key: str


TRACKED_SUBJECT = "Takipteki ilan"
# U33: what a show-all listing (Intercity Toyota) that the user does not follow is watched for.
SHOW_ALL_KINDS = frozenset({notice.KIND_REMOVED, notice.KIND_PRICE})


def show_all_subject(listing: Listing, *, focus_label: str | None = None) -> str:
    """'Intercity Toyota ilanı' (the subject of a show-all listing's news, U33); U34 a focus listing:
    'Corolla Hybrid ilanı (Sahibinden)' (``focus_label``)."""
    from kelepir.notify.queries import ORIGIN_LABELS_TR  # noqa: PLC0415 - heavy module, only here

    origin = ORIGIN_LABELS_TR.get(listing.source.value, listing.source.value)
    if focus_label:
        return f"{focus_label} ilanı ({origin})"
    return " ".join(p for p in (origin, listing.make) if p) + " ilanı"


def events_between(listing: Listing, old: dict[str, Any], new: dict[str, Any], *,
                   subject: str = TRACKED_SUBJECT) -> list[Event]:
    """What the user hears about between two states of a followed listing (pure); ``subject`` names
    the listing in the removal text ('Takipteki ilan', U33 'Intercity Toyota ilanı')."""
    assert listing.id is not None
    title = card_title(listing, max_len=60)
    was_gone = bool(old.get("gone", old.get("removed")))
    if new.get("gone"):
        if was_gone:
            return []
        return [Event(notice.KIND_REMOVED, f"{subject} satılmış / yayından kalkmış görünüyor: {title}",
                      f"takip:{listing.id}:kaldirildi:{new.get('gone_at') or 'satildi'}")]
    out: list[Event] = []
    old_price, new_price = _price(old.get("price")), _price(new.get("price"))
    if old_price is not None and new_price is not None and old_price != new_price:
        arrow = "📉 Fiyat düştü" if new_price < old_price else "📈 Fiyat arttı"
        pct = f"{(new_price - old_price) * 100.0 / old_price:+.1f}".replace(".", ",") if old_price else "?"
        out.append(Event(notice.KIND_PRICE, f"{arrow}: {title} · {format_tl(old_price)} → {format_tl(new_price)} "
                                            f"(%{pct})", f"takip:{listing.id}:fiyat:{old_price}>{new_price}"))
    old_verdict, new_verdict = _verdict(old.get("verdict")), _verdict(new.get("verdict"))
    if old_verdict and new_verdict and old_verdict != new_verdict:
        out.append(Event(notice.KIND_VERDICT, f"🔁 Karar değişti: {title} · {old_verdict} → {new_verdict}",
                         f"takip:{listing.id}:karar:{short_hash(old_verdict, '>', new_verdict, length=12)}"))
    return out


def telegram_html(listing: Listing, events: list[Event], old: dict[str, Any], new: dict[str, Any], *,
                  subject: str = TRACKED_SUBJECT) -> str:
    """The Telegram message of one check (HTML)."""
    title = escape_html(card_title(listing))
    if any(e.kind == notice.KIND_REMOVED for e in events):
        lines = [f"🚫 <b>{escape_html(subject)} satılmış / yayından kalkmış görünüyor</b>", f"⭐ {title}"]
        price = _price(old.get("price")) or _price(new.get("price"))
        if price is not None:
            lines.append(f"Son fiyatı: {escape_html(format_tl(price))}")
    else:
        change = istek.Change(
            old_price=_price(old.get("price")) if any(e.kind == notice.KIND_PRICE for e in events) else None,
            new_price=_price(new.get("price")) if any(e.kind == notice.KIND_PRICE for e in events) else None,
            old_verdict=_verdict(old.get("verdict")) if any(e.kind == notice.KIND_VERDICT for e in events) else None,
            new_verdict=_verdict(new.get("verdict")) if any(e.kind == notice.KIND_VERDICT for e in events) else None)
        text = istek.change_text(listing, change) or f"⭐ <b>Takip</b>: {title}"
        if subject != TRACKED_SUBJECT:  # U33: not a followed listing - name its source and make instead
            _head, _sep, rest = text.partition("\n")
            text = f"🚗 <b>{escape_html(subject)}</b>: {title}" + (f"\n{rest}" if rest else "")
        lines = [text]
    url = card_url(listing)
    if url:
        lines.append(f"🔗 {escape_html(url)}")
    return "\n".join(lines)


async def _send(ctx: AppContext, html: str, *, key: str, listing_id: int,
                request: istek.GozcuRequest | None, focus: bool = False) -> bool:
    """Queue the message (with sound; a reply to the user's link message when there is one).
    ``focus`` (U34): news of a focus listing also rings inside the quiet hours."""
    if not telegram_enabled(ctx):
        return False
    payload: dict[str, Any] = {"texts": [html], "silent": False}
    if focus:
        payload[FOCUS_PAYLOAD_KEY] = True
    chat = default_chat_id(ctx)
    if request is not None:
        payload["reply_to_message_id"] = request.message_id
        chat = request.chat_id or chat
    _item, created = await repo.outbox_add(ctx.db, dedupe_key=key, kind="text", payload=payload, chat_id=chat,
                                           listing_id=listing_id)
    if created:
        await flush_outbox(ctx)
    return created


async def _request_of(db: Database, listing_id: int) -> istek.GozcuRequest | None:
    requests = await istek.requests_for_listing(db, listing_id)
    return requests[0] if requests else None


async def check_listing(
    ctx: AppContext,
    listing_id: int,
    *,
    at: datetime | None = None,
    baseline: dict[str, Any] | None = None,
    request: istek.GozcuRequest | None = None,
    telegram_key: str | None = None,
    notify: bool = True,
    kinds: frozenset[str] | None = None,
    subject: str = TRACKED_SUBJECT,
    quiet_first: bool = False,
) -> list[Event]:
    """Compare a followed listing with its last seen state and tell the user what changed (panel
    notice + Telegram). ``baseline``: the state to compare with when the watcher has not seen the
    listing yet (a Gözcü request's last read); without one the first sight only records the state,
    except a listing already gone (the user was maybe never told). ``notify=False`` records only.
    U33 show-all listings: ``kinds`` limits the news (sold / price), ``subject`` names the listing,
    ``quiet_first`` records the first sight without any news (its arrival was announced already)."""
    at = to_tr(at or now())
    db = ctx.db
    async with _lock(db):
        listing = await repo.get_listing(db, listing_id)
        if listing is None or listing.id is None:
            return []
        evaluation = await repo.latest_evaluation(db, listing_id)
        new = snapshot(listing, evaluation)
        state = await repo.get_state(db, STATE_KEY) or {}
        if not isinstance(state, dict):
            state = {}
        old = state.get(str(listing_id))
        first_sight = not isinstance(old, dict)
        if first_sight:
            old = dict(baseline) if baseline else {"gone": False}
        events = events_between(listing, old, new, subject=subject) if notify else []
        if kinds is not None:
            events = [e for e in events if e.kind in kinds]
        if first_sight and quiet_first:
            events = []
        elif first_sight and not baseline:
            events = [e for e in events if e.kind == notice.KIND_REMOVED]
        if state.get(str(listing_id)) != new:
            state[str(listing_id)] = new
            await repo.set_state(db, STATE_KEY, state)
    if not events:
        return []
    created = False
    for event in events:
        _id, made = await notice.add_notice(db, kind=event.kind, text=event.text, listing_id=listing_id,
                                            key=event.key, at=at)
        created = created or made
    if not created:
        return []  # told already (the watcher and a Gözcü follow-up saw the same change)
    if request is None:
        request = await _request_of(db, listing_id)
    told_by_gozcu = first_sight and request is not None and request.status == "kaldirildi" \
        and request.last_result == "gone" and telegram_key is None
    if not told_by_gozcu:  # a removal the Gözcü reported before this feature already went to Telegram
        key = telegram_key or "takip:" + short_hash(*(e.key for e in events), length=20)
        await _send(ctx, telegram_html(listing, events, old, new, subject=subject), key=key, listing_id=listing_id,
                    request=request if request is not None and request.message_id is not None else None,
                    focus=vv.focused(listing) and ctx.config.settings.focus.notify_active)
    return events


async def show_all_ids(db: Database) -> list[int]:
    """U33: listings of a source whose every listing is shown (``listing.extra['show_all']``); U34: and
    the focus listings (``listing.extra['focus']``)."""
    rows = await db.fetchall(
        f"SELECT id FROM listing WHERE ({_true_sql(vv.SHOW_ALL_KEY)} OR {_true_sql(vv.FOCUS_KEY)}) "
        f"AND NOT {_true_sql(vv.OUT_OF_SCOPE_KEY)} ORDER BY id")
    return [int(r["id"]) for r in rows]


def _true_sql(key: str) -> str:
    return f"lower(COALESCE(json_extract(extra_json, '$.{key}'), '')) IN ('1', 'true', 'evet', 'yes')"


async def check_all(ctx: AppContext, *, at: datetime | None = None) -> int:
    """Watch every tracked listing, and (U33) every show-all listing for its sale and price changes;
    returns how many events were told."""
    told = 0
    tracked = await repo.list_tracked_ids(ctx.db)
    for listing_id in tracked:
        try:
            request = await _request_of(ctx.db, listing_id)
            baseline = request.snapshot if request is not None and request.snapshot else None
            told += len(await check_listing(ctx, listing_id, at=at, baseline=baseline, request=request))
        except Exception:  # noqa: BLE001 - one listing must not stop the others
            log.warning("followed listing %s could not be checked", listing_id, exc_info=True)
    followed = set(tracked)
    for listing_id in await show_all_ids(ctx.db):
        if listing_id in followed:
            continue  # a followed listing gets the full ⭐ Takip news above
        try:
            listing = await repo.get_listing(ctx.db, listing_id)
            if listing is None:
                continue
            label = ctx.config.settings.focus.label if vv.focused(listing) else None
            told += len(await check_listing(ctx, listing_id, at=at, kinds=SHOW_ALL_KINDS,
                                            subject=show_all_subject(listing, focus_label=label), quiet_first=True))
        except Exception:  # noqa: BLE001
            log.warning("show-all listing %s could not be checked", listing_id, exc_info=True)
    return told


async def forget(db: Database, listing_id: int) -> None:
    async with _lock(db):
        state = await repo.get_state(db, STATE_KEY) or {}
        if isinstance(state, dict) and str(listing_id) in state:
            state.pop(str(listing_id))
            await repo.set_state(db, STATE_KEY, state)


# --------------------------------------------------------------------------- the Gözcü follow


async def follow_listing(
    ctx: AppContext,
    listing_id: int,
    *,
    source: str = "panel",
    chat_id: str | None = None,
    message_id: int | None = None,
    at: datetime | None = None,
) -> istek.GozcuRequest | None:
    """'⭐ Takibe al': mark the listing ⭐ Takip and, for a sahibinden/arabam listing, hand it to the
    Gözcü (opened now, then every ``gozcu.request_followup_h`` hours). None when the Gözcü cannot
    open it (a corporate listing: the source crawls keep it fresh, the watcher tells the news)."""
    at = to_tr(at or now())
    db = ctx.db
    await repo.set_tracked(db, listing_id, True)
    listing = await repo.get_listing(db, listing_id)
    if listing is not None:
        await check_listing(ctx, listing_id, at=at, notify=False)  # the watcher's starting point
    info = istek.request_link(listing.url) if listing is not None and listing.url else None
    if info is None:
        return None
    request, _created = await istek.create_request(db, info, source=source, chat_id=chat_id, message_id=message_id,
                                                   at=at)
    await istek.update_request(db, request.id, listing_id=listing_id)
    await istek.write_request_file(db, ctx.config.paths.watch_dir, at=at)
    return await istek.get_request(db, request.id)


async def unfollow_listing(ctx: AppContext, listing_id: int, *, at: datetime | None = None) -> None:
    """Takipten çıkar: no ⭐ Takip, no more Gözcü visits, no more news."""
    db = ctx.db
    await repo.set_tracked(db, listing_id, False)
    for request in await istek.requests_for_listing(db, listing_id):
        if request.follow or request.waiting:
            await istek.stop_request(db, request.id)
    await forget(db, listing_id)
    await istek.write_request_file(db, ctx.config.paths.watch_dir, at=at)


async def sync_follows(ctx: AppContext, *, at: datetime | None = None) -> int:
    """Every tracked sahibinden/arabam listing that is still for sale has a followed Gözcü request:
    a missing one is created as a ``takip`` visit (the next Gözcü refresh opens it; no verdict
    reply), a stopped one is followed again, a followed one without a next visit gets one now.
    Returns how many requests changed."""
    at = to_tr(at or now())
    db = ctx.db
    changed = 0
    for listing_id in await repo.list_tracked_ids(db):
        listing = await repo.get_listing(db, listing_id)
        if listing is None or listing.id is None or not listing.url or gone_of(listing):
            continue
        info = istek.request_link(listing.url)
        if info is None or istek.SITES.get(info.source) is None:
            continue
        request = await _request_of(db, listing_id)
        if request is None:
            request = await istek.find_existing(db, istek.SITES[info.source], info.listing_id, info.url)
        if request is None:
            created, _new = await istek.create_request(db, info, source="panel", at=at)
            evaluation = await repo.latest_evaluation(db, listing_id)
            facts = None
            try:
                from kelepir.notify import queries  # noqa: PLC0415 - heavy module, only here

                facts = await queries.fact_sheet(db, listing_id)
            except Exception:  # noqa: BLE001 - the snapshot is a comparison aid only
                log.debug("fact sheet of %s unavailable", listing_id, exc_info=True)
            await istek.update_request(db, created.id, kind_state=istek.KIND_FOLLOWUP, listing_id=listing_id,
                                       snapshot=istek.snapshot_of(listing, evaluation, facts))
            changed += 1
        elif not request.follow or request.status == "kaldirildi":
            updates: dict[str, Any] = {"follow": True, "listing_id": listing_id}
            if request.status == "kaldirildi":
                updates["status"] = "sirada"
            if not request.waiting:
                updates["next_followup_at"] = at
            await istek.update_request(db, request.id, **updates)
            changed += 1
        elif not request.waiting and request.next_followup_at is None:
            await istek.update_request(db, request.id, next_followup_at=at, listing_id=listing_id)
            changed += 1
        elif request.listing_id is None:
            await istek.update_request(db, request.id, listing_id=listing_id)
    if changed:
        await istek.write_request_file(db, ctx.config.paths.watch_dir, at=at)
    return changed


# --------------------------------------------------------------------------- AI for the user's cars


async def promote_user_ai(ctx: AppContext, listing_id: int) -> str | None:
    """The user marked the listing ✅ Alınır or follows it: its AI analysis runs in the user lane.
    A waiting automatic (lane A) ANALYZE job moves to lane U; a listing whose detail page is known
    but that never got a deep evaluation gets a lane-U job (content-keyed: never a duplicate).
    Returns 'promoted' / 'queued', None when nothing was needed (or the car is hidden: U24)."""
    pipeline = ctx.pipeline
    enabled = getattr(pipeline, "ai_enabled", None)
    if pipeline is None or (callable(enabled) and not enabled()):
        return None
    db = ctx.db
    listing = await repo.get_listing(db, listing_id)
    evaluation = await repo.latest_evaluation(db, listing_id) if listing is not None else None
    if listing is None or evaluation is None or evaluation.category is None or vv.is_hidden(evaluation) \
            or evaluation.scores.extra.get("hard_rule_reject"):
        return None
    row = await db.fetchone(
        "SELECT id, lane, state FROM job WHERE listing_id = ? AND kind = ? AND state IN (?, ?, ?) "
        "ORDER BY id DESC LIMIT 1", (listing_id, JobKind.ANALYZE.value, *_ACTIVE_JOB_STATES))
    if row is not None:
        if row["lane"] == JobLane.A.value and row["state"] != "running":
            if await repo.promote_job(db, int(row["id"]), lane=JobLane.U, priority=default_priority(JobLane.U)):
                wake_runners(JobLane.U)
                log.info("listing %s: AI job %s moved to the user lane", listing_id, row["id"])
                return "promoted"
        return None
    if not listing.extra.get("detail_known"):
        return None  # a result row only: the AI waits for the listing page
    if await repo.latest_evaluation(db, listing_id, stage=Stage.DEEP) is not None:
        return None  # analysed already (a later price move / damage change re-asks it: U29, M4)
    request_ai = getattr(pipeline, "request_user_ai", None)
    if request_ai is None:
        return None
    job_id = await request_ai(listing_id, category=evaluation.category)
    return "queued" if job_id is not None else None


async def user_marked_ids(db: Database) -> list[int]:
    """Listings the user marked '✅ Alınır' (Benim kararım) or follows."""
    rows = await db.fetchall(
        "SELECT id FROM listing WHERE json_extract(extra_json, ?) = 'alinir' "
        "UNION SELECT listing_id FROM tracked ORDER BY 1 DESC", (f"$.{vv.USER_VERDICT_KEY}",))
    return [int(r["id"]) for r in rows]


async def catch_up_ai(ctx: AppContext) -> int:
    """Startup + periodic: the AI of the user's own cars is not left behind the automatic lane."""
    done = 0
    for listing_id in await user_marked_ids(ctx.db):
        try:
            if await promote_user_ai(ctx, listing_id):
                done += 1
        except Exception:  # noqa: BLE001
            log.warning("AI of listing %s could not be moved to the user lane", listing_id, exc_info=True)
    return done


async def periodic(ctx: AppContext, *, at: datetime | None = None) -> dict[str, int]:
    """Scheduler job 'takip' (also ~30 s after the start): follow sync, the watcher, AI catch-up."""
    at = to_tr(at or now())
    synced = await sync_follows(ctx, at=at)
    told = await check_all(ctx, at=at)
    ai = await catch_up_ai(ctx)
    return {"synced": synced, "told": told, "ai": ai}
