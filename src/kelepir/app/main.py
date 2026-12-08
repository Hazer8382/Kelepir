"""Application entry (spec 2). Owner: INTEGRATION.

Single process ``asyncio.run(main())``: load config (+ DB overrides) -> ensure folders/secrets ->
Database.connect (migrate + backup) -> AppContext with the Pipeline -> **instance lock on the
data folder** (a second copy stops here, before touching anything) -> panel port check ->
claude binary/login check (logged; the app needs no running VS Code, Durum shows it) ->
watchdog heartbeat -> job runner (2 lanes; resets interrupted jobs; every job holds a lease) ->
optional Telegram (started manually) -> APScheduler (+ startup catch-up) -> watched folder
(supervised: restarted with backoff, errors shown on Durum) -> optional IMAP -> uvicorn panel
(127.0.0.1:8765, served inside this loop) -> wait for Ctrl+C / SIGTERM -> clean shutdown in
reverse order. Blocking work runs via ``asyncio.to_thread`` in the modules. Windows-first,
Linux-compatible: the default (Proactor) loop stays in place because claude subprocesses need
it; signals are handled here (uvicorn's own handlers are disabled).
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import logging.handlers
import signal
import socket
import sys
import threading
import time
import webbrowser
from collections.abc import Coroutine, Iterator, Sequence
from pathlib import Path
from types import FrameType
from typing import Any

from kelepir.ai import claude_cli, providers
from kelepir.ai.queue import JobRunner
from kelepir.ai.research_cache import make_research_handler
from kelepir.app.pipeline import Pipeline
from kelepir.app.runtime import (
    ALREADY_RUNNING_TR,
    BOT_KEY,
    STATE_APP_HEARTBEAT,
    InstanceLock,
    describe_error,
    leased,
    send_alert,
    write_heartbeat,
)
from kelepir.app.scheduler import build_scheduler, claude_status_job, startup_catch_up
from kelepir.config.loader import ensure_dirs, ensure_secrets_file, load_all, load_settings, resolve_paths
from kelepir.core.context import AppContext
from kelepir.core.enums import JobKind
from kelepir.core.errors import KelepirError
from kelepir.core.models import Job
from kelepir.db import repo
from kelepir.db.connection import Database
from kelepir.inbox.imap_client import ImapWatcher
from kelepir.ingest.links import BROWSER_ONLY_FETCH_DENYLIST
from kelepir.ingest.watch_folder import FolderWatcher
from kelepir.net.http import make_async_client
from kelepir.notify.telegram_bot import TelegramBot
from kelepir.ops.backup import run_startup_cleanup
from kelepir.ops.health import collect_health, get_registry
from kelepir.ops.watchdog import Watchdog, heartbeat_loop
from kelepir.ui import wizard
from kelepir.ui.app import check_bind_host, create_app

log = logging.getLogger(__name__)

LOG_FILE = "kelepir.log"
LOG_MAX_BYTES = 10 * 1024 * 1024
LOG_BACKUPS = 5
SHUTDOWN_TIMEOUT_S = 15.0
WATCH_RESTART_DELAYS_S: tuple[float, ...] = (5.0, 30.0, 120.0, 300.0)
WATCH_HEALTHY_S = 600.0  # a watcher that ran this long before failing starts the backoff over
WATCH_STATUS_S = 30.0  # how often the watcher's own status (pending moves) is mirrored to Durum
WATCH_NAME = "Klasör izleme"
GOZCU_SUBDIR = "gozcu"  # data/raw/gozcu/<date>/: processed Gözcü files (raw retention applies)
# Queue alerts that mean the AI cannot run (claude_cli error classes): U24 outage fallback.
OUTAGE_ALERT_KINDS = frozenset({"usage_limit", "auth", "not_found"})
_QUIET_LOGGERS = ("apscheduler", "httpx", "httpcore", "telegram.ext.Updater", "uvicorn.access")


# --------------------------------------------------------------------------- context


async def build_context(config_dir: Path | None = None, *, claude_binary: Any = None) -> AppContext:
    """Load configuration, open the database and HTTP client, create the pipeline."""
    cfg_dir = Path(config_dir) if config_dir is not None else None
    base = load_settings(cfg_dir=cfg_dir)
    paths = resolve_paths(base, cfg_dir=cfg_dir)
    ensure_dirs(paths)
    ensure_secrets_file(paths)
    db = await Database.connect(paths.db_path, backups_dir=paths.backups_dir)
    try:
        config = load_all(cfg_dir, overrides=await repo.get_settings_overrides(db))
    except BaseException:
        await db.close()
        raise
    for warning in config.warnings:
        log.warning("ayar uyarısı: %s", warning)
    # The hosts of the removed Gözcü sites (decisions.md U12, U20, U22) are refused like
    # sahibinden/arabam by every client (kelepir.net.http NEVER_FETCH_DOMAINS); passing them as
    # extra_denylist here too is redundant but harmless (the denylist only grows).
    http = make_async_client(config.settings, extra_denylist=BROWSER_ONLY_FETCH_DENYLIST)
    ctx = AppContext(config=config, db=db, http=http)
    ctx.pipeline = Pipeline(ctx, claude_binary=claude_binary)
    return ctx


async def close_context(ctx: AppContext) -> None:
    """Finish background work of the pipeline, close the HTTP client and the database."""
    closer = getattr(ctx.pipeline, "aclose", None)
    if closer is not None:
        with contextlib.suppress(Exception):
            await closer()
    with contextlib.suppress(Exception):
        await ctx.http.aclose()
    await ctx.db.close()


def build_job_runner(ctx: AppContext) -> JobRunner:
    """JobRunner with the pipeline's handlers (ANALYZE) and the model-research handler; every
    handler holds a job lease while it runs."""
    pipeline = ctx.pipeline
    binary = getattr(pipeline, "claude_binary", None)
    handlers: dict[JobKind, Any] = {}
    provider = getattr(pipeline, "job_handlers", None)
    if provider is not None:
        handlers.update(provider())
    paths = ctx.config.paths
    handlers[JobKind.MODEL_RESEARCH] = make_research_handler(
        ctx.db, ctx.config.settings, workdir_root=paths.analiz_dir / "_arastirma", binary=binary, ctx=ctx
    )  # release 1.1: the selected AI provider runs it ('none' = skipped)
    handlers = {kind: leased(ctx.db, handler) for kind, handler in handlers.items()}

    async def alert(kind: str, text: str) -> None:
        await send_alert(ctx, f"queue_{kind}", text)
        fallback = getattr(pipeline, "ai_outage_fallback", None)
        if kind in OUTAGE_ALERT_KINDS and fallback is not None:
            try:  # U24: while the AI cannot run, a rule-clear ✅ is shown as ✅ (and gets its card)
                await fallback()
            except Exception:  # noqa: BLE001 - the alert itself was sent; the fallback is best effort
                log.exception("AI outage fallback failed")

    async def probe() -> Any:
        # Release 1.1: the selected provider's probe, read at call time (an Ayarlar change applies at
        # once): claude_cli = today's claude test call (recorded in claude_run), an API provider makes
        # one tiny call, 'none' does nothing.
        if providers.ai_choice(ctx).provider == providers.PROVIDER_CLAUDE_CLI:
            return await claude_cli.test_call(ctx.config.settings, workdir=paths.analiz_dir / "_test", db=ctx.db,
                                              binary=binary)
        return await providers.probe_provider(ctx, binary=binary)

    return JobRunner(ctx.db, ctx.config.settings, handlers, on_alert=alert, probe=probe,
                     probe_workdir=paths.analiz_dir / "_test",
                     on_failed=getattr(pipeline, "handle_job_failed", None),
                     # U34: ai.provider none (settings.yaml / DB override / profile) = no job is claimed
                     ai_enabled=lambda: providers.ai_enabled(ctx))


async def run_jobs_now(ctx: AppContext, job_ids: Sequence[int]) -> list[Job | None]:
    """Run specific queued jobs in this process (``kelepir analiz --derin`` without a panel)."""
    runner = build_job_runner(ctx)
    return [await runner.run_job(job_id) for job_id in job_ids]


# --------------------------------------------------------------------------- logging / signals


def _setup_file_logging(logs_dir: Path, level: str) -> logging.Handler | None:
    """Rotating ``data/logs/kelepir.log``; the console keeps showing warnings only."""
    root = logging.getLogger()
    numeric = logging.getLevelName(level.upper())
    if not isinstance(numeric, int):
        numeric = logging.INFO
    try:
        logs_dir.mkdir(parents=True, exist_ok=True)
        handler = logging.handlers.RotatingFileHandler(logs_dir / LOG_FILE, maxBytes=LOG_MAX_BYTES,
                                                       backupCount=LOG_BACKUPS, encoding="utf-8")
    except OSError:
        log.warning("log file could not be opened", exc_info=True)
        return None
    handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s"))
    handler.setLevel(numeric)
    for existing in root.handlers:
        if isinstance(existing, logging.StreamHandler) and not isinstance(existing, logging.FileHandler) \
                and existing.level == logging.NOTSET:
            existing.setLevel(logging.WARNING)
    root.addHandler(handler)
    if root.level == logging.NOTSET or root.level > numeric:
        root.setLevel(numeric)
    for name in _QUIET_LOGGERS:
        logging.getLogger(name).setLevel(logging.WARNING)
    return handler


class _Signals:
    """Ctrl+C / SIGTERM (/ Ctrl+Break on Windows) -> stop event; a second Ctrl+C forces exit."""

    def __init__(self, stop: asyncio.Event) -> None:
        self.stop = stop
        self.loop = asyncio.get_running_loop()
        self.previous: dict[int, Any] = {}
        self.count = 0

    def install(self) -> None:
        if threading.current_thread() is not threading.main_thread():
            return
        names = ("SIGINT", "SIGTERM", "SIGBREAK")
        for name in names:
            sig = getattr(signal, name, None)
            if sig is None:
                continue
            try:
                self.previous[sig] = signal.signal(sig, self._handle)
            except (ValueError, OSError, RuntimeError):
                continue

    def _handle(self, signum: int, frame: FrameType | None) -> None:
        self.count += 1
        if self.count > 1:
            raise KeyboardInterrupt
        with contextlib.suppress(Exception):
            print("Kapatılıyor… (hemen çıkmak için tekrar Ctrl+C)", flush=True)
        self.loop.call_soon_threadsafe(self.stop.set)

    def restore(self) -> None:
        for sig, handler in self.previous.items():
            with contextlib.suppress(Exception):
                signal.signal(sig, handler)
        self.previous.clear()


def port_free(host: str, port: int) -> bool:
    """Whether the panel address can be bound now (checked before any component starts).

    Mirrors asyncio's ``create_server``: SO_REUSEADDR on POSIX (a socket in TIME_WAIT after a
    quick restart is fine), plain bind on Windows (where SO_REUSEADDR would allow port theft).
    """
    family = socket.AF_INET6 if ":" in host else socket.AF_INET
    with socket.socket(family, socket.SOCK_STREAM) as sock:
        if sys.platform != "win32":
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            sock.bind((host, port))
        except OSError:
            return False
    return True


def _port_busy_text(host: str, port: int) -> str:
    return f"Panel {host}:{port} adresinde başlatılamadı (port başka bir programda kullanımda olabilir)."


def _make_server(ctx: AppContext, host: str, port: int) -> Any:
    import uvicorn

    class PanelServer(uvicorn.Server):
        """uvicorn inside our loop; the app owns signal handling (clean shutdown of all parts)."""

        @contextlib.contextmanager
        def capture_signals(self) -> Iterator[None]:
            yield

    # bind_host: allowed Host names follow the address uvicorn really listens on (safety review 6).
    config = uvicorn.Config(create_app(ctx, bind_host=host), host=host, port=port, log_level="warning",
                            access_log=False, lifespan="off")
    return PanelServer(config)


# --------------------------------------------------------------------------- application


class Application:
    """All long-running components of one app instance (start in order, stop in reverse)."""

    def __init__(self, ctx: AppContext, *, stop: asyncio.Event | None = None) -> None:
        self.ctx = ctx
        self.stop = stop or asyncio.Event()
        self.tasks: dict[str, asyncio.Task[Any]] = {}
        self.watchdog: Watchdog | None = None
        self.runner: JobRunner | None = None
        self.bot: TelegramBot | None = None
        self.scheduler: Any = None
        self.server: Any = None
        self.failure: str | None = None
        self.url: str | None = None
        self.watch_restart_delays_s: tuple[float, ...] = WATCH_RESTART_DELAYS_S
        self._signals: _Signals | None = None
        self._log_handler: logging.Handler | None = None
        self._instance_lock: InstanceLock | None = None
        self._wrote_heartbeat = False

    def _task(self, coro: Coroutine[Any, Any, Any], name: str) -> None:
        task = asyncio.create_task(coro, name=f"kelepir-{name}")

        def done(t: asyncio.Task[Any]) -> None:
            if t.cancelled() or t.exception() is None:
                return
            exc = t.exception()
            log.error("component %s stopped with an error", name, exc_info=exc)
            if name == "watch-folder" and exc is not None:
                get_registry(self.ctx).set(WATCH_NAME, "error", f"durdu: {describe_error(exc)}",
                                           action="Uygulamayı yeniden başlatın")

        task.add_done_callback(done)
        self.tasks[name] = task

    async def _supervise_watcher(self, watcher: FolderWatcher, watch_dir: Path) -> None:
        """Run the watched-folder poller; when it dies, show the error on Durum and restart it
        with backoff (robustness review, finding 1). The same watcher instance is reused, so a
        group whose files could not be moved is not handed to the pipeline (EXTRACT) twice."""
        registry = get_registry(self.ctx)
        failures = 0
        while not self.stop.is_set():
            registry.set(WATCH_NAME, "ok", str(watch_dir))
            started = time.monotonic()
            try:
                await self._run_watcher(watcher, registry)
                return
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001 - restarted below
                if time.monotonic() - started >= WATCH_HEALTHY_S:
                    failures = 0
                delays = self.watch_restart_delays_s or WATCH_RESTART_DELAYS_S
                delay = delays[min(failures, len(delays) - 1)]
                failures += 1
                log.error("watched folder stopped; restarting in %.0f s", delay, exc_info=exc)
                registry.set(WATCH_NAME, "error",
                             f"durdu: {describe_error(exc)}; {delay:.0f} sn sonra yeniden denenecek",
                             action="Klasördeki dosyaları açık tutan programı kapatın")
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(self.stop.wait(), timeout=delay)

    async def _run_watcher(self, watcher: FolderWatcher, registry: Any) -> None:
        """``watcher.run`` while mirroring ``watcher.status()`` to Durum every WATCH_STATUS_S
        (groups whose files could not be moved to islenen show as a warning); re-raises the
        watcher's error for the supervisor."""
        run = asyncio.ensure_future(watcher.run(self.stop))
        last: tuple[str, str] | None = None
        try:
            while True:
                done, _pending = await asyncio.wait({run}, timeout=WATCH_STATUS_S)
                if done:
                    break
                try:
                    status = watcher.status()
                except Exception:  # noqa: BLE001 - a status read must never stop the watcher
                    log.debug("watcher status unavailable", exc_info=True)
                    continue
                if status != last:
                    state, detail = status
                    registry.set(WATCH_NAME, state, detail,
                                 action="Dosyayı açık tutan programı kapatın" if state == "warn" else None)
                    last = status
        except asyncio.CancelledError:
            run.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await run
            raise
        await run  # the watcher's result or its exception

    async def _status_text(self) -> str:
        report = await collect_health(self.ctx)
        lines = [report.one_line(), ""]
        for item in report.items:
            line = f"• {item.name}: {item.status_tr}"
            if item.detail:
                line += f" — {item.detail}"
            lines.append(line)
        return "\n".join(lines)

    async def _health_line(self) -> str:
        return (await collect_health(self.ctx)).one_line()

    async def start(self, *, host: str | None = None, port: int | None = None, open_browser: bool = False,
                    install_signals: bool = True) -> None:
        ctx = self.ctx
        settings, paths = ctx.config.settings, ctx.config.paths
        pipeline = ctx.pipeline
        if not isinstance(pipeline, Pipeline):
            raise KelepirError("İşlem hattı oluşturulmadı.")
        # First: one app per data folder. A second copy must not reset jobs another process runs,
        # poll Telegram twice or watch the same folder (robustness review, finding 2).
        lock = InstanceLock.for_data_dir(paths.data_dir)
        if not await asyncio.to_thread(lock.acquire):
            raise KelepirError(ALREADY_RUNNING_TR)
        self._instance_lock = lock
        host = host or settings.ui.host
        port = int(port or settings.ui.port)
        # A non-loopback bind needs ui.allow_remote + panel.token; refused before anything starts.
        check_bind_host(host, ctx)
        if not await asyncio.to_thread(port_free, host, port):
            raise KelepirError(_port_busy_text(host, port))
        self._log_handler = _setup_file_logging(paths.logs_dir, settings.app.log_level)
        if install_signals:
            self._signals = _Signals(self.stop)
            self._signals.install()
        registry = get_registry(ctx)
        await pipeline.startup_cleanup()
        try:  # log: claude binary found (works with VS Code closed) / missing / login expired
            await claude_status_job(ctx)
        except Exception:  # noqa: BLE001 - a status line must never stop the start
            log.warning("claude status check failed", exc_info=True)
        # KVKK (D7): once a day at start, legacy data/analiz/**/kaynak originals and data/raw
        # files older than ops.raw_retention_days; never inside Downloads/Kelepir (D12).
        self._task(run_startup_cleanup(ctx), "retention-startup")

        self.watchdog = Watchdog(stale_s=settings.ops.watchdog_stale_s, dump_path=paths.logs_dir / "watchdog.log")
        self.watchdog.start()
        ctx.extras["watchdog"] = self.watchdog
        self._task(heartbeat_loop(self.watchdog, interval_s=settings.ops.heartbeat_s, stop=self.stop), "heartbeat")
        await write_heartbeat(ctx)
        self._wrote_heartbeat = True

        self.runner = build_job_runner(ctx)
        await self.runner.start()
        ctx.extras["job_runner"] = self.runner

        self.bot = TelegramBot(ctx, status_text=self._status_text, health_line=self._health_line)
        ctx.extras[BOT_KEY] = self.bot
        await self.bot.start()

        self.scheduler = build_scheduler(ctx)
        self.scheduler.start()
        ctx.extras["scheduler"] = self.scheduler
        self._task(startup_catch_up(ctx), "catch-up")

        folder = settings.sources.watch_folder
        if folder.enabled:
            # Gözcü captures/status files are machine output: after processing they go to
            # data/raw/gozcu/<date>/ (14-day retention), never to the user's islenen folder.
            watcher = FolderWatcher(paths.watch_dir, paths.processed_dir, pipeline.process_input,
                                    group_window_s=folder.group_window_s, poll_interval_s=folder.poll_interval_s,
                                    report_provider=pipeline.watch_report, gozcu_dir=paths.raw_dir / GOZCU_SUBDIR)
            ctx.extras["folder_watcher"] = watcher
            registry.set(WATCH_NAME, "ok", str(paths.watch_dir))
            self._task(self._supervise_watcher(watcher, paths.watch_dir), "watch-folder")
        else:
            registry.set(WATCH_NAME, "off", "ayarlarda kapalı")

        imap = ImapWatcher(settings.sources.imap, ctx.config.secrets, ctx.db, pipeline.handle_mail)
        if imap.active:
            ctx.extras["imap_watcher"] = imap
            self._task(imap.run(self.stop), "imap")
        else:
            registry.set("E-posta (IMAP)", "off", "ayarlı değil (isteğe bağlı)")

        # Release 1.1: a new install (no profile.yaml, no data, KELEPIR_SKIP_WIZARD unset) opens the
        # first-run wizard; the panel redirects there until it is finished. The owner's server (no
        # profile but a full database) is never redirected.
        ctx.extras[wizard.GATE_KEY] = True
        first_run = await wizard.setup_needed(ctx)
        self.server = _make_server(ctx, host, port)
        shown_host = "127.0.0.1" if host in ("0.0.0.0", "::", "") else host
        self.url = f"http://{shown_host}:{port}{wizard.WIZARD_PATH if first_run else '/'}"
        if first_run:
            log.info("first start without a profile: opening the setup wizard %s", self.url)
        self._task(self._serve(host, port), "panel")
        self._task(self._announce(open_browser), "announce")

    async def _announce(self, open_browser: bool) -> None:
        """Print the panel address (and open the browser) once uvicorn really listens."""
        for _ in range(200):
            if self.server is None or self.stop.is_set():
                return
            if getattr(self.server, "started", False):
                break
            await asyncio.sleep(0.05)
        else:
            return
        with contextlib.suppress(Exception):
            print(f"Kelepir Radar çalışıyor — panel: {self.url}  (durdurmak için Ctrl+C)", flush=True)
        if open_browser and self.url:
            with contextlib.suppress(Exception):
                await asyncio.to_thread(webbrowser.open, self.url)

    async def _serve(self, host: str, port: int) -> None:
        try:
            await self.server.serve()
        except SystemExit:  # uvicorn exits when the port cannot be bound
            self.failure = _port_busy_text(host, port)
        except Exception as exc:  # noqa: BLE001
            log.exception("panel server stopped")
            self.failure = f"Panel durdu: {describe_error(exc)} (ayrıntılar günlük dosyasında)."
        finally:
            self.stop.set()

    async def wait(self) -> None:
        await self.stop.wait()

    async def shutdown(self) -> None:
        """Stop everything in reverse order; every step is guarded."""
        self.stop.set()
        if self.server is not None:
            self.server.should_exit = True
        await self._await_tasks(["panel"])
        if self.scheduler is not None and getattr(self.scheduler, "running", False):
            with contextlib.suppress(Exception):
                self.scheduler.shutdown(wait=False)
        if self.bot is not None:
            with contextlib.suppress(Exception):
                await self.bot.stop()
        if self.runner is not None:
            with contextlib.suppress(Exception):
                await self.runner.stop()
        await self._await_tasks([name for name in self.tasks if name != "panel"])
        if self._instance_lock is not None and self._wrote_heartbeat:  # only our own heartbeat
            with contextlib.suppress(Exception):
                await repo.delete_state(self.ctx.db, STATE_APP_HEARTBEAT)
        if self.watchdog is not None:
            self.watchdog.stop()
        for key in ("scheduler", BOT_KEY, "job_runner", "watchdog", "folder_watcher", "imap_watcher", wizard.GATE_KEY):
            self.ctx.extras.pop(key, None)
        if self._signals is not None:
            self._signals.restore()
        if self._log_handler is not None:
            logging.getLogger().removeHandler(self._log_handler)
            with contextlib.suppress(Exception):
                self._log_handler.close()
        lock, self._instance_lock = self._instance_lock, None
        if lock is not None:
            lock.release()

    async def _await_tasks(self, names: Sequence[str]) -> None:
        tasks = [self.tasks[n] for n in names if n in self.tasks and not self.tasks[n].done()]
        if not tasks:
            return
        _done, pending = await asyncio.wait(tasks, timeout=SHUTDOWN_TIMEOUT_S)
        for task in pending:
            task.cancel()
        if pending:
            await asyncio.gather(*pending, return_exceptions=True)


async def run(
    config_dir: Path | None = None,
    *,
    open_browser: bool = True,
    host: str | None = None,
    port: int | None = None,
    stop: asyncio.Event | None = None,
    install_signals: bool = True,
) -> None:
    """Run all components until interrupted (or ``stop`` is set); shut down cleanly."""
    ctx = await build_context(config_dir)
    app = Application(ctx, stop=stop)
    try:
        await app.start(host=host, port=port, open_browser=open_browser, install_signals=install_signals)
        await app.wait()
    finally:
        try:
            await app.shutdown()
        finally:
            await close_context(ctx)
    if app.failure:
        raise KelepirError(app.failure)


def main() -> None:
    """Synchronous entry used by ``kelepir panel``."""
    try:
        asyncio.run(run())
    except KeyboardInterrupt:
        pass
