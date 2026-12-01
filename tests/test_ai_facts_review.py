"""Regression tests for the 2026-11-29 review fixes in kelepir.ai.facts.

B1 (note negations via the keyword engine), M2 (weak LPG cue reopens the question), M5 (note
fuel), golden follow-up (one tramer claim from listing + report counted once) and the KVKK
scrub of low-confidence EXTRACT text (safety review minor 4).
"""

from __future__ import annotations

from typing import Any

import pytest

from helpers_ai import sample_extract_output
from kelepir.ai.facts import default_keyword_engine, facts_from_note, merge_facts, raw_listing_from_extract
from kelepir.core.enums import Channel, FactSource, KmRollback, ListingSource, LpgState, Part, PartStatus
from kelepir.core.models import Fact, TramerInfo, TramerRecord


def _flags(text: str, source: FactSource = FactSource.USER) -> dict[str, list[Any]]:
    out: dict[str, list[Any]] = {}
    for fact in facts_from_note(text, source=source):
        if fact.field != "note":
            out.setdefault(fact.field, []).append(fact.value)
    return out


# =========================================================================== B1: negations


@pytest.mark.parametrize(
    "text",
    [
        "Ağır hasar kaydı: Hayır",
        "ağır hasar: hayır",
        "ağır hasar kaydı temiz",
        "Ağır hasar kaydı hayırdır",
        "ağır hasar kaydı bulunmuyor",
        "Ağır hasar kayıtlı hayır",
        "pert kaydı yok",
        "çekme belgesi bulunmamaktadır",
        "satıcı dedi ki ağır hasar kaydı temizmiş",
    ],
)
def test_heavy_damage_negations_never_set_the_flag(text: str) -> None:
    """Review B1: these phrases used to give heavy_damage=True (F4 -> listing hidden for good)."""
    flags = _flags(text)
    assert flags.get("heavy_damage") == [False], (text, flags)
    assert merge_facts(facts_from_note(text)).heavy_damage is False


@pytest.mark.parametrize("text", ["LPG'siz", "LPG’siz", "lpgsiz", "LPG bulunmuyor", "LPG yok", "LPG'si yok",
                                  "LPG'li değil", "LPG takılmamış"])
def test_lpg_negations_give_none(text: str) -> None:
    flags = _flags(text)
    assert flags.get("lpg") == [LpgState.NONE.value], (text, flags)
    assert merge_facts(facts_from_note(text)).lpg is LpgState.NONE


@pytest.mark.parametrize(
    ("text", "field"),
    [
        ("vekaletle satılmaz", "proxy_sale"),
        ("taksi olarak kullanılmaz", "taxi_commercial"),
        ("taksi değil", "taxi_commercial"),
        ("sel görmemiş", "flood_fire"),
        ("kiralık değil", "fleet_rental"),
        ("airbag açmamış", "airbag_deployed"),
        ("hava yastıkları patlamamış", "airbag_deployed"),
    ],
)
def test_other_record_negations_give_false(text: str, field: str) -> None:
    assert _flags(text).get(field) == [False], (text, _flags(text))


def test_positive_record_phrases_still_set_flags() -> None:
    assert _flags("ağır hasarlı")["heavy_damage"] == [True]
    assert _flags("pert kayıtlı")["heavy_damage"] == [True]
    assert _flags("LPG takılı")["lpg"] == [LpgState.PRESENT.value]
    assert _flags("LPG söküldü")["lpg"] == [LpgState.REMOVED.value]
    assert _flags("vekaletle satış")["proxy_sale"] == [True]
    assert _flags("taksiden çıkma")["taxi_commercial"] == [True]
    assert _flags("km düşürülmüş")["km_rollback"] == [KmRollback.DOCUMENTED.value]
    assert _flags("km oynanmamış")["km_rollback"] == [False]
    assert _flags("komple boyalı")["full_repaint"] == [True]
    # 'hayırlı olsun' is not a negation (only 'hayır' / 'hayırdır' are)
    assert _flags("hayırlı olsun, LPG'li")["lpg"] == [LpgState.PRESENT.value]


@pytest.mark.parametrize("text", ["LPG var mı?", "LPG'li araçla takas yapılmaz", "Ağır hasar kaydı var mı?",
                                  "ağır hasar kaydı varsa iade"])
def test_neutral_contexts_give_no_fact(text: str) -> None:
    """Questions, trade-in boilerplate and conditions are neither a claim nor a denial."""
    flags = _flags(text)
    assert "lpg" not in flags and "heavy_damage" not in flags, (text, flags)


def test_note_uses_a_given_engine() -> None:
    engine = default_keyword_engine()
    facts = facts_from_note("Ağır hasar kaydı: Hayır, LPG'siz", source=FactSource.SELLER_PHONE, engine=engine)
    by_field = {f.field: f for f in facts}
    assert by_field["heavy_damage"].value is False and by_field["heavy_damage"].source is FactSource.SELLER_PHONE
    assert by_field["lpg"].value == "none"


def test_note_part_statuses_from_shared_parser() -> None:
    facts = facts_from_note("Sol ön çamurluk, sol kapılar değişen, sol arka çamurluk boyalı")
    status = {f.part: f.value["status"] for f in facts if f.part is not None}
    assert status == {
        Part.FRONT_LEFT_FENDER: "replaced",
        Part.FRONT_LEFT_DOOR: "replaced",
        Part.REAR_LEFT_DOOR: "replaced",
        Part.REAR_LEFT_FENDER: "painted",
    }
    # a part-only item with other words never carries 'orijinal' ('kaputta taş izi var, ...')
    hood = facts_from_note("Kaputta taş izi var, tavan orijinal")
    assert {f.part for f in hood if f.part is not None} == {Part.ROOF}
    # a sentence end stops the carry-over ('kaput.' is not 'kaput boyalı')
    split = facts_from_note("Orijinal parçalar: tavan, kaput. Boyalı parçalar: sol arka kapı.")
    status = {f.part: f.value["status"] for f in split if f.part is not None}
    assert status[Part.HOOD] == "original" and status[Part.ROOF] == "original"
    assert status[Part.REAR_LEFT_DOOR] == "painted"


def test_tramer_negation_extended() -> None:
    info = TramerInfo.model_validate(_flags("tramer kaydı bulunmuyor")["tramer"][0])
    assert info.declared_none


# =========================================================================== M5: fuel in notes


@pytest.mark.parametrize(
    ("text", "fuel"),
    [
        ("Yakıt benzin, elektrikli değil, LPG yok", "Benzin"),
        ("benzinli", "Benzin"),
        ("dizel araç", "Dizel"),
        ("benzinli hibrit", "Hibrit"),
        ("yakıt: elektrik", "Elektrik"),
    ],
)
def test_note_fuel(text: str, fuel: str) -> None:
    assert _flags(text).get("fuel") == [fuel]


@pytest.mark.parametrize("text", ["benzin tüketimi 6 litre", "elektrikli koltuk var", "elektrikli değil",
                                  "dizel mi benzinli mi bilmiyorum"])
def test_note_without_a_clear_fuel(text: str) -> None:
    assert "fuel" not in _flags(text)


# =========================================================================== M2: weak LPG cue


def _lpg(value: str, source: FactSource, conf: float = 1.0) -> Fact:
    return Fact(field="lpg", value=value, source=source, confidence=conf, evidence=f"{source} lpg {value}")


def test_weak_lpg_cue_reopens_the_question() -> None:
    """Review M2: fuel 'Benzin' (lpg none) + a 0.5 photo cue must not give a silent 'none'."""
    sheet = merge_facts([_lpg("none", FactSource.LISTING), _lpg("present", FactSource.PHOTO, 0.5)])
    assert sheet.lpg is LpgState.UNKNOWN
    assert any("düşük güven" in c for c in sheet.conflicts)
    removed = merge_facts([_lpg("none", FactSource.SELLER_PHONE), _lpg("removed", FactSource.PHOTO, 0.4)])
    assert removed.lpg is LpgState.UNKNOWN


def test_user_or_report_none_settles_a_weak_cue() -> None:
    assert merge_facts([_lpg("present", FactSource.PHOTO, 0.3), _lpg("none", FactSource.USER)]).lpg is LpgState.NONE
    assert merge_facts([_lpg("present", FactSource.PHOTO, 0.3), _lpg("none", FactSource.REPORT)]).lpg is LpgState.NONE
    # a weak cue alone never rejects
    assert merge_facts([_lpg("present", FactSource.PHOTO, 0.5)]).lpg is LpgState.UNKNOWN
    # a confident cue still wins over 'none'
    assert merge_facts([_lpg("none", FactSource.USER), _lpg("present", FactSource.PHOTO, 0.9)]).lpg is LpgState.PRESENT


# =========================================================================== tramer: one claim once


def _tramer(info: TramerInfo, source: FactSource) -> Fact:
    return Fact(field="tramer", value=info.to_jsonable(), source=source, evidence=str(source))


def test_same_claim_in_listing_and_report_is_counted_once() -> None:
    """Golden 034/035: listing '38.000 TL' (no year) and report 38.000 (2023) are one claim."""
    listing = _tramer(TramerInfo(total_tl=38_000), FactSource.LISTING)
    report = _tramer(TramerInfo(records=[TramerRecord(amount_tl=38_000, year=2023)], total_tl=38_000),
                     FactSource.REPORT)
    sheet = merge_facts([listing, report])
    assert sheet.tramer is not None and sheet.tramer.known_total == 38_000
    assert [(r.amount_tl, r.year) for r in sheet.tramer.records] == [(38_000, 2023)]
    same_year = merge_facts([
        _tramer(TramerInfo(records=[TramerRecord(amount_tl=52_000, year=2022)]), FactSource.LISTING),
        _tramer(TramerInfo(records=[TramerRecord(amount_tl=52_000, year=2022)]), FactSource.REPORT),
    ])
    assert same_year.tramer is not None and same_year.tramer.known_total == 52_000
    yearless = merge_facts([
        _tramer(TramerInfo(records=[TramerRecord(amount_tl=12_480)]), FactSource.USER),
        _tramer(TramerInfo(records=[TramerRecord(amount_tl=12_500, year=2024)]), FactSource.REPORT),
    ])
    assert yearless.tramer is not None and len(yearless.tramer.records) == 1
    assert yearless.tramer.records[0].year == 2024


def test_distinct_claims_from_different_sources_are_summed() -> None:
    """Spec 6.3: ratio = Σ distinct claims (the old 'largest claim wins' under-counted)."""
    sheet = merge_facts([
        _tramer(TramerInfo(records=[TramerRecord(amount_tl=8_000, year=2021)]), FactSource.LISTING),
        _tramer(TramerInfo(records=[TramerRecord(amount_tl=12_000, year=2023)]), FactSource.REPORT),
    ])
    assert sheet.tramer is not None and sheet.tramer.known_total == 20_000
    assert sorted((r.amount_tl, r.year) for r in sheet.tramer.records) == [(8_000, 2021), (12_000, 2023)]
    assert any(c.startswith("Tramer") for c in sheet.conflicts)
    other_year = merge_facts([
        _tramer(TramerInfo(records=[TramerRecord(amount_tl=10_000, year=2021)]), FactSource.LISTING),
        _tramer(TramerInfo(records=[TramerRecord(amount_tl=10_000, year=2023)]), FactSource.REPORT),
    ])
    assert other_year.tramer is not None and other_year.tramer.known_total == 20_000


def test_two_equal_claims_of_one_source_stay_two() -> None:
    sheet = merge_facts([_tramer(TramerInfo(records=[TramerRecord(amount_tl=5_000), TramerRecord(amount_tl=5_000)]),
                                 FactSource.REPORT)])
    assert sheet.tramer is not None and sheet.tramer.known_total == 10_000


def test_stated_total_above_distinct_records_adds_the_rest() -> None:
    sheet = merge_facts([
        _tramer(TramerInfo(total_tl=20_000), FactSource.LISTING),
        _tramer(TramerInfo(records=[TramerRecord(amount_tl=12_000, year=2023)]), FactSource.REPORT),
    ])
    assert sheet.tramer is not None and sheet.tramer.known_total == 20_000
    rest = [r for r in sheet.tramer.records if r.note == "toplamdan kalan"]
    assert rest and rest[0].amount_tl == 8_000 and rest[0].year is None


def test_declared_none_only_without_any_claim() -> None:
    none = merge_facts([_tramer(TramerInfo(declared_none=True), FactSource.LISTING),
                        _tramer(TramerInfo(declared_none=True, total_tl=0), FactSource.REPORT)])
    assert none.tramer is not None and none.tramer.declared_none and none.tramer.known_total == 0
    claim = merge_facts([_tramer(TramerInfo(declared_none=True), FactSource.LISTING),
                         _tramer(TramerInfo(total_tl=21_000), FactSource.REPORT)])
    assert claim.tramer is not None and not claim.tramer.declared_none and claim.tramer.known_total == 21_000


# =========================================================================== KVKK: low-confidence text


def test_low_confidence_extract_text_is_not_stored_verbatim() -> None:
    data = sample_extract_output()
    data["aciklama"] = {"deger": "Satıcı Mehmet Bey 0532 123 45 67, kaput orijinal", "guven": 0.3}
    data["baslik"] = {"deger": "Acil satılık Corolla 0532 123 45 67", "guven": 0.4}
    data["alanlar"]["kimden"] = {"deger": "Ali Veli 0555 111 22 33", "guven": 0.2}
    raw = raw_listing_from_extract(data, source=ListingSource.USER, channel=Channel.TELEGRAM)
    low = raw.extra["dusuk_guvenli_alanlar"]
    assert raw.description is None and raw.title is None
    assert "Mehmet" not in low["aciklama"] and "0532" not in low["aciklama"]
    assert low["aciklama"].startswith("[düşük güvenli metin saklanmadı")
    assert "0532" not in low["baslik"] and "[telefon]" in low["baslik"]
    assert "0555" not in low["seller"]


def test_merge_keeps_part_status_semantics_for_note_damage() -> None:
    sheet = merge_facts(facts_from_note("sağ arka çamurluk değişen, kaput orijinal"))
    assert sheet.part_status(Part.REAR_RIGHT_FENDER) is PartStatus.REPLACED
    assert sheet.part_status(Part.HOOD) is PartStatus.ORIGINAL
