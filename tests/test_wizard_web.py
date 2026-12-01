"""First-run wizard /kurulum (release 1.1, workstream D): redirect gate, every step POST with the CSRF
token, validation messages, secrets written and never echoed, the Gözcü status, finishing writes a
loadable profile.yaml."""

from __future__ import annotations

import dataclasses
import html
import re
from collections import namedtuple
from pathlib import Path
from typing import Any

import httpx
import pytest
import yaml
from helpers_ui import NoHttp, seed_listing

from kelepir.config import profile as P
from kelepir.config.loader import load_all, load_secrets
from kelepir.core.context import AppContext
from kelepir.db.connection import Database
from kelepir.ui import api_gozcu
from kelepir.ui import wizard as wz
from kelepir.ui.app import create_app

BASE = "http://127.0.0.1:8765"
CONFIG_DIR = Path(__file__).resolve().parents[1] / "tests" / "fixtures" / "config_ref"
CSRF_RE = re.compile(r'name="csrf" value="([^"]+)"')
FLASH_RE = re.compile(r'<div class="flash flash-(\w+)" role="status">(.*?)</div>', re.S)
GB = 1024**3
Usage = namedtuple("Usage", "total used free")
API_KEY = "sk-test-SECRET-abcdefghijklmnop1234"
PASSWORD = "cok-gizli-parola-1234"


class Recorder:
    def __init__(self) -> None:
        self.key_calls: list[tuple[Any, ...]] = []
        self.telegram_calls = 0
        self.free = 50 * GB

    async def check_key(self, provider: str, key: str | None, model: str | None = None, **kwargs: Any) -> tuple[bool, str]:
        self.key_calls.append((provider, key, model))
        return (key == API_KEY), ("anahtar çalışıyor" if key == API_KEY else "anahtar geçersiz")

    async def telegram(self, ctx: AppContext) -> tuple[bool, str]:
        self.telegram_calls += 1
        return True, "Test mesajı gönderildi"

    def disk_usage(self, path: str) -> Usage:
        return Usage(100 * GB, 100 * GB - self.free, self.free)


@pytest.fixture
def no_skip(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv(wz.ENV_SKIP, raising=False)


def _ctx(db: Database) -> AppContext:
    return AppContext(config=load_all(CONFIG_DIR, profile="auto"), db=db, http=NoHttp(), pipeline=None)


def _app(ctx: AppContext, rec: Recorder, *, gate: bool | None = True) -> Any:
    app = create_app(ctx, setup_gate=gate)
    app.state.wizard = wz.WizardServices(key_checker=rec.check_key, telegram_tester=rec.telegram,
                                         disk_usage=rec.disk_usage, lan_addresses=lambda: ["192.168.1.20"])
    return app


def _client(app: Any) -> httpx.AsyncClient:
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url=BASE, headers={"Origin": BASE})


async def _csrf(ac: httpx.AsyncClient) -> str:
    page = (await ac.get("/kurulum/mod")).text
    match = CSRF_RE.search(page)
    assert match
    return match.group(1)


async def _post(ac: httpx.AsyncClient, step: str, data: dict[str, Any]) -> tuple[str, str | None, str | None, str]:
    """POST one step; returns (location, flash kind, flash text, page html after the redirect)."""
    token = await _csrf(ac)
    response = await ac.post(f"/kurulum/{step}", data={"csrf": token, **data})
    assert response.status_code == 303, response.text[:400]
    location = response.headers["location"]
    page = (await ac.get(location)).text
    flash = FLASH_RE.search(page)
    return (location.split("?")[0], flash.group(1) if flash else None,
            html.unescape(flash.group(2)) if flash else None, page)


# --------------------------------------------------------------------------- gate


async def test_panel_redirects_to_wizard_without_profile(tmp_env: dict[str, str], db: Database, no_skip: None) -> None:
    async with _client(_app(_ctx(db), Recorder())) as ac:
        response = await ac.get("/ayarlar")
        assert response.status_code == 303 and response.headers["location"] == "/kurulum"
        first = await ac.get("/kurulum")
        assert first.headers["location"] == "/kurulum/mod"
        page = await ac.get("/kurulum/mod")
        assert page.status_code == 200 and "Kurulum türü" in page.text and "Yerel (bu bilgisayar)" in page.text
        assert (await ac.get("/saglik")).status_code in (200, 503)  # machine paths are never redirected


async def test_owner_server_is_never_redirected(tmp_env: dict[str, str], db: Database, no_skip: None,
                                                monkeypatch: pytest.MonkeyPatch) -> None:
    ctx = _ctx(db)
    await seed_listing(db)  # existing data = an installed app (the owner's server has no profile)
    async with _client(_app(ctx, Recorder())) as ac:
        assert (await ac.get("/ayarlar")).status_code == 200
    assert not (Path(tmp_env["KELEPIR_DATA_DIR"]) / "profile.yaml").exists()  # nothing generated
    assert load_secrets(ctx.config.paths.secrets_path).gozcu_token is None


async def test_skip_env_and_default_gate_off(tmp_env: dict[str, str], db: Database, no_skip: None,
                                             monkeypatch: pytest.MonkeyPatch) -> None:
    ctx = _ctx(db)
    async with _client(_app(ctx, Recorder(), gate=None)) as ac:  # tests/backends without the real app: off
        assert (await ac.get("/ayarlar")).status_code == 200
    monkeypatch.setenv(wz.ENV_SKIP, "1")
    async with _client(_app(ctx, Recorder(), gate=True)) as ac:
        assert (await ac.get("/ayarlar")).status_code == 200


async def test_post_without_csrf_is_refused(tmp_env: dict[str, str], db: Database, no_skip: None) -> None:
    async with _client(_app(_ctx(db), Recorder())) as ac:
        response = await ac.post("/kurulum/mod", data={"mode": "local"})
        assert response.status_code == 403
        assert not (Path(tmp_env["KELEPIR_DATA_DIR"]) / wz.DRAFT_FILE).exists()


# --------------------------------------------------------------------------- steps


async def test_mode_step_server_needs_password_and_never_echoes_it(tmp_env: dict[str, str], db: Database,
                                                                    no_skip: None) -> None:
    ctx = _ctx(db)
    async with _client(_app(ctx, Recorder())) as ac:
        where, kind, text, _ = await _post(ac, "mod", {"mode": "server", "eylem": "ileri"})
        assert where == "/kurulum/mod" and kind == "error" and "parola" in text
        _, kind, text, _ = await _post(ac, "mod", {"mode": "server", "panel_password": "kisa",
                                                   "panel_password2": "kisa"})
        assert kind == "error" and "16" in text
        _, kind, text, _ = await _post(ac, "mod", {"mode": "server", "panel_password": PASSWORD,
                                                   "panel_password2": PASSWORD + "x"})
        assert kind == "error" and "aynı değil" in text
        where, kind, _, page = await _post(ac, "mod", {"mode": "server", "panel_password": PASSWORD,
                                                       "panel_password2": PASSWORD})
        assert where == "/kurulum/yz" and kind == "ok"
        assert PASSWORD not in page
        mode_page = (await ac.get("/kurulum/mod")).text
        assert PASSWORD not in mode_page and "•••• kayıtlı" in mode_page
    secrets = load_secrets(ctx.config.paths.secrets_path)
    assert secrets.panel_password is not None and secrets.panel_password.get_secret_value() == PASSWORD
    assert wz.load_draft(ctx).profile.mode == "server"


async def test_ai_step_key_saved_tested_and_hidden(tmp_env: dict[str, str], db: Database, no_skip: None) -> None:
    ctx = _ctx(db)
    rec = Recorder()
    async with _client(_app(ctx, rec)) as ac:
        base = {"ai_daily_limit": "20", "ai_hourly_limit": "5"}
        where, kind, text, _ = await _post(ac, "yz", {**base, "ai_provider": "openai", "eylem": "ileri"})
        assert where == "/kurulum/yz" and kind == "error" and "anahtar" in text.lower()
        where, kind, text, page = await _post(ac, "yz", {**base, "ai_provider": "anthropic", "ai_key": API_KEY,
                                                         "ai_model": "claude-sonnet-5-5", "eylem": "dene"})
        assert where == "/kurulum/yz" and kind == "ok" and "çalışıyor" in text
        assert rec.key_calls[-1] == ("anthropic", API_KEY, "claude-sonnet-5-5")
        assert API_KEY not in page and "anahtar •••• kayıtlı" in page
        # 'Anahtarı dene' again without typing: the stored key is used
        await _post(ac, "yz", {**base, "ai_provider": "anthropic", "eylem": "dene"})
        assert rec.key_calls[-1][1] == API_KEY
        where, kind, _, _ = await _post(ac, "yz", {**base, "ai_provider": "anthropic", "eylem": "ileri",
                                                   "ai_model": "claude-sonnet-5-5"})
        assert where == "/kurulum/depolama"
        _, kind, text, _ = await _post(ac, "yz", {**base, "ai_daily_limit": "yirmi", "ai_provider": "none"})
        assert kind == "error" and "sayı" in text
    secrets = load_secrets(ctx.config.paths.secrets_path)
    assert secrets.ai_keys.anthropic is not None and secrets.ai_keys.anthropic.get_secret_value() == API_KEY
    profile = wz.load_draft(ctx).profile
    assert profile.ai.provider == "anthropic" and profile.ai.model == "claude-sonnet-5-5"
    assert API_KEY not in (Path(tmp_env["KELEPIR_DATA_DIR"]) / wz.DRAFT_FILE).read_text(encoding="utf-8")


async def test_storage_step_free_space(tmp_env: dict[str, str], db: Database, no_skip: None, tmp_path: Path) -> None:
    ctx = _ctx(db)
    rec = Recorder()
    target = tmp_path / "veri"
    async with _client(_app(ctx, rec)) as ac:
        rec.free = 1 * GB
        where, kind, text, _ = await _post(ac, "depolama", {"data_dir": str(target)})
        assert where == "/kurulum/depolama" and kind == "error" and "en az 2 GB" in text
        rec.free = 3 * GB
        where, kind, text, _ = await _post(ac, "depolama", {"data_dir": str(target)})
        assert where == "/kurulum/platform" and kind == "info" and "5 GB" in text and "yeniden başlat" in text
        _, kind, text, _ = await _post(ac, "depolama", {"data_dir": "goreli/klasor"})
        assert kind == "error" and "Tam yol" in text
    assert wz.load_draft(ctx).profile.storage.data_dir == str(target)


async def test_platform_filter_make_risky_paint_schedule_steps(tmp_env: dict[str, str], db: Database,
                                                               no_skip: None) -> None:
    ctx = _ctx(db)
    async with _client(_app(ctx, Recorder())) as ac:
        _, kind, text, _ = await _post(ac, "platform", {})
        assert kind == "error" and "En az bir platform" in text
        where, _, _, _ = await _post(ac, "platform", {"platform": ["arabam"]})
        assert where == "/kurulum/filtre"
        bad = {"price_min": "1300000", "price_max": "900000", "automatic_only": "1"}
        _, kind, text, _ = await _post(ac, "filtre", bad)
        assert kind == "error" and "küçük olmalı" in text
        where, _, _, _ = await _post(ac, "filtre", {"price_min": "700.000", "price_max": "1.000.000", "budget": "",
                                                    "year_min": "2016", "year_max": "", "km_max": "180000"})
        assert where == "/kurulum/marka"
        view = wz.catalog_view(ctx)
        make = view.makes[0]
        fam = view.shown_families[0].key
        search = await ac.post("/kurulum/marka", data={"csrf": await _csrf(ac), "eylem": "ara", "ara": "toyota"})
        assert search.status_code == 303 and "ara=toyota" in search.headers["location"]
        page = (await ac.get(search.headers["location"])).text
        assert "Toyota" in page
        where, _, _, _ = await _post(ac, "marka", {"make": [make], "make_shown": view.makes, "favourite": [fam],
                                                   "favourite_shown": [f.key for f in view.shown_families]})
        assert where == "/kurulum/riskli"
        risky_page = (await ac.get("/kurulum/riskli")).text
        assert "kronik sorunları yüzünden göstermiyorum" in risky_page
        risky = view.risky[0]
        assert html.escape(risky.reason, quote=False)[:30] in risky_page or risky.reason[:20] in html.unescape(risky_page)
        where, _, _, _ = await _post(ac, "riskli", {"risky": [risky.id]})
        assert where == "/kurulum/boya"
        where, _, _, _ = await _post(ac, "boya", {"hide_heavy_paint": "1"})
        assert where == "/kurulum/gozcu"
        _, kind, text, _ = await _post(ac, "takvim", {"active_start": "07:30", "active_end": "23:00"})
        assert kind == "error" and "gün" in text
        where, _, _, _ = await _post(ac, "takvim", {"active_start": "07:30", "active_end": "24:00",
                                                    "day": ["mon", "sat"]})
        assert where == "/kurulum/telegram"
    p = wz.load_draft(ctx).profile
    assert p.platforms == ["arabam"]
    assert (p.filters.price_min, p.filters.price_max, p.filters.year_min, p.filters.km_max) == (700_000, 1_000_000,
                                                                                                2016, 180_000)
    assert p.filters.automatic_only is False  # unchecked box = manual allowed
    assert p.filters.makes == [make] and p.filters.favourites == [fam]
    assert p.filters.show_risky == [risky.id]
    assert p.filters.paint.hide_hood_roof is False and p.filters.paint.hide_heavy_paint is True
    assert p.filters.paint.hide_structural is True
    assert p.schedule.active_hours.window == "07:30-24:00" and p.schedule.days == ["mon", "sat"]


async def test_gozcu_step_code_address_and_live_status(tmp_env: dict[str, str], db: Database, no_skip: None) -> None:
    ctx = _ctx(db)
    async with _client(_app(ctx, Recorder())) as ac:
        where, _, _, page = await _post(ac, "boya", {"hide_hood_roof": "1", "hide_heavy_paint": "1"})
        assert where == "/kurulum/gozcu"
        token = api_gozcu.gozcu_token(ctx.config.secrets)
        assert token is not None and token in page  # generated on the way to the Gözcü step, shown to type in
        assert "chrome://extensions" in page and "Paketlenmemiş öğe yükle" in page
        assert str(Path(ctx.config.paths.repo_root) / "extension") in html.unescape(page)
        assert "http://127.0.0.1:8765" in page
        assert "Henüz bağlantı yok" in page and 'http-equiv="refresh"' in page
        ping = await ac.get("/api/gozcu/ping", headers={api_gozcu.TOKEN_HEADER: token})
        assert ping.status_code == 200
        page = (await ac.get("/kurulum/gozcu")).text
        assert "✅ Evet" in page and 'http-equiv="refresh"' not in page
        _, kind, text, page = await _post(ac, "gozcu", {"eylem": "kod"})
        new_token = api_gozcu.gozcu_token(ctx.config.secrets)
        assert kind == "ok" and new_token and new_token != token and new_token in page


async def test_gozcu_step_shows_lan_address_in_server_mode(tmp_env: dict[str, str], db: Database,
                                                           no_skip: None) -> None:
    ctx = _ctx(db)
    async with _client(_app(ctx, Recorder())) as ac:
        await _post(ac, "mod", {"mode": "server", "panel_password": PASSWORD, "panel_password2": PASSWORD})
        page = (await ac.get("/kurulum/gozcu")).text
        assert "http://192.168.1.20:8765" in page


async def test_telegram_step_saves_and_tests(tmp_env: dict[str, str], db: Database, no_skip: None) -> None:
    ctx = _ctx(db)
    rec = Recorder()
    token = "123456789:AAH-telegram-test-token-abcdef"
    async with _client(_app(ctx, rec)) as ac:
        _, kind, text, _ = await _post(ac, "telegram", {"telegram": "1"})
        assert kind == "error" and "token" in text
        _, kind, text, _ = await _post(ac, "telegram", {"telegram": "1", "telegram_token": "yanlis"})
        assert kind == "error" and "biçimi" in text
        where, kind, text, page = await _post(ac, "telegram", {"telegram": "1", "telegram_token": token,
                                                               "telegram_chat_id": "4242", "eylem": "test"})
        assert where == "/kurulum/telegram" and kind == "ok" and rec.telegram_calls == 1
        assert token not in page and "•••• kayıtlı" in page
        where, _, _, _ = await _post(ac, "telegram", {"telegram": "1"})
        assert where == "/kurulum/ozet"
    secrets = load_secrets(ctx.config.paths.secrets_path)
    assert secrets.telegram.chat_id == 4242 and secrets.telegram.token.get_secret_value() == token
    assert wz.load_draft(ctx).profile.notify.telegram is True


async def test_back_button_and_unknown_step(tmp_env: dict[str, str], db: Database, no_skip: None) -> None:
    async with _client(_app(_ctx(db), Recorder())) as ac:
        where, _, _, _ = await _post(ac, "filtre", {"eylem": "geri", "price_min": "x"})
        assert where == "/kurulum/platform"
        assert (await ac.get("/kurulum/yok")).status_code == 404


# --------------------------------------------------------------------------- finish


async def test_finish_writes_loadable_profile_and_opens_the_panel(tmp_env: dict[str, str], db: Database,
                                                                  no_skip: None) -> None:
    ctx = _ctx(db)
    data_dir = Path(tmp_env["KELEPIR_DATA_DIR"])
    async with _client(_app(ctx, Recorder())) as ac:
        await _post(ac, "mod", {"mode": "local"})
        await _post(ac, "yz", {"ai_provider": "none", "ai_daily_limit": "20", "ai_hourly_limit": "5"})
        await _post(ac, "depolama", {"data_dir": str(data_dir)})
        await _post(ac, "platform", {"platform": ["sahibinden", "arabam"]})
        await _post(ac, "filtre", {"price_min": "800000", "price_max": "1200000", "budget": "1100000",
                                   "km_max": "150000", "automatic_only": "1"})
        summary = (await ac.get("/kurulum/ozet")).text
        assert "Kurulumu bitir" in summary and "800.000" in summary
        token = await _csrf(ac)
        response = await ac.post("/kurulum/ozet", data={"csrf": token, "eylem": "bitir"})
        assert response.status_code == 303 and response.headers["location"].split("?")[0] == "/"
        assert (await ac.get("/ayarlar")).status_code == 200  # profile exists: no redirect any more
    profile = P.load_profile(data_dir / "profile.yaml")
    assert profile is not None
    assert profile.ai.provider == "none" and profile.filters.price_min == 800_000
    assert profile.filters.budget == 1_100_000 and profile.filters.km_max == 150_000
    assert ctx.config.profile is not None and ctx.config.settings.price.band_max == 1_200_000  # applied live
    assert not (data_dir / wz.DRAFT_FILE).exists()
    reloaded = load_all(CONFIG_DIR)
    assert reloaded.profile == profile


async def test_finish_blocked_while_server_mode_has_no_password(tmp_env: dict[str, str], db: Database,
                                                                no_skip: None) -> None:
    ctx = _ctx(db)
    draft = wz.load_draft(ctx)
    draft.profile = draft.profile.model_copy(update={"mode": "server"})
    wz.save_draft(ctx, draft)
    async with _client(_app(ctx, Recorder())) as ac:
        page = (await ac.get("/kurulum/ozet")).text
        assert "panel parolası kayıtlı değil" in page and "disabled" in page
        _, kind, text, _ = await _post(ac, "ozet", {"eylem": "bitir"})
        assert kind == "error" and "bitirilemedi" in text
    assert not (Path(tmp_env["KELEPIR_DATA_DIR"]) / "profile.yaml").exists()


async def test_finish_with_other_data_dir_writes_launcher_config(tmp_env: dict[str, str], db: Database,
                                                                 no_skip: None, tmp_path: Path) -> None:
    ctx = _ctx(db)
    root = tmp_path / "app"
    root.mkdir()
    ctx.config = dataclasses.replace(ctx.config, paths=ctx.config.paths.model_copy(update={"repo_root": root}))
    target = tmp_path / "yeni-veri"
    async with _client(_app(ctx, Recorder())) as ac:
        await _post(ac, "depolama", {"data_dir": str(target)})
        _, kind, text, _ = await _post(ac, "ozet", {"eylem": "bitir"})
    from kelepir.ops.launcher import load_launcher_config

    assert load_launcher_config(root)["data_dir"] == str(target)
    assert (target / "profile.yaml").is_file()
    assert P.load_profile(target / "profile.yaml") is not None


async def test_ayarlar_links_to_the_wizard(tmp_env: dict[str, str], db: Database, no_skip: None) -> None:
    async with _client(_app(_ctx(db), Recorder(), gate=False)) as ac:
        page = (await ac.get("/ayarlar")).text
        assert 'href="/kurulum"' in page and "Kurulum sihirbazını yeniden çalıştır" in page


def test_profile_yaml_has_no_secret(tmp_path: Path) -> None:
    text = P.profile_yaml(P.Profile())
    data = yaml.safe_load(text)
    assert "ai_keys" not in data and "panel_password" not in text
