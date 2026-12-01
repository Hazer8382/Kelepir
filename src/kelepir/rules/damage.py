"""Damage table evaluation (spec 6.1, config/rules.yaml). Owner: C (rules).

Per-part base severity from ``rules.parts``; microns only upgrade a status (rules.microns);
cross-part patterns (rules.patterns): 3-4 painted -> F1; >= 5 painted or >= 3 replaced -> F2;
same-side cluster -> F2 (with pillar/sill work -> R); door replaced + B-pillar unknown -> F2;
door replaced + same-side pillar or sill cut/weld/replace -> R, but + sill only painted -> F2
with a podye question (user decision U4, docs/decisions.md). 'Sill work' is always
straightened/replaced/welded (U4); outer sill paint stays the sill's own F2. A damage note next
to an 'original'/unreadable part ('havuz içinde hasar mevcut') leaves the part unknown;
front fender replaced + same-side podye unconfirmed -> F2; rear fender replaced -> X only if a
report says C-pillar & roof rail untouched, else R; full repaint -> F2 if report shows hood
original, else R. Listing vs report conflict -> maximum severity. 'Belirtilmemiş' = unknown.
The ALINIR gate (rules.gate) is evaluated here too.

Implementation notes:
- Every fact about a part is a candidate: the merged ``FactSheet.damage`` entry and all
  ``FactSheet.provenance['damage.<part>']`` facts. The candidate with the highest *per-part*
  severity wins (the generic PartStatus.rank used by the merge is not monotone with the table,
  e.g. a C pillar 'straightened' is X but 'painted' is R). Unknown never beats a known status;
  candidates below the low-confidence threshold (0.6) count as unknown.
- A part with no fact at all is "not declared". Hood and roof (``gate.must_be_original_or_pdr``)
  must be declared original/PDR for ALINIR, so missing = unknown = F2 for them. Structural parts
  never appear on marketplace diagrams; they only block ALINIR when a source explicitly marks
  them unknown or a pattern (door/fender/cluster) calls for them. They are always printed as
  "bağımsız ekspertizle teyit edilecek" until a report covers them.
- Conditional table cells come from ``rules.patterns`` (single source of truth): roof hail PDR,
  glass roof replaced, rear fender replaced (X/R) and full repaint.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from pydantic import Field

from kelepir.config.schemas import PanelMaterialFile, RulesFile
from kelepir.core.enums import (
    DIAGRAM_PARTS,
    FactSource,
    FilterStep,
    KmRollback,
    PanelMaterial,
    Part,
    PartStatus,
    Severity,
    max_severity,
)
from kelepir.core.models import (
    DamagePart,
    FactSheet,
    KModel,
    Question,
    Reason,
    damage_field,
    parse_damage_field,
)
from kelepir.rules._config import DamageOptions, rules_extensions
from kelepir.rules._text import fold
from kelepir.rules.labels import SIDE_TR, STATUS_TR, capitalize_tr, part_status_text, part_text
from kelepir.rules.microns import (
    HoodVerdict,
    MicronBand,
    MicronBaseline,
    band_status,
    baseline,
    classify_reading,
    hood_verdict,
    is_low_reading,
    upgraded_status,
)


class DamageFinding(KModel):
    part: Part | None = None
    status: PartStatus | None = None
    severity: Severity
    reason: Reason
    question: Question | None = None
    pattern: str | None = None


class DamageAssessment(KModel):
    findings: list[DamageFinding] = Field(default_factory=list)
    worst: Severity = Severity.A
    has_r: bool = False
    only_x: bool = False
    gate_ok: bool = False
    gate_unknown: list[Part] = Field(default_factory=list)
    gate_f2: list[Part] = Field(default_factory=list)
    painted_count: int = 0
    replaced_count: int = 0
    summary_tr: str = ""
    # module-internal additions (defaults keep the contract shape)
    baseline: MicronBaseline | None = None
    statuses: dict[Part, PartStatus] = Field(default_factory=dict)
    notes: list[str] = Field(default_factory=list)
    teyit: list[str] = Field(default_factory=list)
    # Round 5: parts whose sources disagree in a way that changes the part's severity (original vs
    # worked, paint vs replaced); the most severe reading still counts, and U25 makes it İnceleme.
    conflicts: dict[Part, list[PartStatus]] = Field(default_factory=dict)

    def by_severity(self, severity: Severity) -> list[DamageFinding]:
        return [f for f in self.findings if f.severity is severity]


# --------------------------------------------------------------------------- part sets

BODY_PANELS: frozenset[Part] = frozenset(DIAGRAM_PARTS - {Part.FRONT_BUMPER, Part.REAR_BUMPER})
REAR_FENDERS: frozenset[Part] = frozenset({Part.REAR_LEFT_FENDER, Part.REAR_RIGHT_FENDER})
# Bolt-on (civatalı) body panels: doors, front fenders, trunk lid (the hood is bolt-on too, but
# any hood work is R). Rear fenders and the roof are welded panels.
_BOLT_ON_PANELS: frozenset[Part] = frozenset(
    {
        Part.HOOD,
        Part.TRUNK_LID,
        Part.FRONT_LEFT_FENDER,
        Part.FRONT_RIGHT_FENDER,
        Part.FRONT_LEFT_DOOR,
        Part.FRONT_RIGHT_DOOR,
        Part.REAR_LEFT_DOOR,
        Part.REAR_RIGHT_DOOR,
    }
)
STRUCTURAL_PARTS: frozenset[Part] = frozenset(
    {
        Part.A_PILLAR_LEFT,
        Part.A_PILLAR_RIGHT,
        Part.B_PILLAR_LEFT,
        Part.B_PILLAR_RIGHT,
        Part.C_PILLAR_LEFT,
        Part.C_PILLAR_RIGHT,
        Part.D_PILLAR_LEFT,
        Part.D_PILLAR_RIGHT,
        Part.PODYE_LEFT,
        Part.PODYE_RIGHT,
        Part.CHASSIS_FRONT_LEFT,
        Part.CHASSIS_FRONT_RIGHT,
        Part.CHASSIS_REAR_LEFT,
        Part.CHASSIS_REAR_RIGHT,
        Part.SILL_LEFT,
        Part.SILL_RIGHT,
        Part.FRONT_BULKHEAD,
        Part.ROOF_RAIL_LEFT,
        Part.ROOF_RAIL_RIGHT,
        Part.FLOOR,
        Part.TRUNK_FLOOR,
    }
)

_PAINT = frozenset({PartStatus.LOCAL_PAINTED, PartStatus.PAINTED, PartStatus.PUTTY})
_WORK = frozenset(
    {
        PartStatus.LOCAL_PAINTED,
        PartStatus.PAINTED,
        PartStatus.PUTTY,
        PartStatus.STRAIGHTENED,
        PartStatus.REPLACED,
        PartStatus.WELDED,
    }
)
_REPLACED = frozenset({PartStatus.REPLACED, PartStatus.WELDED})
_COSMETIC = frozenset(
    {
        PartStatus.PDR,
        PartStatus.REMOVED_REFITTED,
        PartStatus.LOCAL_PAINTED,
        PartStatus.PAINTED,
        PartStatus.PUTTY,
    }
)
_SOFT_MATERIALS = frozenset({PanelMaterial.PLASTIC, PanelMaterial.COMPOSITE})

_SIDES: dict[str, dict[str, Part]] = {
    "left": {
        "front_fender": Part.FRONT_LEFT_FENDER,
        "front_door": Part.FRONT_LEFT_DOOR,
        "rear_door": Part.REAR_LEFT_DOOR,
        "rear_fender": Part.REAR_LEFT_FENDER,
        "a": Part.A_PILLAR_LEFT,
        "b": Part.B_PILLAR_LEFT,
        "c": Part.C_PILLAR_LEFT,
        "d": Part.D_PILLAR_LEFT,
        "sill": Part.SILL_LEFT,
        "podye": Part.PODYE_LEFT,
        "roof_rail": Part.ROOF_RAIL_LEFT,
    },
    "right": {
        "front_fender": Part.FRONT_RIGHT_FENDER,
        "front_door": Part.FRONT_RIGHT_DOOR,
        "rear_door": Part.REAR_RIGHT_DOOR,
        "rear_fender": Part.REAR_RIGHT_FENDER,
        "a": Part.A_PILLAR_RIGHT,
        "b": Part.B_PILLAR_RIGHT,
        "c": Part.C_PILLAR_RIGHT,
        "d": Part.D_PILLAR_RIGHT,
        "sill": Part.SILL_RIGHT,
        "podye": Part.PODYE_RIGHT,
        "roof_rail": Part.ROOF_RAIL_RIGHT,
    },
}

# Lower = asked first (elimination order): hard-rule parts before cosmetic patterns.
_QUESTION_PRIORITY: dict[Part, int] = {
    Part.HOOD: 10,
    Part.ROOF: 11,
    Part.A_PILLAR_LEFT: 18,
    Part.A_PILLAR_RIGHT: 18,
    Part.B_PILLAR_LEFT: 18,
    Part.B_PILLAR_RIGHT: 18,
    Part.PODYE_LEFT: 19,
    Part.PODYE_RIGHT: 19,
    Part.CHASSIS_FRONT_LEFT: 19,
    Part.CHASSIS_FRONT_RIGHT: 19,
    Part.CHASSIS_REAR_LEFT: 19,
    Part.CHASSIS_REAR_RIGHT: 19,
    Part.FRONT_BULKHEAD: 19,
    Part.ROOF_RAIL_LEFT: 19,
    Part.ROOF_RAIL_RIGHT: 19,
    Part.FLOOR: 19,
    Part.TRUNK_FLOOR: 19,
    Part.C_PILLAR_LEFT: 21,
    Part.C_PILLAR_RIGHT: 21,
    Part.D_PILLAR_LEFT: 21,
    Part.D_PILLAR_RIGHT: 21,
    Part.SILL_LEFT: 22,
    Part.SILL_RIGHT: 22,
    Part.REAR_LEFT_FENDER: 23,
    Part.REAR_RIGHT_FENDER: 23,
    Part.FRONT_PANEL: 28,
    Part.REAR_PANEL: 28,
    Part.GLASS_ROOF: 30,
}
_DEFAULT_QUESTION_PRIORITY = 35
_PART_ORDER = {part: index for index, part in enumerate(Part)}


# --------------------------------------------------------------------------- per-part state


@dataclass
class _PartState:
    part: Part
    present: bool = False
    declared: PartStatus = PartStatus.UNKNOWN
    status: PartStatus = PartStatus.UNKNOWN
    severity: Severity = Severity.A
    microns: int | None = None
    band: MicronBand | None = None
    source: FactSource | None = None
    report_original: bool = False
    material: PanelMaterial = PanelMaterial.STEEL
    notes: list[str] = field(default_factory=list)
    damage_note: str | None = None  # 'HAVUZ İÇİNDE HASAR MEVCUTTUR' next to an original/unread part
    conflict: tuple[PartStatus, ...] = ()  # statuses two sources disagree on (round 5)

    @property
    def worked(self) -> bool:
        """Body work beyond PDR/refit (paint, putty, straightening, replacement, welding)."""
        return self.status in _WORK

    @property
    def structural_work(self) -> bool:
        """Any work on a structural part (cosmetic work on a plastic trim does not count)."""
        if self.status in (PartStatus.ORIGINAL, PartStatus.UNKNOWN):
            return False
        return not (self.material in _SOFT_MATERIALS and self.status in _COSMETIC)


@dataclass
class _Ctx:
    rules: RulesFile
    materials: PanelMaterialFile
    opts: DamageOptions
    base: MicronBaseline
    film: bool
    make: str | None
    model: str | None
    generation: str | None
    model_year: int | None
    damage: dict[Part, DamagePart] = field(default_factory=dict)
    front_fender_readings: list[int] = field(default_factory=list)
    # U19: a favourite's painted bolt-on panels up to this count do not make the '3-4 boyalı
    # parça' F1 pattern (the >= 5 painted F2 pattern still counts every panel).
    paint_allowance: int = 0
    _bases: dict[Part, float] = field(default_factory=dict)

    def material(self, part: Part) -> PanelMaterial:
        return self.materials.material_for(
            part, make=self.make, model=self.model, generation=self.generation, year=self.model_year
        )

    def base_for(self, part: Part) -> float:
        """Leave-one-out baseline: a panel is never compared with its own reading (K7: only
        steel factory-paint readings count)."""
        if part not in self._bases:
            self._bases[part] = baseline(
                self.damage, self.make, self.rules.microns, exclude=part, material_of=self.material
            ).value
        return self._bases[part]


def _status_severity(part: Part, status: PartStatus, ctx: _Ctx) -> Severity:
    """Severity of one status of one part: pattern overrides, plastic trims, then the table."""
    patterns = ctx.rules.patterns
    if part is Part.ROOF and status is PartStatus.PDR:
        return patterns.hail_pdr_roof
    if part is Part.GLASS_ROOF and status is PartStatus.REPLACED:
        return patterns.glass_roof_replaced
    if part in REAR_FENDERS and status is PartStatus.REPLACED:
        return patterns.rear_fender_replaced_otherwise  # may become X in _apply_rear_fender_rule
    if ctx.material(part) in _SOFT_MATERIALS and status in _COSMETIC:
        return Severity.A
    rule = ctx.rules.parts.get(part)
    severity = rule.severity_for(status) if rule is not None else None
    if severity is not None:
        return severity
    # Not covered by the table: original is fine, anything else needs an answer.
    return Severity.A if status is PartStatus.ORIGINAL else Severity.F2


# Round 5 (listing 826): which readings of one part contradict each other.
_CONFLICT_CLASS: dict[PartStatus, str] = {
    PartStatus.ORIGINAL: "original",
    PartStatus.LOCAL_PAINTED: "paint",
    PartStatus.PAINTED: "paint",
    PartStatus.PUTTY: "paint",
    PartStatus.STRAIGHTENED: "paint",
    PartStatus.REPLACED: "replaced",
    PartStatus.WELDED: "replaced",
}


def _conflict(part: Part, statuses: set[PartStatus], ctx: _Ctx) -> tuple[PartStatus, ...]:
    """The statuses of a part that its sources disagree on - original vs worked, or paint vs
    replaced - when the choice changes the part's severity (a painted vs replaced door is A
    either way); empty otherwise. The most severe reading still counts (spec 6.1); the conflict
    makes the car '🔍 İnceleme' (U25) instead of a silent pick."""
    relevant = sorted((s for s in statuses if s in _CONFLICT_CLASS), key=lambda s: s.rank or 0)
    if len({_CONFLICT_CLASS[s] for s in relevant}) < 2:
        return ()
    if len({_status_severity(part, s, ctx) for s in relevant}) < 2:
        return ()
    return tuple(relevant)


def _candidates(facts: FactSheet, part: Part, low_confidence: float) -> list[DamagePart]:
    found: list[DamagePart] = []
    merged = facts.damage.get(part)
    if merged is not None:
        found.append(merged)
    for fact in facts.provenance.get(damage_field(part), ()):
        try:
            dp = fact.as_damage_part()
        except ValueError:
            dp = None
        if dp is not None:
            found.append(dp)
    unknown = {"status": PartStatus.UNKNOWN, "microns": None}
    return [dp if dp.confidence >= low_confidence else dp.model_copy(update=unknown) for dp in found]


# A report note next to an 'original'/unreadable part ("ORİJİNAL - HAVUZ İÇİNDE HASAR
# MEVCUTTUR", "çatlak", "deforme"): the part's state is unknown, never clean (samples/eval
# REPORT.md, Konya Taliant). Folded text; negated notes ('hasar yok') and 'hasarsız' do not count.
_DAMAGE_NOTE_RE = re.compile(
    r"(?<![a-z])(?:hasar(?!s[iu]z)\w*|catla\w*|kirik\w*|kirilm\w*|deform\w*|yirtik\w*|yirtil\w*)"
)
_DAMAGE_NOTE_NEGATED_RE = re.compile(
    r"(?<![a-z])(?:hasar|catlak|kirik|deformasyon|yirtik)\w*\s+(?:yok\w*|bulunm\w*|tespit\s+edilmedi|"
    r"gorulmedi|mevcut\s+degil\w*|olmayan)"
)


def damage_note(evidence: str | None) -> str | None:
    """The note of the evidence when it reports damage on the part (``None`` otherwise). A
    'kanıt; not: ...' evidence (EXTRACT's note column) gives only the note part."""
    if not evidence:
        return None
    text = " ".join(evidence.split())
    folded = fold(text)
    for match in _DAMAGE_NOTE_RE.finditer(folded):
        window = folded[match.start() : match.end() + 40]
        if not _DAMAGE_NOTE_NEGATED_RE.match(window):
            marker = folded.rfind("not:", 0, match.start())
            note = text[marker + len("not:") :].strip() if marker >= 0 and len(folded) == len(text) else text
            return note[:160]
    return None


def _apply_damage_note(state: _PartState, candidates: list[DamagePart], ctx: _Ctx) -> None:
    """An 'original' or unknown reading with a damage note leaves the part unknown (at least the
    part's 'belirtilmemiş' severity): maximum severity wins, a note is a finding (spec 6.1)."""
    if state.status not in (PartStatus.ORIGINAL, PartStatus.UNKNOWN):
        return
    notes = [n for c in candidates if c.status in (PartStatus.ORIGINAL, PartStatus.UNKNOWN)
             and (n := damage_note(c.evidence)) is not None]
    if not notes:
        return
    rule = ctx.rules.parts.get(state.part)
    unknown = rule.unknown if rule is not None else Severity.F2
    state.damage_note = notes[0]
    state.status = PartStatus.UNKNOWN
    state.severity = max_severity(state.severity, unknown)


def _part_state(part: Part, facts: FactSheet, ctx: _Ctx) -> _PartState:
    candidates = _candidates(facts, part, ctx.opts.low_confidence)
    state = _PartState(part=part, present=bool(candidates), material=ctx.material(part))
    if not candidates:
        return state
    known = [c for c in candidates if c.status is not PartStatus.UNKNOWN]
    if known:
        best = max(
            known,
            key=lambda c: (
                _status_severity(part, c.status, ctx).rank,
                c.status.rank if c.status.rank is not None else -1,
                c.source.trust if c.source is not None else 0,
            ),
        )
        state.declared = best.status
        state.source = best.source
    else:
        state.declared = PartStatus.UNKNOWN
        state.source = candidates[0].source
    state.status = state.declared
    state.severity = _status_severity(part, state.declared, ctx)
    state.conflict = _conflict(part, {c.status for c in known}, ctx)
    readings = [c.microns for c in candidates if c.microns is not None and c.microns > 0]
    if readings:
        _apply_microns(state, max(readings), ctx)
    _apply_damage_note(state, candidates, ctx)
    state.report_original = state.status is PartStatus.ORIGINAL and any(
        c.status is PartStatus.ORIGINAL and c.source in ctx.opts.report_sources for c in known
    )
    return state


def _apply_microns(state: _PartState, reading: int, ctx: _Ctx) -> None:
    """Upgrade the part by its worst reading (never downgrade; spec 6.2)."""
    part = state.part
    micron_rules = ctx.rules.microns
    base = ctx.base_for(part)
    state.microns = reading
    band = classify_reading(
        reading, base, part=part, material=state.material, rules=micron_rules, film=ctx.film
    )
    state.band = band
    if band in (MicronBand.IGNORED, MicronBand.UNKNOWN):
        return
    if part is Part.HOOD:
        verdict = hood_verdict(reading, base, front_fenders=ctx.front_fender_readings, rules=micron_rules)
        if verdict is HoodVerdict.PAINTED:
            painted = _status_severity(part, PartStatus.PAINTED, ctx)
            if painted.rank > state.severity.rank:
                state.status, state.severity = PartStatus.PAINTED, painted
            elif painted is state.severity:
                state.status = upgraded_status(state.declared, MicronBand.PANEL)
            state.notes.append(f"{reading} µm")
        elif verdict is HoodVerdict.CHECK:
            if ctx.film and reading <= micron_rules.film_uniform_range[1]:
                state.notes.append(f"{reading} µm (PPF/kaplama)")
            else:
                state.severity = max_severity(state.severity, Severity.F2)
                state.notes.append(f"{reading} µm — ölçüm teyit edilmeli")
        return
    implied = band_status(band)
    if implied is not None:
        implied_severity = _status_severity(part, implied, ctx)
        if implied_severity.rank > state.severity.rank:
            state.status, state.severity = implied, implied_severity
            state.notes.append(f"{reading} µm")
        elif implied_severity is state.severity:
            upgraded = upgraded_status(state.declared, band)
            if upgraded is not state.status:
                state.status = upgraded
                state.notes.append(f"{reading} µm")
    if band is MicronBand.HEAVY:
        state.severity = max_severity(state.severity, Severity.F2)
        state.notes.append("≥800 µm: yoğun macun veya çok kat boya")
    if part in REAR_FENDERS and reading >= ctx.rules.patterns.rear_fender_f2_microns:
        if state.severity.rank < Severity.F2.rank:
            state.severity = Severity.F2
            state.notes.append(f"{reading} µm: macun şüphesi")
    opts = ctx.opts
    if band is MicronBand.FACTORY and is_low_reading(
        reading, base, absolute=opts.low_reading_abs, below_base=opts.low_reading_below_base
    ):
        state.notes.append(f"{reading} µm düşük: değişen şüphesi (kesin değil)")


# --------------------------------------------------------------------------- findings


def _question_priority(
    part: Part | None, severity: Severity, default: int = _DEFAULT_QUESTION_PRIORITY
) -> int:
    base = _QUESTION_PRIORITY.get(part, default) if part is not None else default
    return base if severity.rank >= Severity.F2.rank else base + 20


def _default_question(part: Part) -> str:
    return f"{capitalize_tr(part_text(part))} orijinal mi? Boya, değişen veya işlem var mı?"


def _reason_text(state: _PartState) -> str:
    if state.damage_note:
        text = f"{part_text(state.part)}: hasar notu var (“{state.damage_note}”), durum teyit edilmeli"
    else:
        text = part_status_text(state.part, state.status)
    extras = list(state.notes)
    if state.status is not state.declared and state.declared is not PartStatus.UNKNOWN:
        extras.append(f"beyan: {STATUS_TR[state.declared]}")
    return f"{text} ({'; '.join(extras)})" if extras else text


def _part_finding(state: _PartState, ctx: _Ctx) -> DamageFinding | None:
    if not state.present:
        if state.part in ctx.rules.gate.must_be_original_or_pdr:
            rule = ctx.rules.parts.get(state.part)
            severity = rule.unknown if rule is not None else Severity.F2
            severity = max_severity(severity, Severity.F2)
            message = f"{part_text(state.part)}: bilgi yok (boya/değişen belirtilmemiş)"
            return DamageFinding(
                part=state.part,
                status=PartStatus.UNKNOWN,
                severity=severity,
                reason=Reason(
                    code=f"hasar_{state.part.value}_bilgi_yok",
                    message=message,
                    severity=severity,
                    step=FilterStep.F5,
                    part=state.part,
                ),
                question=Question(
                    code=f"soru_{state.part.value}",
                    text=(rule.question if rule and rule.question else _default_question(state.part)),
                    priority=_question_priority(state.part, severity),
                ),
            )
        return None
    if state.severity is Severity.A and state.status in (PartStatus.ORIGINAL, PartStatus.UNKNOWN):
        return None
    rule = ctx.rules.parts.get(state.part)
    question = None
    rule_question = rule.question if rule is not None else None
    if state.severity in (Severity.F2, Severity.X) or (state.severity is Severity.F1 and rule_question):
        question = Question(
            code=f"soru_{state.part.value}",
            text=rule_question or _default_question(state.part),
            priority=_question_priority(state.part, state.severity),
        )
    return DamageFinding(
        part=state.part,
        status=state.status,
        severity=state.severity,
        reason=Reason(
            code=f"hasar_{state.part.value}_{state.status.value}",
            message=_reason_text(state),
            severity=state.severity,
            step=FilterStep.F5,
            part=state.part,
            source=state.source,
        ),
        question=question,
    )


def _pattern_finding(
    pattern: str,
    severity: Severity,
    message: str,
    *,
    part: Part | None = None,
    question: str | None = None,
    priority: int = 25,
) -> DamageFinding:
    q = None
    if question and severity is not Severity.R:
        q = Question(
            code=f"soru_{pattern}" + (f"_{part.value}" if part is not None else ""),
            text=question,
            priority=priority if severity.rank >= Severity.F2.rank else priority + 20,
        )
    return DamageFinding(
        part=part,
        severity=severity,
        reason=Reason(
            code=f"desen_{pattern}" + (f"_{part.value}" if part is not None else ""),
            message=message,
            severity=severity,
            step=FilterStep.F5,
            part=part,
        ),
        question=q,
        pattern=pattern,
    )


def _apply_rear_fender_rule(states: dict[Part, _PartState], ctx: _Ctx) -> None:
    """Rear fender replaced: ``patterns.rear_fender_replaced_c_pillar_clean`` when a report says the
    C pillar and the roof rail are untouched, else ``rear_fender_replaced_otherwise`` (both F1 since
    U25: a replaced rear fender alone is no reason to hide; welding/cutting into the surrounding
    structure is judged by the welded-part, pillar and kesme_ekleme rules)."""
    patterns = ctx.rules.patterns
    for side in _SIDES.values():
        fender = states.get(side["rear_fender"])
        if fender is None or fender.status is not PartStatus.REPLACED:
            continue
        pillar = states.get(side["c"])
        rail = states.get(side["roof_rail"])
        clean = pillar is not None and rail is not None and pillar.report_original and rail.report_original
        if clean:
            fender.severity = patterns.rear_fender_replaced_c_pillar_clean
            fender.notes.append("rapor: C direği ve tavan rayı orijinal")
        else:
            fender.severity = max_severity(fender.severity, patterns.rear_fender_replaced_otherwise)
            fender.notes.append("C direği ve tavan rayı raporla teyitli değil")


def _side_patterns(states: dict[Part, _PartState], ctx: _Ctx) -> list[DamageFinding]:
    patterns = ctx.rules.patterns
    findings: list[DamageFinding] = []

    def get(part: Part) -> _PartState:
        return states.get(part) or _PartState(part=part, material=ctx.material(part))

    def sill_work(state: _PartState) -> bool:
        """User decision U4: only a straightened/replaced/welded sill is sill *work*; outer paint
        (paint, local paint, putty, PDR, refit) is the sill's own F2 with a podye question."""
        return state.structural_work and state.status not in _COSMETIC

    for side_key, side in _SIDES.items():
        side_tr = SIDE_TR[side_key]
        front_fender, rear_fender = get(side["front_fender"]), get(side["rear_fender"])
        front_door, rear_door = get(side["front_door"]), get(side["rear_door"])
        structure = [
            side[k]
            for k in ("a", "b", "c", "d", "sill", "podye", "roof_rail")
            if (sill_work(get(side[k])) if k == "sill" else get(side[k]).structural_work)
        ]
        if front_fender.worked and rear_fender.worked and (front_door.worked or rear_door.worked):
            if structure:
                findings.append(
                    _pattern_finding(
                        "same_side_cluster_structure",
                        patterns.same_side_cluster_with_structure,
                        f"{side_tr} tarafta yan darbe izi (ön çamurluk + kapı + arka çamurluk) ve "
                        f"{', '.join(part_text(p) for p in structure)} işlemli",
                    )
                )
            else:
                findings.append(
                    _pattern_finding(
                        f"same_side_cluster_{side_key}",
                        patterns.same_side_cluster,
                        f"{side_tr} tarafta yan darbe izi: ön çamurluk + kapı + arka çamurluk işlemli",
                        question=(
                            f"{capitalize_tr(side_tr)} taraftaki direkler ve marşpiyel orijinal mi? "
                            "Yan darbe ekspertizde kontrol edildi mi?"
                        ),
                        priority=21,
                    )
                )
        replaced_doors = [d for d in (front_door, rear_door) if d.status in _REPLACED]
        sill = get(side["sill"])
        for door, adjacent in ((front_door, ("a", "b")), (rear_door, ("b", "c"))):
            if door.status not in _REPLACED:
                continue
            worked = [side[k] for k in adjacent if get(side[k]).structural_work]
            sill_painted_only = sill.structural_work and sill.status in _COSMETIC
            if sill_work(sill):
                worked.append(side["sill"])
            if worked:
                findings.append(
                    _pattern_finding(
                        "door_with_pillar_or_sill_work",
                        patterns.door_with_pillar_or_sill_work,
                        f"{part_text(door.part)} değişen + {', '.join(part_text(p) for p in worked)} işlemli",
                        part=door.part,
                    )
                )
            elif sill_painted_only:  # user decision U4: ask about the podye instead of rejecting
                findings.append(
                    _pattern_finding(
                        "door_replaced_sill_painted",
                        ctx.opts.door_sill_paint_severity,
                        f"{part_text(door.part)} değişen + {part_text(sill.part)} {STATUS_TR[sill.status]}: "
                        "podye onarımı teyit edilmeli",
                        part=sill.part,
                        question=(
                            f"{capitalize_tr(part_text(door.part))} değişmiş ve {part_text(sill.part)} boyalı: "
                            f"{part_text(side['podye'])} ve marşpiyelde kesme/kaynak/düzeltme var mı? "
                            "Ekspertiz raporunda podye orijinal mi?"
                        ),
                        priority=19,
                    )
                )
        b_pillar = get(side["b"])
        if replaced_doors and b_pillar.status is PartStatus.UNKNOWN:
            findings.append(
                _pattern_finding(
                    "door_replaced_b_pillar_unknown",
                    patterns.door_replaced_b_pillar_unknown,
                    f"{' ve '.join(part_text(d.part) for d in replaced_doors)} değişen; "
                    f"{part_text(b_pillar.part)} durumu bilinmiyor",
                    part=b_pillar.part,
                    question=(
                        f"{capitalize_tr(part_text(b_pillar.part))} orijinal mi? "
                        "Kapı değişiminde direkte işlem var mı?"
                    ),
                    priority=20,
                )
            )
        if front_fender.status in _REPLACED:
            podye = get(side["podye"])
            if podye.status is PartStatus.UNKNOWN:
                findings.append(
                    _pattern_finding(
                        "front_fender_replaced_podye_unknown",
                        patterns.front_fender_replaced_podye_unknown,
                        f"{part_text(front_fender.part)} değişen; {part_text(podye.part)} teyit edilmedi",
                        part=podye.part,
                        question=(
                            f"{capitalize_tr(part_text(podye.part))} (şase ucu) orijinal mi? "
                            "Çamurluk değişiminde podye işlemi var mı?"
                        ),
                        priority=20,
                    )
                )
    return findings


def _global_patterns(
    states: dict[Part, _PartState], facts: FactSheet, ctx: _Ctx
) -> tuple[list[DamageFinding], int, int]:
    patterns = ctx.rules.patterns
    findings: list[DamageFinding] = []

    def get(part: Part) -> _PartState:
        return states.get(part) or _PartState(part=part, material=ctx.material(part))

    paint_set = _PAINT if ctx.opts.count_local_paint else frozenset({PartStatus.PAINTED, PartStatus.PUTTY})
    painted = [p for p in BODY_PANELS if get(p).status in paint_set]
    replaced = [p for p in BODY_PANELS if get(p).status is PartStatus.REPLACED]
    # U19: up to ``paint_allowance`` painted bolt-on panels of a favourite are its normal state.
    excused = min(ctx.paint_allowance, sum(1 for p in painted if p in _BOLT_ON_PANELS))
    # U15 (2026-11-30, every model, favourites too): a body that is largely painted or replaced is
    # never shown ("arabanın değişmeyen boyanmayan yanı mı kalmış?"): painted + locally painted +
    # replaced body panels >= hide_worked_min, or replaced (doors included) >= hide_replaced_min.
    worked = [p for p in BODY_PANELS if get(p).status in _PAINT | _REPLACED | {PartStatus.STRAIGHTENED}]
    replaced_any = [p for p in BODY_PANELS if get(p).status in _REPLACED]
    hide_worked = len(worked) >= ctx.opts.hide_worked_min
    hide_replaced = len(replaced_any) >= ctx.opts.hide_replaced_min
    if hide_worked:
        findings.append(
            _pattern_finding(
                "body_mostly_worked",
                Severity.R,
                f"gövdede {len(worked)} boyalı/lokal boyalı/değişen parça: araç büyük ölçüde boyalı/değişen",
            )
        )
    if hide_replaced:
        findings.append(
            _pattern_finding("many_replaced", Severity.R, f"{len(replaced_any)} değişen gövde parçası")
        )
    if hide_worked:
        pass  # the R finding above replaces the '>= 5 painted' F2 question
    elif len(painted) >= patterns.painted_f2_min:
        findings.append(
            _pattern_finding(
                "painted_many",
                Severity.F2,
                f"{len(painted)} boyalı parça",
                question="Çok sayıda boyalı parça var: neden boyandı? Ekspertiz raporu var mı?",
                priority=30,
            )
        )
    elif len(painted) - excused >= patterns.painted_f1_min:
        findings.append(_pattern_finding("painted_some", Severity.F1, f"{len(painted)} boyalı parça"))
    if len(replaced) >= patterns.replaced_f2_min and not hide_replaced:
        findings.append(
            _pattern_finding(
                "replaced_many",
                Severity.F2,
                f"{len(replaced)} değişen parça",
                question="Birden çok değişen parça var: hangi kazada değişti, tramer kaydı ne kadar?",
                priority=30,
            )
        )

    front_bumper, front_panel = get(Part.FRONT_BUMPER), get(Part.FRONT_PANEL)
    headlights = (get(Part.HEADLIGHT_LEFT), get(Part.HEADLIGHT_RIGHT))
    if (
        front_bumper.status not in (PartStatus.ORIGINAL, PartStatus.UNKNOWN)
        and any(h.status not in (PartStatus.ORIGINAL, PartStatus.UNKNOWN) for h in headlights)
        and front_panel.status not in (PartStatus.ORIGINAL, PartStatus.UNKNOWN)
    ):
        findings.append(
            _pattern_finding(
                "front_impact_cluster",
                patterns.front_impact_cluster,
                "ön darbe izi: ön tampon + far + ön panel",
                question="Önden darbe almış: podye ve şasi uçları orijinal mi?",
                priority=24,
            )
        )

    if facts.full_repaint is True:
        if get(Part.HOOD).report_original:
            findings.append(
                _pattern_finding(
                    "full_repaint_hood_original",
                    patterns.full_repaint_hood_original,
                    "komple boyalı (rapor: kaput orijinal)",
                    question="Komple boya neden yapıldı? Kaputun orijinalliği ekspertizle teyit edilsin.",
                    priority=12,
                )
            )
        else:
            findings.append(
                _pattern_finding(
                    "full_repaint", patterns.full_repaint_otherwise, "komple boyalı (kaput dahil sayılır)"
                )
            )

    if facts.airbag_deployed is True:
        findings.append(_pattern_finding("airbag", Severity.R, "hava yastığı açılmış / değişmiş"))
    if facts.km_rollback is KmRollback.DOCUMENTED:
        findings.append(_pattern_finding("km_rollback_documented", Severity.R, "km düşürülmüş (belgeli)"))
    elif facts.km_rollback is KmRollback.INFERRED:
        findings.append(
            _pattern_finding(
                "km_rollback_inferred",
                Severity.F2,
                "km geçmişi tutarsız (sistem tespiti)",
                question="TÜVTÜRK muayene km geçmişi ilandaki km ile uyumlu mu?",
                priority=15,
            )
        )

    base = ctx.base
    film_low = ctx.rules.microns.film_uniform_range[0]
    if base.source in ("roof", "median") and not ctx.film and base.value >= film_low:
        findings.append(
            _pattern_finding(
                "uniform_elevation",
                Severity.F1,
                f"araç genelinde kalın boya ({base.value:.0f} µm): komple boya veya kaplama olabilir",
                question="Araçta komple boya ya da PPF/kaplama var mı?",
                priority=40,
            )
        )
    return findings, len(painted), len(replaced)


_SUMMARY_MAX_NAMES = 4


def _summary(findings: list[DamageFinding], painted: int, replaced: int, states: dict[Part, _PartState]) -> str:
    """One-line damage summary. 'boya/değişen yok (beyan)' only when all 13 diagram parts are
    declared original; otherwise the known parts are named and the rest is 'belirtilmemiş'
    (review B2: 'kaput, tavan orijinal' never reads as a clean car)."""
    ordered = sorted(
        findings,
        key=lambda f: (-f.severity.rank, _PART_ORDER.get(f.part, 99) if f.part is not None else 99),
    )
    count_patterns = ("painted_many", "painted_some", "replaced_many")
    items = list(dict.fromkeys(f.reason.message for f in ordered if f.pattern not in count_patterns))
    counts = []
    if painted:
        counts.append(f"{painted} boyalı")
    if replaced:
        counts.append(f"{replaced} değişen")
    if counts:
        items.append(", ".join(counts) + " parça")
    known = [
        p for p in sorted(DIAGRAM_PARTS, key=lambda part: _PART_ORDER[part])
        if (st := states.get(p)) is not None and st.present and st.status is not PartStatus.UNKNOWN
    ]
    unknown = [p for p in sorted(DIAGRAM_PARTS, key=lambda part: _PART_ORDER[part]) if p not in known]
    if not items:
        if not known:
            return "hasar bilgisi yok"
        if not unknown:
            return "boya/değişen yok (beyan)"
        originals = [p for p in known if states[p].status is PartStatus.ORIGINAL]
        if len(originals) <= _SUMMARY_MAX_NAMES:
            names = ", ".join(part_text(p) for p in originals)
            return f"{names} orijinal (beyan); diğer parçalar belirtilmemiş"
        missing = ", ".join(part_text(p) for p in unknown[:_SUMMARY_MAX_NAMES])
        more = "…" if len(unknown) > _SUMMARY_MAX_NAMES else ""
        return f"{len(originals)} parça orijinal (beyan); belirtilmemiş: {missing}{more}"
    text = "; ".join(items[:6])
    reported_unknown = {f.part for f in findings if f.status is PartStatus.UNKNOWN}
    rest_unknown = any(p not in reported_unknown for p in unknown)
    originals = [p for p in known if states[p].status is PartStatus.ORIGINAL]
    if originals and rest_unknown:
        # Partial knowledge: name the declared-original parts too, so 'kaput tavan orijinal, sol ön
        # kapı boyalı' never reads as if hood/roof were unknown.
        if len(originals) <= _SUMMARY_MAX_NAMES:
            text += "; " + ", ".join(part_text(p) for p in originals) + " orijinal (beyan)"
        else:
            text += f"; {len(originals)} parça orijinal (beyan)"
    if rest_unknown:
        text += "; diğer parçalar belirtilmemiş"
    return text


# --------------------------------------------------------------------------- entry point


def assess_damage(
    facts: FactSheet,
    *,
    make: str | None,
    model: str | None,
    generation: str | None,
    model_year: int | None,
    rules: RulesFile,
    materials: PanelMaterialFile,
    paint_allowance: int = 0,
) -> DamageAssessment:
    """Evaluate every part and pattern; returns findings, worst severity and gate status.

    ``paint_allowance`` (U19 favourite): painted bolt-on panels up to that count do not make the
    '3-4 boyalı parça' F1 pattern."""
    opts = rules_extensions(rules).damage
    ctx = _Ctx(
        rules=rules,
        materials=materials,
        opts=opts,
        base=MicronBaseline(value=0.0, source="default"),
        film=facts.film_ppf is True,
        make=make,
        model=model,
        generation=generation,
        model_year=model_year,
        damage=dict(facts.damage),
        paint_allowance=max(0, paint_allowance),
    )
    base = baseline(facts.damage, make, rules.microns, material_of=ctx.material)
    ctx.base = base
    ctx.front_fender_readings = [
        dp.microns
        for part in (Part.FRONT_LEFT_FENDER, Part.FRONT_RIGHT_FENDER)
        if (dp := facts.damage.get(part)) is not None and dp.microns and dp.confidence >= opts.low_confidence
    ]

    provenance_parts = {p for key in facts.provenance if (p := parse_damage_field(key)) is not None}
    wanted = set(facts.damage) | provenance_parts | set(rules.gate.must_be_original_or_pdr)
    states = {part: _part_state(part, facts, ctx) for part in Part if part in wanted}
    _apply_rear_fender_rule(states, ctx)

    findings: list[DamageFinding] = []
    for state in states.values():
        finding = _part_finding(state, ctx)
        if finding is not None:
            findings.append(finding)
    findings.extend(_side_patterns(states, ctx))
    global_findings, painted_count, replaced_count = _global_patterns(states, facts, ctx)
    findings.extend(global_findings)

    def status_of(part: Part) -> PartStatus:
        state = states.get(part)
        return state.status if state is not None else PartStatus.UNKNOWN

    must = list(rules.gate.must_be_original_or_pdr)
    gate_unknown = [p for p in must if status_of(p) is PartStatus.UNKNOWN]
    gate_unknown += [
        p
        for p in rules.gate.unknown_to_ara
        if p not in must and p in states and states[p].present and states[p].status is PartStatus.UNKNOWN
    ]
    must_ok = all(
        p in states
        and states[p].status in (PartStatus.ORIGINAL, PartStatus.PDR)
        and states[p].severity.rank <= Severity.F1.rank
        for p in must
    )
    has_r = any(f.severity is Severity.R for f in findings)
    has_x = any(f.severity is Severity.X for f in findings)
    f2 = [f for f in findings if f.severity is Severity.F2]
    gate_f2 = sorted({f.part for f in f2 if f.part is not None}, key=lambda p: _PART_ORDER[p])

    notes: list[str] = []
    if ctx.film:
        notes.append("PPF/kaplama beyan edilmiş: mikron değerleri yüksek okunabilir")
    teyit: list[str] = []
    structural_reported = any(
        st.present and st.source in opts.report_sources for p, st in states.items() if p in STRUCTURAL_PARTS
    )
    if not structural_reported:
        teyit.append("şasi, podye ve direkler bağımsız ekspertizle teyit edilecek")

    return DamageAssessment(
        findings=findings,
        worst=max_severity(*(f.severity for f in findings)),
        has_r=has_r,
        only_x=has_x and not has_r,
        gate_ok=not has_r and not has_x and not f2 and must_ok,
        gate_unknown=sorted(set(gate_unknown), key=lambda p: _PART_ORDER[p]),
        gate_f2=gate_f2,
        painted_count=painted_count,
        replaced_count=replaced_count,
        summary_tr=_summary(findings, painted_count, replaced_count, states),
        baseline=base,
        statuses={p: st.status for p, st in states.items() if st.present},
        notes=notes,
        teyit=teyit,
        conflicts={p: list(st.conflict) for p, st in states.items() if st.conflict},
    )
