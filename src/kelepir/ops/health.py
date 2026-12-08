"""Health (spec 9, Durum page). Owner: G (interface).

Sources (source_health), queue (job counts), Claude quota/usage (claude_run) and credential
expiry, last errors, TSB freshness. healthchecks.io ping every 5 min only when the scheduler, DB
writes (and Telegram polling, if enabled) are healthy.

Components report their own state through the :class:`HealthRegistry` kept in
``ctx.extras["health_registry"]`` (``get_registry(ctx).set("imap", "ok")``). Objects the
integration puts into ``ctx.extras`` are inspected duck-typed: ``"scheduler"`` (``.running``)
and ``"telegram_bot"`` (``.running``, ``.conflict``, ``.last_error``). Critical items (DB writes,
scheduler, Telegram polling) decide :attr:`HealthReport.ok` and therefore the dead-man's-switch
ping; everything else can only warn.
"""

from __future__ import annotations

import asyncio
import logging
import os
import threading
from collections.abc import Mapping
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Literal

import httpx
from pydantic import Field

from kelepir.ai import claude_cli, providers
from kelepir.core.context import AppContext
from kelepir.core.enums import JobLane, JobState
from kelepir.core.models import KModel, loads
from kelepir.core.timeutil import from_db, now, start_of_day, to_db, to_tr
from kelepir.db import repo
from kelepir.ops.backup import list_backups
from kelepir.sources.blocking import BLOCKED_STATE, blocked_until

log = logging.getLogger(__name__)

Status = Literal["ok", "warn", "error", "off"]
STATUS_LABELS_TR: dict[str, str] = {"ok": "çalışıyor", "warn": "uyarı", "error": "hata", "off": "kapalı"}
REGISTRY_KEY = "health_registry"
# Every corporate crawler with an adapter (kelepir.sources.registry.SOURCE_CLASSES); the fallback
# when the settings model cannot be read.
CORPORATE_SOURCES = ("renew", "toyota", "otokoc", "ford2el", "otoshops", "intercity", "nissan_nic")
# ``sources.*`` sections that are not corporate crawlers (same list as notify.actions; ops may not
# import notify).
NON_CORPORATE_SOURCES = ("imap", "watch_folder", "tsb")
# source_health.state values -> Durum text ('blocked' = bot challenge, kelepir.sources.blocking).
SOURCE_STATE_LABELS_TR: dict[str, str] = {
    "ok": "çalışıyor",
    "error": "hata",
    "failing": "hata",
    "down": "erişilemiyor",
    BLOCKED_STATE: "bot engeli — 24 saat istek yok",
    "unknown": "henüz taranmadı",
}
CREDENTIAL_WARN_DAYS = 3
BACKUP_WARN_DAYS = 2
ACTIVITY_DAYS = 7
STATE_IMAP_LAST_CHECK = "imap.last_check_at"  # = kelepir.inbox.imap_client.STATE_LAST_CHECK
# processed_email.kind values (kelepir.inbox.router.MailKind) per input row of the Durum page.
MAIL_INPUTS: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("sahibinden uyarı e-postası", ("sahibinden_alert",)),
    ("arabam uyarı e-postası", ("arabam_alert",)),
    ("Favori bildirimi e-postası", ("favourite_price_drop", "favourite_removed")),
    ("Push e-postası (MacroDroid)", ("push",)),
)
# observation.channel values of what the user sends directly (Durum 'Girdiler').
USER_CHANNEL_INPUTS: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("Telegram (gönderdiğin ilanlar)", ("telegram",)),
    ("Panel → Yeni analiz", ("panel",)),
    ("Chrome eklentisi / izlenen klasör (ilan)", ("watch_folder", "extension")),
)


def claude_login_hint(env: Mapping[str, str] | None = None) -> str:
    """What to do when the Claude login expired: on the PC (VS Code) or on the server (setup-token).

    The server entrypoint provides the subscription token as CLAUDE_CODE_OAUTH_TOKEN(_FILE); only
    the variable's presence is checked, its value is never read into messages or logs.
    """
    env = os.environ if env is None else env
    if env.get("CLAUDE_CODE_OAUTH_TOKEN") or env.get("CLAUDE_CODE_OAUTH_TOKEN_FILE"):
        return "sunucuda 'claude setup-token' ile yeni token alıp 'deploy/set-token.sh' ile kaydedin"
    return "VS Code'da Claude Code'a yeniden giriş yapın (sunucuda: claude setup-token + set-token.sh)"


def corporate_source_names(settings: Any, extra: Any = ()) -> list[str]:
    """Corporate crawler names: every ``sources.<name>`` with a switch and a registered crawler
    (``kelepir.sources.registry.SOURCE_NAMES``), except the non-crawler inputs.

    Derived from the settings model; sections without an adapter (2plan, SUV Market, Ayvens) are
    left out. ``extra`` adds names seen in source_health. Falls back to :data:`CORPORATE_SOURCES`.
    """
    from kelepir.sources.registry import SOURCE_NAMES  # lazy: imports every crawler module

    sources = getattr(settings, "sources", None)
    fields = getattr(type(sources), "model_fields", None) if sources is not None else None
    names = [
        name for name in (fields or {})
        if name not in NON_CORPORATE_SOURCES and name in SOURCE_NAMES
        and isinstance(getattr(getattr(sources, name, None), "enabled", None), bool)
    ] or list(CORPORATE_SOURCES)
    return names + [n for n in extra if n not in names and n not in NON_CORPORATE_SOURCES]


class HealthItem(KModel):
    name: str
    status: Literal["ok", "warn", "error", "off"]
    detail: str = ""
    action: str | None = None
    critical: bool = False

    @property
    def status_tr(self) -> str:
        return STATUS_LABELS_TR.get(self.status, self.status)


class SourceStatus(KModel):
    name: str
    enabled: bool = True
    state: str = "unknown"
    last_ok_at: datetime | None = None
    last_error: str | None = None
    last_error_at: datetime | None = None
    baseline_done: bool = False
    blocked_until: datetime | None = None  # bot-challenge back-off (no request before this time)

    @property
    def state_tr(self) -> str:
        """Turkish state for Durum ('bot engeli — 24 saat istek yok' for a blocked source)."""
        if self.blocked_until is not None:
            return f"{SOURCE_STATE_LABELS_TR[BLOCKED_STATE]} ({to_tr(self.blocked_until):%d.%m %H:%M} sonrasına kadar)"
        return SOURCE_STATE_LABELS_TR.get(self.state, self.state)


class ErrorEntry(KModel):
    at: datetime | None = None
    where: str
    message: str


class InputActivity(KModel):
    """When an input last delivered something (Durum page: 'Girdiler')."""

    name: str
    enabled: bool = True
    last_at: datetime | None = None
    detail: str = ""


class ClaudeStatus(KModel):
    runs_today: int = 0
    auto_jobs_today: int = 0
    auto_cap: int = 0
    tokens_today: int = 0
    cost_today_usd: float = 0.0
    last_run_at: datetime | None = None
    last_error_class: str | None = None
    credential_expires_at: datetime | None = None
    parked_jobs: int = 0
    binary_found: bool | None = None  # None = not checked
    binary_name: str | None = None  # file name only (never the user's home path in messages)
    cli_version: str | None = None  # from app_state claude.last_run (kelepir.ai.claude_cli)
    cli_tested: bool | None = None
    last_run_ok: bool | None = None
    last_message: str | None = None  # Turkish message of the last failed run
    last_denials: int = 0  # permission denials of the last run (WebFetch/Read refused)
    ai_off: bool = False  # U34: ai.provider none - the queue claims no job, verdicts are the rules' own
    waiting_jobs: int = 0  # pending/parked AI jobs (they wait while the AI is off)


class StatusSnapshot(KModel):
    """Details for the Durum page and ``kelepir durum``."""

    generated_at: datetime
    queue: dict[str, dict[str, int]] = Field(default_factory=dict)
    failed_jobs_24h: int = 0
    claude: ClaudeStatus = Field(default_factory=ClaudeStatus)
    sources: list[SourceStatus] = Field(default_factory=list)
    tsb_rev: str | None = None
    tsb_month: str | None = None
    tsb_downloaded_at: datetime | None = None
    outbox_pending: int = 0
    outbox_failed_24h: int = 0
    last_errors: list[ErrorEntry] = Field(default_factory=list)
    last_backup: str | None = None
    last_backup_at: datetime | None = None
    inputs: list[InputActivity] = Field(default_factory=list)


class HealthReport(KModel):
    ok: bool
    items: list[HealthItem] = Field(default_factory=list)
    snapshot: StatusSnapshot | None = None

    def one_line(self) -> str:
        """Single Turkish health line for the 21:30 message ('Her şey çalışıyor' or the problem)."""
        problems = [i for i in self.items if i.status in ("error", "warn")]
        if not problems:
            return "Her şey çalışıyor ✅"
        problems.sort(key=lambda i: (i.status != "error", not i.critical))
        first = problems[0]
        text = f"⚠️ {first.name}: {first.detail}" if first.detail else f"⚠️ {first.name}: {first.status_tr}"
        if first.action:
            text += f" → {first.action}"
        if len(problems) > 1:
            text += f" (+{len(problems) - 1} uyarı, /durum)"
        return text


class HealthRegistry:
    """Thread-safe component health table (components call ``set``; ``collect_health`` reads)."""

    def __init__(self) -> None:
        self._items: dict[str, HealthItem] = {}
        self._lock = threading.Lock()

    def set(
        self, name: str, status: Status, detail: str = "", *, critical: bool = False, action: str | None = None
    ) -> None:
        item = HealthItem(name=name, status=status, detail=detail, critical=critical, action=action)
        with self._lock:
            self._items[name] = item

    def clear(self, name: str) -> None:
        with self._lock:
            self._items.pop(name, None)

    def items(self) -> list[HealthItem]:
        with self._lock:
            return list(self._items.values())


def get_registry(ctx: AppContext) -> HealthRegistry:
    """The context's registry (created on first use)."""
    registry = ctx.extras.get(REGISTRY_KEY)
    if not isinstance(registry, HealthRegistry):
        registry = HealthRegistry()
        ctx.extras[REGISTRY_KEY] = registry
    return registry


# --------------------------------------------------------------------------- snapshot


def _usage_tokens(usage_json: str | None) -> int:
    usage = loads(usage_json) if usage_json else None
    if not isinstance(usage, dict):
        return 0
    return sum(int(v) for k, v in usage.items() if k.endswith("_tokens") and isinstance(v, (int, float)))


def _ts(value: Any) -> datetime | None:
    try:
        return from_db(value) if isinstance(value, str) else None
    except ValueError:
        return None


def _newest_subfolder_mtime(folder: Path) -> float | None:
    """Modification time of the newest sub folder (the watcher makes one per processed group)."""
    newest: float | None = None
    try:
        children = list(Path(folder).iterdir())
    except OSError:
        return None
    for child in children:
        try:
            if child.is_dir():
                stamp = child.stat().st_mtime
                newest = stamp if newest is None else max(newest, stamp)
        except OSError:
            continue
    return newest


def _fmt_short(value: datetime | None) -> str:
    return f"{to_tr(value):%d.%m %H:%M}" if value is not None else "—"


_UNCHECKED: Any = object()


async def _claude_binary(ctx: AppContext) -> Any:
    """The claude program this app would run (Path), None when none is found, or ``_UNCHECKED``.

    A binary given to the pipeline (tests, fake claude) counts as found; otherwise the same
    discovery as the claude calls (VS Code bundle on Windows, PATH on Linux, settings override).
    """
    override = getattr(ctx.pipeline, "claude_binary", None)
    if override is not None:
        first = override[0] if isinstance(override, (list, tuple)) and override else override
        return Path(str(first))
    try:
        return await asyncio.to_thread(claude_cli.discover_binary, ctx.config.settings)
    except Exception:  # the check is informative; never break the Durum page
        log.debug("claude binary discovery failed", exc_info=True)
        return _UNCHECKED


async def _input_activity(ctx: AppContext, at: datetime, sources: list[SourceStatus]) -> list[InputActivity]:
    """Last delivery per input: alert/push mails, the watched folder and each corporate source."""
    db, settings, paths = ctx.db, ctx.config.settings, ctx.config.paths
    since = to_db(at - timedelta(days=ACTIVITY_DAYS))
    week = f"son {ACTIVITY_DAYS} günde"
    imap_on = bool(settings.sources.imap.enabled)
    mail: dict[str, tuple[datetime | None, int]] = {}
    for row in await db.fetchall(
        "SELECT kind, MAX(processed_at) AS last_at, SUM(CASE WHEN processed_at >= ? THEN 1 ELSE 0 END) AS n "
        "FROM processed_email WHERE kind IS NOT NULL GROUP BY kind",
        (since,),
    ):
        kind = str(row["kind"]).removeprefix("error:")
        last, count = _ts(row["last_at"]), int(row["n"] or 0)
        old_last, old_count = mail.get(kind, (None, 0))
        mail[kind] = (max((t for t in (last, old_last) if t is not None), default=None), old_count + count)
    items: list[InputActivity] = []
    for label, kinds in MAIL_INPUTS:
        stamps = [mail[k][0] for k in kinds if k in mail and mail[k][0] is not None]
        count = sum(mail[k][1] for k in kinds if k in mail)
        items.append(InputActivity(name=label, enabled=imap_on, last_at=max(stamps) if stamps else None,
                                   detail=f"{week} {count} e-posta" if stamps else "henüz gelmedi"))
    checked = _ts(await repo.get_state(db, STATE_IMAP_LAST_CHECK))
    items.append(InputActivity(name="E-posta kutusu (IMAP) kontrolü", enabled=imap_on, last_at=checked,
                               detail="son kontrol" if checked else "henüz bağlanmadı"))
    folder_stamp = await asyncio.to_thread(_newest_subfolder_mtime, paths.processed_dir)
    folder_at = to_tr(datetime.fromtimestamp(folder_stamp, tz=at.tzinfo)) if folder_stamp is not None else None
    items.append(InputActivity(name="İzlenen klasör (Downloads\\Kelepir\\gelen)",
                               enabled=bool(settings.sources.watch_folder.enabled), last_at=folder_at,
                               detail="son işlenen dosya grubu" if folder_at else "henüz dosya işlenmedi"))
    channels = {
        r["channel"]: r for r in await db.fetchall(
            "SELECT channel, MAX(observed_at) AS last_at, "
            "COUNT(DISTINCT CASE WHEN observed_at >= ? THEN listing_id END) AS n FROM observation GROUP BY channel",
            (since,),
        )
    }
    telegram_on = bool(settings.telegram.enabled and ctx.config.secrets.telegram_configured)
    for label, names in USER_CHANNEL_INPUTS:
        stamps = [_ts(channels[c]["last_at"]) for c in names if c in channels]
        found = [s for s in stamps if s is not None]
        count = sum(int(channels[c]["n"] or 0) for c in names if c in channels)
        enabled = telegram_on if "telegram" in names else (
            bool(settings.sources.watch_folder.enabled) if "watch_folder" in names else True)
        items.append(InputActivity(name=label, enabled=enabled, last_at=max(found) if found else None,
                                   detail=f"{week} {count} ilan" if found else "henüz ilan gelmedi"))
    listing_rows = {
        r["source"]: r for r in await db.fetchall(
            "SELECT source, MAX(last_seen) AS last_seen, SUM(CASE WHEN first_seen >= ? THEN 1 ELSE 0 END) AS n "
            "FROM listing GROUP BY source",
            (since,),
        )
    }
    for src in sources:
        row = listing_rows.get(src.name) or {}
        last = _ts(row.get("last_seen"))
        detail = f"{week} {int(row.get('n') or 0)} yeni ilan · son başarılı tarama {_fmt_short(src.last_ok_at)}"
        items.append(InputActivity(name=f"Kaynak {src.name}", enabled=src.enabled, last_at=last, detail=detail))
    return items


async def status_snapshot(ctx: AppContext) -> StatusSnapshot:
    """Read-only status details (queue, Claude usage, sources, TSB, outbox, errors, backup)."""
    db = ctx.db
    settings = ctx.config.settings
    at = now()
    day = start_of_day(at)
    since_24h = to_db(at - timedelta(hours=24))

    queue: dict[str, dict[str, int]] = {}
    for row in await db.fetchall("SELECT lane, state, COUNT(*) AS n FROM job GROUP BY lane, state"):
        queue.setdefault(row["lane"], {})[row["state"]] = int(row["n"])
    failed_jobs = int(
        await db.fetchval("SELECT COUNT(*) FROM job WHERE state = 'failed' AND updated_at >= ?", (since_24h,), 0)
    )

    runs = await db.fetchall("SELECT usage_json, cost_usd FROM claude_run WHERE started_at >= ?", (to_db(day),))
    last_run = await db.fetchone("SELECT started_at, error_class FROM claude_run ORDER BY started_at DESC, id DESC LIMIT 1")
    credential = await db.fetchval(
        "SELECT credential_expires_at FROM claude_run WHERE credential_expires_at IS NOT NULL "
        "ORDER BY started_at DESC, id DESC LIMIT 1"
    )
    last_state = await repo.get_state(db, claude_cli.STATE_LAST_RUN)
    last_info = last_state if isinstance(last_state, dict) else {}
    binary = await _claude_binary(ctx)
    claude = ClaudeStatus(
        runs_today=len(runs),
        auto_jobs_today=await repo.count_jobs(db, lane=JobLane.A, started_since=day),
        auto_cap=settings.claude.caps.auto_daily_cap,
        tokens_today=sum(_usage_tokens(r["usage_json"]) for r in runs),
        cost_today_usd=round(sum(float(r["cost_usd"] or 0) for r in runs), 4),
        last_run_at=_ts(last_run["started_at"]) if last_run else None,
        last_error_class=last_run["error_class"] if last_run else None,
        credential_expires_at=_ts(credential),
        parked_jobs=await repo.count_jobs(db, states=[JobState.PARKED]),
        binary_found=None if binary is _UNCHECKED else binary is not None,
        binary_name=binary.name if isinstance(binary, Path) else None,
        cli_version=str(last_info["cli_version"]) if last_info.get("cli_version") else None,
        cli_tested=last_info.get("cli_tested") if isinstance(last_info.get("cli_tested"), bool) else None,
        last_run_ok=last_info.get("ok") if isinstance(last_info.get("ok"), bool) else None,
        last_message=str(last_info["message"])[:300] if last_info.get("message") else None,
        last_denials=int(last_info.get("denials") or 0) if isinstance(last_info.get("denials"), int) else 0,
        ai_off=not providers.ai_enabled(ctx),
        waiting_jobs=await repo.count_jobs(db, states=[JobState.PENDING, JobState.PARKED]),
    )

    sources: list[SourceStatus] = []
    rows = {r["source"]: r for r in await repo.list_source_health(db)}
    names = corporate_source_names(settings, extra=list(rows))
    for name in names:
        section = getattr(settings.sources, name, None)
        row = rows.get(name) or {}
        state = row.get("state") or "unknown"
        until = None
        if state == BLOCKED_STATE:
            try:
                until = await blocked_until(db, name, at=at)
            except Exception:  # informative only
                log.debug("blocked_until failed for %s", name, exc_info=True)
        sources.append(
            SourceStatus(
                name=name,
                enabled=bool(getattr(section, "enabled", True)),
                state=state,
                last_ok_at=_ts(row.get("last_ok_at")),
                last_error=row.get("last_error"),
                last_error_at=_ts(row.get("last_error_at")),
                baseline_done=bool(row.get("baseline_done")),
                blocked_until=until,
            )
        )

    tsb = await db.fetchone("SELECT rev, month, downloaded_at FROM tsb_file ORDER BY downloaded_at DESC LIMIT 1")
    outbox_pending = int(await db.fetchval("SELECT COUNT(*) FROM outbox WHERE state = 'pending'", (), 0))
    outbox_failed = int(
        await db.fetchval("SELECT COUNT(*) FROM outbox WHERE state = 'failed' AND created_at >= ?", (since_24h,), 0)
    )

    errors: list[ErrorEntry] = []
    for row in await db.fetchall(
        "SELECT kind, error, updated_at FROM job WHERE error IS NOT NULL ORDER BY updated_at DESC LIMIT 5"
    ):
        errors.append(ErrorEntry(at=_ts(row["updated_at"]), where=f"iş: {row['kind']}", message=row["error"]))
    for row in await db.fetchall(
        "SELECT kind, error_class, started_at FROM claude_run WHERE error_class IS NOT NULL "
        "ORDER BY started_at DESC LIMIT 5"
    ):
        errors.append(ErrorEntry(at=_ts(row["started_at"]), where=f"claude: {row['kind']}", message=row["error_class"]))
    for row in await db.fetchall(
        "SELECT kind, error, created_at FROM outbox WHERE error IS NOT NULL ORDER BY id DESC LIMIT 5"
    ):
        errors.append(ErrorEntry(at=_ts(row["created_at"]), where=f"bildirim: {row['kind']}", message=row["error"]))
    for src in sources:
        if src.last_error:
            errors.append(ErrorEntry(at=src.last_error_at, where=f"kaynak: {src.name}", message=src.last_error))
    floor = datetime.min.replace(tzinfo=at.tzinfo)
    errors.sort(key=lambda e: e.at or floor, reverse=True)

    backups = list_backups(ctx.config.paths.backups_dir)
    last_backup_at = None
    if backups:
        try:
            last_backup_at = to_tr(datetime.fromtimestamp(backups[0].stat().st_mtime, tz=at.tzinfo))
        except OSError:
            last_backup_at = None

    try:
        inputs = await _input_activity(ctx, at, sources)
    except Exception:  # the activity table is informative; it must not hide the rest of the page
        log.warning("input activity could not be read", exc_info=True)
        inputs = []

    return StatusSnapshot(
        generated_at=at,
        queue=queue,
        failed_jobs_24h=failed_jobs,
        claude=claude,
        sources=sources,
        tsb_rev=tsb["rev"] if tsb else None,
        tsb_month=tsb["month"] if tsb else None,
        tsb_downloaded_at=_ts(tsb["downloaded_at"]) if tsb else None,
        outbox_pending=outbox_pending,
        outbox_failed_24h=outbox_failed,
        last_errors=errors[:10],
        last_backup=backups[0].name if backups else None,
        last_backup_at=last_backup_at,
        inputs=inputs,
    )


# --------------------------------------------------------------------------- health items


async def _db_item(ctx: AppContext) -> HealthItem:
    try:
        await repo.set_state(ctx.db, "health.db_probe", to_db(now()))
    except Exception:
        log.warning("database write probe failed", exc_info=True)
        return HealthItem(
            name="Veritabanı",
            status="error",
            detail="yazılamıyor (disk dolu, izin yok ya da dosya kilitli olabilir; ayrıntılar log dosyasında)",
            action="disk alanını/izinleri kontrol edip uygulamayı yeniden başlatın",
            critical=True,
        )
    return HealthItem(name="Veritabanı", status="ok", detail="yazma çalışıyor", critical=True)


def _scheduler_item(ctx: AppContext) -> HealthItem:
    scheduler = ctx.extras.get("scheduler")
    if scheduler is None:
        return HealthItem(name="Zamanlayıcı", status="off", detail="bu süreçte çalışmıyor")
    if getattr(scheduler, "running", False):
        return HealthItem(name="Zamanlayıcı", status="ok", critical=True)
    return HealthItem(
        name="Zamanlayıcı", status="error", detail="durdu", action="uygulamayı yeniden başlatın", critical=True
    )


def _telegram_item(ctx: AppContext) -> HealthItem:
    settings, secrets = ctx.config.settings, ctx.config.secrets
    if not (settings.telegram.enabled and secrets.telegram_configured):
        return HealthItem(name="Telegram", status="off", detail="ayarlı değil (Ayarlar → Telegram)")
    bot = ctx.extras.get("telegram_bot")
    if bot is None:
        return HealthItem(name="Telegram", status="off", detail="bu süreçte çalışmıyor")
    if getattr(bot, "conflict", False):
        return HealthItem(
            name="Telegram",
            status="error",
            detail="409 Conflict: aynı bot başka bir programda da çalışıyor",
            action="diğer programı kapatın",
            critical=True,
        )
    if getattr(bot, "running", False):
        return HealthItem(name="Telegram", status="ok", detail="dinliyor", critical=True)
    detail = getattr(bot, "last_error", None) or "polling durdu"
    return HealthItem(
        name="Telegram", status="error", detail=str(detail), action="uygulamayı yeniden başlatın", critical=True
    )


def _snapshot_items(snap: StatusSnapshot, ctx: AppContext, at: datetime) -> list[HealthItem]:
    settings = ctx.config.settings
    items: list[HealthItem] = []

    pending = sum(states.get("pending", 0) for states in snap.queue.values())
    running = sum(states.get("running", 0) for states in snap.queue.values())
    if snap.failed_jobs_24h:
        items.append(HealthItem(name="Kuyruk", status="warn",
                                detail=f"son 24 saatte {snap.failed_jobs_24h} iş başarısız",
                                action="Durum sayfasındaki son hatalara bakın"))
    elif snap.claude.ai_off:
        items.append(HealthItem(name="Kuyruk", status="ok",
                                detail=f"yapay zekâ kapalı: bekleyen {snap.claude.waiting_jobs} iş çalıştırılmaz"))
    else:
        items.append(HealthItem(name="Kuyruk", status="ok", detail=f"bekleyen {pending}, çalışan {running}"))

    claude = snap.claude
    if claude.ai_off:
        # U34: no AI call is made, so a missing claude program or an expired login is not a problem
        items.append(HealthItem(name="Yapay zekâ", status="ok",
                                detail="kapalı (ai.provider: none): kararları kurallar veriyor"))
    elif claude.binary_found is False:
        items.append(HealthItem(
            name="Claude programı", status="error",
            detail="claude programı bulunamadı: ekran görüntüsü okuma ve derin analiz çalışmaz",
            action="VS Code'da Claude Code eklentisini kurup bir kez giriş yapın ya da config/settings.yaml → "
                   "claude.binary yolunu girin"))
    expires = claude.credential_expires_at
    login_hint = claude_login_hint()
    if expires is not None and expires <= at:
        items.append(HealthItem(name="Claude", status="error", detail="oturumun süresi dolmuş", action=login_hint))
    elif claude.last_error_class and "auth" in claude.last_error_class.lower():
        items.append(HealthItem(name="Claude", status="error", detail="kimlik doğrulama hatası", action=login_hint))
    elif claude.parked_jobs:
        items.append(HealthItem(name="Claude", status="warn",
                                detail=f"kullanım sınırı: {claude.parked_jobs} otomatik analiz beklemede"))
    elif expires is not None and expires <= at + timedelta(days=CREDENTIAL_WARN_DAYS):
        items.append(HealthItem(name="Claude", status="warn", detail=f"oturum {expires:%d.%m %H:%M} tarihinde bitiyor",
                                action=f"süre dolmadan: {login_hint}"))
    else:
        items.append(HealthItem(name="Claude", status="ok",
                                detail=f"bugün {claude.runs_today} çağrı (otomatik {claude.auto_jobs_today}/"
                                       f"{claude.auto_cap})"))

    for src in snap.sources:
        if not src.enabled:
            continue
        if src.state == BLOCKED_STATE:
            items.append(HealthItem(name=f"Kaynak {src.name}", status="warn", detail=src.state_tr,
                                    action="engel aşılmaya çalışılmaz; süre dolunca kaynak kendiliğinden yeniden "
                                           "denenir, sürerse Ayarlar'dan kapatın"))
            continue
        failing = src.last_error_at is not None and (src.last_ok_at is None or src.last_error_at > src.last_ok_at)
        if failing or src.state in ("error", "failing", "down"):
            items.append(HealthItem(name=f"Kaynak {src.name}", status="warn",
                                    detail=(src.last_error or src.state)[:160],
                                    action="geçici olabilir; sürerse Ayarlar'dan kapatın"))

    if snap.tsb_downloaded_at is None:
        if settings.sources.tsb.enabled:
            items.append(HealthItem(name="TSB", status="warn", detail="kasko listesi yüklenmedi",
                                    action="kelepir tsb-import komutunu çalıştırın"))
    elif snap.tsb_downloaded_at < at - timedelta(days=settings.sources.tsb.stale_alert_days):
        items.append(HealthItem(name="TSB", status="warn", detail=f"liste eski ({snap.tsb_month or snap.tsb_rev})",
                                action="kelepir tsb-import"))
    else:
        items.append(HealthItem(name="TSB", status="ok", detail=snap.tsb_month or snap.tsb_rev or ""))

    if snap.outbox_failed_24h:
        items.append(HealthItem(name="Bildirimler", status="warn",
                                detail=f"son 24 saatte {snap.outbox_failed_24h} bildirim gönderilemedi"))

    if snap.last_backup_at is None:
        items.append(HealthItem(name="Yedek", status="off", detail="henüz yedek alınmadı"))
    elif snap.last_backup_at < at - timedelta(days=BACKUP_WARN_DAYS):
        items.append(HealthItem(name="Yedek", status="warn", detail=f"son yedek {snap.last_backup_at:%d.%m.%Y}",
                                action="gece yedeği çalışmıyor olabilir"))
    else:
        items.append(HealthItem(name="Yedek", status="ok", detail=f"son yedek {snap.last_backup_at:%d.%m %H:%M}"))
    return items


async def collect_health(ctx: AppContext) -> HealthReport:
    """Gather the health of all components."""
    items = [await _db_item(ctx), _scheduler_item(ctx), _telegram_item(ctx)]
    items.extend(get_registry(ctx).items())
    snapshot: StatusSnapshot | None = None
    try:
        snapshot = await status_snapshot(ctx)
        items.extend(_snapshot_items(snapshot, ctx, snapshot.generated_at))
    except Exception:
        log.exception("status snapshot failed")
        items.append(HealthItem(name="Durum", status="warn", detail="ayrıntılar okunamadı (ayrıntılar log dosyasında)"))
    ok = not any(i.status == "error" and i.critical for i in items)
    return HealthReport(ok=ok, items=items, snapshot=snapshot)


async def ping_healthchecks(client: httpx.AsyncClient, url: str) -> bool:
    """Ping the dead-man's switch; returns success. The URL is secret: it is never logged."""
    try:
        response = await client.get(url, timeout=10.0)
    except Exception as exc:
        log.warning("healthchecks ping failed: %s", type(exc).__name__)
        return False
    if 200 <= response.status_code < 300:
        return True
    log.warning("healthchecks ping returned HTTP %s", response.status_code)
    return False


async def healthchecks_tick(ctx: AppContext) -> bool | None:
    """Scheduler job: ping only when healthy. None = disabled (no URL configured)."""
    secret = ctx.config.secrets.healthchecks.ping_url
    if secret is None:
        return None
    report = await collect_health(ctx)
    if not report.ok:
        log.warning("healthchecks ping skipped: %s", report.one_line())
        return False
    return await ping_healthchecks(ctx.http, secret.get_secret_value())
