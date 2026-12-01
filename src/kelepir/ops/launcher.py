"""Launcher configuration ``kelepir-launcher.json`` in the app/install root (release 1.1). Owner: D.

Shared contract of the start-up paths (kur.ps1 script install, the Windows Setup.exe, the launchers
baslat.ps1/.cmd and ``python -m kelepir``)::

    {"data_dir": "<absolute path>", "port": 8765, "host": "127.0.0.1", "autostart": false}

Every key is optional. When ``KELEPIR_DATA_DIR`` is not set in the environment, the launchers and
``python -m kelepir`` take ``data_dir`` from this file (:func:`apply_launcher_env`). The first-run
wizard's storage step writes ``data_dir`` (:func:`save_launcher_config`, atomic, other keys kept).
No side effects at import time; I/O only when a function is called.
"""

from __future__ import annotations

import contextlib
import json
import logging
import os
import tempfile
from collections.abc import Mapping, MutableMapping
from pathlib import Path
from typing import Any

log = logging.getLogger(__name__)

LAUNCHER_FILE = "kelepir-launcher.json"
ENV_DATA_DIR = "KELEPIR_DATA_DIR"
DEFAULTS: dict[str, Any] = {"data_dir": None, "port": 8765, "host": "127.0.0.1", "autostart": False}


def launcher_path(root: Path) -> Path:
    """``<root>/kelepir-launcher.json``."""
    return Path(root) / LAUNCHER_FILE


def _clean(raw: Mapping[str, Any]) -> dict[str, Any]:
    """Known keys with sane types; unknown keys are kept as they are (other tools may add some)."""
    out: dict[str, Any] = dict(raw)
    data_dir = raw.get("data_dir")
    out["data_dir"] = str(data_dir).strip() if isinstance(data_dir, str) and data_dir.strip() else None
    port = raw.get("port")
    out["port"] = port if isinstance(port, int) and not isinstance(port, bool) and 1 <= port <= 65535 \
        else DEFAULTS["port"]
    host = raw.get("host")
    out["host"] = host.strip() if isinstance(host, str) and host.strip() else DEFAULTS["host"]
    out["autostart"] = bool(raw.get("autostart", False))
    return out


def load_launcher_config(root: Path) -> dict[str, Any]:
    """The launcher configuration (defaults for missing keys; a missing or broken file = defaults,
    a broken one is logged). UTF-8 with or without BOM."""
    path = launcher_path(root)
    try:
        raw = json.loads(path.read_text(encoding="utf-8-sig"))
    except FileNotFoundError:
        return dict(DEFAULTS)
    except (OSError, ValueError, UnicodeDecodeError):
        log.warning("launcher file %s unreadable; defaults used", path)
        return dict(DEFAULTS)
    if not isinstance(raw, Mapping):
        log.warning("launcher file %s is not a JSON object; defaults used", path)
        return dict(DEFAULTS)
    return _clean(raw)


def save_launcher_config(root: Path, cfg: Mapping[str, Any]) -> Path:
    """Merge ``cfg`` into the file (other keys kept) and write it atomically (temp file + replace).
    Raises :class:`OSError` when the folder is not writable (e.g. Program Files without rights)."""
    path = launcher_path(root)
    current: dict[str, Any] = {}
    if path.exists():
        current = load_launcher_config(root)
    merged = _clean({**DEFAULTS, **current, **dict(cfg)})
    text = json.dumps(merged, ensure_ascii=False, indent=2) + "\n"
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=".kelepir-launcher-", suffix=".tmp", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as handle:
            handle.write(text)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp, path)
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(tmp)
        raise
    return path


def apply_launcher_env(root: Path, env: MutableMapping[str, str] | None = None) -> str | None:
    """Set ``KELEPIR_DATA_DIR`` from the launcher file when the environment has none (CLI start).
    Returns the value applied (None = nothing changed)."""
    target = os.environ if env is None else env
    if target.get(ENV_DATA_DIR):
        return None
    value = load_launcher_config(root).get("data_dir")
    if value:
        target[ENV_DATA_DIR] = str(value)
        return str(value)
    return None


__all__ = [
    "DEFAULTS",
    "LAUNCHER_FILE",
    "apply_launcher_env",
    "launcher_path",
    "load_launcher_config",
    "save_launcher_config",
]
