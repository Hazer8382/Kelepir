"""Tests for kelepir.ai.queue (handlers are fakes; no claude process is started except the
fake-binary integration test)."""

from __future__ import annotations

import asyncio
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from helpers_ai import fake_binary
from kelepir.ai import claude_cli, queue
from kelepir.ai.claude_cli import (
    ClaudeAuthError,
    ClaudeMaxTurnsError,
    ClaudeRequest,
    ClaudeResult,
    ClaudeTransientError,
    ClaudeUsageLimitError,
)
from kelepir.ai.queue import (
    PRIORITY_CANDIDATE,
    PRIORITY_DEFAULT,
    PRIORITY_USER,
    JobRunner,
    auto_lane_allowed,
    default_priority,
    enqueue,
    job_wants_fewer_images,
    make_idem_key,
)
from kelepir.config.settings import Settings
from kelepir.core.enums import Category, JobKind, JobLane, JobState
from kelepir.core.models import Job
from kelepir.core.timeutil import now
from kelepir.db import repo
from kelepir.db.connection import Database


class Clock:
    def __init__(self) -> None:
        self.value = now()

    def __call__(self) -> datetime:
        return self.value

    def advance(self, **kw: float) -> None:
        self.value = self.value + timedelta(**kw)


class Alerts:
    def __init__(self) -> None:
        self.items: list[tuple[str, str]] = []

    async def __call__(self, kind: str, text: str) -> None:
        self.items.append((kind, text))


def _ok_result() -> ClaudeResult:
    return ClaudeResult(structured_output={"ok": True}, subtype="success")


def _settings(settings: Settings, **caps: Any) -> Settings:
    claude = settings.claude
    if caps:
        claude = claude.model_copy(update={"caps": claude.caps.model_copy(update=caps)})
    return settings.model_copy(update={"claude": claude})


async def _add(db: Database, *, lane: JobLane = JobLane.A, kind: JobKind = JobKind.ANALYZE, key: str = "h1",
               priority: int = PRIORITY_DEFAULT) -> int:
    job_id, created = await enqueue(db, kind=kind, lane=lane, listing_id=None, content_hash=key, priority=priority)
    assert created
    return job_id


# =========================================================================== enqueue


def test_idem_key_and_priorities() -> None:
    assert make_idem_key(JobKind.ANALYZE, 42, "abc") == "analyze:42:abc"
    assert make_idem_key(JobKind.MODEL_RESEARCH, None, "k") == "model_research:-:k"
    assert default_priority(JobLane.U) == PRIORITY_USER
    assert default_priority(JobLane.A, Category.ALINIR) == PRIORITY_CANDIDATE
    assert default_priority(JobLane.A, Category.ALINMAZ) == PRIORITY_DEFAULT
    assert PRIORITY_USER < PRIORITY_CANDIDATE < PRIORITY_DEFAULT


async def test_enqueue_is_idempotent(db: Database) -> None:
    first = await enqueue(db, kind=JobKind.ANALYZE, lane=JobLane.U, listing_id=None, content_hash="x",
                          payload={"a": 1})
    again = await enqueue(db, kind=JobKind.ANALYZE, lane=JobLane.U, listing_id=None, content_hash="x")
    assert first[1] is True and again == (first[0], False)
    job = await repo.get_job(db, first[0])
    assert job is not None and job.payload == {"a": 1} and job.idem_key == "analyze:-:x"
    await repo.finish_job(db, first[0], state=JobState.DONE)
    requeued = await enqueue(db, kind=JobKind.ANALYZE, lane=JobLane.U, listing_id=None, content_hash="x",
                             requeue=True)
    assert requeued == (first[0], True)


# =========================================================================== gates


async def test_auto_lane_cap(db: Database, settings: Settings) -> None:
    tuned = _settings(settings, auto_daily_development=1)
    assert await auto_lane_allowed(db, tuned)
    calls: list[int] = []

    async def handler(job: Job) -> dict[str, Any]:
        calls.append(job.id)
        return {}

    runner = JobRunner(db, tuned, {JobKind.ANALYZE: handler})
    await _add(db, key="a1")
    await _add(db, key="a2")
    assert (await runner.run_once(JobLane.A)) is not None
    assert not await auto_lane_allowed(db, tuned)
    assert await runner.run_once(JobLane.A) is None  # cap reached for today
    assert len(calls) == 1


async def test_user_lane_hourly_rate_limit(db: Database, settings: Settings) -> None:
    tuned = _settings(settings, user_hourly=1)
    runner = JobRunner(db, tuned, {JobKind.EXTRACT: lambda job: _done()})
    await _add(db, lane=JobLane.U, kind=JobKind.EXTRACT, key="u1")
    await _add(db, lane=JobLane.U, kind=JobKind.EXTRACT, key="u2")
    assert await runner.run_once(JobLane.U) is not None
    assert await runner.run_once(JobLane.U) is None


async def _done() -> dict[str, Any]:
    return {"ok": True}


# =========================================================================== execution outcomes


async def test_success_stores_result_and_run_context(db: Database, settings: Settings) -> None:
    seen: dict[str, Any] = {}

    async def handler(job: Job) -> dict[str, Any]:
        ctx = claude_cli._RUN_CONTEXT.get()
        seen["ctx"] = (ctx.job_id, ctx.lane) if ctx else None
        return {"usage": {"input": 10}}

    runner = JobRunner(db, settings, {JobKind.ANALYZE: handler})
    job_id = await _add(db, lane=JobLane.U)
    job = await runner.run_once(JobLane.U)
    assert job is not None and job.id == job_id and job.state is JobState.DONE
    assert job.result == {"usage": {"input": 10}} and job.finished_at is not None
    assert seen["ctx"] == (job_id, JobLane.U)
    assert claude_cli._RUN_CONTEXT.get() is None


async def test_missing_handler_fails_job(db: Database, settings: Settings) -> None:
    runner = JobRunner(db, settings, {})
    await _add(db, lane=JobLane.U, kind=JobKind.EXTRACT)
    job = await runner.run_once(JobLane.U)
    assert job is not None and job.state is JobState.FAILED and "işleyici" in (job.error or "")


async def test_usage_limit_parks_lane_a_alerts_once_and_probe_resumes(db: Database, settings: Settings) -> None:
    clock = Clock()
    alerts = Alerts()
    probes: list[str] = []
    probe_outcomes: list[Any] = [ClaudeUsageLimitError(), _ok_result()]

    async def probe() -> ClaudeResult:
        probes.append("probe")
        outcome = probe_outcomes.pop(0)
        if isinstance(outcome, Exception):
            raise outcome
        return outcome

    attempts: list[int] = []

    async def handler(job: Job) -> dict[str, Any]:
        attempts.append(job.id)
        if len(attempts) == 1:
            raise ClaudeUsageLimitError(detail="Claude AI usage limit reached|1764417600")
        return {"done": True}

    runner = JobRunner(db, settings, {JobKind.ANALYZE: handler}, on_alert=alerts, probe=probe, clock=clock)
    first = await _add(db, key="a1")
    await _add(db, key="a2")
    parked = await runner.run_once(JobLane.A)
    assert parked is not None and parked.state is JobState.PARKED
    assert parked.park_until is not None and parked.park_until > clock()
    state = await queue.lane_a_parked(db)
    assert state is not None and state["reason"] == "usage_limit"
    assert alerts.items and alerts.items[0][0] == "usage_limit"
    assert not await auto_lane_allowed(db, settings)
    assert await runner.run_once(JobLane.A) is None  # lane A parked, no probe before 'until'
    assert probes == []
    # user lane is not parked
    await _add(db, lane=JobLane.U, key="u1")
    user_job = await runner.run_once(JobLane.U)
    assert user_job is not None and user_job.state is JobState.DONE
    # first probe after 30 min: still limited -> stays parked, no second alert
    clock.advance(minutes=31)
    assert await runner.run_once(JobLane.A) is None
    assert probes == ["probe"] and len([a for a in alerts.items if a[0] == "usage_limit"]) == 1
    # second probe succeeds -> unparked, parked job released, 'resumed' alert
    clock.advance(minutes=31)
    job = await runner.run_once(JobLane.A)
    assert probes == ["probe", "probe"]
    assert await queue.lane_a_parked(db) is None
    assert job is not None and job.state is JobState.DONE
    released = await repo.get_job(db, first)
    assert released is not None and released.state in (JobState.PENDING, JobState.DONE)
    assert alerts.items[-1][0] == "resumed"


async def test_auth_error_pauses_everything_until_probe_succeeds(db: Database, settings: Settings) -> None:
    clock = Clock()
    alerts = Alerts()
    probe_ok = {"value": False}

    async def probe() -> ClaudeResult:
        if not probe_ok["value"]:
            raise ClaudeAuthError()
        return _ok_result()

    calls: list[int] = []

    async def handler(job: Job) -> dict[str, Any]:
        calls.append(job.id)
        if len(calls) == 1:
            raise ClaudeAuthError(detail="OAuth token has expired")
        return {}

    runner = JobRunner(db, settings, {JobKind.EXTRACT: handler}, on_alert=alerts, probe=probe, clock=clock)
    job_id = await _add(db, lane=JobLane.U, kind=JobKind.EXTRACT)
    job = await runner.run_once(JobLane.U)
    assert job is not None and job.state is JobState.PENDING and (job.error or "").startswith("auth:")
    assert await queue.paused_state(db) is not None
    assert alerts.items[0][0] == "auth" and "/login" in alerts.items[0][1]
    assert await runner.run_once(JobLane.U) is None and await runner.run_once(JobLane.A) is None
    clock.advance(minutes=31)
    assert await runner.run_once(JobLane.U) is None  # probe still fails -> stays paused
    assert len([a for a in alerts.items if a[0] == "auth"]) == 1
    probe_ok["value"] = True
    clock.advance(minutes=31)
    job = await runner.run_once(JobLane.U)
    assert job is not None and job.id == job_id and job.state is JobState.DONE
    assert await queue.paused_state(db) is None


async def test_resume_all_from_panel(db: Database) -> None:
    await queue.pause_all(db, reason="auth", message="x", next_probe=now() + timedelta(hours=1))
    assert await queue.resume_all(db) is True
    assert await queue.resume_all(db) is False


async def test_max_turns_retries_once_with_fewer_images(db: Database, settings: Settings) -> None:
    hints: list[bool] = []

    async def handler(job: Job) -> dict[str, Any]:
        hints.append(job_wants_fewer_images(job))
        raise ClaudeMaxTurnsError()

    runner = JobRunner(db, settings, {JobKind.EXTRACT: handler})
    await _add(db, lane=JobLane.U, kind=JobKind.EXTRACT)
    first = await runner.run_once(JobLane.U)
    assert first is not None and first.state is JobState.PENDING and job_wants_fewer_images(first)
    second = await runner.run_once(JobLane.U)
    assert second is not None and second.state is JobState.FAILED
    assert hints == [False, True]


async def test_transient_errors_back_off_then_fail(db: Database, settings: Settings) -> None:
    clock = Clock()

    async def handler(job: Job) -> dict[str, Any]:
        raise ClaudeTransientError(detail="529 overloaded")

    runner = JobRunner(db, settings, {JobKind.ANALYZE: handler}, clock=clock)
    await _add(db, lane=JobLane.U)
    delays = []
    for _ in range(len(queue.TRANSIENT_BACKOFF_S)):
        job = await runner.run_once(JobLane.U)
        assert job is not None and job.state is JobState.PARKED and job.park_until is not None
        delays.append(round((job.park_until - clock()).total_seconds()))
        assert await runner.run_once(JobLane.U) is None  # not due yet
        clock.advance(seconds=delays[-1] + 1)
    assert delays == list(queue.TRANSIENT_BACKOFF_S)
    final = await runner.run_once(JobLane.U)
    assert final is not None and final.state is JobState.FAILED


async def test_unexpected_exception_retries_once(db: Database, settings: Settings) -> None:
    clock = Clock()

    async def handler(job: Job) -> dict[str, Any]:
        raise RuntimeError("boom")

    runner = JobRunner(db, settings, {JobKind.ANALYZE: handler}, clock=clock)
    await _add(db, lane=JobLane.U)
    first = await runner.run_once(JobLane.U)
    assert first is not None and first.state is JobState.PARKED and "RuntimeError" in (first.error or "")
    clock.advance(seconds=queue.OTHER_RETRY_DELAY_S + 1)
    second = await runner.run_once(JobLane.U)
    assert second is not None and second.state is JobState.FAILED


# =========================================================================== workers


async def test_start_resets_running_jobs_and_workers_process(db: Database, settings: Settings) -> None:
    stale = await _add(db, lane=JobLane.U, key="stale")
    claimed = await repo.claim_job(db, JobLane.U)
    assert claimed is not None and claimed.id == stale  # simulate a crash while running
    done = asyncio.Event()
    processed: list[int] = []

    async def handler(job: Job) -> dict[str, Any]:
        processed.append(job.id)
        if len(processed) >= 2:
            done.set()
        return {}

    runner = JobRunner(db, settings, {JobKind.ANALYZE: handler}, poll_interval_s=0.05)
    await runner.start()
    try:
        await _add(db, lane=JobLane.A, key="auto")
        await asyncio.wait_for(done.wait(), 10)
    finally:
        await runner.stop()
    assert stale in processed
    assert await repo.count_jobs(db, states=[JobState.DONE]) == 2


async def test_lanes_run_concurrently_within_limit(db: Database, settings: Settings) -> None:
    active = 0
    peak = 0
    lanes_seen: set[str] = set()
    release = asyncio.Event()
    both_running = asyncio.Event()

    async def handler(job: Job) -> dict[str, Any]:
        nonlocal active, peak
        active += 1
        peak = max(peak, active)
        lanes_seen.add(job.lane.value)
        if active >= 2:
            both_running.set()
        await release.wait()
        active -= 1
        return {}

    runner = JobRunner(db, settings, {JobKind.ANALYZE: handler}, poll_interval_s=0.05)
    for idx in range(3):
        await _add(db, lane=JobLane.U, key=f"u{idx}")
    await _add(db, lane=JobLane.A, key="a0")
    await runner.start()
    try:
        await asyncio.wait_for(both_running.wait(), 10)
        await asyncio.sleep(0.3)
        assert peak == 2 and lanes_seen == {"U", "A"}  # one per lane, never 3
        release.set()
        for _ in range(200):
            if await repo.count_jobs(db, states=[JobState.DONE]) == 4:
                break
            await asyncio.sleep(0.05)
    finally:
        release.set()
        await runner.stop()
    assert await repo.count_jobs(db, states=[JobState.DONE]) == 4
    assert peak <= settings.claude.max_concurrent


async def test_enqueue_wakes_idle_workers(db: Database, settings: Settings) -> None:
    done = asyncio.Event()

    async def handler(job: Job) -> dict[str, Any]:
        done.set()
        return {}

    runner = JobRunner(db, settings, {JobKind.EXTRACT: handler}, poll_interval_s=30)
    await runner.start()
    try:
        await asyncio.sleep(0.2)  # workers are idle, waiting 30 s
        await _add(db, lane=JobLane.U, kind=JobKind.EXTRACT)
        await asyncio.wait_for(done.wait(), 5)
    finally:
        await runner.stop()


async def test_stop_cancels_running_handler_and_requeues(db: Database, settings: Settings) -> None:
    started = asyncio.Event()

    async def handler(job: Job) -> dict[str, Any]:
        started.set()
        await asyncio.sleep(3600)
        return {}

    runner = JobRunner(db, settings, {JobKind.ANALYZE: handler}, poll_interval_s=0.05, stop_grace_s=0.2)
    job_id = await _add(db, lane=JobLane.U)
    await runner.start()
    await asyncio.wait_for(started.wait(), 10)
    await runner.stop()
    job = await repo.get_job(db, job_id)
    assert job is not None and job.state is JobState.PENDING


async def test_handler_with_fake_claude_records_and_parks(tmp_path: Path, db: Database, settings: Settings) -> None:
    """Integration: a handler calling run_claude (fake binary, usage limit) parks lane A and the
    claude_run row is linked to the job through the run context."""

    async def handler(job: Job) -> dict[str, Any]:
        request = ClaudeRequest(kind=JobKind.ANALYZE, prompt="x", output_schema=claude_cli.TEST_SCHEMA,
                                cwd=tmp_path / "w")
        result = await claude_cli.run_claude(request, settings, binary=fake_binary("usage_limit"))
        return {"turns": result.num_turns}

    runner = JobRunner(db, settings, {JobKind.ANALYZE: handler})
    job_id = await _add(db)
    job = await runner.run_once(JobLane.A)
    assert job is not None and job.state is JobState.PARKED
    row = await db.fetchone("SELECT job_id, lane, error_class FROM claude_run")
    assert row == {"job_id": job_id, "lane": "A", "error_class": "usage_limit"}


async def test_queue_status(db: Database, settings: Settings) -> None:
    await _add(db, lane=JobLane.U, key="s1")
    await _add(db, lane=JobLane.A, key="s2")
    status = await queue.queue_status(db, settings)
    assert status["counts"]["pending"] == {"U": 1, "A": 1}
    assert status["auto_cap"] == settings.claude.caps.auto_daily_cap and status["auto_today"] == 0
    assert status["lane_a_parked"] is None and status["paused"] is None


@pytest.mark.parametrize("lane", [JobLane.U, JobLane.A])
async def test_run_once_returns_none_when_empty(db: Database, settings: Settings, lane: JobLane) -> None:
    runner = JobRunner(db, settings, {})
    assert await runner.run_once(lane) is None
