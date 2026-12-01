"""Gözcü HTTP transport (release 1.1, docs/release/CONTRACT-1.1.md section 4). Owner: C.

The Chrome extension (1.5.0, "Uygulama bağlantısı" in its popup) can talk to the app over HTTP
instead of the downloads folder + sync script:

- ``GET  /api/gozcu/ping``      -> ``{app, version, mode, platforms, active_hours, days}``: the
  extension tests the link and learns its refresh window;
- ``POST /api/gozcu/capture``   -> multipart ``meta.json`` + the capture's files, exactly the folder
  format of ``extension/FORMAT.md``; written atomically as ``<watch_dir>/<capture-id>/`` (a hidden
  temp folder next to it, ``meta.json`` last, then one rename), so the existing folder watcher
  (:mod:`kelepir.ingest.watch_folder`) ingests it like a downloaded capture;
- ``GET  /api/gozcu/istekler``  -> the request file :mod:`kelepir.notify.istek` writes
  (``kelepir-istek/1``); 404 while there is none (the extension then forgets nothing);
- ``GET  /api/gozcu/whitelist`` -> ``{format: "kelepir-whitelist/1", rev, whitelist}``: the Gözcü's
  model list of the running configuration (:mod:`kelepir.config.gozcu_whitelist`: the profile's
  favourites / makes / risky choices, the effective price band, km and year limits), the same data
  ``extension/lib/models-whitelist.js`` bakes in for the owner. The ping carries ``whitelist_rev``
  so the extension (1.5.1) fetches the list again only when it changed.

Every call needs the header ``X-Kelepir-Token: <gozcu_token>`` (data/secrets.yaml, compared with
:func:`hmac.compare_digest`); without a configured token (or one shorter than
:data:`MIN_TOKEN_LEN`) the API is off (403, Turkish message). Wrong tokens are rate limited per
client address. These routes are exempt from the panel's session, loopback-client and same-origin
POST checks (:class:`kelepir.ui.app.PanelGuard` asks :func:`is_gozcu_api`); the Host check and the
declared, capped request size still apply. The API never proxies or fetches anything.

:func:`rotate_gozcu_token` (and :func:`write_gozcu_token` for code without a live context, e.g. a
first-run wizard) generates and stores a new pairing code.
"""

from __future__ import annotations

import asyncio
import contextlib
import hmac
import ipaddress
import json
import logging
import os
import re
import secrets
import shutil
import sys
import time
from collections.abc import Iterable, Mapping
from pathlib import Path
from typing import IO, Any

import yaml
from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse
from starlette.datastructures import UploadFile
from starlette.exceptions import HTTPException as StarletteHTTPException
from starlette.formparsers import MultiPartException

from kelepir import __version__
from kelepir.config.gozcu_whitelist import FORMAT as WHITELIST_FORMAT
from kelepir.config.gozcu_whitelist import whitelist_for_config, whitelist_rev
from kelepir.config.loader import load_secrets, secrets_file_is_external
from kelepir.config.settings import Secrets
from kelepir.core.context import AppContext
from kelepir.core.errors import KelepirError
from kelepir.notify.istek import FILE_FORMAT as REQUEST_FORMAT
from kelepir.notify.istek import request_file_path
from kelepir.ui.auth import LoginLimiter

log = logging.getLogger(__name__)

PREFIX = "/api/gozcu"
PING_PATH = f"{PREFIX}/ping"
CAPTURE_PATH = f"{PREFIX}/capture"
REQUESTS_PATH = f"{PREFIX}/istekler"
WHITELIST_PATH = f"{PREFIX}/whitelist"
TOKEN_HEADER = "X-Kelepir-Token"
SECRET_KEY = "gozcu_token"
MIN_TOKEN_LEN = 24
TOKEN_BYTES = 24  # secrets.token_urlsafe(24) -> 32 url-safe characters

# Limits of one capture (CONTRACT-1.1 section 4). A manual listing capture has at most
# sayfa.txt + 10 screenshots + 15 photos + 3 PDFs + meta.json = 30 files.
MAX_FILES = 30
MAX_FILE_BYTES = 15 * 1024 * 1024
MAX_TOTAL_BYTES = 60 * 1024 * 1024
MULTIPART_OVERHEAD = 1024 * 1024  # boundaries and part headers on top of the files
MAX_REQUEST_BODY = MAX_TOTAL_BYTES + MULTIPART_OVERHEAD

CAPTURE_SCHEMA = "kelepir-capture/1"
META_NAME = "meta.json"
# meta.json keys, always all of them (extension/FORMAT.md "meta.json").
META_KEYS = ("schema", "capture_id", "url", "site", "listing_id", "title", "captured_at", "note", "files",
             "report_links", "json_ld", "og", "errors", "extension_version")
_PHOTO_EXT = r"(?:jpg|png|webp|gif|avif|bmp|heic|heif)"
# File names of extension/FORMAT.md (no " (1)" variants: those come only from Chrome's downloads).
SAFE_NAME_RE = re.compile(
    r"^(?:sayfa\.txt"
    r"|ekran-\d{2}\.jpg"
    rf"|foto-\d{{2}}\.{_PHOTO_EXT}"  # listing photos 01-15, Gözcü page screenshots 91-99
    rf"|foto-[A-Za-z0-9_-]{{1,60}}\.{_PHOTO_EXT}"  # Gözcü row thumbnails foto-<listing id>
    r"|ekspertiz-[1-9]\.pdf"
    r"|rows\.json"
    r"|gozcu-durum\.json"
    r"|meta\.json)$"
)
# <yyyyMMdd-HHmmss>_<site>[_<listing id>], at most 80 characters (FORMAT.md "Folder and files").
CAPTURE_ID_RE = re.compile(r"^\d{8}-\d{6}_[a-z0-9-]{1,40}(?:_[A-Za-z0-9-]{1,60})?$")
CAPTURE_ID_MAX = 80
TEMP_PREFIX = ".gozcu-"  # hidden: the folder watcher skips dot folders
TEMP_SUFFIX = ".tmp"
STALE_TEMP_S = 3600.0
_HOURS_RE = re.compile(r"^\s*(\d{1,2}:\d{2})\s*[-–]\s*(\d{1,2}:\d{2})\s*$")
ALL_DAYS = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")
# app_state key of the last successful ping/capture ({at, kind, ping_at, capture_at, client}); release
# 1.1 wizard 'Gözcü bağlandı mı?'.
STATE_LAST_SEEN = "gozcu_api_last_seen"
SEEN_WRITE_S = 20.0

MSG_DISABLED = ("Gözcü bağlantısı kapalı: uygulamada eşleşme kodu yok (kurulum sihirbazı ya da Ayarlar → "
                "Gözcü bağlantısı → yeni kod üret).")
MSG_BAD_TOKEN = "Eşleşme kodu yanlış. Uygulamadaki kodu eklentiye yeniden girin."
MSG_LIMITED = "Çok fazla yanlış eşleşme kodu denendi; 10 dakika sonra tekrar deneyin."
MSG_NO_REQUESTS = "İstek dosyası yok (uygulama henüz Gözcü'den bir ilan istemedi)."
MSG_BAD_REQUESTS = "İstek dosyası okunamadı."
MSG_NO_WHITELIST = "Model listesi hazırlanamadı; eklenti kendi listesini kullanır."

router = APIRouter()


# --------------------------------------------------------------------------- helpers


class CaptureRejected(Exception):
    """A capture upload that does not match extension/FORMAT.md (Turkish ``message``)."""

    def __init__(self, status: int, message: str) -> None:
        super().__init__(message)
        self.status = status
        self.message = message


def is_gozcu_api(path: str) -> bool:
    """True for the paths of this router (exempt from the panel session/origin checks)."""
    return path == PREFIX or path.startswith(PREFIX + "/")


def _secret_text(raw: Any) -> str:
    if raw is None:
        return ""
    getter = getattr(raw, "get_secret_value", None)
    return (getter() if callable(getter) else str(raw)).strip()


def gozcu_token(secrets_obj: object) -> str | None:
    """The configured pairing code (``gozcu_token`` in data/secrets.yaml), or None when it is
    missing or shorter than :data:`MIN_TOKEN_LEN` (the API is off then). Read duck-typed."""
    value = _secret_text(getattr(secrets_obj, SECRET_KEY, None))
    return value if len(value) >= MIN_TOKEN_LEN else None


def generate_gozcu_token() -> str:
    """A new random pairing code: 32 url-safe characters."""
    return secrets.token_urlsafe(TOKEN_BYTES)


def set_top_level_scalar(text: str, key: str, value: str) -> str:
    """Set a top-level ``key: "value"`` line in a YAML text (comments and the rest kept)."""
    pattern = re.compile(rf"^{re.escape(key)}(\s*:\s*)(.*?)(\s+#.*)?$")
    lines = text.splitlines(keepends=True)
    for index, line in enumerate(lines):
        body = line.rstrip("\r\n")
        match = pattern.match(body)
        if match:
            ending = line[len(body):] or "\n"
            lines[index] = f"{key}{match.group(1)}{json.dumps(value)}{match.group(3) or ''}{ending}"
            return "".join(lines)
    if lines and not lines[-1].endswith("\n"):
        lines[-1] += "\n"
    lines.append(f"{key}: {json.dumps(value)}\n")
    return "".join(lines)


def write_gozcu_token(secrets_path: Path, token: str | None = None) -> str:
    """Write ``gozcu_token`` into the secrets file (atomic; comments kept; the file is created when
    missing) and return it. A new random code is generated when ``token`` is None. Raises
    :class:`KelepirError` (Turkish) when the code is too short or the file cannot be written;
    the value is never logged."""
    value = (token if token is not None else generate_gozcu_token()).strip()
    if len(value) < MIN_TOKEN_LEN or not re.fullmatch(r"[A-Za-z0-9_-]+", value):
        raise KelepirError(f"Eşleşme kodu en az {MIN_TOKEN_LEN} harf/rakam (- ve _ olabilir) olmalı.")
    path = Path(secrets_path)
    try:
        original = path.read_text(encoding="utf-8") if path.exists() else ""
    except OSError:
        raise KelepirError("data/secrets.yaml okunamadı; dosyayı kontrol edin.") from None
    updated = set_top_level_scalar(original, SECRET_KEY, value)
    try:
        Secrets.model_validate(yaml.safe_load(updated) or {})
    except Exception:
        raise KelepirError("data/secrets.yaml geçersiz olduğu için eşleşme kodu kaydedilemedi.") from None
    tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp.write_text(updated, encoding="utf-8")
        if sys.platform != "win32":
            mode = path.stat().st_mode & 0o777 if path.exists() else 0o600
            with contextlib.suppress(OSError):
                os.chmod(tmp, mode or 0o600)
        os.replace(tmp, path)
    except OSError:
        with contextlib.suppress(OSError):
            tmp.unlink()
        raise KelepirError("data/secrets.yaml yazılamadı (dosya açık ya da izin yok olabilir).") from None
    return value


async def rotate_gozcu_token(ctx: AppContext, token: str | None = None) -> str:
    """Generate (or set) the Gözcü pairing code, store it in data/secrets.yaml and apply it to the
    running app at once (the old code stops working). Returns the new code for the wizard /
    Ayarlar page to show; raises :class:`KelepirError` (Turkish) on failure."""
    from kelepir.notify.actions import replace_config  # noqa: PLC0415 - keeps ui.api_gozcu light

    paths = ctx.config.paths
    if secrets_file_is_external(paths):
        raise KelepirError("Gizli bilgiler KELEPIR_SECRETS_FILE ile dışarıdan yönetiliyor; eşleşme kodunu o "
                           "dosyaya (gozcu_token) siz yazın.")
    value = await asyncio.to_thread(write_gozcu_token, paths.secrets_path, token)
    replace_config(ctx, secrets=await asyncio.to_thread(load_secrets, paths.secrets_path))
    log.info("gozcu api: a new pairing code was stored")
    return value


def _is_loopback(host: str) -> bool:
    text = (host or "").strip().lower().strip("[]")
    if text in ("localhost", "localhost."):
        return True
    try:
        ip = ipaddress.ip_address(text.split("%", 1)[0])
    except ValueError:
        return False
    return bool((getattr(ip, "ipv4_mapped", None) or ip).is_loopback)


def _profile_of(ctx: AppContext) -> Any:
    """The user's profile (workstream A, ``kelepir.config.profile``) when that module and the file
    exist; None otherwise (no profile = today's behaviour)."""
    try:
        from kelepir.config import profile as profile_mod  # type: ignore[attr-defined]  # noqa: PLC0415
    except ImportError:
        return None
    path = Path(ctx.config.paths.data_dir) / "profile.yaml"
    loader = getattr(profile_mod, "load_profile", None)
    if loader is None or not path.exists():
        return None
    try:
        return loader(path)
    except Exception:  # a broken profile must not break the Gözcü link
        log.warning("gozcu api: profile unreadable", exc_info=True)
        return None


# Single-slot cache of the model list: (the ConfigBundle it was built from, the answer). A new bundle
# (profile saved, Ayarlar override, token rotation) is a different object, so the list is rebuilt.
_whitelist_cache: tuple[object, dict[str, Any]] | None = None


def whitelist_payload(ctx: AppContext) -> dict[str, Any] | None:
    """The answer of ``GET /api/gozcu/whitelist``: ``{format, rev, whitelist}`` for the running
    configuration (cached per config bundle); None when it cannot be built (logged)."""
    global _whitelist_cache
    config = ctx.config
    cached = _whitelist_cache
    if cached is not None and cached[0] is config:
        return cached[1]
    try:
        data = whitelist_for_config(config)
    except Exception:  # noqa: BLE001 - the extension keeps its own list then
        log.warning("gozcu api: model list could not be built", exc_info=True)
        return None
    payload = {"format": WHITELIST_FORMAT, "rev": whitelist_rev(data), "whitelist": data}
    _whitelist_cache = (config, payload)
    return payload


def ping_payload(ctx: AppContext) -> dict[str, Any]:
    """The answer of ``GET /api/gozcu/ping`` (nothing secret). ``whitelist_rev``: content hash of the
    model list (``GET /api/gozcu/whitelist``), None when it cannot be built."""
    settings = ctx.config.settings
    profile = _profile_of(ctx)
    mode = str(getattr(profile, "mode", "") or "")
    if mode not in ("local", "server"):
        mode = "local" if _is_loopback(str(settings.ui.host)) else "server"
    match = _HOURS_RE.match(str(settings.gozcu.active_hours))
    start, end = (match.group(1), match.group(2)) if match else ("07:00", "24:00")
    start, end = (f"{int(t.split(':')[0]):02d}:{t.split(':')[1]}" for t in (start, end))
    days = list(ALL_DAYS)
    schedule = getattr(profile, "schedule", None)
    profile_days = getattr(schedule, "days", None)
    if isinstance(profile_days, Iterable) and not isinstance(profile_days, str | bytes):
        picked = [str(d).lower() for d in profile_days if str(d).lower() in ALL_DAYS]
        if picked:
            days = picked
    whitelist = whitelist_payload(ctx)
    return {
        "app": "kelepir-radar",
        "version": __version__,
        "mode": mode,
        "platforms": list(settings.gozcu.sites),
        "active_hours": {"start": start, "end": end},
        "days": days,
        "whitelist_rev": whitelist["rev"] if whitelist else None,
    }


def _json(data: Mapping[str, Any], status: int = 200) -> JSONResponse:
    return JSONResponse(dict(data), status_code=status, headers={"Cache-Control": "no-store"})


def _client_key(request: Request) -> str:
    return request.client.host if request.client is not None else "?"


def _limiter(request: Request) -> LoginLimiter:
    limiter = getattr(request.app.state, "gozcu_limiter", None)
    if limiter is None:
        limiter = LoginLimiter()
        request.app.state.gozcu_limiter = limiter
    return limiter


def check_token(request: Request) -> JSONResponse | None:
    """The refusal for a request without the right ``X-Kelepir-Token`` (None = allowed)."""
    ctx: AppContext = request.app.state.ctx
    expected = gozcu_token(ctx.config.secrets)
    if expected is None:
        return _json({"detail": MSG_DISABLED}, 403)
    limiter = _limiter(request)
    key = _client_key(request)
    if limiter.blocked(key):
        return _json({"detail": MSG_LIMITED}, 429)
    given = (request.headers.get(TOKEN_HEADER) or "").strip()
    if not given or not hmac.compare_digest(given.encode("utf-8"), expected.encode("utf-8")):
        limiter.failed(key)
        log.warning("gozcu api: wrong pairing code from %s", key)
        return _json({"detail": MSG_BAD_TOKEN}, 401)
    limiter.succeeded(key)
    return None


# --------------------------------------------------------------------------- capture validation


def _size_of(stream: IO[bytes]) -> int:
    stream.seek(0, os.SEEK_END)
    size = stream.tell()
    stream.seek(0)
    return size


def validate_capture(meta_bytes: bytes, sizes: Mapping[str, int]) -> dict[str, Any]:
    """Check one upload against extension/FORMAT.md; returns the parsed meta.json.

    ``sizes`` maps every uploaded file name (meta.json included) to its size. Raises
    :class:`CaptureRejected` (Turkish message) for anything else."""
    if META_NAME not in sizes:
        raise CaptureRejected(400, "meta.json eksik.")
    if len(sizes) > MAX_FILES:
        raise CaptureRejected(413, f"Bir yakalamada en çok {MAX_FILES} dosya olabilir.")
    for name, size in sizes.items():
        if not SAFE_NAME_RE.fullmatch(name):
            raise CaptureRejected(400, f"Geçersiz dosya adı: {name[:80]!r} (extension/FORMAT.md).")
        if size > MAX_FILE_BYTES:
            raise CaptureRejected(413, f"{name} çok büyük (dosya başına en çok {MAX_FILE_BYTES // (1024 * 1024)} MB).")
    if sum(sizes.values()) > MAX_TOTAL_BYTES:
        raise CaptureRejected(413, f"Yakalama çok büyük (en çok {MAX_TOTAL_BYTES // (1024 * 1024)} MB).")
    try:
        meta = json.loads(meta_bytes.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        raise CaptureRejected(400, "meta.json okunamadı (geçerli UTF-8 JSON değil).") from None
    if not isinstance(meta, dict) or meta.get("schema") != CAPTURE_SCHEMA:
        raise CaptureRejected(400, f"meta.json şeması {CAPTURE_SCHEMA} değil.")
    missing = [k for k in META_KEYS if k not in meta]
    if missing:
        raise CaptureRejected(400, "meta.json alanları eksik: " + ", ".join(missing))
    capture_id = meta.get("capture_id")
    if not isinstance(capture_id, str) or len(capture_id) > CAPTURE_ID_MAX or not CAPTURE_ID_RE.fullmatch(capture_id):
        raise CaptureRejected(400, "meta.json capture_id geçersiz (yyyyMMdd-HHmmss_<site>[_<ilan no>]).")
    files = meta.get("files")
    if not isinstance(files, list) or not all(isinstance(f, dict) and isinstance(f.get("name"), str) for f in files):
        raise CaptureRejected(400, "meta.json files listesi geçersiz.")
    listed = [f["name"] for f in files]
    uploaded = sorted(n for n in sizes if n != META_NAME)
    if len(set(listed)) != len(listed) or sorted(listed) != uploaded:
        raise CaptureRejected(400, "Gönderilen dosyalar meta.json files listesiyle aynı değil.")
    return meta


# --------------------------------------------------------------------------- atomic write


def _remove_stale_temps(watch_dir: Path, now_ts: float) -> None:
    """Temp folders a crash left behind (older than an hour)."""
    with contextlib.suppress(OSError):
        for entry in watch_dir.iterdir():
            if entry.name.startswith(TEMP_PREFIX) and entry.name.endswith(TEMP_SUFFIX) and entry.is_dir():
                with contextlib.suppress(OSError):
                    if now_ts - entry.stat().st_mtime > STALE_TEMP_S:
                        shutil.rmtree(entry, ignore_errors=True)


def write_capture(watch_dir: Path, capture_id: str, files: list[tuple[str, IO[bytes]]], meta_bytes: bytes) -> Path:
    """Write ``files`` and then ``meta.json`` into a hidden temp folder inside ``watch_dir`` and
    rename it to ``<watch_dir>/<capture_id>`` (one atomic step for the folder watcher).

    Raises :class:`FileExistsError` when that capture folder already exists."""
    watch_dir = Path(watch_dir)
    watch_dir.mkdir(parents=True, exist_ok=True)
    _remove_stale_temps(watch_dir, time.time())
    final = watch_dir / capture_id
    if final.exists():
        raise FileExistsError(str(final))
    tmp = watch_dir / f"{TEMP_PREFIX}{capture_id}-{secrets.token_hex(4)}{TEMP_SUFFIX}"
    tmp.mkdir()
    try:
        for name, stream in files:
            stream.seek(0)
            with (tmp / name).open("wb") as out:
                shutil.copyfileobj(stream, out, 1024 * 1024)
        (tmp / META_NAME).write_bytes(meta_bytes)  # last: the completion marker
        if final.exists():
            raise FileExistsError(str(final))
        os.rename(tmp, final)
    except BaseException:
        shutil.rmtree(tmp, ignore_errors=True)
        raise
    return final


def _write_lock(request: Request) -> asyncio.Lock:
    lock = getattr(request.app.state, "gozcu_write_lock", None)
    if lock is None:
        lock = asyncio.Lock()
        request.app.state.gozcu_write_lock = lock
    return lock


# --------------------------------------------------------------------------- routes


async def mark_seen(request: Request, what: str) -> None:
    """Remember the last successful call (``app_state`` :data:`STATE_LAST_SEEN`) for the wizard's
    'Gözcü bağlandı mı?' and Durum; written at most every :data:`SEEN_WRITE_S` seconds per kind.
    Best effort: a DB problem never fails the API call."""
    ctx: AppContext = request.app.state.ctx
    marks = getattr(request.app.state, "gozcu_seen_marks", None)
    if marks is None:
        marks = {}
        request.app.state.gozcu_seen_marks = marks
    now_ts = time.monotonic()
    if now_ts - marks.get(what, -SEEN_WRITE_S) < SEEN_WRITE_S:
        return
    marks[what] = now_ts
    from kelepir.core.timeutil import now, to_db  # noqa: PLC0415
    from kelepir.db import repo  # noqa: PLC0415

    try:
        state = await repo.get_state(ctx.db, STATE_LAST_SEEN) or {}
        if not isinstance(state, dict):
            state = {}
        state.update({"at": to_db(now()), "kind": what, f"{what}_at": to_db(now()),
                      "client": _client_key(request)})
        await repo.set_state(ctx.db, STATE_LAST_SEEN, state)
    except Exception:  # noqa: BLE001
        log.debug("gozcu api: last-seen state not written", exc_info=True)


@router.get(PING_PATH)
async def gozcu_ping(request: Request) -> JSONResponse:
    refusal = check_token(request)
    if refusal is not None:
        return refusal
    await mark_seen(request, "ping")
    ctx: AppContext = request.app.state.ctx
    await asyncio.to_thread(whitelist_payload, ctx)  # builds (and caches) the list off the event loop
    return _json(ping_payload(ctx))


@router.get(WHITELIST_PATH)
async def gozcu_whitelist(request: Request) -> JSONResponse:
    refusal = check_token(request)
    if refusal is not None:
        return refusal
    payload = await asyncio.to_thread(whitelist_payload, request.app.state.ctx)
    if payload is None:
        return _json({"detail": MSG_NO_WHITELIST}, 503)
    return _json(payload)


@router.get(REQUESTS_PATH)
async def gozcu_requests(request: Request) -> JSONResponse:
    refusal = check_token(request)
    if refusal is not None:
        return refusal
    ctx: AppContext = request.app.state.ctx
    path = request_file_path(ctx.config.paths.watch_dir)

    def read() -> Any:
        return json.loads(path.read_text(encoding="utf-8"))

    try:
        data = await asyncio.to_thread(read)
    except FileNotFoundError:
        return _json({"detail": MSG_NO_REQUESTS}, 404)
    except (OSError, ValueError):
        log.warning("gozcu api: request file unreadable", exc_info=True)
        return _json({"detail": MSG_BAD_REQUESTS}, 503)
    if not isinstance(data, dict) or data.get("format") != REQUEST_FORMAT:
        return _json({"detail": MSG_BAD_REQUESTS}, 503)
    return _json(data)


@router.post(CAPTURE_PATH)
async def gozcu_capture(request: Request) -> JSONResponse:
    refusal = check_token(request)
    if refusal is not None:
        return refusal
    ctx: AppContext = request.app.state.ctx
    try:
        form = await request.form(max_files=MAX_FILES + 1, max_fields=MAX_FILES + 1, max_part_size=1024 * 1024)
    except (StarletteHTTPException, MultiPartException) as exc:
        log.info("gozcu api: capture form rejected: %s", getattr(exc, "detail", None) or getattr(exc, "message", ""))
        return _json({"detail": f"Yakalama formu hatalı ya da çok büyük (en çok {MAX_FILES} dosya)."}, 400)
    try:
        uploads: dict[str, UploadFile] = {}
        for _field, value in form.multi_items():
            if not isinstance(value, UploadFile):
                raise CaptureRejected(400, "Yakalama yalnız dosyalardan oluşmalı (meta.json + dosyalar).")
            name = str(value.filename or "")
            if name.lower() in {n.lower() for n in uploads}:
                raise CaptureRejected(400, f"Aynı dosya iki kez gönderildi: {name[:80]!r}.")
            uploads[name] = value
        sizes = {name: _size_of(upload.file) for name, upload in uploads.items()}
        meta_bytes = uploads[META_NAME].file.read() if META_NAME in uploads else b""
        meta = validate_capture(meta_bytes, sizes)
        capture_id = str(meta["capture_id"])
        order = [str(f["name"]) for f in meta["files"]]  # the extension's write order
        files = [(name, uploads[name].file) for name in order]
        async with _write_lock(request):
            folder = await asyncio.to_thread(write_capture, ctx.config.paths.watch_dir, capture_id, files, meta_bytes)
    except CaptureRejected as exc:
        log.info("gozcu api: capture rejected (%s): %s", exc.status, exc.message)
        return _json({"detail": exc.message}, exc.status)
    except FileExistsError:
        return _json({"ok": True, "duplicate": True, "detail": "Bu yakalama zaten alınmış."}, 409)
    finally:
        await form.close()
    log.info("gozcu api: capture %s saved (%d files)", folder.name, len(files) + 1)
    await mark_seen(request, "capture")
    return _json({"ok": True, "capture_id": capture_id, "files": len(files) + 1}, 201)
