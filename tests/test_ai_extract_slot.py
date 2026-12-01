"""Dedicated inline-EXTRACT claude slot (decision 2026-11-30, robustness review MAJOR 3 remainder).

Lanes U and A together stay at ``max_concurrent`` processes (lane A at most ``max_concurrent - 1``);
an inline EXTRACT has one extra process of its own, so a user's screenshot verdict never waits for
two running deep analyses. Fake claude only (the real binary is never called).
"""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

from helpers_ai import fake_binary

from kelepir.ai import claude_cli
from kelepir.ai.claude_cli import (
    EXTRACT_EXTRA_SLOTS,
    SLOT_RANK_AUTO,
    SLOT_RANK_EXTRACT,
    SLOT_RANK_USER,
    ClaudeRequest,
    slot_rank,
)
from kelepir.ai.queue import JobRunner, enqueue
from kelepir.config.settings import Settings
from kelepir.core.enums import JobKind, JobLane
from kelepir.core.models import Job
from kelepir.db.connection import Database


def _request(tmp_path: Path, kind: JobKind) -> ClaudeRequest:
    cwd = tmp_path / "analiz" / "1"
    cwd.mkdir(parents=True, exist_ok=True)
    return ClaudeRequest(kind=kind, prompt="x", output_schema=claude_cli.TEST_SCHEMA, cwd=cwd)


def _settings_with(settings: Settings, **claude: object) -> Settings:
    return settings.model_copy(update={"claude": settings.claude.model_copy(update=claude)})


# --------------------------------------------------------------------------- slot accounting


def test_one_extra_slot_and_ranks() -> None:
    assert EXTRACT_EXTRA_SLOTS == 1
    assert slot_rank(JobKind.EXTRACT, JobLane.U) == SLOT_RANK_EXTRACT
    assert slot_rank(JobKind.EXTRACT, None) == SLOT_RANK_EXTRACT  # inline EXTRACT without a lane
    assert slot_rank(JobKind.EXTRACT, JobLane.A) == SLOT_RANK_AUTO  # never the EXTRACT slot
    assert slot_rank(JobKind.ANALYZE, JobLane.U) == SLOT_RANK_USER


async def test_user_extract_does_not_wait_for_two_running_analyze_jobs() -> None:
    slots = claude_cli._ProcessSlots(2)
    await slots.acquire(SLOT_RANK_USER)  # the user's deep analysis (lane U)
    await slots.acquire(SLOT_RANK_AUTO)  # an automatic deep analysis (lane A)
    await asyncio.wait_for(slots.acquire(SLOT_RANK_EXTRACT), 1)  # inline EXTRACT: its own slot
    assert (slots.active, slots.extract_in_extra, slots.total) == (2, 1, 3)
    third = asyncio.create_task(slots.acquire(SLOT_RANK_USER))
    await asyncio.sleep(0)
    assert not third.done()  # lanes U+A stay at max_concurrent
    slots.release(SLOT_RANK_EXTRACT)  # the EXTRACT slot is never handed to a lane job
    await asyncio.sleep(0)
    assert not third.done() and slots.total == 2
    slots.release(SLOT_RANK_AUTO)
    await asyncio.sleep(0)
    assert third.done() and slots.total == 2


async def test_extract_takes_a_free_lane_slot_when_its_own_is_busy() -> None:
    slots = claude_cli._ProcessSlots(2)
    await slots.acquire(SLOT_RANK_EXTRACT)  # listing EXTRACT -> dedicated slot
    await slots.acquire(SLOT_RANK_EXTRACT)  # report EXTRACT -> free lane slot
    assert (slots.extract_in_extra, slots.extract_in_lane, slots.active) == (1, 1, 1)
    await slots.acquire(SLOT_RANK_USER)  # one lane slot is still free for the user lane
    auto = asyncio.create_task(slots.acquire(SLOT_RANK_AUTO))
    await asyncio.sleep(0)
    assert not auto.done() and slots.total == 3  # never more than limit + 1 processes
    slots.release(SLOT_RANK_EXTRACT)  # first EXTRACT ends: the lane slot comes back at once
    await asyncio.sleep(0)
    assert auto.done() and slots.extract_in_lane == 0 and slots.extract_in_extra == 1


async def test_lane_a_extract_never_uses_the_extract_slot() -> None:
    slots = claude_cli._ProcessSlots(2)
    await slots.acquire(slot_rank(JobKind.EXTRACT, JobLane.A))
    second = asyncio.create_task(slots.acquire(slot_rank(JobKind.EXTRACT, JobLane.A)))
    await asyncio.sleep(0)
    assert not second.done() and slots.extract_in_extra == 0  # lane A cap, no extra process
    second.cancel()


async def test_cancelled_extract_waiter_never_leaks_the_extract_slot() -> None:
    slots = claude_cli._ProcessSlots(1)
    await slots.acquire(SLOT_RANK_EXTRACT)  # dedicated slot
    await slots.acquire(SLOT_RANK_USER)  # the only lane slot
    waiting = asyncio.create_task(slots.acquire(SLOT_RANK_EXTRACT))
    await asyncio.sleep(0)
    slots.release(SLOT_RANK_EXTRACT)  # granted to 'waiting' ...
    waiting.cancel()  # ... which is cancelled before it resumes: the slot is handed on
    try:
        await waiting
    except asyncio.CancelledError:
        pass
    assert slots.extract_in_extra == 0 and not slots._waiters
    await asyncio.wait_for(slots.acquire(SLOT_RANK_EXTRACT), 1)  # still usable
    assert slots.extract_in_extra == 1


# --------------------------------------------------------------------------- real processes (fake claude)


LONG_RUN_S = 8.0  # fake deep analyses: long enough that a slow process start never decides a test


async def _cancel_all(*tasks: asyncio.Task[Any]) -> None:
    """Cancel fake runs that are still going (run_claude kills their process tree)."""
    for task in tasks:
        task.cancel()
    await asyncio.gather(*tasks, return_exceptions=True)


async def test_inline_extract_starts_while_two_analyze_runs_are_going(tmp_path: Path, settings: Settings) -> None:
    def analyze(lane: JobLane) -> asyncio.Task[Any]:
        return asyncio.create_task(claude_cli.run_claude(
            _request(tmp_path, JobKind.ANALYZE), settings, lane=lane,
            binary=fake_binary("success", delay_s=LONG_RUN_S)))

    user_deep, auto_deep = analyze(JobLane.U), analyze(JobLane.A)
    await asyncio.sleep(0.3)
    third = analyze(JobLane.U)  # must wait: lanes U+A stay at max_concurrent (2)
    await asyncio.sleep(0.2)
    slots = claude_cli._slots_for_loop(settings.claude.max_concurrent)
    try:
        assert slots.active == 2 and len([w for w in slots._waiters if not w[2].done()]) == 1
        record = tmp_path / "ex.json"
        await claude_cli.run_claude(_request(tmp_path, JobKind.EXTRACT), settings, lane=JobLane.U,
                                    binary=fake_binary("success", record=record))
        assert record.exists()
        assert not user_deep.done() and not auto_deep.done(), "the user's EXTRACT waited for a deep analysis"
        assert not third.done() and slots.active == 2, "a third lane process ran beside two others"
    finally:
        await _cancel_all(third, user_deep, auto_deep)


async def test_max_concurrent_one_still_gives_extract_its_own_process(tmp_path: Path, settings: Settings) -> None:
    tuned = _settings_with(settings, max_concurrent=1)
    running = asyncio.create_task(claude_cli.run_claude(
        _request(tmp_path, JobKind.ANALYZE), tuned, lane=JobLane.U,
        binary=fake_binary("success", delay_s=LONG_RUN_S)))
    await asyncio.sleep(0.3)
    try:
        await claude_cli.run_claude(_request(tmp_path, JobKind.EXTRACT), tuned, lane=JobLane.U,
                                    binary=fake_binary("success"))
        assert not running.done(), "the EXTRACT waited for the only lane slot"
    finally:
        await _cancel_all(running)


async def test_queue_workers_busy_inline_extract_finishes_first(tmp_path: Path, settings: Settings,
                                                                db: Database) -> None:
    """The reviewer's extract_wait probe as a test: a lane-U and a lane-A ANALYZE job run on the
    queue; the inline EXTRACT (how Pipeline._extract calls run_claude) does not wait for them."""
    started: list[str] = []
    slow = fake_binary("success", delay_s=LONG_RUN_S)

    async def handler(job: Job) -> dict[str, Any]:
        started.append(JobLane(job.lane).value)
        await claude_cli.run_claude(_request(tmp_path, JobKind.ANALYZE), settings, binary=slow)
        return {}

    runner = JobRunner(db, settings, {JobKind.ANALYZE: handler}, poll_interval_s=0.05, stop_grace_s=0.2)
    await enqueue(db, kind=JobKind.ANALYZE, lane=JobLane.U, listing_id=None, content_hash="u")
    await enqueue(db, kind=JobKind.ANALYZE, lane=JobLane.A, listing_id=None, content_hash="a")
    await runner.start()
    try:
        for _ in range(200):
            if len(started) >= 2:
                break
            await asyncio.sleep(0.05)
        assert sorted(started) == ["A", "U"]
        await asyncio.sleep(0.3)
        await claude_cli.run_claude(_request(tmp_path, JobKind.EXTRACT), settings, lane=JobLane.U,
                                    binary=fake_binary("success"))
        states = [r["state"] for r in await db.fetchall("SELECT state FROM job ORDER BY id")]
        assert states == ["running", "running"], "the inline EXTRACT waited for the queue's deep analyses"
    finally:
        await runner.stop()  # cancels the long fake runs (their processes are killed)
