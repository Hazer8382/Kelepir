"""Scheduler (spec 2). Owner: INTEGRATION.

APScheduler ``AsyncIOScheduler(timezone="Europe/Istanbul")``, coalesce=True,
misfire_grace_time=3600, startup catch-up for missed 07:45/21:30 messages (no PTB JobQueue).
Jobs: digests (07:45, 21:30), hourly ARA bundle, outbox flush (30 s), corporate source polls
(every source of ``kelepir.sources.registry``, when enabled and not paused), weekly TSB check (+
staleness alert), nightly backup + retention, daily claude test call, healthchecks ping, IMAP
silence check, the app heartbeat, the stale-job reset (5 min), the claude binary/login check (10
min, logged on change; Durum shows it through ops.health), the current-stock job (2 min after
start, then hourly: quiet verdicts for stored corporate listings without an evaluation + missing
photos), the Gözcü check (every 10 min: tab reminders, 'Gözcü sessiz') and the Gözcü detail queue
(every 30 min: a queued row whose listing page did not come within 24 h leaves ⏳ İnceleniyor).
Runs only while the app runs (PC on); this PC sleeps (Modern Standby / hibernate), so the nightly
backup has no misfire limit
(it runs once after wake-up), the morning digest may run late until 12:00, and at startup a
backup is scheduled when none was made since the last scheduled backup time (robustness review,
finding 8).

Every job reads ``ctx.config`` at run time (panel/bot overrides replace it) and never raises:
failures are logged and, where useful, sent as one alert per day. Telegram minimal mode
(``telegram.minimal``, decisions.md U14, the default) sends no digest, bundle or backup file and
only the critical alerts (``runtime.CRITICAL_ALERT_KINDS``, the Gözcü's own); the jobs still run.
"""

from __future__ import annotations

import asyncio
import logging
from datetime import datetime, time, timedelta
from typing import Any

from apscheduler.schedulers.asyncio import AsyncIOScheduler
from apscheduler.triggers.cron import CronTrigger
from apscheduler.triggers.date import DateTrigger
from apscheduler.triggers.interval import IntervalTrigger

from kelepir.ai import claude_cli
from kelepir.app import gozcu as gozcu_app
from kelepir.app import istek as istek_app
from kelepir.app.runtime import (
    flush_outbox,
    minimal_mode,
    reset_stale_jobs,
    send_alert,
    send_text,
    telegram_enabled,
    write_heartbeat,
)
from kelepir.core.context import AppContext
from kelepir.core.models import RawListing
from kelepir.core.timeutil import from_db, now, to_db, to_tr, tr_tz
from kelepir.db import repo
from kelepir.inbox.imap_client import marketplace_silence_hours, silence_alert_due
from kelepir.notify import actions
from kelepir.notify import takip as takip_app
from kelepir.notify.digests import evening_digest, hourly_bundle, morning_digest
from kelepir.ops.backup import list_backups, nightly_backup, prune_retention
from kelepir.ops.health import claude_login_hint, collect_health, get_registry, healthchecks_tick
from kelepir.sources.base import run_source
from kelepir.sources.registry import SOURCE_NAMES, build_source, scoped_source_names
from kelepir.valuation import tsb as tsb_mod

log = logging.getLogger(__name__)

STATE_MORNING = "scheduler.digest.morning"
STATE_EVENING = "scheduler.digest.evening"
STATE_TSB_CHECK = "scheduler.tsb.last_check"
STATE_CLAUDE_TEST = "scheduler.claude_test.last"
MORNING_CATCH_UP_UNTIL = time(12, 0)
OUTBOX_FLUSH_S = 30
HEARTBEAT_S = 30
TSB_POLL_H = 6
BACKUP_CATCH_UP_DELAY_MIN = 10
STALE_JOBS_MIN = 5
DEFAULT_MISFIRE_S = 3600
CLAUDE_TEST_TIME = time(9, 5)
CLAUDE_CHECK_MIN = 10
STOCK_STARTUP_DELAY_MIN = 2
STOCK_INTERVAL_H = 1  # cheap when there is nothing to do (two indexed queries)
STOCK_PHOTO_BATCH = 100
DETAIL_QUEUE_CHECK_MIN = 30  # Gözcü rows queued for their listing page: the 24 h wait (cheap query)
ISTEK_CHECK_MIN = 2  # U29 user link requests: follow-ups, 'henüz açmadı' note, istekler.json
CLAUDE_STATE_KEY ="scheduler.claude_state"  # ctx.extras: last logged claude binary/login state


# --------------------------------------------------------------------------- jobs


async def morning_job(ctx: AppContext, *, at: datetime | None = None) -> bool:
    """07:45 'Gece gelenler — ilk iş bunları ara' (once per day; never in minimal mode, U14)."""
    at = to_tr(at or now())
    day = at.date().isoformat()
    if minimal_mode(ctx) or await repo.get_state(ctx.db, STATE_MORNING) == day or not telegram_enabled(ctx):
        return False
    text = await morning_digest(ctx.db, ctx.config.settings, at=at)
    await repo.set_state(ctx.db, STATE_MORNING, day)
    if text:
        await send_text(ctx, text, key=f"digest:morning:{day}", silent=False)
    return True


async def evening_job(ctx: AppContext, *, at: datetime | None = None) -> bool:
    """21:30 report (call list, best 5, tracked price changes, health, filter counts); never in
    minimal mode (U14: /rapor sends it on demand)."""
    at = to_tr(at or now())
    day = at.date().isoformat()
    if minimal_mode(ctx) or await repo.get_state(ctx.db, STATE_EVENING) == day or not telegram_enabled(ctx):
        return False
    health = await collect_health(ctx)
    text = await evening_digest(ctx.db, ctx.config.settings, at=at, health_line=health.one_line())
    await repo.set_state(ctx.db, STATE_EVENING, day)
    await send_text(ctx, text, key=f"digest:evening:{day}", silent=True)
    return True


async def bundle_job(ctx: AppContext, *, at: datetime | None = None) -> bool:
    """Hourly bundle of non-loud ARA verdicts (nothing during quiet hours; never in minimal mode)."""
    if minimal_mode(ctx) or not telegram_enabled(ctx):
        return False
    at = to_tr(at or now())
    text = await hourly_bundle(ctx.db, ctx.config.settings, at=at)
    if not text:
        return False
    return await send_text(ctx, text, key=f"bundle:{at:%Y%m%d%H%M}", silent=True)


async def outbox_job(ctx: AppContext) -> int:
    return await flush_outbox(ctx)


async def source_job(ctx: AppContext, name: str) -> dict[str, Any] | None:
    """One corporate source run (skipped when disabled or '/duraklat'); listings -> pipeline.

    After a baseline crawl (or one that fetched baseline backlog) the stored listings of the
    source that never got an evaluation get their quiet 'Mevcut stok' verdict; URLs that left
    the inventory (sitemap removal, 404/410) mark their listings as removed."""
    section = getattr(ctx.config.settings.sources, name, None)
    if section is None or not section.enabled or await actions.is_paused(ctx.db):
        return None
    source = build_source(name, ctx.config.settings)
    pipeline = ctx.pipeline
    process = getattr(pipeline, "process_raw_listings", None)
    messages: list[str] = []
    baseline_seen = False

    async def sink(listings: list[RawListing]) -> Any:
        # Batches during the run (a long first crawl is stored as it goes; a URL counts as
        # processed only after its listing was stored, sources/base.py run_source).
        nonlocal baseline_seen
        baseline_seen = baseline_seen or any(rl.extra.get("baseline") for rl in listings)
        processed = await process(listings)  # type: ignore[misc]
        messages.extend(getattr(processed, "messages", []) or [])
        return processed

    result = await run_source(source, db=ctx.db, client=ctx.http, sink=sink if process is not None else None)
    if result.listings and process is not None:  # a run that returned its listings instead
        await sink(list(result.listings))
    delivered = result.delivered + len(result.listings)
    stock = None
    evaluate_stock = getattr(pipeline, "evaluate_stock", None)
    if evaluate_stock is not None and (result.baseline or result.initial or baseline_seen):
        stock = await evaluate_stock(source=name)
    removed: list[int] = []
    mark_removed = getattr(pipeline, "mark_removed_urls", None)
    gone = [*result.removed, *result.gone]
    if mark_removed is not None and gone:
        removed = await mark_removed(name, gone)
    if result.listed_listing_ids:  # still listed: keeps them in the comps window and the stock
        await repo.touch_listings_seen(ctx.db, result.listed_listing_ids)
    if name in scoped_source_names(ctx.config.settings):
        # U33: stored listings follow sources.<name>.makes / show_all; a show-all source's sales and
        # price changes are told right after its run (not only at the next 5-minute Takip check)
        apply_scope = getattr(pipeline, "apply_source_scope", None)
        if apply_scope is not None:
            await _safe("source_scope", apply_scope(source=name))
        if getattr(section, "show_all", False):
            await _safe("takip_after_source", takip_app.check_all(ctx))
    log.info("source %s: %d listed, %d fetched, %d listings%s%s", name, result.discovered, result.fetched,
             delivered, " (baseline)" if result.baseline else "",
             f", {len(removed)} removed" if removed else "")
    return {"source": name, "fetched": result.fetched, "listings": delivered,
            "baseline": result.baseline, "errors": result.errors[:3], "messages": messages,
            "stock": stock.to_dict() if stock is not None else None, "removed": len(removed)}


async def stock_job(ctx: AppContext) -> dict[str, Any] | None:
    """Current stock: quiet quick verdicts for stored corporate listings that never got an
    evaluation (e.g. stored by older versions) and photos still missing for listings in the panel
    (no photo request while '/duraklat' is active). Idempotent; never sends anything."""
    pipeline = ctx.pipeline
    evaluate_stock = getattr(pipeline, "evaluate_stock", None)
    if evaluate_stock is None:
        return None
    paused = await actions.is_paused(ctx.db)
    apply_scope = getattr(pipeline, "apply_source_scope", None)
    if apply_scope is not None:  # U33: also right after a start / a settings change (cheap when nothing changed)
        await _safe("source_scope", apply_scope())
    ai_off_sweep = getattr(pipeline, "ai_off_sweep", None)
    if ai_off_sweep is not None:  # U34: AI switched off: no '🤖 AI değerlendiriyor' left behind
        await _safe("ai_off_sweep", ai_off_sweep())
    summary = await evaluate_stock(photos=not paused)
    queued: list[int] = []
    missing = getattr(pipeline, "queue_missing_photos", None)
    if missing is not None and not paused:
        queued = await missing(limit=STOCK_PHOTO_BATCH)
    if summary.total or queued:
        log.info("stock job: %s; %d listing(s) queued for photos", summary.message(), len(queued))
    return {**summary.to_dict(), "photos_queued": len(set(queued) | set(summary.photo_listing_ids))}


async def claude_status_job(ctx: AppContext) -> str:
    """Log, once per change, whether a claude binary is available and the login still valid:
    'ok', 'missing', 'expired' or 'override' (a binary given to the pipeline). The Durum page
    shows the same through ops.health ('Claude programı' and 'Claude' rows).

    The app does not need a running VS Code: the extension's native claude.exe (newest version
    first) is looked up again for every call, so an extension update needs no restart; while
    nothing is found the quick verdicts still work and deep analyses wait in the queue."""
    found = None
    if getattr(ctx.pipeline, "claude_binary", None) is not None:
        state = "override"
    else:
        found = await asyncio.to_thread(claude_cli.discover_binary, ctx.config.settings)
        state = "missing" if found is None else "ok"
    expires = None
    if state == "ok":
        raw = await repo.get_state(ctx.db, claude_cli.STATE_CREDENTIAL_EXPIRES)
        try:
            expires = from_db(raw) if isinstance(raw, str) else None
        except ValueError:
            expires = None
        if expires is not None and expires <= now():
            state = "expired"
    marker = f"{state}:{found}" if found is not None else state
    if ctx.extras.get(CLAUDE_STATE_KEY) != marker:
        if state == "missing":
            log.warning("claude binary not found (claude.binary=%s): quick verdicts work, deep analyses and "
                        "screenshot reading wait; install/update the Claude Code VS Code extension or set "
                        "claude.binary", ctx.config.settings.claude.binary)
        elif state == "expired":
            log.warning("claude login expired at %s: deep analyses wait until the next login (%s)",
                        to_db(expires), claude_login_hint())
        elif state == "ok":
            log.info("claude binary: %s (works with VS Code closed)", found)
    ctx.extras[CLAUDE_STATE_KEY] = marker
    return state


async def tsb_job(ctx: AppContext, *, at: datetime | None = None, force: bool = False) -> list[Any]:
    """Weekly TSB check (polled every 6 h; acts at most once per ``check_interval_h``)."""
    settings = ctx.config.settings
    if not settings.sources.tsb.enabled:
        return []
    at = at or now()
    last = await repo.get_state(ctx.db, STATE_TSB_CHECK)
    try:
        last_at = from_db(last) if isinstance(last, str) else None
    except ValueError:
        last_at = None
    results: list[Any] = []
    if force or last_at is None or at - last_at >= timedelta(hours=settings.sources.tsb.check_interval_h):
        try:
            results = await tsb_mod.update_from_tsb(ctx.db, settings=settings, dest_dir=ctx.config.paths.tsb_dir,
                                                    client=ctx.http, at=at)
            await repo.set_state(ctx.db, STATE_TSB_CHECK, to_db(at))
        except Exception as exc:  # noqa: BLE001 - try again at the next poll
            log.warning("TSB check failed: %s", exc)
    fresh = await tsb_mod.freshness(ctx.db, settings=settings, at=at)
    if fresh.stale:
        await send_alert(ctx, "tsb_stale", fresh.message)
    return results


async def backup_job(ctx: AppContext) -> str:
    """Nightly VACUUM INTO + gzip (keep N; sent to Telegram except in minimal mode, U14) and
    retention pruning."""
    paths, ops = ctx.config.paths, ctx.config.settings.ops
    bot = ctx.extras.get("telegram_bot")

    async def send_document(path: Any) -> Any:
        return await bot.send_document(path, caption="Kelepir Radar gece yedeği")

    can_send = (telegram_enabled(ctx) and not minimal_mode(ctx) and bot is not None
                and getattr(bot, "running", False))
    path = await nightly_backup(paths.db_path, paths.backups_dir, keep=ops.backup_keep,
                                send=send_document if can_send else None)
    keep = set(await repo.list_tracked_ids(ctx.db))
    deleted = await _prune(ctx, keep)
    log.info("backup %s written, %d old files pruned", path.name, deleted)
    return path.name


async def _prune(ctx: AppContext, keep: set[int]) -> int:
    paths, ops = ctx.config.paths, ctx.config.settings.ops
    return await asyncio.to_thread(prune_retention, paths.analiz_dir, paths.raw_dir,
                                   analiz_days=ops.analiz_retention_days, raw_days=ops.raw_retention_days,
                                   keep_ids=keep, now=now())


async def claude_test_job(ctx: AppContext) -> bool:
    """Daily one-field-schema test call; alert on failure (spec 7)."""
    day = now().date().isoformat()
    if await repo.get_state(ctx.db, STATE_CLAUDE_TEST) == day:
        return True
    from kelepir.ai import providers

    if providers.ai_choice(ctx).provider != providers.PROVIDER_CLAUDE_CLI:
        return True  # release 1.1: no claude CLI in use ('none' or an API provider): nothing to test
    workdir = ctx.config.paths.analiz_dir / "_test"
    binary = getattr(ctx.pipeline, "claude_binary", None)
    try:
        await claude_cli.test_call(ctx.config.settings, workdir=workdir, db=ctx.db, binary=binary)
    except claude_cli.ClaudeError as exc:
        # An expired / invalid login is a critical alert (also in minimal mode, U14); others are not.
        kind = "claude_auth" if isinstance(exc, claude_cli.ClaudeAuthError) else "claude_test"
        await send_alert(ctx, kind, f"Claude günlük test çağrısı başarısız: {exc.message}")
        return False
    await repo.set_state(ctx.db, STATE_CLAUDE_TEST, day)
    return True


async def healthchecks_job(ctx: AppContext) -> bool | None:
    return await healthchecks_tick(ctx)


async def imap_silence_job(ctx: AppContext) -> bool:
    """Alert when no sahibinden/arabam mail arrived for ``silence_alert_h`` hours (IMAP on)."""
    imap = ctx.config.settings.sources.imap
    if not (imap.enabled and ctx.config.secrets.imap_configured):
        return False
    hours = await marketplace_silence_hours(ctx.db)
    if silence_alert_due(hours, imap):
        await send_alert(ctx, "imap_silence", f"{int(hours or 0)} saattir sahibinden/arabam e-postası gelmedi; "
                                              "Gmail yönlendirme/filtreleri kontrol edin.")
        return True
    return False


async def gozcu_job(ctx: AppContext, *, at: datetime | None = None) -> list[str]:
    """Gözcü watch (decisions.md U12): reminders of tabs that still wait for a verification / show
    an error, and 'Gözcü sessiz' when neither a status nor a capture arrived for
    ``gozcu.silence_alert_min`` minutes inside ``gozcu.active_hours`` (only with ``gozcu.enabled``)."""
    return await gozcu_app.periodic_check(ctx, at=at)


async def detail_queue_job(ctx: AppContext, *, at: datetime | None = None) -> list[int]:
    """Gözcü rows queued for their listing page (rows.json ``detail_queued``, extension 1.3) whose page
    did not come within 24 h leave ⏳ İnceleniyor (``Pipeline.expire_detail_queue``)."""
    expire = getattr(ctx.pipeline, "expire_detail_queue", None)
    return list(await expire(at=at)) if expire is not None else []


async def istek_job(ctx: AppContext, *, at: datetime | None = None) -> dict[str, int]:
    """U29 user link requests: follow-up tokens every ``gozcu.request_followup_h`` hours, one 'Gözcü
    henüz açmadı' note, and ``istekler.json`` rewritten (``kelepir.app.istek.periodic``)."""
    return await istek_app.periodic(ctx, at=at)


async def takip_job(ctx: AppContext, *, at: datetime | None = None) -> dict[str, int]:
    """⭐ Takip (2026-12-01): every tracked sahibinden/arabam listing followed by the Gözcü, news of
    followed listings (sold/removed, price, verdict) to Telegram + panel notices, and the AI of the
    user's own cars (✅ Alınır, followed) in the user lane (``kelepir.app.takip.periodic``)."""
    return await takip_app.periodic(ctx, at=at)


async def stale_jobs_job(ctx: AppContext) -> int | None:
    """Put 'running' jobs whose lease expired back to pending (a killed CLI or a crashed worker);
    jobs this process runs refresh their lease every 30 s, so they are never taken."""
    reset = await reset_stale_jobs(ctx.db)
    if reset:
        log.info("%d orphaned running job(s) back to pending", reset)
        runner = ctx.extras.get("job_runner")
        wake = getattr(runner, "wake", None)
        if callable(wake):
            wake()
    return reset


async def heartbeat_job(ctx: AppContext) -> None:
    """App heartbeat (shown on Durum) + component health lines."""
    await write_heartbeat(ctx)
    registry = get_registry(ctx)
    watcher = ctx.extras.get("imap_watcher")
    if watcher is not None:
        if getattr(watcher, "connected", False):
            registry.set("E-posta (IMAP)", "ok", "bağlı")
        else:
            registry.set("E-posta (IMAP)", "warn", getattr(watcher, "last_error", None) or "bağlı değil",
                         action="Gmail uygulama şifresini kontrol edin")


async def _safe(name: str, coro: Any) -> Any:
    try:
        return await coro
    except Exception:  # noqa: BLE001 - a scheduled job must never kill the scheduler
        log.exception("scheduled job %s failed", name)
        return None


def _wrap(name: str, fn: Any, *args: Any) -> Any:
    async def job() -> Any:
        return await _safe(name, fn(*args))

    job.__name__ = f"kelepir_{name}"
    return job


# --------------------------------------------------------------------------- scheduler


def build_scheduler(ctx: AppContext) -> AsyncIOScheduler:
    """Create (not start) the scheduler with all jobs registered."""
    settings = ctx.config.settings
    tz = tr_tz()
    scheduler = AsyncIOScheduler(
        timezone=tz, job_defaults={"coalesce": True, "misfire_grace_time": DEFAULT_MISFIRE_S, "max_instances": 1}
    )
    start = now()
    notes = settings.notifications
    scheduler.add_job(_wrap("morning", morning_job, ctx), CronTrigger(
        hour=notes.morning_digest_time.hour, minute=notes.morning_digest_time.minute, timezone=tz), id="digest_morning",
        misfire_grace_time=morning_grace_s(notes.morning_digest_time))
    scheduler.add_job(_wrap("evening", evening_job, ctx), CronTrigger(
        hour=notes.evening_digest_time.hour, minute=notes.evening_digest_time.minute, timezone=tz), id="digest_evening")
    scheduler.add_job(_wrap("bundle", bundle_job, ctx), IntervalTrigger(minutes=notes.bundle_interval_min, timezone=tz),
                      id="bundle_hourly")
    scheduler.add_job(_wrap("outbox", outbox_job, ctx), IntervalTrigger(seconds=OUTBOX_FLUSH_S, timezone=tz),
                      id="outbox_flush")
    scheduler.add_job(_wrap("heartbeat", heartbeat_job, ctx), IntervalTrigger(seconds=HEARTBEAT_S, timezone=tz),
                      id="app_heartbeat", next_run_time=start + timedelta(seconds=1))
    scheduler.add_job(_wrap("tsb", tsb_job, ctx), IntervalTrigger(hours=TSB_POLL_H, timezone=tz), id="tsb_check",
                      next_run_time=start + timedelta(minutes=3))
    for index, name in enumerate(SOURCE_NAMES):  # every registered adapter (kelepir.sources.registry)
        section = getattr(settings.sources, name, None)
        if section is None:
            log.warning("source %s has no settings section; not scheduled", name)
            continue
        scheduler.add_job(_wrap(f"source_{name}", source_job, ctx, name),
                          IntervalTrigger(minutes=max(15, section.interval_min), timezone=tz), id=f"source_{name}",
                          next_run_time=start + timedelta(minutes=5 + 3 * index))
    scheduler.add_job(_wrap("stock", stock_job, ctx), IntervalTrigger(hours=STOCK_INTERVAL_H, timezone=tz),
                      id="stock", next_run_time=start + timedelta(minutes=STOCK_STARTUP_DELAY_MIN))
    scheduler.add_job(_wrap("claude_status", claude_status_job, ctx),
                      IntervalTrigger(minutes=CLAUDE_CHECK_MIN, timezone=tz), id="claude_status",
                      next_run_time=start + timedelta(minutes=CLAUDE_CHECK_MIN))
    backup = settings.ops.backup_time
    # No misfire limit: when the PC slept through the backup time, it runs once after wake-up.
    scheduler.add_job(_wrap("backup", backup_job, ctx), CronTrigger(hour=backup.hour, minute=backup.minute, timezone=tz),
                      id="backup_nightly", misfire_grace_time=None)
    scheduler.add_job(_wrap("stale_jobs", stale_jobs_job, ctx), IntervalTrigger(minutes=STALE_JOBS_MIN, timezone=tz),
                      id="stale_jobs")
    scheduler.add_job(_wrap("claude_test", claude_test_job, ctx),
                      CronTrigger(hour=CLAUDE_TEST_TIME.hour, minute=CLAUDE_TEST_TIME.minute, timezone=tz),
                      id="claude_test_daily")
    scheduler.add_job(_wrap("healthchecks", healthchecks_job, ctx),
                      IntervalTrigger(minutes=max(1, settings.ops.healthchecks_interval_min), timezone=tz),
                      id="healthchecks")
    scheduler.add_job(_wrap("imap_silence", imap_silence_job, ctx), IntervalTrigger(hours=1, timezone=tz),
                      id="imap_silence")
    # First run after one interval: a backlog of Gözcü files waiting in the watched folder at start
    # is processed before the silence check could misread the downtime as a silent Gözcü.
    scheduler.add_job(_wrap("gozcu", gozcu_job, ctx),
                      IntervalTrigger(minutes=gozcu_app.CHECK_INTERVAL_MIN, timezone=tz), id="gozcu_check",
                      next_run_time=start + timedelta(minutes=gozcu_app.CHECK_INTERVAL_MIN))
    scheduler.add_job(_wrap("detail_queue", detail_queue_job, ctx),
                      IntervalTrigger(minutes=DETAIL_QUEUE_CHECK_MIN, timezone=tz), id="gozcu_detail_queue",
                      next_run_time=start + timedelta(minutes=DETAIL_QUEUE_CHECK_MIN))
    scheduler.add_job(_wrap("istek", istek_job, ctx), IntervalTrigger(minutes=ISTEK_CHECK_MIN, timezone=tz),
                      id="gozcu_requests", next_run_time=start + timedelta(seconds=20))
    # 2026-12-01: also ~30 s after the start (catch-up of follows / news / the user's AI backlog)
    scheduler.add_job(_wrap("takip", takip_job, ctx), IntervalTrigger(minutes=takip_app.CHECK_INTERVAL_MIN, timezone=tz),
                      id="takip_watch", next_run_time=start + timedelta(seconds=30))
    return scheduler


def morning_grace_s(morning: time) -> int:
    """Misfire grace of the morning digest: it may still run late, until 12:00."""
    deadline = datetime.combine(datetime(2000, 1, 1).date(), MORNING_CATCH_UP_UNTIL)
    start = datetime.combine(deadline.date(), morning)
    seconds = int((deadline - start).total_seconds())
    return seconds if seconds > 0 else DEFAULT_MISFIRE_S


def last_backup_slot(at: datetime, backup_time: time) -> datetime:
    """The most recent scheduled backup time at or before ``at`` (Europe/Istanbul)."""
    at = to_tr(at)
    slot = datetime.combine(at.date(), backup_time, tzinfo=tr_tz())
    return slot if slot <= at else slot - timedelta(days=1)


def backup_due(newest: datetime | None, at: datetime, backup_time: time) -> bool:
    """A catch-up backup is due when none was made since the last scheduled backup time (so
    there is at least one backup per day even when the PC was off or asleep at that time)."""
    return newest is None or newest < last_backup_slot(at, backup_time)


async def startup_catch_up(ctx: AppContext, *, at: datetime | None = None) -> list[str]:
    """Send digests that were missed while the app was not running (once) and schedule a
    backup when none was made since the last scheduled backup time. Returns what was done."""
    at = to_tr(at or now())
    done: list[str] = []
    notes = ctx.config.settings.notifications
    today = at.date()
    morning_at = datetime.combine(today, notes.morning_digest_time, tzinfo=tr_tz())
    evening_at = datetime.combine(today, notes.evening_digest_time, tzinfo=tr_tz())
    if morning_at <= at < datetime.combine(today, MORNING_CATCH_UP_UNTIL, tzinfo=tr_tz()):
        if await _safe("morning_catch_up", morning_job(ctx, at=at)):
            done.append("morning")
    if at >= evening_at and await _safe("evening_catch_up", evening_job(ctx, at=at)):
        done.append("evening")
    backups = list_backups(ctx.config.paths.backups_dir)
    newest = None
    if backups:
        try:
            newest = datetime.fromtimestamp(backups[0].stat().st_mtime, tz=tr_tz())
        except OSError:
            newest = None
    if backup_due(newest, at, ctx.config.settings.ops.backup_time):
        scheduler = ctx.extras.get("scheduler")
        if isinstance(scheduler, AsyncIOScheduler) and scheduler.running:
            scheduler.add_job(_wrap("backup_catch_up", backup_job, ctx),
                              DateTrigger(run_date=at + timedelta(minutes=BACKUP_CATCH_UP_DELAY_MIN), timezone=tr_tz()),
                              id="backup_catch_up", replace_existing=True, misfire_grace_time=None)
            done.append("backup_scheduled")
    return done
