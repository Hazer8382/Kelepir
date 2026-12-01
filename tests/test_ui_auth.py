"""Remote-access login helpers (kelepir.ui.auth): signed session cookie, expiry, token rules,
safe redirect target, failed-login limiter; plus the ui/panel settings behind them."""

from __future__ import annotations

import pytest

from kelepir.config.settings import PanelSecrets, Secrets, UiSection
from kelepir.ui import auth

TOKEN = "panel-token-0123456789-abcdef"


def test_session_value_is_signed_expires_and_never_contains_the_token() -> None:
    value, max_age = auth.make_session(TOKEN, now_ts=1_000_000.0, days=30)
    assert max_age == 30 * 86400 and TOKEN not in value
    assert auth.session_valid(value, TOKEN, now_ts=1_000_000.0 + 10)
    assert not auth.session_valid(value, TOKEN, now_ts=1_000_000.0 + max_age + 1)  # expired
    assert not auth.session_valid(value, TOKEN + "x", now_ts=1_000_100.0)  # another token
    expires, _, signature = value.partition(".")
    forged = f"{int(expires) + 86400}.{signature}"  # a longer life needs a new signature
    assert not auth.session_valid(forged, TOKEN, now_ts=1_000_100.0)
    for broken in ("", "abc", "123.", f"{expires}.{'0' * 64}", f"x{value}", None):
        assert not auth.session_valid(broken, TOKEN, now_ts=1_000_100.0)
    assert not auth.session_valid(value, "", now_ts=1_000_100.0)


def test_cookie_headers_and_parsing() -> None:
    header = auth.cookie_header("1.abc", max_age=60, secure=False)
    assert header == "kelepir_oturum=1.abc; Max-Age=60; Path=/; HttpOnly; SameSite=Strict"
    assert auth.cookie_header("1.abc", max_age=60, secure=True).endswith("; Secure")
    assert "Max-Age=0" in auth.clear_cookie_header(secure=False)
    assert auth.read_cookie({"cookie": "a=1; kelepir_oturum=99.ff; b=2"}) == "99.ff"
    assert auth.read_cookie({"cookie": 'kelepir_oturum="99.ff"'}) == "99.ff"
    assert auth.read_cookie({"cookie": "kelepir_oturumx=1"}) is None and auth.read_cookie({}) is None


def test_token_rules_and_comparison() -> None:
    assert auth.token_problem("kisa") is not None and "16" in (auth.token_problem("kisa") or "")
    assert auth.token_problem("a" * 129) is not None
    assert auth.token_problem("bosluklu parola 0123456789") is not None
    assert auth.token_problem(TOKEN) is None
    assert auth.token_matches(f"  {TOKEN} ", TOKEN) and not auth.token_matches("yanlis", TOKEN)
    assert not auth.token_matches("", TOKEN) and not auth.token_matches(None, TOKEN)
    assert auth.configured_token(Secrets.model_validate({"panel": {"token": TOKEN}})) == TOKEN
    assert auth.configured_token(Secrets.model_validate({"panel": {"token": "kisa"}})) is None
    assert auth.configured_token(Secrets()) is None and auth.configured_token(object()) is None


def test_safe_next_only_allows_local_panel_paths() -> None:
    assert auth.safe_next("/ilan/5?sayfa=2") == "/ilan/5?sayfa=2"
    for bad in (None, "", "https://evil.example/", "//evil.example", "/\\evil", "ilan/5", "/giris?sonra=/x",
                "/cikis", "/a\r\nSet-Cookie: x=1"):
        assert auth.safe_next(bad) == "/", bad


def test_login_limiter_window() -> None:
    clock = [0.0]
    limiter = auth.LoginLimiter(max_failures=3, window_s=60, clock=lambda: clock[0])
    for _ in range(3):
        assert not limiter.blocked("1.2.3.4")
        limiter.failed("1.2.3.4")
    assert limiter.blocked("1.2.3.4") and not limiter.blocked("5.6.7.8")
    clock[0] = 61.0
    assert not limiter.blocked("1.2.3.4")  # the window passed
    limiter.failed("1.2.3.4")
    limiter.succeeded("1.2.3.4")
    assert not limiter.blocked("1.2.3.4")


def test_ui_and_panel_secret_settings() -> None:
    assert UiSection().session_days == 30
    with pytest.raises(ValueError):
        UiSection(session_days=0)
    assert PanelSecrets.MIN_LENGTH == auth.MIN_TOKEN_LEN == 16
    assert PanelSecrets.model_validate({"token": TOKEN}).usable
    short = PanelSecrets.model_validate({"token": "kisa"})  # kept (the file still loads) but not usable
    assert short.token is not None and not short.usable
    assert not PanelSecrets.model_validate({"token": ""}).usable and PanelSecrets().token is None
    assert "panel" in Secrets.model_fields
