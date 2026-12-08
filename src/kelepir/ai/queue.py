"""Persistent job queue with lanes and caps (spec 2, 7). Owner: E (ai).

Two lanes: U (user submissions/replies) and A (automatic); max 2 concurrent claude processes.
Idempotency key = listing + content hash. Priorities: user lane first; then ALINIR/ARA
candidates; then others (lower value runs first). Caps: automatic <= settings.claude.caps
.auto_daily_cap per day; user lane rate limited (user_hourly) but not capped. Usage-limit error ->
park lane A (app_state), alert once, probe every 30 min. On startup, ``running`` jobs that were
already claimed :data:`MAX_JOB_ATTEMPTS` times are failed (a job that kills the process must not
crash the app in a loop), the rest go back to pending (``repo.reset_running_jobs``).
Uses kelepir.db.repo enqueue_job/claim_job/finish_job/count_jobs.

Error handling per job (claude_cli error classes):

- usage limit -> lane A parked until the next probe (``queue.lane_A.parked``), the job parked;
  a tiny test call every ``usage_limit_probe_min`` (only while work is waiting) unparks it. The
  user lane keeps running; a user job that hits the limit is parked until the probe succeeds.
- auth / binary not found -> every lane paused (``queue.paused``), the job back to pending,
  alert once; probed the same way, so the queue resumes by itself after the user logs in again
  (or via :func:`resume_all` from the panel).
- max turns / schema / timeout -> one retry with ``job.result['fewer_images'] = True``
  (:func:`job_wants_fewer_images`), then failed.
- overloaded / network -> parked with backoff 1, 5, 15, 30 min, then failed.
- anything else -> one retry after a minute, then failed.

Every claude call made inside a handler is recorded against the job (``claude_cli.run_context``);
the compact permission denials of those calls are kept in the job result
(``result['permission_denials']``). While a handler runs, the runner refreshes the job's lease
(``repo.keep_job_lease``), so a stale-job sweep never takes a job a live process is running, also
for runners built outside ``app.main`` (scripts, ``run_job``); a second refresher (``app.runtime
.leased``) is harmless.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import weakref
from collections.abc import Awaitable, Callable, Mapping
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from kelepir.ai import claude_cli
from kelepir.ai.claude_cli import (
    ClaudeAuthError,
    ClaudeError,
    ClaudeMaxTurnsError,
    ClaudeNotFoundError,
    ClaudeResult,
    ClaudeSchemaError,
    ClaudeTimeoutError,
    ClaudeTransientError,
    ClaudeUsageLimitError,
)
from kelepir.config.loader import resolve_paths
from kelepir.config.settings import Settings
from kelepir.core.enums import Category, JobKind, JobLane, JobState
from kelepir.core.models import Job
from kelepir.core.timeutil import from_db, now, start_of_day, to_db
from kelepir.db import repo
from kelepir.db.connection import Database

logger = logging.getLogger(__name__)

JobHandler = Callable[[Job], Awaitable[dict[str, Any]]]
AlertHandler = Callable[[str, str], Awaitable[None]]
FailedHandler = Callable[[Job], Awaitable[None]]  # U24: a job that will not run again (outage fallback)
ProbeFunc = Callable[[], Awaitable[ClaudeResult]]

PRIORITY_USER = 10
PRIORITY_FAVOURITE = 20  # U24: favourites > P1 > P2 > the rest, newest first inside a priority
PRIORITY_CANDIDATE = 30  # = P1
PRIORITY_P2 = 40
PRIORITY_DEFAULT = 50
STOCK_PRIORITY_OFFSET = 4  # a corporate source's current stock after the new listings of its tier

STATE_LANE_A_PARKED = "queue.lane_A.parked"
STATE_PAUSED = "queue.paused"

TRANSIENT_BACKOFF_S: tuple[int, ...] = (60, 300, 900, 1800)
OTHER_RETRY_DELAY_S = 60
MAX_SMALLER_RETRIES = 1
MAX_OTHER_RETRIES = 1
MAX_JOB_ATTEMPTS = 3  # a job still 'running' at startup after this many claims is failed
USAGE_ERROR_PREFIX = f"{ClaudeUsageLimitError.error_class}:"
# Kinds that consume subscription quota (the daily test/probe call does not count).
COUNTED_KINDS: tuple[JobKind, ...] = (JobKind.EXTRACT, JobKind.ANALYZE, JobKind.MODEL_RESEARCH)

ALERT_USAGE_LIMIT = (
    "Claude kullanım limiti doldu: otomatik analizler (şerit A) durduruldu. "
    "Limit açılınca otomatik devam edecek (30 dakikada bir kontrol)."
)
ALERT_PAUSED_SUFFIX = " Tüm Claude analizleri durduruldu; düzelince kendiliğinden devam eder."
ALERT_RESUMED = "Claude yeniden çalışıyor; bekleyen analizler devam ediyor."
ALERT_EXHAUSTED = (
    "{n} Claude işi 3 kez yarıda kaldığı için iptal edildi (uygulama kapanmış ya da çökmüş olabilir). "
    "Gerekirse ilan sayfasından 'Yeniden analiz' deyin."
)

_RUNNERS: weakref.WeakSet[JobRunner] = weakref.WeakSet()


def make_idem_key(kind: JobKind, listing_id: int | None, content_hash: str) -> str:
    """Idempotency key, e.g. ``analyze:42:<sha256>``."""
    return f"{JobKind(kind).value}:{listing_id if listing_id is not None else '-'}:{content_hash}"


def default_priority(lane: JobLane, category: Category | None = None) -> int:
    """User lane first; then ALINIR/ARA/RİSKLİ UCUZ candidates; then the rest."""
    if JobLane(lane) is JobLane.U:
        return PRIORITY_USER
    if category in (Category.ALINIR, Category.ARA, Category.RISKLI_UCUZ):
        return PRIORITY_CANDIDATE
    return PRIORITY_DEFAULT


def ai_priority(tier: str | None, *, favourite: bool = False, stock: bool = False) -> int:
    """Lane A priority of the automatic AI decision (U24): favourites > P1 > P2 > P3/P4, a listing of
    a corporate source's current stock after the new listings of its group; the runner takes the
    newest job first inside a priority (``repo.claim_job(newest_first=True)``)."""
    if favourite:
        base = PRIORITY_FAVOURITE
    elif str(tier or "") == "P1":
        base = PRIORITY_CANDIDATE
    elif str(tier or "") == "P2":
        base = PRIORITY_P2
    else:
        base = PRIORITY_DEFAULT
    return base + (STOCK_PRIORITY_OFFSET if stock else 0)


def _notify_runners(lane: JobLane | None) -> None:
    for runner in list(_RUNNERS):
        runner.wake(lane)


def wake_runners(lane: JobLane | None = None) -> None:
    """Wake the idle workers of ``lane`` (every lane when None), e.g. after a job moved lanes."""
    _notify_runners(JobLane(lane) if lane is not None else None)


async def enqueue(
    db: Database,
    *,
    kind: JobKind,
    lane: JobLane,
    listing_id: int | None,
    content_hash: str,
    priority: int = PRIORITY_DEFAULT,
    payload: Mapping[str, Any] | None = None,
    requeue: bool = False,
) -> tuple[int, bool]:
    """Enqueue idempotently (wraps repo.enqueue_job). Returns ``(job_id, created)``."""
    job_id, created = await repo.enqueue_job(
        db,
        kind=JobKind(kind),
        lane=JobLane(lane),
        idem_key=make_idem_key(kind, listing_id, content_hash),
        listing_id=listing_id,
        priority=priority,
        payload=dict(payload) if payload else None,
        requeue=requeue,
    )
    if created:
        _notify_runners(JobLane(lane))
    return job_id, created


def job_wants_fewer_images(job: Job) -> bool:
    """True when the previous attempt hit max turns / schema / timeout (retry with fewer images)."""
    return bool((job.result or {}).get("fewer_images"))


# =========================================================================== lane state


def _due(value: Any, at: datetime) -> bool:
    when = from_db(value) if isinstance(value, str) else None
    return when is None or when <= at


async def lane_a_parked(db: Database) -> dict[str, Any] | None:
    """Parking record of lane A (usage limit) or None."""
    value = await repo.get_state(db, STATE_LANE_A_PARKED)
    return value if isinstance(value, dict) else None


async def paused_state(db: Database) -> dict[str, Any] | None:
    """Pause record of all lanes (auth / binary missing) or None."""
    value = await repo.get_state(db, STATE_PAUSED)
    return value if isinstance(value, dict) else None


async def park_lane_a(db: Database, *, until: datetime, reason: str, message: str, at: datetime | None = None) -> bool:
    """Park (or extend the parking of) lane A. Returns True if it was not parked before."""
    existing = await lane_a_parked(db)
    await repo.set_state(
        db,
        STATE_LANE_A_PARKED,
        {
            "since": existing.get("since") if existing else to_db(at or now()),
            "until": to_db(until),
            "reason": reason,
            "message": message,
        },
    )
    return existing is None


async def unpark_lane_a(db: Database) -> bool:
    return await repo.delete_state(db, STATE_LANE_A_PARKED)


async def pause_all(
    db: Database, *, reason: str, message: str, next_probe: datetime, at: datetime | None = None
) -> bool:
    """Pause every lane (auth error, missing binary). Returns True if it was not paused before."""
    existing = await paused_state(db)
    await repo.set_state(
        db,
        STATE_PAUSED,
        {
            "since": existing.get("since") if existing else to_db(at or now()),
            "next_probe": to_db(next_probe),
            "reason": reason,
            "message": message,
        },
    )
    return existing is None


async def resume_all(db: Database) -> bool:
    """Lift a pause (panel 'Devam' button / Telegram /devam). Returns True if it was paused."""
    resumed = await repo.delete_state(db, STATE_PAUSED)
    if resumed:
        _notify_runners(None)
    return resumed


async def auto_jobs_started_today(db: Database, *, at: datetime | None = None) -> int:
    return await repo.count_jobs(db, lane=JobLane.A, kinds=COUNTED_KINDS, started_since=start_of_day(at))


async def auto_lane_allowed(db: Database, settings: Settings, *, at: datetime | None = None) -> bool:
    """False when lane A is parked (usage limit) or today's automatic cap is reached."""
    if await paused_state(db) is not None or await lane_a_parked(db) is not None:
        return False
    return await auto_jobs_started_today(db, at=at) < settings.claude.caps.auto_daily_cap


async def queue_status(db: Database, settings: Settings, *, at: datetime | None = None) -> dict[str, Any]:
    """Counts and states for the Durum page / health (read-only)."""
    ts = at or now()
    rows = await db.fetchall("SELECT lane, state, COUNT(*) AS n FROM job GROUP BY lane, state")
    counts: dict[str, dict[str, int]] = {}
    for row in rows:
        counts.setdefault(row["state"], {})[row["lane"]] = int(row["n"])
    since = to_db(ts - timedelta(hours=24))
    failed_24h = await db.fetchval(
        "SELECT COUNT(*) FROM job WHERE state = 'failed' AND updated_at >= ?", (since,), default=0
    )
    runs_24h = await db.fetchval("SELECT COUNT(*) FROM claude_run WHERE started_at >= ?", (since,), default=0)
    return {
        "counts": counts,
        "auto_today": await auto_jobs_started_today(db, at=ts),
        "auto_cap": settings.claude.caps.auto_daily_cap,
        "user_hourly_cap": settings.claude.caps.user_hourly,
        "lane_a_parked": await lane_a_parked(db),
        "paused": await paused_state(db),
        "failed_24h": int(failed_24h or 0),
        "claude_runs_24h": int(runs_24h or 0),
        "credential_expires_at": await repo.get_state(db, claude_cli.STATE_CREDENTIAL_EXPIRES),
        "last_run": await repo.get_state(db, claude_cli.STATE_LAST_RUN),
    }


# =========================================================================== runner


class JobRunner:
    """Runs lane workers until stopped. ``handlers`` map a job kind to its coroutine.

    Workers: ``max(1, max_concurrent - 1)`` for lane U and one for lane A, sharing a semaphore
    of ``settings.claude.max_concurrent`` (2 by default: one per lane). Optional: ``on_alert``
    (kind, Turkish text) for Telegram/panel alerts, ``probe`` (default: claude test call in
    ``probe_workdir``), ``clock`` (tests), ``poll_interval_s``, ``stop_grace_s``, ``ai_enabled``
    (decisions.md U34: while it returns False no job is claimed and nothing is probed; the queued jobs
    stay pending - not failed - and run once the AI is switched on again).
    """

    def __init__(
        self,
        db: Database,
        settings: Settings,
        handlers: Mapping[JobKind, JobHandler],
        *,
        on_alert: AlertHandler | None = None,
        probe: ProbeFunc | None = None,
        probe_workdir: Path | None = None,
        clock: Callable[[], datetime] | None = None,
        poll_interval_s: float = 5.0,
        stop_grace_s: float = 10.0,
        lease_interval_s: float = repo.JOB_LEASE_REFRESH_S,
        on_failed: FailedHandler | None = None,
        ai_enabled: Callable[[], bool] | None = None,
    ) -> None:
        self.db = db
        self.settings = settings
        self.handlers = dict(handlers)
        self.on_alert = on_alert
        self.on_failed = on_failed
        # U34: read before every claim; False (ai.provider: none) = no job is taken, the queued ones wait
        self.ai_enabled = ai_enabled
        self.poll_interval_s = poll_interval_s
        self.stop_grace_s = stop_grace_s
        self.lease_interval_s = lease_interval_s
        self._probe_fn = probe
        self._probe_workdir = probe_workdir
        self._clock = clock or now
        self._tasks: list[asyncio.Task[None]] = []
        self._events: dict[JobLane, asyncio.Event] = {}
        self._sem: asyncio.Semaphore | None = None
        self._probe_lock: asyncio.Lock | None = None
        self._loop: asyncio.AbstractEventLoop | None = None
        self._stopping = False

    # ------------------------------------------------------------------ lifecycle

    @property
    def running(self) -> bool:
        return bool(self._tasks) and not self._stopping

    def _ensure_primitives(self) -> None:
        if self._sem is None:
            self._sem = asyncio.Semaphore(self.settings.claude.max_concurrent)
            self._probe_lock = asyncio.Lock()
            self._events = {JobLane.U: asyncio.Event(), JobLane.A: asyncio.Event()}
            self._loop = asyncio.get_running_loop()

    async def start(self) -> None:
        """Recover running jobs, then start one worker task per lane.

        The caller owns the data folder (instance lock), so every ``running`` job is left over
        from a stopped or crashed process: those already claimed :data:`MAX_JOB_ATTEMPTS` times
        are failed (and reported once) instead of being retried, the rest go back to pending.
        """
        if self._tasks:
            return
        self._stopping = False
        self._ensure_primitives()
        failed = await repo.fail_exhausted_jobs(self.db, MAX_JOB_ATTEMPTS)
        if failed:
            logger.warning("claude queue: job(s) %s interrupted %d times; failed instead of retried",
                           failed, MAX_JOB_ATTEMPTS)
            await self._alert("exhausted", ALERT_EXHAUSTED.format(n=len(failed)))
        reset = await repo.reset_running_jobs(self.db)
        if reset:
            logger.info("claude queue: %d interrupted job(s) back to pending", reset)
        _RUNNERS.add(self)
        lanes = [JobLane.U] * max(1, self.settings.claude.max_concurrent - 1) + [JobLane.A]
        for idx, lane in enumerate(lanes):
            self._tasks.append(asyncio.create_task(self._worker(lane), name=f"kelepir-claude-{lane.value}-{idx}"))

    async def stop(self) -> None:
        """Stop workers gracefully (running claude processes are killed after a grace period)."""
        self._stopping = True
        self.wake()
        tasks, self._tasks = self._tasks, []
        if tasks:
            _done, pending = await asyncio.wait(tasks, timeout=self.stop_grace_s)
            for task in pending:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
        _RUNNERS.discard(self)

    def wake(self, lane: JobLane | None = None) -> None:
        """Wake idle workers (called by :func:`enqueue`); safe from other threads."""
        loop = self._loop
        if loop is None or loop.is_closed():
            return

        def _set() -> None:
            for key, event in self._events.items():
                if lane is None or key is lane:
                    event.set()

        try:
            running = asyncio.get_running_loop()
        except RuntimeError:
            running = None
        if running is loop:
            _set()
        else:
            loop.call_soon_threadsafe(_set)

    async def run_once(self, lane: JobLane) -> Job | None:
        """Claim and run at most one job of ``lane`` (test helper); returns the job or None."""
        self._ensure_primitives()
        lane = JobLane(lane)
        if not await self._gates_open(lane):
            return None
        assert self._sem is not None
        async with self._sem:
            job = await repo.claim_job(self.db, lane, at=self._clock(), newest_first=lane is JobLane.A)
            if job is None:
                return None
            await self._execute(job)
        return await repo.get_job(self.db, job.id)

    async def run_job(self, job_id: int) -> Job | None:
        """Run one specific job now with the normal error handling (e.g. ``kelepir analiz --derin``
        without a running panel). Lane gates (pause, caps) are not checked; returns the job
        afterwards, or None when it could not be claimed (missing, running or finished)."""
        self._ensure_primitives()
        assert self._sem is not None
        async with self._sem:
            job = await repo.claim_job_by_id(self.db, job_id, at=self._clock())
            if job is None:
                return None
            await self._execute(job)
        return await repo.get_job(self.db, job.id)

    # ------------------------------------------------------------------ worker

    async def _worker(self, lane: JobLane) -> None:
        assert self._sem is not None
        while not self._stopping:
            try:
                if await self._gates_open(lane) and await self._has_eligible(lane):
                    async with self._sem:
                        if self._stopping:
                            break
                        job = await repo.claim_job(self.db, lane, at=self._clock(), newest_first=lane is JobLane.A)
                        if job is not None:
                            await self._execute(job)
                            continue
                await self._idle(lane)
            except asyncio.CancelledError:
                raise
            except Exception:
                logger.exception("claude queue worker (%s) error", lane.value)
                await self._idle(lane)

    async def _idle(self, lane: JobLane) -> None:
        event = self._events.get(lane)
        if event is None:
            await asyncio.sleep(self.poll_interval_s)
            return
        with contextlib.suppress(TimeoutError):
            await asyncio.wait_for(event.wait(), self.poll_interval_s)
        event.clear()

    async def _has_eligible(self, lane: JobLane) -> bool:
        found = await self.db.fetchval(
            "SELECT 1 FROM job WHERE lane = ? AND (state = 'pending' OR (state = 'parked' "
            "AND park_until IS NOT NULL AND park_until <= ?)) LIMIT 1",
            (lane.value, to_db(self._clock())),
        )
        return found is not None

    async def _work_waiting(self) -> bool:
        found = await self.db.fetchval(
            "SELECT 1 FROM job WHERE state = 'pending' OR (state = 'parked' AND error LIKE ?) LIMIT 1",
            (f"{USAGE_ERROR_PREFIX}%",),
        )
        return found is not None

    def _ai_off(self) -> bool:
        """U34: the AI is switched off (``ai.provider: none``): every lane stays closed, no probe."""
        if self.ai_enabled is None:
            return False
        try:
            return not self.ai_enabled()
        except Exception:  # noqa: BLE001 - an unreadable switch must not stop the queue
            logger.warning("AI switch unreadable; queue runs", exc_info=True)
            return False

    async def _gates_open(self, lane: JobLane) -> bool:
        if self._ai_off():
            return False
        at = self._clock()
        paused = await paused_state(self.db)
        if paused is not None:
            if _due(paused.get("next_probe"), at) and await self._work_waiting():
                await self._run_probe()
            if await paused_state(self.db) is not None:
                return False
        if lane is JobLane.A:
            parked = await lane_a_parked(self.db)
            if parked is not None:
                if _due(parked.get("until"), at) and await self._work_waiting():
                    await self._run_probe()
                if await lane_a_parked(self.db) is not None:
                    return False
            return await auto_jobs_started_today(self.db, at=at) < self.settings.claude.caps.auto_daily_cap
        recent = await repo.count_jobs(
            self.db, lane=JobLane.U, kinds=COUNTED_KINDS, started_since=at - timedelta(hours=1)
        )
        return recent < self.settings.claude.caps.user_hourly

    # ------------------------------------------------------------------ probing

    def _probe_interval(self) -> timedelta:
        return timedelta(minutes=self.settings.claude.usage_limit_probe_min)

    async def _probe(self) -> ClaudeResult:
        if self._probe_fn is not None:
            return await self._probe_fn()
        workdir = self._probe_workdir or resolve_paths(self.settings).analiz_dir / "_test"
        return await claude_cli.test_call(self.settings, workdir=workdir, db=self.db)

    async def _run_probe(self) -> None:
        assert self._probe_lock is not None
        async with self._probe_lock:
            at = self._clock()
            paused = await paused_state(self.db)
            parked = await lane_a_parked(self.db)
            due = (paused is not None and _due(paused.get("next_probe"), at)) or (
                parked is not None and _due(parked.get("until"), at)
            )
            if not due:
                return  # another worker probed meanwhile
            next_at = at + self._probe_interval()
            try:
                await self._probe()
            except ClaudeUsageLimitError as exc:
                if paused is not None:
                    await resume_all(self.db)  # the login works again; only the quota is exhausted
                await park_lane_a(self.db, until=next_at, reason=exc.error_class, message=exc.message, at=at)
                logger.info("claude probe: usage limit still active, next probe %s", to_db(next_at))
            except (ClaudeAuthError, ClaudeNotFoundError) as exc:
                await pause_all(self.db, reason=exc.error_class, message=exc.message, next_probe=next_at, at=at)
                if parked is not None:
                    await park_lane_a(self.db, until=next_at, reason=parked.get("reason", "usage_limit"),
                                      message=parked.get("message", ""), at=at)
            except Exception as exc:  # transient/other: keep the state, try again later
                logger.warning("claude probe failed: %s", exc)
                if paused is not None:
                    await pause_all(self.db, reason=paused.get("reason", "auth"),
                                    message=paused.get("message", ""), next_probe=next_at, at=at)
                if parked is not None:
                    await park_lane_a(self.db, until=next_at, reason=parked.get("reason", "usage_limit"),
                                      message=parked.get("message", ""), at=at)
            else:
                was_paused = await resume_all(self.db)
                was_parked = await unpark_lane_a(self.db)
                await self._release_usage_parked()
                if was_paused or was_parked:
                    await self._alert("resumed", ALERT_RESUMED)

    async def _release_usage_parked(self) -> None:
        rows = await self.db.fetchall(
            "SELECT id FROM job WHERE state = 'parked' AND error LIKE ?", (f"{USAGE_ERROR_PREFIX}%",)
        )
        for row in rows:
            await repo.finish_job(self.db, row["id"], state=JobState.PENDING)
        if rows:
            self.wake()

    # ------------------------------------------------------------------ execution

    async def _alert(self, kind: str, text: str) -> None:
        logger.warning("claude queue alert (%s): %s", kind, text)
        if self.on_alert is None:
            return
        try:
            await self.on_alert(kind, text)
        except Exception:
            logger.exception("alert handler failed")

    async def _failed(self, job: Job) -> None:
        """Tell the owner that a job will not run again (U24: the pipeline shows a rule-clear ✅ meanwhile)."""
        if self.on_failed is None:
            return
        try:
            await self.on_failed(job)
        except Exception:
            logger.exception("failed-job handler raised for job %s", job.id)

    async def _execute(self, job: Job) -> None:
        kind = JobKind(job.kind)
        handler = self.handlers.get(kind)
        if handler is None:
            await repo.finish_job(self.db, job.id, state=JobState.FAILED,
                                  error=f"other: '{kind.value}' işi için işleyici tanımlı değil")
            return
        retries: dict[str, int] = dict((job.result or {}).get("retries") or {})
        denials: list[dict[str, Any]] = []  # filled by run_claude for every call of this job
        try:
            with claude_cli.run_context(self.db, job_id=job.id, lane=JobLane(job.lane), denials=denials):
                async with repo.keep_job_lease(self.db, job.id, interval_s=self.lease_interval_s):
                    result = await handler(job)
        except asyncio.CancelledError:
            with contextlib.suppress(Exception):
                await repo.finish_job(self.db, job.id, state=JobState.PENDING, error="other: kapatma sırasında kesildi")
            raise
        except ClaudeUsageLimitError as exc:
            await self._on_usage_limit(job, exc, retries, denials)
        except (ClaudeAuthError, ClaudeNotFoundError) as exc:
            await self._on_pause(job, exc, denials)
        except (ClaudeMaxTurnsError, ClaudeSchemaError, ClaudeTimeoutError) as exc:
            await self._on_retry_smaller(job, exc, retries, denials)
        except ClaudeTransientError as exc:
            await self._on_transient(job, exc, retries, denials)
        except ClaudeError as exc:
            await self._on_other(job, exc.summary(), retries, denials)
        except Exception as exc:
            logger.exception("claude job %s (%s) failed", job.id, kind.value)
            await self._on_other(job, f"other: {type(exc).__name__}: {exc}", retries, denials)
        else:
            payload = result if isinstance(result, dict) else {"value": result}
            await repo.finish_job(self.db, job.id, state=JobState.DONE, result=_with_denials(payload, denials))

    async def _on_usage_limit(
        self, job: Job, exc: ClaudeUsageLimitError, retries: dict[str, int], denials: list[dict[str, Any]]
    ) -> None:
        at = self._clock()
        until = at + self._probe_interval()
        newly = await park_lane_a(self.db, until=until, reason=exc.error_class, message=exc.message, at=at)
        await repo.finish_job(
            self.db,
            job.id,
            state=JobState.PARKED,
            park_until=until,
            error=exc.summary(),
            result=_with_denials({"retries": retries, "last_error": exc.error_class}, denials),
        )
        if newly:
            await self._alert(exc.error_class, ALERT_USAGE_LIMIT)

    async def _on_pause(self, job: Job, exc: ClaudeError, denials: list[dict[str, Any]]) -> None:
        at = self._clock()
        newly = await pause_all(self.db, reason=exc.error_class, message=exc.message,
                                next_probe=at + self._probe_interval(), at=at)
        # Keep the previous result (retry counters, fewer_images); only add new denials.
        result = _with_denials(dict(job.result or {}), denials) if denials else None
        await repo.finish_job(self.db, job.id, state=JobState.PENDING, error=exc.summary(), result=result)
        if newly:
            await self._alert(exc.error_class, exc.message + ALERT_PAUSED_SUFFIX)

    async def _on_retry_smaller(
        self, job: Job, exc: ClaudeError, retries: dict[str, int], denials: list[dict[str, Any]]
    ) -> None:
        retries["smaller"] = retries.get("smaller", 0) + 1
        result = _with_denials({"retries": retries, "last_error": exc.error_class, "fewer_images": True}, denials)
        if retries["smaller"] > MAX_SMALLER_RETRIES:
            await repo.finish_job(self.db, job.id, state=JobState.FAILED, error=exc.summary(), result=result)
            await self._failed(job)
        else:
            await repo.finish_job(self.db, job.id, state=JobState.PENDING, error=exc.summary(), result=result)

    async def _on_transient(
        self, job: Job, exc: ClaudeError, retries: dict[str, int], denials: list[dict[str, Any]]
    ) -> None:
        retries["transient"] = retries.get("transient", 0) + 1
        result = _with_denials({"retries": retries, "last_error": exc.error_class}, denials)
        if retries["transient"] > len(TRANSIENT_BACKOFF_S):
            await repo.finish_job(self.db, job.id, state=JobState.FAILED, error=exc.summary(), result=result)
            await self._failed(job)
            return
        delay = TRANSIENT_BACKOFF_S[retries["transient"] - 1]
        await repo.finish_job(self.db, job.id, state=JobState.PARKED, error=exc.summary(), result=result,
                              park_until=self._clock() + timedelta(seconds=delay))

    async def _on_other(
        self, job: Job, summary: str, retries: dict[str, int], denials: list[dict[str, Any]]
    ) -> None:
        retries["other"] = retries.get("other", 0) + 1
        result = _with_denials({"retries": retries, "last_error": "other"}, denials)
        if retries["other"] > MAX_OTHER_RETRIES:
            await repo.finish_job(self.db, job.id, state=JobState.FAILED, error=summary[:1000], result=result)
            await self._failed(job)
            return
        await repo.finish_job(self.db, job.id, state=JobState.PARKED, error=summary[:1000], result=result,
                              park_until=self._clock() + timedelta(seconds=OTHER_RETRY_DELAY_S))


def _with_denials(result: dict[str, Any], denials: list[dict[str, Any]]) -> dict[str, Any]:
    """``result`` plus the job's compact permission denials (what claude was refused), if any."""
    if not denials:
        return result
    return {**result, "permission_denials": denials[: claude_cli.MAX_DENIALS_RECORDED]}
