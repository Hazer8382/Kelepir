"""Regression tests for the 2026-11-29 review findings owned by DB.

- robustness MAJOR 2 (repo part): job lease (touch_job / keep_job_lease) and
  reset_running_jobs(stale_before=...) that leaves live jobs of another process alone.
- robustness MINOR 9: enqueue_job(requeue=True) starts a fresh job (attempts 0, no result).
- robustness MINOR 13 (repo part): fail_exhausted_jobs breaks the crash loop.
- rules-spec M6 (contract part): a price-less observation does not hide the known cash price.
"""

from __future__ import annotations

import asyncio
import os
import subprocess
import sys
from datetime import timedelta
from pathlib import Path

import pytest

from kelepir.core.enums import Channel, JobKind, JobLane, JobState, ListingSource, PriceStatus, Visibility
from kelepir.core.models import Listing, PriceInfo
from kelepir.core.timeutil import now, to_db
from kelepir.db import repo
from kelepir.db.connection import Database


async def _enqueue(db: Database, key: str, *, lane: JobLane = JobLane.A) -> int:
    job_id, created = await repo.enqueue_job(db, kind=JobKind.ANALYZE, lane=lane, idem_key=key)
    assert created
    return job_id


async def _updated_at(db: Database, job_id: int) -> str:
    return await db.fetchval("SELECT updated_at FROM job WHERE id = ?", (job_id,))


# =========================================================================== M6: latest price


def _corolla() -> Listing:
    return Listing(
        source=ListingSource.SAHIBINDEN, source_listing_id="123", visibility=Visibility.USER_SUBMITTED,
        make="Toyota", model="Corolla", model_year=2020, km=148000,
    )


async def test_priceless_observation_keeps_known_cash_price(db: Database) -> None:
    """The reviewer's probe: nakit 1,199,000, then a screenshot without a price (km only)."""
    lid = await repo.upsert_listing(db, _corolla())
    cash = PriceInfo(raw="1.199.000 TL", status=PriceStatus.NAKIT, amount=1_199_000, cash=1_199_000)
    t0 = now() - timedelta(hours=1)
    assert await repo.add_observation(db, lid, price=cash, km=148000, channel=Channel.CLI, observed_at=t0)
    # Status only (raw and cash NULL), as the pipeline passes it when no price text was read.
    assert await repo.add_observation(db, lid, price=PriceInfo(status=PriceStatus.BELIRSIZ), km=148500,
                                      channel=Channel.TELEGRAM, observed_at=t0 + timedelta(minutes=5))
    listing = await repo.get_listing(db, lid)
    assert listing is not None and listing.price is not None
    assert listing.price.status is PriceStatus.NAKIT
    assert listing.price.cash == 1_199_000 and listing.price.amount == 1_199_000
    assert listing.price.raw == "1.199.000 TL"
    # The km observation itself is still recorded.
    assert [o.km for o in await repo.get_observations(db, lid)] == [148000, 148500]

    # A later observation that did see a price wins as before (price cut, or a bait price).
    cut = PriceInfo(raw="1.150.000 TL", status=PriceStatus.NAKIT, amount=1_150_000, cash=1_150_000)
    await repo.add_observation(db, lid, price=cut, km=148500, channel=Channel.IMAP,
                               observed_at=t0 + timedelta(minutes=10))
    assert (await repo.get_listing(db, lid)).price.cash == 1_150_000  # type: ignore[union-attr]
    bait = PriceInfo(raw="250.000 TL peşin", status=PriceStatus.PESINAT)
    await repo.add_observation(db, lid, price=bait, km=148500, channel=Channel.IMAP,
                               observed_at=t0 + timedelta(minutes=15))
    latest = (await repo.get_listing(db, lid)).price  # type: ignore[union-attr]
    assert latest is not None and latest.status is PriceStatus.PESINAT and latest.cash is None


async def test_listing_with_only_priceless_observations_has_no_price(db: Database) -> None:
    lid = await repo.upsert_listing(db, _corolla())
    await repo.add_observation(db, lid, price=PriceInfo(status=PriceStatus.BELIRSIZ), km=148000,
                               channel=Channel.CLI)
    listing = await repo.get_listing(db, lid)
    assert listing is not None and listing.price is None  # F2 treats None like belirsiz


# =========================================================================== MINOR 9: requeue


async def test_requeue_after_failure_starts_fresh(db: Database) -> None:
    job_id = await _enqueue(db, "analyze:1:abc")
    claimed = await repo.claim_job(db, JobLane.A)
    assert claimed is not None and claimed.attempts == 1
    # Failed after the "fewer images" retry (what queue._on_retry_smaller stores).
    await repo.finish_job(db, job_id, state=JobState.FAILED, error="max_turns: tur sınırı",
                          result={"retries": {"smaller": 2}, "last_error": "max_turns", "fewer_images": True})
    failed = await repo.get_job(db, job_id)
    assert failed is not None and failed.finished_at is not None and failed.result is not None

    assert await repo.enqueue_job(db, kind=JobKind.ANALYZE, lane=JobLane.A, idem_key="analyze:1:abc",
                                  requeue=True, priority=5) == (job_id, True)
    fresh = await repo.get_job(db, job_id)
    assert fresh is not None
    assert fresh.state is JobState.PENDING and fresh.priority == 5
    assert fresh.attempts == 0 and fresh.result is None and fresh.error is None
    assert fresh.finished_at is None and fresh.park_until is None
    again = await repo.claim_job(db, JobLane.A)
    assert again is not None and again.id == job_id and again.attempts == 1
    assert not (again.result or {}).get("fewer_images")  # spec 7: the retry budget is back


async def test_requeue_parked_job_clears_retry_state(db: Database) -> None:
    job_id = await _enqueue(db, "analyze:2:abc")
    await repo.claim_job(db, JobLane.A)
    await repo.finish_job(db, job_id, state=JobState.PARKED, error="network: bağlantı",
                          result={"retries": {"transient": 3}}, park_until=now() + timedelta(minutes=15))
    await repo.enqueue_job(db, kind=JobKind.ANALYZE, lane=JobLane.A, idem_key="analyze:2:abc", requeue=True)
    job = await repo.get_job(db, job_id)
    assert job is not None and job.state is JobState.PENDING
    assert job.attempts == 0 and job.result is None and job.park_until is None


async def test_without_requeue_or_while_pending_nothing_is_reset(db: Database) -> None:
    job_id = await _enqueue(db, "analyze:3:abc")
    await repo.claim_job(db, JobLane.A)
    await repo.finish_job(db, job_id, state=JobState.FAILED, error="other: x",
                          result={"retries": {"other": 2}})
    assert await repo.enqueue_job(db, kind=JobKind.ANALYZE, lane=JobLane.A,
                                  idem_key="analyze:3:abc") == (job_id, False)
    job = await repo.get_job(db, job_id)
    assert job is not None and job.state is JobState.FAILED and job.attempts == 1 and job.result is not None

    # A pending job waiting for its "fewer images" retry keeps that state on requeue.
    pending_id = await _enqueue(db, "analyze:4:abc")
    await repo.claim_job(db, JobLane.A)
    await repo.finish_job(db, pending_id, state=JobState.PENDING, error="schema: x",
                          result={"retries": {"smaller": 1}, "fewer_images": True})
    assert await repo.enqueue_job(db, kind=JobKind.ANALYZE, lane=JobLane.A, idem_key="analyze:4:abc",
                                  requeue=True) == (pending_id, False)
    pending = await repo.get_job(db, pending_id)
    assert pending is not None and pending.attempts == 1 and (pending.result or {}).get("fewer_images")


# =========================================================================== MAJOR 2: lease


async def test_touch_job_refreshes_only_running_jobs(db: Database) -> None:
    t0 = now() - timedelta(minutes=10)
    job_id = await _enqueue(db, "analyze:5:abc")
    assert not await repo.touch_job(db, job_id)  # pending: no lease to refresh
    await repo.claim_job(db, JobLane.A, at=t0)
    assert await _updated_at(db, job_id) == to_db(t0)
    t1 = t0 + timedelta(seconds=30)
    assert await repo.touch_job(db, job_id, at=t1)
    assert await _updated_at(db, job_id) == to_db(t1)
    assert await repo.touch_job(db, job_id)  # default: now
    assert await _updated_at(db, job_id) > to_db(t1)
    await repo.finish_job(db, job_id, state=JobState.DONE, result={"ok": True})
    assert not await repo.touch_job(db, job_id)
    assert not await repo.touch_job(db, 999_999)


async def test_reset_running_jobs_stale_before_spares_live_jobs(db: Database) -> None:
    """Second instance / periodic sweep: only abandoned jobs go back to pending."""
    t_old = now() - timedelta(minutes=10)
    abandoned = await _enqueue(db, "analyze:6:abc", lane=JobLane.A)
    live = await _enqueue(db, "analyze:7:abc", lane=JobLane.U)
    waiting = await _enqueue(db, "analyze:8:abc", lane=JobLane.A)
    await repo.claim_job(db, JobLane.A, at=t_old)  # abandoned (lowest id first)
    await repo.claim_job(db, JobLane.U, at=t_old)  # live, but its owner keeps the lease fresh
    assert await repo.touch_job(db, live)

    cutoff = repo.job_lease_cutoff()
    assert now() - timedelta(seconds=repo.JOB_LEASE_TIMEOUT_S + 5) < cutoff < now()
    assert await repo.reset_running_jobs(db, stale_before=cutoff) == 1
    assert (await repo.get_job(db, abandoned)).state is JobState.PENDING  # type: ignore[union-attr]
    assert (await repo.get_job(db, live)).state is JobState.RUNNING  # type: ignore[union-attr]
    assert (await repo.get_job(db, waiting)).state is JobState.PENDING  # type: ignore[union-attr]
    # A second sweep finds nothing new.
    assert await repo.reset_running_jobs(db, stale_before=repo.job_lease_cutoff()) == 0

    # Without stale_before the old startup behaviour stays: every running job is reset.
    assert await repo.reset_running_jobs(db) == 1
    assert (await repo.get_job(db, live)).state is JobState.PENDING  # type: ignore[union-attr]


_LEASE_OWNER = """
import asyncio, sys
from pathlib import Path
from kelepir.core.enums import JobLane
from kelepir.db import repo
from kelepir.db.connection import Database

async def main() -> None:
    db = await Database.connect(Path(sys.argv[1]), run_migrations=False)
    try:
        job = await repo.claim_job(db, JobLane.A)
        print(job.id, flush=True)
        for _ in range(400):  # at most ~20 s, then exit by itself
            await repo.touch_job(db, job.id)
            await asyncio.sleep(0.05)
    finally:
        await db.close()

asyncio.run(main())
"""


async def test_lease_protects_a_job_another_process_is_running(tmp_path: Path) -> None:
    """Two processes on one DB: a sweep spares the live owner's job and resets it once the
    owner is killed (abrupt exit, as closing the console window)."""
    db_path = tmp_path / "shared.db"
    db = await Database.connect(db_path)
    job_id = await _enqueue(db, "analyze:lease:abc")  # before the owner starts and claims it
    src = str(Path(__file__).resolve().parents[1] / "src")
    env = {**os.environ, "PYTHONPATH": src + os.pathsep + os.environ.get("PYTHONPATH", "")}
    proc = subprocess.Popen([sys.executable, "-c", _LEASE_OWNER, str(db_path)], stdout=subprocess.PIPE,
                            text=True, env=env)
    try:
        assert proc.stdout is not None
        line = await asyncio.wait_for(asyncio.to_thread(proc.stdout.readline), 30)
        assert int(line) == job_id
        await asyncio.sleep(0.5)
        window = timedelta(seconds=2)
        assert await repo.fail_exhausted_jobs(db, 1, stale_before=now() - window) == []
        assert await repo.reset_running_jobs(db, stale_before=now() - window) == 0
        assert (await repo.get_job(db, job_id)).state is JobState.RUNNING  # type: ignore[union-attr]

        proc.kill()
        await asyncio.to_thread(proc.wait, 30)
        await asyncio.sleep(2.5)  # the lease runs out
        assert await repo.reset_running_jobs(db, stale_before=now() - window) == 1
        assert (await repo.get_job(db, job_id)).state is JobState.PENDING  # type: ignore[union-attr]
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait(30)
        if proc.stdout is not None:
            proc.stdout.close()
        await db.close()


async def test_job_lease_cutoff_custom_timeout() -> None:
    at = now()
    assert repo.job_lease_cutoff(at) == at - timedelta(seconds=repo.JOB_LEASE_TIMEOUT_S)
    assert repo.job_lease_cutoff(at, timeout_s=5) == at - timedelta(seconds=5)
    assert repo.JOB_LEASE_REFRESH_S < repo.JOB_LEASE_TIMEOUT_S


async def test_keep_job_lease_refreshes_while_body_runs(db: Database) -> None:
    t0 = now() - timedelta(minutes=10)
    job_id = await _enqueue(db, "analyze:9:abc")
    await repo.claim_job(db, JobLane.A, at=t0)
    async with repo.keep_job_lease(db, job_id, interval_s=0.02):
        await asyncio.sleep(0.15)
        assert await _updated_at(db, job_id) > to_db(t0 + timedelta(minutes=9))
    assert not [t for t in asyncio.all_tasks() if t.get_name().startswith("kelepir-job-lease-")]
    # The refreshed job is not stale, so a sweep leaves it running.
    assert await repo.reset_running_jobs(db, stale_before=repo.job_lease_cutoff()) == 0


async def test_keep_job_lease_stops_when_job_finished_and_on_errors(db: Database) -> None:
    job_id = await _enqueue(db, "analyze:10:abc")
    await repo.claim_job(db, JobLane.A)
    async with repo.keep_job_lease(db, job_id, interval_s=0.01):
        await repo.finish_job(db, job_id, state=JobState.DONE, result={})
        await asyncio.sleep(0.05)  # the refresher sees "not running" and ends by itself
    job = await repo.get_job(db, job_id)
    assert job is not None and job.state is JobState.DONE

    other = await _enqueue(db, "analyze:11:abc")
    await repo.claim_job(db, JobLane.A)
    with pytest.raises(RuntimeError, match="boom"):
        async with repo.keep_job_lease(db, other, interval_s=0.01):
            raise RuntimeError("boom")
    assert not [t for t in asyncio.all_tasks() if t.get_name().startswith("kelepir-job-lease-")]
    with pytest.raises(ValueError):
        async with repo.keep_job_lease(db, other, interval_s=0):
            pass


async def test_keep_job_lease_propagates_cancellation(db: Database) -> None:
    job_id = await _enqueue(db, "analyze:12:abc")
    await repo.claim_job(db, JobLane.A)
    entered = asyncio.Event()

    async def _runner() -> None:
        async with repo.keep_job_lease(db, job_id, interval_s=0.01):
            entered.set()
            await asyncio.sleep(30)

    task = asyncio.create_task(_runner())
    await entered.wait()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    await asyncio.sleep(0)
    assert not [t for t in asyncio.all_tasks() if t.get_name().startswith("kelepir-job-lease-")]


# =========================================================================== MINOR 13: attempts cap


async def test_fail_exhausted_jobs_breaks_the_crash_loop(db: Database) -> None:
    """A job that kills the process: claimed, crash, restart ... failed at the third restart."""
    crasher = await _enqueue(db, "analyze:13:abc")
    for expected_attempts in (1, 2, 3):
        job = await repo.claim_job(db, JobLane.A)
        assert job is not None and job.id == crasher and job.attempts == expected_attempts
        # crash -> next start: exhausted jobs fail first, then the rest is reset
        failed = await repo.fail_exhausted_jobs(db, max_attempts=3)
        reset = await repo.reset_running_jobs(db)
        if expected_attempts < 3:
            assert failed == [] and reset == 1
        else:
            assert failed == [crasher] and reset == 0
    job = await repo.get_job(db, crasher)
    assert job is not None and job.state is JobState.FAILED and job.finished_at is not None
    assert job.error is not None and job.error.startswith("other: 3. denemede de yarıda kaldı")
    assert await repo.claim_job(db, JobLane.A) is None  # the loop is broken
    # "Yeniden analiz" still works and starts with a clean slate.
    await repo.enqueue_job(db, kind=JobKind.ANALYZE, lane=JobLane.A, idem_key="analyze:13:abc", requeue=True)
    assert (await repo.claim_job(db, JobLane.A)).attempts == 1  # type: ignore[union-attr]


async def test_fail_exhausted_jobs_only_touches_running_exhausted_stale_jobs(db: Database) -> None:
    t_old = now() - timedelta(minutes=10)
    young = await _enqueue(db, "analyze:14:abc")
    await repo.claim_job(db, JobLane.A)  # running, attempts 1
    pending_old = await _enqueue(db, "analyze:15:abc")
    await db.execute("UPDATE job SET attempts = 5 WHERE id = ?", (pending_old,))  # pending, not running
    live = await _enqueue(db, "analyze:16:abc", lane=JobLane.U)
    stale = await _enqueue(db, "analyze:17:abc", lane=JobLane.U)
    await repo.claim_job(db, JobLane.U, at=t_old)  # live
    await repo.claim_job(db, JobLane.U, at=t_old)  # stale
    await db.execute("UPDATE job SET attempts = 4 WHERE id IN (?, ?)", (live, stale))
    assert await repo.touch_job(db, live)  # another process holds its lease

    cutoff = repo.job_lease_cutoff()
    assert await repo.fail_exhausted_jobs(db, 3, stale_before=cutoff, error="other: özel") == [stale]
    stale_job = await repo.get_job(db, stale)
    assert stale_job is not None and stale_job.state is JobState.FAILED and stale_job.error == "other: özel"
    assert (await repo.get_job(db, live)).state is JobState.RUNNING  # type: ignore[union-attr]
    assert (await repo.get_job(db, young)).state is JobState.RUNNING  # type: ignore[union-attr]
    assert (await repo.get_job(db, pending_old)).state is JobState.PENDING  # type: ignore[union-attr]
    # Without stale_before every running exhausted job fails (the live one too) -> callers pass it.
    assert await repo.fail_exhausted_jobs(db, 3) == [live]
    assert await repo.fail_exhausted_jobs(db, 1) == [young]
    with pytest.raises(ValueError):
        await repo.fail_exhausted_jobs(db, 0)
