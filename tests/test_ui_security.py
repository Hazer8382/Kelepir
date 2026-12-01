"""Panel access guard (safety review findings 5 and 6) and Turkish error pages (robustness 14).

- bind address: a non-loopback address is refused unless ui.allow_remote + panel.token;
- Host names follow the real bind address (never '*' in local mode);
- client address: only this PC, unless remote mode, where every request needs the token;
- POST: same-origin (Sec-Fetch-Site / Origin) and a declared, capped size BEFORE any parsing;
- form parsing capped (50 fields, 512 KB per text field);
- errors are Turkish messages without raw exception text.
"""

from __future__ import annotations

import base64
import warnings
from pathlib import Path
from typing import Any

import pytest
from helpers_ui import make_config
from pydantic import BaseModel, Field, SecretStr

with warnings.catch_warnings():
    warnings.simplefilter("ignore", UserWarning)
    from fastapi.testclient import TestClient

from kelepir.ai.claude_cli import ClaudeAuthError
from kelepir.config.settings import ResolvedPaths, Secrets, Settings, UiSection
from kelepir.core.context import AppContext
from kelepir.core.errors import ConfigError, KelepirError, NotReadyError
from kelepir.core.models import ProcessResult, RawInput
from kelepir.core.timeutil import now
from kelepir.notify.actions import replace_config
from kelepir.ops.health import HealthItem, HealthReport, StatusSnapshot
from kelepir.ui.backend import PanelPage
from kelepir.ui.app import (
    PanelInputError,
    check_bind_host,
    clean_error_text,
    create_app,
    default_allowed_hosts,
    is_loopback_host,
    max_request_bytes,
    panel_token,
    upload_limits,
    user_error_text,
)

BASE = "http://127.0.0.1:8765"
LOCAL = ("127.0.0.1", 50000)
LAN = ("192.168.1.20", 50000)
SAME_ORIGIN = {"Origin": BASE}
TOKEN = "panel-token-0123456789-abcdef"


class _PanelSection(BaseModel):
    token: SecretStr | None = None


class PanelSecrets(Secrets):
    """Secrets with the ``panel`` section (CONTRACTS adds it to the real model; read duck-typed)."""

    panel: _PanelSection = Field(default_factory=_PanelSection)


class MiniBackend:
    """Just enough backend for the guard tests."""

    pipeline_ready = True

    def __init__(self, upload_root: Path) -> None:
        self.calls: list[tuple[Any, ...]] = []
        self.fail: BaseException | None = None
        self.process_error: BaseException | None = None
        self.upload_root = upload_root

    async def panel_page(self, flt: Any, **kwargs: Any) -> PanelPage:
        if self.fail is not None:
            raise self.fail
        return PanelPage()

    async def health(self) -> HealthReport:
        return HealthReport(ok=True, items=[HealthItem(name="Veritabanı", status="ok", critical=True)],
                            snapshot=StatusSnapshot(generated_at=now()))

    async def set_tracked(self, listing_id: int, tracked: bool) -> None:
        if self.fail is not None:
            raise self.fail
        self.calls.append(("track", listing_id, tracked))

    async def detail(self, listing_id: int) -> None:
        return None

    def upload_dir(self) -> Path:
        return self.upload_root

    async def process_input(self, raw: RawInput) -> ProcessResult:
        if self.process_error is not None:
            raise self.process_error
        return self.process_result

    process_result = ProcessResult()


def ctx_for(settings: Settings, paths: ResolvedPaths, *, remote: bool = False, token: str | None = None,
            host: str | None = None, allowed: list[str] | None = None) -> AppContext:
    update: dict[str, Any] = {"allow_remote": remote}
    if host is not None:
        update["host"] = host
    if allowed is not None:
        update["allowed_hosts"] = allowed
    custom = settings.model_copy(update={"ui": settings.ui.model_copy(update=update)})
    secrets = PanelSecrets.model_validate({"panel": {"token": token}}) if token is not None else Secrets()
    return AppContext(config=make_config(custom, paths, secrets=secrets), db=None, http=None)  # type: ignore[arg-type]


@pytest.fixture
def backend(tmp_path: Path) -> MiniBackend:
    return MiniBackend(tmp_path / "uploads")


def _client(app: Any, *, client: tuple[str, int] = LOCAL, headers: dict[str, str] | None = None,
            raise_errors: bool = True) -> TestClient:
    return TestClient(app, base_url=BASE, client=client, headers=headers, raise_server_exceptions=raise_errors)


def _basic(password: str, user: str = "") -> dict[str, str]:
    return {"Authorization": "Basic " + base64.b64encode(f"{user}:{password}".encode()).decode()}


async def _asgi(app: Any, *, method: str = "POST", path: str = "/ilan/1/not", headers: dict[str, str] | None = None,
                client: tuple[str, int] = LOCAL, scope_type: str = "http") -> tuple[int | None, dict[str, str], bytes]:
    """Call the app with a raw ASGI scope; the guard must answer without reading the body."""
    raw_headers = [(b"host", b"127.0.0.1:8765")] + [(k.lower().encode(), v.encode()) for k, v in (headers or {}).items()]
    scope = {"type": scope_type, "asgi": {"version": "3.0"}, "http_version": "1.1", "method": method, "scheme": "http",
             "path": path, "raw_path": path.encode(), "query_string": b"", "root_path": "", "headers": raw_headers,
             "client": client, "server": ("127.0.0.1", 8765)}

    async def receive() -> dict[str, Any]:
        raise AssertionError("the body was read before the guard decided")

    messages: list[dict[str, Any]] = []

    async def send(message: dict[str, Any]) -> None:
        messages.append(message)

    await app(scope, receive, send)
    start = next((m for m in messages if m["type"] == "http.response.start"), None)
    if start is None:
        return None, {"_type": messages[0]["type"] if messages else ""}, b""
    body = b"".join(m.get("body", b"") for m in messages if m["type"] == "http.response.body")
    return start["status"], {k.decode(): v.decode() for k, v in start["headers"]}, body


# --------------------------------------------------------------------------- bind address / hosts


def test_loopback_detection() -> None:
    for host in ("127.0.0.1", "127.8.0.1", "::1", "[::1]", "::ffff:127.0.0.1", "localhost", "LOCALHOST"):
        assert is_loopback_host(host), host
    for host in ("0.0.0.0", "::", "", None, "192.168.1.5", "10.0.0.1", "testclient", "evil.example", "172.17.0.1"):
        assert not is_loopback_host(host), host


def test_non_loopback_bind_is_refused_in_local_mode(settings: Settings, paths: ResolvedPaths,
                                                    backend: MiniBackend) -> None:
    ctx = ctx_for(settings, paths)
    for host in ("127.0.0.1", "localhost", "::1"):
        check_bind_host(host, ctx)
    for host in ("0.0.0.0", "192.168.1.10", "::", ""):
        with pytest.raises(KelepirError) as err:
            check_bind_host(host, ctx)
        assert "127.0.0.1" in str(err.value) and "ui.allow_remote" in str(err.value) and "panel.token" in str(err.value)
    with pytest.raises(KelepirError):
        create_app(ctx, backend=backend, bind_host="0.0.0.0")
    with pytest.raises(KelepirError):  # ui.host itself is checked when the caller passes no bind address
        create_app(ctx_for(settings, paths, host="0.0.0.0"), backend=backend)


def test_remote_bind_needs_allow_remote_and_a_long_token(settings: Settings, paths: ResolvedPaths,
                                                         backend: MiniBackend) -> None:
    with pytest.raises(KelepirError) as err:
        check_bind_host("0.0.0.0", ctx_for(settings, paths, remote=True))
    assert "panel.token" in str(err.value)
    short = ctx_for(settings, paths, remote=True, token="kisa-token")
    assert panel_token(short.config.secrets) is None
    with pytest.raises(KelepirError):
        check_bind_host("0.0.0.0", short)
    ok = ctx_for(settings, paths, remote=True, token=TOKEN)
    assert panel_token(ok.config.secrets) == TOKEN
    check_bind_host("0.0.0.0", ok)
    assert create_app(ok, backend=backend, bind_host="0.0.0.0") is not None
    with pytest.raises(KelepirError):  # a token alone does not open the panel
        check_bind_host("0.0.0.0", ctx_for(settings, paths, token=TOKEN))


def test_allowed_hosts_follow_the_real_bind_address(settings: Settings, paths: ResolvedPaths) -> None:
    local = ctx_for(settings, paths)
    assert "*" not in default_allowed_hosts(local, bind_host="0.0.0.0")
    assert set(default_allowed_hosts(local)) == {"127.0.0.1", "localhost", "::1", "[::1]"}
    remote = ctx_for(settings, paths, remote=True, token=TOKEN)
    assert "192.168.1.5" in default_allowed_hosts(remote, bind_host="192.168.1.5")
    assert default_allowed_hosts(remote, bind_host="0.0.0.0") == ["*"]  # token enforced on every request
    named = ctx_for(settings, paths, remote=True, token=TOKEN, allowed=["Kelepir-PC"])
    hosts = default_allowed_hosts(named, bind_host="0.0.0.0")
    assert "kelepir-pc" in hosts and "*" not in hosts


def test_ui_section_validation() -> None:
    assert UiSection().host == "127.0.0.1" and UiSection().allow_remote is False
    with pytest.raises(ValueError):
        UiSection(host="http://127.0.0.1:8765")
    with pytest.raises(ValueError):
        UiSection(allowed_hosts=["*"])
    with pytest.raises(ValueError):
        UiSection(port=70000)
    assert UiSection(allowed_hosts=[" PC.local "]).allowed_hosts == ["pc.local"]


# --------------------------------------------------------------------------- client address / token


def test_other_computers_are_refused_in_local_mode(settings: Settings, paths: ResolvedPaths,
                                                   backend: MiniBackend) -> None:
    app = create_app(ctx_for(settings, paths), backend=backend)
    with _client(app, client=LAN) as lan:
        response = lan.get("/", headers={"Host": "127.0.0.1:8765"})  # a forged Host header does not help
        assert response.status_code == 403 and "yalnız bu bilgisayardan" in response.text
        assert lan.get("/saglik").status_code == 403
    with _client(app, client=("::ffff:127.0.0.1", 5000)) as mapped:
        assert mapped.get("/").status_code == 200
    with _client(create_app(ctx_for(settings, paths, remote=True), backend=backend), client=LAN) as lan:
        response = lan.get("/")
        assert response.status_code == 403 and "panel.token" in response.text


def test_remote_mode_requires_a_session_on_every_request(settings: Settings, paths: ResolvedPaths,
                                                         backend: MiniBackend) -> None:
    app = create_app(ctx_for(settings, paths, remote=True, token=TOKEN), backend=backend, bind_host="0.0.0.0")
    with _client(app, client=LAN) as lan:
        denied = lan.get("/", follow_redirects=False)
        assert denied.status_code == 303 and denied.headers["location"] == "/giris"
        assert "www-authenticate" not in denied.headers  # no browser password popup: the login page asks
        deep = lan.get("/ilan/5?sayfa=2", follow_redirects=False)
        assert deep.headers["location"] == "/giris?sonra=%2Filan%2F5%3Fsayfa%3D2"
        login = lan.get("/giris")
        assert login.status_code == 200 and "Panel parolası" in login.text and 'lang="tr"' in login.text
        assert 'href="/ayarlar"' not in login.text  # no navigation before the login
        assert lan.get("/static/style.css").status_code == 200  # the login page needs its stylesheet
        assert lan.get("/", headers=_basic(TOKEN)).status_code == 200  # scripts may send the token
        assert lan.get("/", headers=_basic(TOKEN, user="kelepir")).status_code == 200
        assert lan.get("/", headers={"Authorization": f"Bearer {TOKEN}"}).status_code == 200
        assert lan.get("/", headers=_basic("yanlis-token-0123456789"), follow_redirects=False).status_code == 303
        assert lan.get("/", headers={"Authorization": "Basic !!!"}, follow_redirects=False).status_code == 303
        assert lan.get("/saglik").status_code == 401
        refused = lan.post("/ilan/1/takip", data={"takip": "1"}, headers=SAME_ORIGIN)
        assert refused.status_code == 401 and "Oturum açmanız gerekiyor" in refused.text
    assert backend.calls == []
    with _client(app, client=LOCAL) as local:
        assert local.get("/", follow_redirects=False).status_code == 303  # remote mode: this PC logs in too
        assert local.get("/saglik").status_code == 200  # container healthcheck stays possible


def test_login_sets_a_strict_http_only_session_cookie_and_logout_ends_it(settings: Settings, paths: ResolvedPaths,
                                                                         backend: MiniBackend) -> None:
    from kelepir.ui import auth

    ctx = ctx_for(settings, paths, remote=True, token=TOKEN)
    app = create_app(ctx, backend=backend, bind_host="0.0.0.0")
    with _client(app, client=LAN, headers=SAME_ORIGIN) as lan:
        wrong = lan.post("/giris", data={"parola": "yanlis-parola-0123456789", "sonra": "/ayarlar"})
        assert wrong.status_code == 401 and "Parola yanlış" in wrong.text and "set-cookie" not in wrong.headers
        ok = lan.post("/giris", data={"parola": TOKEN, "sonra": "/ayarlar"}, follow_redirects=False)
        assert ok.status_code == 303 and ok.headers["location"] == "/ayarlar"
        cookie = ok.headers["set-cookie"]
        assert cookie.startswith(f"{auth.COOKIE_NAME}=") and "HttpOnly" in cookie and "SameSite=Strict" in cookie
        assert "Path=/" in cookie and f"Max-Age={30 * 86400}" in cookie and "Secure" not in cookie  # plain http
        assert TOKEN not in cookie  # only a signature of the token sits in the browser
        page = lan.get("/")
        assert page.status_code == 200 and 'action="/cikis"' in page.text and "Çıkış" in page.text
        assert lan.get("/giris", follow_redirects=False).headers["location"] == "/"  # already signed in
        logout = lan.post("/cikis", data={"csrf": app.state.csrf_token}, follow_redirects=False)
        assert logout.status_code == 303 and logout.headers["location"] == "/giris"
        assert f"{auth.COOKIE_NAME}=;" in logout.headers["set-cookie"] and "Max-Age=0" in logout.headers["set-cookie"]
        assert lan.get("/", follow_redirects=False).status_code == 303
        evil = lan.post("/giris", data={"parola": TOKEN, "sonra": "https://evil.example/"}, follow_redirects=False)
        assert evil.headers["location"] == "/"  # no open redirect after the login
        assert lan.get("/").status_code == 200
        replace_config(ctx, secrets=PanelSecrets.model_validate({"panel": {"token": TOKEN + "-yeni"}}))
        assert lan.get("/", follow_redirects=False).status_code == 303  # a new token ends every session


def test_login_is_rate_limited_per_address(settings: Settings, paths: ResolvedPaths, backend: MiniBackend) -> None:
    from kelepir.ui.auth import MAX_FAILURES

    app = create_app(ctx_for(settings, paths, remote=True, token=TOKEN), backend=backend, bind_host="0.0.0.0")
    with _client(app, client=LAN, headers=SAME_ORIGIN) as lan:
        for _ in range(MAX_FAILURES):
            assert lan.post("/giris", data={"parola": "yanlis-parola-0123456789"}).status_code == 401
        blocked = lan.post("/giris", data={"parola": TOKEN}, follow_redirects=False)
        assert blocked.status_code == 429 and "10 dakika" in blocked.text and "set-cookie" not in blocked.headers
    with _client(app, client=LOCAL, headers=SAME_ORIGIN) as local:  # another address is not blocked
        assert local.post("/giris", data={"parola": TOKEN}, follow_redirects=False).status_code == 303


def test_login_page_is_not_offered_in_local_mode(settings: Settings, paths: ResolvedPaths,
                                                 backend: MiniBackend) -> None:
    app = create_app(ctx_for(settings, paths), backend=backend)
    with _client(app, headers=SAME_ORIGIN) as client:
        assert client.get("/giris", follow_redirects=False).headers["location"] == "/"
        assert client.post("/giris", data={"parola": TOKEN}, follow_redirects=False).headers["location"] == "/"
        page = client.get("/")
        assert page.status_code == 200 and 'action="/cikis"' not in page.text


def test_websocket_connections_are_closed(settings: Settings, paths: ResolvedPaths, backend: MiniBackend) -> None:
    import asyncio

    app = create_app(ctx_for(settings, paths), backend=backend)
    status, headers, _ = asyncio.run(_asgi(app, method="GET", path="/", scope_type="websocket"))
    assert status is None and headers["_type"] == "websocket.close"


# --------------------------------------------------------------------------- POST origin and size


@pytest.mark.parametrize(
    ("headers", "allowed"),
    [
        ({}, False),
        ({"Sec-Fetch-Site": "cross-site"}, False),
        ({"Sec-Fetch-Site": "same-site"}, False),  # e.g. another local server on another port
        ({"Origin": "http://evil.example"}, False),
        ({"Origin": "http://127.0.0.1:9999"}, False),
        ({"Origin": "null"}, False),
        ({"Sec-Fetch-Site": "cross-site", "Origin": BASE}, False),
        ({"Sec-Fetch-Site": "same-origin"}, True),
        ({"Sec-Fetch-Site": "none"}, True),
        ({"Origin": BASE}, True),
        ({"Origin": "HTTP://127.0.0.1:8765"}, True),
    ],
)
def test_post_must_come_from_the_panel(settings: Settings, paths: ResolvedPaths, backend: MiniBackend,
                                       headers: dict[str, str], allowed: bool) -> None:
    app = create_app(ctx_for(settings, paths), backend=backend)
    with _client(app) as client:
        response = client.post("/ilan/1/takip", data={"takip": "1", "csrf": app.state.csrf_token}, headers=headers,
                               follow_redirects=False)
    if allowed:
        assert response.status_code == 303 and backend.calls == [("track", 1, True)]
    else:
        assert response.status_code == 403 and "panel sayfasından gelmedi" in response.text
        assert backend.calls == []


async def test_request_size_is_checked_before_reading_the_body(settings: Settings, paths: ResolvedPaths,
                                                                backend: MiniBackend) -> None:
    ctx = ctx_for(settings, paths)
    app = create_app(ctx, backend=backend)
    per_file, count = upload_limits(ctx)
    assert (per_file, count) == (40 * 1024 * 1024, 30)
    assert max_request_bytes(ctx, "/analiz") == 30 * 40 * 1024 * 1024 + 1024 * 1024
    assert max_request_bytes(ctx, "/ilan/1/not") == 1024 * 1024
    status, headers, body = await _asgi(app, headers={**SAME_ORIGIN, "Content-Length": str(2 * 1024 * 1024)})
    assert status == 413 and "çok büyük" in body.decode()
    assert headers["content-security-policy"].startswith("default-src")
    big_upload = str(max_request_bytes(ctx, "/analiz") + 1)
    status, _, _ = await _asgi(app, path="/analiz", headers={**SAME_ORIGIN, "Content-Length": big_upload})
    assert status == 413
    status, _, body = await _asgi(app, headers={**SAME_ORIGIN, "Transfer-Encoding": "chunked"})
    assert status == 411 and "boyutu bildirilmedi" in body.decode()
    status, _, _ = await _asgi(app, headers=dict(SAME_ORIGIN))  # no Content-Length at all
    assert status == 411
    status, _, _ = await _asgi(app, headers={**SAME_ORIGIN, "Content-Length": "abc"})
    assert status == 400
    status, _, _ = await _asgi(app, headers={"Content-Length": "10"})  # cross-site: refused first
    assert status == 403


def test_upload_limits_come_from_settings(settings: Settings, paths: ResolvedPaths, backend: MiniBackend) -> None:
    small = settings.model_copy(update={"ui": settings.ui.model_copy(update={"max_upload_mb": 1, "max_upload_files": 2})})
    ctx = AppContext(config=make_config(small, paths), db=None, http=None)  # type: ignore[arg-type]
    assert max_request_bytes(ctx, "/analiz") == 3 * 1024 * 1024
    app = create_app(ctx, backend=backend)
    with _client(app, headers=SAME_ORIGIN) as client:
        files = [("dosyalar", (f"{i}.png", b"\x89PNG", "image/png")) for i in range(3)]
        response = client.post("/analiz", data={"csrf": app.state.csrf_token}, files=files, follow_redirects=False)
        assert response.status_code == 303
        page = client.get(response.headers["location"]).text
        assert "En fazla 2 dosya yüklenebilir." in page
        big = [("dosyalar", ("b.png", b"\x89PNG" + b"0" * (1024 * 1024 + 10), "image/png"))]
        response = client.post("/analiz", data={"csrf": app.state.csrf_token}, files=big, follow_redirects=False)
        assert "1 MB sınırını aşıyor" in client.get(response.headers["location"]).text


def test_form_parsing_is_capped(settings: Settings, paths: ResolvedPaths, backend: MiniBackend) -> None:
    app = create_app(ctx_for(settings, paths), backend=backend)
    with _client(app, headers=SAME_ORIGIN) as client:
        many = {f"alan{i}": "x" for i in range(60)} | {"csrf": app.state.csrf_token}
        response = client.post("/ilan/1/takip", data=many, follow_redirects=False)
        assert response.status_code == 400 and "Form çok büyük" in response.text
        assert "Too many fields" not in response.text
        long_field = {"csrf": app.state.csrf_token, "not": "x" * (600 * 1024)}
        response = client.post("/ilan/1/takip", data=long_field, follow_redirects=False)
        assert response.status_code == 400 and "512 KB" in response.text
    assert backend.calls == []


# --------------------------------------------------------------------------- Turkish errors


def test_user_error_text_never_shows_raw_exceptions() -> None:
    assert user_error_text(PanelInputError("hepsi: bilinmeyen ön ayar")) == "hepsi: bilinmeyen ön ayar"
    assert user_error_text(NotReadyError("İşlem hattı hazır değil.")) == "İşlem hattı hazır değil."
    assert "Claude oturumu" in user_error_text(ClaudeAuthError())
    assert "log" in user_error_text(ConfigError("config file not found: C:/x/settings.yaml"))
    assert "zaman aşımı" in user_error_text(TimeoutError())
    os_text = user_error_text(FileExistsError("[WinError 183] Cannot create a file when that file already exists"))
    assert "Dosya işlemi başarısız" in os_text and "WinError" not in os_text
    assert user_error_text(ValueError("'yanlis' is not a valid OutcomeKind")).startswith("Geçersiz değer")
    assert "Beklenmeyen" in user_error_text(RuntimeError("boom secret"))
    assert "boom" not in user_error_text(RuntimeError("boom secret"))


def test_clean_error_text_drops_raw_exception_fragments() -> None:
    raw = "İlan işlenemedi (FileExistsError: [WinError 183] dosya var: 'C:\\x (1)\\y')"
    assert clean_error_text(raw) == "İlan işlenemedi (ayrıntılar log dosyasında)"
    assert clean_error_text("Kayıt (OSError) ve (ValueError: x) hatası") == (
        "Kayıt ve hatası (ayrıntılar log dosyasında)")
    assert clean_error_text("Link açılamadı (sahibinden linkleri açılmaz)") == "Link açılamadı (sahibinden linkleri açılmaz)"
    assert clean_error_text(None) == ""


def test_unexpected_page_error_is_a_turkish_page(settings: Settings, paths: ResolvedPaths,
                                                 backend: MiniBackend) -> None:
    backend.fail = RuntimeError("iç ayrıntı: C:\\gizli\\yol")
    app = create_app(ctx_for(settings, paths), backend=backend)
    with _client(app, raise_errors=False) as client:
        response = client.get("/")
    assert response.status_code == 500
    assert "Beklenmeyen bir hata oluştu" in response.text and 'lang="tr"' in response.text
    assert "RuntimeError" not in response.text and "gizli" not in response.text


def test_failed_action_and_analysis_show_turkish_messages(settings: Settings, paths: ResolvedPaths,
                                                          backend: MiniBackend) -> None:
    import re
    import time

    app = create_app(ctx_for(settings, paths), backend=backend)
    flash_re = re.compile(r'<div class="flash flash-(\w+)" role="status">(.*?)</div>', re.S)
    with _client(app, headers=SAME_ORIGIN) as client:
        backend.fail = PermissionError("[WinError 32] The process cannot access the file")
        response = client.post("/ilan/1/takip", data={"takip": "1", "csrf": app.state.csrf_token},
                               follow_redirects=False)
        page = client.get(response.headers["location"]).text
        kind, text = flash_re.search(page).groups()  # type: ignore[union-attr]
        assert kind == "error" and "Dosya işlemi başarısız" in text and "WinError" not in text
        backend.fail = None
        backend.process_error = FileExistsError("[WinError 183] dosya zaten var: C:\\Users\\x")
        response = client.post("/analiz", data={"csrf": app.state.csrf_token, "metin": "ilan"},
                               follow_redirects=False)
        for _ in range(100):
            html = client.get(response.headers["location"]).text
            if "Analiz ediliyor" not in html:
                break
            time.sleep(0.02)
        assert "Analiz tamamlanamadı: Dosya işlemi başarısız" in html
        assert "WinError" not in html and "FileExistsError" not in html


def test_pipeline_error_lines_are_cleaned_on_the_result_page(settings: Settings, paths: ResolvedPaths,
                                                             backend: MiniBackend) -> None:
    import time

    backend.process_result = ProcessResult(errors=["İlan işlenemedi (FileExistsError: [WinError 183] C:\\x)"])
    app = create_app(ctx_for(settings, paths), backend=backend)
    with _client(app, headers=SAME_ORIGIN) as client:
        response = client.post("/analiz", data={"csrf": app.state.csrf_token, "metin": "ilan"}, follow_redirects=False)
        for _ in range(100):
            html = client.get(response.headers["location"]).text
            if "Analiz ediliyor" not in html:
                break
            time.sleep(0.02)
    assert "İlan işlenemedi (ayrıntılar log dosyasında)" in html and "WinError" not in html


def test_bad_addresses_give_turkish_pages(settings: Settings, paths: ResolvedPaths, backend: MiniBackend) -> None:
    app = create_app(ctx_for(settings, paths), backend=backend)
    with _client(app) as client:
        for url in ("/ilan/abc", "/elenenler?gun=xyz"):
            response = client.get(url)
            assert response.status_code == 422 and "hatalı" in response.text and "detail" not in response.text
        assert "Sayfa bulunamadı." in client.get("/yok").text
