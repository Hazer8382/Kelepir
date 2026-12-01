"""Write ``kelepir-launcher.json`` for the Windows Setup.exe (release 1.1).

Run by the installer with the bundled Python after the files are copied::

    python\\python.exe -I tools\\launcher_config.py --root <install dir> --data-dir <dir>
        [--autostart 0|1] [--port N] [--host H]

Only the given keys change; the others (e.g. a port the user set) are kept, so an upgrade keeps the
file. Uses ``kelepir.ops.launcher.save_launcher_config`` (atomic merge) from the installed sources;
the same schema is written directly when that module cannot be imported. Exit code 0 = written.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import tempfile
from pathlib import Path
from typing import Any

DEFAULTS: dict[str, Any] = {"data_dir": None, "port": 8765, "host": "127.0.0.1", "autostart": False}
FILE_NAME = "kelepir-launcher.json"


def parse_args(argv: list[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="kelepir-launcher.json yazar")
    parser.add_argument("--root", required=True, type=Path)
    parser.add_argument("--data-dir", default=None)
    parser.add_argument("--autostart", choices=("0", "1"), default=None)
    parser.add_argument("--port", type=int, default=None)
    parser.add_argument("--host", default=None)
    return parser.parse_args(argv)


def changes(args: argparse.Namespace) -> dict[str, Any]:
    out: dict[str, Any] = {}
    if args.data_dir:
        out["data_dir"] = str(Path(args.data_dir))
    if args.autostart is not None:
        out["autostart"] = args.autostart == "1"
    if args.port is not None:
        if not 1 <= args.port <= 65535:
            raise SystemExit(f"gecersiz port: {args.port}")
        out["port"] = args.port
    if args.host:
        out["host"] = args.host.strip()
    return out


def save_fallback(root: Path, update: dict[str, Any]) -> Path:
    """Same schema and merge rule as kelepir.ops.launcher, for when the module is unavailable."""
    path = root / FILE_NAME
    current: dict[str, Any] = {}
    try:
        loaded = json.loads(path.read_text(encoding="utf-8-sig"))
        if isinstance(loaded, dict):
            current = loaded
    except (OSError, ValueError):
        pass
    merged = {**DEFAULTS, **current, **update}
    fd, tmp = tempfile.mkstemp(prefix=".kelepir-launcher-", suffix=".tmp", dir=str(root))
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as handle:
            handle.write(json.dumps(merged, ensure_ascii=False, indent=2) + "\n")
        os.replace(tmp, path)
    except BaseException:
        if os.path.exists(tmp):
            os.unlink(tmp)
        raise
    return path


def main(argv: list[str]) -> int:
    args = parse_args(argv)
    root = args.root.resolve()
    update = changes(args)
    sys.path.insert(0, str(root / "src"))
    try:
        from kelepir.ops.launcher import save_launcher_config
    except ImportError:
        path = save_fallback(root, update)
        print(f"yazildi (yedek yol): {path}")
        return 0
    path = save_launcher_config(root, update)
    print(f"yazildi: {path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
