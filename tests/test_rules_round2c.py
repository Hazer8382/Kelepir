"""Round 2c regressions (2026-11-30) for rules: K12 report evidence, the reserved/sold badge, K3
(price refutes the generation), D2 revised row 9, the body-panel safety net (029+, K5 count
phrases), U4 sill work, report damage notes (Konya Taliant), K7 micron baseline, the KDV note and
user-facing wording (no internal ids, brand groups)."""

from __future__ import annotations

import pytest
import yaml
from helpers_rules import (
    cash_price,
    clean_facts,
    context,
    corolla_match,
    diagram,
    dp,
    kw,
    make_listing,
    provenance,
    real_materials,
    real_rules,
    real_settings,
    report_fact,
    with_parts,
)

from kelepir.config.schemas import ModelsFile
from kelepir.core.enums import (
    DIAGRAM_PARTS,
    Category,
    Confidence,
    FactSource,
    FilterStep,
    KeywordGroup,
    PanelMaterial,
    Part,
    PartStatus,
    PriceStatus,
    SellerType,
    Severity,
    Tier,
)
from kelepir.core.models import DamagePart, Fact, FactSheet, FilterResult, ModelMatch, Question, Reason
from kelepir.rules._config import GateOptions, rules_extensions
from kelepir.rules.damage import assess_damage, damage_note
from kelepir.rules.decision import (
    DecisionInputs,
    decide,
    evaluate,
    generation_price_issue,
    low_confidence_threshold,
    panel_net_covered,
    phrase_count,
    report_evidence,
)
from kelepir.rules.microns import baseline

SETTINGS = real_settings()
RULES = real_rules()
MATERIALS = real_materials()
EXT = rules_extensions(RULES)


def _eval(ctx, catalog: ModelsFile | None = None):
    # The decision list's own verdict; since U24 the shown category is the AI's (test_rules_u24_u25.py).
    return evaluate(ctx, settings=SETTINGS, rules=RULES, materials=MATERIALS, catalog=catalog, rules_only=True)


def _codes(items) -> set[str]:
    return {i.code for i in items}


def _no_report(**kwargs) -> FactSheet:
    return clean_facts(ekspertiz=None, **kwargs)


# =========================================================================== K12 report evidence


def test_clean_listing_without_report_is_alinir_with_the_report_as_first_action() -> None:
    """U18 (partly supersedes K12): hood/roof known clean from the listing -> ✅, first action the report."""
    ev = _eval(context(facts=_no_report()))
    assert ev.category is Category.ALINIR and ev.rule_row == 6
    assert "ekspertiz_yok" not in _codes(ev.reasons) and ev.scores.extra["first_action"] == "📄 Ekspertiz raporu iste"
    question = next(q for q in ev.questions if q.code == "soru_ekspertiz")
    assert "Ekspertiz raporunu gönderir misiniz" in question.text
    assert ev.scores.extra["report_evidence"] is None


def test_report_evidence_sources() -> None:
    gate = GateOptions()
    listing = make_listing()
    assert report_evidence(listing, _no_report(), gate) is None
    assert report_evidence(make_listing(extra={"has_report": True}), _no_report(), gate) == "belge"
    sheet = _no_report(provenance=provenance(report_fact()))
    assert report_evidence(listing, sheet, gate) == "belge"
    report_part = Fact.damage(Part.TRUNK_LID, PartStatus.ORIGINAL, source=FactSource.REPORT, evidence="rapor")
    assert report_evidence(listing, _no_report(provenance=provenance(report_part)), gate) == "belge"
    # a seller's or user's word is not a document
    said = Fact(field="ekspertiz", value={"present": True}, source=FactSource.SELLER_PHONE, evidence="telefon")
    assert report_evidence(listing, _no_report(provenance=provenance(said)), gate) is None


def test_corporate_structured_inspection_with_pillars_is_evidence() -> None:
    gate = GateOptions()
    pillars = [Part.A_PILLAR_LEFT, Part.A_PILLAR_RIGHT, Part.B_PILLAR_LEFT, Part.B_PILLAR_RIGHT]
    corporate = diagram(source=FactSource.CORPORATE_JSON)
    thirteen = _no_report(damage=corporate)
    assert report_evidence(make_listing(), thirteen, gate) is None  # no pillars: no evidence
    with_pillars = _no_report(damage=with_parts(corporate, *(dp(p, source=FactSource.CORPORATE_JSON) for p in pillars)))
    assert report_evidence(make_listing(), with_pillars, gate) == "kurumsal"
    ev = _eval(context(facts=with_pillars))
    assert ev.category is Category.ALINIR and "teyit_ekspertiz" in _codes(ev.reasons)


def test_k12_can_be_switched_off() -> None:
    rules = RULES.model_copy(update={"extensions": {**RULES.extensions, "gate": {"require_report": False}}})
    ev = evaluate(context(facts=_no_report()), settings=SETTINGS, rules=rules, materials=MATERIALS, rules_only=True)
    assert ev.category is Category.ALINIR and "teyit_ekspertiz" in _codes(ev.reasons)


def test_row_level_listing_is_not_asked_for_a_report() -> None:
    ev = _eval(context(facts=FactSheet(), row_level=True))
    assert "ekspertiz_yok" not in _codes(ev.reasons)


# =========================================================================== reserved / sold badge


@pytest.mark.parametrize("flag", ["reserved", "sold"])
def test_reserved_or_sold_badge_blocks_alinir_and_asks_first(flag: str) -> None:
    listing = make_listing(seller_type=SellerType.CORPORATE_FIXED, extra={flag: True})
    ev = _eval(context(listing=listing))
    assert ev.category is Category.ARA and ev.rule_row == 7
    assert "rezerve" in _codes(ev.reasons)
    assert ev.questions[0].code == "soru_rezerve" and ev.questions[0].text.startswith("Araç hâlâ satışta mı?")


def test_cleared_badge_gives_alinir_again() -> None:
    listing = make_listing(extra={"reserved": False, "sold": False})
    assert _eval(context(listing=listing)).category is Category.ALINIR


def test_pipeline_copy_of_the_badge_is_replaced_not_repeated() -> None:
    pipeline_flag = Reason(code="rezerve", message="İlan 'Rezerve Edildi' olarak işaretli", severity=Severity.F2,
                           step=FilterStep.F5)
    pipeline_q = Question(code="soru_rezerve", text="opsiyon düştü mü?", priority=1)
    ev = _eval(context(listing=make_listing(extra={"reserved": True}), flags=[pipeline_flag],
                       questions=[pipeline_q]))
    assert [r.code for r in ev.reasons].count("rezerve") == 1
    assert [q.code for q in ev.questions].count("soru_rezerve") == 1
    assert ev.questions[0].text.startswith("Araç hâlâ satışta mı?")


# =========================================================================== K3 generation vs price

CLIO_YAML = """
defaults: {unlisted_tier: P4}
families:
  - key: clio5
    tier: P1
    make: Renault
    model: Clio
    generation: Clio V
    years: {min: 2020, max: 2024}
    variants: [{key: tce10, engine: "1.0 TCe", gearbox_options: [{gearbox: cvt}]}]
  - key: clio6
    tier: P4
    make: Renault
    model: Clio
    generation: Clio VI
    years: {min: 2025, max: 2026}
    variants: [{key: tce12, engine: "1.2 TCe", gearbox_options: [{gearbox: dct_dry}]}]
x:
  models:
    - {id: clio4_edc, reason: "Clio 4 kuru EDC", makes: [Renault], models: [Clio], years: {min: 2013, max: 2019}}
"""
CLIO = ModelsFile.model_validate(yaml.safe_load(CLIO_YAML))


def _clio(year: int) -> tuple:
    listing = make_listing(make="Renault", model="Clio", model_year=year, title=f"Renault Clio {year}",
                           engine_text="1.2 TCe", fuel="Benzin", family_key="clio6")
    match = ModelMatch(family_key="clio6", variant_key="tce12", tier=Tier.P4, make="Renault", model="Clio",
                       generation="Clio VI")
    return listing, match


def test_price_far_under_market_with_a_neighbour_generation_asks_for_the_generation() -> None:
    listing, match = _clio(2025)
    issue = generation_price_issue(listing, match, -0.21, CLIO, EXT.generation)
    assert issue is not None
    reason, question = issue
    assert reason.severity is Severity.F2 and "Clio V" in reason.message and "Clio VI" in reason.message
    assert question.code == "soru_nesil_fiyat" and "Model yılı" in question.text
    assert generation_price_issue(listing, match, -0.15, CLIO, EXT.generation) is None  # not cheap enough
    lone = make_listing(make="Renault", model="Clio", model_year=2026)
    assert generation_price_issue(lone, match, -0.30, CLIO, EXT.generation) is None  # no neighbour within 1 year


def test_x_entry_of_the_same_model_within_a_year_counts() -> None:
    listing = make_listing(make="Renault", model="Clio", model_year=2020)
    match = ModelMatch(family_key="clio5", variant_key="tce10", tier=Tier.P1, make="Renault", model="Clio",
                       generation="Clio V")
    reason, _q = generation_price_issue(listing, match, -0.25, CLIO, EXT.generation)
    assert "kapsam dışı" in reason.message


def test_manual_only_engine_group_is_not_a_generation_alternative() -> None:
    """models.yaml 'egea_manual_engines'-like families (manual only) never trigger K3."""
    data = yaml.safe_load(CLIO_YAML)
    data["families"].append({
        "key": "clio_manual", "tier": "P4", "make": "Renault", "model": "Clio",
        "generation": "Clio (manuel motorlar)", "years": {"min": 2013, "max": 2026},
        "variants": [{"key": "sce", "engine": "1.0 SCe", "gearbox_options": [{"gearbox": "manual"}]}],
    })
    catalog = ModelsFile.model_validate(data)
    listing = make_listing(make="Renault", model="Clio", model_year=2026)
    match = ModelMatch(family_key="clio6", variant_key="tce12", tier=Tier.P4, make="Renault", model="Clio",
                       generation="Clio VI")
    assert generation_price_issue(listing, match, -0.30, catalog, EXT.generation) is None


def test_k3_blocks_alinir_in_evaluate() -> None:
    listing, match = _clio(2025)
    listing = listing.model_copy(update={"price": cash_price(1_040_000)})
    ev = _eval(context(listing=listing, match=match, p50=1_350_000, tier=Tier.P4), catalog=CLIO)
    assert ev.category is Category.ARA and "nesil_fiyat_teyit" in _codes(ev.reasons)
    assert "soru_nesil_fiyat" in _codes(ev.questions)


# =========================================================================== D2 revised row 9


def test_row9_threshold_spec_for_p1_p2_and_stricter_for_p3_p4() -> None:
    base = {"distance_pp": 2.0}
    p1 = DecisionInputs(tier=Tier.P1, **base)
    p4 = DecisionInputs(tier=Tier.P4, **base)
    assert low_confidence_threshold(p1, SETTINGS) == pytest.approx(-0.05)  # ✅ edge -3 % + capped distance
    assert low_confidence_threshold(p4, SETTINGS) == pytest.approx(-0.17)  # P4: 12 points stricter
    common = {"detail_known": True, "price_confidence": Confidence.LOW, "p_final_le_budget": 0.9, "r": -0.15,
              "distance_km": 250.0}
    assert decide(DecisionInputs(**common, **{**base, "tier": Tier.P1}), SETTINGS).row == 9
    assert decide(DecisionInputs(**common, **{**base, "tier": Tier.P4}), SETTINGS).row == 8  # 📞 'teklif ver' band


# =========================================================================== body-panel safety net


def _door_hit() -> object:
    return kw(KeywordGroup.STRUCTURAL, "panel_degisen_belirsiz", "KAPI DEĞİŞEN", severity=Severity.F2)


def test_named_door_closes_the_vague_door_phrase() -> None:
    """Golden 029+: the diagram names the replaced door -> no ambiguous-panel F2."""
    hit = _door_hit()
    named = FactSheet(damage={Part.FRONT_LEFT_DOOR: dp(Part.FRONT_LEFT_DOOR, PartStatus.REPLACED)})
    assert panel_net_covered(hit, named, [hit])
    conflict = FactSheet(damage=diagram())  # every door original but the title says 'kapı değişen'
    assert not panel_net_covered(hit, conflict, [hit])


def test_a_report_covers_the_vague_phrase() -> None:
    hit = _door_hit()
    report = Fact.damage(Part.TRUNK_LID, PartStatus.ORIGINAL, source=FactSource.REPORT, evidence="rapor")
    assert panel_net_covered(hit, FactSheet(provenance=provenance(report)), [hit])


def test_count_phrase_needs_that_many_known_painted_panels() -> None:
    hit = kw(KeywordGroup.STRUCTURAL, "parca_boyali_sayi", "2 parça lokal", severity=Severity.F2)
    assert phrase_count("2 parça lokal") == 2 and phrase_count("altı parça boyalı") == 6
    assert not panel_net_covered(hit, FactSheet(damage=diagram()), [hit])
    painted = FactSheet(damage=diagram(front_left_door=PartStatus.LOCAL_PAINTED, trunk_lid=PartStatus.PAINTED))
    assert panel_net_covered(hit, painted, [hit])
    hood_roof = kw(KeywordGroup.SELLER_CLAIM, "kaput_tavan_orijinal", "kaput ve tavan orijinal")
    assert panel_net_covered(hit, FactSheet(damage=diagram()), [hit, hood_roof])  # K5 exemption


def test_k5_count_phrase_blocks_alinir_until_covered() -> None:
    hit = kw(KeywordGroup.STRUCTURAL, "parca_boyali_sayi", "2 parça lokal", severity=Severity.F2,
             question="Hangi parçalar boyalı? Kaput ve tavan dahil mi?")
    ev = _eval(context(keyword_hits=[hit]))
    assert ev.category is Category.ARA and "kw_parca_boyali_sayi" in _codes(ev.reasons)
    message = next(r.message for r in ev.reasons if r.code == "kw_parca_boyali_sayi")
    assert "boyalı parça var" in message and "structural" not in message
    hood_roof = kw(KeywordGroup.SELLER_CLAIM, "kaput_tavan_orijinal", "kaput ve tavan orijinal")
    assert _eval(context(keyword_hits=[hit, hood_roof])).category is Category.ALINIR


def test_r_level_keyword_topic_is_firm_and_turkish() -> None:
    hit = kw(KeywordGroup.STRUCTURAL, "tavan_rayi_islemli", "tavan rayında kaynak", severity=Severity.R)
    ev = _eval(context(keyword_hits=[hit]))
    reason = next(r for r in ev.reasons if r.code == "kw_tavan_rayi_islemli")
    assert ev.category is Category.ALINMAZ and reason.severity is Severity.R
    assert reason.message.startswith("tavan rayında işlem")
    plain = kw(KeywordGroup.STRUCTURAL, "sasi_islemli", "şasi kaynaklı", severity=Severity.R)
    message = next(r.message for r in _eval(context(keyword_hits=[plain])).reasons if r.code == "kw_sasi_islemli")
    assert "şüphesi" not in message and "yapısal işlem" in message


def _keyword_rules() -> list[tuple[str, str, Severity | None]]:
    from kelepir.config.loader import load_keywords

    cfg = load_keywords()
    return [(group, rule.id, rule.severity) for group, rules in cfg.groups.items() for rule in rules]


@pytest.mark.parametrize(("group", "rule_id", "severity"), _keyword_rules())
def test_no_internal_id_reaches_the_user(group: str, rule_id: str, severity: Severity | None) -> None:
    """Triage: 'body_panel (ilan metni: ...)' - neither group ids nor rule ids are user text."""
    hit = kw(group, rule_id, "örnek ifade", severity=severity or Severity.F2)
    ev = _eval(context(keyword_hits=[hit]))
    texts = [r.message for r in ev.reasons] + [q.text for q in ev.questions]
    for text in texts:
        assert "body_panel" not in text
        for internal in (group, rule_id):
            if "_" in internal:
                assert internal not in text, text


def test_every_scam_signal_code_has_a_turkish_text() -> None:
    from kelepir.config.loader import load_keywords
    from kelepir.rules.scam import KEYWORD_SIGNALS, SIGNAL_TR

    cfg = load_keywords()
    for group in (KeywordGroup.SCAM_DECISIVE, KeywordGroup.SCAM_SOFT):
        for rule in cfg.groups[group.value]:
            assert rule.id in KEYWORD_SIGNALS, rule.id
            if rule.fact is not None:
                assert rule.fact.value in SIGNAL_TR, rule.fact.value
    for code in (*RULES.scam.decisive_signals, *RULES.scam.soft_signals):
        assert code in SIGNAL_TR, code


# =========================================================================== U4 and damage notes


def _side(*parts: DamagePart, report: bool = True) -> FactSheet:
    facts = [Fact.damage(p.part, p.status, source=p.source or FactSource.REPORT, evidence="rapor") for p in parts]
    damage = with_parts(diagram(), *parts)
    return FactSheet(damage=damage, heavy_damage=False, provenance=provenance(*facts),
                     ekspertiz=None if not report else clean_facts().ekspertiz)


def _assess(facts: FactSheet):
    return assess_damage(facts, make="Toyota", model="Corolla", generation=None, model_year=2020, rules=RULES,
                         materials=MATERIALS)


def test_u4_sill_paint_next_to_a_replaced_door_asks_about_the_podye() -> None:
    facts = _side(dp(Part.REAR_RIGHT_DOOR, PartStatus.REPLACED, source=FactSource.REPORT),
                  dp(Part.SILL_RIGHT, PartStatus.PAINTED, source=FactSource.REPORT),
                  dp(Part.B_PILLAR_RIGHT, source=FactSource.REPORT), dp(Part.C_PILLAR_RIGHT, source=FactSource.REPORT))
    damage = _assess(facts)
    assert not damage.has_r
    finding = next(f for f in damage.findings if f.pattern == "door_replaced_sill_painted")
    assert finding.severity is Severity.F2 and "podye" in finding.question.text


@pytest.mark.parametrize("status", [PartStatus.STRAIGHTENED, PartStatus.REPLACED, PartStatus.WELDED])
def test_u4_sill_work_next_to_a_replaced_door_is_r(status: PartStatus) -> None:
    facts = _side(dp(Part.REAR_RIGHT_DOOR, PartStatus.REPLACED, source=FactSource.REPORT),
                  dp(Part.SILL_RIGHT, status, source=FactSource.REPORT))
    damage = _assess(facts)
    assert any(f.pattern == "door_with_pillar_or_sill_work" and f.severity is Severity.R for f in damage.findings)


def test_side_cluster_with_only_sill_paint_is_not_r() -> None:
    """U4 consistency: a painted sill is not 'sill work' in the same-side cluster either."""
    facts = _side(dp(Part.FRONT_LEFT_FENDER, PartStatus.PAINTED, source=FactSource.REPORT),
                  dp(Part.FRONT_LEFT_DOOR, PartStatus.PAINTED, source=FactSource.REPORT),
                  dp(Part.REAR_LEFT_FENDER, PartStatus.LOCAL_PAINTED, source=FactSource.REPORT),
                  dp(Part.SILL_LEFT, PartStatus.PAINTED, source=FactSource.REPORT))
    damage = _assess(facts)
    assert not damage.has_r
    assert any(f.pattern == "same_side_cluster_left" for f in damage.findings)
    welded = _side(dp(Part.FRONT_LEFT_FENDER, PartStatus.PAINTED, source=FactSource.REPORT),
                   dp(Part.FRONT_LEFT_DOOR, PartStatus.PAINTED, source=FactSource.REPORT),
                   dp(Part.REAR_LEFT_FENDER, PartStatus.LOCAL_PAINTED, source=FactSource.REPORT),
                   dp(Part.SILL_LEFT, PartStatus.WELDED, source=FactSource.REPORT))
    assert any(f.pattern == "same_side_cluster_structure" for f in _assess(welded).findings)


def test_damage_note_parsing() -> None:
    assert damage_note("golden; not: ARKA HAVUZ SACI – ORİJİNAL – HAVUZ İÇİNDE HASAR MEVCUTTUR").startswith("ARKA HAVUZ")
    assert damage_note("Havuzda çatlak var") == "Havuzda çatlak var"
    assert damage_note("hasarsız") is None
    assert damage_note("Hasar yok, orijinal") is None
    assert damage_note("Kaput > Taş izi") is None
    assert damage_note(None) is None


def test_report_note_next_to_original_trunk_floor_asks_never_alinir() -> None:
    """Eval REPORT.md, Konya Taliant: 'ORİJİNAL - HAVUZ İÇİNDE HASAR MEVCUTTUR' must never be ✅."""
    note = Fact.damage(Part.TRUNK_FLOOR, PartStatus.ORIGINAL, source=FactSource.REPORT,
                       evidence="rapor s.3; not: ARKA HAVUZ SACI - ORİJİNAL - HAVUZ İÇİNDE HASAR MEVCUTTUR",
                       confidence=0.8)
    facts = clean_facts(damage=with_parts(diagram(), dp(Part.TRUNK_FLOOR, source=FactSource.REPORT, confidence=0.8)),
                        provenance=provenance(note, report_fact()))
    ev = _eval(context(facts=facts))
    assert ev.category is Category.ARA
    reason = next(r for r in ev.reasons if r.part is Part.TRUNK_FLOOR)
    assert reason.severity is Severity.F2 and "hasar notu" in reason.message
    assert "soru_trunk_floor" in _codes(ev.questions)


def test_unknown_with_a_damage_note_beats_another_sources_original() -> None:
    ai_unknown = Fact.damage(Part.TRUNK_FLOOR, PartStatus.UNKNOWN, source=FactSource.REPORT,
                             evidence="havuz içinde hasar mevcut (rapor s.3)", confidence=0.7)
    report_original = Fact.damage(Part.TRUNK_FLOOR, PartStatus.ORIGINAL, source=FactSource.REPORT,
                                  evidence="rapor s.3", confidence=0.8)
    facts = clean_facts(damage=with_parts(diagram(), dp(Part.TRUNK_FLOOR, source=FactSource.REPORT, confidence=0.8)),
                        provenance=provenance(report_original, ai_unknown))
    damage = _assess(facts)
    assert damage.statuses[Part.TRUNK_FLOOR] is PartStatus.UNKNOWN
    assert any(f.part is Part.TRUNK_FLOOR and f.severity is Severity.F2 for f in damage.findings)


def test_negated_note_keeps_the_part_original() -> None:
    clean = Fact.damage(Part.TRUNK_FLOOR, PartStatus.ORIGINAL, source=FactSource.REPORT,
                        evidence="havuz: hasar yok, orijinal")
    facts = clean_facts(damage=with_parts(diagram(), dp(Part.TRUNK_FLOOR, source=FactSource.REPORT)),
                        provenance=provenance(clean, report_fact()))
    assert _eval(context(facts=facts)).category is Category.ALINIR


def test_unknown_to_ara_lists_the_structural_parts_of_the_eval() -> None:
    for part in (Part.TRUNK_FLOOR, Part.FLOOR, Part.FRONT_BULKHEAD, Part.CHASSIS_FRONT_LEFT, Part.CHASSIS_REAR_RIGHT):
        assert part in RULES.gate.unknown_to_ara
    unknown = Fact.damage(Part.FLOOR, PartStatus.UNKNOWN, source=FactSource.REPORT, evidence="kontrol edilemedi")
    facts = clean_facts(damage=with_parts(diagram(), dp(Part.FLOOR, PartStatus.UNKNOWN, source=FactSource.REPORT)),
                        provenance=provenance(unknown, report_fact()))
    damage = _assess(facts)
    assert Part.FLOOR in damage.gate_unknown and not damage.gate_ok


# =========================================================================== K7 micron baseline


def test_baseline_ignores_aluminium_and_putty_range_originals() -> None:
    """Golden 087: 950 µm aluminium hood/trunk and a 430 µm 'original' must not set the base."""
    damage = {
        Part.HOOD: dp(Part.HOOD, microns=950),
        Part.TRUNK_LID: dp(Part.TRUNK_LID, microns=950),
        Part.REAR_LEFT_FENDER: dp(Part.REAR_LEFT_FENDER, microns=430),
        Part.REAR_RIGHT_FENDER: dp(Part.REAR_RIGHT_FENDER, microns=96),
    }

    def material(part: Part) -> PanelMaterial:
        return PanelMaterial.ALUMINIUM if part in (Part.HOOD, Part.TRUNK_LID) else PanelMaterial.STEEL

    base = baseline(damage, "Toyota", RULES.microns, material_of=material)
    assert base.source == "brand_prior" and base.value == pytest.approx(95.0)
    two_steel = {**damage, Part.FRONT_LEFT_DOOR: dp(Part.FRONT_LEFT_DOOR, microns=100)}
    assert baseline(two_steel, "Toyota", RULES.microns, material_of=material).model_dump() == {
        "value": 98.0, "source": "median"}
    thick_roof = {Part.ROOF: dp(Part.ROOF, microns=300)}
    assert baseline(thick_roof, "Toyota", RULES.microns).source == "brand_prior"  # >= local_max never sets it


def test_prius_putty_rear_fender_and_no_thick_paint_pattern() -> None:
    parts = [dp(Part.HOOD, microns=950, source=FactSource.REPORT), dp(Part.TRUNK_LID, microns=950, source=FactSource.REPORT),
             dp(Part.REAR_LEFT_FENDER, microns=430, source=FactSource.REPORT),
             dp(Part.REAR_RIGHT_FENDER, microns=96, source=FactSource.REPORT)]
    facts = FactSheet(damage=with_parts(diagram(), *parts), heavy_damage=False)
    damage = assess_damage(facts, make="Toyota", model="Prius", generation=None, model_year=2015, rules=RULES,
                           materials=MATERIALS)
    assert damage.statuses[Part.REAR_LEFT_FENDER] is PartStatus.PUTTY
    assert not any(f.pattern == "uniform_elevation" for f in damage.findings)
    assert damage.statuses[Part.HOOD] is PartStatus.ORIGINAL


# =========================================================================== wording


def test_kdv_note_is_shown_once() -> None:
    listing = make_listing(price=cash_price(None, PriceStatus.KDV_HARIC, amount=900_000))
    kdv_filter = Reason(code="f2_kdv_haric", message="KDV hariç fiyat: nakit karşılığı 1.080.000 TL",
                        severity=Severity.F1, step=FilterStep.F2)
    kdv_normalize = Reason(code="price_kdv_haric", message="Fiyat KDV hariç; nakit karşılığı %20 eklenerek hesaplandı",
                           step=FilterStep.F2)
    ev = _eval(context(listing=listing, filter_result=FilterResult.ok(tier=Tier.P1, flags=[kdv_filter]),
                       flags=[kdv_normalize]))
    kdv = [r for r in ev.reasons if "KDV" in r.message]
    assert len(kdv) == 1 and kdv[0].code == "f2_kdv_haric"


def test_diagram_parts_constant_unchanged() -> None:
    assert Part.TRUNK_FLOOR not in DIAGRAM_PARTS  # count phrases count the 13 diagram parts only


def test_corolla_match_helper_still_clean() -> None:
    ev = _eval(context(match=corolla_match()))
    assert ev.category is Category.ALINIR
