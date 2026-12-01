"""'Değerlendirilemeyenler' on the panel (decisions.md U21): inputs that could not be evaluated are
listed on the panel (first 5) and on their own page with the reason, the listing link and the pictures
that still exist; a picture and its thumbnail are served only from the app folders; 'Tekrar dene'
sends the input again as a panel analysis, 'Kaldır' dismisses it."""

from __future__ import annotations

import re

import httpx
from fastapi import FastAPI
from helpers_ui import FakePipeline, make_ctx
from PIL import Image

from kelepir.config.settings import ResolvedPaths, Settings
from kelepir.core.enums import Channel
from kelepir.db.connection import Database
from kelepir.notify import unevaluated
from kelepir.ui.app import create_app

BASE = "http://127.0.0.1:8765"
CSRF_RE = re.compile(r'name="csrf" value="([^"]+)"')
LINK = "https://www.sahibinden.com/ilan/vasita-otomobil-toyota-corolla-1-8-hybrid-1310355999/detay"


def _client(app: FastAPI) -> httpx.AsyncClient:
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url=BASE, headers={"Origin": BASE})


async def _seed(db: Database, paths: ResolvedPaths) -> tuple[str, bytes]:
    """One entry with two pictures, the second removed by the retention meanwhile."""
    folder = paths.data_dir / "analiz" / "_gelen_20261130-101500_ab12cd"
    folder.mkdir(parents=True)
    shot, gone = folder / "ekran-01.png", folder / "ekran-02.png"
    Image.new("RGB", (800, 600), "white").save(shot)
    Image.new("RGB", (800, 600), "gray").save(gone)
    item_id = await unevaluated.record_unevaluated(
        db, channel="telegram", reason="Görseller okunamadı: Claude kullanım sınırına ulaşıldı.",
        data_dir=paths.data_dir, link=LINK, files=[shot, gone])
    gone.unlink()
    return item_id, shot.read_bytes()


async def test_the_panel_and_its_page_list_the_inputs_with_link_and_pictures(
        db: Database, settings: Settings, paths: ResolvedPaths) -> None:
    item_id, picture = await _seed(db, paths)
    async with _client(create_app(make_ctx(db, settings, paths, pipeline=FakePipeline()))) as ac:
        panel = (await ac.get("/")).text
        assert "⚠️ Değerlendirilemeyenler" in panel and "Görseller okunamadı" in panel
        page = (await ac.get("/degerlendirilemeyenler")).text
        assert "Telegram" in page and f'href="{LINK}"' in page and "İlana git ↗" in page
        assert f'src="/degerlendirilemeyen/{item_id}/0/kucuk"' in page
        assert f"/degerlendirilemeyen/{item_id}/1" not in page and "1 görsel artık yok" in page
        full = await ac.get(f"/degerlendirilemeyen/{item_id}/0")
        assert full.status_code == 200 and full.content == picture
        small = await ac.get(f"/degerlendirilemeyen/{item_id}/0/kucuk")
        assert small.status_code == 200 and small.headers["content-type"] == "image/jpeg"
        for missing in (f"/degerlendirilemeyen/{item_id}/1", f"/degerlendirilemeyen/{item_id}/7",
                        "/degerlendirilemeyen/yok/0", f"/degerlendirilemeyen/{item_id}/1/kucuk"):
            assert (await ac.get(missing)).status_code == 404, missing


async def test_a_picture_outside_the_app_folders_is_never_served(
        db: Database, settings: Settings, paths: ResolvedPaths) -> None:
    outside = paths.data_dir.parent / "baska" / "gizli.png"
    outside.parent.mkdir(parents=True)
    Image.new("RGB", (40, 30), "red").save(outside)
    item_id = await unevaluated.record_unevaluated(db, channel="panel", reason="r", data_dir=paths.data_dir,
                                                   files=[outside])
    async with _client(create_app(make_ctx(db, settings, paths))) as ac:
        assert (await ac.get(f"/degerlendirilemeyen/{item_id}/0")).status_code == 404
        assert "1 görsel artık yok" in (await ac.get("/degerlendirilemeyenler")).text


async def test_retry_sends_the_input_again_and_dismiss_removes_it(
        db: Database, settings: Settings, paths: ResolvedPaths) -> None:
    item_id, _picture = await _seed(db, paths)
    pipeline = FakePipeline()
    app = create_app(make_ctx(db, settings, paths, pipeline=pipeline))
    async with _client(app) as ac:
        token = CSRF_RE.search((await ac.get("/degerlendirilemeyenler")).text)
        assert token
        retry = await ac.post(f"/degerlendirilemeyen/{item_id}/tekrar", data={"csrf": token.group(1)})
        assert retry.status_code == 303 and retry.headers["location"].startswith("/analiz/")
        [task] = app.state.tasks.recent()
        assert task.handle is not None
        await task.handle
        [raw] = pipeline.inputs
        assert raw.channel is Channel.PANEL and raw.links == [LINK]
        assert [p.name for p in raw.files] == ["ekran-01.png"]  # the pictures that still exist
        assert await unevaluated.list_unevaluated(db) == []  # a new failure records it again
        # dismiss
        other = await unevaluated.record_unevaluated(db, channel="panel", reason="okunamadı",
                                                     data_dir=paths.data_dir, link=LINK)
        gone = await ac.post(f"/degerlendirilemeyen/{other}/kaldir",
                             data={"csrf": token.group(1), "geri": "/degerlendirilemeyenler"})
        assert gone.status_code == 303 and gone.headers["location"].startswith("/degerlendirilemeyenler")
        page = (await ac.get(gone.headers["location"])).text
        assert "Listeden kaldırıldı." in page and "Değerlendirilemeyen girdi yok." in page
        again = await ac.post(f"/degerlendirilemeyen/{other}/kaldir", data={"csrf": token.group(1)})
        assert "Bu kayıt zaten yok." in (await ac.get(again.headers["location"])).text
        # nothing left to send (no picture, no link): an error, nothing started
        empty = await unevaluated.record_unevaluated(db, channel="panel", reason="r", data_dir=paths.data_dir)
        refused = await ac.post(f"/degerlendirilemeyen/{empty}/tekrar", data={"csrf": token.group(1)})
        assert "Tekrar denenecek bir şey kalmadı" in (await ac.get(refused.headers["location"])).text
        assert len(pipeline.inputs) == 1 and len(app.state.tasks.recent()) == 1
