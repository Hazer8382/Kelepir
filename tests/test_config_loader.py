"""config/loader.py + config/settings.py: settings.yaml, paths, overrides, secrets."""

from __future__ import annotations

from datetime import time
from pathlib import Path

import pytest

from kelepir.config import loader
from kelepir.config.settings import ClaudeCaps, Secrets, Settings, TierThresholds
from kelepir.core.enums import JobKind, SellerType, Tier
from kelepir.core.errors import ConfigError

CONFIG_DIR = Path(__file__).resolve().parents[1] / "tests" / "fixtures" / "config_ref"


def _write(path: Path, text: str) -> Path:
    path.write_text(text, encoding="utf-8")
    return path


def test_settings_yaml_matches_spec(settings: Settings) -> None:
    assert settings.price.band_min == 950_000
    assert settings.price.band_max == 1_300_000
    assert settings.price.budget_after_negotiation == 1_150_000
    assert settings.price.kdv_multiplier == pytest.approx(1.20)
    t = settings.thresholds
    assert (t.detail.P1, t.detail.P2, t.detail.P3, t.detail.P4) == (-8, -10, -15, -15)
    assert (t.row.P1, t.row.P2, t.row.P3, t.row.P4) == (-10, -12, -18, -18)
    assert t.risky_cheap_pp == -22 and t.low_confidence_pp == -12
    assert t.p_budget_alinir == 0.5 and t.p_budget_ara_min == 0.2
    d = settings.distance
    assert d.base_city == "Konya" and d.same_city_pp == 0 and d.beyond_pp == 6
    assert [(b.max_km, b.pp) for b in d.bands] == [(300, 2), (600, 4)]
    n = settings.notifications
    assert (n.quiet_hours.start, n.quiet_hours.end) == (time(23, 0), time(8, 0))
    assert n.loud_budget_presets == {"az": 4, "normal": 8, "cok": 15} and n.loud_budget == 8
    c = settings.claude
    assert c.binary == "auto" and c.model == "opus" and c.max_turns == 12
    assert c.caps.auto_daily_development == 150 and c.caps.auto_daily_production == 150  # U24: ~100 new/day + backlog
    assert settings.http.user_agent == "KelepirRadar/1.0 (kisisel kullanim)"
    assert settings.ui.host == "127.0.0.1" and settings.ui.port == 8765
    assert settings.paths.watch_dir.endswith("Downloads/Kelepir/gelen")
    assert settings.paths.processed_dir.endswith("Downloads/Kelepir/islenen")


def test_shipped_defaults_for_toggles() -> None:
    """Shipped defaults (the user may change these toggles later in settings/overrides)."""
    defaults = Settings()
    assert defaults.telegram.enabled is False
    assert defaults.claude.caps.auto_daily_cap == 150  # U24
    assert defaults.sources.imap.enabled is False and defaults.sources.watch_folder.enabled is True


def test_defaults_equal_spec_values() -> None:
    defaults = Settings()
    assert defaults.price.band_min == 500_000 and defaults.thresholds.detail.P1 == -8
    assert defaults.valuation.negotiation[SellerType.PRIVATE].floor_pct == 2


def test_threshold_helpers() -> None:
    thresholds = TierThresholds(P1=-8, P2=-10, P3=-15, P4=-15)
    assert thresholds.fraction_for(Tier.P1) == pytest.approx(-0.08)
    with pytest.raises(ValueError):
        thresholds.pp_for(Tier.X)
    assert ClaudeCaps(phase="production").auto_daily_cap == 150  # U24


def test_resolve_paths_uses_env(tmp_env: dict[str, str], settings: Settings) -> None:
    paths = loader.resolve_paths(settings)
    data = Path(tmp_env["KELEPIR_DATA_DIR"])
    home = Path(tmp_env["USERPROFILE"])
    assert paths.data_dir == data
    assert paths.db_path == data / "kelepir.db"
    assert paths.secrets_path == data / "secrets.yaml"
    assert paths.backups_dir == data / "backups" and paths.analiz_dir == data / "analiz"
    assert paths.watch_dir == home / "Downloads" / "Kelepir" / "gelen"
    assert paths.processed_dir == home / "Downloads" / "Kelepir" / "islenen"
    assert loader.ensure_dirs(paths)  # created on first run
    assert all(p.is_dir() for p in paths.data_dirs())
    assert loader.ensure_dirs(paths) == []


def test_relative_data_dir_is_under_repo_root(tmp_path: Path) -> None:
    env = {"USERPROFILE": str(tmp_path)}
    paths = loader.resolve_paths(Settings(), env=env, root=tmp_path / "repo")
    assert paths.data_dir == tmp_path / "repo" / "data"


def test_expand_path_variants(tmp_path: Path) -> None:
    profile = tmp_path / "Users" / "test"  # absolute on every OS (a bare "C:/..." is relative on Linux)
    env = {"USERPROFILE": str(profile), "FOO": "bar"}
    base = tmp_path
    assert loader.expand_path("%USERPROFILE%/x", base=base, env=env) == profile / "x"
    assert loader.expand_path("${FOO}/y", base=base, env=env) == base / "bar" / "y"
    assert loader.expand_path("$FOO", base=base, env=env) == base / "bar"
    assert loader.expand_path("%userprofile%/z", base=base, env=env) == profile / "z"
    # Linux: %USERPROFILE% falls back to $HOME.
    home = tmp_path / "home-u"
    assert loader.expand_path("%USERPROFILE%/d", base=base, env={"HOME": str(home)}) == home / "d"
    with pytest.raises(ConfigError):
        loader.expand_path("%NOPE_NOT_SET%/a", base=base, env={})


def test_load_yaml_errors(tmp_path: Path) -> None:
    with pytest.raises(ConfigError, match="not found"):
        loader.load_yaml(tmp_path / "missing.yaml")
    with pytest.raises(ConfigError, match="YAML parse error"):
        loader.load_yaml(_write(tmp_path / "bad.yaml", "a: [1, 2\n"))
    with pytest.raises(ConfigError, match="mapping"):
        loader.load_yaml(_write(tmp_path / "list.yaml", "- 1\n- 2\n"))
    assert loader.load_yaml(_write(tmp_path / "empty.yaml", "")) == {}


def test_settings_validation_errors(tmp_path: Path) -> None:
    with pytest.raises(ConfigError, match=r"price\.bnd_min"):
        loader.load_settings(_write(tmp_path / "s1.yaml", "price:\n  bnd_min: 1\n"))
    with pytest.raises(ConfigError, match="band_min must be below"):
        loader.load_settings(_write(tmp_path / "s2.yaml", "price:\n  band_min: 1300000\n  band_max: 950000\n"))
    with pytest.raises(ConfigError, match="ASCII"):
        loader.load_settings(_write(tmp_path / "s3.yaml", "http:\n  user_agent: 'Kişisel'\n"))
    with pytest.raises(ConfigError, match="loud_budget_preset"):
        loader.load_settings(_write(tmp_path / "s4.yaml", "notifications:\n  loud_budget_preset: turbo\n"))
    with pytest.raises(ConfigError, match="negative"):
        loader.load_settings(_write(tmp_path / "s5.yaml", "thresholds:\n  detail: {P1: 8, P2: -10, P3: -15, P4: -15}\n"))


def test_apply_overrides_last_known_good(settings: Settings) -> None:
    new, errors = loader.apply_overrides(
        settings,
        {
            "notifications.loud_budget_preset": "az",
            "sources.renew.enabled": False,
            "claude.model_overrides.extract": "sonnet",
            "notifications.quiet_hours.start": "22:30",
            "price.band_min": "çok",          # invalid value -> skipped
            "price.nope": 1,                   # unknown key -> skipped
            "does.not.exist": 1,               # unknown path -> skipped
        },
    )
    assert new.notifications.loud_budget == 4
    assert new.sources.renew.enabled is False
    assert new.claude.model_for(JobKind.EXTRACT) == "sonnet"
    assert new.claude.model_for(JobKind.ANALYZE) == "opus"
    assert new.notifications.quiet_hours.start == time(22, 30)
    assert new.price.band_min == 950_000
    assert len(errors) == 3
    assert any(e.startswith("price.band_min") for e in errors)
    assert any(e.startswith("does.not.exist") and "bilinmeyen" in e for e in errors)
    # The original object is untouched.
    assert settings.notifications.loud_budget == 8


def test_load_settings_with_overrides(tmp_env: dict[str, str]) -> None:
    loaded = loader.load_settings(CONFIG_DIR / "settings.yaml", overrides={"claude.caps.phase": "production"})
    assert loaded.claude.caps.auto_daily_cap == 150  # U24


def test_secrets_missing_and_example(paths, tmp_env: dict[str, str]) -> None:  # type: ignore[no-untyped-def]
    assert loader.load_secrets(paths.secrets_path) == Secrets()
    created = loader.ensure_secrets_file(paths)
    assert created == paths.secrets_path and created.exists()
    secrets = loader.load_secrets(created)
    assert not secrets.telegram_configured and not secrets.imap_configured
    assert secrets.telegram.token is None  # blank strings become None


def test_secrets_values_are_hidden(tmp_path: Path) -> None:
    path = _write(tmp_path / "secrets.yaml", "telegram:\n  token: '123:ABCsecret'\n  chat_id: '42'\n")
    secrets = loader.load_secrets(path)
    assert secrets.telegram_configured
    assert secrets.telegram.chat_id == 42
    assert "ABCsecret" not in repr(secrets) and "ABCsecret" not in str(secrets)
    assert secrets.telegram.token is not None
    assert secrets.telegram.token.get_secret_value() == "123:ABCsecret"


def test_secret_validation_error_does_not_leak(tmp_path: Path) -> None:
    path = _write(tmp_path / "secrets.yaml", "telegram:\n  chat_id: 'TOPSECRETVALUE'\n")
    with pytest.raises(ConfigError) as excinfo:
        loader.load_secrets(path)
    assert "TOPSECRETVALUE" not in str(excinfo.value)
    assert excinfo.value.__cause__ is None


def test_load_all_bundle(tmp_env: dict[str, str]) -> None:
    bundle = loader.load_all(overrides={"notifications.loud_budget_preset": "cok", "bad.key": 1})
    assert bundle.settings.notifications.loud_budget == 15
    assert bundle.paths.data_dir == Path(tmp_env["KELEPIR_DATA_DIR"])
    assert bundle.models.defaults.unlisted_tier is Tier.P4
    assert bundle.warnings and bundle.warnings[0].startswith("bad.key")
    assert not bundle.secrets.telegram_configured


def test_config_dir_env(tmp_path: Path) -> None:
    assert loader.config_dir({}) == loader.repo_root() / "config"
    assert loader.config_dir({"KELEPIR_CONFIG_DIR": str(tmp_path)}) == tmp_path.resolve()
