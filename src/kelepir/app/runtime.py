"""Small runtime helpers shared by the pipeline, the scheduler and the app entry. Owner: INTEGRATION.

Telegram is optional locally: every helper here is a no-op when it is not configured
(``settings.telegram.enabled`` + token/chat_id in ``data/secrets.yaml``). The panel reads the
database directly and never needs the outbox. In minimal mode (``telegram.minimal``, decisions.md
U14) :func:`send_alert` passes only the critical kinds (:data:`CRITICAL_ALERT_KINDS`).

Single instance: :class:`InstanceLock` is an exclusive, non-blocking OS lock on
``<data_dir>/kelepir.lock``. The app (``kelepir panel``) holds it while it runs and
``kelepir analiz --derin`` holds it while it runs a deep job itself, so two processes never run
the job queue on the same data folder (robustness review, finding 2).
"""

from __future__ import annotations

import logging
import sqlite3
import sys
from collections.abc import Awaitable, Callable
from datetime import datetime, timedelta
from pathlib import Path
from typing import IO, Any

import httpx

from kelepir.ai.queue import MAX_JOB_ATTEMPTS
from kelepir.core.context import AppContext
from kelepir.core.models import Job
from kelepir.core.timeutil import from_db, now, to_db
from kelepir.db import repo
from kelepir.notify import files as notify_files
from kelepir.notify.outbox import enqueue_text, flush

log = logging.getLogger(__name__)

JobHandler = Callable[[Job], Awaitable[dict[str, Any]]]

STATE_APP_HEARTBEAT = "app.heartbeat"
APP_ALIVE_S = 90.0
BOT_KEY = "telegram_bot"
LOCK_FILE = "kelepir.lock"
LEASE_REFRESH_S = float(repo.JOB_LEASE_REFRESH_S)  # a running job's lease is refreshed this often
STALE_JOB_S = float(repo.JOB_LEASE_TIMEOUT_S)  # a 'running' job without a refresh for this long is orphaned
ALREADY_RUNNING_TR = ("Kelepir Radar bu veri klasörüyle zaten çalışıyor; ikinci kopya başlatılmadı "
                      "(açık bir panel ya da 'analiz --derin' penceresi olabilir).")
# Minimal mode (decisions.md U14): the operational alerts that still reach Telegram = the Claude
# login expired / invalid (job queue 'auth' pause, the daily test call failing with an auth error).
# The Gözcü's critical alerts (verification wall, silence) are sent by kelepir.app.gozcu.
CRITICAL_ALERT_KINDS: frozenset[str] = frozenset({"queue_auth", "claude_auth"})


# --------------------------------------------------------------------------- single instance


class InstanceLock:
    """Exclusive, non-blocking lock on one file (``msvcrt`` on Windows, ``fcntl`` elsewhere).

    The OS releases the lock when the process dies, so a crash never leaves a stale lock. The
    file itself is never deleted (deleting a lock file while another process opens it races).
    """

    def __init__(self, path: Path) -> None:
        self.path = Path(path)
        self._handle: IO[bytes] | None = None

    @classmethod
    def for_data_dir(cls, data_dir: Path) -> InstanceLock:
        return cls(Path(data_dir) / LOCK_FILE)

    @property
    def held(self) -> bool:
        return self._handle is not None

    def acquire(self) -> bool:
        """Take the lock; False when another process (or handle) holds it."""
        if self._handle is not None:
            return True
        self.path.parent.mkdir(parents=True, exist_ok=True)
        handle = open(self.path, "a+b")  # noqa: SIM115 - kept open while the lock is held
        try:
            _lock_handle(handle)
        except OSError:
            handle.close()
            return False
        self._handle = handle
        return True

    def release(self) -> None:
        handle, self._handle = self._handle, None
        if handle is None:
            return
        try:
            _unlock_handle(handle)
        except OSError:
            log.debug("instance lock release failed", exc_info=True)
        finally:
            handle.close()

    def __enter__(self) -> InstanceLock:
        return self

    def __exit__(self, *exc: object) -> None:
        self.release()


def _lock_handle(handle: IO[bytes]) -> None:
    if sys.platform == "win32":
        import msvcrt

        handle.seek(0)
        msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
    else:
        import fcntl

        fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)


def _unlock_handle(handle: IO[bytes]) -> None:
    if sys.platform == "win32":
        import msvcrt

        handle.seek(0)
        msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
    else:
        import fcntl

        fcntl.flock(handle.fileno(), fcntl.LOCK_UN)


def data_dir_in_use(data_dir: Path) -> bool:
    """True when another process holds the instance lock of ``data_dir`` (probe only)."""
    probe = InstanceLock.for_data_dir(data_dir)
    if not probe.acquire():
        return True
    probe.release()
    return False


# --------------------------------------------------------------------------- user-facing errors


def describe_error(exc: BaseException) -> str:
    """Short Turkish description of an exception class for users; details belong in the log."""
    from kelepir.ai.claude_cli import ClaudeError
    from kelepir.net.http import ForbiddenDomainError

    if isinstance(exc, ClaudeError):
        return exc.message
    if isinstance(exc, ForbiddenDomainError):
        return "bu adrese istek gönderilmez"
    if isinstance(exc, httpx.TimeoutException):
        return "bağlantı zaman aşımına uğradı"
    if isinstance(exc, httpx.HTTPStatusError):
        return f"site hata döndürdü (HTTP {exc.response.status_code})"
    if isinstance(exc, httpx.HTTPError):
        return "bağlantı kurulamadı"
    if isinstance(exc, PermissionError):
        return "dosyaya erişilemedi (başka bir program kullanıyor olabilir)"
    if isinstance(exc, FileNotFoundError):
        return "dosya bulunamadı"
    if isinstance(exc, FileExistsError):
        return "dosya taşınamadı (hedefte aynı adlı dosya var)"
    if isinstance(exc, OSError):
        return "dosya işlemi başarısız oldu"
    if isinstance(exc, sqlite3.Error):
        return "veritabanı hatası"
    if isinstance(exc, (ValueError, TypeError, KeyError, IndexError)):
        return "veri okunamadı"
    return "beklenmeyen bir hata oluştu"


def user_error(prefix: str, exc: BaseException) -> str:
    """'<prefix>: <Turkish cause> (ayrıntılar günlük dosyasında).' — never the raw exception text."""
    return f"{prefix}: {describe_error(exc)} (ayrıntılar günlük dosyasında)."


def stored_path(path: Path, data_dir: Path) -> str:
    """Attachment path as stored: relative to the data folder in POSIX form when inside it
    (portable to the Linux server), else absolute (robustness review 11; ``kelepir.notify.files``)."""
    return notify_files.stored_path(path, data_dir)


def resolve_stored_path(value: Any, data_dir: Path) -> Path:
    """Inverse of :func:`stored_path`; also reads older absolute paths (re-anchored when the data
    folder moved), exactly as the panel and the bot read them."""
    return notify_files.resolve_stored_path(str(value), data_dir)


def telegram_enabled(ctx: AppContext) -> bool:
    """Telegram switched on in settings and token + chat_id present in the secrets."""
    return bool(ctx.config.settings.telegram.enabled and ctx.config.secrets.telegram_configured)


def chat_id(ctx: AppContext) -> str | None:
    value = ctx.config.secrets.telegram.chat_id
    return str(value) if value is not None else None


async def flush_outbox(ctx: AppContext) -> int:
    """Deliver pending notifications now when a Telegram bot is running in this process."""
    bot = ctx.extras.get(BOT_KEY)
    if bot is None or not getattr(bot, "running", False):
        return 0
    try:
        return await flush(ctx.db, bot, settings=ctx.config.settings)
    except Exception:  # noqa: BLE001 - a delivery problem must never break the caller
        log.exception("outbox flush failed")
        return 0


async def send_text(ctx: AppContext, text: str, *, key: str, silent: bool = True) -> bool:
    """Queue an HTML text for Telegram (deduplicated by ``key``) and flush; False when off."""
    if not telegram_enabled(ctx) or not text.strip():
        return False
    await enqueue_text(ctx.db, text, key=key, chat_id=chat_id(ctx), silent=silent, settings=ctx.config.settings)
    await flush_outbox(ctx)
    return True


def minimal_mode(ctx: AppContext) -> bool:
    """Telegram minimal mode (decisions.md U14): only real opportunities and critical alerts."""
    return bool(ctx.config.settings.telegram.minimal)


async def send_alert(ctx: AppContext, kind: str, text: str) -> None:
    """Operational alert (queue parked, TSB stale, claude test failed ...): log + Telegram once a day.
    In minimal mode (U14) only :data:`CRITICAL_ALERT_KINDS` reach Telegram; the rest is logged and
    shown on Durum."""
    log.warning("uyarı (%s): %s", kind, text)
    if minimal_mode(ctx) and kind not in CRITICAL_ALERT_KINDS:
        return
    day = now().date().isoformat()
    try:
        await send_text(ctx, f"⚠️ {text}", key=f"alert:{kind}:{day}", silent=False)
    except Exception:  # noqa: BLE001
        log.exception("alert could not be queued")


# --------------------------------------------------------------------------- job lease


def leased(db: Any, handler: JobHandler, *, interval_s: float | None = None) -> JobHandler:
    """Wrap a job handler so the job's lease (``updated_at``) is refreshed while it runs
    (``repo.keep_job_lease``; robustness review 2): the stale-job sweep then never takes a job
    that a live process is still running."""

    async def run(job: Job) -> dict[str, Any]:
        interval = interval_s if interval_s is not None else LEASE_REFRESH_S
        async with repo.keep_job_lease(db, job.id, interval_s=interval):
            return await handler(job)

    return run


async def reset_stale_jobs(db: Any, *, older_than_s: float | None = None) -> int:
    """Sweep for orphaned 'running' jobs (lease not refreshed for ``older_than_s``, default 120 s),
    e.g. left by a killed ``analiz --derin``: jobs interrupted too often fail, the rest go back to
    pending. Jobs with a fresh lease (running in a live process) are never touched."""
    cutoff = repo.job_lease_cutoff(timeout_s=older_than_s if older_than_s is not None else STALE_JOB_S)
    failed = await repo.fail_exhausted_jobs(db, MAX_JOB_ATTEMPTS, stale_before=cutoff)
    if failed:
        log.warning("orphaned job(s) %s were interrupted %d times; failed instead of retried", failed,
                    MAX_JOB_ATTEMPTS)
    return int(await repo.reset_running_jobs(db, stale_before=cutoff) or 0)


# --------------------------------------------------------------------------- heartbeat


async def write_heartbeat(ctx: AppContext, *, at: datetime | None = None) -> None:
    """Record that the app is alive (Durum page; liveness is decided by :class:`InstanceLock`)."""
    await repo.set_state(ctx.db, STATE_APP_HEARTBEAT, to_db(at or now()))


async def app_running_elsewhere(ctx: AppContext, *, at: datetime | None = None) -> bool:
    """True when another process wrote a heartbeat in the last 90 s (informational; the CLI and
    the smoke test decide with :func:`data_dir_in_use`, which cannot go stale)."""
    value = await repo.get_state(ctx.db, STATE_APP_HEARTBEAT)
    try:
        beat = from_db(value) if isinstance(value, str) else None
    except ValueError:
        return False
    return beat is not None and beat >= (at or now()) - timedelta(seconds=APP_ALIVE_S)
