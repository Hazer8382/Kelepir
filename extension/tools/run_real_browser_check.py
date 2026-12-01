"""Real-browser smoke check of the extension (complements run_browser_tests.py).

Loads the unpacked extension into a headless Chromium browser that still honours
--load-extension (Microsoft Edge; branded Google Chrome 137+ ignores that switch) and checks:

1. Production manifest: the popup loads (with the photo settings and, 1.3.3, the button for the
   optional screenshot permission <all_urls>, not granted), and a capture request without the
   user's toolbar click is refused ("Bu sayfaya erişemedim"); nothing is downloaded.
2. Test copies whose manifest requires <all_urls> (standing in for the activeTab grant that only a
   real click gives, and for the optional <all_urls> the user grants with the popup's screenshot
   button, whose dialog cannot be answered here), with real executeScript, captureVisibleTab and
   chrome.downloads:
   a. a listing with an ekspertiz PDF; meta.json must be written last;
   b. a listing with a photo gallery, served under a marketplace-like /ilan/...-<id>/detay path:
      8 photos saved as foto-01..08.png (one URL ends in .jpg but is served as image/png, so the
      name must come from the response MIME type), kind "photo" in meta.json, meta.json last;
   c. a search-results table: "Sayfa türü: liste", 20 rows in LİSTE SATIRLARI, no photos/PDFs.
3. Gözcü (1.2/1.3), in a test copy that also lists 127.0.0.1 as a Gözcü site (sahibinden-style
   paging, 3 listing pages per refresh) and allows "Şimdi yenile" at once with a 1.5 s page gap: a
   local search page is watched with real chrome.alarms, chrome.tabs.reload / chrome.tabs.update,
   executeScript and chrome.downloads: baseline capture (Gözcü header, 20 rows, 10 PNG thumbnails,
   rows.json, meta.json last); then a page 1 whose 20 rows are all new, so page 2 (pagingOffset=20)
   is read up to its first row seen before (2 rows) and page 3 never; then 3 listing pages of the
   model list are opened in the same tab ("Gözcü detay: evet" captures with 6 real PNG photos and,
   1.3.2, real JPEG screenshots of the page: foto-91.jpg (the top) on each, foto-92.jpg (the damage
   section, scrolled into view) on the one listing whose page shows it below the fold; meta.json
   last) and the tab comes back to the search; then a challenge page stops the tab (no tab alarm,
   status capture "dogrulama_bekliyor"); the popup lists the watched tab with its interval and
   (1.3.3) shows the screenshot permission as granted; the status file says screenshot_permission.
   Before that refresh another tab is opened in front of the watched one: the Gözcü must bring the
   watched tab forward for its screenshots and leave it in front (1.3.3).
4. Self-update (1.3.2): a new version in the copy's folder is noted at one refresh and loaded at the
   next; the new version keeps the watch and its alarms and reports updated_from.

Everything runs in temporary folders (copy of the extension, browser profile, download
folder). Every host except 127.0.0.1 is blocked; no real site is contacted. Stdlib only.

Usage (from the repo root):
    .\\.venv\\Scripts\\python.exe extension\\tools\\run_real_browser_check.py [--browser PATH]
"""

from __future__ import annotations

import argparse
import base64
import functools
import http.server
import json
import os
import re
import shutil
import socket
import struct
import subprocess
import sys
import tempfile
import threading
import time
import urllib.parse
import urllib.request
from collections.abc import Callable
from pathlib import Path

EXT_DIR = Path(__file__).resolve().parents[1]
EXT_NAME = "Kelepir'e gönder"
FIXTURE = "/tests/fixtures/listing-sahibinden-like.html"
GALLERY_FIXTURE = "/tests/fixtures/listing-gallery.html"
# Any /ilan/... path serves the gallery fixture, so the page has a marketplace-like detail URL.
GALLERY_PAGE = "/ilan/vasita-otomobil-toyota-corolla-1-8-hybrid-flame-x-pack-1310352887/detay"
RESULTS_FIXTURE = "/tests/fixtures/results-sahibinden-like.html"
PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"
LIST_MARKER = "--- LİSTE SATIRLARI ---"
META_KEYS = ["schema", "capture_id", "url", "site", "listing_id", "title", "captured_at", "note", "files",
             "report_links", "json_ld", "og", "errors", "extension_version"]
BLOCK_RULES = "--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE 127.0.0.1"
BROWSERS = [
    Path(os.environ.get("PROGRAMFILES(X86)", r"C:\Program Files (x86)")) / "Microsoft/Edge/Application/msedge.exe",
    Path(os.environ.get("PROGRAMFILES", r"C:\Program Files")) / "Microsoft/Edge/Application/msedge.exe",
    Path("/usr/bin/microsoft-edge"),
    Path("/usr/bin/chromium"),
]
MINI_PDF = (b"%PDF-1.4\n1 0 obj<</Type/Catalog/Pages 2 0 R>>endobj\n2 0 obj<</Type/Pages/Kids[3 0 R]/Count 1>>"
            b"endobj\n3 0 obj<</Type/Page/Parent 2 0 R/MediaBox[0 0 200 200]>>endobj\ntrailer<</Root 1 0 R>>\n%%EOF\n")

# Runs inside the extension popup page: what popup.js has rendered (proves its imports load and
# init() ran: only popup.js fills #where; init errors show up as "Açılış hatası" in #status).
POPUP_STATE_JS = """
({ where: document.getElementById('where').textContent,
   status: document.getElementById('status').textContent,
   photos: document.getElementById('photos').checked,
   photoCount: document.getElementById('photoCount').value,
   gozcuButton: document.getElementById('gozcuToggle').textContent,
   gozcuDisabled: document.getElementById('gozcuToggle').disabled,
   gozcuDefaults: document.getElementById('gozcuDefaults').textContent,
   gozcuHours: document.getElementById('gozcuStart').value + '-' + document.getElementById('gozcuEnd').value,
   gozcuEmpty: !document.getElementById('gozcuEmpty').hidden,
   shotState: document.getElementById('shotState').textContent,
   shotButton: document.getElementById('shotGrant').hidden ? null : document.getElementById('shotGrant').textContent,
   shotNote: document.getElementById('shotNote').hidden ? null : document.getElementById('shotNote').textContent })
"""
SHOT_BUTTON = "Ekran görüntüsü iznini ver"
SHOT_NOTE = "Gözcü, açtığı ilanın ekran görüntüsünü alabilsin diye; yalnız Gözcü bilgisayarında ver."

# Gözcü in the test copy: the watched local search page (served differently per request and page).
GOZCU_PAGE = "/gozcu/liste"
GOZCU_WALL_SWITCH = "/gozcu/duvar"
# Page 1 after the baseline: the 20 rows of the results fixture with new ids 1310352901..20; page 2:
# two more new rows on top of rows seen in the baseline.
GOZCU_PAGE2_NEW_IDS = ("1310352921", "1310352922")
# Listing pages opened in the refresh (3 per refresh): the favourites (Corolla 1.8 Hybrid) of page 1.
GOZCU_DETAIL_IDS = ("1310352901", "1310352904", "1310352907")
# 1.3.2: this one is served as a listing page that shows its damage section below the fold (the
# others: the gallery page, without one), so its capture gets the second screenshot foto-92.jpg.
GOZCU_DAMAGE_ID = "1310352904"
JPEG_SIGNATURE = b"\xff\xd8\xff"
# Added to the copy's GOZCU_SITES (constants.js marker) and optional_host_permissions.
GOZCU_TEST_SITE = ("Object.freeze({ tag: 'yerel', label: 'Yerel test', domain: '127.0.0.1', origin: 'http://127.0.0.1/*', "
                   "intervalMin: 30, detailsPerRefresh: 3, "
                   "paging: Object.freeze({ param: 'pagingOffset', step: 'offset', sizeParam: 'pagingSize', size: 20 }) }),")

# Runs inside the extension popup page: start watching the local search tab, refresh it ("Şimdi
# yenile"), report the answers, where the tab is, the queue; switch the page to a challenge and
# refresh again.
GOZCU_JS = """
(async () => {
  const self = await chrome.tabs.getCurrent();
  const tabs = await chrome.tabs.query({});
  const target = tabs.find((t) => t.id !== self.id && (t.url || '').includes('__PAGE__'));
  if (!target) return { error: 'no target tab', urls: tabs.map((t) => t.url) };
  const send = (m) => chrome.runtime.sendMessage(m);
  const start = await send({ type: 'gozcu-start', tabId: target.id, windowId: target.windowId });
  const alarmsAfterStart = (await chrome.alarms.getAll()).map((a) => a.name).sort();
  await new Promise((r) => setTimeout(r, 400));
  const listed = document.querySelectorAll('#gozcuTabs li').length;
  const intervalShown = (document.querySelector('#gozcuTabs li input[type=number]') || {}).value || '';
  const queueAfterStart = ((await chrome.storage.local.get('gozcuQueue_yerel')).gozcuQueue_yerel || []).length;
  // 1.3.3: another tab in front of the watched one (watched tabs share a window): the Gözcü brings it forward.
  await chrome.tabs.create({ windowId: target.windowId, url: 'about:blank', active: true });
  const coveredBefore = !(await chrome.tabs.get(target.id)).active;
  const refresh1 = await send({ type: 'gozcu-refresh', tabId: target.id });
  const frontAfterRefresh1 = (await chrome.tabs.get(target.id)).active;
  const urlAfterRefresh1 = (await chrome.tabs.get(target.id)).url;
  const queueAfterRefresh1 = ((await chrome.storage.local.get('gozcuQueue_yerel')).gozcuQueue_yerel || []).length;
  const visits = ((await chrome.storage.local.get('gozcuVisits_yerel')).gozcuVisits_yerel || []).length;
  await fetch(new URL('__WALL__', target.url).href, { cache: 'no-store' });
  const refresh2 = await send({ type: 'gozcu-refresh', tabId: target.id });
  const alarms = (await chrome.alarms.getAll()).map((a) => a.name).sort();
  const { gozcuTabs } = await chrome.storage.local.get('gozcuTabs');
  return { start, alarmsAfterStart, listed, intervalShown, queueAfterStart, coveredBefore, refresh1, frontAfterRefresh1,
           urlAfterRefresh1, queueAfterRefresh1, visits, refresh2, alarms, watches: gozcuTabs };
})()
"""

# 1.3.2 self-update, in the popup page: watch the local search tab (no refresh yet).
UPDATE_START_JS = """
(async () => {
  const self = await chrome.tabs.getCurrent();
  const target = (await chrome.tabs.query({})).find((t) => t.id !== self.id && (t.url || '').includes('__PAGE__'));
  if (!target) return { error: 'no target tab' };
  return { start: await chrome.runtime.sendMessage({ type: 'gozcu-start', tabId: target.id, windowId: target.windowId }) };
})()
"""

# Fire the watched tab's alarm now (as Chrome does at its time). With __WAIT__ the script waits until that
# refresh has ended with its self-update check (the record of the new version on disk); without, it returns
# at once (the extension is about to reload itself, which closes this page).
UPDATE_FIRE_JS = """
(async () => {
  const alarm = (await chrome.alarms.getAll()).find((a) => a.name.startsWith('gozcu-tab-'));
  if (!alarm) return { error: 'no tab alarm' };
  await chrome.alarms.create(alarm.name, { when: Date.now() + 200, periodInMinutes: alarm.periodInMinutes });
  if (!__WAIT__) return { fired: alarm.name };
  for (let i = 0; i < 360; i += 1) {
    const { gozcuUpdate } = await chrome.storage.local.get('gozcuUpdate');
    if (gozcuUpdate) return { fired: alarm.name, pending: gozcuUpdate, running: chrome.runtime.getManifest().version };
    await new Promise((r) => setTimeout(r, 250));
  }
  return { error: 'no self-update record after the refresh' };
})()
"""

# After the reload: what the new extension runs and kept.
UPDATE_STATE_JS = """
(async () => {
  const self = await chrome.tabs.getCurrent();
  const tab = (await chrome.tabs.query({})).find((t) => t.id !== self.id && (t.url || '').includes('__PAGE__'));
  const { gozcuTabs, gozcuUpdate } = await chrome.storage.local.get(['gozcuTabs', 'gozcuUpdate']);
  return { running: chrome.runtime.getManifest().version, watches: gozcuTabs || [], update: gozcuUpdate || null,
           alarms: (await chrome.alarms.getAll()).map((a) => a.name).sort(), tabUrl: tab ? tab.url : '' };
})()
"""
UPDATE_TO = "1.3.99"

# Runs inside the extension popup page: sends capture requests like the real popup does
# (photo settings come from the stored defaults). __TARGET__ = part of the fixture tab's URL.
CAPTURE_JS = """
(async () => {
  const want = __TARGET__;
  const self = await chrome.tabs.getCurrent();
  const tabs = await chrome.tabs.query({});
  const target = tabs.find((t) => t.id !== self.id && (t.url || '').includes(want))
    || tabs.find((t) => t.id !== self.id && t.windowId !== self.windowId);
  const run = (tab) => new Promise((resolve) => {
    const port = chrome.runtime.connect({ name: 'kelepir-capture' });
    const msgs = [];
    port.onMessage.addListener((m) => { msgs.push(m); if (m.type === 'done' || m.type === 'error') resolve(msgs); });
    port.postMessage({ type: 'capture', tabId: tab.id, windowId: tab.windowId,
                       options: { fullPage: true, pdfs: true, note: 'Test notu 0532 999 88 77' } });
    setTimeout(() => resolve([...msgs, { type: 'timeout' }]), 90000);
  });
  const result = await run(target);
  const downloads = await chrome.downloads.search({});
  return { result, downloads: downloads.map((d) => ({ name: d.filename.split(/[\\\\/]/).pop(), mime: d.mime, exists: d.exists })) };
})()
"""


class WS:
    """Minimal websocket client for the DevTools protocol (text frames only)."""

    def __init__(self, url: str) -> None:
        hostport, path = url[len("ws://"):].split("/", 1)
        host, port = hostport.split(":")
        self.sock = socket.create_connection((host, int(port)), timeout=120)
        key = base64.b64encode(os.urandom(16)).decode()
        self.sock.sendall((f"GET /{path} HTTP/1.1\r\nHost: {hostport}\r\nUpgrade: websocket\r\n"
                           f"Connection: Upgrade\r\nSec-WebSocket-Key: {key}\r\nSec-WebSocket-Version: 13\r\n\r\n").encode())
        data = b""
        while b"\r\n\r\n" not in data:
            data += self.sock.recv(4096)
        head, self.buf = data.split(b"\r\n\r\n", 1)
        if b" 101 " not in head.split(b"\r\n", 1)[0]:
            raise RuntimeError(head.decode(errors="replace"))
        self.next_id = 0

    def _send(self, obj: dict) -> None:
        payload = json.dumps(obj).encode()
        header = bytearray([0x81])
        n = len(payload)
        if n < 126:
            header.append(0x80 | n)
        elif n < 65536:
            header += bytes([0x80 | 126]) + struct.pack(">H", n)
        else:
            header += bytes([0x80 | 127]) + struct.pack(">Q", n)
        mask = os.urandom(4)
        self.sock.sendall(bytes(header) + mask + bytes(b ^ mask[i % 4] for i, b in enumerate(payload)))

    def _read(self, n: int) -> bytes:
        while len(self.buf) < n:
            chunk = self.sock.recv(1 << 16)
            if not chunk:
                raise EOFError("websocket closed")
            self.buf += chunk
        out, self.buf = self.buf[:n], self.buf[n:]
        return out

    def _recv(self) -> dict:
        message = b""
        while True:
            b1, b2 = self._read(2)
            n = b2 & 0x7F
            if n == 126:
                n = struct.unpack(">H", self._read(2))[0]
            elif n == 127:
                n = struct.unpack(">Q", self._read(8))[0]
            if b2 & 0x80:
                self._read(4)
            payload = self._read(n)
            opcode = b1 & 0x0F
            if opcode == 8:
                raise EOFError("websocket closed")
            if opcode in (0, 1):
                message += payload
                if b1 & 0x80:
                    return json.loads(message)

    def call(self, method: str, params: dict | None = None) -> dict:
        self.next_id += 1
        self._send({"id": self.next_id, "method": method, "params": params or {}})
        while True:
            msg = self._recv()
            if msg.get("id") == self.next_id:
                return msg


def http_json(port: int, path: str):
    with urllib.request.urlopen(f"http://127.0.0.1:{port}{path}", timeout=10) as response:
        return json.loads(response.read().decode())


def serve(root: Path, routes: dict[str, Callable[[dict[str, list[str]]], bytes]] | None = None
          ) -> tuple[http.server.ThreadingHTTPServer, int]:
    """Static server. Files named *notpdf* are served as HTML (a fake 'PDF' login page), files
    named *mimepng* as image/png whatever their extension, and /ilan/... as the gallery page.
    `routes` maps a path to a function of the parsed query giving the HTML for each request
    (never cached)."""

    class Handler(http.server.SimpleHTTPRequestHandler):
        extensions_map = {**http.server.SimpleHTTPRequestHandler.extensions_map, ".js": "text/javascript",
                          ".html": "text/html; charset=utf-8", ".pdf": "application/pdf", ".png": "image/png"}

        def do_GET(self):  # noqa: N802 - stdlib naming
            parts = urllib.parse.urlsplit(self.path)
            path = parts.path
            if routes and path in routes:
                body = routes[path](urllib.parse.parse_qs(parts.query))
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Cache-Control", "no-store")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
                return
            super().do_GET()

        def translate_path(self, path):
            if urllib.parse.urlsplit(path).path.startswith("/ilan/"):
                path = GALLERY_FIXTURE
            return super().translate_path(path)

        def guess_type(self, path):
            if "notpdf" in str(path):
                return "text/html; charset=utf-8"
            if "mimepng" in str(path):
                return "image/png"
            return super().guess_type(path)

        def log_message(self, format, *args):  # noqa: A002 - stdlib signature
            return

    class Server(http.server.ThreadingHTTPServer):
        def handle_error(self, request, client_address):
            # The browser is killed at the end of each case; its open connections reset.
            if isinstance(sys.exc_info()[1], (ConnectionResetError, ConnectionAbortedError, BrokenPipeError)):
                return
            super().handle_error(request, client_address)

    server = Server(("127.0.0.1", 0), functools.partial(Handler, directory=str(root)))
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server, server.server_address[1]


def prepare_copy(dest: Path, all_urls: bool) -> Path:
    """Copy the extension; optionally add <all_urls> (test only); add the fixture PDFs."""
    ext = dest / "extension"
    shutil.copytree(EXT_DIR, ext, ignore=shutil.ignore_patterns("__pycache__"))
    if all_urls:
        manifest = json.loads((ext / "manifest.json").read_text(encoding="utf-8"))
        manifest["host_permissions"] = ["<all_urls>"]
        # 1.3.3: <all_urls> is optional in the real manifest (the popup's screenshot button); required here.
        manifest["optional_host_permissions"] = [o for o in manifest.get("optional_host_permissions", []) if o != "<all_urls>"]
        (ext / "manifest.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
    files = ext / "tests" / "fixtures" / "files"
    (files / "ekspertiz-1310352887.pdf").write_bytes(MINI_PDF)
    (files / "notpdf-rapor.pdf").write_text("<!doctype html><title>Giris</title><p>Oturum acin</p>", encoding="utf-8")
    return ext


def launch(browser: Path, ext: Path, url: str, profile: Path) -> tuple[subprocess.Popen, int]:
    cmd = [str(browser), "--headless=new", f"--user-data-dir={profile}", "--remote-debugging-port=0",
           "--no-first-run", "--no-default-browser-check", "--no-proxy-server", BLOCK_RULES,
           "--disable-background-networking", "--disable-component-update", "--disable-sync",
           f"--disable-extensions-except={ext}", f"--load-extension={ext}", "--window-size=1280,900", url]
    proc = subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    port_file = profile / "DevToolsActivePort"
    for _ in range(150):
        if port_file.exists() and port_file.read_text().strip():
            return proc, int(port_file.read_text().splitlines()[0])
        time.sleep(0.2)
    raise RuntimeError("browser did not start")


def stop(proc: subprocess.Popen) -> None:
    if proc.poll() is None:
        if sys.platform == "win32":
            subprocess.run(["taskkill", "/T", "/F", "/PID", str(proc.pid)], capture_output=True, check=False)
        else:
            proc.terminate()
        try:
            proc.wait(timeout=15)
        except subprocess.TimeoutExpired:
            proc.kill()


def find_extension_id(port: int, timeout: float = 30.0) -> str | None:
    """Id of OUR extension (matched by manifest name; component extensions also have workers).
    A worker is asked again until it gives a definite name (it may not be ready at first)."""
    end, names = time.time() + timeout, {}
    while time.time() < end:
        for target in http_json(port, "/json/list"):
            url = target.get("url", "")
            if target.get("type") != "service_worker" or not url.startswith("chrome-extension://") or url in names:
                continue
            try:
                reply = WS(target["webSocketDebuggerUrl"]).call(
                    "Runtime.evaluate", {"expression": "chrome.runtime.getManifest().name", "returnByValue": True})
            except (OSError, EOFError, RuntimeError, KeyError, ValueError):
                continue
            name = reply.get("result", {}).get("result", {}).get("value")
            if isinstance(name, str):
                names[url] = name
                if name == EXT_NAME:
                    return url.split("/")[2]
        time.sleep(0.5)
    print(f"      extension workers seen: {names}")
    return None


def capture_from_popup(port: int, ext_id: str, target: str) -> dict:
    """Open the popup page in its own window (the fixture tab stays active) and request a capture
    of the tab whose URL contains `target`."""
    return popup_eval(port, ext_id, CAPTURE_JS.replace("__TARGET__", json.dumps(target)))


def popup_eval(port: int, ext_id: str, expression: str) -> dict:
    """Open the popup page in its own window and evaluate `expression` (a promise) in it; the
    result gets the popup's rendered state under "popup"."""
    browser = WS(http_json(port, "/json/version")["webSocketDebuggerUrl"])
    created = browser.call("Target.createTarget",
                           {"url": f"chrome-extension://{ext_id}/popup/popup.html", "newWindow": True})
    target_id = created["result"]["targetId"]
    page = None
    for _ in range(50):
        page = next((t for t in http_json(port, "/json/list") if t.get("id") == target_id), None)
        if page and page.get("webSocketDebuggerUrl") and page.get("url", "").startswith("chrome-extension://"):
            break
        time.sleep(0.2)
    time.sleep(1.0)
    ws = WS(page["webSocketDebuggerUrl"])
    popup = ws.call("Runtime.evaluate", {"expression": POPUP_STATE_JS, "returnByValue": True})
    popup_state = popup.get("result", {}).get("result", {}).get("value") or {}
    reply = ws.call(
        "Runtime.evaluate", {"expression": expression, "awaitPromise": True, "returnByValue": True, "timeout": 150000})
    result = reply.get("result", {})
    if "exceptionDetails" in result:
        raise RuntimeError(json.dumps(result["exceptionDetails"])[:500])
    return {**result["result"]["value"], "popup": popup_state}


def run_case(browser: Path, all_urls: bool, workdir: Path, page: str = FIXTURE,
             target: str = "listing-sahibinden-like") -> tuple[dict, Path]:
    ext = prepare_copy(workdir, all_urls)
    downloads = workdir / "downloads"
    profile = workdir / "profile"
    (profile / "Default").mkdir(parents=True)
    # Without profile.exit_type a pre-seeded profile does not load --load-extension (seen on Edge 158).
    prefs = {"download": {"default_directory": str(downloads), "prompt_for_download": False},
             "profile": {"exit_type": "Normal"}}
    (profile / "Default" / "Preferences").write_text(json.dumps(prefs), encoding="utf-8")
    server, port = serve(ext)
    proc, devtools = launch(browser, ext, f"http://127.0.0.1:{port}{page}", profile)
    try:
        ext_id = find_extension_id(devtools)
        if not ext_id:
            raise RuntimeError("the extension did not load (this browser may ignore --load-extension)")
        return capture_from_popup(devtools, ext_id, target), downloads
    finally:
        stop(proc)
        server.shutdown()


def capture_files(downloads: Path) -> tuple[Path | None, list[Path], dict]:
    """The single capture folder, its files oldest first (by mtime) and the parsed meta.json."""
    folders = list((downloads / "Kelepir" / "gelen").glob("*")) if downloads.exists() else []
    if not folders:
        return None, [], {}
    files = sorted(folders[0].iterdir(), key=lambda p: p.stat().st_mtime_ns)
    meta_path = folders[0] / "meta.json"
    meta = json.loads(meta_path.read_text(encoding="utf-8")) if meta_path.exists() else {}
    return folders[0], files, meta


def check(label: str, ok: bool, problems: list[str]) -> None:
    print(f"{'PASS' if ok else 'FAIL'}  {label}")
    if not ok:
        problems.append(label)


def patch_for_gozcu(ext: Path) -> None:
    """Test copy only: 127.0.0.1 becomes a Gözcü site, "Şimdi yenile" has no minimum gap and two
    pages the Gözcü opens are 1.5 s apart (20 s in the real extension)."""
    constants = ext / "lib" / "constants.js"
    text = constants.read_text(encoding="utf-8")
    marker = re.search(r"/\* GOZCU_TEST_SITES[^*]*\*/", text)
    if not marker or "minManualGapMs: 60_000," not in text or "visitGapMs: 20_000," not in text:
        raise RuntimeError("constants.js has no GOZCU_TEST_SITES marker / minManualGapMs / visitGapMs line")
    text = text[:marker.start()] + GOZCU_TEST_SITE + text[marker.end():]
    text = text.replace("minManualGapMs: 60_000,", "minManualGapMs: 0,").replace("visitGapMs: 20_000,", "visitGapMs: 1_500,")
    constants.write_text(text, encoding="utf-8")
    manifest = json.loads((ext / "manifest.json").read_text(encoding="utf-8"))
    manifest["optional_host_permissions"] = [*manifest.get("optional_host_permissions", []), "http://127.0.0.1/*"]
    (ext / "manifest.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")


def gozcu_page_source(ext: Path) -> tuple[dict[str, Callable[[dict[str, list[str]]], bytes]], dict]:
    """The watched search: the first request gets the results table (ids 1310352801..20); every later
    page 1 the same rows with new ids 1310352901..20; page 2 (pagingOffset=20) GOZCU_PAGE2_NEW_IDS on top
    of baseline rows; page 3 is counted (it must never be asked for); after a request to
    GOZCU_WALL_SWITCH every page 1 is a challenge page. Returns the routes and the request counters."""
    fixtures = ext / "tests" / "fixtures"
    results = (fixtures / "results-sahibinden-like.html").read_text(encoding="utf-8")
    wall = (fixtures / "wall-cloudflare.html").read_text(encoding="utf-8")
    first = re.search(r'<tr class="searchResultsItem">.*?</tr>', results, re.S)
    if not first:
        raise RuntimeError("results fixture has no result row")
    all_new = results
    for i in range(1, 21):
        all_new = all_new.replace(f"13103528{i:02d}", f"13103529{i:02d}")
    added = "".join(
        first.group(0).replace("1310352801", new_id).replace("SAHİBİNDEN HATASIZ COROLLA HYBRID", f"Yeni ilan {new_id}")
        .replace("foto-01.png", f"foto-01.png?yeni={new_id}") + "\n          "
        for new_id in GOZCU_PAGE2_NEW_IDS)
    page2 = results[:first.start()] + added + results[first.start():]
    served = {"page1": 0, "page2": 0, "page3": 0, "wall": False}

    def page(query: dict[str, list[str]]) -> bytes:
        offset = (query.get("pagingOffset") or ["0"])[0]
        if offset == "20":
            served["page2"] += 1
            return page2.encode("utf-8")
        if offset != "0":
            served["page3"] += 1
            return all_new.encode("utf-8")
        served["page1"] += 1
        if served["wall"]:
            return wall.encode("utf-8")
        return (results if served["page1"] == 1 else all_new).encode("utf-8")

    def wall_switch(_query: dict[str, list[str]]) -> bytes:
        served["wall"] = True
        return b"<!doctype html><title>ok</title>"

    # 1.3.2: listing GOZCU_DAMAGE_ID shows its damage section (the fixture's tab opened by the page
    # itself, below the fold); every other /ilan/ path is the gallery page (serve()).
    detail = (fixtures / "listing-gozcu-detail.html").read_text(encoding="utf-8")
    panel = '<div class="tab-panel" id="damage-tab">'
    link = re.search(r'href="(/ilan/[^"]*-1310352804/detay)"', results)
    if ".tab-panel { display: none; }" not in detail or panel not in detail or not link:
        raise RuntimeError("listing-gozcu-detail.html / results fixture changed: no damage tab or no row 1310352804")
    shown = detail.replace(".tab-panel { display: none; }", ".tab-panel { display: block; }").replace(
        panel, f'<div style="height: 1400px"></div>\n    {panel}').encode("utf-8")
    damage_path = link.group(1).replace("1310352804", GOZCU_DAMAGE_ID)

    return {GOZCU_PAGE: page, GOZCU_WALL_SWITCH: wall_switch, damage_path: lambda _query: shown}, served


def run_gozcu_case(browser: Path, workdir: Path) -> tuple[dict, Path, dict]:
    """Watch the local search page in a real browser; return the popup's report, the download folder
    and the page's request counter."""
    ext = prepare_copy(workdir, all_urls=True)
    patch_for_gozcu(ext)
    downloads = workdir / "downloads"
    profile = workdir / "profile"
    (profile / "Default").mkdir(parents=True)
    prefs = {"download": {"default_directory": str(downloads), "prompt_for_download": False},
             "profile": {"exit_type": "Normal"}}
    (profile / "Default" / "Preferences").write_text(json.dumps(prefs), encoding="utf-8")
    routes, served = gozcu_page_source(ext)
    server, port = serve(ext, routes=routes)
    proc, devtools = launch(browser, ext, f"http://127.0.0.1:{port}{GOZCU_PAGE}", profile)
    try:
        ext_id = find_extension_id(devtools)
        if not ext_id:
            raise RuntimeError("the extension did not load (this browser may ignore --load-extension)")
        script = GOZCU_JS.replace("__PAGE__", GOZCU_PAGE).replace("__WALL__", GOZCU_WALL_SWITCH)
        return popup_eval(devtools, ext_id, script), downloads, served
    finally:
        stop(proc)
        server.shutdown()


def folder_files(folder: Path) -> list[Path]:
    """Files of a capture folder, oldest first (by modification time)."""
    return sorted(folder.iterdir(), key=lambda p: p.stat().st_mtime_ns)


def list_rows(text: str) -> list[str]:
    lines = text.split("\n")
    return [ln for ln in lines[lines.index(LIST_MARKER) + 1:] if ln.startswith("http")] if LIST_MARKER in lines else []


def check_gozcu(browser: Path, workdir: Path, problems: list[str]) -> None:
    """Gözcü: baseline; a page 1 of new rows -> page 2 up to the first seen row, 3 listing pages read
    in the same tab and the way back; then a challenge stops the tab."""
    out, downloads, served = run_gozcu_case(browser, workdir)
    if out.get("error"):
        raise RuntimeError(f"gozcu: {out}")
    start, refresh1, refresh2 = out.get("start") or {}, out.get("refresh1") or {}, out.get("refresh2") or {}
    check("gozcu: start answered 'İzleniyor: ilk taramada 20 ilan satırı', tab, heartbeat and (1.4) request alarms set",
          start.get("ok") is True and start.get("message", "").startswith("İzleniyor: ilk taramada 20 ilan satırı")
          and len(out.get("alarmsAfterStart", [])) == 3 and "gozcu-heartbeat" in out.get("alarmsAfterStart", [])
          and "gozcu-istek" in out.get("alarmsAfterStart", []), problems)
    check("gozcu: the popup lists the watched tab with its interval (30 min) and nothing was opened at the start",
          # U28: 9 of the 20 rows wait (the 5 Corolla 1.5 rows are never queued any more)
          out.get("listed") == 1 and out.get("intervalShown") == "30" and out.get("queueAfterStart") == 9, problems)
    root = downloads / "Kelepir" / "gelen"
    folders = sorted(root.iterdir(), key=lambda p: p.name) if root.exists() else []
    lists = [f for f in folders if f.name.endswith("_yerel")]
    details = [f for f in folders if re.search(r"_yerel_\d+$", f.name)]
    statuses = [f for f in folders if f.name.endswith("_gozcu-durum")]

    base = folder_files(lists[0]) if lists else []
    names = [p.name for p in base]
    text = (lists[0] / "sayfa.txt").read_text(encoding="utf-8") if lists else ""
    thumbs = [n for n in names if n.startswith("foto-")]
    rows_json = json.loads((lists[0] / "rows.json").read_text(encoding="utf-8")) if lists and "rows.json" in names else []
    meta = json.loads((lists[0] / "meta.json").read_text(encoding="utf-8")) if lists and "meta.json" in names else {}
    check("gozcu: baseline capture: 'Gözcü: evet' + 'Gözcü ilk tarama: evet', 20 rows of 9 columns",
          "\nSayfa türü: liste\nGözcü: evet\nGözcü ilk tarama: evet\n" in text and len(list_rows(text)) == 20
          and all(r.count(" | ") == 8 for r in list_rows(text)), problems)
    check("gozcu: baseline capture: 10 real PNG thumbnails foto-<id>.png, rows.json maps them (9 rows queued, U28), meta.json last",
          len(thumbs) == 10 and all((lists[0] / n).read_bytes()[:8] == PNG_SIGNATURE for n in thumbs)
          and len(rows_json) == 20 and sorted(r["photo"] for r in rows_json if r.get("photo")) == sorted(thumbs)
          and sum(1 for r in rows_json if r.get("detail_queued") is True) == 9
          and bool(names) and names[-1] == "meta.json" and not any(n.endswith(".crdownload") for n in names)
          and sorted(meta.keys()) == sorted(META_KEYS) and meta.get("site") == "yerel" and meta.get("listing_id", "x") is None,
          problems)

    page1 = (lists[1] / "sayfa.txt").read_text(encoding="utf-8") if len(lists) > 1 else ""
    page2_files = folder_files(lists[2]) if len(lists) > 2 else []
    page2 = (lists[2] / "sayfa.txt").read_text(encoding="utf-8") if len(lists) > 2 else ""
    page2_meta = json.loads((lists[2] / "meta.json").read_text(encoding="utf-8")) if len(lists) > 2 else {}
    ids1 = [re.search(r"-(\d{10})/detay", r).group(1) for r in list_rows(page1)]
    ids2 = [re.search(r"-(\d{10})/detay", r).group(1) for r in list_rows(page2)]
    check("gozcu: a reloaded page 1 of 20 new rows, then page 2 (pagingOffset=20) up to its first row seen before, never page 3",
          refresh1.get("message") == "Yenilendi: 22 yeni ilan satırı gönderildi; 2 sonuç sayfası okundu; 3 ilan sayfası okundu."
          and ids1 == [f"13103529{i:02d}" for i in range(1, 21)] and ids2 == list(GOZCU_PAGE2_NEW_IDS)
          and "Gözcü ilk tarama" not in page1 + page2 and "\nGözcü: evet\n" in page2
          and page2_meta.get("url", "").endswith(f"{GOZCU_PAGE}?pagingOffset=20")
          and bool(page2_files) and page2_files[-1].name == "meta.json"
          and served.get("page2") == 1 and served.get("page3") == 0, problems)

    detail_ok = len(details) == 3
    detail_ids = []
    for folder in details:
        files = folder_files(folder)
        names = [p.name for p in files]
        text = (folder / "sayfa.txt").read_text(encoding="utf-8") if "sayfa.txt" in names else ""
        meta = json.loads((folder / "meta.json").read_text(encoding="utf-8")) if "meta.json" in names else {}
        photos = sorted(n for n in names if re.fullmatch(r"foto-0\d\.\w+", n))
        # 1.3.2: the page screenshots in the app's photo range (foto-91 top, foto-92 damage section)
        shots = sorted(n for n in names if re.fullmatch(r"foto-9\d\.\w+", n))
        want = ["foto-91.jpg", "foto-92.jpg"] if meta.get("listing_id") == GOZCU_DAMAGE_ID else ["foto-91.jpg"]
        entries = meta.get("files", [])
        detail_ids.append(meta.get("listing_id"))
        detail_ok = detail_ok and (
            "\nSayfa türü: ilan\nGözcü detay: evet\nSatır URL: http" in text and "--- ALANLAR ---" in text
            and photos == [f"foto-{i:02d}.png" for i in range(1, 7)]
            and all((folder / n).read_bytes()[:8] == PNG_SIGNATURE for n in photos)
            and shots == want and all((folder / n).read_bytes()[:3] == JPEG_SIGNATURE for n in shots)
            and names[-1] == "meta.json" and not any(n.startswith("ekran-") or n.endswith(".crdownload") for n in names)
            and sorted(meta.keys()) == sorted(META_KEYS) and meta.get("site") == "yerel"
            and [f.get("kind") for f in entries] == ["text"] + ["photo"] * (6 + len(want))
            and [(f.get("name"), f.get("screenshot")) for f in entries if f.get("screenshot")]
            == list(zip(want, ["top", "damage"], strict=False))
            and not any("Ekran görüntüsü" in e for e in meta.get("errors", []))
            and folder.name.endswith(f"_yerel_{meta.get('listing_id')}") and "123 45 67" not in text)
    check("gozcu: 3 listing pages of the model list opened in the same tab: 'Gözcü detay: evet', 6 PNG photos, JPEG screenshots "
          "foto-91 (top) / foto-92 (damage section shown below the fold), meta.json last",
          detail_ok and sorted(detail_ids) == list(GOZCU_DETAIL_IDS) and out.get("visits") == 3
          and out.get("queueAfterRefresh1") == 9 + 9 + 2 - 3, problems)  # U28: 9 of each 20-row page, 2 of page 2, 3 read
    check("gozcu: after the listing pages the tab is back on the saved search",
          str(out.get("urlAfterRefresh1", "")).endswith(GOZCU_PAGE) and served.get("page1", 0) >= 3, problems)
    check("gozcu: a tab in front of the watched one: the Gözcü brought the watched tab forward for its screenshots "
          "(they are there, see above) and left it in front",
          out.get("coveredBefore") is True and out.get("frontAfterRefresh1") is True and detail_ok, problems)

    watch = (out.get("watches") or [{}])[0]
    check("gozcu: a challenge after the next reload stops the tab: 'doğrulama bekliyor', no tab alarm, heartbeat kept",
          refresh2.get("ok") is False and "Doğrulama sayfası çıktı" in refresh2.get("message", "")
          and watch.get("state") == "dogrulama_bekliyor" and watch.get("errorCode") == "cloudflare"
          and out.get("alarms") == ["gozcu-heartbeat", "gozcu-istek"] and len(lists) == 3 and len(details) == 3, problems)
    last = json.loads((statuses[-1] / "gozcu-durum.json").read_text(encoding="utf-8")) if statuses else {}
    smeta = json.loads((statuses[-1] / "meta.json").read_text(encoding="utf-8")) if statuses else {}
    check("gozcu: status captures (start + state change): kelepir-gozcu/1, meta.json last, site gozcu-durum",
          len(statuses) == 2 and all(folder_files(s)[-1].name == "meta.json" for s in statuses)
          and last.get("schema") == "kelepir-gozcu/1" and (last.get("tabs") or [{}])[0].get("state") == "dogrulama_bekliyor"
          and smeta.get("site") == "gozcu-durum" and smeta.get("schema") == "kelepir-capture/1"
          and sorted(smeta.keys()) == sorted(META_KEYS), problems)
    popup = out.get("popup", {})
    check("gozcu: with <all_urls> granted the popup shows 'Ekran görüntüsü izni: verildi' (no button) and the status "
          "says screenshot_permission: true",
          str(popup.get("shotState", "")).startswith("Ekran görüntüsü izni: verildi") and popup.get("shotButton") is None
          and popup.get("shotNote") is None and last.get("screenshot_permission") is True, problems)


def check_self_update(browser: Path, workdir: Path, problems: list[str]) -> None:
    """1.3.2 self-update: a watched tab; a new version lands in the (copied) extension folder; the first
    refresh only notes it, the next one reloads the extension (test copy: no settle time). The new version
    runs with its watch and alarms, and its status capture says updated_from."""
    ext = prepare_copy(workdir, all_urls=True)
    patch_for_gozcu(ext)
    constants = ext / "lib" / "constants.js"
    text = constants.read_text(encoding="utf-8")
    if "updateSettleMs: 60_000," not in text:
        raise RuntimeError("constants.js has no updateSettleMs line")
    constants.write_text(text.replace("updateSettleMs: 60_000,", "updateSettleMs: 0,"), encoding="utf-8")
    downloads = workdir / "downloads"
    profile = workdir / "profile"
    (profile / "Default").mkdir(parents=True)
    prefs = {"download": {"default_directory": str(downloads), "prompt_for_download": False},
             "profile": {"exit_type": "Normal"}}
    (profile / "Default" / "Preferences").write_text(json.dumps(prefs), encoding="utf-8")
    routes, _served = gozcu_page_source(ext)
    server, port = serve(ext, routes=routes)
    proc, devtools = launch(browser, ext, f"http://127.0.0.1:{port}{GOZCU_PAGE}", profile)
    status: dict = {}
    try:
        ext_id = find_extension_id(devtools)
        if not ext_id:
            raise RuntimeError("the extension did not load (this browser may ignore --load-extension)")
        start = popup_eval(devtools, ext_id, UPDATE_START_JS.replace("__PAGE__", GOZCU_PAGE)).get("start") or {}
        manifest_path = ext / "manifest.json"
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        old = manifest["version"]
        manifest["version"] = UPDATE_TO
        manifest_path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
        first = popup_eval(devtools, ext_id, UPDATE_FIRE_JS.replace("__WAIT__", "true"))
        popup_eval(devtools, ext_id, UPDATE_FIRE_JS.replace("__WAIT__", "false"))
        root = downloads / "Kelepir" / "gelen"
        end = time.time() + 120
        while time.time() < end and not status:
            for path in sorted(root.glob("*_gozcu-durum/gozcu-durum.json")) if root.exists() else []:
                try:
                    data = json.loads(path.read_text(encoding="utf-8"))
                except (OSError, ValueError):
                    continue
                if data.get("updated_from"):
                    status = data
            time.sleep(0.5)
        state = popup_eval(devtools, ext_id, UPDATE_STATE_JS.replace("__PAGE__", GOZCU_PAGE)) if status else {}
    finally:
        stop(proc)
        server.shutdown()
    check("self-update: the first refresh after a new version landed only notes it (the old version keeps running)",
          start.get("ok") is True and first.get("running") == old and (first.get("pending") or {}).get("version") == UPDATE_TO
          and not (first.get("pending") or {}).get("reloadedAt"), problems)
    watch = (state.get("watches") or [{}])[0]
    check("self-update: the next refresh reloads it: the new version runs, its watch (no new first scan) and alarms are kept, "
          "the tab is on its search",
          state.get("running") == UPDATE_TO and watch.get("baselineDone") is True and watch.get("state") == "izleniyor"
          and len(state.get("alarms", [])) == 3 and "gozcu-heartbeat" in state.get("alarms", [])
          and str(state.get("tabUrl", "")).endswith(GOZCU_PAGE)
          and (state.get("update") or {}).get("reloadedAt") is not None, problems)
    check(f"self-update: its status capture says reason 'installed', updated_from {old}, extension_version {UPDATE_TO}",
          status.get("reason") == "installed" and status.get("updated_from") == old
          and status.get("extension_version") == UPDATE_TO and (status.get("tabs") or [{}])[0].get("state") == "izleniyor", problems)


def check_gallery(browser: Path, workdir: Path, problems: list[str]) -> None:
    """A listing with a photo gallery: foto-01..08.png, names from the response MIME type."""
    out, downloads = run_case(browser, all_urls=True, workdir=workdir, page=GALLERY_PAGE, target="1310352887/detay")
    done = out["result"][-1]
    check("gallery: capture finished", done.get("type") == "done", problems)
    folder, files, meta = capture_files(downloads)
    names = [f.name for f in files]
    photos = sorted(n for n in names if n.startswith("foto-"))
    check("gallery: 8 listing photos saved as foto-01..foto-08.png",
          photos == [f"foto-{i:02d}.png" for i in range(1, 9)], problems)
    check("gallery: photos are PNG files; the .jpg URL served as image/png was saved as .png",
          bool(photos) and all((folder / n).read_bytes()[:8] == PNG_SIGNATURE for n in photos)
          and any(f.get("url", "").endswith("mimepng.jpg") and f.get("name") == "foto-04.png"
                  for f in meta.get("files", [])), problems)
    check("gallery: meta.json last, photos listed with kind 'photo'",
          bool(names) and names[-1] == "meta.json" and not any(n.endswith(".crdownload") for n in names)
          and [f["name"] for f in meta.get("files", []) if f.get("kind") == "photo"] == photos, problems)
    text = (folder / "sayfa.txt").read_text(encoding="utf-8") if folder else ""
    check("gallery: listing page ('Sayfa türü: ilan'), cross-site canonical ignored for meta.url",
          "\nSayfa türü: ilan\n" in text and meta.get("url", "").endswith(GALLERY_PAGE)
          and sorted(meta.keys()) == sorted(META_KEYS), problems)


def check_results(browser: Path, workdir: Path, problems: list[str]) -> None:
    """A search-results table: a "liste" capture with 20 rows and no photos or PDFs."""
    out, downloads = run_case(browser, all_urls=True, workdir=workdir, page=RESULTS_FIXTURE,
                              target="results-sahibinden-like")
    done = out["result"][-1]
    check("results page: capture finished ('liste sayfası, 20 ilan satırı')",
          done.get("type") == "done" and "20 ilan satırı" in done.get("message", ""), problems)
    folder, files, meta = capture_files(downloads)
    names = [f.name for f in files]
    text = (folder / "sayfa.txt").read_text(encoding="utf-8") if folder else ""
    lines = text.split("\n")
    rows = [ln for ln in lines[lines.index(LIST_MARKER) + 1:] if ln.startswith("http")] if LIST_MARKER in lines else []
    check("results page: 'Sayfa türü: liste' and 20 rows of 9 columns in LİSTE SATIRLARI",
          "\nSayfa türü: liste\n" in text and len(rows) == 20 and all(r.count(" | ") == 8 for r in rows), problems)
    check("results page: screenshots, no photos or PDFs, meta.json last, listing_id null",
          "ekran-01.jpg" in names and not any(n.startswith(("foto-", "ekspertiz-")) for n in names)
          and bool(names) and names[-1] == "meta.json" and meta.get("listing_id", "x") is None
          and "111 22 33" not in text, problems)


def main() -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(errors="backslashreplace")  # Turkish text on a cp1252 pipe
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--browser", help="Chromium-based browser that honours --load-extension (default: Edge)")
    args = parser.parse_args()
    browser = Path(args.browser) if args.browser else next((b for b in BROWSERS if b.is_file()), None)
    if not browser or not browser.is_file():
        print("Edge/Chromium not found; pass --browser PATH.")
        return 2
    problems: list[str] = []
    # resolve(): %TEMP% can be an 8.3 short path (C:\Users\ABCDEF~1\...); the browser normalises
    # the extension path to the long form, which then no longer matches --disable-extensions-except.
    root = Path(tempfile.mkdtemp(prefix="kelepir-real-check-")).resolve()
    try:
        out, _ = run_case(browser, all_urls=False, workdir=root / "prod")
        popup = out.get("popup", {})
        check("popup loads and init() runs", popup.get("where") == "Kaydedilecek yer: İndirilenler/Kelepir/gelen"
              and not popup.get("status", "").startswith("Açılış hatası"), problems)
        check("popup shows the photo settings (on, 8)", popup.get("photos") is True
              and popup.get("photoCount") == "8", problems)
        check("popup shows the Gözcü section (site intervals 20/20, 07:00-24:00, nothing watched, button off here)",
              popup.get("gozcuButton") == "Bu sekmeyi izle" and popup.get("gozcuDisabled") is True
              and "Varsayılan: sahibinden 20, arabam 20 dk." in popup.get("gozcuDefaults", "")
              and popup.get("gozcuHours") == "07:00-24:00" and popup.get("gozcuEmpty") is True, problems)
        check("popup: the optional screenshot permission is not granted: 'Ekran görüntüsü iznini ver' with its note",
              popup.get("shotButton") == SHOT_BUTTON and popup.get("shotNote") == SHOT_NOTE
              and str(popup.get("shotState", "")).startswith("Ekran görüntüsü izni: yok"), problems)
        messages = out["result"]
        check("no click -> refused (no access)", messages[-1].get("type") == "error"
              and "erişemedim" in messages[-1].get("message", ""), problems)
        check("no click -> nothing downloaded", out["downloads"] == [], problems)

        out, downloads = run_case(browser, all_urls=True, workdir=root / "full")
        done = out["result"][-1]
        check("capture finished", done.get("type") == "done", problems)
        names = done.get("files", [])
        check("sayfa.txt + screenshots + ekspertiz-1.pdf saved",
              bool(names) and names[0] == "sayfa.txt" and "ekran-01.jpg" in names and "ekspertiz-1.pdf" in names, problems)
        folders = list((downloads / "Kelepir" / "gelen").glob("*")) if downloads.exists() else []
        files = sorted(folders[0].iterdir(), key=lambda p: p.stat().st_mtime_ns) if folders else []
        check("meta.json is the last file written", bool(files) and files[-1].name == "meta.json", problems)
        meta = json.loads(files[-1].read_text(encoding="utf-8")) if files else {}
        check("meta.json schema kelepir-capture/1", meta.get("schema") == "kelepir-capture/1", problems)
        check("HTML 'PDF' deleted and listed as a link",
              any(u.endswith("notpdf-rapor.pdf") for u in meta.get("report_links", [])), problems)
        text = (folders[0] / "sayfa.txt").read_text(encoding="utf-8") if folders else ""
        check("phone numbers scrubbed in sayfa.txt", "999 88 77" not in text and "[telefon silindi]" in text, problems)

        check_gallery(browser, root / "gallery", problems)
        check_results(browser, root / "results", problems)
        check_gozcu(browser, root / "gozcu", problems)
        check_self_update(browser, root / "update", problems)
    except Exception as exc:  # noqa: BLE001 - report any setup problem as a failure
        print(f"FAIL  {type(exc).__name__}: {exc}")
        problems.append(str(exc))
    finally:
        shutil.rmtree(root, ignore_errors=True)
    print(f"\n{'OK' if not problems else f'{len(problems)} problem(s)'}  [{browser.name}]")
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
