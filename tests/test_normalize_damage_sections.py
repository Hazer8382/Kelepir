"""Round 5 (listing 826, Hyundai i20): a marketplace damage section copied with the page - its legend
('Orijinal Lokal Boyalı Boyalı Değişen'), the diagram's marker letters (B / LB / D) and the explicit
lists ('Boyalı Parçalar' + part lines) - is read strictly: the legend never becomes a list header
(the fender was stored 'boyalı' AND 'değişen' while the seller wrote 'SADECE SAĞ ÖN ÇAMURLUK
BOYALI'), a lone marker or status word says nothing, every part (hood and roof too) of an explicit
list counts, and one fact per part and status is stored. Fixtures are synthetic and anonymised."""

from __future__ import annotations

from pathlib import Path

import pytest

from kelepir.config.loader import load_settings
from kelepir.core.enums import Channel, FactSource, Part, PartStatus
from kelepir.ingest.capture import parse_page_text
from kelepir.normalize.damage_text import damage_section_mentions, parse_damage_text
from kelepir.normalize.listing import normalize_listing, raw_from_text

from helpers_normalize import real_engine, sample_catalog

FIXTURES = Path(__file__).parent / "fixtures" / "ingest"
SETTINGS = load_settings()


def _statuses(text: str) -> list[tuple[Part, PartStatus]]:
    return [(m.part, m.status) for m in parse_damage_text(text)]


def test_the_legend_never_heads_the_next_part_line() -> None:
    text = "Orijinal Lokal Boyalı Boyalı Değişen\nSağ Ön Çamurluk\nSol Arka Kapı"
    assert _statuses(text) == []
    one_per_line = "Orijinal\nLokal Boyalı\nBoyalı\nDeğişen\nSağ Ön Çamurluk\nBoyalı Parçalar\nBagaj Kapağı"
    assert _statuses(one_per_line) == [(Part.TRUNK_LID, PartStatus.PAINTED)]


def test_explicit_lists_and_marker_letters() -> None:
    """The extension fixture's layout (listing-sahibinden-like.html): legend, a marker letter per
    diagram part on its own line (says nothing), then the three lists."""
    text = ("Orijinal Lokal Boyalı Boyalı Değişen\nB\nD\nLB\nB\nLokal Boyalı Parçalar\nSol Ön Çamurluk\n"
            "Boyalı Parçalar\nSağ Ön Çamurluk\nArka Tampon\nDeğişen Parçalar\nSağ Arka Kapı\n"
            "Ekspertiz raporu: Raporu indir (PDF)")
    assert _statuses(text) == [
        (Part.FRONT_LEFT_FENDER, PartStatus.LOCAL_PAINTED), (Part.FRONT_RIGHT_FENDER, PartStatus.PAINTED),
        (Part.REAR_BUMPER, PartStatus.PAINTED), (Part.REAR_RIGHT_DOOR, PartStatus.REPLACED),
    ]
    mention = damage_section_mentions(text)[0]
    assert mention.evidence == "Lokal Boyalı Parçalar: Sol Ön Çamurluk"


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("Boyalı Parçalar: Sağ Ön Çamurluk, Arka Tampon\nDeğişen Parçalar: Yok",
         [(Part.FRONT_RIGHT_FENDER, PartStatus.PAINTED), (Part.REAR_BUMPER, PartStatus.PAINTED)]),
        ("Değişen Parçalar\n-\nSağ Ön Çamurluk", []),  # an empty list ends it: the part alone says nothing
        ("Boya-Değişen\nMotor Kaputu: Orijinal\nSağ Ön Çamurluk B\nSol Arka Kapı D",
         [(Part.HOOD, PartStatus.ORIGINAL), (Part.FRONT_RIGHT_FENDER, PartStatus.PAINTED),
          (Part.REAR_LEFT_DOOR, PartStatus.REPLACED)]),
        ("Boyalı Parçalar\nMotor Kaputu", [(Part.HOOD, PartStatus.PAINTED)]),  # a listed hood counts (hides)
        # prose that starts like a list header stays with the free-text grammar
        ("Boyalı parçalar: sağ ön çamurluk ve arka tampon. Değişen yok.",
         [(Part.FRONT_RIGHT_FENDER, PartStatus.PAINTED), (Part.REAR_BUMPER, PartStatus.PAINTED)]),
        # a pasted diagram list without a section around it keeps its header reading
        ("Değişen\nSağ ön çamurluk\nBoyalı\nSol arka kapı",
         [(Part.FRONT_RIGHT_FENDER, PartStatus.REPLACED), (Part.REAR_LEFT_DOOR, PartStatus.PAINTED)]),
    ],
)
def test_section_forms(text: str, expected: list[tuple[Part, PartStatus]]) -> None:
    assert _statuses(text) == expected


def test_listing_826_capture_stores_one_painted_fender_and_nothing_replaced() -> None:
    page = parse_page_text((FIXTURES / "sahibinden_damage_legend.txt").read_text(encoding="utf-8"))
    assert page is not None and page.is_gozcu_detail
    raw = raw_from_text(page.parser_text(), channel=Channel.WATCH_FOLDER, url=page.url, page_capture=True)
    raw = raw.model_copy(update={"damage": page.damage})
    norm = normalize_listing(raw, catalog=sample_catalog(), engine=real_engine(), settings=SETTINGS,
                             current_year=2026)
    fender = [f for f in norm.facts if f.field == "damage.front_right_fender"]
    assert {f.value["status"] for f in fender} == {"painted"}, [(f.value, f.evidence) for f in fender]
    assert len(fender) == 1 and fender[0].source is FactSource.LISTING  # one fact per part and status
    assert fender[0].evidence.startswith("Sayfa boya şeması")  # the page diagram's reading is kept
    replaced = [f for f in norm.facts if f.field.startswith("damage.") and f.value.get("status") == "replaced"]
    assert replaced == []
    assert raw.price_text == "1.085.000 TL" and raw.extra["price_source"] == "page"
