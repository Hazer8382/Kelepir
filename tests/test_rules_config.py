"""config/rules.yaml and config/panel_material.yaml: complete, spec-consistent, extensions valid."""

from __future__ import annotations

import pytest
from helpers_rules import real_materials, real_rules, real_settings

from kelepir.config.schemas import RulesFile
from kelepir.core.enums import PanelMaterial, Part, PartStatus, Severity
from kelepir.core.errors import ConfigError
from kelepir.rules._config import rules_extensions

RULES = real_rules()
S = PartStatus

# Cells decided by rules.patterns instead of the per-part table (single source of truth).
PATTERN_CELLS = {
    (Part.ROOF, S.PDR),
    (Part.GLASS_ROOF, S.REPLACED),
    (Part.REAR_LEFT_FENDER, S.REPLACED),
    (Part.REAR_RIGHT_FENDER, S.REPLACED),
}


def test_every_part_and_status_is_covered() -> None:
    assert set(RULES.parts) == set(Part)
    for part, rule in RULES.parts.items():
        for status in PartStatus:
            if status is S.UNKNOWN or (part, status) in PATTERN_CELLS:
                continue
            assert rule.severity_for(status) is not None, (part, status)
        assert rule.severity_for(S.ORIGINAL) is Severity.A, part
    for part, status in PATTERN_CELLS:
        assert RULES.parts[part].severity_for(status) is None, (part, status)


def test_left_and_right_are_symmetric() -> None:
    for part in Part:
        if part.side != "left":
            continue
        mirror = Part(part.value.replace("left", "right"))
        assert RULES.parts[part].statuses == RULES.parts[mirror].statuses, part
        assert RULES.parts[part].unknown is RULES.parts[mirror].unknown, part


@pytest.mark.parametrize(
    ("part", "status", "severity"),
    [
        (Part.HOOD, S.PDR, Severity.F1),
        (Part.HOOD, S.REMOVED_REFITTED, Severity.F2),
        (Part.HOOD, S.LOCAL_PAINTED, Severity.R),
        (Part.HOOD, S.REPLACED, Severity.R),
        (Part.ROOF, S.LOCAL_PAINTED, Severity.R),
        (Part.TRUNK_LID, S.REPLACED, Severity.F1),
        (Part.FRONT_LEFT_FENDER, S.REPLACED, Severity.F1),
        (Part.REAR_LEFT_FENDER, S.PAINTED, Severity.F1),
        (Part.REAR_LEFT_FENDER, S.PUTTY, Severity.F2),
        (Part.C_PILLAR_RIGHT, S.LOCAL_PAINTED, Severity.X),
        (Part.C_PILLAR_RIGHT, S.WELDED, Severity.R),
        (Part.B_PILLAR_LEFT, S.PDR, Severity.R),
        (Part.SILL_LEFT, S.PAINTED, Severity.F2),
        (Part.SILL_LEFT, S.STRAIGHTENED, Severity.R),
        (Part.FRONT_PANEL, S.REMOVED_REFITTED, Severity.F1),
        (Part.REAR_PANEL, S.REPLACED, Severity.F2),
        (Part.TRUNK_FLOOR, S.PAINTED, Severity.R),
    ],
)
def test_spec_table_cells(part: Part, status: PartStatus, severity: Severity) -> None:
    assert RULES.parts[part].severity_for(status) is severity


def test_unknown_policy() -> None:
    for part in (Part.HOOD, Part.ROOF, Part.REAR_LEFT_FENDER, Part.A_PILLAR_LEFT, Part.PODYE_RIGHT):
        assert RULES.parts[part].unknown is Severity.F2
    for part in (Part.FRONT_LEFT_DOOR, Part.FRONT_BUMPER, Part.WINDSHIELD):
        assert RULES.parts[part].unknown is Severity.A


def test_x_only_on_c_d_pillars_and_patterns() -> None:
    """The user granted one exception: small C/D pillar work (spec 0, review finding 3). U25
    (2026-11-30 evening): local paint on any pillar, podye or sill is X too: '🔍 İnceleme', the
    user decides (rules/inceleme.py); every other pillar/podye work stays R (hidden)."""
    x_parts = {part for part, rule in RULES.parts.items() if Severity.X in rule.statuses.values()}
    assert x_parts == {Part.C_PILLAR_LEFT, Part.C_PILLAR_RIGHT, Part.D_PILLAR_LEFT, Part.D_PILLAR_RIGHT,
                       Part.A_PILLAR_LEFT, Part.A_PILLAR_RIGHT, Part.B_PILLAR_LEFT, Part.B_PILLAR_RIGHT,
                       Part.PODYE_LEFT, Part.PODYE_RIGHT, Part.SILL_LEFT, Part.SILL_RIGHT}
    for part in x_parts - {Part.C_PILLAR_LEFT, Part.C_PILLAR_RIGHT, Part.D_PILLAR_LEFT, Part.D_PILLAR_RIGHT}:
        assert [s for s, sev in RULES.parts[part].statuses.items() if sev is Severity.X] == [PartStatus.LOCAL_PAINTED]
    # U25 (2026-11-30): a replaced rear fender alone is a note, never a hide (welding into the
    # surrounding structure is judged by the welded-part, pillar and kesme_ekleme rules).
    assert RULES.patterns.rear_fender_replaced_c_pillar_clean is Severity.F1
    assert RULES.patterns.rear_fender_replaced_otherwise is Severity.F1


def test_patterns_microns_tramer_and_gate_match_the_spec() -> None:
    p = RULES.patterns
    assert (p.painted_f1_min, p.painted_f2_min, p.replaced_f2_min) == (3, 5, 3)
    assert p.same_side_cluster is Severity.F2 and p.same_side_cluster_with_structure is Severity.R
    # U15 (2026-11-30): a stated full repaint is always hidden.
    assert p.full_repaint_hood_original is Severity.R and p.full_repaint_otherwise is Severity.R
    m = RULES.microns
    assert (m.factory_floor, m.factory_base_offset, m.local_max, m.panel_max, m.putty_max) == (160, 45, 250, 400, 800)
    assert m.brand_priors["Toyota"] == (70, 120) and m.brand_priors["Volkswagen"] == (120, 180)
    assert (m.hood.r_min, m.hood.delta_over_base, m.hood.delta_over_fenders) == (250, 50, 40)
    t = RULES.tramer
    assert {y: t.cpi_multipliers[y] for y in (2019, 2020, 2021, 2022, 2023, 2024, 2025)} == {
        2019: 10.0, 2020: 8.9, 2021: 6.5, 2022: 3.9, 2023: 2.4, 2024: 1.65, 2025: 1.26}
    assert [b.max_ratio for b in t.bands] == [0.03, 0.10, 0.25, None]
    assert [b.severity for b in t.bands] == [Severity.A, Severity.F1, Severity.F2, Severity.X]
    assert t.bands[-1].severity_if_not_bolt_on is Severity.R
    assert RULES.gate.must_be_original_or_pdr == [Part.HOOD, Part.ROOF]
    assert set(RULES.scam.decisive_signals) == {"deposit_request", "foreign_number", "external_payment_link",
                                                "abroad_shipping", "safe_deposit", "notary_deposit"}
    assert RULES.f4.lpg_removed_rejects and RULES.f4.otv_exempt_years == 5


def test_settings_thresholds_used_by_rules() -> None:
    s = real_settings()
    assert (s.price.band_min, s.price.band_max, s.price.budget_after_negotiation) == (950_000, 1_300_000, 1_150_000)
    assert s.thresholds.risky_cheap_pp == -22 and s.thresholds.low_confidence_pp == -12


def test_extensions_validate_and_reject_typos() -> None:
    ext = rules_extensions(RULES)
    assert ext.damage.count_local_paint and ext.resale.holding_km == 45_000 and ext.motivated.long_listed_days == 30
    bad = RulesFile.model_validate({"extensions": {"damage": {"count_local_paints": True}}})
    with pytest.raises(ConfigError, match="extensions"):
        rules_extensions(bad)
    assert rules_extensions(RulesFile()).damage.low_confidence == 0.6  # defaults without the section


def test_panel_material_defaults() -> None:
    materials = real_materials()
    assert materials.material_for(Part.FRONT_BUMPER) is PanelMaterial.PLASTIC
    assert materials.material_for(Part.WINDSHIELD) is PanelMaterial.GLASS
    assert materials.material_for(Part.SILL_LEFT, make="Fiat", model="Egea") is PanelMaterial.STEEL
