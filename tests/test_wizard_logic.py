"""Wizard logic (release 1.1, workstream D): free-space check with a fake disk_usage, atomic secrets
writer that never echoes values, the launcher file (kelepir.ops.launcher), the setup gate and the
CLI entry (no command = panel; `kurulum`)."""

from __future__ import annotations

import os
from collections import namedtuple
from pathlib import Path
from typing import Any

import pytest
from helpers_ui import NoHttp, seed_listing

from kelepir import cli
from kelepir.config import profile as P
from kelepir.config.loader import load_all, load_secrets, resolve_paths, load_settings
from kelepir.core.context import AppContext
from kelepir.core.errors import KelepirError
from kelepir.db.connection import Database
from kelepir.ops import launcher
from kelepir.ui import wizard as wz

CONFIG_DIR = Path(__file__).resolve().parents[1] / "tests" / "fixtures" / "config_ref"
GB = 1024**3
Usage = namedtuple("Usage", "total used free")


def _usage(free: int) -> Any:
    return lambda path: Usage(100 * GB, 0, free)


# --------------------------------------------------------------------------- storage


def test_storage_check_blocks_below_2_gb_and_recommends_5(tmp_path: Path) -> None:
    folder = tmp_path / "veri"
    low = wz.check_storage(str(folder), disk_usage=_usage(int(1.5 * GB)))
    assert not low.ok and "en az 2 GB" in low.message and "1,5 GB" in low.message
    mid = wz.check_storage(str(folder), disk_usage=_usage(3 * GB))
    assert mid.ok and mid.warning and "5 GB" in mid.warning and "oluşturulacak" in mid.message
    folder.mkdir()
    big = wz.check_storage(str(folder), disk_usage=_usage(20 * GB))
    assert big.ok and big.warning is None and "var" in big.message
    assert not list(folder.iterdir())  # the write probe is removed again


def test_storage_check_rejects_bad_paths(tmp_path: Path) -> None:
    assert not wz.check_storage("", disk_usage=_usage(10 * GB)).ok
    assert "Tam yol" in wz.check_storage("goreli", disk_usage=_usage(10 * GB)).message
    file = tmp_path / "dosya.txt"
    file.write_text("x", encoding="utf-8")
    assert "dosya" in wz.check_storage(str(file), disk_usage=_usage(10 * GB)).message

    def broken(path: str) -> Any:
        raise OSError("no disk")

    assert "okunamadı" in wz.check_storage(str(tmp_path), disk_usage=broken).message


# --------------------------------------------------------------------------- secrets


def _paths(tmp_env: dict[str, str]) -> Any:
    return resolve_paths(load_settings(CONFIG_DIR / "settings.yaml"), cfg_dir=CONFIG_DIR)


def test_write_secrets_keeps_comments_and_other_keys(tmp_env: dict[str, str]) -> None:
    paths = _paths(tmp_env)
    secrets = wz.write_secrets(paths, top={"panel_password": "p" * 20},
                               sections={"ai_keys": {"openai": "sk-o-123"}, "telegram": {"chat_id": 77}})
    assert secrets.panel_password.get_secret_value() == "p" * 20
    assert secrets.ai_keys.openai.get_secret_value() == "sk-o-123" and secrets.telegram.chat_id == 77
    text = paths.secrets_path.read_text(encoding="utf-8")
    assert "gizli bilgiler ÖRNEĞİ" in text  # the example's comments survive
    again = wz.write_secrets(paths, sections={"ai_keys": {"gemini": "g-1"}})
    assert again.ai_keys.openai.get_secret_value() == "sk-o-123" and again.ai_keys.gemini.get_secret_value() == "g-1"
    assert not [p for p in paths.secrets_path.parent.iterdir() if p.name.endswith(".tmp")]


def test_write_secrets_is_atomic_and_never_echoes(tmp_env: dict[str, str], monkeypatch: pytest.MonkeyPatch) -> None:
    paths = _paths(tmp_env)
    wz.write_secrets(paths, top={"panel_password": "eski-parola-1234567"})
    before = paths.secrets_path.read_bytes()

    def fail(*args: Any, **kwargs: Any) -> None:
        raise OSError("disk full")

    monkeypatch.setattr(os, "replace", fail)
    with pytest.raises(KelepirError) as caught:
        wz.write_secrets(paths, top={"panel_password": "yeni-gizli-parola-99999"})
    assert "yeni-gizli" not in str(caught.value)
    monkeypatch.undo()
    assert paths.secrets_path.read_bytes() == before  # unchanged, no half-written file
    assert not [p for p in paths.secrets_path.parent.iterdir() if p.name.endswith(".tmp")]
    with pytest.raises(KelepirError) as invalid:
        wz.write_secrets(paths, sections={"telegram": {"chat_id": "abc-SECRET"}})
    assert "SECRET" not in str(invalid.value)
    assert load_secrets(paths.secrets_path).panel_password.get_secret_value() == "eski-parola-1234567"


def test_external_secrets_file_is_not_written(tmp_env: dict[str, str], monkeypatch: pytest.MonkeyPatch,
                                              tmp_path: Path) -> None:
    monkeypatch.setenv("KELEPIR_SECRETS_FILE", str(tmp_path / "dis.yaml"))
    paths = _paths(tmp_env)
    with pytest.raises(KelepirError, match="KELEPIR_SECRETS_FILE"):
        wz.write_secrets(paths, top={"panel_password": "x" * 16})


# --------------------------------------------------------------------------- launcher file


def test_launcher_config_roundtrip_merge_and_env(tmp_path: Path) -> None:
    assert launcher.load_launcher_config(tmp_path) == launcher.DEFAULTS
    launcher.launcher_path(tmp_path).write_text('\ufeff{"port": 9000, "autostart": true, "extra": 1}',
                                                encoding="utf-8")
    launcher.save_launcher_config(tmp_path, {"data_dir": str(tmp_path / "veri")})
    cfg = launcher.load_launcher_config(tmp_path)
    assert cfg["port"] == 9000 and cfg["autostart"] is True and cfg["extra"] == 1
    assert cfg["data_dir"] == str(tmp_path / "veri") and cfg["host"] == "127.0.0.1"
    assert not launcher.launcher_path(tmp_path).read_bytes().startswith(b"\xef\xbb\xbf")
    env: dict[str, str] = {}
    assert launcher.apply_launcher_env(tmp_path, env) == str(tmp_path / "veri")
    assert env["KELEPIR_DATA_DIR"] == str(tmp_path / "veri")
    env = {"KELEPIR_DATA_DIR": "C:/elle"}
    assert launcher.apply_launcher_env(tmp_path, env) is None and env["KELEPIR_DATA_DIR"] == "C:/elle"
    launcher.launcher_path(tmp_path).write_text("{bozuk", encoding="utf-8")
    assert launcher.load_launcher_config(tmp_path) == launcher.DEFAULTS


def test_remember_data_dir_reports_an_unwritable_folder(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    ok, note = wz.remember_data_dir(tmp_path, "D:/Veri")
    assert ok and launcher.load_launcher_config(tmp_path)["data_dir"] == "D:/Veri"

    def fail(root: Path, cfg: Any) -> Path:
        raise PermissionError("denied")

    monkeypatch.setattr(wz, "save_launcher_config", fail)
    ok, note = wz.remember_data_dir(tmp_path, "E:/Veri")
    assert not ok and "KELEPIR_DATA_DIR=E:/Veri" in note


# --------------------------------------------------------------------------- gate


async def test_setup_needed_rules(tmp_env: dict[str, str], db: Database, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv(wz.ENV_SKIP, raising=False)
    ctx = AppContext(config=load_all(CONFIG_DIR), db=db, http=NoHttp())
    assert await wz.setup_needed(ctx)
    assert not await wz.setup_needed(ctx, env={wz.ENV_SKIP: "1"})
    P.save_profile(P.profile_path(ctx.config.paths), P.Profile())
    assert not await wz.setup_needed(ctx)
    P.profile_path(ctx.config.paths).unlink()
    await seed_listing(db)
    assert not await wz.setup_needed(ctx)
    assert ctx.extras[wz.HAS_DATA_KEY] is True


async def test_draft_roundtrip_and_initial_defaults(tmp_env: dict[str, str], db: Database) -> None:
    ctx = AppContext(config=load_all(CONFIG_DIR), db=db, http=NoHttp())
    draft = wz.load_draft(ctx)
    assert draft.profile.ai.provider == "none" and draft.done == []
    draft.profile = draft.profile.model_copy(update={"mode": "server"})
    draft.mark("mod")
    wz.save_draft(ctx, draft)
    again = wz.load_draft(ctx)
    assert again.profile.mode == "server" and again.done == ["mod"]
    wz.draft_path(ctx).write_text("{bozuk", encoding="utf-8")
    assert wz.load_draft(ctx).done == []


def test_model_choices_have_cost_notes() -> None:
    choices = wz.model_choices("anthropic")
    assert choices[0][0] == "claude-opus-5-5" and "önerilen" in choices[0][1]
    assert any("ucuz" in note for _m, note in choices[1:])
    assert wz.model_choices("none") == []
    assert [m for m, _n in wz.model_choices("claude_cli")] == ["opus", "sonnet"]


# --------------------------------------------------------------------------- CLI entry


def test_no_command_starts_the_panel_and_kurulum_is_a_command(monkeypatch: pytest.MonkeyPatch,
                                                              tmp_env: dict[str, str]) -> None:
    seen: list[str] = []
    monkeypatch.setitem(cli.COMMANDS, "panel", lambda args: seen.append("panel") or 0)
    monkeypatch.setitem(cli.COMMANDS, "kurulum", lambda args: seen.append("kurulum") or 0)
    assert cli.main([]) == 0
    assert cli.main(["kurulum"]) == 0
    assert seen == ["panel", "kurulum"]
