"""INTEGRATION: scripts/panel_smoke.py runs on a throw-away copy (never data/, never port 8765)."""

from __future__ import annotations

import importlib.util
import os
from pathlib import Path
from types import ModuleType

import pytest

REPO = Path(__file__).resolve().parents[1]
SCRIPT = REPO / "scripts" / "panel_smoke.py"


def _load() -> ModuleType:
    spec = importlib.util.spec_from_file_location("panel_smoke_under_test", SCRIPT)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_prepare_environment_points_everything_at_a_temp_copy(tmp_path: Path) -> None:
    smoke = _load()
    env = smoke.prepare_environment(tmp_path / "root")
    assert Path(env["KELEPIR_CONFIG_DIR"], "settings.yaml").is_file()
    for key in ("KELEPIR_CONFIG_DIR", "KELEPIR_DATA_DIR", "USERPROFILE", "HOME"):
        assert Path(env[key]).is_relative_to(tmp_path), key
    assert smoke.free_port() != smoke.USER_PANEL_PORT


def test_refuses_the_users_panel_port(capsys: pytest.CaptureFixture[str]) -> None:
    assert _load().main(["--port", "8765"]) == 2
    assert "8765" in capsys.readouterr().out


def test_full_smoke_run_on_a_throwaway_copy(tmp_env: dict[str, str], monkeypatch: pytest.MonkeyPatch,
                                            capsys: pytest.CaptureFixture[str]) -> None:
    # record the current values so whatever the script sets is undone after the test
    for key in ("KELEPIR_DATA_DIR", "USERPROFILE", "HOME"):
        monkeypatch.setenv(key, os.environ[key])
    monkeypatch.setenv("KELEPIR_SKIP_WIZARD", "1")  # the script sets it; undone after the test
    monkeypatch.setenv("KELEPIR_CONFIG_DIR", str(REPO / "tests" / "fixtures" / "config_ref"))
    monkeypatch.delenv("KELEPIR_SECRETS_FILE", raising=False)
    test_data = Path(tmp_env["KELEPIR_DATA_DIR"])
    assert _load().main(["--seconds", "0"]) == 0
    out = capsys.readouterr().out
    assert "Uygulama temiz kapandı." in out and "HATA" not in out
    root = Path(out.split("Geçici klasör: ", 1)[1].split(" · ", 1)[0])
    assert not root.exists()  # the throw-away copy was removed
    assert not (test_data / "kelepir.db").exists()  # the configured data folder was never used
