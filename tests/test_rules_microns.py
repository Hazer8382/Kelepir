"""Paint micron bands (rules.microns, spec 6.2): boundaries 145/160/170/180/250/400/800."""

from __future__ import annotations

import pytest
from helpers_rules import dp, real_rules

from kelepir.config.schemas import MicronRules
from kelepir.core.enums import FactSource, PanelMaterial, Part, PartStatus
from kelepir.rules.microns import (
    DEFAULT_BASE,
    HoodVerdict,
    MicronBand,
    baseline,
    brand_prior,
    classify_reading,
    hood_verdict,
    upgraded_status,
)

MICRONS: MicronRules = real_rules().microns
TOYOTA_BASE = baseline({}, "Toyota", MICRONS).value  # brand prior midpoint 95
_ORDER = [MicronBand.FACTORY, MicronBand.LOCAL, MicronBand.PANEL, MicronBand.PUTTY, MicronBand.HEAVY]


def _band(reading: int, base: float = TOYOTA_BASE, *, part: Part = Part.FRONT_LEFT_DOOR,
          material: PanelMaterial = PanelMaterial.STEEL, film: bool = False) -> MicronBand:
    return classify_reading(reading, base, part=part, material=material, rules=MICRONS, film=film)


def test_toyota_prior_is_95() -> None:
    assert TOYOTA_BASE == pytest.approx(95.0)


@pytest.mark.parametrize(
    ("reading", "band"),
    [
        (145, MicronBand.FACTORY),
        (160, MicronBand.FACTORY),   # factory <= max(160, base+45) = 160 (inclusive)
        (161, MicronBand.LOCAL),
        (170, MicronBand.LOCAL),
        (180, MicronBand.LOCAL),
        (249, MicronBand.LOCAL),
        (250, MicronBand.PANEL),     # 250-399 panel paint
        (399, MicronBand.PANEL),
        (400, MicronBand.PUTTY),     # 400-799 putty
        (799, MicronBand.PUTTY),
        (800, MicronBand.HEAVY),     # >= 800 heavy / out of range
        (2500, MicronBand.HEAVY),
    ],
)
def test_spec_boundaries_low_base(reading: int, band: MicronBand) -> None:
    assert _band(reading) is band


@pytest.mark.parametrize(("reading", "band"), [(145, MicronBand.FACTORY), (170, MicronBand.FACTORY),
                                               (180, MicronBand.FACTORY), (195, MicronBand.FACTORY),
                                               (196, MicronBand.LOCAL), (250, MicronBand.PANEL)])
def test_boundaries_vw_base_150(reading: int, band: MicronBand) -> None:
    assert _band(reading, 150.0) is band  # factory <= 150 + 45 = 195


def test_factory_limit_switches_at_base_115() -> None:
    assert _band(160, 115.0) is MicronBand.FACTORY and _band(161, 115.0) is MicronBand.LOCAL
    assert _band(161, 116.0) is MicronBand.FACTORY and _band(162, 116.0) is MicronBand.LOCAL


@pytest.mark.parametrize("base", [60.0, 95.0, 122.5, 150.0, 180.0, 230.0])
def test_bands_are_single_and_monotone(base: float) -> None:
    previous = 0
    for reading in range(1, 1500):
        band = _band(reading, base)
        assert band in _ORDER
        index = _ORDER.index(band)
        assert index >= previous, (reading, band)
        previous = index


def test_plastic_glass_composite_ignored() -> None:
    assert _band(900, part=Part.FRONT_BUMPER, material=PanelMaterial.PLASTIC) is MicronBand.IGNORED
    assert _band(300, material=PanelMaterial.COMPOSITE) is MicronBand.IGNORED
    assert _band(300, part=Part.WINDSHIELD) is MicronBand.IGNORED
    assert _band(300, part=Part.HEADLIGHT_LEFT) is MicronBand.IGNORED


def test_aluminium_out_of_range_is_unknown() -> None:
    assert _band(0, material=PanelMaterial.ALUMINIUM) is MicronBand.UNKNOWN
    assert _band(900, material=PanelMaterial.ALUMINIUM) is MicronBand.UNKNOWN
    assert _band(120, material=PanelMaterial.ALUMINIUM) is MicronBand.FACTORY
    assert _band(300, material=PanelMaterial.ALUMINIUM) is MicronBand.PANEL
    assert _band(900) is MicronBand.HEAVY  # steel out of range = heavy
    assert _band(0) is MicronBand.UNKNOWN  # no measurement


def test_sill_reads_430_from_factory() -> None:
    assert _band(420, part=Part.SILL_LEFT) is MicronBand.FACTORY
    assert _band(430, part=Part.SILL_RIGHT) is MicronBand.FACTORY
    assert _band(431, part=Part.SILL_RIGHT) is MicronBand.PUTTY
    assert _band(420, part=Part.FRONT_LEFT_DOOR) is MicronBand.PUTTY


def test_film_raises_factory_limit_to_210() -> None:
    assert _band(200, film=True) is MicronBand.FACTORY
    assert _band(210, film=True) is MicronBand.FACTORY
    assert _band(211, film=True) is MicronBand.LOCAL
    assert _band(200) is MicronBand.LOCAL


def test_baseline_prefers_roof_then_median_then_prior() -> None:
    roof = {Part.ROOF: dp(Part.ROOF, microns=88), Part.HOOD: dp(Part.HOOD, microns=130)}
    assert baseline(roof, "Toyota", MICRONS).model_dump() == {"value": 88.0, "source": "roof"}
    painted_roof = {
        Part.ROOF: dp(Part.ROOF, PartStatus.PAINTED, microns=300),
        Part.FRONT_LEFT_DOOR: dp(Part.FRONT_LEFT_DOOR, microns=100),
        Part.FRONT_RIGHT_DOOR: dp(Part.FRONT_RIGHT_DOOR, microns=110),
        Part.TRUNK_LID: dp(Part.TRUNK_LID, microns=120),
        Part.FRONT_BUMPER: dp(Part.FRONT_BUMPER, microns=500),  # not a baseline panel
    }
    assert baseline(painted_roof, "Toyota", MICRONS).model_dump() == {"value": 110.0, "source": "median"}
    assert baseline({}, "RENAULT", MICRONS).model_dump() == {"value": 122.5, "source": "brand_prior"}
    assert baseline({}, "Volkswagen", MICRONS).value == pytest.approx(150.0)
    assert baseline({}, None, MICRONS).model_dump() == {"value": DEFAULT_BASE, "source": "default"}
    low_conf = {Part.ROOF: dp(Part.ROOF, microns=200, source=FactSource.PHOTO, confidence=0.4)}
    assert baseline(low_conf, "Toyota", MICRONS).source == "brand_prior"
    assert brand_prior("Škoda", MICRONS) == (120, 180)  # diacritics folded
    assert brand_prior("Lada", MICRONS) is None


@pytest.mark.parametrize(
    ("declared", "band", "expected"),
    [
        (PartStatus.ORIGINAL, MicronBand.FACTORY, PartStatus.ORIGINAL),
        (PartStatus.ORIGINAL, MicronBand.LOCAL, PartStatus.LOCAL_PAINTED),
        (PartStatus.ORIGINAL, MicronBand.PANEL, PartStatus.PAINTED),
        (PartStatus.ORIGINAL, MicronBand.PUTTY, PartStatus.PUTTY),
        (PartStatus.ORIGINAL, MicronBand.HEAVY, PartStatus.PUTTY),
        (PartStatus.PDR, MicronBand.LOCAL, PartStatus.LOCAL_PAINTED),
        (PartStatus.REMOVED_REFITTED, MicronBand.PANEL, PartStatus.PAINTED),
        (PartStatus.REPLACED, MicronBand.PANEL, PartStatus.REPLACED),       # never downgrades
        (PartStatus.PAINTED, MicronBand.FACTORY, PartStatus.PAINTED),       # never clears a finding
        (PartStatus.UNKNOWN, MicronBand.FACTORY, PartStatus.UNKNOWN),       # never becomes original
        (PartStatus.UNKNOWN, MicronBand.PANEL, PartStatus.PAINTED),
        (PartStatus.ORIGINAL, MicronBand.IGNORED, PartStatus.ORIGINAL),
        (PartStatus.ORIGINAL, MicronBand.UNKNOWN, PartStatus.ORIGINAL),
    ],
)
def test_upgraded_status_only_upgrades(declared: PartStatus, band: MicronBand, expected: PartStatus) -> None:
    assert upgraded_status(declared, band) is expected


@pytest.mark.parametrize(
    ("reading", "fenders", "verdict"),
    [
        (250, [], HoodVerdict.PAINTED),
        (249, [], HoodVerdict.CHECK),
        (160, [], HoodVerdict.CHECK),
        (159, [], HoodVerdict.CLEAR),
        (150, [100, 105], HoodVerdict.PAINTED),   # >= 95+50 and >= 40 above both fenders
        (150, [100, 115], HoodVerdict.CLEAR),     # only 35 above the right fender
        (150, [100], HoodVerdict.CLEAR),          # needs both front fenders
        (144, [90, 90], HoodVerdict.CLEAR),       # below base + 50
        (200, [100, 100], HoodVerdict.PAINTED),
    ],
)
def test_hood_verdict(reading: int, fenders: list[int], verdict: HoodVerdict) -> None:
    assert hood_verdict(reading, TOYOTA_BASE, front_fenders=fenders, rules=MICRONS) is verdict
