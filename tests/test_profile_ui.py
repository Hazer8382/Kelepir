"""Panel 'Ayarlar' → Arama profili (release 1.1, kelepir.ui.profile_page): GET shows every profile
field (risky list with reason + 'Göster'), POST needs the CSRF token, writes profile.yaml, applies
it live (DB overrides of changed values go) and re-evaluates silently in the background."""

from __future__ import annotations

import html
import re
from pathlib import Path
from typing import Any

import httpx
import pytest
import yaml
from helpers_ui import NoHttp

from kelepir.config import profile as P
from kelepir.config.loader import load_all
from kelepir.core.context import AppContext
from kelepir.db import repo
from kelepir.db.connection import Database
from kelepir.ui import profile_page
from kelepir.ui.app import create_app

BASE = "http://127.0.0.1:8765"
CONFIG_DIR = Path(__file__).resolve().parents[1] / "tests" / "fixtures" / "config_ref"
CSRF_RE = re.compile(r'name="csrf" value="([^"]+)"')
FLASH_RE = re.compile(r'<div class="flash flash-(\w+)" role="status">(.*?)</div>', re.S)


class RecordingPipeline:
    def __init__(self) -> None:
        self.runs: list[dict[str, Any]] = []

    async def reevaluate_all(self, **kwargs: Any) -> str:
        self.runs.append(kwargs)
        return "ok"


def _ctx(db: Database, pipeline: Any = None) -> AppContext:
    return AppContext(config=load_all(CONFIG_DIR, profile=None), db=db, http=NoHttp(), pipeline=pipeline)


def _client(app: Any) -> httpx.AsyncClient:
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url=BASE, headers={"Origin": BASE})


def form_data(profile: P.Profile) -> dict[str, Any]:
    """The posted form of a profile (what the page sends when nothing is changed)."""
    f = profile.filters
    data: dict[str, Any] = {
        "mode": profile.mode,
        "ai_provider": profile.ai.provider,
        "ai_model": profile.ai.model or "",
        "ai_daily_limit": str(profile.ai.daily_limit),
        "ai_hourly_limit": str(profile.ai.hourly_user_limit),
        "platform": list(profile.platforms),
        "price_min": str(f.price_min),
        "price_max": str(f.price_max),
        "budget": "" if f.budget is None else str(f.budget),
        "year_min": "" if f.year_min is None else str(f.year_min),
        "year_max": "" if f.year_max is None else str(f.year_max),
        "km_max": "" if f.km_max is None else str(f.km_max),
        "km_exempt": list(f.km_max_exempt),
        "make": list(f.makes),
        "favourite": list(f.favourites),
        "risky": list(f.show_risky),
        "base_city": f.base_city or "",
        "active_start": profile.schedule.active_hours.start,
        "active_end": profile.schedule.active_hours.end,
        "day": list(profile.schedule.days),
        "data_dir": profile.storage.data_dir or "",
    }
    for name, on in (("automatic_only", f.automatic_only), ("hide_hood_roof", f.paint.hide_hood_roof),
                     ("hide_heavy_paint", f.paint.hide_heavy_paint), ("telegram", profile.notify.telegram)):
        if on:
            data[name] = "1"
    return data


async def _post(ac: httpx.AsyncClient, data: dict[str, Any]) -> tuple[str, str]:
    page = (await ac.get("/ayarlar")).text
    token = CSRF_RE.search(page)
    assert token
    response = await ac.post("/ayarlar/profil", data={"csrf": token.group(1), **data})
    assert response.status_code == 303, response.text[:300]
    after = (await ac.get(response.headers["location"])).text
    flash = FLASH_RE.search(after)
    assert flash, "no flash message"
    return flash.group(1), html.unescape(flash.group(2))


async def _wait_reevaluation(ctx: AppContext) -> None:
    state = ctx.extras.get(profile_page.REEVAL_KEY)
    if state and state.get("task") is not None:
        await state["task"]


async def test_get_shows_every_profile_field(tmp_env: dict[str, str], db: Database) -> None:
    ctx = _ctx(db)
    async with _client(create_app(ctx)) as ac:
        page = (await ac.get("/ayarlar")).text
    assert "⚙️ Ayarlar" in page and 'id="profil"' in page and "Arama profili" in page
    assert "profil dosyası yok" in page
    for name in ("price_min", "price_max", "budget", "year_min", "year_max", "km_max", "km_exempt", "automatic_only",
                 "make", "favourite", "risky", "base_city", "hide_hood_roof", "hide_heavy_paint", "ai_provider",
                 "ai_model", "ai_daily_limit", "ai_hourly_limit", "platform", "active_start", "active_end", "day",
                 "mode", "data_dir", "telegram"):
        assert f'name="{name}"' in page, name
    text = html.unescape(page)
    assert 'value="psa_16_thp"' in page and "1.6 THP" in text and "zincir" in text and "Göster" in text
    assert re.search(r'name="favourite" value="corolla_e210_sedan_hybrid" checked', page)
    assert re.search(r'name="risky" value="psa_16_thp" id="risky_psa_16_thp" aria-label="[^"]*">', page)  # unchecked
    assert "kapatılamaz" in text  # structural hiding is shown, not switchable


async def test_post_without_csrf_is_refused(tmp_env: dict[str, str], db: Database) -> None:
    ctx = _ctx(db)
    async with _client(create_app(ctx)) as ac:
        response = await ac.post("/ayarlar/profil", data=form_data(P.profile_from_config(ctx.config)))
        bad = await ac.post("/ayarlar/profil", data={"csrf": "yanlis", **form_data(P.profile_from_config(ctx.config))})
    assert response.status_code == 403 and bad.status_code == 403
    assert not P.profile_path(ctx.config.paths).exists()


async def test_post_saves_the_profile_applies_it_and_reevaluates(tmp_env: dict[str, str], db: Database) -> None:
    pipeline = RecordingPipeline()
    await repo.set_settings_override(db, "price.band_max", 1_280_000)
    await repo.set_settings_override(db, "telegram.minimal", False)
    ctx = AppContext(config=load_all(CONFIG_DIR, overrides=await repo.get_settings_overrides(db), profile=None),
                     db=db, http=NoHttp(), pipeline=pipeline)
    data = form_data(P.profile_from_config(ctx.config))
    data.update(price_max="1.250.000", budget="1100000", risky=["psa_16_thp"], km_max="", year_min="2016",
                favourite=["corolla_e210_sedan_hybrid", "captur_mk2_13tce"])
    data.pop("hide_hood_roof")
    async with _client(create_app(ctx)) as ac:
        kind, message = await _post(ac, data)
        await _wait_reevaluation(ctx)
    assert kind == "ok" and "kaydedildi" in message and "yeniden değerlendiriliyor" in message
    path = P.profile_path(ctx.config.paths)
    saved = yaml.safe_load(path.read_text(encoding="utf-8"))
    assert saved["filters"]["price_max"] == 1_250_000 and saved["filters"]["show_risky"] == ["psa_16_thp"]
    assert saved["filters"]["km_max"] is None and saved["filters"]["paint"]["hide_hood_roof"] is False
    assert ctx.config.profile is not None and ctx.config.profile.filters.year_min == 2016
    # live configuration: the changed band_max beats the old DB override (which is removed)
    assert ctx.config.settings.price.band_max == 1_250_000 and ctx.config.settings.filters.year_min == 2016
    overrides = await repo.get_settings_overrides(db)
    assert "price.band_max" not in overrides and overrides.get("telegram.minimal") is False
    assert ctx.config.settings.telegram.minimal is False
    assert all(e.id != "psa_16_thp" for e in ctx.config.models.x.engines)
    assert ctx.config.models.family("captur_mk2_13tce").tier.value == "P1"
    assert pipeline.runs == [{"queue_ai": True}]  # one silent background run


async def test_unchanged_form_changes_nothing(tmp_env: dict[str, str], db: Database) -> None:
    await repo.set_settings_override(db, "price.band_max", 1_280_000)
    ctx = AppContext(config=load_all(CONFIG_DIR, overrides=await repo.get_settings_overrides(db), profile=None),
                     db=db, http=NoHttp(), pipeline=None)
    before = ctx.config
    async with _client(create_app(ctx)) as ac:
        kind, message = await _post(ac, form_data(P.profile_from_config(ctx.config)))
    assert kind == "ok" and "yeniden değerlendiriliyor" not in message  # no pipeline: nothing to re-evaluate
    assert (await repo.get_settings_overrides(db)) == {"price.band_max": 1_280_000}  # override kept
    assert ctx.config.settings == before.settings and ctx.config.rules == before.rules
    assert ctx.config.models.families == before.models.families


@pytest.mark.parametrize(
    ("changes", "fragment"),
    [
        ({"price_min": "1400000"}, "en düşük fiyat"),
        ({"price_max": "çok"}, "sayı olmalı"),
        ({"active_start": "25:99"}, "saat"),
        ({"price_min": ""}, "boş bırakılamaz"),
    ],
)
async def test_invalid_input_is_refused_with_a_turkish_message(
    tmp_env: dict[str, str], db: Database, changes: dict[str, str], fragment: str
) -> None:
    ctx = _ctx(db)
    data = {**form_data(P.profile_from_config(ctx.config)), **changes}
    async with _client(create_app(ctx)) as ac:
        kind, message = await _post(ac, data)
    assert kind == "error" and fragment in message.lower()
    assert not P.profile_path(ctx.config.paths).exists() and ctx.config.profile is None


async def test_page_shows_the_stored_profile(tmp_env: dict[str, str], db: Database) -> None:
    data_dir = Path(tmp_env["KELEPIR_DATA_DIR"])
    P.save_profile(data_dir / "profile.yaml", P.Profile.model_validate(
        {"ai": {"provider": "openai", "model": "gpt-x"}, "filters": {"show_risky": ["psa_16_thp"], "base_city": "Konya"}}))
    ctx = AppContext(config=load_all(CONFIG_DIR), db=db, http=NoHttp())
    async with _client(create_app(ctx)) as ac:
        page = (await ac.get("/ayarlar")).text
    assert "profil dosyası kullanılıyor" in page
    assert re.search(r'name="risky" value="psa_16_thp" id="risky_psa_16_thp" aria-label="[^"]*" checked', page)
    assert '<option value="openai" selected>' in page and 'value="gpt-x"' in page
