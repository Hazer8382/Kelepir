"""Free-text damage parsing (kelepir.normalize.damage_text) and its use in normalize_listing.

Review B2: sided panel phrases in listing text ('sağ arka çamurluk değişen', 'sol kapılar
değişen', 'sol ön kapı boyalı') must become damage.<part> facts so the damage table can judge
them; ambiguous names resolve to nothing; questions/conditions/generic statements are ignored.
Also: roof PDR from text (hail pattern), price-status cues (peşinat/takaslı).
"""

from __future__ import annotations

import pytest

from helpers_normalize import real_engine
from kelepir.config.loader import load_models
from kelepir.config.settings import Settings
from kelepir.core.enums import Channel, FactSource, Part, PartStatus, PriceStatus
from kelepir.normalize.damage_text import LISTING_TEXT_PARTS, damage_facts_from_text, parse_damage_text
from kelepir.normalize.listing import normalize_listing, raw_from_text
from kelepir.normalize.price_status import classify_price

P = Part
S = PartStatus


def _parts(text: str, **kwargs: object) -> dict[Part, PartStatus]:
    return {m.part: m.status for m in parse_damage_text(text, **kwargs)}  # type: ignore[arg-type]


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("Sağ arka çamurluk değişen.", {P.REAR_RIGHT_FENDER: S.REPLACED}),
        ("sağ arka çamurluğu değişmiştir", {P.REAR_RIGHT_FENDER: S.REPLACED}),
        ("Sağ-arka çamurluk değişti", {P.REAR_RIGHT_FENDER: S.REPLACED}),
        ("Sol ön kapı boyalı", {P.FRONT_LEFT_DOOR: S.PAINTED}),
        ("ön sağ kapı lokal boyalı", {P.FRONT_RIGHT_DOOR: S.LOCAL_PAINTED}),
        ("sol kapılar değişen", {P.FRONT_LEFT_DOOR: S.REPLACED, P.REAR_LEFT_DOOR: S.REPLACED}),
        ("arka kapılar boyalı", {P.REAR_LEFT_DOOR: S.PAINTED, P.REAR_RIGHT_DOOR: S.PAINTED}),
        ("sağ çamurluklar macunlu", {P.FRONT_RIGHT_FENDER: S.PUTTY, P.REAR_RIGHT_FENDER: S.PUTTY}),
        ("bagaj kapağı değişen", {P.TRUNK_LID: S.REPLACED}),
        ("Sol arka çamurluk ve sağ arka kapı boyalı, değişen yok.",
         {P.REAR_LEFT_FENDER: S.PAINTED, P.REAR_RIGHT_DOOR: S.PAINTED}),
        ("sol ön kapı boyalı değil", {P.FRONT_LEFT_DOOR: S.ORIGINAL}),
        ("sağ ön çamurlukta boya ve değişen yok", {P.FRONT_RIGHT_FENDER: S.ORIGINAL}),
        ("2024'te sağ önden hafif temas: sağ ön çamurluk değişti (orijinal parça), 21.000 TL tramer.",
         {P.FRONT_RIGHT_FENDER: S.REPLACED}),
    ],
)
def test_single_statements(text: str, expected: dict[Part, PartStatus]) -> None:
    assert _parts(text) == expected


def test_lists_take_the_next_status() -> None:
    """Review B2 probe: 'Sol ön çamurluk, sol kapılar değişen, sol arka çamurluk boyalı'."""
    assert _parts("Sol ön çamurluk, sol kapılar değişen, sol arka çamurluk boyalı") == {
        P.FRONT_LEFT_FENDER: S.REPLACED,
        P.FRONT_LEFT_DOOR: S.REPLACED,
        P.REAR_LEFT_DOOR: S.REPLACED,
        P.REAR_LEFT_FENDER: S.PAINTED,
    }
    six = _parts("Sağ ön çamurluk, sağ ön kapı, sağ arka kapı, sol ön kapı, sol arka kapı, bagaj kapağı boyalı.")
    assert len(six) == 6 and set(six.values()) == {S.PAINTED}
    assert _parts("Kapılar ve çamurluklar orijinal, tavan orijinal.") == {
        **{p: S.ORIGINAL for p in (P.FRONT_LEFT_DOOR, P.FRONT_RIGHT_DOOR, P.REAR_LEFT_DOOR, P.REAR_RIGHT_DOOR,
                                   P.FRONT_LEFT_FENDER, P.FRONT_RIGHT_FENDER, P.REAR_LEFT_FENDER,
                                   P.REAR_RIGHT_FENDER)},
        P.ROOF: S.ORIGINAL,
    }


def test_headers_and_pasted_diagram_lists() -> None:
    assert _parts("Boyalı parçalar: sağ ön kapı, sol arka kapı. Kaput orijinal.") == {
        P.FRONT_RIGHT_DOOR: S.PAINTED, P.REAR_LEFT_DOOR: S.PAINTED, P.HOOD: S.ORIGINAL,
    }
    assert _parts("Değişen yok, 2 parça boyalı (sağ çamurluk, arka tampon).") == {P.REAR_BUMPER: S.PAINTED}
    pasted = "Boyalı\nSağ Ön Kapı\nBagaj Kapağı\nDeğişen\nBelirtilmemiş\nOrijinal\nSol Ön Kapı"
    assert _parts(pasted) == {P.FRONT_RIGHT_DOOR: S.PAINTED, P.TRUNK_LID: S.PAINTED, P.FRONT_LEFT_DOOR: S.ORIGINAL}


def test_carry_over_rules() -> None:
    # extra words: only a work status is carried (034: 'kapıya hafif çarpma, lokal boyandı')
    assert _parts("2023'te sol arka kapıya hafif çarpma, lokal boyandı; tramer 38.000 TL.") == {
        P.REAR_LEFT_DOOR: S.LOCAL_PAINTED
    }
    assert _parts("Sol ön kapıda çizik var, tavan orijinal") == {P.ROOF: S.ORIGINAL}
    # a sentence end and a line break stop the carry-over
    assert _parts("Sol ön kapı. Boyalı.") == {}
    assert _parts("Sağ ön çamurluk\nTavan orijinal") == {P.ROOF: S.ORIGINAL}
    assert _parts("Boyalı değil tavan.") == {P.ROOF: S.ORIGINAL}
    # a status item that talks about something else never resolves a pending part
    assert _parts("Sol ön kapı, orijinal jant") == {}
    assert _parts("Tavanda ufak göçükler oldu, boyasız göçük düzeltme ile alındı") == {P.ROOF: S.PDR}


def test_oem_part_is_not_an_original_panel() -> None:
    """'orijinal parça' = OEM part (a replaced panel may be 'orijinal parça ile değişti')."""
    assert _parts("Sağ arka çamurluk orijinal parça") == {}
    assert _parts("Sağ arka çamurluk, orijinal parça ile değişti") == {P.REAR_RIGHT_FENDER: S.REPLACED}
    assert _parts("sağ ön çamurluk değişti (orijinal yedek parça)") == {P.FRONT_RIGHT_FENDER: S.REPLACED}
    assert _parts("Sağ arka çamurluk orijinal") == {P.REAR_RIGHT_FENDER: S.ORIGINAL}


@pytest.mark.parametrize(
    "text",
    [
        "sağ çamurluk boyalı",          # front or rear? never guessed
        "arka kapı değişen",            # left or right?
        "kapı değişen",
        "2 parça lokal boya",           # no part named
        "sol ön kapı kolu değişti",     # accessory, not the panel
        "sağ ön kapısı kolu değişti",
        "sağ arka çamurluk değişmişse iade",  # condition
        "Sağ arka çamurluk değişen mi?",      # question
        "Kapı değişen araçlara dikkat",       # generic statement
        "sol ön kapı boyalı olabilir",        # hedge
    ],
)
def test_ambiguous_or_neutral_text_gives_nothing(text: str) -> None:
    assert _parts(text) == {}, text


def test_parts_filter_and_facts() -> None:
    text = "Kaput boyalı, sağ arka çamurluk değişen, sol podye işlemli"
    assert set(_parts(text, parts=LISTING_TEXT_PARTS)) == {P.REAR_RIGHT_FENDER}
    facts = damage_facts_from_text(text, source=FactSource.LISTING, parts=LISTING_TEXT_PARTS, confidence=0.9,
                                   evidence_prefix="İlan: ")
    assert len(facts) == 1 and facts[0].field == "damage.rear_right_fender"
    assert facts[0].confidence == pytest.approx(0.9) and facts[0].evidence.startswith("İlan: sağ arka çamurluk")


# --------------------------------------------------------------------------- normalize_listing

MEGANE = """SAHİBİNDEN 2021 RENAULT MEGANE 1.3 TCE EDC TOUCH
1.010.000 TL
Konya / Selçuklu
Marka\tRenault
Seri\tMegane
Model\t1.3 TCe Touch
Yıl\t2021
Yakıt Tipi\tBenzin
Vites\tOtomatik
KM\t80.000
Kasa Tipi\tSedan
Ağır Hasar Kayıtlı\tHayır
Kimden\tSahibinden
Açıklama
{desc}
"""


def _normalize(desc: str):  # type: ignore[no-untyped-def]
    raw = raw_from_text(MEGANE.format(desc=desc), channel=Channel.CLI)
    return normalize_listing(raw, catalog=load_models(), engine=real_engine(), settings=Settings(), current_year=2026)


def test_listing_text_panels_become_listing_facts() -> None:
    norm = _normalize("Sağ arka çamurluk değişen. Kaput orijinal, tavan orijinal. Tramer yok. LPG yok.")
    damage = {f.part: f for f in norm.facts if f.part is not None}
    fender = damage[P.REAR_RIGHT_FENDER]
    assert fender.value["status"] == "replaced" and fender.source is FactSource.LISTING
    assert fender.confidence == pytest.approx(0.9) and "Sağ arka çamurluk değişen" in (fender.evidence or "")
    # hood/roof come from the keyword engine (its context analysis), not from the parser
    assert damage[P.HOOD].evidence == "Kaput orijinal" and damage[P.ROOF].evidence == "tavan orijinal"


def test_listing_text_never_reads_hood_roof_or_structure() -> None:
    norm = _normalize("Tavanı boyalı araçlara dikkat edin. Sol podye işlemli araç almayın.")
    assert not any(f.part in (P.ROOF, P.HOOD, P.PODYE_LEFT) and f.value["status"] != "pdr"
                   for f in norm.facts if f.part is not None)


def test_roof_pdr_from_text_is_a_fact() -> None:
    """Golden follow-up: 'tavanda boyasız göçük düzeltme' -> roof PDR (hail F2 pattern)."""
    norm = _normalize("Tavanda boyasız göçük düzeltme yapıldı, boya yok.")
    roof = [f for f in norm.facts if f.part is P.ROOF]
    assert roof and {f.value["status"] for f in roof} == {"pdr"}
    keyword = _normalize("Tavanda boyasız göçük düzeltme var.")
    assert [h for h in keyword.keyword_hits if h.keyword_id == "tavan_pdr" and h.active]
    assert not [h for h in keyword.keyword_hits if h.group == "roof" and h.active and h.severity is not None
                and h.severity.value == "R"]
    note = _normalize("2023 dolusunda tavanda ufak göçükler oldu, boyasız göçük düzeltme ile alındı.")
    assert [f.value["status"] for f in note.facts if f.part is P.ROOF] == ["pdr"]


# --------------------------------------------------------------------------- price status cues


@pytest.mark.parametrize(
    ("price", "context", "status"),
    [
        ("390.000 TL peşin + 36 ay senet", None, PriceStatus.PESINAT),
        ("390.000 TL", "Kalanı 36 ay senetle ödenir.", PriceStatus.PESINAT),
        ("300.000 TL + takas", None, PriceStatus.TAKASLI),
        ("350.000 TL", "Takas üstü fark ödenir.", PriceStatus.TAKASLI),
        # full prices with financing / trade-in boilerplate stay cash
        ("1.150.000 TL", "%30 peşin, kalanı 12 ay vade imkanı.", PriceStatus.NAKIT),
        ("1.150.000 TL", "Takas olur, kredi imkanı mevcuttur.", PriceStatus.NAKIT),
        ("1.150.000 TL peşin", None, PriceStatus.NAKIT),
    ],
)
def test_price_status_cues(price: str, context: str | None, status: PriceStatus) -> None:
    assert classify_price(price, context=context, settings=Settings().price.model_copy(update={"band_min": 950_000, "band_max": 1_300_000, "budget_after_negotiation": 1_150_000})).status is status
