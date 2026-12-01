"""Paint micron interpretation (spec 6.2). Owner: C (rules). One function, non-overlapping bands.

Base = median of panels marked original (prefer roof); fallback brand priors (rules.microns).
Bands: factory <= max(160, base+45); local <= 250; panel 250-400; putty 400-800; heavy >= 800 or
out of range. Aluminium out of range = unknown (panel_material.yaml). Plastic ignored. Sills can
read ~430 from factory. Uniform 170-210 with 'PPF/kaplama' = film. Microns only upgrade a status,
never clear a reported finding. Boundary tests at 145/160/170/180/250/400/800.

Boundary convention (spec 6.2 "heavy >= 800", hood "R at >= 250 µm"; research
docs/research/damage_expert.json "MICRON RULE SET": 250 <= R < 400 panel, 400 <= R < 800 putty):
factory is inclusive (``reading <= factory_limit``), every other band is half-open
``[lower, upper)``, so 250 -> panel, 400 -> putty, 800 -> heavy. The checks run in that order,
which makes the bands non-overlapping by construction.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from enum import StrEnum
from statistics import median

from kelepir.config.schemas import MicronRules
from kelepir.core.enums import PanelMaterial, Part, PartStatus
from kelepir.core.models import DamagePart, KModel
from kelepir.rules._config import LOW_CONFIDENCE
from kelepir.rules._text import same_name


class MicronBand(StrEnum):
    FACTORY = "factory"
    LOCAL = "local"
    PANEL = "panel"
    PUTTY = "putty"
    HEAVY = "heavy"
    UNKNOWN = "unknown"
    IGNORED = "ignored"


class MicronBaseline(KModel):
    value: float
    source: str  # "roof" | "median" | "brand_prior" | "default"


class HoodVerdict(StrEnum):
    """Outcome of the hood-specific micron rule (spec 6.1 hood row, rules.microns.hood)."""

    CLEAR = "clear"
    CHECK = "check"  # declared original but 160-250 µm -> F2 'kaput ölçümü teyit'
    PAINTED = "painted"  # >= 250 µm, or >= base+50 AND >= 40 µm above both front fenders -> R


# Generic factory paint when neither readings nor a brand prior exist (most mass-market brands
# read 90-140 µm; docs/research/damage_expert.json "Paint thickness: brand priors").
DEFAULT_BASE = 110.0
# A measured median needs at least this many original readings (one reading proves nothing).
MIN_MEDIAN_READINGS = 2

# Steel skin panels used for the baseline (bumpers/headlights/glass are not paint-measurable;
# sills carry a thick factory anti-chip coat; floors a thin one).
BASELINE_PANELS: frozenset[Part] = frozenset(
    {
        Part.HOOD,
        Part.ROOF,
        Part.TRUNK_LID,
        Part.FRONT_LEFT_FENDER,
        Part.FRONT_RIGHT_FENDER,
        Part.REAR_LEFT_FENDER,
        Part.REAR_RIGHT_FENDER,
        Part.FRONT_LEFT_DOOR,
        Part.FRONT_RIGHT_DOOR,
        Part.REAR_LEFT_DOOR,
        Part.REAR_RIGHT_DOOR,
    }
)

# Parts that are never paint-measured whatever panel_material.yaml says.
NON_PAINT_PARTS: frozenset[Part] = frozenset(
    {Part.WINDSHIELD, Part.GLASS_ROOF, Part.HEADLIGHT_LEFT, Part.HEADLIGHT_RIGHT}
)

SILLS: frozenset[Part] = frozenset({Part.SILL_LEFT, Part.SILL_RIGHT})

_IGNORED_MATERIALS = frozenset({PanelMaterial.PLASTIC, PanelMaterial.COMPOSITE, PanelMaterial.GLASS})

_BAND_STATUS: dict[MicronBand, PartStatus] = {
    MicronBand.LOCAL: PartStatus.LOCAL_PAINTED,
    MicronBand.PANEL: PartStatus.PAINTED,
    MicronBand.PUTTY: PartStatus.PUTTY,
    MicronBand.HEAVY: PartStatus.PUTTY,
}


def brand_prior(make: str | None, rules: MicronRules) -> tuple[int, int] | None:
    """Factory range of the brand from ``rules.brand_priors`` (case/diacritic-insensitive)."""
    if not make:
        return None
    for brand, rng in rules.brand_priors.items():
        if same_name(brand, make):
            return rng
    return None


def _baseline_reading(
    part: Part,
    dp: DamagePart,
    rules: MicronRules,
    material_of: Callable[[Part], PanelMaterial] | None,
) -> int | None:
    """A reading that may enter the baseline (decision K7, golden 087): a confident 'original'
    on a steel panel below the local-paint limit. Aluminium 'ölçüm dışı' (950 µm) or putty-range
    readings that a report still calls 'original' are unknown, never the car's factory paint."""
    if dp.status is not PartStatus.ORIGINAL or not dp.microns or dp.confidence < LOW_CONFIDENCE:
        return None
    if not 0 < dp.microns < rules.local_max:
        return None
    if material_of is not None and material_of(part) is not PanelMaterial.STEEL:
        return None
    return dp.microns


def baseline(
    damage: Mapping[Part, DamagePart],
    make: str | None,
    rules: MicronRules,
    *,
    exclude: Part | None = None,
    material_of: Callable[[Part], PanelMaterial] | None = None,
) -> MicronBaseline:
    """Baseline thickness for the car.

    1. the roof, if it is marked original and has a reading;
    2. else the median of the steel skin panels marked original with a reading (at least
       :data:`MIN_MEDIAN_READINGS` of them);
    3. else the midpoint of the brand prior; 4. else :data:`DEFAULT_BASE`.
    Low-confidence readings (< 0.6) are not used. ``exclude`` leaves one panel out, so a panel
    is never judged against its own reading (a lone 900 µm door must not be "factory").
    Only factory-paint candidates count (decision K7): readings below ``rules.local_max`` on
    panels that ``material_of`` reports as steel (aluminium/plastic panels never set the base).
    """
    roof = damage.get(Part.ROOF)
    if (
        exclude is not Part.ROOF
        and roof is not None
        and (roof_reading := _baseline_reading(Part.ROOF, roof, rules, material_of)) is not None
    ):
        return MicronBaseline(value=float(roof_reading), source="roof")
    readings = [
        reading
        for part, dp in damage.items()
        if part in BASELINE_PANELS
        and part is not exclude
        and (reading := _baseline_reading(part, dp, rules, material_of)) is not None
    ]
    if len(readings) >= MIN_MEDIAN_READINGS:
        return MicronBaseline(value=float(median(readings)), source="median")
    prior = brand_prior(make, rules)
    if prior is not None:
        return MicronBaseline(value=(prior[0] + prior[1]) / 2.0, source="brand_prior")
    return MicronBaseline(value=DEFAULT_BASE, source="default")


def factory_limit(base: float, *, part: Part, rules: MicronRules, film: bool = False) -> float:
    """Upper (inclusive) factory reading: max(160, base+45); sills >= 430; film >= 210."""
    limit = max(float(rules.factory_floor), base + rules.factory_base_offset)
    if part in SILLS:
        limit = max(limit, float(rules.sill_factory_max))
    if film:
        limit = max(limit, float(rules.film_uniform_range[1]))
    return limit


def classify_reading(
    reading: int,
    base: float,
    *,
    part: Part,
    material: PanelMaterial,
    rules: MicronRules,
    film: bool = False,
) -> MicronBand:
    """Band of one reading (plastic -> ignored; aluminium out of range -> unknown).

    A reading of 0 (or less) is no measurement -> unknown. Composite and glass are ignored
    like plastic (a magnetic gauge cannot read them).
    """
    if part in NON_PAINT_PARTS or material in _IGNORED_MATERIALS:
        return MicronBand.IGNORED
    if reading <= 0:
        return MicronBand.UNKNOWN
    if material is PanelMaterial.ALUMINIUM and reading >= rules.putty_max:
        return MicronBand.UNKNOWN
    if reading <= factory_limit(base, part=part, rules=rules, film=film):
        return MicronBand.FACTORY
    if reading < rules.local_max:
        return MicronBand.LOCAL
    if reading < rules.panel_max:
        return MicronBand.PANEL
    if reading < rules.putty_max:
        return MicronBand.PUTTY
    return MicronBand.HEAVY


def band_status(band: MicronBand) -> PartStatus | None:
    """Status implied by a band (local -> local_painted, panel -> painted, putty/heavy -> putty)."""
    return _BAND_STATUS.get(band)


def upgraded_status(declared: PartStatus, band: MicronBand) -> PartStatus:
    """Status after applying the micron band (only upgrades; e.g. original + panel -> painted).

    A factory-consistent reading never turns 'belirtilmemiş' into 'original' (painters can land
    near factory values), and never lowers a declared status.
    """
    implied = _BAND_STATUS.get(band)
    if implied is None:
        return declared
    if declared is PartStatus.UNKNOWN:
        return implied
    declared_rank = declared.rank if declared.rank is not None else -1
    implied_rank = implied.rank if implied.rank is not None else -1
    return implied if implied_rank > declared_rank else declared


def hood_verdict(
    reading: int,
    base: float,
    *,
    front_fenders: Sequence[int],
    rules: MicronRules,
) -> HoodVerdict:
    """Hood rule (spec 6.1/6.2): R at >= 250 µm, or >= base+50 AND >= 40 µm above BOTH front
    fenders (needs both fender readings); a reading in [160, 250) is 'check' (F2)."""
    hood = rules.hood
    if reading >= hood.r_min:
        return HoodVerdict.PAINTED
    fenders = [f for f in front_fenders if f and f > 0]
    if (
        len(fenders) >= 2
        and reading >= base + hood.delta_over_base
        and all(reading >= f + hood.delta_over_fenders for f in fenders)
    ):
        return HoodVerdict.PAINTED
    if hood.f2_min <= reading < hood.f2_max:
        return HoodVerdict.CHECK
    return HoodVerdict.CLEAR


def is_low_reading(reading: int, base: float, *, absolute: int = 60, below_base: int = 40) -> bool:
    """A suspiciously thin steel reading ('değişen şüphesi'; a note only, never proof)."""
    return 0 < reading and (reading < absolute or reading <= base - below_base)
