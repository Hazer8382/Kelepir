"""Tests for kelepir.ai.facts: merge policy, EXTRACT/ANALYZE converters and the note parser."""

from __future__ import annotations

from typing import Any

import pytest

from helpers_ai import sample_analyze_output, sample_extract_output
from kelepir.ai.facts import (
    HARD_RULE_PARTS,
    ai_verdict_from_analyze,
    facts_from_analyze,
    facts_from_note,
    fold_tr,
    merge_facts,
    raw_listing_from_extract,
    raw_listings_from_result_rows,
    report_from_analyze,
)
from kelepir.core.enums import (
    DIAGRAM_PARTS,
    Category,
    Channel,
    FactField,
    FactSource,
    KmRollback,
    ListingSource,
    LpgState,
    Part,
    PartStatus,
    RawField,
    Visibility,
)
from kelepir.core.models import EkspertizInfo, Fact, TramerInfo, TramerRecord


def dmg(part: Part, status: PartStatus, source: FactSource, *, conf: float = 1.0, microns: int | None = None) -> Fact:
    return Fact.damage(part, status, source=source, confidence=conf, microns=microns, evidence=f"{source}")


def flag(field: str, value: Any, source: FactSource, *, conf: float = 1.0) -> Fact:
    return Fact(field=field, value=value, source=source, confidence=conf, evidence=f"{source}")


# =========================================================================== merge: damage


def test_max_severity_wins_between_strong_sources() -> None:
    sheet = merge_facts([
        dmg(Part.HOOD, PartStatus.ORIGINAL, FactSource.REPORT),
        dmg(Part.HOOD, PartStatus.PAINTED, FactSource.LISTING),
    ])
    assert sheet.part_status(Part.HOOD) is PartStatus.PAINTED
    assert sheet.damage[Part.HOOD].source is FactSource.LISTING
    assert any("Motor kaputu" in c and "en ağır" in c for c in sheet.conflicts)


def test_report_cannot_clear_seller_declared_paint() -> None:
    """Spec 6.1: listing vs report conflict -> maximum severity wins (even against the report)."""
    sheet = merge_facts([
        dmg(Part.ROOF, PartStatus.LOCAL_PAINTED, FactSource.SELLER_PHONE),
        dmg(Part.ROOF, PartStatus.ORIGINAL, FactSource.REPORT),
        dmg(Part.ROOF, PartStatus.ORIGINAL, FactSource.USER),
    ])
    assert sheet.part_status(Part.ROOF) is PartStatus.LOCAL_PAINTED


def test_confident_findings_are_never_cleared() -> None:
    """Same semantics as rules.damage (max per-part severity over all confident facts)."""
    photo_paint = dmg(Part.FRONT_LEFT_DOOR, PartStatus.PAINTED, FactSource.PHOTO, conf=0.8)
    by_report = merge_facts([photo_paint, dmg(Part.FRONT_LEFT_DOOR, PartStatus.ORIGINAL, FactSource.REPORT)])
    assert by_report.part_status(Part.FRONT_LEFT_DOOR) is PartStatus.PAINTED
    assert any("Sol ön kapı" in c for c in by_report.conflicts)
    mail = dmg(Part.TRUNK_LID, PartStatus.REPLACED, FactSource.ALERT_MAIL)
    kept = merge_facts([mail, dmg(Part.TRUNK_LID, PartStatus.ORIGINAL, FactSource.LISTING)])
    assert kept.part_status(Part.TRUNK_LID) is PartStatus.REPLACED
    tie = merge_facts([dmg(Part.HOOD, PartStatus.PAINTED, FactSource.PHOTO, conf=0.9),
                       dmg(Part.HOOD, PartStatus.PAINTED, FactSource.REPORT)])
    assert tie.damage[Part.HOOD].source is FactSource.REPORT  # trust breaks ties


def test_lower_trust_never_clears_higher_severity() -> None:
    sheet = merge_facts([
        dmg(Part.FRONT_RIGHT_FENDER, PartStatus.REPLACED, FactSource.REPORT),
        dmg(Part.FRONT_RIGHT_FENDER, PartStatus.ORIGINAL, FactSource.PHOTO),
        dmg(Part.FRONT_RIGHT_FENDER, PartStatus.ORIGINAL, FactSource.ALERT_MAIL),
    ])
    assert sheet.part_status(Part.FRONT_RIGHT_FENDER) is PartStatus.REPLACED


def test_unknown_never_overrides_known() -> None:
    sheet = merge_facts([
        dmg(Part.HOOD, PartStatus.ORIGINAL, FactSource.LISTING),
        dmg(Part.HOOD, PartStatus.UNKNOWN, FactSource.REPORT),
    ])
    assert sheet.part_status(Part.HOOD) is PartStatus.ORIGINAL
    only_unknown = merge_facts([dmg(Part.ROOF, PartStatus.UNKNOWN, FactSource.LISTING)])
    assert only_unknown.part_status(Part.ROOF) is PartStatus.UNKNOWN


def test_low_confidence_image_read_on_hard_part_is_unknown() -> None:
    """A shaky read can neither clear (original) nor trigger (painted) a hard rule."""
    clear = merge_facts([dmg(Part.HOOD, PartStatus.ORIGINAL, FactSource.LISTING, conf=0.45, microns=110)])
    assert clear.part_status(Part.HOOD) is PartStatus.UNKNOWN
    assert clear.damage[Part.HOOD].microns is None
    trigger = merge_facts([dmg(Part.ROOF, PartStatus.PAINTED, FactSource.PHOTO, conf=0.5)])
    assert trigger.part_status(Part.ROOF) is PartStatus.UNKNOWN
    assert Part.HOOD in HARD_RULE_PARTS and Part.PODYE_LEFT in HARD_RULE_PARTS
    soft = merge_facts([dmg(Part.FRONT_LEFT_DOOR, PartStatus.PAINTED, FactSource.LISTING, conf=0.5)])
    assert soft.part_status(Part.FRONT_LEFT_DOOR) is PartStatus.PAINTED  # not a hard-rule part
    confident = merge_facts([dmg(Part.HOOD, PartStatus.ORIGINAL, FactSource.LISTING, conf=0.6)])
    assert confident.part_status(Part.HOOD) is PartStatus.ORIGINAL


def test_microns_take_highest_reading_and_provenance_kept() -> None:
    facts = [
        dmg(Part.HOOD, PartStatus.ORIGINAL, FactSource.LISTING, microns=120),
        dmg(Part.HOOD, PartStatus.ORIGINAL, FactSource.REPORT, microns=265),
    ]
    sheet = merge_facts(facts)
    assert sheet.damage[Part.HOOD].microns == 265
    assert sheet.provenance["damage.hood"] == facts


# =========================================================================== merge: flags and values


def test_flags_true_beats_false_and_hard_flag_low_confidence_is_unknown() -> None:
    sheet = merge_facts([
        flag("heavy_damage", False, FactSource.LISTING),
        flag("heavy_damage", True, FactSource.REPORT),
    ])
    assert sheet.heavy_damage is True
    shaky = merge_facts([flag("heavy_damage", True, FactSource.LISTING, conf=0.4)])
    assert shaky.heavy_damage is None
    soft = merge_facts([flag("fleet_rental", True, FactSource.LISTING, conf=0.4)])
    assert soft.fleet_rental is True
    assert merge_facts([]).heavy_damage is None


def test_lpg_and_km_rollback_merge() -> None:
    sheet = merge_facts([
        flag("lpg", "none", FactSource.LISTING),
        flag("lpg", "present", FactSource.PHOTO, conf=0.9),
    ])
    assert sheet.lpg is LpgState.PRESENT  # photo cue (confident) beats the listing's 'none'
    shaky = merge_facts([flag("lpg", "present", FactSource.PHOTO, conf=0.3), flag("lpg", "none", FactSource.USER)])
    assert shaky.lpg is LpgState.NONE
    assert merge_facts([]).lpg is LpgState.UNKNOWN
    km = merge_facts([flag("km_rollback", "inferred", FactSource.LISTING),
                      flag("km_rollback", "documented", FactSource.REPORT)])
    assert km.km_rollback is KmRollback.DOCUMENTED
    assert merge_facts([flag("km_rollback", False, FactSource.USER)]).km_rollback is None


def test_tramer_merge_takes_larger_total_and_enriches_year() -> None:
    listing = TramerInfo(total_tl=12500)
    report = TramerInfo(records=[TramerRecord(amount_tl=12500, year=2023)], bolt_on_only=True)
    sheet = merge_facts([
        flag("tramer", listing.to_jsonable(), FactSource.LISTING),
        flag("tramer", report.to_jsonable(), FactSource.REPORT),
    ])
    assert sheet.tramer is not None and sheet.tramer.known_total == 12500
    assert sheet.tramer.records and sheet.tramer.records[0].year == 2023
    assert sheet.tramer.bolt_on_only is True
    conflict = merge_facts([
        flag("tramer", TramerInfo(declared_none=True).to_jsonable(), FactSource.LISTING),
        flag("tramer", TramerInfo(total_tl=45000).to_jsonable(), FactSource.REPORT),
    ])
    assert conflict.tramer is not None and conflict.tramer.known_total == 45000
    assert conflict.tramer.declared_none is False
    assert any(c.startswith("Tramer") for c in conflict.conflicts)
    none = merge_facts([flag("tramer", TramerInfo(declared_none=True).to_jsonable(), FactSource.LISTING)])
    assert none.tramer is not None and none.tramer.declared_none and none.tramer.known_total == 0


def test_values_lists_and_ekspertiz() -> None:
    sheet = merge_facts([
        flag("km", 98000, FactSource.LISTING),
        flag("km", 148000, FactSource.REPORT),
        flag("mechanical", "Ön balatalar bitmek üzere", FactSource.REPORT),
        flag("mechanical", "ön balatalar  bitmek üzere", FactSource.LISTING),
        flag("scam_signal", "deposit_request", FactSource.LISTING),
        flag("scam_signal", "foreign_number", FactSource.PHOTO, conf=0.3),
        flag("note", "satıcı pazarlığa açık", FactSource.USER),
        flag("ekspertiz", EkspertizInfo(firm="X Ekspertiz", not_checked_count=2).to_jsonable(), FactSource.REPORT),
        flag("ekspertiz", EkspertizInfo(report_no="R-1", not_checked_count=1).to_jsonable(), FactSource.LISTING),
        flag("unknown_field", "x", FactSource.LISTING),
    ])
    assert sheet.values["km"] == 148000
    assert any(c.startswith("Km") for c in sheet.conflicts)
    assert sheet.mechanical == ["Ön balatalar bitmek üzere"]
    assert sheet.scam_signals == ["deposit_request"]
    assert sheet.notes == ["satıcı pazarlığa açık"]
    assert sheet.ekspertiz is not None and sheet.ekspertiz.firm == "X Ekspertiz"
    assert sheet.ekspertiz.report_no == "R-1" and sheet.ekspertiz.not_checked_count == 2
    assert sheet.values["unknown_field"] == "x"


def test_merge_is_deterministic() -> None:
    facts = [
        dmg(Part.HOOD, PartStatus.PAINTED, FactSource.LISTING),
        dmg(Part.HOOD, PartStatus.ORIGINAL, FactSource.REPORT),
        flag("lpg", "none", FactSource.LISTING),
    ]
    assert merge_facts(facts).to_json() == merge_facts(list(facts)).to_json()


def test_spec_example_note_turns_unknowns_into_known() -> None:
    """Spec 10: note 'kaput orijinal, tramer 2023 12k, LPG yok' resolves the open gate items."""
    before = merge_facts([dmg(Part.ROOF, PartStatus.ORIGINAL, FactSource.LISTING)])
    assert before.part_status(Part.HOOD) is PartStatus.UNKNOWN and before.lpg is LpgState.UNKNOWN
    note = facts_from_note("kaput orijinal, tramer 2023 12k, LPG yok", source=FactSource.SELLER_PHONE)
    after = merge_facts([dmg(Part.ROOF, PartStatus.ORIGINAL, FactSource.LISTING), *note])
    assert after.part_status(Part.HOOD) is PartStatus.ORIGINAL
    assert after.damage[Part.HOOD].source is FactSource.SELLER_PHONE
    assert after.lpg is LpgState.NONE
    assert after.tramer is not None and after.tramer.records[0].amount_tl == 12000
    assert after.tramer.records[0].year == 2023


# =========================================================================== EXTRACT conversion


def test_raw_listing_from_extract_maps_fields_and_sources() -> None:
    raw = raw_listing_from_extract(sample_extract_output(), source=ListingSource.USER, channel=Channel.TELEGRAM)
    assert raw.source is ListingSource.SAHIBINDEN and raw.source_listing_id == "1312345678"
    assert raw.visibility is Visibility.USER_SUBMITTED and raw.channel is Channel.TELEGRAM
    assert raw.fields[RawField.MAKE.value] == "Toyota"
    assert raw.fields[RawField.MODEL.value] == "Corolla"  # sahibinden 'Seri' -> model
    assert raw.fields[RawField.VERSION.value] == "1.8 Hybrid Dream"  # sahibinden 'Model' -> version
    assert raw.fields[RawField.KM.value] == "148.000"
    assert RawField.SWAP.value not in raw.fields  # low confidence (0.4) is not trusted
    assert raw.extra["dusuk_guvenli_alanlar"][RawField.SWAP.value] == "Hayır"
    assert raw.price_text == "1.199.000 TL" and raw.title and raw.description
    parts = {dp.part: dp for dp in raw.damage}
    assert parts[Part.HOOD].status is PartStatus.ORIGINAL and parts[Part.HOOD].microns == 110
    assert parts[Part.HOOD].source is FactSource.LISTING
    assert parts[Part.ROOF].confidence == pytest.approx(0.45)
    assert Part.REAR_RIGHT_FENDER not in parts  # 'gorunmuyor' -> no entry
    by_field = {f.field: f for f in raw.facts}
    assert by_field["heavy_damage"].value is False
    tramer = TramerInfo.model_validate(by_field["tramer"].value)
    assert tramer.known_total == 12500 and tramer.records[0].year == 2023
    assert by_field["lpg"].value == "none" and by_field["fleet_rental"].value is False
    assert raw.extra["uyarilar"] == ["Tavan bölgesi bulanık"]


def test_raw_listing_without_platform_id_keeps_user_source() -> None:
    data = sample_extract_output()
    data["platform"] = {"deger": "gorunmuyor", "guven": 0.0}
    raw = raw_listing_from_extract(data, source=ListingSource.USER, channel=Channel.PANEL)
    assert raw.source is ListingSource.USER and raw.source_listing_id is None
    assert raw.extra["ilan_no"] == "1312345678"
    corporate = raw_listing_from_extract(data, source=ListingSource.RENEW, channel=Channel.CORPORATE)
    assert corporate.source_listing_id == "1312345678" and corporate.visibility is Visibility.ALERT_ONLY


def test_extract_report_pages_become_report_facts() -> None:
    data = sample_extract_output()
    data["hasar"].append({"parca": "podye_left", "durum": "welded", "mikron": None, "kaynak": "ekspertiz",
                          "guven": 0.9, "kanit": "rapor s.2 sol podye işlemli"})
    data["ekspertiz"] = {"var_mi": "evet", "firma": "Oto Ekspertiz", "rapor_no": "A-77", "tarih": "2026-11-20",
                         "km": 148500, "kontrol_edilemeyen": 1, "notlar": ["Motor yağ terlemesi"], "guven": 0.9}
    data["ek_bulgular"].append({"alan": "km_rollback", "evet_hayir": True, "metin": None, "kaynak": "ekspertiz",
                                "guven": 0.9, "kanit": "rapor"})
    raw = raw_listing_from_extract(data, source=ListingSource.USER, channel=Channel.CLI)
    podye = next(dp for dp in raw.damage if dp.part is Part.PODYE_LEFT)
    assert podye.source is FactSource.REPORT and podye.status is PartStatus.WELDED
    fields = [f.field for f in raw.facts]
    assert "ekspertiz" in fields and "km" in fields and "mechanical" in fields
    rollback = next(f for f in raw.facts if f.field == "km_rollback")
    assert rollback.value == "documented"
    eks = EkspertizInfo.model_validate(next(f for f in raw.facts if f.field == "ekspertiz").value)
    assert eks.report_date is not None and eks.report_date.isoformat() == "2026-11-20"


def test_extract_converter_tolerates_garbage() -> None:
    raw = raw_listing_from_extract({"hasar": [{"parca": "wing"}, "x"], "alanlar": None, "platform": "?"},
                                   source=ListingSource.USER, channel=Channel.PANEL)
    assert raw.damage == [] and raw.fields == {} and raw.facts == []


def test_result_rows_become_row_level_listings() -> None:
    data = sample_extract_output()
    data["sonuc_satirlari"] = [
        {"ilan_no": "1311111111", "baslik": "Corolla 1.8 Hybrid", "seri_model": "1.8 Hybrid Dream", "yil": "2020",
         "km": "150.000", "renk": "Beyaz", "fiyat_metni": "1.240.000 TL", "sehir": "Konya", "ilce": "Meram",
         "tarih": "28 Kasım", "guven": 0.9},
        {"ilan_no": None, "baslik": None, "seri_model": None, "yil": None, "km": None, "renk": None,
         "fiyat_metni": None, "sehir": None, "ilce": None, "tarih": None, "guven": 0.9},
        {"ilan_no": "1322", "baslik": "Bulanık", "seri_model": None, "yil": None, "km": None, "renk": None,
         "fiyat_metni": "?", "sehir": None, "ilce": None, "tarih": None, "guven": 0.3},
    ]
    rows = raw_listings_from_result_rows(data)
    assert len(rows) == 1
    row = rows[0]
    assert row.row_level and row.visibility is Visibility.ALERT_ONLY and row.channel is Channel.USER_SCREEN
    assert row.source is ListingSource.SAHIBINDEN and row.source_listing_id == "1311111111"
    assert row.fields[RawField.YEAR.value] == "2020" and row.price_text == "1.240.000 TL"


# =========================================================================== ANALYZE conversion


def test_facts_from_analyze() -> None:
    facts = facts_from_analyze(sample_analyze_output(include_invalid=True))
    by_field: dict[str, list[Fact]] = {}
    for fact in facts:
        by_field.setdefault(fact.field, []).append(fact)
    hood = by_field["damage.hood"][0]
    assert hood.source is FactSource.REPORT and hood.value == {"status": "original", "microns": 105}
    assert "damage.front_left_door" in by_field
    # durum null + text -> an UNKNOWN damage fact (rules ask about the part; eval REPORT.md Taliant)
    podye = by_field["damage.podye_left"][0]
    assert podye.value == {"status": "unknown", "microns": None} and podye.evidence == "okunamadı"
    assert by_field["heavy_damage"][0].value is False
    assert by_field["lpg"][0].value == "none"
    tramer = by_field["tramer"]
    assert len(tramer) == 1  # both claims combined into one TramerInfo
    info = TramerInfo.model_validate(tramer[0].value)
    assert info.known_total == 12500 and {r.year for r in info.records} == {2022, 2024}
    assert by_field["scam_signal"][0].value == "deposit_request"
    assert by_field["km"][0].value == 148500
    assert by_field["km_rollback"][0].value == "inferred"
    assert all(f.part is not None or not f.field.startswith("damage.") for f in facts)


def test_facts_from_analyze_allowed_sources() -> None:
    facts = facts_from_analyze(sample_analyze_output(), allowed_sources={FactSource.LISTING, FactSource.PHOTO})
    assert facts and all(f.source in (FactSource.LISTING, FactSource.PHOTO) for f in facts)


def test_ai_verdict_and_report() -> None:
    category, reasons = ai_verdict_from_analyze(sample_analyze_output())
    assert category is Category.ARA
    assert reasons[0].code == "ai_tavan_teyit" and reasons[0].part is Part.ROOF
    assert reasons[1].code == "ai_kaput_orijinal" and reasons[1].step.value == "F6"
    assert ai_verdict_from_analyze({"karar": "FIRSAT"})[0] is None
    report = report_from_analyze(sample_analyze_output(), budget=1_150_000)
    assert report["ozet"].startswith("Fiyatı uygun")
    assert report["kirmizi_bayraklar"] == ["Kapora istendi"]
    assert report["pazarlik"]["tavan"] == 1_150_000  # capped at the budget
    assert report["pazarlik"]["notlar"]
    assert report["satis_kolayligi"]["seviye"] == "orta"
    assert report["model_arastirmasi"]["kaynaklar"][0]["url"].startswith("https://")
    assert report["ai_karar"] == "ARA"
    empty = report_from_analyze({})
    assert empty["ozet"] == "" and empty["satis_kolayligi"]["seviye"] == "bilinmiyor"


# =========================================================================== note parser


def _note(text: str, source: FactSource = FactSource.USER) -> dict[str, list[Any]]:
    out: dict[str, list[Any]] = {}
    for fact in facts_from_note(text, source=source):
        out.setdefault(fact.field, []).append(fact.value)
    return out


def _status(note: dict[str, list[Any]], part: Part) -> str | None:
    values = note.get(f"damage.{part.value}")
    return values[-1]["status"] if values else None


@pytest.mark.parametrize(
    ("text", "part", "expected"),
    [
        ("kaput orijinal", Part.HOOD, "original"),
        ("Kaput orjinal", Part.HOOD, "original"),
        ("kaput boyalı değil", Part.HOOD, "original"),
        ("kaputta boya ve değişen yok", Part.HOOD, "original"),
        ("boya değişen yok kaputta", Part.HOOD, "original"),
        ("kaput boyalı değişen yok", Part.HOOD, "painted"),
        ("kaput boyalı lpg yok", Part.HOOD, "painted"),
        ("kaput orijinal değil", Part.HOOD, "painted"),
        ("kaput lokal boyalı", Part.HOOD, "local_painted"),
        ("kaput boyasız göçük düzeltme", Part.HOOD, "pdr"),
        ("kaput boyanmamış", Part.HOOD, "original"),
        ("bagaj kaputu boyalı", Part.TRUNK_LID, "painted"),
        ("TAVAN DEĞİŞEN", Part.ROOF, "replaced"),
        ("sol ön çamurluk değişen", Part.FRONT_LEFT_FENDER, "replaced"),
        ("ön sağ kapı lokal boyalı", Part.FRONT_RIGHT_DOOR, "local_painted"),
        ("sağ arka çamurluk macunlu", Part.REAR_RIGHT_FENDER, "putty"),
        ("sol podye işlemli", Part.PODYE_LEFT, "welded"),
        ("podye işlem yok", Part.PODYE_RIGHT, "original"),
        ("direkler orijinal", Part.B_PILLAR_LEFT, "original"),
        ("sol orta direk kaynaklı", Part.B_PILLAR_LEFT, "welded"),
        ("bagaj havuzu temiz", Part.TRUNK_FLOOR, "original"),
    ],
)
def test_note_part_statuses(text: str, part: Part, expected: str) -> None:
    assert _status(_note(text), part) == expected


def test_note_lists_and_carry_over() -> None:
    note = _note("kaput, tavan orijinal")
    assert _status(note, Part.HOOD) == "original" and _status(note, Part.ROOF) == "original"
    both = _note("kaput ve tavan orijinal")
    assert _status(both, Part.HOOD) == "original" and _status(both, Part.ROOF) == "original"
    separate = _note("sol ön çamurluk değişen, sağ arka kapı lokal boyalı")
    assert _status(separate, Part.FRONT_LEFT_FENDER) == "replaced"
    assert _status(separate, Part.REAR_RIGHT_DOOR) == "local_painted"
    assert _status(_note("kaput, tramer 12k"), Part.HOOD) is None


def test_note_flags_with_negation() -> None:
    assert _note("Ağır hasar kaydı yoktur")["heavy_damage"] == [False]
    assert _note("ağır hasarlı")["heavy_damage"] == [True]
    assert _note("pert değil")["heavy_damage"] == [False]
    assert _note("LPG yok")["lpg"] == ["none"]
    assert _note("lpgsiz")["lpg"] == ["none"]
    assert _note("LPG takılı")["lpg"] == ["present"]
    assert _note("LPG söküldü")["lpg"] == ["removed"]
    assert "lpg" not in _note("LPG'li araçla takas yapılmaz")
    assert _note("taksiden çıkma değil, kiralık değil") == {
        "taxi_commercial": [False], "fleet_rental": [False],
        "note": ["taksiden çıkma değil, kiralık değil"],
    }
    assert _note("vekaletle satış")["proxy_sale"] == [True]
    assert _note("airbag açmamış")["airbag_deployed"] == [False]
    assert _note("km düşürülmüş")["km_rollback"] == [KmRollback.DOCUMENTED.value]
    assert _note("km oynanmamış")["km_rollback"] == [False]
    assert _note("komple boyalı")["full_repaint"] == [True]


def test_note_does_not_misfire_on_substrings() -> None:
    """Spec 1.4 traps: ekspertiz/pert, Selçuklu/bireysel/sel, şasi no, yangın tüpü, fark."""
    for text in ("ekspertiz raporu var", "Selçuklu'da bireysel satış", "şasi no 12345", "yangın tüpü var",
                 "fark yok", "direksiyon simidi yeni"):
        note = _note(text)
        assert set(note) == {"note"}, (text, note)


def test_note_tramer_and_km() -> None:
    assert TramerInfo.model_validate(_note("tramer yok")["tramer"][0]).declared_none
    assert TramerInfo.model_validate(_note("tramer kaydı yoktur")["tramer"][0]).declared_none
    two = TramerInfo.model_validate(_note("tramer 8 bin 2021, 12 bin 2023")["tramer"][0])
    assert [(r.amount_tl, r.year) for r in two.records] == [(8000, 2021), (12000, 2023)]
    total = TramerInfo.model_validate(_note("tramer toplam 25 bin")["tramer"][0])
    assert total.total_tl == 25000 and total.known_total == 25000
    mixed = _note("km 148 bin, tramer 12.500 TL")
    assert mixed["km"] == [148000]
    assert TramerInfo.model_validate(mixed["tramer"][0]).known_total == 12500
    assert _note("148.000 km")["km"] == [148000]
    same_clause = _note("tramer 12 bin km 148 bin")
    assert TramerInfo.model_validate(same_clause["tramer"][0]).known_total == 12000
    assert same_clause["km"] == [148000]


def test_note_global_clean_statements() -> None:
    note = _note("hatasız boyasız tramersiz")
    for part in DIAGRAM_PARTS:
        assert _status(note, part) == "original"
    assert _status(note, Part.PODYE_LEFT) is None  # structure is not covered by 'hatasız'
    assert TramerInfo.model_validate(note["tramer"][0]).declared_none
    facts = facts_from_note("boyasız değişensiz", source=FactSource.SELLER_PHONE)
    hood = next(f for f in facts if f.field == "damage.hood")
    assert hood.confidence == pytest.approx(0.8) and hood.source is FactSource.SELLER_PHONE
    assert "damage.hood" not in _note("hatasız değil")


def test_note_always_keeps_text_and_empty_note() -> None:
    facts = facts_from_note("Satıcı Cuma günü müsait", source=FactSource.SELLER_PHONE)
    assert [f.field for f in facts] == [FactField.NOTE.value]
    assert facts[0].source is FactSource.SELLER_PHONE
    assert facts_from_note("   ") == []


def test_fold_tr() -> None:
    assert fold_tr("AĞIR HASAR KAYDI YOKTUR") == "agir hasar kaydi yoktur"
    assert fold_tr("İstanbul Şişli Çağlayan Ödül Üç") == "istanbul sisli caglayan odul uc"
