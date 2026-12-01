"""Round 2c regressions (2026-11-30) for ai.facts, from the live EXTRACT evaluation
(samples/eval/REPORT.md): a 'görünmüyor' part with a damage / plastic / 'kontrol edilemedi' note
is kept as UNKNOWN, notes of known statuses go into the evidence, ANALYZE's 'durum=null' finding
becomes an UNKNOWN damage fact, and the negotiation budget notes use Turkish labels."""

from __future__ import annotations

from datetime import datetime

from helpers_rules import context, diagram, real_materials, real_rules, real_settings, with_parts

from kelepir.ai.facts import facts_from_analyze, merge_facts, raw_listing_from_extract, report_from_analyze
from kelepir.core.enums import Category, Channel, FactSource, ListingSource, Part, PartStatus
from kelepir.core.models import DamagePart, Fact
from kelepir.core.timeutil import tr_tz
from kelepir.rules.decision import evaluate

AS_OF = datetime(2026, 11, 30, 22, 0, tzinfo=tr_tz())


def _extract(*hasar: dict) -> dict:
    return {"hasar": list(hasar), "ekspertiz": {"var_mi": "evet", "guven": 0.9}}


def _item(parca: str, durum: str | None, *, kaynak: str = "ekspertiz", guven: float = 0.5, kanit: str = "rapor s.3",
          note: str | None = None) -> dict:
    data = {"parca": parca, "durum": durum, "mikron": None, "kaynak": kaynak, "guven": guven, "kanit": kanit}
    if note is not None:
        data["not"] = note
    return data


def _damage(extract: dict) -> dict[Part, DamagePart]:
    raw = raw_listing_from_extract(extract, source=ListingSource.USER, channel=Channel.PANEL, observed_at=AS_OF)
    return {dp.part: dp for dp in raw.damage}


def test_unreadable_part_with_a_damage_note_is_kept_unknown() -> None:
    damage = _damage(_extract(_item("trunk_floor", "gorunmuyor", note="ARKA HAVUZ SACI - ORİJİNAL - HAVUZ İÇİNDE "
                                                                      "HASAR MEVCUTTUR")))
    havuz = damage[Part.TRUNK_FLOOR]
    assert havuz.status is PartStatus.UNKNOWN and havuz.source is FactSource.REPORT
    assert havuz.evidence.startswith("ARKA HAVUZ SACI")


def test_plastic_cover_and_not_checked_notes_are_kept() -> None:
    damage = _damage(_extract(_item("sill_left", "gorunmuyor", note="Plastik"),
                              _item("floor", "gorunmuyor", kanit="Taban: kontrol edilemedi")))
    assert damage[Part.SILL_LEFT].status is PartStatus.UNKNOWN and damage[Part.SILL_LEFT].evidence == "Plastik"
    assert damage[Part.FLOOR].status is PartStatus.UNKNOWN and "kontrol edilemedi" in damage[Part.FLOOR].evidence


def test_plain_unreadable_part_is_still_no_claim() -> None:
    damage = _damage(_extract(_item("roof", "gorunmuyor"), _item("hood", None, kanit="")))
    assert damage == {}


def test_note_of_a_known_status_goes_into_the_evidence() -> None:
    damage = _damage(_extract(_item("front_left_door", "painted", guven=0.9, kanit="rapor s.2", note="İşlemli")))
    door = damage[Part.FRONT_LEFT_DOOR]
    assert door.status is PartStatus.PAINTED and door.evidence == "rapor s.2; not: İşlemli"


def _analyze_item(**kwargs) -> dict:
    base = {"alan": "damage", "parca": None, "durum": None, "mikron": None, "evet_hayir": None, "lpg": None,
            "km_geri": None, "tramer_tl": None, "tramer_yil": None, "sadece_sokulur_takilir": None, "sayi": None,
            "metin": None, "kaynak": "ekspertiz", "kanit": "", "guven": 0.7}
    base.update(kwargs)
    return base


def test_analyze_finding_without_status_becomes_an_unknown_fact() -> None:
    """Konya Taliant: ANALYZE wrote 'havuz içinde hasar mevcut' with durum=null; it was dropped."""
    facts = facts_from_analyze({"olgular": [_analyze_item(parca="trunk_floor", metin="havuz içinde hasar mevcut",
                                                          kanit="rapor s.3")]})
    assert len(facts) == 1
    fact = facts[0]
    assert fact.field == "damage.trunk_floor" and fact.value == {"status": "unknown", "microns": None}
    assert fact.evidence == "havuz içinde hasar mevcut (rapor s.3)" and fact.source is FactSource.REPORT
    assert facts_from_analyze({"olgular": [_analyze_item(parca="trunk_floor")]}) == []  # no text: nothing to keep


def test_taliant_report_note_never_gives_alinir() -> None:
    """End to end through merge + rules: the report's 'original' havuz plus the AI's noted unknown."""
    original = Fact.damage(Part.TRUNK_FLOOR, PartStatus.ORIGINAL, source=FactSource.REPORT, evidence="rapor s.3",
                           confidence=0.8)
    ai = facts_from_analyze({"olgular": [_analyze_item(parca="trunk_floor", metin="havuz içinde hasar mevcut",
                                                       kanit="rapor s.3")]})
    listing_parts = [Fact.damage(dp.part, dp.status, source=FactSource.LISTING) for dp in diagram().values()]
    report = Fact(field="ekspertiz", value={"present": True}, source=FactSource.REPORT, evidence="rapor")
    heavy = Fact(field="heavy_damage", value=False, source=FactSource.LISTING, evidence="Hayır")
    sheet = merge_facts([*listing_parts, original, *ai, report, heavy])
    ev = evaluate(context(facts=sheet), settings=real_settings(), rules=real_rules(), materials=real_materials())
    assert ev.category is Category.ARA
    assert any(q.code == "soru_trunk_floor" for q in ev.questions)


def test_budget_cap_notes_use_turkish_labels() -> None:
    report = report_from_analyze({"rapor": {"pazarlik": {"acilis": 1_200_000, "hedef": 1_180_000, "tavan": 1_250_000}}},
                                 budget=1_150_000)
    notes = report["pazarlik"]["notlar"]
    assert notes and all(n.split(" bütçe")[0] in {"Açılış teklifi", "Hedef fiyat", "Tavan fiyat"} for n in notes)
    assert not any(key in note for note in notes for key in ("acilis", "hedef ", "tavan "))
    assert report["pazarlik"]["tavan"] == 1_150_000


def test_with_parts_helper_round_trip() -> None:
    parts = with_parts(diagram(), DamagePart(part=Part.TRUNK_FLOOR, status=PartStatus.UNKNOWN))
    assert parts[Part.TRUNK_FLOOR].status is PartStatus.UNKNOWN
