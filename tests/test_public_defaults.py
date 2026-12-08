"""The shipped configuration (``config/``) carries generic defaults, no personal profile.

The rest of the suite runs against ``tests/fixtures/config_ref`` (an example profile, see its README);
this file checks what a new user actually gets before the setup wizard writes ``data/profile.yaml``:
no base city (no distance rule), a wide price band without a budget, no favourite models.
"""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml

from kelepir.config.loader import load_all, load_settings
from kelepir.config.settings import Settings
from kelepir.config.profile import FiltersProfile, Profile, apply_profile_settings
from kelepir.rules.favourites import favourites as favourite_groups
from kelepir.valuation.distance import distance_pp

SHIPPED = Path(__file__).resolve().parents[1] / "config"


@pytest.fixture
def shipped_settings(tmp_env: dict[str, str]):
    return load_settings(SHIPPED / "settings.yaml")


def test_shipped_settings_are_generic(shipped_settings) -> None:
    s = shipped_settings
    assert s.app.base_city is None and s.distance.base_city is None
    assert (s.price.band_min, s.price.band_max) == (500_000, 2_000_000)
    assert s.price.budget_after_negotiation == s.price.band_max  # no budget = the band's upper end
    # Intercity: no make filter, no "show all", the 3-hour poll (the owner's U33 is private)
    ic = s.sources.intercity
    assert (ic.makes, ic.show_all, ic.interval_min) == ([], False, 180)


def test_shipped_settings_have_no_ai_switch_and_no_focus(tmp_env: dict[str, str]) -> None:
    # read the file itself: tests/conftest.py loads the ai / focus sections neutral for the suite
    # (decisions.md U34: the owner's "no AI, only Corolla Hybrid" is private)
    raw = yaml.safe_load((SHIPPED / "settings.yaml").read_text(encoding="utf-8"))
    s = Settings.model_validate(raw)
    assert s.ai.provider is None and not s.ai.off
    assert s.focus.families == [] and not s.focus.only and not s.focus.notify_all


def test_no_base_city_means_no_distance_term(shipped_settings) -> None:
    for km in (None, 0.0, 250.0, 900.0):
        assert distance_pp(km, same_city=False, settings=shipped_settings) == 0.0


def test_profile_base_city_turns_the_distance_rule_on(shipped_settings) -> None:
    profile = Profile(filters=FiltersProfile(base_city="Ankara"))
    settings, errors = apply_profile_settings(shipped_settings, profile)
    assert not errors and settings.distance.base_city == "Ankara"
    assert distance_pp(700.0, same_city=False, settings=settings) > 0


def test_profile_defaults_are_generic() -> None:
    f = FiltersProfile()
    assert (f.price_min, f.price_max, f.budget, f.base_city, f.favourites) == (500_000, 2_000_000, None, None, [])
    assert f.effective_budget == 2_000_000


def test_shipped_bundle_loads_without_favourites(tmp_env: dict[str, str]) -> None:
    bundle = load_all(SHIPPED, profile=None)
    assert bundle.settings.distance.base_city is None
    assert favourite_groups(bundle.models) == []
