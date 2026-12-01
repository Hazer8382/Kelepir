"""Gözcü state and Telegram alerts (decisions.md U12): one alert per incident, a reminder after 2 h,
a recovery note, 'Gözcü sessiz' after the silence limit inside the active hours, the Durum snapshot
and the scheduler job. Temp data dir; alerts stay in the outbox (no bot, no network)."""

from __future__ import annotations

import json
from collections.abc import AsyncIterator
from datetime import datetime, timedelta
from typing import Any

import pytest

from kelepir.app import gozcu as monitor
from kelepir.app import scheduler as sched
from kelepir.app.main import build_context, close_context
from kelepir.config.settings import Secrets
from kelepir.core.context import AppContext
from kelepir.core.timeutil import tr_tz
from kelepir.db import repo
from kelepir.ingest.gozcu import (
    STATE_ALERTS,
    STATE_HEARTBEAT,
    STATE_SITES,
    GozcuStatus,
    TabState,
    load_state,
    parse_status,
)
from kelepir.notify import actions

T0 = datetime(2026, 12, 1, 10, 0, tzinfo=tr_tz())


def at(minutes: float = 0, base: datetime = T0) -> datetime:
    return base + timedelta(minutes=minutes)


def status(*tabs: tuple[str, str], received: datetime = T0, detail: str | None = None) -> GozcuStatus:
    data = {"sekmeler": [{"site": site, "durum": state, **({"hata": detail} if detail else {})}
                         for site, state in tabs]}
    parsed = parse_status(data, received_at=received)
    assert parsed is not None
    return parsed


def _telegram_on(ctx: AppContext) -> None:
    """Telegram configured with every Gözcü alert of U12 (``telegram.minimal: false``); the minimal
    mode of U14 is covered by test_app_telegram_minimal.py."""
    settings = ctx.config.settings
    actions.replace_config(ctx, secrets=Secrets.model_validate({"telegram": {"token": "1:A", "chat_id": 5}}),
                           settings=settings.model_copy(update={"telegram": settings.telegram.model_copy(
                               update={"enabled": True, "minimal": False})}))


async def _reminders(ctx: AppContext, when: datetime) -> list[str]:
    """Reminders of one periodic check (a silence alert of the same check is not counted here)."""
    return [t for t in await monitor.periodic_check(ctx, at=when) if "Hatırlatma" in t]


def _gozcu_settings(ctx: AppContext, **changes: Any) -> None:
    settings = ctx.config.settings
    actions.replace_config(ctx, settings=settings.model_copy(update={
        "gozcu": settings.gozcu.model_copy(update=changes)}))


@pytest.fixture
async def ctx(tmp_env: dict[str, str]) -> AsyncIterator[AppContext]:
    context = await build_context()
    _telegram_on(context)
    try:
        yield context
    finally:
        await close_context(context)


async def _texts(ctx: AppContext) -> list[tuple[str, str, bool]]:
    rows = await ctx.db.fetchall("SELECT dedupe_key, payload_json FROM outbox WHERE kind = 'text' ORDER BY id")
    out = []
    for r in rows:
        payload = json.loads(r["payload_json"])
        out.append((r["dedupe_key"], "\n".join(payload["texts"]), not payload["silent"]))
    return out


# --------------------------------------------------------------------------- incidents


async def test_a_verification_wall_alerts_once_reminds_after_two_hours_and_reports_the_recovery(
        ctx: AppContext) -> None:
    sent = await monitor.record_status(ctx, status(("sahibinden", "doğrulama bekliyor"), ("arabam", "izleniyor")),
                                       at=at(0))
    assert len(sent) == 1 and "sahibinden.com doğrulama bekliyor" in sent[0] and "elle tamamla" in sent[0]
    [(key, text, loud)] = await _texts(ctx)
    assert key.startswith("gozcu:olay:sahibinden:dogrulama:") and loud and text == sent[0]
    # the same state again: no second alert (once per incident)
    assert await monitor.record_status(ctx, status(("sahibinden", "doğrulama bekliyor"), ("arabam", "izleniyor"),
                                                   received=at(5)), at=at(5)) == []
    assert await _reminders(ctx, at(60)) == []  # too early for a reminder
    [reminder] = await _reminders(ctx, at(125))
    assert "hâlâ doğrulama bekliyor" in reminder and "başlangıç: 01.12 10:00" in reminder
    assert await _reminders(ctx, at(135)) == []
    sites = await repo.get_state(ctx.db, STATE_SITES)
    assert sites["sahibinden"]["state"] == "dogrulama" and sites["arabam"]["state"] == "izleniyor"
    # the user solved it: one silent recovery note, the incident is closed
    # (no status arrived for 2 h in this test, so a silence alert went out too and ends here)
    recovered = await monitor.record_status(ctx, status(("sahibinden", "izleniyor"), ("arabam", "izleniyor"),
                                                        received=at(140)), at=at(140))
    assert recovered[-1] == "✅ Gözcü: sahibinden.com yeniden izleniyor."
    assert recovered[0].startswith("✅ Gözcü yeniden haber veriyor")
    assert (await _texts(ctx))[-1][2] is False  # recovery notes are silent
    assert (await repo.get_state(ctx.db, STATE_ALERTS))["sites"] == {}
    assert await monitor.record_status(ctx, status(("sahibinden", "izleniyor"), ("arabam", "izleniyor"),
                                                   received=at(150)), at=at(150)) == []


async def test_reminders_stop_after_the_limit_and_outside_the_active_hours(ctx: AppContext) -> None:
    await monitor.record_status(ctx, status(("arabam", "hata")), at=at(0))
    sent = []
    for minutes in range(130, 800, 130):
        sent += await _reminders(ctx, at(minutes))
    assert len(sent) == monitor.MAX_REMINDERS
    night = datetime(2026, 12, 2, 3, 0, tzinfo=tr_tz())
    await monitor.record_status(ctx, status(("spoticar", "hata"), received=night - timedelta(hours=5)),
                                at=night - timedelta(hours=5))
    assert await monitor.periodic_check(ctx, at=night) == []  # 03:00: no reminders, no silence alert


async def test_an_error_the_gozcu_retries_by_itself_waits_thirty_minutes(ctx: AppContext) -> None:
    network = "Sayfa açılmadı (bağlantı ya da tarayıcı hata sayfası); Gözcü bir sonraki turda yeniden dener."
    assert await monitor.record_status(ctx, status(("arabam", "hata"), detail=network), at=at(0)) == []
    assert await _reminders(ctx, at(10)) == [] and await _texts(ctx) == []
    # it heals by itself: nothing was ever sent, nothing to recover from
    assert await monitor.record_status(ctx, status(("arabam", "izleniyor"), received=at(15)), at=at(15)) == []
    assert await _texts(ctx) == []
    # it lasts: alerted at the first check after 30 min
    await monitor.record_status(ctx, status(("arabam", "hata"), detail=network, received=at(20)), at=at(20))
    assert [t for t in await monitor.periodic_check(ctx, at=at(40)) if "arabam.com" in t] == []
    [late] = [t for t in await monitor.periodic_check(ctx, at=at(55)) if "arabam.com" in t]
    assert "arabam.com sekmesinde hata" in late and "yeniden dener" in late


async def test_the_verification_alert_names_the_extensions_restart_button(ctx: AppContext) -> None:
    [alert] = await monitor.record_status(ctx, status(("arabam", "dogrulama_bekliyor"),
                                                      detail='Cloudflare doğrulama sayfası ("Bir dakika lütfen")'),
                                          at=at(0))
    assert "Yeniden başlat" in alert and 'Cloudflare doğrulama sayfası ("Bir dakika lütfen")' in alert


async def test_an_error_alert_carries_the_escaped_detail_and_a_new_state_is_a_new_incident(ctx: AppContext) -> None:
    [alert] = await monitor.record_status(ctx, status(("sahibinden", "hata"), detail="<b>Sayfa</b> yüklenemedi"),
                                          at=at(0))
    assert "sahibinden.com sekmesinde hata" in alert and "&lt;b&gt;Sayfa&lt;/b&gt; yüklenemedi" in alert
    [again] = await monitor.record_status(ctx, status(("sahibinden", "doğrulama bekliyor"), received=at(3)),
                                          at=at(3))
    assert "doğrulama bekliyor" in again


async def test_a_stopped_tab_ends_its_incident_without_a_note(ctx: AppContext) -> None:
    await monitor.record_status(ctx, status(("spoticar", "hata")), at=at(0))
    assert await monitor.record_status(ctx, status(("spoticar", "durduruldu"), received=at(5)), at=at(5)) == []
    assert (await repo.get_state(ctx.db, STATE_ALERTS))["sites"] == {}
    assert await monitor.record_status(ctx, status(("spoticar", "izleniyor"), received=at(9)), at=at(9)) == []


async def test_alerts_wait_for_telegram_and_go_out_once_it_is_configured(ctx: AppContext) -> None:
    settings = ctx.config.settings
    actions.replace_config(ctx, settings=settings.model_copy(update={
        "telegram": settings.telegram.model_copy(update={"enabled": False})}))
    assert await monitor.record_status(ctx, status(("sahibinden", "doğrulama bekliyor")), at=at(0)) == []
    incident = (await repo.get_state(ctx.db, STATE_ALERTS))["sites"]["sahibinden"]
    assert incident["alerted_at"] is None  # recorded, not sent
    _telegram_on(ctx)
    [late] = await monitor.periodic_check(ctx, at=at(10))
    assert "doğrulama bekliyor" in late


async def test_disabled_gozcu_records_the_state_but_sends_nothing(ctx: AppContext) -> None:
    _gozcu_settings(ctx, enabled=False)
    assert await monitor.record_status(ctx, status(("sahibinden", "doğrulama bekliyor")), at=at(0)) == []
    assert await monitor.periodic_check(ctx, at=at(300)) == []
    assert (await repo.get_state(ctx.db, STATE_SITES))["sahibinden"]["state"] == "dogrulama"
    assert await _texts(ctx) == []


async def test_an_older_status_processed_late_does_not_override_a_newer_one(ctx: AppContext) -> None:
    await monitor.record_status(ctx, status(("arabam", "izleniyor"), received=at(10)), at=at(10))
    await monitor.record_status(ctx, status(("arabam", "hata"), received=at(2)), at=at(11))
    assert (await repo.get_state(ctx.db, STATE_SITES))["arabam"]["state"] == "izleniyor"
    assert (await repo.get_state(ctx.db, STATE_HEARTBEAT))["at"].startswith("2026-12-01T10:10")
    assert await _texts(ctx) == []


async def test_a_site_missing_from_a_full_status_is_no_longer_watched(ctx: AppContext) -> None:
    await monitor.record_status(ctx, status(("sahibinden", "izleniyor"), ("arabam", "doğrulama bekliyor")), at=at(0))
    # the user closed the arabam tab: the next status lists only sahibinden
    assert await monitor.record_status(ctx, status(("sahibinden", "izleniyor"), received=at(30)), at=at(30)) == []
    sites = await repo.get_state(ctx.db, STATE_SITES)
    assert sites["arabam"]["state"] == "durduruldu" and sites["arabam"]["tabs"] == 0
    assert (await repo.get_state(ctx.db, STATE_ALERTS))["sites"] == {}  # no reminders for a closed tab
    # a status without a tab list (not a full snapshot) changes nothing
    await monitor.record_status(ctx, parse_status({"zaman": "x"}, received_at=at(40)), at=at(40))
    assert (await repo.get_state(ctx.db, STATE_SITES))["sahibinden"]["state"] == "izleniyor"


# --------------------------------------------------------------------------- silence


def _extension_status(received: datetime, **top: Any) -> GozcuStatus:
    data = {"schema": "kelepir-gozcu/1", "captured_at": received.isoformat(), "active": True,
            "active_hours": {"start": "07:00", "end": "24:00"}, "heartbeat_min": 30,
            "tabs": [{"site": "sahibinden", "state": "izleniyor"}], **top}
    parsed = parse_status(data, received_at=received)
    assert parsed is not None
    return parsed


async def test_the_gozcus_own_hours_and_heartbeat_decide_the_silence(ctx: AppContext) -> None:
    # it reports 09:00-18:00 and a status every 60 min: silent only after 75 min inside 09-18
    await monitor.record_status(ctx, _extension_status(at(0), active_hours={"start": "09:00", "end": "18:00"},
                                                       heartbeat_min=60), at=at(0))
    assert await monitor.periodic_check(ctx, at=at(60)) == []  # 11:00: under 75 min
    [silent] = await monitor.periodic_check(ctx, at=at(80))
    assert "Gözcü sessiz" in silent
    evening = datetime(2026, 12, 1, 19, 0, tzinfo=tr_tz())
    assert await monitor.periodic_check(ctx, at=evening + timedelta(hours=2)) == []  # outside its 09-18


async def test_no_silence_alert_after_the_user_stopped_every_tab(ctx: AppContext) -> None:
    await monitor.record_status(ctx, _extension_status(at(0), active=False, tabs=[]), at=at(0))
    assert await monitor.periodic_check(ctx, at=at(300)) == []
    view = await load_state(ctx.db, ctx.config.settings, at=at(300))
    assert view.silent_min == 300


async def test_no_silence_alert_before_the_first_contact(ctx: AppContext) -> None:
    assert await monitor.periodic_check(ctx, at=at(600)) == []


async def test_a_silent_gozcu_is_reported_repeated_every_two_hours_and_its_return_noted(ctx: AppContext) -> None:
    await monitor.record_status(ctx, GozcuStatus(received_at=at(0)), at=at(0))  # heartbeat without tabs
    assert await monitor.periodic_check(ctx, at=at(44)) == []
    [silent] = await monitor.periodic_check(ctx, at=at(46))
    assert "Gözcü sessiz" in silent and "46 dakikadır" in silent and "10:00" in silent
    assert (await _texts(ctx))[-1][2] is True  # loud
    assert await monitor.periodic_check(ctx, at=at(100)) == []  # at most every 2 h
    [repeat] = await monitor.periodic_check(ctx, at=at(170))
    assert "2 saattir" in repeat
    view = await load_state(ctx.db, ctx.config.settings, at=at(171))
    assert view.level == "error" and "SESSİZ" in view.line_tr()
    [back] = await monitor.record_capture(ctx, site="arabam", received_at=at(180), rows=20, at=at(180))
    assert back == "✅ Gözcü yeniden haber veriyor (3 saat sessizlikten sonra)."
    assert (await repo.get_state(ctx.db, STATE_ALERTS))["silence"] is None
    assert await monitor.periodic_check(ctx, at=at(190)) == []


async def test_the_night_never_counts_as_silence(ctx: AppContext) -> None:
    evening = datetime(2026, 12, 1, 23, 30, tzinfo=tr_tz())
    await monitor.record_capture(ctx, site="sahibinden", received_at=evening, rows=5, at=evening)
    assert await monitor.periodic_check(ctx, at=evening + timedelta(minutes=50)) == []  # 00:20: outside 07-24
    morning = datetime(2026, 12, 2, 7, 10, tzinfo=tr_tz())
    assert await monitor.periodic_check(ctx, at=morning) == []  # the window started at 07:00
    [silent] = await monitor.periodic_check(ctx, at=morning + timedelta(minutes=36))  # 07:46, nothing since 23:30
    assert "Gözcü sessiz" in silent


async def test_activity_without_an_alert_needs_no_return_note(ctx: AppContext) -> None:
    settings = ctx.config.settings
    actions.replace_config(ctx, settings=settings.model_copy(update={
        "telegram": settings.telegram.model_copy(update={"enabled": False})}))
    await monitor.record_capture(ctx, site="arabam", received_at=at(0), at=at(0))
    assert await monitor.periodic_check(ctx, at=at(50)) == []  # silent, but Telegram is off
    assert (await repo.get_state(ctx.db, STATE_ALERTS))["silence"]["alerted_at"] is None
    assert await monitor.record_capture(ctx, site="arabam", received_at=at(55), at=at(55)) == []


# --------------------------------------------------------------------------- Durum snapshot and scheduler


async def test_durum_snapshot_lists_every_expected_site(ctx: AppContext) -> None:
    view = await load_state(ctx.db, ctx.config.settings, at=at(0))
    assert view.level == "off" and "henüz haber gelmedi" in view.line_tr()
    # U22: the two Gözcü sites (removed sites never appear, even with a state stored before)
    assert [s.site for s in view.sites] == ["sahibinden", "arabam"]
    await monitor.record_status(ctx, status(("sahibinden", "izleniyor"), ("arabam", "doğrulama bekliyor"),
                                            ("spoticar", "izleniyor")), at=at(0))
    await monitor.record_capture(ctx, site="sahibinden", received_at=at(1), rows=20, at=at(1))
    await monitor.record_detail(ctx, site="sahibinden", received_at=at(2), listing_id=7)
    view = await load_state(ctx.db, ctx.config.settings, at=at(4))
    by_site = {s.site: s for s in view.sites}
    assert by_site["sahibinden"].state is TabState.WATCHING and by_site["sahibinden"].last_capture_rows == 20
    assert by_site["sahibinden"].details_today == 1 and by_site["sahibinden"].last_detail_at == at(2)
    assert by_site["arabam"].state_tr == "Doğrulama bekliyor" and by_site["arabam"].alerted_at is not None
    assert set(by_site) == {"sahibinden", "arabam"}  # a stored state of a removed site (U22) is not shown
    assert view.level == "error" and view.silent_min == 3
    assert view.line_tr() == "Gözcü: arabam.com doğrulama bekliyor · son haber 3 dk önce"
    await monitor.record_status(ctx, status(("sahibinden", "izleniyor"), ("arabam", "izleniyor"), received=at(6)),
                                at=at(6))
    view = await load_state(ctx.db, ctx.config.settings, at=at(6))
    assert view.level == "ok"  # every expected site has news
    assert view.line_tr().startswith("Gözcü: 2 site izleniyor")


async def test_scheduler_runs_the_gozcu_check_every_ten_minutes(ctx: AppContext) -> None:
    scheduler = sched.build_scheduler(ctx)
    job = scheduler.get_job("gozcu_check")
    assert job is not None and "0:10:00" in str(job.trigger)
    await monitor.record_capture(ctx, site="arabam", received_at=at(0), at=at(0))
    [silent] = await sched.gozcu_job(ctx, at=at(50))
    assert "Gözcü sessiz" in silent
