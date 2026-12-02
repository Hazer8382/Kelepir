"""⭐ Takip, 2026-12-01: every followed listing re-opened by the Gözcü every hour, the news (sold /
removed, price, verdict) told in Telegram AND on the panel, the AI of the user's own cars (✅ Alınır,
followed) in the user lane.

The server never requests sahibinden/arabam (``ForbiddenHttp`` in ``gctx``): it only writes the
request file; the Gözcü's captures / status files come back through the normal pipeline.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from datetime import timedelta
from typing import Any

from helpers_ui import make_ctx, seed_listing, telegram_secrets
from test_gozcu_istek import NO_A, _file, _request_detail, _status
from test_gozcu_pipeline import URL_A, Captures, caps, gctx  # noqa: F401 - fixtures

from kelepir.app import istek as istek_app
from kelepir.app import scheduler as sched
from kelepir.config.settings import ResolvedPaths, Settings
from kelepir.core.context import AppContext
from kelepir.core.enums import JobKind, JobLane, PriceStatus
from kelepir.core.models import PriceInfo
from kelepir.core.timeutil import now, to_db
from kelepir.db import repo
from kelepir.db.connection import Database
from kelepir.notify import istek, notice, takip
from kelepir.notify import verdicts as vv
from kelepir.ui.backend import PanelBackend


@dataclass
class AiPipeline:
    """The pipeline surface notify.takip uses (no claude binary anywhere)."""

    enabled: bool = True
    calls: list[int] = field(default_factory=list)

    def ai_enabled(self) -> bool:
        return self.enabled

    async def request_user_ai(self, listing_id: int, *, category: Any = None) -> int | None:
        self.calls.append(listing_id)
        return 555


def _ctx(db: Database, settings: Settings, paths: ResolvedPaths, *, pipeline: Any = None) -> AppContext:
    on = settings.model_copy(update={"telegram": settings.telegram.model_copy(update={"enabled": True})})
    return make_ctx(db, on, paths, pipeline=pipeline, secrets=telegram_secrets())


async def _texts(ctx: AppContext, prefix: str) -> list[dict[str, Any]]:
    rows = await ctx.db.fetchall("SELECT dedupe_key, payload_json FROM outbox WHERE dedupe_key LIKE ? ORDER BY id",
                                 (f"{prefix}%",))
    return [{"key": r["dedupe_key"], **json.loads(r["payload_json"])} for r in rows]


async def _set_extra(db: Database, listing_id: int, **values: Any) -> None:
    listing = await repo.get_listing(db, listing_id)
    assert listing is not None
    await repo.upsert_listing(db, listing.model_copy(update={"extra": {**listing.extra, **values}}))


async def _set_price(db: Database, listing_id: int, price: int) -> None:
    """A new price observation (a source crawl / a Gözcü row saw the listing again)."""
    info = PriceInfo(raw=f"{price} TL", status=PriceStatus.NAKIT, amount=price, cash=price)
    await repo.add_observation(db, listing_id, price=info, km=120_000, channel="panel")


async def _analyze_job(db: Database, listing_id: int, lane: JobLane = JobLane.A) -> int:
    job_id, _ = await repo.enqueue_job(db, kind=JobKind.ANALYZE, lane=lane, idem_key=f"analyze:{listing_id}:x",
                                       listing_id=listing_id, priority=40)
    return job_id


# --------------------------------------------------------------------------- settings and scheduler


def test_followed_listings_are_reopened_every_hour() -> None:
    assert Settings().gozcu.request_followup_h == 1


async def test_scheduler_runs_the_takip_job_soon_after_the_start(gctx: AppContext) -> None:
    job = sched.build_scheduler(gctx).get_job("takip_watch")
    assert job is not None and job.next_run_time - now() <= timedelta(minutes=1)


# --------------------------------------------------------------------------- web follow = Gözcü follow


async def test_web_follow_hands_the_listing_to_the_gozcu(db: Database, settings: Settings,
                                                         paths: ResolvedPaths) -> None:
    ctx = _ctx(db, settings, paths, pipeline=AiPipeline())
    listing_id = await seed_listing(db, sid="1310352801", category=None)
    backend = PanelBackend(ctx)
    message = await backend.set_tracked(listing_id, True)
    assert "saatte bir" in message and await repo.is_tracked(db, listing_id)
    [request] = await istek.list_requests(db)
    assert (request.listing_id, request.follow, request.source) == (listing_id, True, "panel")
    assert [(r["listing_id"], r["kind"]) for r in _file(ctx)["requests"]] == [("1310352801", "ilk")]
    # 'Takipten çıkar': no more visits
    assert await backend.set_tracked(listing_id, False) == "Takipten çıkarıldı."
    stopped = await istek.get_request(db, request.id)
    assert stopped is not None and not stopped.follow and not stopped.waiting
    assert not await repo.is_tracked(db, listing_id) and _file(ctx)["requests"] == []


async def test_web_stop_of_a_request_also_leaves_takip(db: Database, settings: Settings,
                                                       paths: ResolvedPaths) -> None:
    ctx = _ctx(db, settings, paths)
    listing_id = await seed_listing(db, sid="1310352801")
    backend = PanelBackend(ctx)
    await backend.set_tracked(listing_id, True)
    [request] = await istek.list_requests(db)
    await backend.stop_istek(request.id)
    assert not await repo.is_tracked(db, listing_id)
    assert await takip.sync_follows(ctx) == 0  # not re-followed


async def test_sync_follows_listings_tracked_without_a_request(db: Database, settings: Settings,
                                                               paths: ResolvedPaths) -> None:
    """The server state of 2026-12-01: web '⭐ Takibe al' only inserted a tracked row."""
    ctx = _ctx(db, settings, paths)
    plain = await seed_listing(db, sid="1310352801")
    stopped = await seed_listing(db, sid="1310352802")
    gone = await seed_listing(db, sid="1310352803")
    for listing_id in (plain, stopped, gone):
        await repo.set_tracked(db, listing_id, True)
    await _set_extra(db, gone, removed_at=to_db(now()))
    old = await takip.follow_listing(ctx, stopped)
    assert old is not None
    await istek.stop_request(db, old.id)  # follow=0 like request 4 of listing 1941
    await repo.set_tracked(db, stopped, True)

    at = now()
    assert await takip.sync_follows(ctx, at=at) == 2
    by_listing = {r.listing_id: r for r in await istek.list_requests(db)}
    assert gone not in by_listing  # sold: nothing to open
    new = by_listing[plain]
    assert new.follow and new.waiting and new.kind_state == istek.KIND_FOLLOWUP and new.snapshot
    again = by_listing[stopped]
    assert again.follow and not again.waiting and again.next_followup_at is not None
    tokens = {r["token"]: r["kind"] for r in _file(ctx)["requests"]}
    assert tokens == {new.token: "takip"}
    # the 2-minute job turns the due one into a visit; a second sync changes nothing
    assert (await istek_app.periodic(ctx, at=at + timedelta(minutes=1)))["followups"] == 1
    assert await takip.sync_follows(ctx, at=at + timedelta(minutes=2)) == 0
    assert len(_file(ctx)["requests"]) == 2


async def test_unanswered_followup_token_is_reissued(db: Database, settings: Settings,
                                                     paths: ResolvedPaths) -> None:
    """A takip token the Gözcü never answered (request 1 on the server: waiting since 16:57) gets a
    new token after 3 h, so the extension queues it again."""
    ctx = _ctx(db, settings, paths)
    listing_id = await seed_listing(db, sid="1310352801")
    await repo.set_tracked(db, listing_id, True)
    at = now()
    await takip.sync_follows(ctx, at=at)
    [request] = await istek.list_requests(db)
    assert (await istek_app.periodic(ctx, at=at + timedelta(hours=2)))["followups"] == 0
    assert (await istek_app.periodic(ctx, at=at + timedelta(hours=3, minutes=1)))["followups"] == 1
    fresh = await istek.get_request(db, request.id)
    assert fresh is not None and fresh.rev == request.rev + 1 and fresh.waiting
    assert [r["token"] for r in _file(ctx)["requests"]] == [fresh.token]


# --------------------------------------------------------------------------- the news


async def test_watcher_tells_price_change_then_removal_once(db: Database, settings: Settings,
                                                            paths: ResolvedPaths) -> None:
    ctx = _ctx(db, settings, paths)
    listing_id = await seed_listing(db, sid="1310352801")
    await _set_price(db, listing_id, 1_000_000)
    await repo.set_tracked(db, listing_id, True)
    assert await takip.check_all(ctx) == 0  # first sight: the starting point only
    await _set_price(db, listing_id, 950_000)
    assert await takip.check_all(ctx) == 1
    assert await takip.check_all(ctx) == 0  # told once
    [price] = await notice.unread_notices(db)
    assert price.kind == notice.KIND_PRICE and "Fiyat düştü" in price.text and "950.000 TL" in price.text
    [sent] = await _texts(ctx, "takip:")
    assert "Fiyat düştü" in sent["texts"][0] and sent["silent"] is False  # with sound
    # a corporate-like removal (source crawl sets removed_at): told, panel + Telegram
    await _set_extra(db, listing_id, removed_at=to_db(now()))
    assert await takip.check_all(ctx) == 1
    assert await takip.check_all(ctx) == 0
    removed = (await notice.unread_notices(db))[0]
    assert removed.kind == notice.KIND_REMOVED and "satılmış" in removed.text
    texts = await _texts(ctx, "takip:")
    assert len(texts) == 2 and "satılmış" in texts[-1]["texts"][0]


async def test_already_removed_followed_listing_is_told_at_first_sight(db: Database, settings: Settings,
                                                                       paths: ResolvedPaths) -> None:
    """'Takip ettiğim bir ilan satılmış, haber vermedin': after the deploy the user hears it."""
    ctx = _ctx(db, settings, paths)
    listing_id = await seed_listing(db, sid="1310352801")
    await repo.set_tracked(db, listing_id, True)
    await _set_extra(db, listing_id, removed_at=to_db(now()))
    assert await takip.check_all(ctx) == 1
    assert [n.kind for n in await notice.unread_notices(db)] == [notice.KIND_REMOVED]
    assert len(await _texts(ctx, "takip:")) == 1


async def test_pending_verdicts_are_no_news() -> None:
    from helpers_ui import make_listing

    listing = make_listing()
    assert takip.events_between(listing, {"verdict": vv.PENDING_LABEL}, {"verdict": "📞 ARA"}) == []
    assert takip.events_between(listing, {"verdict": "yok"}, {"verdict": "📞 ARA"}) == []
    [event] = takip.events_between(listing, {"verdict": "📞 ARA"}, {"verdict": "✅ ALINIR"})
    assert event.kind == notice.KIND_VERDICT and "📞 ARA → ✅ ALINIR" in event.text
    # sold: only the removal (no price/verdict noise)
    [gone] = takip.events_between(listing, {"price": 1, "verdict": "📞 ARA"},
                                  {"price": 2, "verdict": "ALINMAZ", "gone": True, "gone_at": "x"})
    assert gone.kind == notice.KIND_REMOVED


async def test_gozcu_gone_result_of_a_followed_listing(gctx: AppContext, caps: Captures) -> None:
    """The Gözcü finds a followed listing's page gone: removed_at, follow off, Telegram reply naming the
    car, a panel notice; a late 'gone' of an older (re-issued) token counts too."""
    pipeline = gctx.pipeline
    await pipeline.process_input(caps.detail(URL_A, NO_A))  # type: ignore[union-attr]
    listing = await repo.find_listing(gctx.db, "sahibinden", NO_A)
    assert listing is not None and listing.id is not None
    request = await takip.follow_listing(gctx, listing.id, source="telegram", message_id=901)
    assert request is not None
    await pipeline.process_input(_request_detail(caps, request.token))  # type: ignore[union-attr]
    answered = await istek.get_request(gctx.db, request.id)
    assert answered is not None and answered.next_followup_at is not None
    await istek_app.periodic(gctx, at=answered.next_followup_at + timedelta(minutes=1))
    bumped = await istek.get_request(gctx.db, request.id)
    assert bumped is not None and bumped.waiting and bumped.rev == answered.rev + 1
    old_token = bumped.token
    # re-issued after 3 h without an answer; the Gözcü then reports the OLD token gone
    await istek_app.periodic(gctx, at=answered.next_followup_at + timedelta(hours=4))
    reissued = await istek.get_request(gctx.db, request.id)
    assert reissued is not None and reissued.token != old_token
    await pipeline.process_input(_status(caps, [{"token": old_token, "result": "gone"}]))  # type: ignore[union-attr]
    done = await istek.get_request(gctx.db, request.id)
    assert done is not None and done.status == "kaldirildi" and not done.follow and not done.waiting
    removed = await repo.get_listing(gctx.db, listing.id)
    assert removed is not None and removed.extra.get("removed_at")
    [note] = await notice.unread_notices(gctx.db)
    assert note.kind == notice.KIND_REMOVED and note.listing_id == listing.id
    [sent] = await _texts(gctx, f"istek:{request.id}:{reissued.rev}:gone")
    assert "satılmış" in sent["texts"][0] and "Corolla" in sent["texts"][0]
    assert sent["reply_to_message_id"] == 901
    # the watcher does not tell it a second time; the sync does not follow a sold car again
    assert await takip.check_all(gctx) == 0
    assert await takip.sync_follows(gctx) == 0


# --------------------------------------------------------------------------- the user's AI


async def test_alinir_mark_moves_the_waiting_ai_job_to_the_user_lane(db: Database, settings: Settings,
                                                                     paths: ResolvedPaths) -> None:
    pipeline = AiPipeline()
    ctx = _ctx(db, settings, paths, pipeline=pipeline)
    listing_id = await seed_listing(db, sid="1310352801")
    job_id = await _analyze_job(db, listing_id)
    message = await PanelBackend(ctx).set_user_verdict(listing_id, "alinir")
    assert "öne alındı" in message
    job = await repo.get_job(db, job_id)
    assert job is not None and job.lane is JobLane.U and job.state.value == "pending"
    assert pipeline.calls == []  # moved, not a second job


async def test_alinir_without_any_ai_gets_a_user_lane_job(db: Database, settings: Settings,
                                                          paths: ResolvedPaths) -> None:
    pipeline = AiPipeline()
    ctx = _ctx(db, settings, paths, pipeline=pipeline)
    listing_id = await seed_listing(db, sid="1310352801")
    await _set_extra(db, listing_id, detail_known=True)
    message = await PanelBackend(ctx).set_user_verdict(listing_id, "alinir")
    assert "kuyruğa alındı" in message and pipeline.calls == [listing_id]
    # ARA / Alınmaz marks do not touch the AI; hidden cars never reach it
    other = await seed_listing(db, sid="1310352802")
    await _set_extra(db, other, detail_known=True)
    await PanelBackend(ctx).set_user_verdict(other, "ara")
    hidden = await seed_listing(db, sid="1310352803", category=None)
    await _set_extra(db, hidden, detail_known=True)
    assert await takip.promote_user_ai(ctx, hidden) is None
    assert pipeline.calls == [listing_id]


async def test_catch_up_moves_the_backlog_of_the_users_cars(db: Database, settings: Settings,
                                                            paths: ResolvedPaths) -> None:
    """Server, 2026-12-01: 108 lane-A jobs pending; the user's ✅ Alınır / followed cars only had
    lane-A jobs and never got their analysis."""
    ctx = _ctx(db, settings, paths, pipeline=AiPipeline())
    marked = await seed_listing(db, sid="1310352801")
    await _set_extra(db, marked, **{vv.USER_VERDICT_KEY: "alinir"})
    followed = await seed_listing(db, sid="1310352802")
    await repo.set_tracked(db, followed, True)
    stranger = await seed_listing(db, sid="1310352803")
    jobs = {lid: await _analyze_job(db, lid) for lid in (marked, followed, stranger)}
    result = await takip.periodic(ctx)
    assert result["ai"] == 2
    lanes = {lid: (await repo.get_job(db, jid)).lane for lid, jid in jobs.items()}  # type: ignore[union-attr]
    assert lanes == {marked: JobLane.U, followed: JobLane.U, stranger: JobLane.A}
    assert (await takip.periodic(ctx))["ai"] == 0  # idempotent
