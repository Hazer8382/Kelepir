"""Start the whole app for a few seconds on a throw-away copy, check every panel page, shut down.

Usage (from the repo root)::

    .\\.venv\\Scripts\\python.exe scripts\\panel_smoke.py [--port N] [--seconds 3] [--keep]

It never touches the real ``data/`` folder or the user's Downloads: the app runs against a
temporary copy of ``config/`` with a temporary ``KELEPIR_DATA_DIR`` and user profile (so the
database, secrets and the watched folder are throw-away), binds to 127.0.0.1 on a free port
(never 8765, the user's own panel) and refuses to start when the temporary data folder's instance
lock is held. Telegram and IMAP stay off (the temporary secrets file is empty); the first
corporate crawl would only start after 5 minutes. It runs exactly what ``python -m kelepir panel``
runs (scheduler, job runner, watched folder). Exit code 0 = every page answered 200 and the app
stopped cleanly.
"""

from __future__ import annotations

import argparse
import asyncio
import os
import re
import shutil
import socket
import sys
import tempfile
import time
from pathlib import Path

from kelepir.app import main as app_main
from kelepir.app.runtime import data_dir_in_use
from kelepir.net.http import make_async_client

PAGES = ("/", "/analiz", "/aranacaklar", "/takip", "/elenenler", "/durum", "/ayarlar", "/saglik")
USER_PANEL_PORT = 8765
HOST = "127.0.0.1"
REPO_CONFIG = Path(__file__).resolve().parents[1] / "config"


def free_port() -> int:
    """A currently free TCP port on 127.0.0.1 (never the user's panel port)."""
    while True:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
            sock.bind((HOST, 0))
            port = int(sock.getsockname()[1])
        if port != USER_PANEL_PORT:
            return port


def prepare_environment(root: Path, *, config_source: Path = REPO_CONFIG) -> dict[str, str]:
    """Create the throw-away config copy, data folder and user profile under ``root``; returns
    the environment overrides that point the app at them."""
    config = root / "config"
    shutil.copytree(config_source, config)
    data, home = root / "data", root / "home"
    data.mkdir(parents=True, exist_ok=True)
    home.mkdir(parents=True, exist_ok=True)
    # KELEPIR_SKIP_WIZARD: the empty copy would otherwise send every page to the first-run wizard
    # (release 1.1, /kurulum); this smoke test checks the panel pages themselves.
    return {"KELEPIR_CONFIG_DIR": str(config), "KELEPIR_DATA_DIR": str(data), "USERPROFILE": str(home),
            "HOME": str(home), "KELEPIR_SKIP_WIZARD": "1"}


def apply_environment(env: dict[str, str]) -> None:
    os.environ.update(env)
    os.environ.pop("KELEPIR_SECRETS_FILE", None)  # secrets must come from the temporary data folder


async def _check(port: int, seconds: float, data_dir: Path) -> int:
    if data_dir_in_use(data_dir):
        print(f"HATA: {data_dir} başka bir Kelepir Radar tarafından kullanılıyor; duman testi başlatılmadı.")
        return 1
    stop = asyncio.Event()
    app_task = asyncio.create_task(app_main.run(open_browser=False, host=HOST, port=port, stop=stop,
                                                install_signals=False))
    failures = 0
    async with make_async_client(None, min_interval_s=0, timeout=10) as client:
        base = f"http://{HOST}:{port}"
        for _ in range(150):
            await asyncio.sleep(0.1)
            if app_task.done():
                break
            try:
                await client.get(base + "/saglik")
                break
            except Exception:  # noqa: BLE001 - not listening yet
                continue
        if app_task.done():
            exc = app_task.exception()
            print(f"HATA: uygulama başlamadı: {exc}")
            return 1
        listing_ids: list[int] = []
        for path in PAGES:
            started = time.monotonic()
            response = await client.get(base + path)
            elapsed = (time.monotonic() - started) * 1000
            ok = response.status_code == 200 or (path == "/saglik" and response.status_code == 503)
            failures += 0 if ok else 1
            print(f"{'OK ' if ok else 'HATA'} {response.status_code} {path:<13} {len(response.content):>7} bayt "
                  f"{elapsed:6.0f} ms")
            if path in ("/", "/elenenler"):
                listing_ids = sorted({*listing_ids, *(int(x) for x in re.findall(r'href="/ilan/(\d+)"', response.text))})
        for listing_id in listing_ids[:8]:
            response = await client.get(f"{base}/ilan/{listing_id}")
            ok = response.status_code == 200
            failures += 0 if ok else 1
            print(f"{'OK ' if ok else 'HATA'} {response.status_code} /ilan/{listing_id:<8} {len(response.content):>7} bayt")
        health = (await client.get(base + "/saglik")).json()
        print("Sağlık:", "iyi" if health.get("ok") else "sorun var",
              "·", ", ".join(f"{i['name']}={i['status']}" for i in health.get("items", [])))
        await asyncio.sleep(seconds)
    stop.set()
    try:
        await asyncio.wait_for(app_task, timeout=60)
    except Exception as exc:  # noqa: BLE001
        print(f"HATA: uygulama temiz kapanmadı: {type(exc).__name__}: {exc}")
        return 1
    print("Uygulama temiz kapandı." if failures == 0 else f"{failures} sayfa hatalı.")
    return 1 if failures else 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Kelepir Radar panel duman testi (geçici kopya üzerinde)")
    parser.add_argument("--port", type=int, default=None, help="boş bir port (varsayılan: otomatik)")
    parser.add_argument("--seconds", type=float, default=3.0, help="sayfalardan sonra açık kalma süresi")
    parser.add_argument("--keep", action="store_true", help="geçici klasörü silme (inceleme için)")
    args = parser.parse_args(argv)
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if reconfigure is not None:
            reconfigure(errors="replace")
    if args.port == USER_PANEL_PORT:
        print(f"HATA: {USER_PANEL_PORT} kullanıcının panel portu; duman testi başka bir portta çalışır.")
        return 2
    port = args.port or free_port()
    root = Path(tempfile.mkdtemp(prefix="kelepir_smoke_"))
    try:
        env = prepare_environment(root)
        apply_environment(env)
        print(f"Geçici klasör: {root} · port {port}")
        return asyncio.run(_check(port, args.seconds, Path(env["KELEPIR_DATA_DIR"])))
    finally:
        if args.keep:
            print(f"Geçici klasör korunuyor: {root}")
        else:
            shutil.rmtree(root, ignore_errors=True)


if __name__ == "__main__":
    raise SystemExit(main())
