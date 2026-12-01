"""Damage table (spec 6.1, config/rules.yaml) — every row, the patterns, conflicts and the gate."""

from __future__ import annotations

import pytest
from helpers_rules import diagram, dp, provenance, real_materials, real_rules, sheet, with_parts

from kelepir.config.schemas import PanelMaterialFile, RulesFile
from kelepir.core.enums import (
    DIAGRAM_PARTS,
    FactSource,
    KmRollback,
    PanelMaterial,
    Part,
    PartStatus,
    Severity,
    max_severity,
)
from kelepir.core.models import Fact, FactSheet
from kelepir.rules.damage import DamageAssessment, assess_damage

RULES = real_rules()
MATERIALS = real_materials()
S = PartStatus


def _assess(facts: FactSheet, *, make: str = "Toyota", model: str = "Corolla", rules: RulesFile = RULES,
            materials: PanelMaterialFile = MATERIALS) -> DamageAssessment:
    return assess_damage(facts, make=make, model=model, generation=None, model_year=2020, rules=rules,
                         materials=materials)


def _sev(assessment: DamageAssessment, part: Part) -> Severity:
    return max_severity(*(f.severity for f in assessment.findings if f.part is part))


def _pattern(assessment: DamageAssessment, prefix: str):  # type: ignore[no-untyped-def]
    return [f for f in assessment.findings if f.pattern and f.pattern.startswith(prefix)]


def _base(*parts, **kwargs) -> FactSheet:  # type: ignore[no-untyped-def]
    """Hood and roof declared original plus the given parts."""
    return sheet(dp(Part.HOOD), dp(Part.ROOF), *parts, **kwargs)


def _with_rules(**patterns) -> RulesFile:  # type: ignore[no-untyped-def]
    return RULES.model_copy(update={"patterns": RULES.patterns.model_copy(update=patterns)})


# --------------------------------------------------------------------------- hood (kesin kural)


@pytest.mark.parametrize(
    ("status", "microns", "expected"),
    [
        (S.ORIGINAL, None, Severity.A),
        (S.PDR, None, Severity.F1),
        (S.REMOVED_REFITTED, None, Severity.F2),     # sökülüp takılmış -> F2
        (S.UNKNOWN, None, Severity.F2),              # belirtilmemiş -> F2
        (S.LOCAL_PAINTED, None, Severity.R),
        (S.PAINTED, None, Severity.R),
        (S.REPLACED, None, Severity.R),
        (S.ORIGINAL, 159, Severity.A),
        (S.ORIGINAL, 160, Severity.F2),              # declared original but 160-250 µm -> F2
        (S.ORIGINAL, 200, Severity.F2),
        (S.ORIGINAL, 249, Severity.F2),
        (S.ORIGINAL, 250, Severity.R),               # >= 250 µm -> R
        (S.ORIGINAL, 400, Severity.R),
    ],
)
def test_hood_row(status: PartStatus, microns: int | None, expected: Severity) -> None:
    a = _assess(_base(dp(Part.HOOD, status, microns=microns)))
    assert _sev(a, Part.HOOD) is expected
    if expected.rank >= Severity.F2.rank:
        assert not a.gate_ok


def test_hood_painted_message_is_kaput_boyali() -> None:
    a = _assess(_base(dp(Part.HOOD, S.PAINTED)))
    finding = next(f for f in a.findings if f.part is Part.HOOD)
    assert finding.reason.message == "kaput boyalı" and a.has_r
    assert "kaput boyalı" in a.summary_tr


def test_hood_upgraded_by_microns_shows_declared_status() -> None:
    a = _assess(_base(dp(Part.HOOD, microns=260)))
    finding = next(f for f in a.findings if f.part is Part.HOOD)
    assert finding.status is S.PAINTED and "260 µm" in finding.reason.message and "beyan: orijinal" in finding.reason.message


def test_hood_above_base_and_both_fenders_is_r() -> None:
    facts = _base(
        dp(Part.HOOD, microns=150),
        dp(Part.FRONT_LEFT_FENDER, microns=100),
        dp(Part.FRONT_RIGHT_FENDER, microns=100),
    )
    assert _sev(_assess(facts), Part.HOOD) is Severity.R  # base (median) 100: 150 >= 150 and >= 140
    close = _base(
        dp(Part.HOOD, microns=150),
        dp(Part.FRONT_LEFT_FENDER, microns=140),
        dp(Part.FRONT_RIGHT_FENDER, microns=150),
    )
    assert _sev(_assess(close), Part.HOOD) is Severity.A  # base 150: needs >= 200


def test_hood_missing_is_unknown_never_original() -> None:
    a = _assess(sheet(dp(Part.ROOF)))
    assert Part.HOOD in a.gate_unknown and not a.gate_ok
    finding = next(f for f in a.findings if f.part is Part.HOOD)
    assert finding.severity is Severity.F2 and finding.question is not None and finding.question.priority == 10


def test_hood_aluminium_out_of_range_reading_is_ignored() -> None:
    materials = PanelMaterialFile.model_validate(
        {"models": [{"make": "Toyota", "model": "Prius", "panels": {"hood": "aluminium"}}]}
    )
    a = _assess(_base(dp(Part.HOOD, microns=900)), model="Prius", materials=materials)
    assert _sev(a, Part.HOOD) is Severity.A
    steel = _assess(_base(dp(Part.HOOD, microns=900)))
    assert _sev(steel, Part.HOOD) is Severity.R


# --------------------------------------------------------------------------- roof (kesin kural)


@pytest.mark.parametrize(
    ("status", "expected"),
    [
        (S.ORIGINAL, Severity.A),
        (S.PDR, Severity.F1),            # hail PDR: only a note (U15)
        (S.UNKNOWN, Severity.F2),
        (S.LOCAL_PAINTED, Severity.R),
        (S.PAINTED, Severity.R),
        (S.REPLACED, Severity.R),
        (S.WELDED, Severity.R),
    ],
)
def test_roof_row(status: PartStatus, expected: Severity) -> None:
    assert _sev(_assess(_base(dp(Part.ROOF, status))), Part.ROOF) is expected


def test_roof_hail_pdr_is_configurable_and_glass_roof_replaced_is_f2() -> None:
    assert _sev(_assess(_base(dp(Part.ROOF, S.PDR)), rules=_with_rules(hail_pdr_roof=Severity.F1)), Part.ROOF) \
        is Severity.F1
    a = _assess(_base(dp(Part.GLASS_ROOF, S.REPLACED)))
    assert _sev(a, Part.GLASS_ROOF) is Severity.F2 and not a.gate_ok


def test_roof_missing_blocks_gate() -> None:
    a = _assess(sheet(dp(Part.HOOD)))
    assert Part.ROOF in a.gate_unknown and not a.gate_ok


# --------------------------------------------------------------------------- doors


@pytest.mark.parametrize("door", [Part.FRONT_LEFT_DOOR, Part.FRONT_RIGHT_DOOR, Part.REAR_LEFT_DOOR, Part.REAR_RIGHT_DOOR])
@pytest.mark.parametrize("status", [S.LOCAL_PAINTED, S.PAINTED, S.REPLACED, S.REMOVED_REFITTED, S.PUTTY])
def test_doors_any_status_is_a(door: Part, status: PartStatus) -> None:
    assert _sev(_assess(_base(dp(door, status))), door) is Severity.A


def test_door_replaced_b_pillar_unknown_is_f2() -> None:
    a = _assess(_base(dp(Part.FRONT_LEFT_DOOR, S.REPLACED)))
    found = _pattern(a, "door_replaced_b_pillar_unknown")
    assert found and found[0].severity is Severity.F2 and found[0].part is Part.B_PILLAR_LEFT
    assert found[0].question is not None and not a.gate_ok


def test_two_same_side_doors_replaced_pillar_unknown_is_f2() -> None:
    a = _assess(_base(dp(Part.FRONT_LEFT_DOOR, S.REPLACED), dp(Part.REAR_LEFT_DOOR, S.REPLACED)))
    found = _pattern(a, "door_replaced_b_pillar_unknown")
    assert len(found) == 1 and found[0].severity is Severity.F2
    assert "sol ön kapı ve sol arka kapı değişen" in found[0].reason.message
    assert not a.gate_ok and not a.has_r


def test_door_replaced_with_confirmed_b_pillar_is_fine() -> None:
    a = _assess(_base(dp(Part.FRONT_LEFT_DOOR, S.REPLACED), dp(Part.B_PILLAR_LEFT, source=FactSource.REPORT)))
    assert not _pattern(a, "door_replaced_b_pillar_unknown") and a.gate_ok


def test_door_with_pillar_or_sill_work_is_r() -> None:
    pillar = _assess(_base(dp(Part.FRONT_LEFT_DOOR, S.REPLACED), dp(Part.B_PILLAR_LEFT, S.PAINTED)))
    assert pillar.has_r and _pattern(pillar, "door_with_pillar_or_sill_work")
    c_pillar = _assess(_base(dp(Part.REAR_RIGHT_DOOR, S.REPLACED), dp(Part.C_PILLAR_RIGHT, S.LOCAL_PAINTED)))
    assert c_pillar.has_r  # C pillar alone would be X; together with a replaced door it is R
    welded_sill = _assess(_base(dp(Part.FRONT_RIGHT_DOOR, S.REPLACED), dp(Part.SILL_RIGHT, S.WELDED)))
    assert welded_sill.has_r and _pattern(welded_sill, "door_with_pillar_or_sill_work")


def test_door_replaced_with_painted_sill_is_f2_user_decision_u4() -> None:
    """U4 (docs/decisions.md): door replaced + same-side sill only painted -> ARA (podye question)."""
    sill = _assess(_base(dp(Part.FRONT_RIGHT_DOOR, S.REPLACED), dp(Part.SILL_RIGHT, S.PAINTED),
                         dp(Part.B_PILLAR_RIGHT)))
    assert not sill.has_r and not _pattern(sill, "door_with_pillar_or_sill_work")
    found = _pattern(sill, "door_replaced_sill_painted")
    assert found and found[0].severity is Severity.F2 and found[0].part is Part.SILL_RIGHT
    assert found[0].question is not None and "podye" in found[0].question.text
    assert _sev(sill, Part.SILL_RIGHT) is Severity.F2 and not sill.gate_ok
    other_side = _assess(_base(dp(Part.FRONT_RIGHT_DOOR, S.REPLACED), dp(Part.SILL_LEFT, S.PAINTED),
                               dp(Part.B_PILLAR_RIGHT)))
    assert not _pattern(other_side, "door_replaced_sill_painted")  # only the same side counts


# --------------------------------------------------------------------------- front fenders


@pytest.mark.parametrize("status", [S.LOCAL_PAINTED, S.PAINTED])
def test_front_fender_paint_is_a(status: PartStatus) -> None:
    assert _sev(_assess(_base(dp(Part.FRONT_LEFT_FENDER, status))), Part.FRONT_LEFT_FENDER) is Severity.A


def test_front_fender_replaced_f1_or_f2_with_podye() -> None:
    confirmed = _assess(_base(dp(Part.FRONT_RIGHT_FENDER, S.REPLACED), dp(Part.PODYE_RIGHT, source=FactSource.REPORT)))
    assert _sev(confirmed, Part.FRONT_RIGHT_FENDER) is Severity.F1
    assert not _pattern(confirmed, "front_fender_replaced_podye_unknown") and confirmed.gate_ok
    unconfirmed = _assess(_base(dp(Part.FRONT_RIGHT_FENDER, S.REPLACED)))
    found = _pattern(unconfirmed, "front_fender_replaced_podye_unknown")
    assert found and found[0].severity is Severity.F2 and found[0].part is Part.PODYE_RIGHT


# --------------------------------------------------------------------------- rear fenders (welded)


def test_rear_fender_row() -> None:
    part = Part.REAR_LEFT_FENDER
    assert _sev(_assess(_base(dp(part, S.LOCAL_PAINTED))), part) is Severity.A
    assert _sev(_assess(_base(dp(part, S.PAINTED))), part) is Severity.F1
    assert _sev(_assess(_base(dp(part, S.PAINTED, microns=420))), part) is Severity.F2   # >= 400 µm
    assert _sev(_assess(_base(dp(part, S.PAINTED, microns=399))), part) is Severity.F1


def test_rear_fender_replaced_is_a_note() -> None:
    """U25 (2026-11-30): a replaced rear fender alone is an F1 note, report or not; a welded one or
    welding into the surrounding structure stays R."""
    part = Part.REAR_LEFT_FENDER
    clean = _assess(_base(dp(part, S.REPLACED), dp(Part.C_PILLAR_LEFT, source=FactSource.REPORT),
                          dp(Part.ROOF_RAIL_LEFT, source=FactSource.REPORT)))
    assert _sev(clean, part) is Severity.F1 and not clean.has_r and clean.gate_ok
    unconfirmed = _assess(_base(dp(part, S.REPLACED)))
    assert _sev(unconfirmed, part) is Severity.F1 and not unconfirmed.has_r
    assert _sev(_assess(_base(dp(part, S.WELDED))), part) is Severity.R
    pillar = _assess(_base(dp(part, S.REPLACED), dp(Part.C_PILLAR_LEFT, S.WELDED)))
    assert pillar.has_r  # welding reached the C pillar


# --------------------------------------------------------------------------- trunk lid, bumpers


def test_trunk_lid_row() -> None:
    for status in (S.LOCAL_PAINTED, S.REMOVED_REFITTED):
        assert _sev(_assess(_base(dp(Part.TRUNK_LID, status))), Part.TRUNK_LID) is Severity.A
    # User calibration 2026-11-30 (#9): a painted trunk lid is a note that asks about the trunk area.
    painted = _assess(_base(dp(Part.TRUNK_LID, S.PAINTED)))
    note = next(f for f in painted.findings if f.part is Part.TRUNK_LID)
    assert note.severity is Severity.F1 and note.question is not None and "bagaj" in note.question.text.lower()
    assert painted.gate_ok
    replaced = _assess(_base(dp(Part.TRUNK_LID, S.REPLACED)))
    finding = next(f for f in replaced.findings if f.part is Part.TRUNK_LID)
    assert finding.severity is Severity.F1 and finding.question is not None  # ask rear panel / floor
    assert replaced.gate_ok


@pytest.mark.parametrize("status", [S.LOCAL_PAINTED, S.PAINTED, S.REPLACED, S.REMOVED_REFITTED])
def test_bumpers_any_status_ignores_microns(status: PartStatus) -> None:
    a = _assess(_base(dp(Part.FRONT_BUMPER, status, microns=900), dp(Part.REAR_BUMPER, status, microns=1200)))
    assert _sev(a, Part.FRONT_BUMPER) is Severity.A and _sev(a, Part.REAR_BUMPER) is Severity.A and a.gate_ok


def test_front_impact_cluster_is_f1() -> None:
    a = _assess(_base(dp(Part.FRONT_BUMPER, S.REPLACED), dp(Part.HEADLIGHT_LEFT, S.REPLACED),
                      dp(Part.FRONT_PANEL, S.REMOVED_REFITTED)))
    found = _pattern(a, "front_impact_cluster")
    assert found and found[0].severity is Severity.F1 and a.gate_ok


# --------------------------------------------------------------------------- pillars and structure

_WORK = [S.PDR, S.LOCAL_PAINTED, S.PAINTED, S.PUTTY, S.STRAIGHTENED, S.REPLACED, S.WELDED]


@pytest.mark.parametrize("part", [Part.A_PILLAR_LEFT, Part.A_PILLAR_RIGHT, Part.B_PILLAR_LEFT, Part.B_PILLAR_RIGHT])
@pytest.mark.parametrize("status", _WORK)
def test_a_b_pillars_any_work_is_r(part: Part, status: PartStatus) -> None:
    # U25 (2026-11-30 evening): local paint on any pillar is X -> '🔍 İnceleme' (the user decides)
    expected = Severity.X if status is S.LOCAL_PAINTED else Severity.R
    assert _sev(_assess(_base(dp(part, status))), part) is expected


@pytest.mark.parametrize("part", [Part.C_PILLAR_LEFT, Part.C_PILLAR_RIGHT, Part.D_PILLAR_LEFT, Part.D_PILLAR_RIGHT])
@pytest.mark.parametrize(
    ("status", "expected"),
    [
        (S.LOCAL_PAINTED, Severity.X),   # local / small work -> X (the only exception)
        (S.STRAIGHTENED, Severity.R),    # U15: a repaired pillar is hidden
        (S.PDR, Severity.X),
        (S.PAINTED, Severity.R),
        (S.PUTTY, Severity.R),
        (S.WELDED, Severity.R),
        (S.REPLACED, Severity.R),
    ],
)
def test_c_d_pillars(part: Part, status: PartStatus, expected: Severity) -> None:
    a = _assess(_base(dp(part, status)))
    assert _sev(a, part) is expected
    assert a.only_x is (expected is Severity.X)


@pytest.mark.parametrize(
    "part",
    [Part.PODYE_LEFT, Part.PODYE_RIGHT, Part.CHASSIS_FRONT_LEFT, Part.CHASSIS_FRONT_RIGHT, Part.CHASSIS_REAR_LEFT,
     Part.CHASSIS_REAR_RIGHT, Part.FRONT_BULKHEAD, Part.ROOF_RAIL_LEFT, Part.ROOF_RAIL_RIGHT, Part.FLOOR,
     Part.TRUNK_FLOOR],
)
@pytest.mark.parametrize("status", _WORK)
def test_structural_any_work_is_r(part: Part, status: PartStatus) -> None:
    # U25: local paint on a podye is X -> '🔍 İnceleme'; every other structural work stays R (hidden)
    podye = part in (Part.PODYE_LEFT, Part.PODYE_RIGHT)
    expected = Severity.X if podye and status is S.LOCAL_PAINTED else Severity.R
    assert _sev(_assess(_base(dp(part, status))), part) is expected


def test_structural_missing_is_not_a_finding_but_explicit_unknown_is() -> None:
    missing = _assess(_base())
    assert not [f for f in missing.findings if f.part is Part.PODYE_LEFT] and missing.gate_ok
    explicit = _assess(_base(dp(Part.PODYE_LEFT, S.UNKNOWN, source=FactSource.REPORT)))
    assert _sev(explicit, Part.PODYE_LEFT) is Severity.F2 and Part.PODYE_LEFT in explicit.gate_unknown


# --------------------------------------------------------------------------- sill, panels


@pytest.mark.parametrize(
    ("status", "expected"),
    [(S.LOCAL_PAINTED, Severity.X), (S.PAINTED, Severity.F2), (S.STRAIGHTENED, Severity.R),  # U25: local -> İnceleme
     (S.REPLACED, Severity.R), (S.WELDED, Severity.R), (S.ORIGINAL, Severity.A)],
)
def test_sill_row(status: PartStatus, expected: Severity) -> None:
    assert _sev(_assess(_base(dp(Part.SILL_LEFT, status))), Part.SILL_LEFT) is expected


def test_sill_plastic_trim_is_a_and_factory_coat_430() -> None:
    plastic = PanelMaterialFile.model_validate(
        {"models": [{"make": "Toyota", "model": "Corolla", "panels": {"sill_left": "plastic"}}]}
    )
    assert _sev(_assess(_base(dp(Part.SILL_LEFT, S.PAINTED)), materials=plastic), Part.SILL_LEFT) is Severity.A
    assert _sev(_assess(_base(dp(Part.SILL_RIGHT, microns=425))), Part.SILL_RIGHT) is Severity.A


@pytest.mark.parametrize("part", [Part.FRONT_PANEL, Part.REAR_PANEL])
@pytest.mark.parametrize(
    ("status", "expected"),
    [(S.REMOVED_REFITTED, Severity.F1), (S.REPLACED, Severity.F2), (S.STRAIGHTENED, Severity.F2)],
)
def test_front_rear_panel_row(part: Part, status: PartStatus, expected: Severity) -> None:
    assert _sev(_assess(_base(dp(part, status))), part) is expected


# --------------------------------------------------------------------------- full repaint and records


def test_full_repaint() -> None:
    report = _assess(sheet(dp(Part.HOOD, source=FactSource.REPORT), dp(Part.ROOF), full_repaint=True))
    found = _pattern(report, "full_repaint_hood_original")
    # U15 (2026-11-30): a stated full repaint is hidden even when a report shows the hood original.
    assert found and found[0].severity is Severity.R and report.has_r
    listing = _assess(_base(full_repaint=True))
    assert listing.has_r and _pattern(listing, "full_repaint")[0].severity is Severity.R


def test_records() -> None:
    assert _assess(_base(airbag_deployed=True)).has_r
    assert _assess(_base(km_rollback=KmRollback.DOCUMENTED)).has_r
    inferred = _assess(_base(km_rollback=KmRollback.INFERRED))
    assert not inferred.has_r and _pattern(inferred, "km_rollback_inferred")[0].severity is Severity.F2


# --------------------------------------------------------------------------- patterns


@pytest.mark.parametrize(("count", "expected"), [(2, None), (3, Severity.F1), (4, Severity.F1), (5, Severity.R)])
def test_painted_panel_count(count: int, expected: Severity | None) -> None:
    panels = [Part.FRONT_LEFT_DOOR, Part.FRONT_RIGHT_DOOR, Part.REAR_LEFT_DOOR, Part.REAR_RIGHT_DOOR, Part.TRUNK_LID]
    parts = [dp(p, S.PAINTED if i % 2 else S.LOCAL_PAINTED) for i, p in enumerate(panels[:count])]
    a = _assess(_base(*parts))
    # U15 (2026-11-30): >= 5 painted/local/replaced body panels hide the car (R) instead of the F2 question.
    found = _pattern(a, "painted_") + _pattern(a, "body_mostly_worked")
    assert a.painted_count == count
    assert (found[0].severity if found else None) is expected


def test_five_worked_panels_mixing_paint_and_replacement_hide_the_car() -> None:
    a = _assess(_base(dp(Part.FRONT_LEFT_DOOR, S.PAINTED), dp(Part.REAR_LEFT_DOOR, S.PAINTED),
                      dp(Part.FRONT_LEFT_FENDER, S.LOCAL_PAINTED), dp(Part.TRUNK_LID, S.LOCAL_PAINTED),
                      dp(Part.REAR_RIGHT_DOOR, S.REPLACED)))
    assert a.has_r and _pattern(a, "body_mostly_worked")[0].severity is Severity.R
    four = _assess(_base(dp(Part.FRONT_LEFT_DOOR, S.PAINTED), dp(Part.REAR_LEFT_DOOR, S.PAINTED),
                         dp(Part.FRONT_LEFT_FENDER, S.LOCAL_PAINTED), dp(Part.REAR_RIGHT_DOOR, S.REPLACED)))
    assert not four.has_r and not _pattern(four, "body_mostly_worked")


def test_local_paint_counting_is_configurable() -> None:
    rules = RULES.model_copy(update={"extensions": {**RULES.extensions, "damage": {"count_local_paint": False}}})
    parts = [dp(p, S.LOCAL_PAINTED) for p in (Part.FRONT_LEFT_DOOR, Part.FRONT_RIGHT_DOOR, Part.REAR_LEFT_DOOR)]
    assert _assess(_base(*parts), rules=rules).painted_count == 0


def test_three_replaced_panels_hide_the_car() -> None:
    """U15 (2026-11-30): >= 3 replaced body panels (doors included) are hidden (R), not a question."""
    a = _assess(_base(dp(Part.FRONT_LEFT_DOOR, S.REPLACED), dp(Part.FRONT_RIGHT_DOOR, S.REPLACED),
                      dp(Part.TRUNK_LID, S.REPLACED)))
    assert a.replaced_count == 3 and a.has_r
    assert _pattern(a, "many_replaced")[0].severity is Severity.R and not _pattern(a, "replaced_many")
    two = _assess(_base(dp(Part.FRONT_LEFT_DOOR, S.REPLACED), dp(Part.FRONT_RIGHT_DOOR, S.REPLACED)))
    assert not two.has_r


def test_same_side_cluster() -> None:
    cluster = [dp(Part.FRONT_LEFT_FENDER, S.PAINTED), dp(Part.FRONT_LEFT_DOOR, S.PAINTED),
               dp(Part.REAR_LEFT_FENDER, S.LOCAL_PAINTED)]
    a = _assess(_base(*cluster))
    found = _pattern(a, "same_side_cluster_left")
    assert found and found[0].severity is Severity.F2 and not a.has_r
    with_pillar = _assess(_base(*cluster, dp(Part.C_PILLAR_LEFT, S.LOCAL_PAINTED)))
    assert with_pillar.has_r and _pattern(with_pillar, "same_side_cluster_structure")
    other_side = _assess(_base(*cluster, dp(Part.C_PILLAR_RIGHT, S.LOCAL_PAINTED)))
    assert not other_side.has_r and other_side.only_x  # left cluster F2 + right C pillar X, no R
    assert not other_side.gate_ok


def test_microns_upgrade_counts_as_painted() -> None:
    a = _assess(_base(dp(Part.FRONT_LEFT_DOOR, microns=300), dp(Part.REAR_LEFT_DOOR, microns=100)))
    assert a.statuses[Part.FRONT_LEFT_DOOR] is S.PAINTED and a.statuses[Part.REAR_LEFT_DOOR] is S.ORIGINAL
    heavy = _assess(_base(dp(Part.FRONT_LEFT_DOOR, microns=900)))
    assert _sev(heavy, Part.FRONT_LEFT_DOOR) is Severity.F2  # >= 800 on a bolt-on -> F2


def test_panel_is_never_its_own_baseline() -> None:
    """A lone reading (or two inflated ones) must not define 'factory' for itself."""
    lone_roof = _assess(sheet(dp(Part.HOOD), dp(Part.ROOF, microns=300)))
    assert _sev(lone_roof, Part.ROOF) is Severity.R  # roof judged against the Toyota prior, not itself
    pair = _assess(_base(dp(Part.FRONT_LEFT_DOOR, microns=300), dp(Part.FRONT_RIGHT_DOOR, microns=110),
                         dp(Part.REAR_LEFT_DOOR, microns=105), dp(Part.REAR_RIGHT_DOOR, microns=100)))
    assert pair.statuses[Part.FRONT_LEFT_DOOR] is S.PAINTED  # base = median of the other three


def test_film_keeps_hood_in_check_band_clear() -> None:
    hood = dp(Part.HOOD, microns=195)
    assert _sev(_assess(_base(hood)), Part.HOOD) is Severity.F2
    assert _sev(_assess(_base(hood, film_ppf=True)), Part.HOOD) is Severity.A
    assert _sev(_assess(_base(dp(Part.HOOD, microns=260), film_ppf=True)), Part.HOOD) is Severity.R


def test_uniform_elevation_and_film() -> None:
    elevated = {p: dp(p, microns=190) for p in DIAGRAM_PARTS}
    a = _assess(FactSheet(damage=elevated))
    assert _pattern(a, "uniform_elevation")[0].severity is Severity.F1
    film = _assess(FactSheet(damage=elevated, film_ppf=True))
    assert not _pattern(film, "uniform_elevation") and film.notes


# --------------------------------------------------------------------------- conflicts and confidence


def _fact(part: Part, status: PartStatus, source: FactSource, confidence: float = 1.0) -> Fact:
    return Fact.damage(part, status, source=source, confidence=confidence)


def test_listing_vs_report_conflict_max_severity() -> None:
    report_painted = FactSheet(
        damage=with_parts(diagram(), dp(Part.HOOD, S.ORIGINAL)),
        provenance=provenance(_fact(Part.HOOD, S.ORIGINAL, FactSource.LISTING),
                              _fact(Part.HOOD, S.PAINTED, FactSource.REPORT)),
    )
    assert _sev(_assess(report_painted), Part.HOOD) is Severity.R
    listing_painted = FactSheet(
        damage=with_parts(diagram(), dp(Part.HOOD, S.ORIGINAL, source=FactSource.REPORT)),
        provenance=provenance(_fact(Part.HOOD, S.PAINTED, FactSource.LISTING),
                              _fact(Part.HOOD, S.ORIGINAL, FactSource.REPORT)),
    )
    assert _sev(_assess(listing_painted), Part.HOOD) is Severity.R


def test_per_part_severity_beats_generic_rank() -> None:
    """Merged by PartStatus.rank a C pillar would be 'straightened' (X); 'painted' (R) must win."""
    facts = FactSheet(
        damage=with_parts(diagram(), dp(Part.C_PILLAR_LEFT, S.STRAIGHTENED, source=FactSource.REPORT)),
        provenance=provenance(_fact(Part.C_PILLAR_LEFT, S.STRAIGHTENED, FactSource.REPORT),
                              _fact(Part.C_PILLAR_LEFT, S.PAINTED, FactSource.LISTING)),
    )
    assert _sev(_assess(facts), Part.C_PILLAR_LEFT) is Severity.R


def test_unknown_never_overrides_known() -> None:
    facts = FactSheet(
        damage=with_parts(diagram(), dp(Part.HOOD, S.ORIGINAL, source=FactSource.SELLER_PHONE)),
        provenance=provenance(_fact(Part.HOOD, S.UNKNOWN, FactSource.LISTING),
                              _fact(Part.HOOD, S.ORIGINAL, FactSource.SELLER_PHONE)),
    )
    a = _assess(facts)
    assert _sev(a, Part.HOOD) is Severity.A and a.gate_ok


def test_belirtilmemis_and_low_confidence_are_unknown() -> None:
    explicit = _assess(_base(dp(Part.HOOD, S.UNKNOWN)))
    assert explicit.statuses[Part.HOOD] is S.UNKNOWN and Part.HOOD in explicit.gate_unknown
    low = _assess(_base(dp(Part.HOOD, S.ORIGINAL, source=FactSource.PHOTO, confidence=0.5)))
    assert _sev(low, Part.HOOD) is Severity.F2 and not low.gate_ok


# --------------------------------------------------------------------------- gate and summary


def test_clean_diagram_passes_gate() -> None:
    a = _assess(FactSheet(damage=diagram()))
    assert a.gate_ok and a.worst is Severity.A and not a.findings and a.summary_tr == "boya/değişen yok (beyan)"
    assert a.teyit == ["şasi, podye ve direkler bağımsız ekspertizle teyit edilecek"]


def test_hood_and_roof_pdr_pass_the_gate() -> None:
    """U15: paintless roof hail repair is not roof work, only a note."""
    assert _assess(_base(dp(Part.HOOD, S.PDR))).gate_ok
    assert _assess(_base(dp(Part.ROOF, S.PDR))).gate_ok


def test_report_covering_structure_removes_teyit() -> None:
    a = _assess(_base(dp(Part.PODYE_LEFT, source=FactSource.REPORT)))
    assert not a.teyit


def test_no_information_summary() -> None:
    a = _assess(FactSheet())
    assert a.summary_tr.startswith("kaput: bilgi yok") and not a.gate_ok
    assert set(a.gate_unknown) == {Part.HOOD, Part.ROOF}


def test_unknown_material_defaults_to_steel() -> None:
    assert MATERIALS.material_for(Part.HOOD, make="Toyota", model="Corolla") is PanelMaterial.STEEL
    assert MATERIALS.material_for(Part.HOOD, make="Toyota", model="Prius") is PanelMaterial.ALUMINIUM
