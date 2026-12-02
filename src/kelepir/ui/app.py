"""Local web panel (spec 0.5). Owner: G (interface).

FastAPI + Jinja2, minimal CSS, no JS framework (HTMX optional), bound to 127.0.0.1:8765. Pages:
Panel (latest verdicts grouped ⭐/✅ Alınabilir · 📞 Aranacaklar · ⏳ İnceleniyor · ❌ Alınmaz with
group chips, the user's own mark 'Benim kararım' deciding the group when set, the '🤖 AI
incelemesi' state and the 'Değerlendirilemeyenler' box; decisions.md U15-U21) · İlan detayı
(report, facts with provenance, images, 🤝 Teklif, buttons Benim kararım / Takip / Geç + reason /
Sonuç / Yeniden analiz / Not ekle / Ek rapor-belge ekle) · Yeni analiz (one link + optional
screenshots/PDF/text; corporate links fetched, sahibinden/arabam links -> a Gözcü request (U29) with
the documents joined to the same listing; documents alone as before) · Değerlendirilemeyenler (inputs that
could not be evaluated: link, pictures, retry / dismiss) · Aranacaklar · Takip · Durum (sources,
inputs, Gözcü, queue, quota, last errors, Claude credential expiry) · Ayarlar (presets, sources
on/off, e-posta/IMAP, Telegram token/chat_id with 'chat_id bul' and test) · Elenenler (hidden
verdicts with their hard-rule reason, F1-F4 rejects; last 7 days). The distance to the base city is never
shown. All user-facing text in Turkish; actions go through ``ctx.pipeline``.

Everything works offline: plain HTML forms, one stylesheet, no external assets, a responsive
layout for phones (360-430 px: list tables become cards) and wide screens (fluid font size, wider
containers on 1920x1080 and 2560x1440). Safety for a local panel
(:class:`PanelGuard`, a pure ASGI middleware that runs before routing and before any request
body is read):

- only known Host headers are accepted (DNS rebinding);
- only this PC may connect (loopback client address) unless ``ui.allow_remote`` is true AND
  ``panel.token`` is set in data/secrets.yaml; then every request needs a session: the Turkish
  login page (``/giris``) takes the token once and sets an HttpOnly, SameSite=Strict cookie
  (:mod:`kelepir.ui.auth`; ``/cikis`` logs out); scripts may send the token as Bearer or HTTP
  Basic password instead. :func:`check_bind_host` refuses to serve on another address otherwise;
- a POST must come from the panel's own pages (``Sec-Fetch-Site`` same-origin/none, or an
  ``Origin`` equal to the panel address), must declare its size, and the size is capped
  (uploads: files x per-file limit + 1 MB; other forms 1 MB); form parsing is capped too
  (50 fields, 512 KB per text field);
- every POST carries a per-process CSRF token; responses get CSP (no scripts) and no-frame headers.

Data and actions come from a backend object (default :class:`kelepir.ui.backend.PanelBackend`),
injectable for tests. Analyses started from the panel run as background tasks; the result page
refreshes itself until they finish. Errors are shown as Turkish messages; details go to the log.
"""

from __future__ import annotations

import asyncio
import base64
import binascii
import html
import ipaddress
import logging
import re
import secrets
from collections import OrderedDict
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass
from datetime import datetime
from http import HTTPStatus
from pathlib import Path
from typing import Any
from urllib.parse import parse_qsl, quote, unquote, urlencode, urlsplit

from fastapi import FastAPI, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from jinja2 import Environment, FileSystemLoader
from starlette.datastructures import FormData, Headers, MutableHeaders, UploadFile
from starlette.exceptions import HTTPException as StarletteHTTPException
from starlette.formparsers import MultiPartException
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from kelepir.core.context import AppContext
from kelepir.core.enums import CallStatus, Category, Channel, FilterStep, OutcomeKind, PartStatus
from kelepir.core.errors import ConfigError, KelepirError, NotReadyError
from kelepir.core.models import ProcessResult, RawInput
from kelepir.core.timeutil import now, to_tr
from kelepir.ingest.links import extract_links, parse_link
from kelepir.notify.actions import GEC_REASONS, OUTCOME_LABELS
from kelepir.notify.files import UPLOAD_SUFFIXES, safe_filename
from kelepir.notify.istek import request_link
from kelepir.notify import verdicts as vv
from kelepir.notify.queries import (
    CORPORATE_ORIGINS,
    OLUR_LABELS_TR,
    ORIGIN_LABELS_TR,
    RECENT_DAYS,
    SORT_LABELS_TR,
    VERDICT_GROUPS,
    VIEW_LABELS_TR,
    ListFilter,
)
from kelepir.notify.templates import (
    CATEGORY_NAMES_TR,
    FILTER_STEP_LABELS_TR,
    SOURCE_LABELS_TR,
    describe_fact,
    format_km,
    format_money_text,
    format_tl,
    listing_source_label,
    r_phrase,
)
from kelepir.ops.health import STATUS_LABELS_TR
from kelepir.ui import api_gozcu, auth
from kelepir.ui.auth import configured_token
from kelepir.ui.backend import IMAP_HINTS, PanelBackend
from kelepir.ui import profile_page, wizard_routes

log = logging.getLogger(__name__)

TEMPLATES_DIR = Path(__file__).with_name("templates")
STATIC_DIR = Path(__file__).with_name("static")

# Defaults; settings.ui.max_upload_mb / max_upload_files win.
MAX_UPLOAD_BYTES = 40 * 1024 * 1024
MAX_UPLOAD_FILES = 30
MAX_FORM_FIELDS = 50
MAX_FIELD_BYTES = 512 * 1024
MAX_FORM_BODY = 1024 * 1024  # every POST that is not an upload (small forms)
UPLOAD_PATHS = frozenset({"/analiz"})
UPLOAD_PATH_RE = re.compile(r"^/ilan/\d{1,12}/ek-rapor$")  # 'Ek rapor / belge ekle' on a listing
MIN_PANEL_TOKEN_LEN = auth.MIN_TOKEN_LEN
HEALTH_PATH = "/saglik"
SAFE_METHODS = frozenset({"GET", "HEAD", "OPTIONS"})
LOOPBACK_NAMES = ("127.0.0.1", "localhost", "::1", "[::1]")
WILDCARD_HOSTS = frozenset({"", "0.0.0.0", "::", "[::]"})
MAX_TASKS = 30
MAX_FLASHES = 200
MAX_CHAT_LOOKUPS = 20
CHAT_LOOKUP_TTL_S = 900
INLINE_SUFFIXES = frozenset({".png", ".jpg", ".jpeg", ".webp", ".gif", ".bmp", ".pdf"})
# No scripts at all: pages are plain forms; meta refresh is not a script.
CONTENT_SECURITY_POLICY = (
    "default-src 'self'; script-src 'none'; object-src 'none'; base-uri 'none'; "
    "form-action 'self'; frame-ancestors 'none'; img-src 'self' data:; style-src 'self'"
)
# 'same-origin' (not 'no-referrer'): browsers then send the real Origin on the panel's own form
# POSTs (with 'no-referrer' they send 'Origin: null'); nothing is sent to other sites.
REFERRER_POLICY = "same-origin"

NAV: tuple[tuple[str, str, str], ...] = (
    ("panel", "/", "Panel"),
    ("analiz", "/analiz", "Yeni analiz"),
    ("aranacaklar", "/aranacaklar", "Aranacaklar"),
    ("inceleme", "/inceleme", "🔍 İnceleme"),
    ("takip", "/takip", "⭐ Takip"),
    ("elenenler", "/elenenler", "Elenenler"),
    ("durum", "/durum", "Durum"),
    ("ayarlar", "/ayarlar", "⚙️ Ayarlar"),
)

_GENERIC_ERRORS_TR = {
    400: "İstek hatalı.",
    404: "Sayfa bulunamadı.",
    405: "Bu işlem bu adreste desteklenmiyor.",
    403: "Bu işleme izin verilmedi.",
    422: "Adres veya form bilgileri eksik ya da hatalı.",
    500: "Beklenmeyen bir hata oluştu; ayrıntılar log dosyasında.",
}

CATEGORY_CSS = {
    Category.ALINIR: "alinir",
    Category.ARA: "ara",
    Category.RISKLI_UCUZ: "riskli",
    Category.ALINMAZ: "alinmaz",
    Category.DOLANDIRICILIK: "dolandiricilik",
}
CATEGORY_ORDER = (Category.ALINIR, Category.ARA, Category.RISKLI_UCUZ, Category.ALINMAZ, Category.DOLANDIRICILIK)
PANEL_OUTCOMES = (OutcomeKind.SATILMIS, OutcomeKind.CEVAP_YOK, OutcomeKind.FIYAT_INER,
                  OutcomeKind.EKSPERTIZ_GONDERECEK, OutcomeKind.ALDIM)


class PanelInputError(ValueError):
    """A Turkish message about the user's input, shown as it is (other errors get generic texts)."""


_RAW_EXCEPTION_START = re.compile(r"\(\s*[A-Za-z_][\w.]*(?:Error|Exception)\b\s*[:)]")


def clean_error_text(text: Any) -> str:
    """Drop raw '(SomeError: …)' fragments from a message line (panel safety net; details are logged)."""
    message = "" if text is None else str(text)
    removed = False
    while (match := _RAW_EXCEPTION_START.search(message)) is not None:
        start, depth, end = match.start(), 0, len(message)
        for index in range(start, len(message)):
            if message[index] == "(":
                depth += 1
            elif message[index] == ")":
                depth -= 1
                if depth == 0:
                    end = index + 1
                    break
        message = f"{message[:start].rstrip()} {message[end:].lstrip()}".strip()
        removed = True
    return f"{message} (ayrıntılar log dosyasında)" if removed else message


def user_error_text(exc: BaseException) -> str:
    """Turkish message for an error shown in the panel; raw exception text stays in the log."""
    if isinstance(exc, PanelInputError | NotReadyError):
        return str(exc) or "İşlem şu an yapılamıyor."
    if isinstance(exc, ConfigError) or type(exc).__name__ == "MigrationError":
        return "Ayar veya veritabanı dosyası okunamadı; ayrıntılar log dosyasında."
    if isinstance(exc, KelepirError):  # module errors carry curated Turkish messages (claude, sources, …)
        text = str(getattr(exc, "message", None) or exc).strip()
        return text or "İşlem tamamlanamadı; ayrıntılar log dosyasında."
    if isinstance(exc, TimeoutError):
        return "İşlem zaman aşımına uğradı; biraz sonra tekrar deneyin."
    if isinstance(exc, OSError):
        return ("Dosya işlemi başarısız (dosya başka bir programda açık olabilir ya da izin yok); "
                "ayrıntılar log dosyasında.")
    if isinstance(exc, ValueError):
        return "Geçersiz değer; formu kontrol edip tekrar deneyin."
    return "Beklenmeyen bir hata oluştu; ayrıntılar log dosyasında (data/logs)."


# --------------------------------------------------------------------------- access policy


def is_loopback_host(host: str | None) -> bool:
    """True for 'localhost' and loopback IPs (127.0.0.0/8, ::1, ::ffff:127.x)."""
    text = (host or "").strip().lower().strip("[]")
    if text in ("localhost", "localhost."):
        return True
    try:
        ip = ipaddress.ip_address(text.split("%", 1)[0])
    except ValueError:
        return False
    mapped = getattr(ip, "ipv4_mapped", None)
    return bool((mapped or ip).is_loopback)


def panel_token(secrets_obj: Any) -> str | None:
    """``panel.token`` from data/secrets.yaml when it has >= 16 characters, else None
    (= :func:`kelepir.ui.auth.configured_token`, read duck-typed)."""
    return configured_token(secrets_obj)


def remote_token(ctx: AppContext) -> str | None:
    """The token every request must carry (remote access on), or None (this PC only)."""
    if not bool(getattr(ctx.config.settings.ui, "allow_remote", False)):
        return None
    return panel_token(ctx.config.secrets)


def check_bind_host(host: str | None, ctx: AppContext) -> None:
    """Refuse to serve the panel beyond this PC unless remote access is configured (spec 0.5).

    Raises :class:`KelepirError` (Turkish) for a non-loopback address without
    ``ui.allow_remote: true`` and a ``panel.token`` of at least 16 characters.
    """
    text = (host or "").strip()
    if text and is_loopback_host(text):
        return
    shown = text or "(boş)"
    if not bool(getattr(ctx.config.settings.ui, "allow_remote", False)):
        raise KelepirError(
            f"Panel yalnız bu bilgisayardan (127.0.0.1) açılacak şekilde başlatılır; '{shown}' adresi reddedildi. "
            "Uzaktan erişim gerekiyorsa config/settings.yaml → ui.allow_remote: true yapın ve bir panel parolası "
            "kaydedin (Ayarlar → Uzaktan erişim; data/secrets.yaml → panel.token, en az 16 karakter)."
        )
    if panel_token(ctx.config.secrets) is None:
        raise KelepirError(
            "ui.allow_remote açık ama panel parolası ayarlı değil (en az 16 karakter); "
            f"panel '{shown}' adresinde başlatılmadı. Paneli bu bilgisayarda (127.0.0.1) açıp Ayarlar → "
            "Uzaktan erişim bölümünden bir parola kaydedin (data/secrets.yaml → panel.token)."
        )
    log.warning("panel listens on %s: remote access, panel token required on every request", shown)


def default_allowed_hosts(ctx: AppContext, bind_host: str | None = None) -> list[str]:
    """Host-header names accepted for the address the panel really listens on.

    Never '*' in local mode. In remote mode (token enforced) a wildcard bind without
    ``ui.allowed_hosts`` accepts every name: the token then stops DNS rebinding.
    """
    ui = ctx.config.settings.ui
    host = (bind_host if bind_host is not None else str(ui.host)).strip().lower()
    names = set(LOOPBACK_NAMES)
    extra = [str(h).strip().lower() for h in getattr(ui, "allowed_hosts", None) or [] if str(h).strip()]
    if remote_token(ctx) is not None:
        names.update(extra)
        if host in WILDCARD_HOSTS:
            if not extra:
                log.warning("panel on all interfaces: every Host name accepted (panel token required)")
                return ["*"]
        else:
            names.add(host)
        return sorted(names)
    if host not in WILDCARD_HOSTS and is_loopback_host(host):
        names.add(host)
    return sorted(names)


def upload_limits(ctx: AppContext) -> tuple[int, int]:
    """(bytes per file, files per submission) from settings.ui."""
    ui = ctx.config.settings.ui
    return int(getattr(ui, "max_upload_mb", 40)) * 1024 * 1024, int(getattr(ui, "max_upload_files", MAX_UPLOAD_FILES))


def max_request_bytes(ctx: AppContext, path: str) -> int:
    """Largest accepted POST body for ``path``."""
    if path == api_gozcu.CAPTURE_PATH:  # release 1.1: Gözcü captures over HTTP (60 MB + multipart)
        return api_gozcu.MAX_REQUEST_BODY
    if path in UPLOAD_PATHS or UPLOAD_PATH_RE.match(path):
        per_file, count = upload_limits(ctx)
        return per_file * count + 1024 * 1024
    return MAX_FORM_BODY


def _host_of(header: str) -> str:
    text = header.strip().lower()
    if text.startswith("["):
        end = text.find("]")
        return text[: end + 1] if end != -1 else text
    return text.split(":", 1)[0]


def _host_allowed(host: str, allowed: Sequence[str]) -> bool:
    for pattern in allowed:
        if pattern == "*" or host == pattern or (pattern.startswith("*.") and host.endswith(pattern[1:])):
            return True
    return False


def _token_matches(headers: Headers, token: str) -> bool:
    scheme, _, value = headers.get("authorization", "").partition(" ")
    value = value.strip()
    if scheme.lower() == "bearer":
        given = value
    elif scheme.lower() == "basic":
        try:
            given = base64.b64decode(value, validate=True).decode("utf-8").partition(":")[2]
        except (binascii.Error, UnicodeDecodeError, ValueError):
            return False
    else:
        return False
    return bool(given) and secrets.compare_digest(given.encode("utf-8"), token.encode("utf-8"))


def _origin_key(url: str) -> tuple[str, str, int] | None:
    try:
        parts = urlsplit(url)
        port = parts.port
    except ValueError:
        return None
    scheme = (parts.scheme or "").lower()
    if not scheme or not parts.hostname:
        return None
    return scheme, parts.hostname.lower(), port or {"http": 80, "https": 443}.get(scheme, 0)


def is_same_origin_post(headers: Headers, scheme: str = "http") -> bool:
    """A POST from the panel's own pages: Sec-Fetch-Site same-origin/none, else a matching Origin."""
    site = headers.get("sec-fetch-site")
    if site is not None:
        return site.strip().lower() in ("same-origin", "none")
    origin = (headers.get("origin") or "").strip()
    host = (headers.get("host") or "").strip()
    if not origin or origin.lower() == "null" or not host:
        return False
    mine = _origin_key(f"{scheme}://{host}")
    return mine is not None and _origin_key(origin) == mine


def _guard_page(status: int, message: str) -> HTMLResponse:
    """Minimal Turkish error page answered by the guard (before routing, no templates). No
    WWW-Authenticate header: browsers get the login page instead of a password popup."""
    body = (
        '<!doctype html><html lang="tr"><head><meta charset="utf-8"><title>Kelepir Radar</title></head>'
        f"<body><h1>{status}</h1><p>{html.escape(message)}</p><p><a href=\"/\">← Panele dön</a></p></body></html>"
    )
    return HTMLResponse(body, status_code=status)


def login_url(scope: Scope) -> str:
    """'/giris?sonra=<the page asked for>' (the page itself only when it is a local path)."""
    path = str(scope.get("path", "") or "/")
    query = scope.get("query_string", b"") or b""
    target = path + (f"?{query.decode('latin-1')}" if query else "")
    target = auth.safe_next(target, default="/")
    return auth.LOGIN_PATH if target == "/" else f"{auth.LOGIN_PATH}?{urlencode({'sonra': target})}"


class PanelGuard:
    """Pure ASGI middleware: Host, client address / panel session, POST origin and size checks
    before routing (no body is read), plus the security headers on every response."""

    def __init__(self, app: ASGIApp, *, ctx: AppContext, allowed_hosts: Sequence[str]) -> None:
        self.app = app
        self.ctx = ctx
        self.allowed_hosts = [h.strip().lower() for h in allowed_hosts if h.strip()]

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] == "websocket":  # the panel has no websockets
            await send({"type": "websocket.close", "code": 1008})
            return
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        async def send_with_headers(message: Message) -> None:
            if message["type"] == "http.response.start":
                headers = MutableHeaders(scope=message)
                headers.setdefault("X-Content-Type-Options", "nosniff")
                headers.setdefault("Referrer-Policy", REFERRER_POLICY)
                if headers.get("content-type", "").startswith("text/html"):
                    headers.setdefault("Content-Security-Policy", CONTENT_SECURITY_POLICY)
                    headers.setdefault("X-Frame-Options", "DENY")
            await send(message)

        refusal = self.refusal(scope)
        if refusal is not None:
            await refusal(scope, receive, send_with_headers)
            return
        await self.app(scope, receive, send_with_headers)

    @staticmethod
    def _open_path(path: str, method: str, loopback: bool) -> bool:
        """Reachable without a session in remote mode: the login page, the stylesheet and (from
        this PC only) the health check used by a container healthcheck."""
        if path == auth.LOGIN_PATH:
            return True
        if method in ("GET", "HEAD") and path.startswith("/static/"):
            return True
        return loopback and method in ("GET", "HEAD") and path == HEALTH_PATH

    @staticmethod
    def signed_in(headers: Headers, token: str) -> bool:
        """A valid session cookie, or the token itself as Bearer / HTTP Basic password (scripts)."""
        return auth.session_valid(auth.read_cookie(headers), token) or _token_matches(headers, token)

    def refusal(self, scope: Scope) -> Response | None:
        """The error response for a request that must not reach the routes, or None."""
        headers = Headers(scope=scope)
        if not _host_allowed(_host_of(headers.get("host", "")), self.allowed_hosts):
            return _guard_page(400, "Geçersiz adres (Host). Paneli bu bilgisayarda http://127.0.0.1:8765 "
                                    "adresinden açın.")
        client = scope.get("client")
        loopback = client is None or is_loopback_host(client[0])
        method = str(scope.get("method", "GET")).upper()
        path = str(scope.get("path", ""))
        token = remote_token(self.ctx)
        # Release 1.1: /api/gozcu/* authenticates itself (X-Kelepir-Token, kelepir.ui.api_gozcu): no
        # panel session, client-address or same-origin check; Host and the size cap still apply.
        gozcu_api = api_gozcu.is_gozcu_api(path)
        if gozcu_api:
            pass
        elif token is not None:
            if not self._open_path(path, method, loopback) and not self.signed_in(headers, token):
                if method in ("GET", "HEAD") and not (path.startswith("/api") or path == HEALTH_PATH):
                    return RedirectResponse(login_url(scope), status_code=303)  # pages -> login page
                return _guard_page(401, "Oturum açmanız gerekiyor: giriş sayfasında panel parolasını girin.")
        elif not loopback:
            log.warning("panel request from a non-local address refused")
            if bool(getattr(self.ctx.config.settings.ui, "allow_remote", False)):
                return _guard_page(403, "Uzaktan erişim kapalı: panel parolası (data/secrets.yaml → panel.token, en az "
                                        "16 karakter) ayarlı değil; panelin çalıştığı bilgisayarda Ayarlar → Uzaktan "
                                        "erişim bölümünden kaydedin.")
            return _guard_page(403, "Panel yalnız bu bilgisayardan açılabilir (127.0.0.1).")
        if method in SAFE_METHODS:
            return None
        if not gozcu_api and not is_same_origin_post(headers, str(scope.get("scheme", "http"))):
            return _guard_page(403, "Bu istek panel sayfasından gelmedi ve reddedildi. Sayfayı yenileyip formu "
                                    "yeniden gönderin.")
        length = headers.get("content-length")
        if length is None or "chunked" in headers.get("transfer-encoding", "").lower():
            return _guard_page(411, "İsteğin boyutu bildirilmedi; reddedildi.")
        try:
            size = int(length)
        except ValueError:
            size = -1
        if size < 0:
            return _guard_page(400, "Geçersiz istek boyutu.")
        limit = max_request_bytes(self.ctx, path)
        if size > limit:
            return _guard_page(413, f"Gönderilen veri çok büyük (en fazla {max(1, limit // (1024 * 1024))} MB).")
        return None


# --------------------------------------------------------------------------- background analyses


@dataclass
class AnalysisTask:
    """One analysis started from the panel (kept in memory, newest MAX_TASKS)."""

    id: str
    created_at: datetime
    summary: str
    state: str = "running"
    result: ProcessResult | None = None
    error: str | None = None
    finished_at: datetime | None = None
    handle: asyncio.Task[None] | None = None
    istek_id: int | None = None  # 'Yeni analiz' with a sahibinden/arabam link: its Gözcü request (U29)
    listing_id: int | None = None  # 'Ek rapor / belge ekle': the listing the documents were added to

    @property
    def running(self) -> bool:
        return self.state == "running"


class TaskRegistry:
    """In-memory registry of panel analyses (results survive until the app restarts)."""

    def __init__(self, max_items: int = MAX_TASKS) -> None:
        self._tasks: OrderedDict[str, AnalysisTask] = OrderedDict()
        self._max = max_items

    def start(self, summary: str, run: Callable[[], Awaitable[ProcessResult]]) -> AnalysisTask:
        task = AnalysisTask(id=secrets.token_hex(6), created_at=now(), summary=summary)
        self._tasks[task.id] = task
        while len(self._tasks) > self._max:
            self._tasks.popitem(last=False)
        task.handle = asyncio.create_task(self._run(task, run), name=f"kelepir-panel-analysis-{task.id}")
        return task

    async def _run(self, task: AnalysisTask, run: Callable[[], Awaitable[ProcessResult]]) -> None:
        try:
            task.result = await run()
            task.state = "done"
        except NotReadyError as exc:
            task.state, task.error = "error", user_error_text(exc)
        except Exception as exc:
            log.exception("panel analysis %s failed", task.id)
            task.state, task.error = "error", f"Analiz tamamlanamadı: {user_error_text(exc)}"
        finally:
            task.finished_at = now()

    def get(self, task_id: str) -> AnalysisTask | None:
        return self._tasks.get(task_id)

    def recent(self) -> list[AnalysisTask]:
        return list(reversed(self._tasks.values()))


# --------------------------------------------------------------------------- template helpers


def _fmt_dt(value: datetime | None, fmt: str = "%d.%m.%Y %H:%M") -> str:
    return to_tr(value).strftime(fmt) if value is not None else "—"


def _ago(value: datetime | None) -> str:
    if value is None:
        return "—"
    seconds = int((now() - to_tr(value)).total_seconds())
    if seconds < 60:
        return "az önce"
    if seconds < 3600:
        return f"{seconds // 60} dk önce"
    if seconds < 86400:
        return f"{seconds // 3600} sa önce"
    return f"{seconds // 86400} gün önce"


def _category_label(category: Any) -> str:
    try:
        return Category(category).label_tr
    except ValueError:
        return "Elendi"


def _status_label(status: Any) -> str:
    try:
        return PartStatus(status).label_tr
    except ValueError:
        return str(status)


def _http_url(url: Any) -> str:
    """Only http(s) URLs become links (no javascript:/data: from listing data)."""
    text = str(url or "").strip()
    return text if text.lower().startswith(("http://", "https://")) else ""


def _fmt_date(value: Any) -> str:
    return value.strftime("%d.%m.%Y") if value is not None and hasattr(value, "strftime") else "—"


def _make_templates() -> Jinja2Templates:
    env = Environment(loader=FileSystemLoader(str(TEMPLATES_DIR)), autoescape=True, trim_blocks=True, lstrip_blocks=True)
    env.filters.update(
        tl=format_tl,
        tlraw=format_money_text,
        km=format_km,
        dt=_fmt_dt,
        date=_fmt_date,
        ago=_ago,
        rphrase=r_phrase,
        category_label=_category_label,
        part_status=_status_label,
        http_url=_http_url,
        fact_text=lambda fact: describe_fact(fact, with_source=False),
        clean_error=clean_error_text,
        source_label=listing_source_label,
        reason_text=vv.clean_reason,  # never the distance to the base city (U21)
    )
    env.globals.update(
        NAV=NAV,
        VERDICT_GROUPS=VERDICT_GROUPS,
        USER_VERDICTS=list(vv.USER_VERDICT_LABELS.items()),
        USER_VERDICT_EMOJI=vv.USER_VERDICT_EMOJI,
        CATEGORY_CSS={c.value: css for c, css in CATEGORY_CSS.items()},
        CATEGORY_NAMES={c.value: name for c, name in CATEGORY_NAMES_TR.items()},
        CATEGORY_ORDER=CATEGORY_ORDER,
        STEP_LABELS={s.value: label for s, label in FILTER_STEP_LABELS_TR.items()},
        SOURCE_LABELS={s.value: label for s, label in SOURCE_LABELS_TR.items()},
        HEALTH_LABELS=STATUS_LABELS_TR,
        CALL_STATUSES=[(s.value, s.label_tr) for s in CallStatus],
        GEC_REASONS=GEC_REASONS,
        OUTCOMES=[(o.value, OUTCOME_LABELS[o]) for o in PANEL_OUTCOMES],
        IMAP_HINTS=IMAP_HINTS,
        ORIGIN_LABELS=ORIGIN_LABELS_TR,
        CORPORATE_ORIGINS=CORPORATE_ORIGINS,
        VIEW_LABELS=VIEW_LABELS_TR,
        SORT_LABELS=SORT_LABELS_TR,
        RECENT_DAYS=RECENT_DAYS,
    )
    return Jinja2Templates(env=env)


PANEL_FILTER_COOKIE = "panel_filtre"  # the last panel list (filter, sort, page): '/' alone reopens it
PANEL_FILTER_MAX_AGE = 180 * 24 * 3600
PANEL_PARAMS: tuple[str, ...] = ("kategori", "grup", "gorunum", "kaynak", "gun", "sirala", "olur", "sayfa")


def panel_url(flt: ListFilter, **changes: Any) -> str:
    """Link to the panel list with ``flt`` changed by ``changes`` (None drops a parameter). The
    unfiltered list is '/?sayfa=1', never a bare '/': that one reopens the remembered list."""
    query = flt.query(**changes)
    return "/?" + urlencode(query or {"sayfa": "1"})


def panel_query(params: Any) -> dict[str, str]:
    """The canonical panel parameters (unknown values dropped, page only when > 1) of a mapping of
    raw query parameters; empty for the default list."""
    flt = ListFilter.parse(**{k: params.get(k) for k in PANEL_PARAMS if k != "sayfa"})
    query = flt.query()
    try:
        page = int(params.get("sayfa") or 1)
    except (TypeError, ValueError):
        page = 1
    if page > 1:
        query["sayfa"] = str(min(page, 10_000))
    return query


_LIST_PATH_RE = re.compile(r"^/[a-z][a-z0-9_-]*(?:/[A-Za-z0-9_-]+)*$")


def panel_back_url(referer: str | None) -> str:
    """The list a listing page was opened from: the panel list of its same-origin Referer rebuilt
    from the known parameters, another local list page (Aranacaklar, Elenenler, ...) as it was
    without its flash id, else '/' (which reopens the remembered panel list)."""
    if not referer:
        return "/"
    try:
        parts = urlsplit(referer)
    except ValueError:
        return "/"
    if parts.path == "/":
        query = panel_query(dict(parse_qsl(parts.query)))
        return "/?" + urlencode(query) if query else "/"
    if _LIST_PATH_RE.match(parts.path) and not parts.path.startswith("/ilan/"):
        kept = [(k, v) for k, v in parse_qsl(parts.query) if k != "f"]
        return parts.path + (f"?{urlencode(kept)}" if kept else "")
    return "/"


def _without_flash(url: str) -> str:
    """A local URL without its flash-message parameter ``f`` (the fragment is kept)."""
    base, hash_mark, fragment = url.partition("#")
    path, question, query = base.partition("?")
    if not question:
        return url
    kept = [(k, v) for k, v in parse_qsl(query, keep_blank_values=True) if k != "f"]
    return path + (f"?{urlencode(kept)}" if kept else "") + (hash_mark + fragment if hash_mark else "")


def _with_query(url: str, params: dict[str, str]) -> str:
    """Add query parameters before an optional '#fragment'."""
    base, hash_mark, fragment = url.partition("#")
    base += ("&" if "?" in base else "?") + urlencode(params)
    return base + (hash_mark + fragment if hash_mark else "")


# --------------------------------------------------------------------------- app factory


def create_app(
    ctx: AppContext,
    *,
    backend: Any | None = None,
    allowed_hosts: Sequence[str] | None = None,
    bind_host: str | None = None,
    setup_gate: bool | None = None,
) -> FastAPI:
    """Build the FastAPI app (routes, templates, static files) bound to the given context.

    ``bind_host`` is the address uvicorn really listens on (default ``settings.ui.host``); a
    non-loopback one raises :class:`KelepirError` unless remote access is configured
    (:func:`check_bind_host`). ``allowed_hosts`` overrides the Host-header names. ``setup_gate``:
    redirect page requests to the first-run wizard while it is needed (None = ``ctx.extras
    ['setup_gate']``, which the real app sets).
    """
    host = bind_host if bind_host is not None else str(ctx.config.settings.ui.host)
    check_bind_host(host, ctx)
    hosts = list(allowed_hosts) if allowed_hosts is not None else default_allowed_hosts(ctx, bind_host=host)
    app = FastAPI(title="Kelepir Radar", docs_url=None, redoc_url=None, openapi_url=None)
    # Release 1.1: page requests go to /kurulum while the first-run setup is needed (inner middleware:
    # PanelGuard, added last, runs first: Host/session checks before the redirect).
    app.add_middleware(wizard_routes.WizardGate, ctx=ctx, enabled=setup_gate)
    app.add_middleware(PanelGuard, ctx=ctx, allowed_hosts=hosts)
    app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")
    app.state.ctx = ctx
    app.state.backend = backend or PanelBackend(ctx)
    app.state.csrf_token = secrets.token_urlsafe(32)
    app.state.tasks = TaskRegistry()
    app.state.flashes = OrderedDict()
    app.state.chat_lookups = OrderedDict()
    app.state.login_limiter = auth.LoginLimiter()
    app.include_router(api_gozcu.router)  # release 1.1: Gözcü HTTP transport (own token, no CSRF)
    templates = _make_templates()
    templates.env.globals["panel_url"] = panel_url
    templates.env.globals["panel_back_url"] = panel_back_url
    templates.env.globals["OLUR_LABELS"] = OLUR_LABELS_TR
    app.state.templates = templates

    def be(request: Request) -> Any:
        return request.app.state.backend

    async def nav_counts(request: Request) -> dict[str, int]:
        """Count chips of the navigation (U25: '🔍 İnceleme' waiting for the user's one-click decision)."""
        loader = getattr(be(request), "nav_counts", None)  # optional for test backends
        if loader is None:
            return {}
        try:
            return dict(await loader())
        except Exception:  # informative only: every page must render anyway
            log.warning("nav counts unreadable", exc_info=True)
            return {}

    async def render(request: Request, name: str, active: str, status_code: int = 200, **context: Any) -> HTMLResponse:
        flash = None
        flash_id = request.query_params.get("f")
        if flash_id:
            flash = request.app.state.flashes.pop(flash_id, None)
        context.update(csrf=request.app.state.csrf_token, active=active, flash=flash, now=now(),
                       remote_auth=remote_token(ctx) is not None, nav_counts=await nav_counts(request),
                       notices=await unread_notices(request))
        return templates.TemplateResponse(request, name, context, status_code=status_code)

    async def unread_notices(request: Request) -> list[Any]:
        """2026-12-01: unread news of followed listings, shown at the top of every page (base.html)."""
        loader = getattr(be(request), "unread_notices", None)  # optional for test backends
        if loader is None or request.url.path.startswith((auth.LOGIN_PATH, "/kurulum")):
            return []
        try:
            return list(await loader())
        except Exception:  # informative only: every page must render anyway
            log.warning("notices unreadable", exc_info=True)
            return []

    def secure_cookie(request: Request) -> bool:
        return request.url.scheme == "https"

    def session_days() -> int:
        return int(getattr(ctx.config.settings.ui, "session_days", auth.DEFAULT_SESSION_DAYS))

    def redirect(request: Request, url: str, message: str | None = None, kind: str = "ok") -> RedirectResponse:
        if message:
            flashes: OrderedDict[str, tuple[str, str]] = request.app.state.flashes
            flash_id = secrets.token_hex(6)
            flashes[flash_id] = (kind, message)
            while len(flashes) > MAX_FLASHES:
                flashes.popitem(last=False)
            url = _with_query(url, {"f": flash_id})
        return RedirectResponse(url, status_code=303)

    async def form_of(request: Request, max_fields: int = MAX_FORM_FIELDS) -> FormData:
        """Parse the form (capped) and verify the CSRF token (every POST)."""
        _per_file, count = upload_limits(ctx)
        try:
            form = await request.form(max_files=count + 5, max_fields=max_fields, max_part_size=MAX_FIELD_BYTES)
        except (StarletteHTTPException, MultiPartException) as exc:
            if isinstance(exc, StarletteHTTPException) and exc.status_code != 400:
                raise
            log.info("panel form rejected: %s", getattr(exc, "detail", None) or getattr(exc, "message", ""))
            raise HTTPException(status_code=400, detail=(
                f"Form çok büyük ya da hatalı (en çok {MAX_FORM_FIELDS} alan, metin alanı başına "
                f"{MAX_FIELD_BYTES // 1024} KB, {count} dosya).")) from None
        token = form.get("csrf") or request.headers.get("x-csrf-token") or ""
        expected = request.app.state.csrf_token.encode()
        if not isinstance(token, str) or not secrets.compare_digest(token.encode("utf-8"), expected):
            raise HTTPException(status_code=403, detail="Güvenlik anahtarı geçersiz; sayfayı yenileyip tekrar deneyin.")
        return form

    def text_field(form: FormData, name: str) -> str:
        value = form.get(name)
        return value.strip() if isinstance(value, str) else ""

    def back_url(form: FormData, default: str) -> str:
        """Only local paths are accepted as redirect targets (no open redirect); an old flash id
        (``f``) is dropped so the new message shows."""
        value = text_field(form, "geri")
        if value.startswith("/") and not value.startswith("//") and "\\" not in value:
            return _without_flash(value)
        return default

    async def guarded(request: Request, back: str, action: Callable[[], Awaitable[str | None]]) -> RedirectResponse:
        try:
            message = await action()
        except (PanelInputError, NotReadyError) as exc:
            return redirect(request, back, user_error_text(exc), "error")
        except ValueError:
            log.info("panel action %s: invalid value", request.url.path, exc_info=True)
            return redirect(request, back, user_error_text(ValueError()), "error")
        except Exception as exc:
            log.exception("panel action %s failed", request.url.path)
            return redirect(request, back, user_error_text(exc), "error")
        return redirect(request, back, message)

    def is_machine_path(request: Request) -> bool:
        return request.url.path.startswith(("/static", "/api"))

    # ------------------------------------------------------------------ errors

    @app.exception_handler(StarletteHTTPException)
    async def http_error(request: Request, exc: StarletteHTTPException) -> Response:
        message = str(exc.detail or "")
        try:
            generic = HTTPStatus(exc.status_code).phrase
        except ValueError:
            generic = ""
        if not message or message == generic:  # Starlette's English default -> Turkish
            message = _GENERIC_ERRORS_TR.get(exc.status_code, "Bir hata oluştu.")
        if is_machine_path(request):
            return JSONResponse({"detail": message}, status_code=exc.status_code)
        return await render(request, "hata.html", "", status_code=exc.status_code, code=exc.status_code, message=message)

    @app.exception_handler(RequestValidationError)
    async def validation_error(request: Request, exc: RequestValidationError) -> Response:
        message = _GENERIC_ERRORS_TR[422]
        if is_machine_path(request):
            return JSONResponse({"detail": message}, status_code=422)
        return await render(request, "hata.html", "", status_code=422, code=422, message=message)

    @app.exception_handler(Exception)
    async def unexpected_error(request: Request, exc: Exception) -> Response:
        log.error("panel request %s failed", request.url.path, exc_info=exc)
        message = user_error_text(exc)
        if is_machine_path(request):
            return JSONResponse({"detail": message}, status_code=500)
        return await render(request, "hata.html", "", status_code=500, code=500, message=message)

    # ------------------------------------------------------------------ pages

    async def unevaluated_views(request: Request) -> list[Any]:
        loader = getattr(be(request), "unevaluated_inputs", None)  # optional for test backends
        if loader is None:
            return []
        try:
            return list(await loader())
        except Exception:  # informative block: the panel must render anyway
            log.warning("Değerlendirilemeyenler okunamadı", exc_info=True)
            return []

    @app.get("/", response_class=HTMLResponse)
    async def panel(request: Request, kategori: str | None = None, gorunum: str | None = None,
                    kaynak: str | None = None, gun: str | None = None, sirala: str | None = None,
                    grup: str | None = None, olur: str | None = None, sayfa: str | None = None) -> Response:
        """The main list. A bare '/' (the 'Panel' link, the listing page's way back, a redirect after
        an action) reopens the last list shown (cookie :data:`PANEL_FILTER_COOKIE`); any panel
        parameter in the URL wins and becomes the remembered list."""
        params = request.query_params
        if not any(k in params for k in PANEL_PARAMS):
            saved = request.cookies.get(PANEL_FILTER_COOKIE)
            remembered = panel_query(dict(parse_qsl(unquote(saved)))) if saved else {}
            if remembered:
                target = "/?" + urlencode(remembered)
                if params.get("f"):  # the flash message of the action that sent us here
                    target = _with_query(target, {"f": params["f"]})
                return RedirectResponse(target, status_code=303)
        flt = ListFilter.parse(kategori=kategori, gorunum=gorunum, kaynak=kaynak, gun=gun, sirala=sirala,
                               grup=grup, olur=olur)
        try:
            page = max(1, int(sayfa or 1))
        except ValueError:
            page = 1
        result = await be(request).panel_page(flt, page=page)
        page = int(getattr(result, "page", page) or 1)
        chips = getattr(result, "chip_counts", None) or {}
        response = await render(
            request, "panel.html", "panel", result=result, cards=result.cards, counts=result.counts,
            selected=flt.categories[0] if flt.categories else None, flt=flt,
            selected_group=flt.groups[0] if len(flt.groups) == 1 else None, chips=chips,
            olur_chips=getattr(result, "olur_counts", None) or {},
            total=sum(chips.values()) if chips else sum(result.counts.values()),
            list_url=panel_url(flt, sayfa=page if page > 1 else None),
            filtered=bool(flt.query()), unevaluated=await unevaluated_views(request))
        remember = flt.query(sayfa=page if page > 1 else None)
        if remember:
            response.set_cookie(PANEL_FILTER_COOKIE, quote(urlencode(remember), safe=""),
                                max_age=PANEL_FILTER_MAX_AGE, path="/", httponly=True, samesite="lax",
                                secure=secure_cookie(request))
        elif PANEL_FILTER_COOKIE in request.cookies:
            response.delete_cookie(PANEL_FILTER_COOKIE, path="/", httponly=True, samesite="lax",
                                   secure=secure_cookie(request))
        return response

    @app.get("/degerlendirilemeyenler", response_class=HTMLResponse)
    async def unevaluated_page(request: Request) -> HTMLResponse:
        return await render(request, "degerlendirilemeyenler.html", "panel", items=await unevaluated_views(request))

    @app.get("/degerlendirilemeyen/{item_id}/{index}")
    async def unevaluated_picture(request: Request, item_id: str, index: int) -> FileResponse:
        path = await be(request).unevaluated_file(item_id, index)
        if path is None:
            raise HTTPException(status_code=404, detail="Görsel bulunamadı (saklama süresi dolmuş olabilir).")
        return FileResponse(path, filename=path.name, content_disposition_type="inline")

    @app.get("/degerlendirilemeyen/{item_id}/{index}/kucuk")
    async def unevaluated_picture_small(request: Request, item_id: str, index: int) -> Response:
        data = await be(request).unevaluated_thumbnail(item_id, index)
        if not data:
            raise HTTPException(status_code=404, detail="Önizleme yok (dosya silinmiş ya da görsel değil).")
        return Response(content=data, media_type="image/jpeg", headers={"Cache-Control": "private, max-age=86400"})

    @app.post("/degerlendirilemeyen/{item_id}/kaldir")
    async def unevaluated_dismiss(request: Request, item_id: str) -> RedirectResponse:
        form = await form_of(request)

        async def run() -> str:
            removed = await be(request).dismiss_unevaluated(item_id)
            return "Listeden kaldırıldı." if removed else "Bu kayıt zaten yok."

        return await guarded(request, back_url(form, "/"), run)

    @app.post("/degerlendirilemeyen/{item_id}/tekrar")
    async def unevaluated_retry(request: Request, item_id: str) -> RedirectResponse:
        await form_of(request)
        backend_obj = be(request)
        raw = await backend_obj.retry_input(item_id)
        if raw is None:
            return redirect(request, "/degerlendirilemeyenler",
                            "Tekrar denenecek bir şey kalmadı (görseller silinmiş); ilanı yeniden gönderin.", "error")
        await backend_obj.dismiss_unevaluated(item_id)
        summary = f"yeniden deneme ({len(raw.files)} görsel{', link' if raw.links else ''})"
        task = request.app.state.tasks.start(summary, lambda: backend_obj.process_input(raw))
        return redirect(request, f"/analiz/{task.id}")

    @app.get(auth.LOGIN_PATH, response_class=HTMLResponse)
    async def login_page(request: Request, sonra: str | None = None) -> Response:
        token = remote_token(ctx)
        target = auth.safe_next(sonra)
        if token is None or PanelGuard.signed_in(request.headers, token):
            return RedirectResponse(target if token is not None else "/", status_code=303)
        return await render(request, "giris.html", "", next_url=target, error=None, session_days=session_days())

    @app.post(auth.LOGIN_PATH)
    async def login_submit(request: Request) -> Response:
        token = remote_token(ctx)
        if token is None:
            return RedirectResponse("/", status_code=303)
        try:
            form = await request.form(max_files=0, max_fields=5, max_part_size=4096)
        except (StarletteHTTPException, MultiPartException):
            raise HTTPException(status_code=400, detail="Form hatalı; sayfayı yenileyip tekrar deneyin.") from None
        target = auth.safe_next(form.get("sonra") if isinstance(form.get("sonra"), str) else None)
        client = request.client.host if request.client is not None else "?"
        limiter: auth.LoginLimiter = request.app.state.login_limiter
        if limiter.blocked(client):
            log.warning("panel login refused: too many wrong passwords from one address")
            return await render(request, "giris.html", "", status_code=429, next_url=target, session_days=session_days(),
                          error="Çok fazla hatalı deneme; 10 dakika sonra tekrar deneyin.")
        given = form.get("parola")
        if not isinstance(given, str) or not auth.token_matches(given, token):
            limiter.failed(client)
            log.warning("panel login: wrong password")  # never the typed value
            return await render(request, "giris.html", "", status_code=401, next_url=target, session_days=session_days(),
                          error="Parola yanlış.")
        limiter.succeeded(client)
        value, max_age = auth.make_session(token, days=session_days())
        response = RedirectResponse(target, status_code=303)
        response.headers.append("set-cookie", auth.cookie_header(value, max_age=max_age, secure=secure_cookie(request)))
        return response

    @app.post(auth.LOGOUT_PATH)
    async def logout(request: Request) -> Response:
        await form_of(request)
        response = RedirectResponse(auth.LOGIN_PATH if remote_token(ctx) is not None else "/", status_code=303)
        response.headers.append("set-cookie", auth.clear_cookie_header(secure=secure_cookie(request)))
        return response

    @app.get("/ilan/{listing_id}", response_class=HTMLResponse)
    async def listing_detail(request: Request, listing_id: int) -> HTMLResponse:
        detail = await be(request).detail(listing_id)
        if detail is None:
            raise HTTPException(status_code=404, detail="İlan bulunamadı.")
        return await render(request, "ilan.html", "panel", d=detail, card=detail.card, listing=detail.listing,
                      verdict=detail.card.verdict, evaluation=detail.card.evaluation)

    @app.post("/ilan/{listing_id}/takip")
    async def listing_track(request: Request, listing_id: int) -> RedirectResponse:
        form = await form_of(request)
        tracked = text_field(form, "takip") == "1"

        async def run() -> str:
            message = await be(request).set_tracked(listing_id, tracked)  # 2026-12-01: + Gözcü follow, AI
            if isinstance(message, str) and message:
                return message
            return "⭐ Takibe alındı." if tracked else "Takipten çıkarıldı."

        return await guarded(request, back_url(form, f"/ilan/{listing_id}"), run)

    @app.post("/ilan/{listing_id}/kararim")
    async def listing_user_verdict(request: Request, listing_id: int) -> RedirectResponse:
        """'Benim kararım: Alınır / Ara / Alınmaz' (U21); 'sil' removes the mark."""
        form = await form_of(request)
        value = text_field(form, "karar")
        if value not in (*vv.USER_VERDICT_LABELS, "sil"):
            return redirect(request, back_url(form, f"/ilan/{listing_id}"), "Geçersiz karar.", "error")

        async def run() -> str:
            return await be(request).set_user_verdict(listing_id, None if value == "sil" else value)

        return await guarded(request, back_url(form, f"/ilan/{listing_id}"), run)

    @app.post("/ilan/{listing_id}/gec")
    async def listing_skip(request: Request, listing_id: int) -> RedirectResponse:
        form = await form_of(request)
        reason = text_field(form, "neden") or "diger"

        async def run() -> str:
            label = await be(request).skip(listing_id, reason, text_field(form, "not") or None)
            return f"🙈 Geçildi: {label}"

        return await guarded(request, f"/ilan/{listing_id}", run)

    @app.post("/ilan/{listing_id}/sonuc")
    async def listing_outcome(request: Request, listing_id: int) -> RedirectResponse:
        form = await form_of(request)

        async def run() -> str:
            outcome = OutcomeKind(text_field(form, "sonuc"))
            note = text_field(form, "not") or None
            await be(request).outcome(listing_id, outcome, note)
            return f"📞 Sonuç kaydedildi: {OUTCOME_LABELS[outcome]}"

        return await guarded(request, f"/ilan/{listing_id}", run)

    @app.post("/ilan/{listing_id}/arama")
    async def listing_call_status(request: Request, listing_id: int) -> RedirectResponse:
        form = await form_of(request)

        async def run() -> str:
            status = CallStatus(text_field(form, "durum"))
            await be(request).set_call_status(listing_id, status, text_field(form, "not") or None)
            return f"Arama durumu: {status.label_tr}"

        return await guarded(request, back_url(form, f"/ilan/{listing_id}"), run)

    @app.post("/ilan/{listing_id}/yeniden")
    async def listing_deep(request: Request, listing_id: int) -> RedirectResponse:
        await form_of(request)
        return await guarded(request, f"/ilan/{listing_id}", lambda: be(request).request_deep(listing_id))

    @app.post("/ilan/{listing_id}/not")
    async def listing_note(request: Request, listing_id: int) -> RedirectResponse:
        form = await form_of(request)
        text = text_field(form, "metin")
        if not text:
            return redirect(request, f"/ilan/{listing_id}", "Not boş olamaz.", "error")
        return await guarded(request, f"/ilan/{listing_id}", lambda: be(request).add_note(listing_id, text))

    @app.get("/ek/{attachment_id}")
    async def attachment(request: Request, attachment_id: int) -> FileResponse:
        path = await be(request).attachment_file(attachment_id)
        if path is None:
            raise HTTPException(status_code=404, detail="Dosya bulunamadı (14 günlük saklama süresi dolmuş olabilir).")
        inline = path.suffix.lower() in INLINE_SUFFIXES  # HTML/JSON/TXT are downloaded, never rendered
        return FileResponse(path, filename=path.name, content_disposition_type="inline" if inline else "attachment")

    @app.get("/ek/{attachment_id}/kucuk")
    async def attachment_thumbnail(request: Request, attachment_id: int) -> Response:
        """Small JPEG preview of an image attachment (lists and gallery; the link opens /ek/<id>)."""
        maker = getattr(be(request), "thumbnail", None)
        data = await maker(attachment_id) if callable(maker) else None
        if not data:
            raise HTTPException(status_code=404, detail="Önizleme yok (dosya silinmiş ya da görsel değil).")
        return Response(content=data, media_type="image/jpeg", headers={"Cache-Control": "private, max-age=86400"})

    def istek_enabled(backend_obj: Any) -> bool:
        """U29 Gözcü requests from the panel: on when the backend offers them (as on '⭐ Takip')."""
        return callable(getattr(backend_obj, "link_analysis", None))

    @app.get("/analiz", response_class=HTMLResponse)
    async def analysis_form(request: Request) -> HTMLResponse:
        per_file, count = upload_limits(ctx)
        return await render(request, "analiz.html", "analiz", tasks=request.app.state.tasks.recent(),
                      pipeline_ready=bool(getattr(be(request), "pipeline_ready", True)),
                      suffixes=", ".join(sorted(UPLOAD_SUFFIXES)), max_file_mb=per_file // (1024 * 1024),
                      max_files=count, istek_enabled=istek_enabled(be(request)))

    @app.post("/analiz")
    async def analysis_start(request: Request) -> RedirectResponse:
        """'Yeni analiz': one listing link (+ optional documents / text), or documents / text alone.
        A sahibinden/arabam link goes to the Gözcü like in Telegram (U29; never fetched here) and the
        documents join the same listing; corporate links and documents without a link are analysed
        here as before."""
        form = await form_of(request)
        text = text_field(form, "metin") or None
        link_field = text_field(form, "link")
        links = extract_links(link_field) if link_field else []
        if link_field and not links:
            return redirect(request, "/analiz", "Link anlaşılamadı; ilanın adresini (https://…) yapıştırın.", "error")
        if len(links) > 1:
            return redirect(request, "/analiz", "Tek bir ilan linki yapıştırın; başka ilanları ayrı ayrı gönderin.",
                            "error")
        links += [line.strip() for line in text_field(form, "linkler").splitlines() if line.strip()]  # older form
        backend_obj = be(request)
        gozcu = istek_enabled(backend_obj)
        gozcu_link = next((u for u in links if request_link(u) is not None), None) if gozcu else None
        if gozcu and gozcu_link is None and any(parse_link(u).kind == "marketplace" for u in links):
            return redirect(request, "/analiz", "Bu bir ilan sayfası değil; ilanın kendi linkini yapıştırın.", "error")
        if gozcu_link is not None and len(links) > 1:
            return redirect(request, "/analiz", "sahibinden/arabam linkini tek başına gönderin (yanına belge "
                                                "ekleyebilirsiniz).", "error")
        uploads = [f for f in form.getlist("dosyalar") if isinstance(f, UploadFile) and f.filename]
        per_file, count = upload_limits(ctx)
        try:
            files = await _save_uploads(uploads, backend_obj.upload_dir(), max_bytes=per_file, max_files=count)
        except PanelInputError as exc:
            return redirect(request, "/analiz", str(exc), "error")
        except OSError:
            log.exception("panel upload could not be stored")
            return redirect(request, "/analiz", user_error_text(OSError()), "error")
        if not (files or text or links):
            return redirect(request, "/analiz", "Dosya, metin veya link ekleyin.", "error")
        parts = []
        if gozcu_link is not None:
            site = request_link(gozcu_link)
            parts.append(f"{site.source.value if site is not None else 'ilan'} linki → Gözcü")
        if files:
            parts.append(f"{len(files)} dosya")
        if text:
            parts.append("metin")
        if links and gozcu_link is None:
            parts.append(f"{len(links)} link")
        tasks: TaskRegistry = request.app.state.tasks
        if gozcu_link is not None:
            url = gozcu_link
            holder: dict[str, AnalysisTask] = {}

            async def run_link() -> ProcessResult:
                out = await backend_obj.link_analysis(url, files=files, text=text)
                if "task" in holder:
                    holder["task"].istek_id = out.request_id
                return out.result

            task = tasks.start(" + ".join(parts), run_link)
            holder["task"] = task  # filled before run_link's first step runs (create_task)
            return redirect(request, f"/analiz/{task.id}")
        raw = RawInput(files=files, text=text, links=links, channel=Channel.PANEL, received_at=now())
        task = tasks.start(", ".join(parts), lambda: backend_obj.process_input(raw))
        return redirect(request, f"/analiz/{task.id}")

    @app.get("/analiz/{task_id}", response_class=HTMLResponse)
    async def analysis_result(request: Request, task_id: str) -> HTMLResponse:
        task = request.app.state.tasks.get(task_id)
        if task is None:
            raise HTTPException(status_code=404, detail="Analiz bulunamadı (uygulama yeniden başlamış olabilir).")
        listing_ids: list[int] = list(task.result.listing_ids) if task.result is not None else []
        status = None
        loader = getattr(be(request), "istek_status", None)
        if task.istek_id is not None and callable(loader):
            try:
                status = await loader(task.istek_id)
            except Exception:  # informative block: the result page must render anyway
                log.warning("Gözcü request %s unreadable", task.istek_id, exc_info=True)
            if status is not None and status.listing_id is not None and status.listing_id not in listing_ids:
                listing_ids.insert(0, status.listing_id)
        cards = []
        for listing_id in listing_ids:
            detail = await be(request).detail(listing_id)
            if detail is not None:
                cards.append(detail.card)
        refresh = 2 if task.running else (10 if status is not None and status.open else None)
        return await render(request, "analiz_sonuc.html", "analiz", task=task, cards=cards, istek=status,
                            refresh=refresh)

    @app.post("/ilan/{listing_id}/ek-rapor")
    async def listing_documents(request: Request, listing_id: int) -> RedirectResponse:
        """'Ek rapor / belge ekle': reports the user got after talking to the seller join the listing;
        the rules re-evaluate and the AI reviews its earlier analysis with them (lane U)."""
        form = await form_of(request)
        back = f"/ilan/{listing_id}"
        backend_obj = be(request)
        if not callable(getattr(backend_obj, "add_documents", None)):
            return redirect(request, back, "Belge ekleme bu kurulumda yok.", "error")
        note = text_field(form, "not") or None
        uploads = [f for f in form.getlist("dosyalar") if isinstance(f, UploadFile) and f.filename]
        if not uploads:
            return redirect(request, back, "En az bir dosya seçin (ekspertiz PDF'i, fotoğraf veya ekran görüntüsü). "
                                           "Yalnız not için 'Not ekle'yi kullanın.", "error")
        per_file, count = upload_limits(ctx)
        try:
            files = await _save_uploads(uploads, backend_obj.upload_dir(), max_bytes=per_file, max_files=count)
        except PanelInputError as exc:
            return redirect(request, back, str(exc), "error")
        except OSError:
            log.exception("panel upload could not be stored")
            return redirect(request, back, user_error_text(OSError()), "error")
        summary = f"#{listing_id} ek rapor: {len(files)} dosya" + (" + not" if note else "")
        task = request.app.state.tasks.start(summary, lambda: backend_obj.add_documents(listing_id, files, note))
        task.listing_id = listing_id
        return redirect(request, f"/analiz/{task.id}")

    @app.get("/aranacaklar", response_class=HTMLResponse)
    async def call_list(request: Request, tumu: int = 0) -> HTMLResponse:
        cards = await be(request).call_cards(include_eliminated=bool(tumu))
        return await render(request, "aranacaklar.html", "aranacaklar", cards=cards, show_all=bool(tumu))

    @app.get("/inceleme", response_class=HTMLResponse)
    async def review_list(request: Request) -> HTMLResponse:
        """U25 '🔍 İnceleme': the cars the user decides with one click (✅ Alınır / 📞 Ara / ❌ Alınmaz,
        POST /ilan/{id}/kararim with CSRF + same-origin, back to this page)."""
        loader = getattr(be(request), "inceleme_cards", None)  # optional for test backends
        cards = list(await loader()) if loader is not None else []
        return await render(request, "inceleme.html", "inceleme", cards=cards)

    @app.get("/takip", response_class=HTMLResponse)
    async def tracked(request: Request) -> HTMLResponse:
        loader = getattr(be(request), "istek_views", None)  # U29; optional for test backends
        requests = list(await loader()) if loader is not None else []
        shown = {v.listing.id for v in requests if getattr(v, "listing", None) is not None}
        cards = [c for c in await be(request).tracked_cards() if c.listing_id not in shown]
        recent = getattr(be(request), "recent_notices", None)  # 2026-12-01; optional for test backends
        history = list(await recent()) if recent is not None else []
        return await render(request, "takip.html", "takip", cards=cards, requests=requests,
                            istek_enabled=loader is not None, notice_history=history)

    @app.post("/bildirim/{notice_id}/okundu")
    async def notice_read(request: Request, notice_id: int) -> RedirectResponse:
        """2026-12-01: 'Tamam' on a notice of a followed listing (CSRF like every form)."""
        form = await form_of(request)
        return await guarded(request, back_url(form, "/takip"), lambda: be(request).mark_notice_read(notice_id))

    @app.post("/bildirim/okundu")
    async def notices_read(request: Request) -> RedirectResponse:
        form = await form_of(request)
        return await guarded(request, back_url(form, "/takip"), lambda: be(request).mark_notice_read(None))

    @app.post("/takip/istek")
    async def istek_create(request: Request) -> RedirectResponse:
        """U29 paste-link box: a sahibinden/arabam link goes to the Gözcü (never fetched here)."""
        form = await form_of(request)
        url = text_field(form, "link")

        async def run() -> str:
            if not url or request_link(url) is None:
                raise PanelInputError("Bir sahibinden ya da arabam ilan linki yapıştırın.")
            return await be(request).create_istek(url)

        return await guarded(request, "/takip", run)

    @app.post("/takip/istek/{request_id}/birak")
    async def istek_stop(request: Request, request_id: int) -> RedirectResponse:
        await form_of(request)
        return await guarded(request, "/takip", lambda: be(request).stop_istek(request_id))

    @app.get("/elenenler", response_class=HTMLResponse)
    async def rejected(request: Request, gun: int = 7) -> HTMLResponse:
        days = max(1, min(int(gun), 60))
        cards, counts = await be(request).rejected_cards(days=days)
        steps = [(s.value, FILTER_STEP_LABELS_TR[s], counts.get(s, 0))
                 for s in (FilterStep.F1, FilterStep.F2, FilterStep.F3, FilterStep.F4)]
        loader = getattr(be(request), "hidden_cards", None)  # U15: optional for test backends
        hidden = list(await loader(days=days)) if loader is not None else []
        return await render(request, "elenenler.html", "elenenler", cards=cards, steps=steps, days=days, hidden=hidden)

    @app.get("/durum", response_class=HTMLResponse)
    async def status(request: Request) -> HTMLResponse:
        report = await be(request).health()
        gozcu = None
        loader = getattr(be(request), "gozcu_status", None)  # optional for backends without the Gözcü
        if loader is not None:
            try:
                gozcu = await loader()
            except Exception:  # the block is informative; Durum must always render
                log.warning("Gözcü durumu okunamadı", exc_info=True)
        return await render(request, "durum.html", "durum", report=report, snap=report.snapshot, gozcu=gozcu)

    @app.get(HEALTH_PATH)
    async def health_json(request: Request) -> JSONResponse:
        report = await be(request).health()
        payload = {"ok": report.ok, "items": [i.model_dump(mode="json") for i in report.items]}
        return JSONResponse(payload, status_code=200 if report.ok else 503)

    @app.get("/ayarlar", response_class=HTMLResponse)
    async def settings_page(request: Request, sohbet: str | None = None) -> HTMLResponse:
        chats: list[Any] = []
        if sohbet:
            entry = request.app.state.chat_lookups.get(sohbet)
            if entry is not None and (now() - entry[0]).total_seconds() <= CHAT_LOOKUP_TTL_S:
                chats = list(entry[1])
        try:  # release 1.1 profile form; the rest of Ayarlar must render anyway
            profil = await asyncio.to_thread(profile_page.form_context, ctx)
        except Exception:
            log.warning("profile form unavailable", exc_info=True)
            profil = None
        return await render(request, "ayarlar.html", "ayarlar", s=await be(request).settings_view(), chats=chats,
                            profil=profil)

    @app.post("/ayarlar/profil")
    async def settings_profile(request: Request) -> RedirectResponse:
        """Release 1.1: save every profile field (profile.yaml) and re-evaluate in the background."""
        form = await form_of(request, max_fields=profile_page.PROFILE_FORM_FIELDS)

        async def run() -> str:
            current = profile_page.profile_from_config(ctx.config)
            try:
                profile = profile_page.parse_profile_form(form, current)
            except profile_page.ProfileInputError as exc:
                raise PanelInputError(str(exc)) from None
            cli_problem = await asyncio.to_thread(profile_page.cli_choice_problem, profile, current, ctx.config.settings)
            if cli_problem:
                raise PanelInputError(cli_problem)
            if profile.mode == "server" and panel_token(ctx.config.secrets) is None:
                # server mode listens on the LAN: without a password the next start would be refused
                raise PanelInputError("Sunucu modu için önce bir panel parolası kaydedin (Ayarlar → Uzaktan erişim, en "
                                      "az 16 karakter) ya da kurulum sihirbazını çalıştırın.")
            return await profile_page.save_profile_change(ctx, profile)

        return await guarded(request, "/ayarlar#profil", run)

    @app.post("/ayarlar/bildirim")
    async def settings_preset(request: Request) -> RedirectResponse:
        form = await form_of(request)
        preset = text_field(form, "preset")

        async def run() -> str:
            errors = await be(request).set_preset(preset)
            if errors:
                raise PanelInputError("; ".join(errors))
            return f"Bildirim ön ayarı: {preset}"

        return await guarded(request, "/ayarlar", run)

    @app.post("/ayarlar/kaynak")
    async def settings_source(request: Request) -> RedirectResponse:
        form = await form_of(request)
        name, enabled = text_field(form, "kaynak"), text_field(form, "acik") == "1"

        async def run() -> str:
            errors = await be(request).set_source(name, enabled)
            if errors:
                raise PanelInputError("; ".join(errors))
            return f"Kaynak {name}: {'açık' if enabled else 'kapalı'}"

        return await guarded(request, "/ayarlar", run)

    @app.post("/ayarlar/sifirla")
    async def settings_reset(request: Request) -> RedirectResponse:
        form = await form_of(request)
        key = text_field(form, "anahtar")

        async def run() -> str:
            errors = await be(request).reset_override(key)
            return f"{key} varsayılana döndü." + (f" Uyarı: {'; '.join(errors)}" if errors else "")

        return await guarded(request, "/ayarlar", run)

    @app.post("/ayarlar/bildirim-modu")
    async def settings_telegram_policy(request: Request) -> RedirectResponse:
        """Telegram minimal mode and its opportunity filter (decisions.md U14)."""
        form = await form_of(request)

        async def run() -> str:
            errors = await be(request).save_telegram_policy(
                minimal=text_field(form, "sade") == "1",
                tiers=[str(v) for v in form.getlist("kademe")],
                min_discount_pct=text_field(form, "indirim"),
                min_confidence=text_field(form, "guven"),
                min_budget_pct=text_field(form, "butce"),
            )
            if errors:
                raise PanelInputError("; ".join(errors))
            return "Telegram bildirim ayarları kaydedildi."

        return await guarded(request, "/ayarlar#bildirim-modu", run)

    @app.post("/ayarlar/eposta")
    async def settings_imap(request: Request) -> RedirectResponse:
        form = await form_of(request)

        async def run() -> str:
            errors = await be(request).save_imap(
                user=text_field(form, "kullanici") or None,
                app_password=text_field(form, "sifre") or None,
                host=text_field(form, "sunucu") or None,
                port=text_field(form, "port") or None,
                enabled=text_field(form, "etkin") == "1",
            )
            if errors:
                raise PanelInputError("; ".join(errors))
            return "E-posta ayarları kaydedildi. E-posta okuma, uygulama yeniden başlatılınca devreye girer."

        return await guarded(request, "/ayarlar#eposta", run)

    @app.post("/ayarlar/eposta/test")
    async def settings_imap_test(request: Request) -> RedirectResponse:
        await form_of(request)
        try:
            ok, message = await be(request).imap_test()
        except Exception as exc:
            log.exception("imap test failed")
            ok, message = False, user_error_text(exc)
        return redirect(request, "/ayarlar#eposta", message, "ok" if ok else "error")

    @app.post("/ayarlar/telegram")
    async def settings_telegram(request: Request) -> RedirectResponse:
        form = await form_of(request)
        chat_raw = text_field(form, "chat_id")
        if chat_raw and not chat_raw.lstrip("-").isdigit():
            return redirect(request, "/ayarlar#telegram", "chat_id bir sayı olmalı.", "error")

        async def run() -> str:
            enabled = text_field(form, "etkin") == "1"
            errors = await be(request).save_telegram(
                token=text_field(form, "token") or None,
                chat_id=int(chat_raw) if chat_raw else None,
                enabled=enabled,
            )
            if errors:
                raise PanelInputError("; ".join(errors))
            bot = ctx.extras.get("telegram_bot")
            if bot is None:
                return "Telegram ayarları kaydedildi. Bot, uygulama (panel) çalışırken bu ayarlarla dinler."
            if getattr(bot, "running", False):
                return "Telegram ayarları kaydedildi; bot yeni ayarlarla dinliyor. Telegram'da /bugun yazıp deneyin."
            if not enabled:
                return "Telegram ayarları kaydedildi; bot kapalı."
            if not getattr(bot, "configured", True):
                return "Telegram ayarları kaydedildi ama bot başlamadı: bot token'ı veya chat_id eksik."
            if getattr(bot, "last_error", None):
                return f"Telegram ayarları kaydedildi ama bot başlamadı: {bot.last_error}"
            return "Telegram ayarları kaydedildi; bot başlatılıyor, birkaç saniye sonra Durum sayfasına bakın."

        return await guarded(request, "/ayarlar#telegram", run)

    @app.post("/ayarlar/uzaktan")
    async def settings_remote(request: Request) -> RedirectResponse:
        form = await form_of(request)

        async def run() -> str:
            errors = await be(request).save_panel_token(text_field(form, "parola"))
            if errors:
                raise PanelInputError("; ".join(errors))
            if remote_token(ctx) is not None:
                return "Panel parolası kaydedildi; açık oturumlar kapandı, yeni parolayla giriş yapın."
            return ("Panel parolası kaydedildi. Uzaktan erişim için config/settings.yaml → ui.allow_remote: true "
                    "yapıp uygulamayı yeniden başlatın.")

        return await guarded(request, "/ayarlar#uzaktan", run)

    @app.post("/ayarlar/telegram/test")
    async def settings_telegram_test(request: Request) -> RedirectResponse:
        await form_of(request)
        try:
            ok, message = await be(request).telegram_test()
        except Exception as exc:
            log.exception("telegram test failed")
            ok, message = False, user_error_text(exc)
        return redirect(request, "/ayarlar#telegram", message, "ok" if ok else "error")

    @app.post("/ayarlar/telegram/chat-bul")
    async def settings_telegram_find_chat(request: Request) -> RedirectResponse:
        form = await form_of(request)
        try:
            lookup = await be(request).find_telegram_chats(text_field(form, "token") or None)
        except Exception as exc:
            log.exception("telegram chat lookup failed")
            return redirect(request, "/ayarlar#telegram", user_error_text(exc), "error")
        saved = " Bot token'ı kaydedildi." if lookup.token_saved else ""
        if not lookup.chats:
            return redirect(request, "/ayarlar#telegram", (lookup.error or "Sohbet bulunamadı.") + saved, "error")
        lookups: OrderedDict[str, tuple[datetime, list[Any]]] = request.app.state.chat_lookups
        key = secrets.token_hex(6)
        lookups[key] = (now(), list(lookup.chats))
        while len(lookups) > MAX_CHAT_LOOKUPS:
            lookups.popitem(last=False)
        message = f"{len(lookup.chats)} sohbet bulundu; kendi sohbetinizi seçip kaydedin.{saved}"
        return redirect(request, f"/ayarlar?{urlencode({'sohbet': key})}#telegram", message)

    @app.post("/ayarlar/telegram/chat-sec")
    async def settings_telegram_pick_chat(request: Request) -> RedirectResponse:
        form = await form_of(request)
        chat_raw = text_field(form, "chat_id")
        if not chat_raw.lstrip("-").isdigit():
            return redirect(request, "/ayarlar#telegram", "Listeden bir sohbet seçin.", "error")

        async def run() -> str:
            errors = await be(request).set_telegram_chat(int(chat_raw))
            if errors:
                raise PanelInputError("; ".join(errors))
            if getattr(ctx.extras.get("telegram_bot"), "running", False):
                return f"chat_id kaydedildi ({chat_raw}); bot dinliyor. Telegram'da /bugun yazıp deneyin."
            return (f"chat_id kaydedildi ({chat_raw}). Şimdi 'Telegram etkin' kutusunu işaretleyip Kaydet'e basın; "
                    "bot hemen dinlemeye başlar.")

        return await guarded(request, "/ayarlar#telegram", run)

    # Release 1.1: first-run wizard /kurulum (re-run from Ayarlar).
    wizard_routes.register(app, ctx, render=render, form_of=form_of, redirect=redirect)

    return app


async def _save_uploads(
    uploads: Sequence[UploadFile],
    root: Path,
    *,
    max_bytes: int = MAX_UPLOAD_BYTES,
    max_files: int = MAX_UPLOAD_FILES,
) -> list[Path]:
    """Store uploaded files under ``root/<timestamp>-<rand>/`` with safe names and size limits."""
    if not uploads:
        return []
    if len(uploads) > max_files:
        raise PanelInputError(f"En fazla {max_files} dosya yüklenebilir.")
    folder = root / f"{now():%Y%m%d-%H%M%S}-{secrets.token_hex(3)}"
    saved: list[Path] = []
    for index, upload in enumerate(uploads, 1):
        name = safe_filename(upload.filename)
        if Path(name).suffix.lower() not in UPLOAD_SUFFIXES:
            raise PanelInputError(f"Desteklenmeyen dosya türü: {upload.filename} (görsel, PDF, TXT, JSON veya HTML)")
        folder.mkdir(parents=True, exist_ok=True)
        target = folder / f"{index:02d}_{name}"
        size = 0
        with target.open("wb") as out:
            while chunk := await upload.read(1 << 20):
                size += len(chunk)
                if size > max_bytes:
                    out.close()
                    target.unlink(missing_ok=True)
                    raise PanelInputError(f"{upload.filename}: dosya {max_bytes // (1024 * 1024)} MB sınırını aşıyor.")
                out.write(chunk)
        saved.append(target)
    return saved
