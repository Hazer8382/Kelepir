"""Panel notices (2026-12-01): news of followed listings stays on every page until 'Tamam'."""

from __future__ import annotations

import re

import httpx

from helpers_ui import make_ctx, seed_listing, telegram_secrets
from kelepir.config.settings import ResolvedPaths, Settings
from kelepir.db.connection import Database
from kelepir.notify import notice
from kelepir.ui.app import create_app

BASE = "http://127.0.0.1:8765"
CSRF_RE = re.compile(r'name="csrf" value="([^"]+)"')


async def test_notices_are_deduplicated_and_marked_read(db: Database) -> None:
    first, created = await notice.add_notice(db, kind=notice.KIND_PRICE, text="📉 Fiyat düştü: Corolla", key="k1")
    again, created_again = await notice.add_notice(db, kind=notice.KIND_PRICE, text="tekrar", key="k1")
    assert created and not created_again and again == first
    await notice.add_notice(db, kind=notice.KIND_REMOVED, text="Takipteki ilan satılmış: Corolla", key="k2")
    assert await notice.unread_count(db) == 2
    assert [n.kind for n in await notice.unread_notices(db)] == [notice.KIND_REMOVED, notice.KIND_PRICE]
    assert await notice.mark_read(db, first) == 1 and await notice.mark_read(db, first) == 0
    assert await notice.unread_count(db) == 1
    assert await notice.mark_read(db) == 1 and await notice.unread_count(db) == 0
    assert len(await notice.recent_notices(db)) == 2  # still listed on ⭐ Takip (read)


async def test_banner_on_every_page_until_tamam(db: Database, settings: Settings, paths: ResolvedPaths) -> None:
    ctx = make_ctx(db, settings, paths, secrets=telegram_secrets())
    listing_id = await seed_listing(db)
    await notice.add_notice(db, kind=notice.KIND_REMOVED, text="Takipteki ilan satılmış <b>Corolla</b>",
                            listing_id=listing_id, key="sold")
    transport = httpx.ASGITransport(app=create_app(ctx))
    async with httpx.AsyncClient(transport=transport, base_url=BASE, headers={"Origin": BASE}) as ac:
        for path in ("/", "/takip", "/aranacaklar"):
            page = (await ac.get(path)).text
            assert "Takipteki ilan satılmış &lt;b&gt;Corolla&lt;/b&gt;" in page, path  # escaped
            assert f'action="/bildirim/' in page and f'href="/ilan/{listing_id}"' in page
        takip_page = (await ac.get("/takip")).text
        assert "Bildirimler" in takip_page and 'class="nav-count"' in takip_page
        [notice_id] = [n.id for n in await notice.unread_notices(db)]
        assert (await ac.post(f"/bildirim/{notice_id}/okundu", data={"geri": "/takip"})).status_code == 403
        token = CSRF_RE.search(takip_page).group(1)  # type: ignore[union-attr]
        done = await ac.post(f"/bildirim/{notice_id}/okundu", data={"csrf": token, "geri": "/takip"})
        assert done.status_code == 303 and done.headers["location"].startswith("/takip")
        assert await notice.unread_count(db) == 0
        page = (await ac.get("/")).text
        assert 'action="/bildirim/' not in page
        assert "Bildirimler" in (await ac.get("/takip")).text  # the history stays on ⭐ Takip
