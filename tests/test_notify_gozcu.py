"""Gözcü state for Durum, /durum and the 21:30 summary (notify.queries.gozcu_status): the app_state
keys INTEGRATION writes (kelepir.ingest.gozcu), new listings per site in the last 24 h and today's
alerts; 'henüz veri yok' until the first data arrives."""

from __future__ import annotations

from datetime import datetime, timedelta

from kelepir.config.settings import Settings
from kelepir.core.enums import ListingSource, PriceStatus, Visibility
from kelepir.core.models import Listing, PriceInfo
from kelepir.core.timeutil import now, to_db, tr_tz
from kelepir.db import repo
from kelepir.db.connection import Database
from kelepir.ingest import gozcu as gozcu_state
from kelepir.notify import queries
from kelepir.notify.outbox import enqueue_text

_PRICE = PriceInfo(raw="1.100.000 TL", status=PriceStatus.NAKIT, amount=1_100_000, cash=1_100_000)


async def _row(db: Database, source: ListingSource, sid: str, *, channel: str, seen_at: datetime | None = None,
               extra: dict[str, object] | None = None) -> int:
    listing = Listing(source=source, source_listing_id=sid, visibility=Visibility.ALERT_ONLY, model="Corolla",
                      extra=extra or {})
    lid = await repo.upsert_listing(db, listing, seen_at=seen_at)
    await repo.add_observation(db, lid, price=_PRICE, km=90_000, channel=channel, observed_at=seen_at)
    return lid


async def test_no_data_yet(db: Database, settings: Settings) -> None:
    status = await queries.gozcu_status(db, settings)
    assert not status.has_data and status.heartbeat_at is None
    assert status.one_line() == "👁 Gözcü: henüz veri yok"
    assert [s.view.site for s in status.sites] == list(settings.gozcu.sites)
    assert [s.label for s in status.sites] == ["sahibinden", "arabam"]  # U22: only these two
    assert all(s.status == "off" and s.new_24h == 0 and s.last_seen_at is None for s in status.sites)
    off = settings.model_copy(update={"gozcu": settings.gozcu.model_copy(update={"enabled": False})})
    assert (await queries.gozcu_status(db, off)).one_line() == "👁 Gözcü: ayarlarda kapalı"


async def test_states_alerts_and_new_rows(db: Database, settings: Settings) -> None:
    at = now().replace(hour=21, minute=30, second=0, microsecond=0)
    await repo.set_state(db, gozcu_state.STATE_SITES, {
        "sahibinden": {"state": "izleniyor", "updated_at": to_db(at - timedelta(minutes=9)),
                       "last_capture_at": to_db(at - timedelta(minutes=4)), "tabs": 2},
        "arabam": {"state": "dogrulama", "since": to_db(at - timedelta(hours=1)), "state_text": "doğrulama bekliyor"},
        "borusannext": {"state": "hata", "detail": "sayfa açılmadı"},  # removed by the user (U22): never shown
        "spoticar": {"state": "durduruldu"},  # removed (U22)
        "dod": {"state": "hata", "detail": "kaldırılan site"},  # removed by the user (U20): never shown
    })
    await repo.set_state(db, gozcu_state.STATE_HEARTBEAT, {"at": to_db(at - timedelta(minutes=2))})
    await repo.set_state(db, gozcu_state.STATE_LAST_CAPTURE, {"at": to_db(at - timedelta(minutes=4)),
                                                              "site": "sahibinden"})
    await repo.set_state(db, gozcu_state.STATE_ALERTS, {
        "sites": {"arabam": {"alerted_at": to_db(at - timedelta(hours=1))},
                  "borusannext": {"alerted_at": to_db(at - timedelta(days=1))}},
        "silence": {"alerted_at": to_db(at.replace(hour=8))},
    })
    recent = at - timedelta(hours=3)
    await _row(db, ListingSource.SAHIBINDEN, "s1", channel="user_screen", seen_at=recent)  # counted
    await _row(db, ListingSource.SAHIBINDEN, "s2", channel="user_screen", seen_at=recent)  # counted
    await _row(db, ListingSource.SAHIBINDEN, "s3", channel="user_screen", seen_at=at - timedelta(days=2))  # old
    await _row(db, ListingSource.SAHIBINDEN, "s4", channel="user_screen", seen_at=recent,
               extra={"user_sent": True})  # the user's own capture
    await _row(db, ListingSource.ARABAM, "a1", channel="imap", seen_at=recent)  # an alert mail, not the Gözcü
    await _row(db, ListingSource.ARABAM, "a2", channel="watch_folder", seen_at=recent,
               extra={"gozcu": True})  # marker
    await _row(db, ListingSource.RENEW, "r1", channel="user_screen", seen_at=recent)  # not a watched site

    status = await queries.gozcu_status(db, settings, at=at)
    sites = {s.view.site: s for s in status.sites}
    assert status.has_data and status.heartbeat_at == at - timedelta(minutes=2)
    assert {k: s.new_24h for k, s in sites.items()} == {"sahibinden": 2, "arabam": 1}
    assert status.new_24h == 3
    assert [s.view.site for s in status.watching] == ["sahibinden"]
    assert [s.view.site for s in status.waiting] == ["arabam"]
    assert {k: s.status for k, s in sites.items()} == {"sahibinden": "ok", "arabam": "error"}
    assert sites["sahibinden"].last_seen_at == at - timedelta(minutes=4)
    assert sites["arabam"].detail == "doğrulama bekliyor"
    assert status.incidents_today == 2  # arabam today + the morning silence; borusannext was yesterday
    assert status.one_line(at=at) == (
        "👁 Gözcü: 1 site izleniyor · son veri 21:28 · son 24 saatte 3 yeni ilan · bugün 2 olay"
        " · ⚠️ arabam doğrulama bekliyor · ⚠️ sessiz")


async def test_incidents_today_count_the_alerts_queued_today(db: Database, settings: Settings) -> None:
    """Resolved incidents leave gozcu.alerts; the alerts queued today still count (reminders and
    recovery notes do not)."""
    for key in ("gozcu:olay:arabam:dogrulama:20261130-091500", "gozcu:sessiz:20261130-120000:1",
                "gozcu:challenge:dod:2026-11-30T13:00:00.000000+03:00", "gozcu:hatirlatma:arabam:dogrulama:x:1",
                "gozcu:duzeldi:arabam:20261130-091500", "gozcu:sessiz-bitti:20261130-120000", "alert:tsb_stale:x"):
        await enqueue_text(db, f"<b>{key}</b>", key=key, settings=settings)
    status = await queries.gozcu_status(db, settings)
    assert status.incidents_today == 3
    await repo.set_state(db, gozcu_state.STATE_ALERTS, {"sites": {
        site: {"state": "dogrulama", "since": to_db(now())} for site in ("arabam", "borusannext", "sahibinden",
                                                                         "spoticar")}})
    assert (await queries.gozcu_status(db, settings)).incidents_today == 4  # four open incidents began today


async def test_odd_state_documents_never_break_the_status(db: Database, settings: Settings) -> None:
    await repo.set_state(db, gozcu_state.STATE_SITES, {"sahibinden": {"state": "uçuyor"}, "arabam": "bozuk"})
    await repo.set_state(db, gozcu_state.STATE_ALERTS, {"sites": ["liste"], "silence": "evet"})
    await repo.set_state(db, gozcu_state.STATE_HEARTBEAT, {"at": "dün"})
    status = await queries.gozcu_status(db, settings)
    assert status.incidents_today == 0 and not status.has_data
    assert {s.view.site: s.status for s in status.sites}["sahibinden"] == "off"
    old_day = datetime(2026, 11, 29, 23, 0, tzinfo=tr_tz())
    assert queries._incidents_today({"sites": {"x": {"alerted_at": to_db(old_day)}}},
                                    datetime(2026, 11, 30, 0, 0, tzinfo=tr_tz())) == 0
