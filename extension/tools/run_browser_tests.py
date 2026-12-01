"""Run the extension's browser tests (extension/tests/runner.html) in headless Chrome.

Node is not required. The extension folder is served on 127.0.0.1 (random port) and Chrome runs
with a throw-away profile, no proxy and a host-resolver rule that blocks every host except
127.0.0.1, so the tests cannot reach the internet (and never touch any marketplace site).
The extension itself is not installed: its modules are imported by the test page and the
chrome.* APIs are faked (tests/fake-chrome.js: also chrome.alarms, tab reloads and events,
optional permissions for the Gözcü, captureVisibleTab for its page screenshots and
runtime.getURL / runtime.reload for its self-update, 1.3.2).

Before the browser starts, the manifest's permission set is checked statically: exactly the five
API permissions, host access only as optional permissions asked on the user's click: the two Gözcü
sites (decisions.md U20, U22) and, 1.3.3, <all_urls> for the Gözcü's page screenshots (1.5: the
app link asks for its one origin, which lies inside it, so the set is unchanged); never a
required host permission and <all_urls> nowhere else; and lib/models-whitelist.js must match
config/models.yaml (tools/make_whitelist.py --check; skipped when PyYAML is not installed).

Usage (from the repo root):
    .\\.venv\\Scripts\\python.exe extension\\tools\\run_browser_tests.py [--chrome PATH] [--timeout 180]

Exit code 0 means every test passed.
"""

from __future__ import annotations

import argparse
import http.server
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

EXT_DIR = Path(__file__).resolve().parents[1]
RUNNER_PATH = "/tests/runner.html"
# Extension 1.2 (Gözcü): "alarms" added; host access is optional and limited to the sites the user
# decided on (docs/decisions.md U12; U20 and U22 removed four of the six: sahibinden and arabam
# remain), each asked for on the user's click.
EXPECTED_PERMISSIONS = ["activeTab", "scripting", "downloads", "storage", "alarms"]
GOZCU_ORIGINS = [
    "https://*.sahibinden.com/*",
    "https://*.arabam.com/*",
]
# 1.3.3: optional, asked once in the popup ("Ekran görüntüsü iznini ver", Gözcü computer only):
# captureVisibleTab needs <all_urls> or the activeTab grant; the two sites' permission is not enough.
SCREENSHOT_ORIGINS = ["<all_urls>"]
FORBIDDEN_KEYS = ("host_permissions", "optional_permissions", "content_scripts", "externally_connectable",
                  "web_accessible_resources")
CHROME_CANDIDATES = [
    Path(os.environ.get("PROGRAMFILES", r"C:\Program Files")) / "Google/Chrome/Application/chrome.exe",
    Path(os.environ.get("PROGRAMFILES(X86)", r"C:\Program Files (x86)")) / "Google/Chrome/Application/chrome.exe",
    Path(os.environ.get("LOCALAPPDATA", "")) / "Google/Chrome/Application/chrome.exe",
    Path(os.environ.get("PROGRAMFILES(X86)", r"C:\Program Files (x86)")) / "Microsoft/Edge/Application/msedge.exe",
    Path("/usr/bin/google-chrome"),
    Path("/usr/bin/chromium"),
    Path("/usr/bin/chromium-browser"),
]


class RunState:
    """Results posted back by the test page."""

    def __init__(self) -> None:
        self.results: dict | None = None
        self.fatal: list[str] = []
        self.load_failed = False
        self.event = threading.Event()


def make_handler(state: RunState) -> type[http.server.SimpleHTTPRequestHandler]:
    """Static file handler for EXT_DIR plus POST /results."""

    class Handler(http.server.SimpleHTTPRequestHandler):
        # Windows may map .js to text/plain via the registry; module scripts need a JS type.
        extensions_map = {
            **http.server.SimpleHTTPRequestHandler.extensions_map,
            ".js": "text/javascript",
            ".mjs": "text/javascript",
            ".json": "application/json",
            ".html": "text/html; charset=utf-8",
            ".css": "text/css",
            ".png": "image/png",
        }

        def __init__(self, *args, **kwargs):
            super().__init__(*args, directory=str(EXT_DIR), **kwargs)

        def end_headers(self) -> None:
            self.send_header("Cache-Control", "no-store")
            super().end_headers()

        def log_message(self, format: str, *args) -> None:  # noqa: A002 - stdlib signature
            return

        def do_POST(self) -> None:  # noqa: N802 - stdlib naming
            if self.path != "/results":
                self.send_error(404)
                return
            length = int(self.headers.get("Content-Length") or 0)
            try:
                payload = json.loads(self.rfile.read(length).decode("utf-8") or "{}")
            except ValueError:
                payload = {"fatal": "unreadable results payload"}
            if "results" in payload:
                state.results = payload
            if payload.get("fatal"):
                state.fatal.append(f"[{payload.get('kind', 'runtime')}] {payload['fatal']}")
                if payload.get("kind") == "load":
                    state.load_failed = True
            state.event.set()
            self.send_response(204)
            self.end_headers()

    return Handler


def check_manifest(manifest_path: Path = EXT_DIR / "manifest.json") -> list[str]:
    """Problems with the manifest's permission set (empty list = fine)."""
    try:
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        return [f"manifest.json unreadable: {exc}"]
    problems: list[str] = []
    if manifest.get("permissions") != EXPECTED_PERMISSIONS:
        problems.append(f"permissions {manifest.get('permissions')!r} != {EXPECTED_PERMISSIONS!r}")
    optional = GOZCU_ORIGINS + SCREENSHOT_ORIGINS
    if manifest.get("optional_host_permissions") != optional:
        problems.append(f"optional_host_permissions {manifest.get('optional_host_permissions')!r} != {optional!r}")
    problems.extend(f"manifest has {key}" for key in FORBIDDEN_KEYS if key in manifest)
    if "<all_urls>" in json.dumps({k: v for k, v in manifest.items() if k != "optional_host_permissions"}):
        problems.append("<all_urls> outside optional_host_permissions")
    return problems


def check_whitelist() -> tuple[bool | None, str]:
    """(True, ...) when lib/models-whitelist.js matches config/models.yaml, (None, ...) when PyYAML
    is missing (the check is skipped), (False, ...) when the module is stale."""
    sys.dont_write_bytecode = True  # no __pycache__ inside extension/ (Chrome refuses "_" folders)
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    try:
        import make_whitelist  # noqa: PLC0415 - optional: needs PyYAML (the project venv has it)
    except ImportError as exc:
        return None, f"PyYAML yok ({exc})"
    finally:
        sys.path.pop(0)
    data = make_whitelist.build()
    current = make_whitelist.OUTPUT.read_text(encoding="utf-8") if make_whitelist.OUTPUT.exists() else ""
    ok = current == make_whitelist.render(data)
    return ok, f"{len(data['entries'])} families, {sum(e['fav'] for e in data['entries'])} favourites"


def find_chrome(explicit: str | None) -> Path:
    """Return a Chrome/Chromium/Edge binary or exit with a message."""
    candidates = [Path(explicit)] if explicit else []
    if os.environ.get("CHROME_PATH"):
        candidates.append(Path(os.environ["CHROME_PATH"]))
    candidates += CHROME_CANDIDATES
    for path in candidates:
        if path and path.is_file():
            return path
    sys.exit("Chrome not found; pass --chrome PATH.")


def stop_process(proc: subprocess.Popen) -> None:
    """Stop Chrome and its child processes."""
    if proc.poll() is not None:
        return
    if sys.platform == "win32":
        subprocess.run(["taskkill", "/T", "/F", "/PID", str(proc.pid)], capture_output=True, check=False)
    else:
        proc.terminate()
    try:
        proc.wait(timeout=15)
    except subprocess.TimeoutExpired:
        proc.kill()


def remove_tree(path: Path) -> None:
    """Delete the temporary profile (Chrome may hold files for a moment after exit)."""
    for _ in range(10):
        shutil.rmtree(path, ignore_errors=True)
        if not path.exists():
            return
        time.sleep(0.5)


def print_results(state: RunState) -> int:
    """Print a readable report; return the process exit code."""
    for message in state.fatal:
        print(f"FATAL {message}")
    if not state.results:
        print("No results received.")
        return 2
    results = state.results.get("results", [])
    for r in results:
        if r.get("ok"):
            print(f"PASS  {r['name']} ({r.get('ms', 0)} ms)")
        else:
            print(f"FAIL  {r['name']}")
            for line in str(r.get("error", "")).splitlines():
                print(f"      {line}")
    failed = sum(1 for r in results if not r.get("ok"))
    print(f"\n{len(results) - failed} passed, {failed} failed  [{state.results.get('userAgent', '')}]")
    return 1 if failed or not results or state.fatal else 0


def main() -> int:
    """Serve, run headless Chrome, collect the results."""
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(errors="backslashreplace")  # Turkish messages on a cp1252 pipe
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--chrome", help="path to chrome.exe / chromium")
    parser.add_argument("--timeout", type=float, default=180.0, help="seconds to wait for the results")
    args = parser.parse_args()

    manifest_problems = check_manifest()
    for problem in manifest_problems:
        print(f"FAIL  manifest: {problem}")
    if not manifest_problems:
        print("PASS  manifest: permission set (5 API permissions; optional only: 2 Gözcü sites + <all_urls> for screenshots)")
    fresh, detail = check_whitelist()
    if fresh is None:
        print(f"SKIP  whitelist: {detail}")
    elif fresh:
        print(f"PASS  whitelist: lib/models-whitelist.js matches config/models.yaml ({detail})")
    else:
        print("FAIL  whitelist: lib/models-whitelist.js is stale; run extension/tools/make_whitelist.py")
        manifest_problems.append("stale whitelist")

    chrome = find_chrome(args.chrome)
    state = RunState()
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), make_handler(state))
    port = server.server_address[1]
    threading.Thread(target=server.serve_forever, daemon=True).start()
    profile = Path(tempfile.mkdtemp(prefix="kelepir-ext-test-"))
    command = [
        str(chrome),
        "--headless=new",
        f"--user-data-dir={profile}",
        "--no-first-run",
        "--no-default-browser-check",
        "--disable-extensions",
        "--disable-background-networking",
        "--disable-component-update",
        "--disable-sync",
        "--disable-default-apps",
        "--no-proxy-server",
        "--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE 127.0.0.1",
        "--window-size=1280,1100",
        "--mute-audio",
        f"http://127.0.0.1:{port}{RUNNER_PATH}",
    ]
    print(f"Chrome: {chrome}\nServing {EXT_DIR} on http://127.0.0.1:{port}{RUNNER_PATH} (other hosts blocked)")
    proc = subprocess.Popen(command, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        deadline = time.monotonic() + args.timeout
        while state.results is None and time.monotonic() < deadline:
            state.event.wait(timeout=1.0)
            state.event.clear()
            if state.load_failed and state.results is None:
                # A load/parse error means no results will come; allow a short grace period.
                grace = time.monotonic() + 5
                while state.results is None and time.monotonic() < grace:
                    time.sleep(0.2)
                break
            if proc.poll() is not None:
                break
    finally:
        stop_process(proc)
        server.shutdown()
        remove_tree(profile)
    code = print_results(state)
    return 1 if manifest_problems and code == 0 else code


if __name__ == "__main__":
    sys.exit(main())
