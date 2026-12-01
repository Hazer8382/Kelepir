"""Regression tests for the 2026-11-29 rules/spec review (end to end with the real config).

B2 (free-text panels -> damage table; summary never says 'boya/değişen yok' for a partial
diagram; unsided safety net), M2 (weak LPG cue -> ARA), M5 (no 'is it electric?' question for a
TCe), M7 (binding AI reasons first), minor 1 (wording), minor 4 (AI delivery / scam label),
D4 (flood/fire = F5 R).
"""

from __future__ import annotations

from datetime import datetime

import pytest

from helpers_rules import (
    clean_facts,
    context,
    diagram,
    dp,
    kw,
    make_listing,
    real_materials,
    real_rules,
    real_settings,
    report_fact,
)
from kelepir.ai.facts import facts_from_note, merge_facts
from kelepir.config.loader import load_cities, load_keywords, load_models
from kelepir.core.enums import (
    Category,
    Channel,
    Confidence,
    Delivery,
    FactSource,
    FilterStep,
    KeywordGroup,
    Part,
    PartStatus,
    Severity,
    Stage,
)
from kelepir.core.models import EvaluationContext, Evaluation, Fact, FactSheet, FairValue, Reason
from kelepir.core.timeutil import tr_tz
from kelepir.normalize.keywords import compile_keywords
from kelepir.normalize.listing import normalize_listing, raw_from_text
from kelepir.rules.damage import assess_damage
from kelepir.rules.decision import decide, evaluate, final_with_ai, panel_net_candidates
from kelepir.rules.filters import resolve_fuel, run_filters
from kelepir.valuation.distance import distance_km
from kelepir.valuation.negotiation import estimate_negotiation

SETTINGS = real_settings()
RULES = real_rules()
MATERIALS = real_materials()
MODELS = load_models()
CITIES = load_cities()
ENGINE = compile_keywords(load_keywords())
AS_OF = datetime(2026, 12, 3, 10, 0, tzinfo=tr_tz())

MEGANE = """SAHİBİNDEN 2021 RENAULT MEGANE 1.3 TCE EDC TOUCH
1.010.000 TL
Konya / Selçuklu
Marka\tRenault
Seri\tMegane
Model\t1.3 TCe Touch
Yıl\t2021
{fuel}Vites\tOtomatik
KM\t80.000
Kasa Tipi\tSedan
Ağır Hasar Kayıtlı\tHayır
Kimden\tSahibinden
Açıklama
{desc}
"""


def _run(desc: str, *, fuel: bool = True, extra: list[Fact] | None = None, ai: Category | None = None,
         ai_reasons: list[Reason] | None = None, p50: int = 1_200_000, report: bool = True) -> Evaluation:
    """``report`` adds an ekspertiz document fact (decision K12: ALINIR needs report evidence)."""
    text = MEGANE.format(desc=desc, fuel="Yakıt Tipi\tBenzin\n" if fuel else "")
    norm = normalize_listing(raw_from_text(text, channel=Channel.CLI), catalog=MODELS, engine=ENGINE,
                             settings=SETTINGS, current_year=2026)
    listing = norm.listing.model_copy(update={"id": 7})
    sheet = merge_facts([*norm.facts, *(extra or []), *([report_fact()] if report else [])])
    fr = run_filters(listing, sheet, norm.model_match, norm.keyword_hits, settings=SETTINGS, rules=RULES,
                     catalog=MODELS, current_year=2026)
    assert fr.passed, fr.reasons
    fv = FairValue(p25=int(p50 * 0.95), p50=p50, p75=int(p50 * 1.05), n=14, confidence=Confidence.MEDIUM,
                   method="test")
    neg = estimate_negotiation(listing, fv, sheet, keyword_hits=norm.keyword_hits, history=[], settings=SETTINGS,
                               as_of=AS_OF)
    ctx = EvaluationContext(listing=listing, facts=sheet, keyword_hits=norm.keyword_hits,
                            model_match=norm.model_match, filter_result=fr, fair_value=fv, negotiation=neg,
                            distance_km=distance_km(listing.city, CITIES), user_sent=True, as_of=AS_OF,
                            stage=Stage.DEEP if ai else Stage.QUICK, ai_category=ai, ai_reasons=ai_reasons or [])
    # Without an AI verdict: the decision list's own verdict (U24: the shown category is the AI's).
    return evaluate(ctx, settings=SETTINGS, rules=RULES, materials=MATERIALS, catalog=MODELS, rules_only=ai is None)


def _codes(ev: Evaluation) -> set[str]:
    return {r.code for r in ev.reasons}


# =========================================================================== B2


def test_clean_text_listing_is_alinir_but_summary_is_honest() -> None:
    ev = _run("Kaput orijinal, tavan orijinal. Tramer yok. LPG yok.")
    assert ev.category is Category.ALINIR and ev.rule_row == 6
    assert ev.scores.extra["damage_summary"] == "kaput, tavan orijinal (beyan); diğer parçalar belirtilmemiş"


def test_rear_fender_replaced_in_text_is_read_and_noted() -> None:
    """Review B2: the text must be read (the panel becomes a fact). U25 (2026-11-30): a replaced
    rear fender alone is an F1 note, not a hide, so the verdict stays on the price."""
    ev = _run("Sağ arka çamurluk değişen. Kaput orijinal, tavan orijinal. Tramer yok. LPG yok.")
    assert ev.category is Category.ALINIR and not ev.scores.extra.get("hidden")
    assert any(r.severity is Severity.F1 and r.part is Part.REAR_RIGHT_FENDER for r in ev.reasons)
    assert "boya/değişen yok" not in ev.scores.extra["damage_summary"]
    welded = _run("Sağ arka çamurluk değişen, C direğine kaynak yapılmış. Kaput orijinal, tavan orijinal. LPG yok.")
    assert welded.category is Category.ALINMAZ and welded.scores.extra.get("hidden") is True


def test_same_side_cluster_in_text_is_ara() -> None:
    ev = _run("Sol ön çamurluk, sol arka kapı değişen, sol arka çamurluk boyalı. Kaput orijinal, tavan orijinal. "
              "LPG yok.")
    assert ev.category is Category.ARA and ev.rule_row == 7
    assert "desen_same_side_cluster_left" in _codes(ev)


def test_three_replaced_panels_in_text_are_hidden() -> None:
    """U15 (2026-11-30): >= 3 replaced body panels (doors included) are never shown."""
    ev = _run("Sol ön çamurluk, sol kapılar değişen, sol arka çamurluk boyalı. Kaput orijinal, tavan orijinal. "
              "LPG yok.")
    assert ev.category is Category.ALINMAZ and ev.rule_row == 1 and ev.scores.extra.get("hidden") is True
    assert "desen_many_replaced" in _codes(ev)


def test_six_painted_panels_in_text_are_hidden() -> None:
    """U15 (2026-11-30): >= 5 painted/replaced body panels are never shown (was a 📞 question)."""
    ev = _run("Sağ ön çamurluk, sağ ön kapı, sağ arka kapı, sol ön kapı, sol arka kapı, bagaj kapağı boyalı. "
              "Kaput orijinal, tavan orijinal. LPG yok.")
    assert ev.category is Category.ALINMAZ and ev.rule_row == 1 and ev.scores.extra.get("hidden") is True
    assert "desen_body_mostly_worked" in _codes(ev)


def test_painted_door_alone_keeps_alinir() -> None:
    """'Kapı boyalı = sorun yok': a sided door paint is A and does not block ALINIR."""
    ev = _run("Sol ön kapı boyalı. Kaput orijinal, tavan orijinal. LPG yok.")
    assert ev.category is Category.ALINIR
    assert "sol ön kapı boyalı" in ev.scores.extra["damage_summary"]


def test_unsided_replaced_panel_asks_which_one() -> None:
    ev = _run("Arka çamurluk değişen. Kaput orijinal, tavan orijinal. LPG yok.")
    assert ev.category is Category.ARA and "kw_panel_degisen_belirsiz" in _codes(ev)
    assert any(q.code == "soru_kw_panel_degisen_belirsiz" for q in ev.questions)
    # a note naming the panels answers it: the damage table decides (rear fender replaced -> F1 note
    # since U25, so the question goes and the price decides)
    note = facts_from_note("sağ arka çamurluk değişen, sol arka çamurluk orijinal")
    answered = _run("Arka çamurluk değişen. Kaput orijinal, tavan orijinal. LPG yok.", extra=note)
    assert answered.category is Category.ALINIR and "kw_panel_degisen_belirsiz" not in _codes(answered)
    assert any(r.part is Part.REAR_RIGHT_FENDER and r.severity is Severity.F1 for r in answered.reasons)


def test_safety_net_candidates_and_coverage() -> None:
    door = kw(KeywordGroup.STRUCTURAL, "panel_degisen_belirsiz", "KAPI DEĞİŞEN", severity=Severity.F2)
    rear = kw(KeywordGroup.STRUCTURAL, "panel_degisen_belirsiz", "arka çamurluk değişen", severity=Severity.F2)
    assert panel_net_candidates(door) == {Part.FRONT_LEFT_DOOR, Part.FRONT_RIGHT_DOOR, Part.REAR_LEFT_DOOR,
                                          Part.REAR_RIGHT_DOOR}
    assert panel_net_candidates(rear) == {Part.REAR_LEFT_FENDER, Part.REAR_RIGHT_FENDER}
    # golden 029+: a full diagram covers the phrase -> the damage table decides, no extra F2
    full = clean_facts(damage=diagram(front_left_door=PartStatus.REPLACED, rear_left_door=PartStatus.REPLACED))
    covered = evaluate(context(facts=full, keyword_hits=[door]), settings=SETTINGS, rules=RULES,
                       materials=MATERIALS)
    assert "kw_panel_degisen_belirsiz" not in _codes(covered)
    bare = evaluate(context(facts=clean_facts(damage={p: dp(p) for p in (Part.HOOD, Part.ROOF)}),
                            keyword_hits=[door]), settings=SETTINGS, rules=RULES, materials=MATERIALS)
    assert "kw_panel_degisen_belirsiz" in _codes(bare) and bare.category is Category.ARA


@pytest.mark.parametrize(
    ("parts", "expected"),
    [
        ({}, "hasar bilgisi yok"),
        ({Part.HOOD: PartStatus.ORIGINAL, Part.ROOF: PartStatus.ORIGINAL},
         "kaput, tavan orijinal (beyan); diğer parçalar belirtilmemiş"),
    ],
)
def test_damage_summary_text(parts: dict[Part, PartStatus], expected: str) -> None:
    facts = FactSheet(damage={p: dp(p, s) for p, s in parts.items()})
    summary = assess_damage(facts, make="Renault", model="Megane", generation=None, model_year=2021, rules=RULES,
                            materials=MATERIALS).summary_tr
    if parts:
        assert summary == expected
    else:
        assert summary.startswith("kaput: bilgi yok") and summary.endswith("diğer parçalar belirtilmemiş")


def test_damage_summary_full_and_many_known() -> None:
    full = assess_damage(FactSheet(damage=diagram()), make="Toyota", model="Corolla", generation=None,
                         model_year=2020, rules=RULES, materials=MATERIALS)
    assert full.summary_tr == "boya/değişen yok (beyan)"
    most = diagram()
    del most[Part.REAR_BUMPER]
    del most[Part.TRUNK_LID]
    partial = assess_damage(FactSheet(damage=most), make="Toyota", model="Corolla", generation=None,
                            model_year=2020, rules=RULES, materials=MATERIALS)
    assert partial.summary_tr == "11 parça orijinal (beyan); belirtilmemiş: bagaj kapağı, arka tampon"


# =========================================================================== M2


def test_weak_photo_lpg_cue_blocks_alinir() -> None:
    """Review M2 probe J: Benzin + photo 'LPG anahtarı olabilir' (0.5) used to give ✅ loud."""
    cue = Fact(field="lpg", value="present", source=FactSource.PHOTO, confidence=0.5,
               evidence="görsel: torpidoda LPG anahtarı olabilir")
    ev = _run("Kaput orijinal, tavan orijinal. Tramer yok.", extra=[cue])
    assert ev.category is Category.ARA and ev.scores.extra["lpg_open"] is True
    lpg = next(r for r in ev.reasons if r.code == "lpg_teyit")
    assert "LPG anahtarı" in lpg.message and any(q.code == "soru_lpg" for q in ev.questions)
    settled = facts_from_note("LPG yok, kontrol ettim", source=FactSource.USER)
    assert _run("Kaput orijinal, tavan orijinal. Tramer yok.", extra=[cue, *settled]).category is Category.ALINIR


# =========================================================================== M5


def test_no_ev_question_for_a_petrol_engine_without_fuel_field() -> None:
    """Review M5 (golden 037+): a TCe without a fuel field is not asked 'is it electric?'."""
    ev = _run("Kaput orijinal, tavan orijinal. LPG yok.", fuel=False)
    assert not any(r.code.startswith("x_olasi_ev") for r in ev.reasons)
    noted = _run("Kaput orijinal, tavan orijinal.", fuel=False,
                 extra=facts_from_note("Yakıt benzin, elektrikli değil, LPG yok", source=FactSource.SELLER_PHONE))
    assert noted.category is Category.ALINIR


def test_resolve_fuel_order() -> None:
    listing = make_listing(make="Renault", model="Megane", engine_text=None, package_text=None, title="Renault Megane",
                           fuel=None, family_key=None)
    assert resolve_fuel(listing) is None
    stated = resolve_fuel(listing, FactSheet(values={"fuel": "Dizel"}))
    assert stated is not None and stated.values == ("Dizel",) and stated.explicit
    tce = resolve_fuel(listing.model_copy(update={"engine_text": "1.3 TCe"}))
    assert tce is not None and tce.values == ("benzin",)
    dci = resolve_fuel(listing.model_copy(update={"engine_text": "1.5 dCi"}))
    assert dci is not None and dci.values == ("dizel",)
    hybrid = resolve_fuel(listing.model_copy(update={"title": "Corolla 1.8 Hybrid"}))
    assert hybrid is not None and hybrid.values == ("hibrit",)


# =========================================================================== M7 + minor 4


def test_binding_ai_alinmaz_shows_its_own_reasons_first() -> None:
    """Review M7: '❌ ALINMAZ — çünkü …' must give the AI's reasons, not open questions. U24: an AI
    ALINMAZ shows only its one or two sentences ('2 cümlelik sebep varsa yaz geç')."""
    ai_reason = Reason(code="ai_kronik", message="EDC şanzımanda bu yılda yaygın kavrama arızası", step=FilterStep.F6)
    ev = _run("Kaput orijinal, tavan orijinal. Temiz araç.", ai=Category.ALINMAZ, ai_reasons=[ai_reason])
    assert ev.category is Category.ALINMAZ and ev.delivery is Delivery.SILENT and not ev.questions
    assert [r.code for r in ev.reasons] == ["yz_karari"] and ev.reasons[0].severity is Severity.R
    assert ev.reasons[0].message == "EDC şanzımanda bu yılda yaygın kavrama arızası"
    assert not [r for r in ev.reasons if r.severity is Severity.F2 or r.code.startswith("teyit_")]
    assert not {"ara_eksik_bilgi", "alinir"} & _codes(ev)
    from kelepir.notify.templates import build_verdict  # headline = first two severity-sorted reasons
    headline = build_verdict(make_listing(), ev, settings=SETTINGS).headline
    assert "kavrama arızası" in headline and "bilgi yok" not in headline


def test_ai_never_replaces_a_scam_label_or_makes_it_louder() -> None:
    assert final_with_ai(Category.DOLANDIRICILIK, Category.ALINMAZ) is Category.DOLANDIRICILIK
    assert final_with_ai(Category.ARA, Category.RISKLI_UCUZ) is Category.RISKLI_UCUZ
    assert final_with_ai(Category.ALINIR, Category.ARA) is Category.ARA
    scam = clean_facts(scam_signals=["deposit_request"])
    ev = evaluate(context(facts=scam, user_sent=False, stage=Stage.DEEP, ai_category=Category.ALINMAZ),
                  settings=SETTINGS, rules=RULES, materials=MATERIALS)
    assert ev.category is Category.DOLANDIRICILIK and ev.delivery is Delivery.SILENT
    # U24: the AI's RISKLI_UCUZ is the category of a car outside the hard rules, silent (no card)
    gallery = make_listing(seller_type="gallery")
    ara = evaluate(context(listing=gallery, facts=clean_facts(), stage=Stage.DEEP, ai_category=Category.RISKLI_UCUZ),
                   settings=SETTINGS, rules=RULES, materials=MATERIALS)
    assert ara.category is Category.RISKLI_UCUZ and ara.delivery is Delivery.SILENT
    assert ara.reasons[0].code == "yz_karari"  # no AI reasons given: the note leads
    # U25: a hood whose state is 'belirtilmemiş' is the user's call, whatever the AI says
    unsure = evaluate(context(listing=gallery, facts=clean_facts(damage=diagram(hood=PartStatus.UNKNOWN)),
                              stage=Stage.DEEP, ai_category=Category.RISKLI_UCUZ),
                      settings=SETTINGS, rules=RULES, materials=MATERIALS)
    assert unsure.category is Category.ARA and unsure.scores.extra["inceleme"]["source"] == "kural"


# =========================================================================== D4


def test_flood_fire_is_an_f5_reject_with_reason() -> None:
    ev = evaluate(context(facts=clean_facts(flood_fire=True)), settings=SETTINGS, rules=RULES, materials=MATERIALS)
    assert ev.category is Category.ALINMAZ and ev.rule_row == 1
    assert any(r.code == "sel_yangin" and r.severity is Severity.R for r in ev.reasons)
    hit = kw(KeywordGroup.FLOOD_FIRE, "sel_hasarli", "Sel hasarlı", severity=Severity.R)
    by_text = evaluate(context(keyword_hits=[hit]), settings=SETTINGS, rules=RULES, materials=MATERIALS)
    assert by_text.category is Category.ALINMAZ and by_text.rule_row == 1
    assert any("sel / yangın" in r.message for r in by_text.reasons)
    mention = kw(KeywordGroup.FLOOD_FIRE, "sel_mention", "sel", severity=Severity.F2,
                 question="Araç sel / su baskını gördü mü?")
    asked = evaluate(context(keyword_hits=[mention]), settings=SETTINGS, rules=RULES, materials=MATERIALS)
    assert asked.category is Category.ARA and any("sel" in q.text for q in asked.questions)


def test_flood_record_passes_f1_f4_and_is_shown() -> None:
    ev = _run("Sel hasarlı araçtır. Kaput orijinal, tavan orijinal. LPG yok.")
    assert ev.category is Category.ALINMAZ and ev.rule_row == 1


# =========================================================================== minor 1 wording


def test_row5_and_low_confidence_wording() -> None:
    row = evaluate(context(facts=FactSheet(), row_level=True, user_sent=False), settings=SETTINGS, rules=RULES,
                   materials=MATERIALS)
    assert row.reasons[0].message.startswith("⏳ İnceleniyor")
    weak = evaluate(context(confidence=Confidence.LOW), settings=SETTINGS, rules=RULES, materials=MATERIALS,
                    rules_only=True)
    assert weak.reasons[0].code == "ara_fiyat_teyidi" and "fiyatı teyit et" in weak.reasons[0].message


def test_row10_cheap_but_not_enough_names_the_causes() -> None:
    from kelepir.core.enums import Tier
    from kelepir.rules.decision import DecisionInputs

    inputs = DecisionInputs(gate_ok=True, r=-0.06, r_threshold=-0.15, p_final_le_budget=0.9,
                            price_confidence=Confidence.MEDIUM, distance_pp=2.0, tier=Tier.P3, extension_year=2022)
    decision = decide(inputs, SETTINGS)
    message = decision.reasons[0].message
    assert decision.row == 10 and message.startswith("yeterince ucuz değil (piyasanın %6 altında)")
    assert "en az piyasanın %7 altı olmalıydı" in message and "uzatma yılı 2022" in message
    assert "uzaklık" not in message  # U21: never printed
