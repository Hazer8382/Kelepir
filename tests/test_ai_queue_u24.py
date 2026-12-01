"""U24 (decisions.md, 2026-11-30 evening) automatic AI decisions: priority favourites > P1 > P2 > the
rest (a corporate source's current stock after the new listings of its group), newest first inside
a priority, at most ``claude.caps.auto_daily_cap`` (150) automatic jobs a day - the rest waits in the
persistent queue; a listing the user sends moves its waiting lane-A job to the user lane. Fake
handlers only (no claude process)."""

from __future__ import annotations

from datetime import timedelta
from typing import Any

from kelepir.ai.queue import (
    PRIORITY_CANDIDATE,
    PRIORITY_DEFAULT,
    PRIORITY_FAVOURITE,
    PRIORITY_P2,
    PRIORITY_USER,
    STOCK_PRIORITY_OFFSET,
    JobRunner,
    ai_priority,
    auto_lane_allowed,
    enqueue,
)
from kelepir.config.settings import Settings
from kelepir.core.enums import JobKind, JobLane, JobState
from kelepir.core.models import Job
from kelepir.core.timeutil import now, to_db
from kelepir.db import repo
from kelepir.db.connection import Database


def test_priorities_and_the_daily_cap_setting(settings: Settings) -> None:
    assert ai_priority("P1", favourite=True) == PRIORITY_FAVOURITE == 20
    assert ai_priority("P1") == PRIORITY_CANDIDATE == 30
    assert ai_priority("P2") == PRIORITY_P2 == 40
    assert ai_priority("P3") == ai_priority("P4") == ai_priority(None) == PRIORITY_DEFAULT == 50
    assert ai_priority("P1", stock=True) == 30 + STOCK_PRIORITY_OFFSET  # the stock after the new P1 listings
    assert ai_priority("P1", stock=True) < ai_priority("P2")
    assert PRIORITY_USER < PRIORITY_FAVOURITE
    assert settings.claude.caps.auto_daily_cap == 150  # 'günde ~150' in both phases


async def _job(db: Database, key: str, priority: int, *, minutes_ago: int) -> int:
    job_id, created = await enqueue(db, kind=JobKind.ANALYZE, lane=JobLane.A, listing_id=None, content_hash=key,
                                    priority=priority)
    assert created
    stamp = to_db(now() - timedelta(minutes=minutes_ago))
    await db.execute("UPDATE job SET created_at = ? WHERE id = ?", (stamp, job_id))
    return job_id


async def test_lane_a_takes_the_best_priority_then_the_newest(db: Database, settings: Settings) -> None:
    old_p1 = await _job(db, "p1-old", ai_priority("P1"), minutes_ago=50)
    new_p1 = await _job(db, "p1-new", ai_priority("P1"), minutes_ago=5)
    p2 = await _job(db, "p2", ai_priority("P2"), minutes_ago=1)
    favourite = await _job(db, "fav", ai_priority("P1", favourite=True), minutes_ago=90)
    stock = await _job(db, "stock", ai_priority("P1", stock=True), minutes_ago=0)
    other = await _job(db, "p4", ai_priority("P4"), minutes_ago=2)
    order: list[int] = []

    async def handler(job: Job) -> dict[str, Any]:
        assert job.id is not None
        order.append(job.id)
        return {}

    runner = JobRunner(db, settings, {JobKind.ANALYZE: handler})
    for _ in range(6):
        assert await runner.run_once(JobLane.A) is not None
    assert order == [favourite, new_p1, old_p1, stock, p2, other]


async def test_the_daily_cap_leaves_the_rest_in_the_queue(db: Database, settings: Settings) -> None:
    cap = settings.claude.caps.auto_daily_cap
    stamp = to_db(now())
    for index in range(cap):  # today's automatic jobs, already run
        await db.execute(
            "INSERT INTO job (lane, kind, priority, state, idem_key, attempts, created_at, updated_at, started_at, "
            "finished_at) VALUES ('A', 'analyze', 30, 'done', ?, 1, ?, ?, ?, ?)",
            (f"done-{index}", stamp, stamp, stamp, stamp))
    waiting = await _job(db, "tomorrow", ai_priority("P1"), minutes_ago=1)
    assert not await auto_lane_allowed(db, settings)
    runner = JobRunner(db, settings, {JobKind.ANALYZE: lambda job: _done()})
    assert await runner.run_once(JobLane.A) is None  # the 151st waits
    job = await repo.get_job(db, waiting)
    assert job is not None and job.state is JobState.PENDING  # persistent: it runs when the day turns
    tomorrow = now() + timedelta(days=1)
    assert await auto_lane_allowed(db, settings, at=tomorrow)


async def test_a_user_sent_listing_moves_its_waiting_job_to_the_user_lane(db: Database) -> None:
    job_id = await _job(db, "auto", ai_priority("P2"), minutes_ago=3)
    assert await repo.promote_job(db, job_id, lane=JobLane.U, priority=PRIORITY_USER)
    job = await repo.get_job(db, job_id)
    assert job is not None and job.lane is JobLane.U and job.priority == PRIORITY_USER
    running = await repo.claim_job(db, JobLane.U)
    assert running is not None and running.id == job_id
    assert not await repo.promote_job(db, job_id, lane=JobLane.A, priority=PRIORITY_DEFAULT)  # running: never moved


async def _done() -> dict[str, Any]:
    return {"ok": True}
