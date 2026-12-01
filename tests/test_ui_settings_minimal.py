"""Ayarlar → Telegram bildirimleri (decisions.md U14): the minimal-mode switch and the opportunity
thresholds are shown and saved as panel overrides (real PanelBackend, temporary database)."""

from __future__ import annotations

import html
import re
from typing import Any

import httpx
from helpers_ui import make_ctx

from kelepir.config.settings import ResolvedPaths, Settings
from kelepir.core.enums import Confidence, Tier
from kelepir.db import repo
from kelepir.db.connection import Database
from kelepir.ui.app import create_app

BASE = "http://127.0.0.1:8765"
CSRF_RE = re.compile(r'name="csrf" value="([^"]+)"')
FLASH_RE = re.compile(r'<div class="flash flash-(\w+)" role="status">(.*?)</div>', re.S)


def _client(app: Any) -> httpx.AsyncClient:
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url=BASE, headers={"Origin": BASE})


async def _post(ac: httpx.AsyncClient, data: dict[str, Any]) -> tuple[str, str]:
    token = CSRF_RE.search((await ac.get("/ayarlar")).text)
    assert token
    response = await ac.post("/ayarlar/bildirim-modu", data={"csrf": token.group(1), **data})
    assert response.status_code == 303 and response.headers["location"].endswith("#bildirim-modu")
    page = (await ac.get(response.headers["location"])).text
    match = FLASH_RE.search(page)
    assert match, "no flash message"
    return match.group(1), html.unescape(match.group(2))


async def test_the_section_shows_the_defaults(db: Database, settings: Settings, paths: ResolvedPaths) -> None:
    async with _client(create_app(make_ctx(db, settings, paths))) as ac:
        page = (await ac.get("/ayarlar")).text
    section = page.split('id="bildirim-modu"', 1)[1].split("</section>", 1)[0]
    assert "Telegram bildirimleri" in section and "sade mod açık" in section
    assert 'name="sade" value="1" checked' in section
    assert 'value="P1" checked' in section and 'value="P2" checked' in section
    assert 'value="P3" checked' not in section and 'value="P4" checked' not in section
    # the Telegram policy of 2026-11-30 afternoon: 📞 from r <= -3 %, no confidence / budget condition
    assert 'name="indirim" inputmode="decimal" value="3"' in section
    assert 'name="butce" inputmode="decimal" value="0"' in section
    assert '<option value="low" selected>düşük</option>' in section
    assert "Gözcü doğrulama bekliyor" in section and "Claude oturumu" in section
    assert "⭐ FIRSAT" in section and "🤝 açılış teklifi" in section and "⏳ İnceleniyor" in section


async def test_saving_the_thresholds_stores_overrides_and_applies_them(
        db: Database, settings: Settings, paths: ResolvedPaths) -> None:
    ctx = make_ctx(db, settings, paths)
    async with _client(create_app(ctx)) as ac:
        kind, text = await _post(ac, {"sade": "1", "kademe": ["P1", "P2", "P3"], "indirim": "7,5", "guven": "high",
                                      "butce": "60"})
        assert (kind, text) == ("ok", "Telegram bildirim ayarları kaydedildi.")
        firsat = ctx.config.settings.telegram.firsat
        assert firsat.tiers == [Tier.P1, Tier.P2, Tier.P3] and firsat.min_discount_pct == 7.5
        assert firsat.min_confidence is Confidence.HIGH and firsat.min_budget_p == 0.6
        assert ctx.config.settings.telegram.minimal is True
        overrides = await repo.get_settings_overrides(db)
        assert overrides == {"telegram.firsat.tiers": ["P1", "P2", "P3"], "telegram.firsat.min_discount_pct": 7.5,
                             "telegram.firsat.min_confidence": "high", "telegram.firsat.min_budget_p": 0.6}
        # unchecking 'Sade mod' (the U13 behaviour) is one more override
        kind, _ = await _post(ac, {"kademe": ["P1", "P2", "P3"], "indirim": "7,5", "guven": "high", "butce": "60"})
        assert kind == "ok" and ctx.config.settings.telegram.minimal is False
        assert (await repo.get_settings_overrides(db))["telegram.minimal"] is False
        page = (await ac.get("/ayarlar")).text
        assert "sade mod kapalı" in page and "<code>telegram.minimal</code> = <code>False</code>" in page


async def test_invalid_values_save_nothing(db: Database, settings: Settings, paths: ResolvedPaths) -> None:
    ctx = make_ctx(db, settings, paths)
    async with _client(create_app(ctx)) as ac:
        kind, text = await _post(ac, {"sade": "1", "indirim": "yüzde beş", "guven": "çok", "butce": "150"})
    assert kind == "error"
    assert "En az bir model önceliği" in text and "İndirim eşiği" in text and "Bütçe olasılığı" in text
    assert "Fiyat güveni" in text
    assert await repo.get_settings_overrides(db) == {}
    assert ctx.config.settings.telegram.firsat.tiers == [Tier.P1, Tier.P2]
