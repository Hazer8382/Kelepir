"""Release 1.1 profile (kelepir.config.profile): model, load/save, settings overrides and the
precedence settings.yaml < profile < DB settings_override (docs/release/CONTRACT-1.1.md §1)."""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml
from pydantic import ValidationError

from kelepir.config import profile as P
from kelepir.config.loader import load_all, load_settings
from kelepir.core.context import AppContext
from kelepir.core.errors import ConfigError
from kelepir.db import repo
from kelepir.db.connection import Database
from kelepir.notify import actions

REPO = Path(__file__).resolve().parents[1]
CONFIG_DIR = REPO / "tests" / "fixtures" / "config_ref"


def _owner_like(**filters: object) -> P.Profile:
    data = {"ai": {"provider": "claude_cli"}, "filters": {"base_city": "Konya", **filters}}
    return P.Profile.model_validate(data)


# --------------------------------------------------------------------------- model


def test_defaults_follow_the_contract() -> None:
    p = P.Profile()
    assert p.version == 1 and p.mode == "local" and p.ai.provider == "none" and p.ai.daily_limit == 20
    assert p.platforms == ["sahibinden", "arabam"]
    f = p.filters
    assert (f.price_min, f.price_max, f.budget, f.km_max) == (500_000, 2_000_000, None, 200_000)
    assert f.automatic_only and f.makes == [] and f.favourites == [] and f.show_risky == []
    assert f.paint.hide_hood_roof and f.paint.hide_heavy_paint and f.paint.hide_structural
    assert p.schedule.active_hours.window == "08:00-22:00" and p.schedule.days == list(P.WEEKDAYS)


def test_structural_hiding_cannot_be_switched_off() -> None:
    p = P.Profile.model_validate({"filters": {"paint": {"hide_structural": False}}})
    assert p.filters.paint.hide_structural is True


@pytest.mark.parametrize(
    ("filters", "fragment"),
    [
        ({"price_min": 1_300_000, "price_max": 1_000_000}, "en düşük fiyat"),
        ({"budget": 2_500_000}, "bütçe"),
        ({"year_min": 2022, "year_max": 2018}, "model yılı"),
    ],
)
def test_invalid_ranges_are_refused_in_turkish(filters: dict[str, int], fragment: str) -> None:
    with pytest.raises(ValidationError) as info:
        P.Profile.model_validate({"filters": filters})
    assert fragment in P.profile_error_text(info.value)


def test_unknown_keys_and_platforms_are_refused() -> None:
    with pytest.raises(ValidationError):
        P.Profile.model_validate({"filtreler": {}})
    with pytest.raises(ValidationError):
        P.Profile.model_validate({"platforms": ["borusan"]})
    with pytest.raises(ValidationError):
        P.Profile.model_validate({"schedule": {"active_hours": {"start": "25:00", "end": "22:00"}}})
    assert P.Profile.model_validate({"schedule": {"active_hours": {"start": "7:00", "end": "24:00"}}}) \
        .schedule.active_hours.window == "07:00-24:00"


# --------------------------------------------------------------------------- load / save


def test_missing_profile_is_none(tmp_path: Path) -> None:
    assert P.load_profile(tmp_path / "profile.yaml") is None


def test_save_and_load_round_trip_atomically(tmp_path: Path) -> None:
    target = tmp_path / "data" / "profile.yaml"
    profile = _owner_like(favourites=["clio5_13tce"], show_risky=["psa_16_thp"], km_max=None)
    P.save_profile(target, profile)
    assert target.exists() and not list(target.parent.glob(".profile-*"))  # no temp file left
    text = target.read_text(encoding="utf-8")
    assert text.startswith("# Kelepir Radar kullanıcı profili")
    assert yaml.safe_load(text)["filters"]["show_risky"] == ["psa_16_thp"]
    assert P.load_profile(target) == profile
    P.save_profile(target, profile.model_copy(update={"mode": "server"}))  # overwrite in place
    loaded = P.load_profile(target)
    assert loaded is not None and loaded.mode == "server"


def test_failed_save_keeps_the_old_file(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    target = tmp_path / "profile.yaml"
    P.save_profile(target, P.Profile())

    def boom(src: str, dst: str) -> None:
        raise OSError("disk full")

    monkeypatch.setattr(P.os, "replace", boom)
    with pytest.raises(OSError):
        P.save_profile(target, P.Profile(mode="server"))
    assert P.load_profile(target) == P.Profile() and not list(tmp_path.glob(".profile-*"))


def test_invalid_profile_file_raises_config_error(tmp_path: Path) -> None:
    target = tmp_path / "profile.yaml"
    target.write_text("filters:\n  price_min: 2000000\n  price_max: 1000000\n", encoding="utf-8")
    with pytest.raises(ConfigError):
        P.load_profile(target)


# --------------------------------------------------------------------------- settings layer


def test_profile_overrides_map_to_settings_keys() -> None:
    p = P.Profile.model_validate({
        "ai": {"provider": "claude_cli", "model": "sonnet", "daily_limit": 40, "hourly_user_limit": 7},
        "platforms": ["arabam"],
        "filters": {"price_min": 700_000, "price_max": 900_000, "budget": None, "year_min": 2016,
                    "automatic_only": False, "base_city": "İzmir"},
        "schedule": {"active_hours": {"start": "09:00", "end": "21:30"}},
        "notify": {"telegram": True},
    })
    o = P.profile_overrides(p)
    assert o["price.band_min"] == 700_000 and o["price.band_max"] == 900_000
    assert o["price.budget_after_negotiation"] == 900_000  # null budget = price_max
    assert o["claude.caps.auto_daily_development"] == o["claude.caps.auto_daily_production"] == 40
    assert o["claude.caps.user_hourly"] == 7 and o["claude.model"] == "sonnet"
    assert o["gozcu.sites"] == ["arabam"] and o["gozcu.active_hours"] == "09:00-21:30"
    assert o["telegram.enabled"] is True and o["filters.automatic_only"] is False and o["filters.year_min"] == 2016
    assert o["distance.base_city"] == o["app.base_city"] == "İzmir"
    no_city = P.profile_overrides(P.Profile())
    assert no_city["distance.unknown_pp"] == 0 and no_city["distance.bands"] == [] and "claude.model" not in no_city


def test_a_moved_price_band_is_applied_as_one_block(tmp_env: dict[str, str]) -> None:
    base = load_settings(CONFIG_DIR / "settings.yaml")
    p = P.Profile.model_validate({"filters": {"price_min": 400_000, "price_max": 600_000, "budget": 550_000}})
    settings, errors = P.apply_profile_settings(base, p)
    assert errors == []  # one by one, band_max=600k would be refused against band_min=950k
    assert (settings.price.band_min, settings.price.band_max, settings.price.budget_after_negotiation) == (
        400_000, 600_000, 550_000)


def test_precedence_settings_yaml_then_profile_then_db_override(tmp_env: dict[str, str]) -> None:
    yaml_only = load_all(CONFIG_DIR, profile=None)
    assert yaml_only.settings.price.band_max == 1_300_000
    data_dir = Path(tmp_env["KELEPIR_DATA_DIR"])
    P.save_profile(data_dir / "profile.yaml", _owner_like(price_min=900_000, price_max=1_250_000, budget=1_100_000))
    with_profile = load_all(CONFIG_DIR)  # auto: reads <data_dir>/profile.yaml
    assert with_profile.profile is not None
    assert with_profile.settings.price.band_max == 1_250_000 and with_profile.settings.price.band_min == 900_000
    with_db = load_all(CONFIG_DIR, overrides={"price.band_max": 1_280_000})
    assert with_db.settings.price.band_max == 1_280_000  # DB wins over the profile
    assert with_db.settings.price.band_min == 900_000  # the profile still wins over settings.yaml


def test_invalid_profile_in_data_dir_is_ignored_with_a_warning(tmp_env: dict[str, str]) -> None:
    data_dir = Path(tmp_env["KELEPIR_DATA_DIR"])
    data_dir.mkdir(parents=True, exist_ok=True)
    (data_dir / "profile.yaml").write_text("mode: uzay\n", encoding="utf-8")
    bundle = load_all(CONFIG_DIR)
    assert bundle.profile is None and bundle.settings == load_all(CONFIG_DIR, profile=None).settings
    assert any("profil dosyası yok sayıldı" in w for w in bundle.warnings)


async def test_reset_of_a_db_override_keeps_the_profile_layer(tmp_env: dict[str, str], db: Database) -> None:
    data_dir = Path(tmp_env["KELEPIR_DATA_DIR"])
    P.save_profile(data_dir / "profile.yaml", _owner_like(price_max=1_250_000, budget=1_100_000))
    await repo.set_settings_override(db, "price.band_max", 1_280_000)
    ctx = AppContext(config=load_all(CONFIG_DIR, overrides=await repo.get_settings_overrides(db)), db=db, http=None)
    assert ctx.config.settings.price.band_max == 1_280_000
    await actions.reset_setting(ctx, "price.band_max")
    assert ctx.config.settings.price.band_max == 1_250_000  # back to the profile, not settings.yaml
