"""Shared pytest fixtures and marker handling (owner: CONTRACTS; request changes via report).

Fixtures:
- ``tmp_env``: isolated environment (KELEPIR_DATA_DIR, USERPROFILE and HOME under tmp_path).
- ``settings``: repo ``config/settings.yaml`` loaded inside ``tmp_env``.
- ``paths``: resolved paths for ``settings`` (all under tmp_path).
- ``db``: migrated, open :class:`~kelepir.db.connection.Database` in tmp_path (closed after).
Markers: ``network`` (needs KELEPIR_NETWORK_TESTS=1), ``live_claude`` (needs KELEPIR_LIVE_CLAUDE=1).
"""

from __future__ import annotations

import os
from collections.abc import AsyncIterator
from pathlib import Path

import pytest

from kelepir.config import loader as _loader
from kelepir.config.loader import load_settings, resolve_paths
from kelepir.config.settings import AiSection, FocusSection, ResolvedPaths, Settings
from kelepir.db.connection import Database

REPO_ROOT = Path(__file__).resolve().parents[1]
CONFIG_DIR = REPO_ROOT / "tests" / "fixtures" / "config_ref"  # reference profile (see its README)
# Module-level loads (load_settings() at import time) read the reference profile too.
os.environ["KELEPIR_CONFIG_DIR"] = str(CONFIG_DIR)
FIXTURES_DIR = Path(__file__).resolve().parent / "fixtures"

# decisions.md U34: the owner's config/settings.yaml switches the AI off (``ai.provider: none``) and
# narrows the search to his focus families (``focus``). The suite tests the general behaviour, so
# every Settings read from a settings.yaml gets these two sections with their neutral defaults; the
# U34 tests set them explicitly (``Settings.model_copy``) and test_config_u34 reads the file itself.
# KELEPIR_TEST_OWNER_SETTINGS=1 loads the file as it is.
OWNER_ONLY_ENV = "KELEPIR_TEST_OWNER_SETTINGS"
_original_load_file = _loader._load_file


def _load_file_neutral(model_cls, filename, path, cfg_dir):  # type: ignore[no-untyped-def]
    model = _original_load_file(model_cls, filename, path, cfg_dir)
    if isinstance(model, Settings) and os.environ.get(OWNER_ONLY_ENV) != "1":
        model = model.model_copy(update={"ai": AiSection(), "focus": FocusSection()})
    return model


_loader._load_file = _load_file_neutral


def pytest_collection_modifyitems(config: pytest.Config, items: list[pytest.Item]) -> None:
    run_network = os.environ.get("KELEPIR_NETWORK_TESTS") == "1"
    run_claude = os.environ.get("KELEPIR_LIVE_CLAUDE") == "1"
    skip_network = pytest.mark.skip(reason="network test: set KELEPIR_NETWORK_TESTS=1 to run")
    skip_claude = pytest.mark.skip(reason="live claude test: set KELEPIR_LIVE_CLAUDE=1 to run")
    for item in items:
        if "network" in item.keywords and not run_network:
            item.add_marker(skip_network)
        if "live_claude" in item.keywords and not run_claude:
            item.add_marker(skip_claude)


@pytest.fixture
def tmp_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> dict[str, str]:
    """Point the data dir and the user profile/home to tmp_path (no real Downloads/data use)."""
    data_dir = tmp_path / "data"
    home = tmp_path / "home"
    home.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("KELEPIR_DATA_DIR", str(data_dir))
    monkeypatch.setenv("USERPROFILE", str(home))
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("KELEPIR_CONFIG_DIR", str(CONFIG_DIR))  # public export: the reference configuration
    # A developer's/server's external secrets file must never be read or written by tests.
    monkeypatch.delenv("KELEPIR_SECRETS_FILE", raising=False)
    return {"KELEPIR_DATA_DIR": str(data_dir), "USERPROFILE": str(home), "HOME": str(home)}


@pytest.fixture
def settings(tmp_env: dict[str, str]) -> Settings:
    return load_settings(CONFIG_DIR / "settings.yaml")


@pytest.fixture
def paths(settings: Settings, tmp_env: dict[str, str]) -> ResolvedPaths:
    return resolve_paths(settings)


@pytest.fixture
async def db(tmp_path: Path) -> AsyncIterator[Database]:
    database = await Database.connect(tmp_path / "test.db", backups_dir=tmp_path / "backups")
    try:
        yield database
    finally:
        await database.close()
