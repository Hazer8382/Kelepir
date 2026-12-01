"""Gözcü monitoring and alerts (decisions.md U12). Owner: INTEGRATION.

The Gözcü (extension 1.2 in the user's own Chrome, separate Windows VM) sends result-page captures
and status files through the watched folder; :mod:`kelepir.ingest.gozcu` reads them. This module
keeps the state in ``app_state`` and alerts the user on Telegram (outbox, deduplicated per
incident). It never touches the watched sites.

- :func:`record_status`: latest state per site (the worst tab wins) and the heartbeat; when a tab
  enters 'doğrulama bekliyor' or 'hata' one alert per incident, a recovery note when it watches
  again ('izleniyor'). A stopped tab ends its incident without a note (the user stopped it). An
  error the Gözcü retries by itself (its message says 'yeniden dener' / 'denemeye devam ediyor':
  a network blip, an empty page) is alerted only when it lasts :data:`TRANSIENT_GRACE`.
- :func:`record_capture`: the last capture per site (activity).
- :func:`periodic_check` (scheduler, every :data:`CHECK_INTERVAL_MIN` min, only when
  ``gozcu.enabled``): a reminder every 2 h (at most :data:`MAX_REMINDERS`) while an incident lasts,
  and 'Gözcü sessiz' when neither a status nor a capture arrived for ``gozcu.silence_alert_min``
  minutes (never less than the Gözcü's own ``heartbeat_min`` + 15) inside the active hours: the
  window the Gözcü reported in its last status (it sends nothing outside it), else
  ``gozcu.active_hours``. Repeated at most every 2 h; the timer starts at the beginning of the
  active window, so the night never counts; nothing before the first contact and nothing while
  its last status said that no tab is watched. Activity after a silence alert sends one
  'yeniden haber veriyor' note.
- A status file lists every watched tab: a site missing from it is no longer watched (state
  'durduruldu', its incident closed without a note).
- Telegram minimal mode (``telegram.minimal``, decisions.md U14, the default): only the critical
  alerts are sent: a tab stopped on a verification wall (once per incident, reminders at most every
  6 h) and 'Gözcü sessiz' (repeated at most every 6 h). Tab errors, recovery notes ('yeniden
  izleniyor', 'yeniden haber veriyor') are not sent; the state is still kept for Durum / /durum.

All state changes run under one lock per database (the watcher and the scheduler may both write).
"""

from __future__ import annotations

import asyncio
import logging
import weakref
from collections.abc import Mapping
from datetime import datetime, time, timedelta
from typing import Any

from kelepir.app.runtime import send_text
from kelepir.config.settings import parse_hours
from kelepir.core.context import AppContext
from kelepir.core.timeutil import from_db, in_window, now, to_db, to_tr
from kelepir.db import repo
from kelepir.ingest.gozcu import (
    IGNORED_SITES,
    STATE_ALERTS,
    STATE_HEARTBEAT,
    STATE_LAST_CAPTURE,
    STATE_SITES,
    GozcuStatus,
    TabState,
    active_window_start,
    day_key,
    last_activity,
    site_label,
)
from kelepir.normalize.text import fold
from kelepir.notify.templates import escape_html

log = logging.getLogger(__name__)

CHECK_INTERVAL_MIN = 10
REMINDER_INTERVAL = timedelta(hours=2)
SILENCE_REPEAT = timedelta(hours=2)
# Telegram minimal mode (decisions.md U14): reminders and repeated silence alerts at most every 6 h.
MINIMAL_REPEAT = timedelta(hours=6)
MAX_REMINDERS = 3
TRANSIENT_GRACE = timedelta(minutes=30)


def _minimal(ctx: AppContext) -> bool:
    return bool(ctx.config.settings.telegram.minimal)


def _alerted(ctx: AppContext, state: TabState) -> bool:
    """Incident states that reach Telegram: a verification wall and an error; in minimal mode (U14)
    only the verification wall (a tab error is shown on Durum / in /durum)."""
    return state is TabState.VERIFICATION or (state.is_incident and not _minimal(ctx))

_LOCKS: weakref.WeakKeyDictionary[Any, asyncio.Lock] = weakref.WeakKeyDictionary()


def _lock(db: Any) -> asyncio.Lock:
    lock = _LOCKS.get(db)
    if lock is None:
        lock = _LOCKS[db] = asyncio.Lock()
    return lock


def _dict(value: object) -> dict[str, Any]:
    return dict(value) if isinstance(value, Mapping) else {}


def _time(value: object) -> datetime | None:
    try:
        return from_db(value) if isinstance(value, str) and value else None
    except ValueError:
        return None


def _alerts(value: object) -> dict[str, Any]:
    data = _dict(value)
    data["sites"] = {str(k): _dict(v) for k, v in _dict(data.get("sites")).items()}
    data["silence"] = _dict(data.get("silence")) or None
    return data


def _duration_tr(minutes: int) -> str:
    """'50 dakika', '3 saat' (a silence)."""
    return f"{minutes // 60} saat" if minutes >= 120 else f"{minutes} dakika"


def _duration_since_tr(minutes: int) -> str:
    """'50 dakikadır', '3 saattir'."""
    return f"{minutes // 60} saattir" if minutes >= 120 else f"{minutes} dakikadır"


# --------------------------------------------------------------------------- texts (Telegram HTML)


def incident_text(site: str, state: TabState, detail: str | None = None) -> str:
    """First alert of an incident (extension 1.2: a wall stops the tab; the user solves it in the
    page and clicks 'Yeniden başlat' in the extension's Gözcü section)."""
    label = escape_html(site_label(site))
    if state is TabState.VERIFICATION:
        lines = [f"🧩 <b>Gözcü: {label} doğrulama bekliyor</b>"]
        if detail:
            lines.append(escape_html(detail))
        lines.append("Sekme izlemeyi durdurdu. Gözcü bilgisayarında (Windows VM) o sekmede doğrulamayı elle "
                     "tamamla, sonra eklentinin Gözcü bölümünde \"Yeniden başlat\"a tıkla; sekme yeniden "
                     "izlemeye geçince haber veririm.")
        return "\n".join(lines)
    lines = [f"⚠️ <b>Gözcü: {label} sekmesinde hata</b>"]
    if detail:
        lines.append(escape_html(detail))
    lines.append("Gözcü bilgisayarında (Windows VM) sekmeyi kontrol et; gerekirse eklentide \"Yeniden başlat\"a "
                 "tıkla. Düzelince haber veririm.")
    return "\n".join(lines)


# An error the Gözcü retries by itself (extension 1.2 messages: 'Gözcü bir sonraki turda yeniden
# dener', '... denemeye devam ediyor'): alerted only when it lasts TRANSIENT_GRACE.
_TRANSIENT_HINTS = ("yeniden dener", "tekrar dener", "denemeye devam", "devam ediyor", "retry")


def is_transient(detail: str | None) -> bool:
    folded = fold(detail or "")
    return any(hint in folded for hint in _TRANSIENT_HINTS)


def reminder_text(site: str, state: TabState, since: datetime) -> str:
    return (f"⏰ <b>Hatırlatma — Gözcü: {escape_html(site_label(site))}</b>\n"
            f"Sekme hâlâ {state.phrase_tr} (başlangıç: {to_tr(since):%d.%m %H:%M}).")


def recovery_text(site: str) -> str:
    return f"✅ Gözcü: {escape_html(site_label(site))} yeniden izleniyor."


def silence_text(minutes: int, last_at: datetime) -> str:
    return (f"🔕 <b>Gözcü sessiz</b>: {_duration_since_tr(minutes)} ne durum bildirimi ne de yakalama geldi "
            f"(son haber: {to_tr(last_at):%d.%m %H:%M}).\n"
            "Gözcü bilgisayarını (Windows VM), Chrome'u ve senkronu kontrol et.")


def silence_recovery_text(minutes: int | None) -> str:
    tail = f" ({_duration_tr(minutes)} sessizlikten sonra)" if minutes else ""
    return f"✅ Gözcü yeniden haber veriyor{tail}."


async def _send(ctx: AppContext, text: str, key: str, *, loud: bool) -> bool:
    """Queue one alert (deduplicated by ``key``); False when Telegram is off or queueing failed."""
    try:
        return await send_text(ctx, text, key=key, silent=not loud)
    except Exception:  # noqa: BLE001 - an alert must never break the capture processing
        log.exception("Gözcü alert could not be queued (%s)", key)
        return False


# --------------------------------------------------------------------------- state transitions


async def _transition(ctx: AppContext, alerts: dict[str, Any], site: str, state: TabState, detail: str | None,
                      *, at: datetime, enabled: bool) -> list[str]:
    """Open / continue / close the incident of one site after a status report."""
    incidents: dict[str, dict[str, Any]] = alerts["sites"]
    current = incidents.get(site)
    if state.is_incident:
        if current is None or current.get("state") != state.value:
            current = {"state": state.value, "since": to_db(at), "alerted_at": None, "reminded_at": None,
                       "reminders": 0}
            incidents[site] = current
        current["detail"] = detail
        # An error the Gözcü retries by itself waits TRANSIENT_GRACE (periodic_check sends it then).
        current["transient"] = state is TabState.ERROR and is_transient(detail)
        if enabled and _alerted(ctx, state) and not current.get("alerted_at") and not current["transient"]:
            since = _time(current.get("since")) or at
            text = incident_text(site, state, detail)
            if await _send(ctx, text, f"gozcu:olay:{site}:{state.value}:{day_key(since)}", loud=True):
                current["alerted_at"] = to_db(at)
                return [text]
        return []
    if state is TabState.WATCHING and current is not None:
        incidents.pop(site, None)
        since = _time(current.get("since")) or at
        if enabled and current.get("alerted_at") and not _minimal(ctx):  # U14: no recovery note
            text = recovery_text(site)
            if await _send(ctx, text, f"gozcu:duzeldi:{site}:{day_key(since)}", loud=False):
                return [text]
        return []
    if state is TabState.STOPPED:
        incidents.pop(site, None)  # the user stopped the tab: the incident ends without a note
    return []


def _window(ctx: AppContext, heartbeat: Mapping[str, Any]) -> tuple[time, time]:
    """The active hours: the Gözcü's own window from its last status (it sends nothing outside
    it), else the app setting ``gozcu.active_hours``."""
    reported = heartbeat.get("active_hours")
    if isinstance(reported, str):
        try:
            return parse_hours(reported)
        except ValueError:
            pass
    return parse_hours(ctx.config.settings.gozcu.active_hours)


def _inside(window: tuple[time, time], at: datetime) -> bool:
    start, end = window
    return True if start == end else in_window(to_tr(at).time(), start, end)


async def _remind(ctx: AppContext, alerts: dict[str, Any], at: datetime, heartbeat: Mapping[str, Any]) -> list[str]:
    """Reminders of open incidents (inside the active hours) and first alerts that could not be
    queued earlier (Telegram was off or down)."""
    if not _inside(_window(ctx, heartbeat), at):
        return []
    sent: list[str] = []
    interval = MINIMAL_REPEAT if _minimal(ctx) else REMINDER_INTERVAL
    for site, incident in alerts["sites"].items():
        if site in IGNORED_SITES:
            continue  # an incident of a site the user removed (U20, U22) stored before
        try:
            state = TabState(incident.get("state"))
        except ValueError:
            continue
        if not _alerted(ctx, state):
            continue  # minimal mode: a tab error is not a Telegram alert
        since = _time(incident.get("since")) or at
        if not incident.get("alerted_at"):
            if incident.get("transient") and at - since < TRANSIENT_GRACE:
                continue  # the Gözcü is still retrying by itself
            text = incident_text(site, state, incident.get("detail"))
            if await _send(ctx, text, f"gozcu:olay:{site}:{state.value}:{day_key(since)}", loud=True):
                incident["alerted_at"] = to_db(at)
                sent.append(text)
            continue
        count = int(incident.get("reminders") or 0)
        last = _time(incident.get("reminded_at")) or _time(incident.get("alerted_at")) or since
        if count >= MAX_REMINDERS or at - last < interval:
            continue
        text = reminder_text(site, state, since)
        if await _send(ctx, text, f"gozcu:hatirlatma:{site}:{state.value}:{day_key(since)}:{count + 1}", loud=True):
            incident["reminded_at"] = to_db(at)
            incident["reminders"] = count + 1
            sent.append(text)
    return sent


async def _resumed(ctx: AppContext, alerts: dict[str, Any], at: datetime) -> list[str]:
    """Activity arrived: an open silence ends (one note when the user was alerted)."""
    silence = alerts.get("silence")
    if not silence:
        return []
    alerts["silence"] = None
    if not silence.get("alerted_at") or not ctx.config.settings.gozcu.enabled or _minimal(ctx):
        return []  # minimal mode (U14): no 'yeniden haber veriyor' note
    since = _time(silence.get("since"))
    minutes = int((at - since).total_seconds() // 60) if since is not None and at > since else None
    text = silence_recovery_text(minutes)
    if await _send(ctx, text, f"gozcu:sessiz-bitti:{day_key(since or at)}", loud=False):
        return [text]
    return []


async def _check_silence(ctx: AppContext, alerts: dict[str, Any], at: datetime, heartbeat: Mapping[str, Any],
                         capture: Mapping[str, Any]) -> list[str]:
    cfg = ctx.config.settings.gozcu
    window = _window(ctx, heartbeat)
    if not _inside(window, at):
        return []
    last = last_activity(heartbeat, capture)
    if last is None:
        return []  # the Gözcü never reported yet (not set up): nothing to miss
    beat = _time(heartbeat.get("at"))
    if heartbeat.get("active") is False and beat is not None and last <= beat:
        return []  # its last status said no tab is watched: the user stopped the Gözcü
    window_start = active_window_start(window[0], window[1], at)
    reference = max(last, window_start) if window_start is not None else last
    # The Gözcü writes a status every heartbeat_min (30) minutes: never alert before one is overdue.
    beat_every = heartbeat.get("heartbeat_min")
    limit = max(int(cfg.silence_alert_min), int(beat_every) + 15 if isinstance(beat_every, int) else 0)
    if at - reference < timedelta(minutes=limit):
        return []
    silence = alerts.get("silence") or {"since": to_db(last), "alerted_at": None, "count": 0}
    alerts["silence"] = silence
    last_alert = _time(silence.get("alerted_at"))
    repeat = MINIMAL_REPEAT if _minimal(ctx) else SILENCE_REPEAT
    if last_alert is not None and at - last_alert < repeat:
        return []
    count = int(silence.get("count") or 0) + 1
    minutes = int((at - last).total_seconds() // 60)
    text = silence_text(minutes, last)
    since = _time(silence.get("since")) or last
    if await _send(ctx, text, f"gozcu:sessiz:{day_key(since)}:{count}", loud=True):
        silence["alerted_at"] = to_db(at)
        silence["count"] = count
        return [text]
    return []


# --------------------------------------------------------------------------- public API


async def record_status(ctx: AppContext, status: GozcuStatus, *, at: datetime | None = None) -> list[str]:
    """Store a status file (heartbeat + state per site) and send the incident alerts / recovery
    notes it causes. Returns the Telegram texts that were queued. A status older than the stored
    one (processed late) only counts as activity."""
    at = to_tr(at or now())
    received = to_tr(status.received_at)
    enabled = bool(ctx.config.settings.gozcu.enabled)
    db = ctx.db
    async with _lock(db):
        heartbeat = _dict(await repo.get_state(db, STATE_HEARTBEAT))
        previous_beat = _time(heartbeat.get("at"))
        if previous_beat is None or received >= previous_beat:
            await repo.set_state(db, STATE_HEARTBEAT, {
                "at": to_db(received), "reported_at": to_db(status.reported_at), "version": status.version,
                "tabs": len(status.tabs), "active": status.active, "in_active_hours": status.in_active_hours,
                "active_hours": status.active_hours, "interval_min": status.interval_min,
                "heartbeat_min": status.heartbeat_min, "reason": status.reason,
            })
        sites = _dict(await repo.get_state(db, STATE_SITES))
        alerts = _alerts(await repo.get_state(db, STATE_ALERTS))
        sent = await _resumed(ctx, alerts, at)
        reported = status.sites()
        for site, current in reported.items():
            entry = _dict(sites.get(site))
            updated = _time(entry.get("updated_at"))
            if updated is not None and received < updated:
                continue  # an older status file processed after a newer one
            changed = entry.get("state") != current.state.value
            entry.update({
                "state": current.state.value,
                "state_text": current.state_text,
                "since": to_db(received) if changed or not entry.get("since") else entry["since"],
                "reported_since": to_db(current.state_since),
                "updated_at": to_db(received),
                "tabs": current.tabs,
                "last_scan_at": to_db(current.last_scan_at) or entry.get("last_scan_at"),
                "next_scan_at": to_db(current.next_scan_at),
                "detail": current.detail,
                "urls": current.urls,
                "rows": current.rows,
            })
            sites[site] = entry
            sent += await _transition(ctx, alerts, site, current.state, current.detail, at=at, enabled=enabled)
        if status.complete:
            # The file lists every watched tab: a site missing from it is no longer watched (the user
            # stopped or closed its tab); its incident ends without a note.
            for site, entry in sites.items():
                updated = _time(entry.get("updated_at"))
                if site in reported or entry.get("state") in (None, TabState.STOPPED.value) or (
                        updated is not None and received < updated):
                    continue
                entry.update({"state": TabState.STOPPED.value, "state_text": None, "since": to_db(received),
                              "reported_since": None, "updated_at": to_db(received), "tabs": 0,
                              "detail": "Gözcü bu siteyi izlemiyor.", "next_scan_at": None})
                alerts["sites"].pop(site, None)
        await repo.set_state(db, STATE_SITES, sites)
        await repo.set_state(db, STATE_ALERTS, alerts)
    if sent:
        log.info("Gözcü: %d alert(s) queued after a status report", len(sent))
    return sent


async def record_capture(
    ctx: AppContext,
    *,
    site: str,
    received_at: datetime,
    reported_at: datetime | None = None,
    rows: int = 0,
    new: int = 0,
    drops: int = 0,
    capture: str | None = None,
    initial: bool = False,
    at: datetime | None = None,
) -> list[str]:
    """Remember a Gözcü result-page capture (activity: the last capture overall and per site)."""
    at = to_tr(at or now())
    received = to_tr(received_at)
    db = ctx.db
    async with _lock(db):
        last = _dict(await repo.get_state(db, STATE_LAST_CAPTURE))
        previous = _time(last.get("at"))
        if previous is None or received >= previous:
            await repo.set_state(db, STATE_LAST_CAPTURE, {
                "at": to_db(received), "reported_at": to_db(reported_at), "site": site, "rows": int(rows),
                "new": int(new), "drops": int(drops), "capture": capture, "initial": bool(initial),
            })
        sites = _dict(await repo.get_state(db, STATE_SITES))
        entry = _dict(sites.get(site))
        seen = _time(entry.get("last_capture_at"))
        if seen is None or received >= seen:
            entry.update({"last_capture_at": to_db(received), "last_capture_rows": int(rows)})
            sites[site] = entry
            await repo.set_state(db, STATE_SITES, sites)
        alerts = _alerts(await repo.get_state(db, STATE_ALERTS))
        had_silence = alerts.get("silence") is not None
        sent = await _resumed(ctx, alerts, at)
        if had_silence:
            await repo.set_state(db, STATE_ALERTS, alerts)
    return sent


async def record_detail(
    ctx: AppContext,
    *,
    site: str,
    received_at: datetime,
    listing_id: int | None = None,
    capture: str | None = None,
) -> None:
    """Remember a listing page the Gözcü opened by itself (decisions.md U20): per site the last detail
    capture and how many were read today (Durum). A detail page is activity like a capture."""
    received = to_tr(received_at)
    db = ctx.db
    async with _lock(db):
        sites = _dict(await repo.get_state(db, STATE_SITES))
        entry = _dict(sites.get(site))
        day = received.date().isoformat()
        count = int(entry.get("details_today") or 0) if entry.get("details_day") == day else 0
        entry.update({"last_detail_at": to_db(received), "details_day": day, "details_today": count + 1,
                      "last_detail_listing": listing_id, "last_detail_capture": capture})
        sites[site] = entry
        await repo.set_state(db, STATE_SITES, sites)


async def periodic_check(ctx: AppContext, *, at: datetime | None = None) -> list[str]:
    """Scheduler job: incident reminders and the 'Gözcü sessiz' alert (only when the Gözcü is
    enabled in the settings). Returns the Telegram texts that were queued."""
    if not ctx.config.settings.gozcu.enabled:
        return []
    at = to_tr(at or now())
    db = ctx.db
    async with _lock(db):
        alerts = _alerts(await repo.get_state(db, STATE_ALERTS))
        heartbeat = _dict(await repo.get_state(db, STATE_HEARTBEAT))
        capture = _dict(await repo.get_state(db, STATE_LAST_CAPTURE))
        sent = await _remind(ctx, alerts, at, heartbeat)
        sent += await _check_silence(ctx, alerts, at, heartbeat, capture)
        await repo.set_state(db, STATE_ALERTS, alerts)
    if sent:
        log.info("Gözcü check: %d alert(s) queued", len(sent))
    return sent
