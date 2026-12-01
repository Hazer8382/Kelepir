"""Gözcü HTTP transport (release 1.1, docs/release/CONTRACT-1.1.md section 4; kelepir.ui.api_gozcu).

- X-Kelepir-Token against secrets.yaml gozcu_token (no token = API off, 403 Turkish; wrong = 401;
  repeated wrong codes = 429);
- no panel session / same-origin / loopback-client check for /api/gozcu/*, the rest of the panel
  keeps them; Host and the size cap still apply;
- POST /api/gozcu/capture: FORMAT.md names only, limits, atomic folder (hidden temp + rename,
  meta.json last), duplicates, and the folder watcher ingests the result;
- GET /api/gozcu/istekler: the request file of kelepir.notify.istek;
- token helper (rotate/write) and the panel_password binding.
"""

from __future__ import annotations

import json
import os
import warnings
from pathlib import Path
from typing import Any

import pytest
from helpers_ui import make_config

with warnings.catch_warnings():
    warnings.simplefilter("ignore", UserWarning)
    from fastapi.testclient import TestClient

from kelepir.config.loader import load_secrets
from kelepir.config.settings import ResolvedPaths, Secrets, Settings
from kelepir.core.context import AppContext
from kelepir.core.errors import KelepirError
from kelepir.core.models import ProcessResult, RawInput
from kelepir.ingest.watch_folder import FolderWatcher, ensure_folders
from kelepir.notify.istek import FILE_FORMAT, request_file_path
from kelepir.ui import api_gozcu
from kelepir.ui.api_gozcu import (
    CAPTURE_PATH,
    MAX_FILE_BYTES,
    MAX_TOTAL_BYTES,
    PING_PATH,
    REQUESTS_PATH,
    CaptureRejected,
    gozcu_token,
    rotate_gozcu_token,
    validate_capture,
    write_capture,
    write_gozcu_token,
)
from kelepir.ui.app import check_bind_host, create_app, max_request_bytes, panel_token
from kelepir.ui.auth import configured_token

BASE = "http://127.0.0.1:8765"
LOCAL = ("127.0.0.1", 50000)
LAN = ("192.168.1.20", 50000)
TOKEN = "gozcu-pairing-code-0123456789abcdef"
PANEL = "panel-password-0123456789"
URL = "https://www.sahibinden.com/ilan/vasita-otomobil-toyota-corolla-1-8-hybrid-dream-1310352887/detay"
CAPTURE_ID = "20261201-101500_sahibinden_1310352887"
PAGE = (f"URL: {URL}\nBaşlık: Corolla\nYakalama zamanı: 2026-12-01T10:15:00+03:00\nKullanıcı notu: -\n"
        "Site: sahibinden\nİlan no: 1310352887\nSayfa türü: ilan\n\n--- SAYFA METNİ ---\nToyota Corolla\n1.199.000 TL\n")
JPEG = b"\xff\xd8\xff\xe0" + b"jpeg" * 50


def secrets_for(*, token: str | None = TOKEN, panel: str | None = None) -> Secrets:
    data: dict[str, Any] = {}
    if token is not None:
        data["gozcu_token"] = token
    if panel is not None:
        data["panel_password"] = panel
    return Secrets.model_validate(data)


def ctx_for(settings: Settings, paths: ResolvedPaths, *, secrets: Secrets | None = None, remote: bool = False,
            host: str | None = None) -> AppContext:
    ui_update: dict[str, Any] = {"allow_remote": remote}
    if host is not None:
        ui_update["host"] = host
    custom = settings.model_copy(update={"ui": settings.ui.model_copy(update=ui_update)})
    return AppContext(config=make_config(custom, paths, secrets=secrets or secrets_for()), db=None, http=None)  # type: ignore[arg-type]


def client_for(ctx: AppContext, *, client: tuple[str, int] = LOCAL, bind_host: str | None = None) -> TestClient:
    app = create_app(ctx, backend=object(), bind_host=bind_host)
    return TestClient(app, base_url=BASE, client=client)


def auth(token: str = TOKEN) -> dict[str, str]:
    return {"X-Kelepir-Token": token}


def meta_for(listed: list[tuple[str, str, int]], **overrides: Any) -> bytes:
    data: dict[str, Any] = {
        "schema": "kelepir-capture/1", "capture_id": CAPTURE_ID, "url": URL, "site": "sahibinden",
        "listing_id": "1310352887", "title": "Corolla", "captured_at": "2026-12-01T10:15:00+03:00", "note": "",
        "files": [{"name": n, "kind": k, "bytes": b} for n, k, b in listed], "report_links": [], "json_ld": [], "og": {},
        "errors": [], "extension_version": "1.5.0",
    }
    data.update(overrides)
    return json.dumps(data, ensure_ascii=False).encode("utf-8")


def capture_parts(extra: list[tuple[str, bytes]] | None = None, **meta_overrides: Any) -> list[tuple[str, tuple[str, bytes, str]]]:
    body = [("sayfa.txt", PAGE.encode("utf-8")), ("ekran-01.jpg", JPEG), ("foto-01.webp", JPEG)]
    body += extra or []
    kinds = {"txt": "text", "jpg": "screenshot", "webp": "photo", "pdf": "pdf", "json": "data"}
    meta = meta_for([(n, kinds.get(n.rsplit(".", 1)[-1], "photo"), len(b)) for n, b in body], **meta_overrides)
    return [("files", (n, b, "application/octet-stream")) for n, b in body] + [("files", ("meta.json", meta, "application/json"))]


@pytest.fixture
def watch(paths: ResolvedPaths) -> Path:
    return Path(paths.watch_dir)


# --------------------------------------------------------------------------- auth


def test_no_token_configured_means_the_api_is_off(settings: Settings, paths: ResolvedPaths) -> None:
    for secrets in (Secrets(), secrets_for(token=""), secrets_for(token="too-short-123")):
        with client_for(ctx_for(settings, paths, secrets=secrets)) as client:
            for response in (client.get(PING_PATH, headers=auth()), client.post(CAPTURE_PATH, headers=auth(), files=capture_parts()),
                             client.get(REQUESTS_PATH, headers=auth())):
                assert response.status_code == 403
                assert "eşleşme kodu yok" in response.json()["detail"]
    assert Secrets.model_validate({"gozcu_token": ""}).gozcu_token is None  # blank = not set


def test_ping_needs_the_right_token_and_tells_the_schedule(settings: Settings, paths: ResolvedPaths) -> None:
    with client_for(ctx_for(settings, paths)) as client:
        assert client.get(PING_PATH).status_code == 401
        wrong = client.get(PING_PATH, headers=auth("x" * 40))
        assert wrong.status_code == 401 and "yanlış" in wrong.json()["detail"]
        ok = client.get(PING_PATH, headers=auth())
    assert ok.status_code == 200 and ok.headers["cache-control"] == "no-store"
    data = ok.json()
    assert data["app"] == "kelepir-radar" and data["mode"] == "local"
    assert data["platforms"] == list(settings.gozcu.sites)
    start, end = settings.gozcu.active_hours.split("-")
    assert data["active_hours"] == {"start": start.strip(), "end": end.strip()}
    assert data["days"] == ["mon", "tue", "wed", "thu", "fri", "sat", "sun"]
    assert set(data) == {"app", "version", "mode", "platforms", "active_hours", "days", "whitelist_rev"}
    assert isinstance(data["whitelist_rev"], str) and len(data["whitelist_rev"]) == 16  # extension 1.5.1


def test_repeated_wrong_codes_are_limited(settings: Settings, paths: ResolvedPaths) -> None:
    with client_for(ctx_for(settings, paths)) as client:
        for _ in range(8):
            assert client.get(PING_PATH, headers=auth("y" * 32)).status_code == 401
        limited = client.get(PING_PATH, headers=auth())
    assert limited.status_code == 429 and "10 dakika" in limited.json()["detail"]


def test_gozcu_api_skips_the_panel_session_and_origin_checks_only(settings: Settings, paths: ResolvedPaths,
                                                                   watch: Path) -> None:
    # Server mode: every panel request needs a session; the Gözcü on the LAN has only its pairing code.
    ctx = ctx_for(settings, paths, secrets=secrets_for(panel=PANEL), remote=True)
    with client_for(ctx, client=LAN, bind_host="0.0.0.0") as lan:
        assert lan.get(PING_PATH, headers=auth()).status_code == 200
        created = lan.post(CAPTURE_PATH, headers={**auth(), "Origin": "chrome-extension://abcdefghijklmnop"},
                           files=capture_parts())
        assert created.status_code == 201, created.text
        assert lan.get("/", follow_redirects=False).status_code == 303  # the panel itself: login first
        assert lan.post("/ilan/1/not", headers=auth(), data={"x": "1"}).status_code == 401
    assert (watch / CAPTURE_ID / "meta.json").is_file()
    # Local mode: a POST without Origin/Sec-Fetch-Site is refused for the panel, accepted here.
    with client_for(ctx_for(settings, paths)) as local:
        assert local.post("/ilan/1/not", data={"x": "1"}).status_code == 403
        dup = local.post(CAPTURE_PATH, headers=auth(), files=capture_parts())
    assert dup.status_code == 409 and dup.json()["ok"] is True and dup.json()["duplicate"] is True


def test_capture_size_is_declared_and_capped_before_parsing(settings: Settings, paths: ResolvedPaths) -> None:
    ctx = ctx_for(settings, paths)
    assert max_request_bytes(ctx, CAPTURE_PATH) == MAX_TOTAL_BYTES + api_gozcu.MULTIPART_OVERHEAD
    with client_for(ctx) as client:
        huge = client.post(CAPTURE_PATH, headers={**auth(), "Content-Length": str(MAX_TOTAL_BYTES * 2),
                                                  "Content-Type": "multipart/form-data; boundary=x"}, content=b"")
        assert huge.status_code == 413


# --------------------------------------------------------------------------- capture


def test_capture_is_written_atomically_into_the_watch_folder(settings: Settings, paths: ResolvedPaths, watch: Path,
                                                             monkeypatch: pytest.MonkeyPatch) -> None:
    renames: list[tuple[set[str], bool]] = []
    real_rename = os.rename

    def spy(src: Any, dst: Any) -> None:
        src_path, dst_path = Path(src), Path(dst)
        assert src_path.parent == dst_path.parent == watch and src_path.name.startswith(".gozcu-")
        renames.append(({p.name for p in src_path.iterdir()}, dst_path.exists()))
        real_rename(src, dst)

    monkeypatch.setattr(api_gozcu.os, "rename", spy)
    with client_for(ctx_for(settings, paths)) as client:
        response = client.post(CAPTURE_PATH, headers=auth(), files=capture_parts())
    assert response.status_code == 201 and response.json() == {"ok": True, "capture_id": CAPTURE_ID, "files": 4}
    assert renames == [({"sayfa.txt", "ekran-01.jpg", "foto-01.webp", "meta.json"}, False)]
    folder = watch / CAPTURE_ID
    assert sorted(p.name for p in folder.iterdir()) == ["ekran-01.jpg", "foto-01.webp", "meta.json", "sayfa.txt"]
    assert (folder / "sayfa.txt").read_text(encoding="utf-8") == PAGE and (folder / "ekran-01.jpg").read_bytes() == JPEG
    assert not [p for p in watch.iterdir() if p.name.startswith(".")]  # no temp folder left


def test_a_failed_write_leaves_nothing_behind(paths: ResolvedPaths, watch: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import io

    def broken(*_args: Any, **_kwargs: Any) -> None:
        raise OSError("disk full")

    monkeypatch.setattr(api_gozcu.shutil, "copyfileobj", broken)
    with pytest.raises(OSError):
        write_capture(watch, CAPTURE_ID, [("sayfa.txt", io.BytesIO(b"x"))], b"{}")
    assert not watch.exists() or list(watch.iterdir()) == []


def test_stale_temp_folders_are_removed(watch: Path) -> None:
    import io

    watch.mkdir(parents=True, exist_ok=True)
    stale = watch / ".gozcu-20261130-000000_arabam-dead.tmp"
    stale.mkdir()
    (stale / "sayfa.txt").write_text("x", encoding="utf-8")
    old = stale.stat().st_mtime - 2 * 3600
    os.utime(stale, (old, old))
    fresh = watch / ".gozcu-20261201-000000_arabam-beef.tmp"
    fresh.mkdir()
    write_capture(watch, CAPTURE_ID, [("sayfa.txt", io.BytesIO(b"x"))], b"{}")
    assert not stale.exists() and fresh.exists()


@pytest.mark.parametrize("name", ["../sayfa.txt", "..\\meta2.json", "evil.exe", "ekran-01 (1).jpg", "sayfa.txt.crdownload",
                                  "foto-01.svg", "ekspertiz-10.pdf", "notlar.txt", "foto-1.2.jpg"])
def test_unsafe_or_unknown_file_names_are_rejected(settings: Settings, paths: ResolvedPaths, watch: Path, name: str) -> None:
    with client_for(ctx_for(settings, paths)) as client:
        response = client.post(CAPTURE_PATH, headers=auth(), files=capture_parts([(name, b"x")]))
    assert response.status_code == 400, name
    assert not (watch / CAPTURE_ID).exists()


def test_format_names_of_every_capture_kind_are_accepted() -> None:
    for name in ("sayfa.txt", "ekran-10.jpg", "foto-15.png", "foto-91.jpg", "foto-1310352801.avif", "ekspertiz-3.pdf",
                 "rows.json", "gozcu-durum.json", "meta.json"):
        assert api_gozcu.SAFE_NAME_RE.fullmatch(name), name


@pytest.mark.parametrize("overrides, message", [
    ({"schema": "kelepir-capture/2"}, "şeması"),
    ({"capture_id": "../../etc"}, "capture_id"),
    ({"capture_id": "20261201-101500_sahibinden_" + "1" * 70}, "capture_id"),
    ({"files": [{"name": "sayfa.txt"}]}, "files listesiyle"),
])
def test_meta_must_match_the_format_and_the_upload(overrides: dict[str, Any], message: str) -> None:
    sizes = {"sayfa.txt": 10, "ekran-01.jpg": 10, "meta.json": 10}
    files = [("sayfa.txt", "text", 10), ("ekran-01.jpg", "screenshot", 10)]
    assert validate_capture(meta_for(files), sizes)["capture_id"] == CAPTURE_ID
    with pytest.raises(CaptureRejected) as err:
        validate_capture(meta_for(files, **overrides), sizes)
    assert err.value.status == 400 and message in err.value.message
    with pytest.raises(CaptureRejected, match="alanları eksik"):
        validate_capture(json.dumps({"schema": "kelepir-capture/1", "capture_id": CAPTURE_ID}).encode(), sizes)
    with pytest.raises(CaptureRejected, match="meta.json eksik"):
        validate_capture(b"{}", {"sayfa.txt": 1})


def test_limits_files_per_capture_size_per_file_and_per_request() -> None:
    names = [f"foto-{i:02d}.jpg" for i in range(1, 30)] + ["sayfa.txt"]  # 30 + meta.json = 31
    sizes = {**dict.fromkeys(names, 1), "meta.json": 1}
    with pytest.raises(CaptureRejected) as err:
        validate_capture(b"{}", sizes)
    assert err.value.status == 413
    with pytest.raises(CaptureRejected) as err:
        validate_capture(b"{}", {"sayfa.txt": MAX_FILE_BYTES + 1, "meta.json": 1})
    assert err.value.status == 413 and "dosya başına" in err.value.message
    big = {f"foto-{i:02d}.jpg": MAX_FILE_BYTES for i in range(1, 6)}  # 75 MB in total
    with pytest.raises(CaptureRejected) as err:
        validate_capture(b"{}", {**big, "meta.json": 1})
    assert err.value.status == 413 and "60 MB" in err.value.message


def test_an_oversized_file_is_refused_over_http(settings: Settings, paths: ResolvedPaths, watch: Path) -> None:
    with client_for(ctx_for(settings, paths)) as client:
        response = client.post(CAPTURE_PATH, headers=auth(), files=capture_parts([("ekspertiz-1.pdf", b"%" * (MAX_FILE_BYTES + 1))]))
    assert response.status_code == 413
    assert not (watch / CAPTURE_ID).exists()


def test_a_form_field_or_a_missing_meta_is_rejected(settings: Settings, paths: ResolvedPaths) -> None:
    with client_for(ctx_for(settings, paths)) as client:
        field = client.post(CAPTURE_PATH, headers=auth(), files=capture_parts(), data={"note": "x"})
        no_meta = client.post(CAPTURE_PATH, headers=auth(), files=capture_parts()[:-1])
        duplicate = client.post(CAPTURE_PATH, headers=auth(), files=capture_parts() + [("files", ("sayfa.txt", b"x", "text/plain"))])
    assert field.status_code == 400 and no_meta.status_code == 400 and duplicate.status_code == 400


async def _never(raw: RawInput) -> ProcessResult:  # pragma: no cover - scanning only
    raise AssertionError("handler must not be called")


class Clock:
    def __init__(self, start: float = 1_764_400_000.0) -> None:
        self.t = start

    def __call__(self) -> float:
        return self.t

    def advance(self, seconds: float) -> None:
        self.t += seconds


def test_the_folder_watcher_ingests_an_uploaded_capture_and_ignores_temp_folders(
        settings: Settings, paths: ResolvedPaths, watch: Path, tmp_path: Path) -> None:
    done = tmp_path / "islenen"
    ensure_folders(watch, done)
    clock = Clock()
    watcher = FolderWatcher(watch, done, _never, clock=clock)
    watcher.scan_once()
    leftover = watch / ".gozcu-20261201-090000_arabam-0000.tmp"  # a crashed upload, half written
    leftover.mkdir()
    (leftover / "sayfa.txt").write_text(PAGE, encoding="utf-8")
    with client_for(ctx_for(settings, paths)) as client:
        assert client.post(CAPTURE_PATH, headers=auth(), files=capture_parts()).status_code == 201
    assert watcher.scan_once() == []  # one stable poll first
    clock.advance(5)
    [raw] = watcher.scan_once()  # meta.json is there: no waiting for the fallback
    assert raw.text == PAGE and raw.links[0] == URL
    assert {p.name for p in raw.files} >= {"sayfa.txt", "ekran-01.jpg"}
    assert all(p.parent == watch / CAPTURE_ID for p in raw.files)
    clock.advance(3600)
    assert watcher.scan_once() == []  # the hidden temp folder is never an input


# --------------------------------------------------------------------------- requests


def test_istekler_returns_the_request_file(settings: Settings, paths: ResolvedPaths) -> None:
    ctx = ctx_for(settings, paths)
    path = request_file_path(paths.watch_dir)
    with client_for(ctx) as client:
        assert client.get(REQUESTS_PATH, headers=auth("z" * 30)).status_code == 401
        missing = client.get(REQUESTS_PATH, headers=auth())
        assert missing.status_code == 404 and "İstek dosyası yok" in missing.json()["detail"]
        data = {"format": FILE_FORMAT, "generated_at": "2026-12-01T10:00:00+03:00", "requests": [
            {"token": "r12-0", "site": "sahibinden", "listing_id": "1310352887", "url": URL, "kind": "ilk"}]}
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
        ok = client.get(REQUESTS_PATH, headers=auth())
        assert ok.status_code == 200 and ok.json() == data
        path.write_text(json.dumps({"format": "baska/1"}), encoding="utf-8")
        assert client.get(REQUESTS_PATH, headers=auth()).status_code == 503
        path.write_text("{bozuk", encoding="utf-8")
        assert client.get(REQUESTS_PATH, headers=auth()).status_code == 503


# --------------------------------------------------------------------------- token helper and binding


def test_write_gozcu_token_keeps_the_file_and_rejects_weak_codes(tmp_path: Path) -> None:
    path = tmp_path / "secrets.yaml"
    path.write_text('# yorum\ntelegram:\n  token: ""\n# gozcu_token: ""\n', encoding="utf-8")
    first = write_gozcu_token(path)
    assert len(first) >= 32 and gozcu_token(load_secrets(path)) == first
    text = path.read_text(encoding="utf-8")
    assert text.startswith("# yorum\ntelegram:") and '# gozcu_token: ""' in text
    second = write_gozcu_token(path, "b" * 30)
    assert second == "b" * 30 and path.read_text(encoding="utf-8").count("\ngozcu_token:") == 1
    for weak in ("short", "boşluk var " * 3, 'a"b' * 10):
        with pytest.raises(KelepirError):
            write_gozcu_token(path, weak)
    assert gozcu_token(load_secrets(path)) == second  # a refused code changes nothing
    fresh = tmp_path / "yeni" / "secrets.yaml"  # no file yet (first run): created
    created = write_gozcu_token(fresh)
    assert gozcu_token(load_secrets(fresh)) == created


async def test_rotate_gozcu_token_applies_at_once(settings: Settings, paths: ResolvedPaths) -> None:
    ctx = ctx_for(settings, paths, secrets=Secrets())
    new = await rotate_gozcu_token(ctx)
    assert gozcu_token(ctx.config.secrets) == new
    assert gozcu_token(load_secrets(paths.secrets_path)) == new
    with client_for(ctx) as client:
        assert client.get(PING_PATH, headers=auth(new)).status_code == 200
        newer = await rotate_gozcu_token(ctx)
        assert client.get(PING_PATH, headers=auth(new)).status_code == 401  # the old code stops working
        assert client.get(PING_PATH, headers=auth(newer)).status_code == 200


def test_panel_password_counts_as_the_panel_token(settings: Settings, paths: ResolvedPaths) -> None:
    server = ctx_for(settings, paths, secrets=secrets_for(panel=PANEL), remote=True)
    assert configured_token(server.config.secrets) == PANEL and panel_token(server.config.secrets) == PANEL
    check_bind_host("0.0.0.0", server)  # server mode starts with panel_password
    with pytest.raises(KelepirError):  # still: no password, no start beyond this PC
        check_bind_host("0.0.0.0", ctx_for(settings, paths, remote=True))
    with pytest.raises(KelepirError):
        check_bind_host("0.0.0.0", ctx_for(settings, paths, secrets=secrets_for(panel="kisa"), remote=True))
    both = Secrets.model_validate({"panel": {"token": "panel-token-0123456789"}, "panel_password": PANEL})
    assert configured_token(both) == "panel-token-0123456789"  # panel.token wins when both are set
