"""Release 1.1 wizard fixes: a step that fails validation shows the values the user just typed (never
secrets), and the 'Claude aboneliği (claude CLI)' choice is disabled with a short explanation when the
claude program is missing (generic Docker image) - in the wizard and in Ayarlar."""

from __future__ import annotations

import html
import re
from pathlib import Path
from typing import Any

import httpx
import pytest
from helpers_ui import NoHttp
from test_wizard_web import API_KEY, BASE, CONFIG_DIR, Recorder, _post

from kelepir.ai import providers
from kelepir.config import profile as P
from kelepir.config.loader import load_all
from kelepir.core.context import AppContext
from kelepir.db.connection import Database
from kelepir.ui import profile_page
from kelepir.ui import wizard as wz
from kelepir.ui.app import create_app

CLI_RADIO_DISABLED = re.compile(r'<input type="radio" name="ai_provider" value="claude_cli" disabled>')


@pytest.fixture
def no_skip(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv(wz.ENV_SKIP, raising=False)


def _ctx(db: Database, profile: Any = "auto") -> AppContext:
    return AppContext(config=load_all(CONFIG_DIR, profile=profile), db=db, http=NoHttp(), pipeline=None)


def _app(ctx: AppContext, rec: Recorder, *, cli: bool = True) -> Any:
    app = create_app(ctx, setup_gate=True)
    app.state.wizard = wz.WizardServices(key_checker=rec.check_key, telegram_tester=rec.telegram,
                                         disk_usage=rec.disk_usage, lan_addresses=lambda: ["192.168.1.20"],
                                         cli_available=lambda settings: cli)
    return app


def _client(app: Any) -> httpx.AsyncClient:
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url=BASE, headers={"Origin": BASE})


def _value(page: str, name: str) -> str | None:
    match = re.search(rf'name="{name}"[^>]*?value="([^"]*)"', page)
    return html.unescape(match.group(1)) if match else None


def _checked(page: str, name: str, value: str) -> bool:
    match = re.search(rf'<input type="(?:checkbox|radio)" name="{name}" value="{re.escape(value)}"([^>]*)>', page)
    return bool(match) and "checked" in match.group(1)


# --------------------------------------------------------------------------- typed values kept


async def test_filter_error_keeps_the_typed_values(tmp_env: dict[str, str], db: Database, no_skip: None) -> None:
    ctx = _ctx(db)
    async with _client(_app(ctx, Recorder())) as ac:
        draft_default = wz.load_draft(ctx).profile.filters
        assert draft_default.automatic_only is True
        typed = {"price_min": "905.000", "price_max": "çok", "budget": "", "year_min": "2016", "year_max": "",
                 "km_max": "123456"}  # automatic_only unticked
        where, kind, text, page = await _post(ac, "filtre", typed)
        assert where == "/kurulum/filtre" and kind == "error" and "En yüksek fiyat" in text
        assert _value(page, "price_min") == "905.000" and _value(page, "price_max") == "çok"
        assert _value(page, "year_min") == "2016" and _value(page, "km_max") == "123456"
        assert _value(page, "budget") == ""
        assert not _checked(page, "automatic_only", "1")  # the user's untick stays
        # nothing was saved: a fresh visit shows the draft again
        fresh = (await ac.get("/kurulum/filtre")).text
        assert _value(fresh, "price_min") == str(draft_default.price_min) and _checked(fresh, "automatic_only", "1")
        assert wz.load_draft(ctx).profile.filters.price_min == draft_default.price_min


async def test_ai_error_keeps_choices_but_never_the_key(tmp_env: dict[str, str], db: Database, no_skip: None) -> None:
    ctx = _ctx(db)
    async with _client(_app(ctx, Recorder())) as ac:
        where, kind, text, page = await _post(ac, "yz", {"ai_provider": "openai", "ai_key": API_KEY,
                                                         "ai_model": "gpt-6.2-sol", "ai_daily_limit": "yirmi",
                                                         "ai_hourly_limit": "7"})
        assert where == "/kurulum/yz" and kind == "error" and "sayı" in text
        assert _checked(page, "ai_provider", "openai") and not _checked(page, "ai_provider", "none")
        assert _value(page, "ai_daily_limit") == "yirmi" and _value(page, "ai_hourly_limit") == "7"
        assert '<option value="gpt-6.2-sol" selected>' in page
        assert API_KEY not in page  # secrets are never echoed back


async def test_schedule_error_keeps_the_hours(tmp_env: dict[str, str], db: Database, no_skip: None) -> None:
    async with _client(_app(_ctx(db), Recorder())) as ac:
        _, kind, text, page = await _post(ac, "takvim", {"active_start": "06:30", "active_end": "23:15"})
        assert kind == "error" and "gün" in text
        assert _value(page, "active_start") == "06:30" and _value(page, "active_end") == "23:15"
        assert not _checked(page, "day", "mon")


async def test_echo_is_per_step(tmp_env: dict[str, str], db: Database, no_skip: None) -> None:
    async with _client(_app(_ctx(db), Recorder())) as ac:
        where, kind, _, _ = await _post(ac, "filtre", {"price_min": "x", "price_max": "y"})
        assert kind == "error"
        response = await ac.post("/kurulum/filtre", data={"csrf": re.search(
            r'name="csrf" value="([^"]+)"', (await ac.get("/kurulum/mod")).text).group(1),  # type: ignore[union-attr]
            "price_min": "x", "price_max": "y"})
        echo_id = re.search(r"[?&]v=([0-9a-f]+)", response.headers["location"]).group(1)  # type: ignore[union-attr]
        other = (await ac.get(f"/kurulum/takvim?v={echo_id}")).text  # another step ignores it
        assert _value(other, "active_start") == "08:00"


def test_form_echo_defaults_and_values() -> None:
    idle = wz.FormEcho()
    assert idle.text("a", None) == "" and idle.text("a", 5) == "5" and idle.checked("x", "1", True)
    echo = wz.FormEcho.of({"a": ["typed"], "x": []})
    assert echo.text("a", "draft") == "typed" and echo.text("b", "draft") == "draft"
    assert not echo.checked("x", "1", True) and not echo.checked("missing", "1", True)
    values = wz.echo_values({"csrf": "t", "ai_key": "k", "panel_password": "p", "telegram_token": "1:x", "a": "v"})
    assert values == {"a": ["v"]}


# --------------------------------------------------------------------------- claude CLI missing


async def test_wizard_disables_claude_cli_without_the_program(tmp_env: dict[str, str], db: Database,
                                                              no_skip: None) -> None:
    ctx = _ctx(db)
    async with _client(_app(ctx, Recorder(), cli=False)) as ac:
        page = (await ac.get("/kurulum/yz")).text
        assert CLI_RADIO_DISABLED.search(page)
        assert "claude programı (Claude Code) bulunamadı" in html.unescape(page)
        where, kind, text, _ = await _post(ac, "yz", {"ai_provider": "claude_cli", "ai_daily_limit": "20",
                                                      "ai_hourly_limit": "5"})
        assert where == "/kurulum/yz" and kind == "error" and "Docker" in text
    assert wz.load_draft(ctx).profile.ai.provider == "none"


async def test_wizard_offers_claude_cli_when_found(tmp_env: dict[str, str], db: Database, no_skip: None) -> None:
    ctx = _ctx(db)
    async with _client(_app(ctx, Recorder(), cli=True)) as ac:
        page = (await ac.get("/kurulum/yz")).text
        assert not CLI_RADIO_DISABLED.search(page) and 'value="claude_cli"' in page
        where, kind, _, _ = await _post(ac, "yz", {"ai_provider": "claude_cli", "ai_daily_limit": "20",
                                                   "ai_hourly_limit": "5"})
        assert where == "/kurulum/depolama"
    assert wz.load_draft(ctx).profile.ai.provider == "claude_cli"


async def test_ayarlar_disables_claude_cli_without_the_program(tmp_env: dict[str, str], db: Database,
                                                               monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(wz.ENV_SKIP, "1")
    monkeypatch.setattr(providers, "claude_cli_available", lambda settings=None: False)
    ctx = _ctx(db, P.Profile(ai=P.AiProfile(provider="none")))
    form = profile_page.form_context(ctx)
    assert form.cli_available is False
    async with _client(create_app(ctx, setup_gate=False)) as ac:
        page = (await ac.get("/ayarlar")).text
    assert re.search(r'<option value="claude_cli" disabled>[^<]*claude programı bulunamadı', page)
    assert "Claude aboneliği (claude programı) seçilemez" in html.unescape(page)
    none_profile = P.Profile(ai=P.AiProfile(provider="none"))
    cli_profile = P.Profile(ai=P.AiProfile(provider="claude_cli"))
    problem = profile_page.cli_choice_problem(cli_profile, none_profile, ctx.config.settings)
    assert problem is not None and "bulunamadı" in problem
    # a profile that already uses claude_cli keeps saving (the owner's server); other providers are free
    assert profile_page.cli_choice_problem(cli_profile, cli_profile, ctx.config.settings) is None
    assert profile_page.cli_choice_problem(none_profile, cli_profile, ctx.config.settings) is None


def test_check_key_and_availability_share_the_lookup(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    from kelepir.ai import claude_cli

    monkeypatch.setattr(claude_cli, "discover_binary", lambda settings, **kw: None)
    assert providers.claude_cli_available() is False
    monkeypatch.setattr(claude_cli, "discover_binary", lambda settings, **kw: tmp_path / "claude")
    assert providers.claude_cli_available() is True
