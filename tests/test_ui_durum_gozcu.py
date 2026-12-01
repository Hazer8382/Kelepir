"""Durum page: the 'Gözcü' block (sites, state, last data, new rows in 24 h) from the app_state keys
INTEGRATION writes; 'henüz veri yok' before the first data, and backends without the block."""

from __future__ import annotations

from datetime import timedelta
from typing import Any

import httpx
from helpers_ui import make_ctx

from kelepir.config.settings import ResolvedPaths, Settings
from kelepir.core.enums import ListingSource, PriceStatus, Visibility
from kelepir.core.models import Listing, PriceInfo
from kelepir.core.timeutil import now, to_db
from kelepir.db import repo
from kelepir.db.connection import Database
from kelepir.ingest import gozcu as gozcu_state
from kelepir.ops.health import HealthItem, HealthReport, StatusSnapshot
from kelepir.ui.app import create_app

BASE = "http://127.0.0.1:8765"


def _client(app: Any) -> httpx.AsyncClient:
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url=BASE, headers={"Origin": BASE})


def _block(page: str) -> str:
    return page.split("<h2>Gözcü</h2>", 1)[1].split("<h2>", 1)[0]


async def test_gozcu_block_before_the_first_data(db: Database, settings: Settings, paths: ResolvedPaths) -> None:
    async with _client(create_app(make_ctx(db, settings, paths))) as ac:
        page = (await ac.get("/durum")).text
    block = _block(page)
    assert "Gözcü: henüz veri yok" in block and "<table" not in block


async def test_gozcu_block_shows_sites_states_and_new_rows(db: Database, settings: Settings,
                                                           paths: ResolvedPaths) -> None:
    at = now()
    await repo.set_state(db, gozcu_state.STATE_SITES, {
        "sahibinden": {"state": "izleniyor", "last_capture_at": to_db(at - timedelta(minutes=3)), "tabs": 2},
        "arabam": {"state": "dogrulama", "since": to_db(at - timedelta(minutes=30)), "detail": "<script>x</script>"},
        "spoticar": {"state": "izleniyor", "tabs": 1},  # stored before U22 removed the site
    })
    await repo.set_state(db, gozcu_state.STATE_HEARTBEAT, {"at": to_db(at - timedelta(minutes=1))})
    await repo.set_state(db, gozcu_state.STATE_ALERTS, {"sites": {"arabam": {"alerted_at": to_db(at)}}})
    row = Listing(source=ListingSource.SAHIBINDEN, source_listing_id="1310000001", visibility=Visibility.ALERT_ONLY,
                  model="Corolla")
    lid = await repo.upsert_listing(db, row)
    await repo.add_observation(db, lid, price=PriceInfo(raw="1.100.000", status=PriceStatus.NAKIT, amount=1_100_000,
                                                        cash=1_100_000), km=80_000, channel="user_screen")
    async with _client(create_app(make_ctx(db, settings, paths))) as ac:
        page = (await ac.get("/durum")).text
    block = _block(page)
    assert "henüz veri yok" not in block and "bugün 1 uyarı" in block and "son 24 saatte 1 yeni ilan" in block
    sahibinden = block.split("<b>sahibinden</b>", 1)[1].split("</tr>", 1)[0]
    assert "(2 sekme)" in sahibinden and "status-ok" in sahibinden and "İzleniyor" in sahibinden
    assert "dk önce" in sahibinden and 'data-label="Son 24 saatte yeni ilan">1<' in sahibinden
    arabam = block.split("<b>arabam</b>", 1)[1].split("</tr>", 1)[0]
    assert "status-error" in arabam and "Doğrulama bekliyor" in arabam and "itibarıyla" in arabam
    assert "<script>" not in arabam and "&lt;script&gt;" in arabam
    for removed in ("Borusan", "borusannext", "Spoticar", "spoticar"):  # U22: only sahibinden and arabam
        assert removed not in block, removed
    for removed in ("DOD", "Carvak"):  # U20: removed everywhere
        assert removed not in block, removed
    assert 'data-label="Bugün okunan ilan sayfası">0' in sahibinden  # U20 detail reading count


class _NoGozcuBackend:
    """A backend written before the Gözcü (no gozcu_status): Durum still renders."""

    async def health(self) -> HealthReport:
        return HealthReport(ok=True, items=[HealthItem(name="Veritabanı", status="ok", critical=True)],
                            snapshot=StatusSnapshot(generated_at=now()))


async def test_durum_renders_with_a_backend_without_the_gozcu(db: Database, settings: Settings,
                                                              paths: ResolvedPaths) -> None:
    async with _client(create_app(make_ctx(db, settings, paths), backend=_NoGozcuBackend())) as ac:
        response = await ac.get("/durum")
    assert response.status_code == 200 and "Gözcü: henüz veri yok" in _block(response.text)
