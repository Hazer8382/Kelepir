"""JobRunner keeps the job lease itself (fix-swarm DB/PIPE item for ai/queue.py): a stale-job
sweep must never take a job that a live runner is still executing, also when the runner was built
outside app.main (scripts, tests, run_job)."""

from __future__ import annotations

import asyncio
from typing import Any

from kelepir.ai.queue import JobRunner, enqueue
from kelepir.config.settings import Settings
from kelepir.core.enums import JobKind, JobLane, JobState
from kelepir.core.models import Job
from kelepir.db import repo
from kelepir.db.connection import Database


async def test_running_job_lease_is_refreshed_by_the_runner(db: Database, settings: Settings) -> None:
    seen: list[str] = []

    async def handler(job: Job) -> dict[str, Any]:
        first = await db.fetchval("SELECT updated_at FROM job WHERE id = ?", (job.id,))
        await asyncio.sleep(1.2)
        later = await db.fetchval("SELECT updated_at FROM job WHERE id = ?", (job.id,))
        seen.extend([str(first), str(later)])
        # A sweep whose cutoff lies after the claim (1.2 s ago) would take an un-leased job; the
        # live job's fresh lease keeps it.
        reset = await repo.reset_running_jobs(db, stale_before=repo.job_lease_cutoff(timeout_s=0.8))
        seen.append(str(reset))
        return {"ok": True}

    runner = JobRunner(db, settings, {JobKind.ANALYZE: handler}, lease_interval_s=0.05)
    job_id, _created = await enqueue(db, kind=JobKind.ANALYZE, lane=JobLane.U, listing_id=None, content_hash="x")
    done = await runner.run_once(JobLane.U)
    assert done is not None and done.id == job_id and done.state is JobState.DONE
    first, later, reset = seen
    assert later > first  # touch_job ran while the handler worked
    assert reset == "0"
