"""settings telegram.minimal / telegram.firsat (decisions.md U14): defaults from config/settings.yaml,
validation and panel overrides."""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from kelepir.config.loader import apply_overrides
from kelepir.config.settings import FirsatSection, Settings, TelegramSection
from kelepir.core.enums import Confidence, Tier


def test_repo_settings_turn_minimal_mode_on_with_the_users_thresholds(settings: Settings) -> None:
    telegram = settings.telegram
    assert telegram.minimal is True
    assert telegram.firsat.tiers == [Tier.P1, Tier.P2]
    assert telegram.firsat.min_discount_pct == 3 and telegram.firsat.max_r == pytest.approx(-0.03)
    assert telegram.firsat.min_confidence is Confidence.LOW and telegram.firsat.min_budget_p == 0.0
    defaults = TelegramSection()  # the model defaults are the same (a missing key falls back to them)
    assert defaults.minimal is True and defaults.firsat == telegram.firsat


@pytest.mark.parametrize("values", [
    {"tiers": ["X"]}, {"tiers": []}, {"tiers": ["P5"]}, {"min_discount_pct": -1}, {"min_discount_pct": 60},
    {"min_budget_p": 1.5}, {"min_budget_p": -0.1}, {"min_confidence": "çok"}, {"bilinmeyen": 1},
])
def test_invalid_thresholds_are_refused(values: dict[str, object]) -> None:
    with pytest.raises(ValidationError):
        FirsatSection.model_validate(values)


def test_tiers_are_deduplicated_in_order() -> None:
    assert FirsatSection.model_validate({"tiers": ["P2", "P1", "P2"]}).tiers == [Tier.P2, Tier.P1]


def test_panel_overrides_apply_and_bad_ones_are_skipped(settings: Settings) -> None:
    changed, errors = apply_overrides(settings, {"telegram.minimal": False, "telegram.firsat.tiers": ["P1"],
                                                 "telegram.firsat.min_budget_p": 0.7})
    assert errors == []
    assert changed.telegram.minimal is False and changed.telegram.firsat.tiers == [Tier.P1]
    assert changed.telegram.firsat.min_budget_p == 0.7
    kept, errors = apply_overrides(settings, {"telegram.firsat.tiers": ["X"], "telegram.firsat.min_discount_pct": 80})
    assert len(errors) == 2 and kept.telegram.firsat == settings.telegram.firsat  # last-known-good
