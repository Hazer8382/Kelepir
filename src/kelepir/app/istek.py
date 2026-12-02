"""User link requests to the Gözcü: the pipeline side (decisions.md U29). Owner: APP.

:mod:`kelepir.notify.istek` stores the requests and writes ``istekler.json``; this module

- matches an incoming ``Gözcü detay: evet`` capture to a request (header ``Kelepir isteği: <token>``,
  else an open request of the same site + listing number: :func:`match_capture`);
- after the pipeline evaluated it (the user asked about this car: ``user_sent``, AI in lane U within
  ``claude.caps.user_hourly``) marks the listing ⭐ Takip and replies to the user's original Telegram
  message with the verdict card - also when a hard rule hides the car (❌ ALINMAZ + the reason; the
  normal lists still never show it) - or, on a follow-up visit, compares with the last read and tells
  the user only about a price change or a verdict change (the AI runs again only for a price move of
  at least ``gozcu.request_reai_price_pct`` % or changed damage data): :func:`after_detail`;
- handles ``request_results`` of a status file (gone / failed / no_tab): :func:`apply_results`;
- runs the periodic part (follow-up tokens every ``gozcu.request_followup_h`` hours, one
  'Gözcü henüz açmadı' note after ``gozcu.request_open_note_min`` minutes, rewrite the file):
  :func:`periodic`.

Nothing here requests sahibinden/arabam: the Gözcü (the user's own Chrome) opens the pages.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

from kelepir.ai.queue import COUNTED_KINDS
from kelepir.app.runtime import chat_id as default_chat_id
from kelepir.app.runtime import flush_outbox, telegram_enabled
from kelepir.core.context import AppContext
from kelepir.core.enums import Category, JobLane, ListingSource
from kelepir.core.models import Evaluation, Listing, RawListing
from kelepir.core.timeutil import now, to_db, to_tr
from kelepir.db import repo
from kelepir.ingest.capture import CapturePage
from kelepir.ingest.gozcu import GozcuStatus
from kelepir.notify import istek, queries, takip
from kelepir.notify import verdicts as vv
from kelepir.notify.templates import (
    TELEGRAM_CAPTION_LIMIT,
    build_verdict,
    card_title,
    card_url,
    listing_card,
    tg_len,
)

log = logging.getLogger(__name__)

TRACK_NOTE = "Gözcü isteği"
AI_SKIPPED_TR = "🤖 Kesin kurala takıldığı için yapay zekâya sorulmadı."
AI_RUNNING_TR = "🤖 Yapay zekâ değerlendiriyor; kararı buraya yanıt olarak gelecek."
AI_CAP_TR = "🤖 Yapay zekânın saatlik sınırı ({cap}) dolu; kararı sırası gelince buraya gelecek."
CARD_MAX = 760  # the card inside the reply; the whole reply should still fit a photo caption
# An unanswered follow-up token is re-issued after max(3 h, 3 x the follow-up interval).
STALE_FOLLOWUP_MIN_H = 3
STALE_FOLLOWUP_FACTOR = 3


@dataclass
class Match:
    """A detail capture that answers a request; ``first``: the answer to the user's link (not a
    follow-up visit)."""

    request: istek.GozcuRequest
    token_matched: bool
    first: bool


async def refresh_file(ctx: AppContext, *, at: datetime | None = None) -> None:
    """Rewrite ``istekler.json`` (never raises: the next run writes it again)."""
    try:
        await istek.write_request_file(ctx.db, ctx.config.paths.watch_dir, at=at)
    except Exception:  # noqa: BLE001
        log.warning("Gözcü request file could not be written", exc_info=True)


async def match_capture(
    db: Any,
    page: CapturePage,
    rl: RawListing,
    *,
    site: str | None,
    identity: tuple[ListingSource, str] | None = None,
    existing: Listing | None = None,
) -> Match | None:
    """The request a Gözcü detail capture answers: by its ``Kelepir isteği`` token, else an open
    (waiting or followed) request of the same site + listing number / the same stored listing."""
    token = page.request_token
    parsed = istek.parse_token(token)
    if parsed is not None:
        request = await istek.get_request(db, parsed[0])
        if request is not None:
            return Match(request, token == request.last_sent_token,
                         first=request.kind_state == istek.KIND_FIRST or request.listing_id is None)
    if site not in ("sahibinden", "arabam"):
        return None
    numbers: list[str] = []
    for value in (page.listing_no, rl.source_listing_id if rl.source.value == site else None,
                  identity[1] if identity is not None and identity[0].value == site else None,
                  existing.source_listing_id if existing is not None and existing.source.value == site else None):
        if value and value not in numbers:
            numbers.append(value)
    candidates: list[istek.GozcuRequest] = []
    for number in numbers:
        found = await istek.find_existing(db, site, number, "")
        if found is not None:
            candidates.append(found)
    if existing is not None and existing.id is not None:
        candidates.extend(await istek.requests_for_listing(db, existing.id))
    for request in candidates:
        if request.waiting or request.follow:
            first = (request.waiting and request.kind_state == istek.KIND_FIRST) or request.listing_id is None
            return Match(request, False, first=first)
    return None


async def snapshot_for(db: Any, listing_id: int | None) -> dict[str, Any]:
    """Price / verdict / damage of a stored listing (the state before a follow-up read)."""
    if listing_id is None:
        return {}
    listing = await repo.get_listing(db, listing_id)
    if listing is None:
        return {}
    evaluation = await repo.latest_evaluation(db, listing_id)
    return istek.snapshot_of(listing, evaluation, await queries.fact_sheet(db, listing_id))


async def ai_line(ctx: AppContext, evaluation: Evaluation, job_id: int | None, *, at: datetime | None = None) -> str | None:
    """The AI part of the reply: not asked (hidden car), running, or waiting for the hourly cap."""
    if evaluation.category is None or vv.is_hidden(evaluation):
        return AI_SKIPPED_TR
    if job_id is None:
        return None  # the rules' final verdict or an AI decision in force: the card says it
    cap = int(ctx.config.settings.claude.caps.user_hourly)
    recent = await repo.count_jobs(ctx.db, lane=JobLane.U, kinds=COUNTED_KINDS,
                                   started_since=(at or now()) - timedelta(hours=1))
    return AI_CAP_TR.format(cap=cap) if recent >= cap else AI_RUNNING_TR


def _chat(ctx: AppContext, request: istek.GozcuRequest) -> str | None:
    return request.chat_id or default_chat_id(ctx)


async def send_card(ctx: AppContext, request: istek.GozcuRequest, listing: Listing, evaluation: Evaluation,
                    html: str, *, key: str) -> bool:
    """Queue the verdict reply (a verdict card with '🔗 İlana git' / '📋 Detay', the car's photo when
    the text fits a caption) as a reply to the user's message; a later AI card threads under it."""
    if not telegram_enabled(ctx) or listing.id is None:
        return False
    refs: list[str] = []
    if tg_len(html) <= TELEGRAM_CAPTION_LIMIT:
        refs = await queries.card_photo_refs(ctx.db, listing.id, screenshots=True)
    category = evaluation.category if evaluation.category is not None and not vv.is_hidden(evaluation) \
        else Category.ALINMAZ
    payload: dict[str, Any] = {
        "category": category.value, "stage": "quick", "delivery": "loud", "headline": card_title(listing),
        "card": html, "caption": html, "texts": [html], "photo": None, "photo_refs": refs, "buttons": True,
        "url": card_url(listing), "price_cash": listing.price.cash if listing.price is not None else None,
        "firsat": False, "user_sent": True, "reply": False, "reply_to_message_id": request.message_id,
    }
    _item, created = await repo.outbox_add(ctx.db, dedupe_key=key, kind="verdict", payload=payload,
                                           chat_id=_chat(ctx, request), listing_id=listing.id)
    if created:
        await flush_outbox(ctx)
    return created


async def send_note(ctx: AppContext, request: istek.GozcuRequest, html: str, *, key: str,
                    listing_id: int | None = None) -> bool:
    """Queue a short HTML note as a reply to the user's message (with sound outside quiet hours)."""
    if not telegram_enabled(ctx) or not html.strip():
        return False
    payload = {"texts": [html], "silent": False, "reply_to_message_id": request.message_id}
    _item, created = await repo.outbox_add(ctx.db, dedupe_key=key, kind="text", payload=payload,
                                           chat_id=_chat(ctx, request), listing_id=listing_id)
    if created:
        await flush_outbox(ctx)
    return created


def reply_card(listing: Listing, evaluation: Evaluation, facts: Any, settings: Any) -> str | None:
    """The listing card of a shown verdict (None for a filtered one)."""
    if evaluation.category is None:
        return None
    verdict = build_verdict(listing, evaluation, settings=settings)
    signals = evaluation.scores.extra.get("scam_signals")
    return listing_card(verdict, listing=listing, facts=facts, evaluation=evaluation, max_len=CARD_MAX,
                        row_level=evaluation.scores.row_level,
                        scam_signals=signals if isinstance(signals, list) else ())


async def after_detail(ctx: AppContext, match: Match, *, listing: Listing | None, evaluation: Evaluation | None,
                       job_id: int | None, before: dict[str, Any], pipeline: Any = None,
                       at: datetime | None = None) -> None:
    """Bookkeeping, ⭐ Takip and the Telegram answer after a matched detail capture was evaluated."""
    if listing is None or listing.id is None or evaluation is None:
        return
    at = to_tr(at or now())
    settings = ctx.config.settings
    request = match.request
    await repo.set_tracked(ctx.db, listing.id, True, note=TRACK_NOTE)
    facts = await queries.fact_sheet(ctx.db, listing.id)
    snapshot = istek.snapshot_of(listing, evaluation, facts)
    updates: dict[str, Any] = {"listing_id": listing.id, "status": "degerlendirildi", "last_result": "ok",
                               "last_result_at": at, "snapshot": snapshot}
    if not request.listing_no and listing.source_listing_id and listing.source.value == request.site:
        updates["listing_no"] = listing.source_listing_id
    if match.token_matched or request.waiting:
        updates["waiting"] = False
    if request.follow:
        updates["next_followup_at"] = at + timedelta(hours=settings.gozcu.request_followup_h)
    if match.first:
        line = await ai_line(ctx, evaluation, job_id, at=at)
        if line == AI_RUNNING_TR and telegram_enabled(ctx):
            # 2026-12-01: one message per link - the AI's card is the answer (notify.outbox); this card
            # goes out only if the AI does not answer in time (periodic).
            updates["snapshot"] = {**snapshot, istek.CARD_PENDING_KEY: {"rev": request.rev, "at": to_db(at)}}
            await istek.update_request(ctx.db, request.id, **updates)
        else:
            await istek.update_request(ctx.db, request.id, **updates)
            html = istek.verdict_reply_html(listing, evaluation, facts,
                                            card=reply_card(listing, evaluation, facts, settings),
                                            ai_line=line, follow=request.follow)
            await send_card(ctx, request, listing, evaluation, html, key=f"istek:{request.id}:{request.rev}:karar")
    else:
        await istek.update_request(ctx.db, request.id, **updates)
        change = istek.compare(before, snapshot)
        hidden = evaluation.category is None or vv.is_hidden(evaluation)
        if not hidden and pipeline is not None and istek.needs_ai_again(
                change, price_pct=settings.gozcu.request_reai_price_pct):
            try:
                await pipeline.request_user_ai(listing.id, category=evaluation.category)
            except Exception:  # noqa: BLE001 - the note still goes out
                log.warning("AI re-run for followed listing %s failed", listing.id, exc_info=True)
        # 2026-12-01: the news (price / verdict change) goes to Telegram AND the panel notices, once
        # per change (the takip watcher may have seen it first).
        try:
            await takip.check_listing(ctx, listing.id, at=at, baseline=before or None, request=request,
                                      telegram_key=f"istek:{request.id}:{request.rev}:degisim")
        except Exception:  # noqa: BLE001 - bookkeeping of the reply must still finish
            log.warning("followed listing %s: change could not be told", listing.id, exc_info=True)
    if match.first:
        try:  # the reply card told the state: the watcher starts from here
            await takip.check_listing(ctx, listing.id, at=at, notify=False)
        except Exception:  # noqa: BLE001
            log.warning("followed listing %s: state not recorded", listing.id, exc_info=True)
    try:  # a car the user follows: its AI is not left in the automatic lane
        await takip.promote_user_ai(ctx, listing.id)
    except Exception:  # noqa: BLE001
        log.warning("followed listing %s: AI could not be moved to the user lane", listing.id, exc_info=True)
    await refresh_file(ctx, at=at)


async def _mark_removed(ctx: AppContext, listing_id: int, at: datetime) -> None:
    listing = await repo.get_listing(ctx.db, listing_id)
    if listing is not None:
        await repo.upsert_listing(ctx.db, listing.model_copy(update={"extra": {**listing.extra,
                                                                                "removed_at": to_db(at)}}))


async def apply_results(ctx: AppContext, status: GozcuStatus, *, at: datetime | None = None) -> int:
    """``request_results`` of a status file; returns how many requests changed. A result counts
    only for the request's current token while it waits (a repeated status file changes nothing)."""
    at = to_tr(at or now())
    changed = 0
    followup = timedelta(hours=ctx.config.settings.gozcu.request_followup_h)
    for result in status.request_results:
        parsed = istek.parse_token(result.token)
        request = await istek.get_request(ctx.db, parsed[0]) if parsed is not None else None
        if request is None:
            continue
        # 2026-12-01: 'gone' counts for any earlier token of the request too (a follow-up token may
        # have been re-issued meanwhile: reissue_stale_followups); every other result only for the
        # current token while it waits (a repeated status file changes nothing).
        late_gone = result.result == "gone" and request.status != "kaldirildi" and parsed is not None \
            and parsed[1] <= request.rev
        if not late_gone and (result.token != request.last_sent_token or not request.waiting):
            continue
        when = result.at or at
        updates: dict[str, Any] = {"waiting": False, "last_result": result.result, "last_result_at": when}
        if not request.listing_no and result.landed_listing_id:
            updates["listing_no"] = result.landed_listing_id
        if result.result == "ok":
            if request.status == "sirada":
                updates["status"] = "acildi"
        elif result.result == "gone":
            updates.update(status="kaldirildi", follow=False, next_followup_at=None)
            key = f"istek:{request.id}:{request.rev}:gone"
            if request.listing_id is not None:
                # the listing leaves the lists (sold / removed); the user hears it in Telegram (a reply
                # to his link) and on every panel page until he marks it read
                await _mark_removed(ctx, request.listing_id, when)
                await istek.update_request(ctx.db, request.id, **updates)
                try:
                    await takip.check_listing(ctx, request.listing_id, at=when, baseline=request.snapshot or None,
                                              request=request, telegram_key=key)
                except Exception:  # noqa: BLE001
                    log.warning("removal of listing %s could not be told", request.listing_id, exc_info=True)
                changed += 1
                continue
            await send_note(ctx, request, istek.GONE_TEXT, key=key, listing_id=request.listing_id)
        else:  # failed / no_tab
            if request.listing_id is None:
                updates["status"] = "acilamadi"
            if request.follow:
                updates["next_followup_at"] = at + followup  # tried again later as a follow-up
            first = request.kind_state == istek.KIND_FIRST
            if first or request.last_result != result.result:  # follow-ups: once per streak
                text = istek.result_text(request, result.result)
                if text:
                    await send_note(ctx, request, text, key=f"istek:{request.id}:{request.rev}:{result.result}",
                                    listing_id=request.listing_id)
        await istek.update_request(ctx.db, request.id, **updates)
        changed += 1
    if changed:
        await refresh_file(ctx, at=at)
    return changed


async def periodic(ctx: AppContext, *, at: datetime | None = None) -> dict[str, int]:
    """Scheduler job: follow-up tokens, the one 'Gözcü henüz açmadı' note, rewrite the file."""
    at = to_tr(at or now())
    gozcu = ctx.config.settings.gozcu
    bumped = await istek.bump_due_followups(ctx.db, at=at)
    stale = timedelta(hours=max(STALE_FOLLOWUP_MIN_H, STALE_FOLLOWUP_FACTOR * gozcu.request_followup_h))
    bumped += await istek.reissue_stale_followups(ctx.db, older_than=stale, at=at)
    notes = 0
    for request in await istek.due_open_notes(ctx.db, minutes=gozcu.request_open_note_min, at=at):
        await send_note(ctx, request, istek.NOT_OPENED_TEXT, key=f"istek:{request.id}:{request.rev}:acmadi")
        await istek.update_request(ctx.db, request.id, open_note_at=at)
        notes += 1
    late = await send_late_cards(ctx, at=at)
    await refresh_file(ctx, at=at)
    return {"followups": len(bumped), "notes": notes, "late_cards": late}


AI_LATE_TR = "🤖 Yapay zekânın kararı gecikti; gelince ayrıca yazacağım."


async def send_late_cards(ctx: AppContext, *, at: datetime) -> int:
    """Answers that waited for the AI card longer than :data:`AI_WAIT_MIN` minutes go out as the
    rules' card (the AI card, when it comes, follows as a normal card)."""
    sent = 0
    for request in await istek.pending_card_requests(ctx.db):
        mark = istek.pending_card_of(request) or {}
        since = istek._dt(mark.get("at"))  # noqa: SLF001 - same feature, stored by after_detail
        if since is not None and at - to_tr(since) < timedelta(minutes=AI_WAIT_MIN):
            continue
        taken = await istek.take_pending_card(ctx.db, request.listing_id) if request.listing_id else None
        if taken is None:
            continue
        listing = await repo.get_listing(ctx.db, taken.listing_id) if taken.listing_id else None
        evaluation = await repo.latest_evaluation(ctx.db, taken.listing_id) if taken.listing_id else None
        if listing is None or evaluation is None:
            continue
        facts = await queries.fact_sheet(ctx.db, listing.id)
        html = istek.verdict_reply_html(listing, evaluation, facts,
                                        card=reply_card(listing, evaluation, facts, ctx.config.settings),
                                        ai_line=AI_LATE_TR, follow=taken.follow)
        rev = mark.get("rev", taken.rev)
        if await send_card(ctx, taken, listing, evaluation, html, key=f"istek:{taken.id}:{rev}:karar"):
            sent += 1
    return sent


AI_WAIT_MIN = 15
