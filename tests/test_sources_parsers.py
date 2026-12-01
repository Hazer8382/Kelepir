"""Corporate source parsers against trimmed real pages (tests/fixtures/sources/, 2026-11-29).

Personal data in the fixtures is fake; a planted staff GSM / advisor name checks the KVKK drop.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from kelepir.config.settings import CorporateSourceSection
from kelepir.core.enums import Channel, FactField, FactSource, ListingSource, Part, PartStatus, SellerType, Visibility
from kelepir.sources.base import (
    SitemapEntry,
    find_car_ld,
    parse_json_ld_blocks,
    parse_lastmod,
    parse_sitemap,
    trailing_number,
)
from kelepir.sources.otokoc import (
    OtokocSource,
    extract_json_after,
    micro_damage_notes,
    parse_damage_summary,
    parse_diagram_labels,
    parse_flight_data,
    unmapped_work_notes,
)
from kelepir.sources.parts import is_micro_damage, part_from_label, status_from_label
from kelepir.sources.renew import (
    RenewSource,
    car_fingerprint,
    cars_from_context,
    detail_url,
    pagination,
    parse_remix_context,
    to_raw_listing,
)
from kelepir.sources.toyota import ToyotaSource, parse_data_divs, parse_json_ld

FIXTURES = Path(__file__).resolve().parent / "fixtures" / "sources"
SETTINGS = CorporateSourceSection(sitemap_url="https://example.invalid/sitemap.xml")
FAKE_GSM = "05550001122"
TOYOTA_URL = ("https://www.toyota.com.tr/ikinci-el/arac-detay.toyota-corolla-2019-sedan-otomatik-hibrit-"
              "b2b319cf-d672-4c5e-bd9e-3942fc058543")
OTOKOC_URL = "https://www.otokocikinciel.com/ilan/vasita-sedan-fiat-egea-fiat-egea-16-mjet-120-hp-urban-dct-75261"
RENEW_URL = "https://renewturkiye.com/ilan/renault-megane-sedan-1.3-tce-touch-edc-365453"


def _read(name: str) -> str:
    return (FIXTURES / name).read_text(encoding="utf-8")


def _facts(listing, field: FactField) -> list:  # noqa: ANN001
    return [f for f in listing.facts if f.field == field.value]


# --------------------------------------------------------------------------- sitemaps


def test_parse_real_sitemaps() -> None:
    renew = parse_sitemap(_read("renew_sitemap.xml"))
    assert len(renew) == 8 and renew[0].url == RENEW_URL
    assert renew[0].lastmod is not None and renew[0].lastmod.isoformat() == "2026-11-29T00:00:00+03:00"
    toyota = parse_sitemap(_read("toyota_sitemap.xml"))
    assert len(toyota) == 8 and all(e.lastmod for e in toyota)
    otokoc = parse_sitemap(_read("otokoc_sitemap.xml"))
    assert len(otokoc) == 6  # the duplicated 75261 entry appears once
    assert all(e.lastmod is None and e.kind == "url" for e in otokoc)


def test_parse_sitemap_index_and_malformed_xml() -> None:
    index = parse_sitemap('<?xml version="1.0"?><sitemapindex xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">'
                          "<sitemap><loc>https://x.example/a.xml</loc><lastmod>2026-11-28T10:00:00Z</lastmod></sitemap>"
                          "</sitemapindex>")
    assert index == [SitemapEntry(url="https://x.example/a.xml", lastmod=parse_lastmod("2026-11-28T10:00:00Z"),
                                  kind="sitemap")]
    assert index[0].lastmod.hour == 13  # UTC -> Istanbul
    broken = parse_sitemap("<urlset><url><loc>https://x.example/ilan/a-1</loc><lastmod>2026-11-01</lastmod></url>"
                           "<url><loc>https://x.example/ilan/b-2?a=1&amp;b=2</loc></url><url><broken")
    assert [e.url for e in broken] == ["https://x.example/ilan/a-1", "https://x.example/ilan/b-2?a=1&b=2"]


@pytest.mark.parametrize(("value", "iso"), [("2026-11-25", "2026-11-25T00:00:00+03:00"),
                                            ("2026-11-25T08:00:00+03:00", "2026-11-25T08:00:00+03:00"),
                                            ("garbage", None), (None, None), ("", None)])
def test_parse_lastmod(value: str | None, iso: str | None) -> None:
    parsed = parse_lastmod(value)
    assert (parsed.isoformat() if parsed else None) == iso


def test_entry_version_and_trailing_number() -> None:
    assert SitemapEntry(url="u", fingerprint="fp:1").version == "fp:1"
    assert SitemapEntry(url="u", lastmod=parse_lastmod("2026-11-25")).version.startswith("2026-11-25T00:00:00")
    assert SitemapEntry(url="u").version is None
    assert trailing_number(OTOKOC_URL) == 75261
    assert trailing_number("https://x.example/ilan/") is None


# --------------------------------------------------------------------------- Renew


def test_renew_list_page_cars() -> None:
    ctx = parse_remix_context(_read("renew_list.html"))
    assert ctx is not None
    cars = cars_from_context(ctx)
    assert [c["id"] for c in cars] == ["365454", "365453", "365449"]
    assert pagination(ctx) == (1, 43)
    assert detail_url(cars[1]) == RENEW_URL
    assert detail_url(cars[0]) == "https://renewturkiye.com/ilan/toyota-corolla-1.8-hybrid-dream-x-pack-e-cvt-365454"


def test_renew_listing_mapping_and_kvkk() -> None:
    cars = cars_from_context(parse_remix_context(_read("renew_list.html")))
    listing = to_raw_listing(cars[1], RENEW_URL)
    assert listing is not None
    assert (listing.source, listing.source_listing_id, listing.visibility, listing.channel, listing.seller_type) == (
        ListingSource.RENEW, "365453", Visibility.FULL_INVENTORY, Channel.CORPORATE, SellerType.CORPORATE_FIXED)
    assert listing.title == "Renault Megane Sedan 1.3 TCe Touch EDC"
    assert listing.price_text == "1.310.000 TL"
    assert listing.fields == {
        "make": "Renault", "model": "Megane", "version": "Sedan 1.3 TCe Touch EDC", "year": "2023", "km": "122282",
        "gearbox": "Otomatik", "fuel": "Benzin", "body": "Sedan", "color": "Beyaz", "city": "İstanbul",
        "district": "Bağcılar", "plate": "06TST101", "seller": "Renew (yetkili satıcı)", "warranty": "12 ay",
    }
    assert listing.extra["vin_mask"] == "VF1TEST0000******"  # serial part hidden (KVKK)
    dump = listing.model_dump_json()
    for secret in (FAKE_GSM, "02120000000", "ÖRNEK MH.", "undefined***", "0000000"):
        assert secret not in dump, secret
    # 4 claims but no amount: unknown amount, never 'no tramer'
    assert _facts(listing, FactField.TRAMER) == []
    assert [f.value for f in _facts(listing, FactField.NOTE)] == ["Renew: 4 hasar kaydı var, tutarı belirtilmemiş"]
    # eksper codes from the site's JS enum (tests/test_sources_renew_list.py has the full table)
    statuses = {d.part: d.status for d in listing.damage}
    assert statuses[Part.FRONT_LEFT_FENDER] is PartStatus.REPLACED and statuses[Part.HOOD] is PartStatus.ORIGINAL
    assert statuses[Part.REAR_LEFT_FENDER] is PartStatus.LOCAL_PAINTED


def test_renew_tramer_legal_and_report() -> None:
    cars = cars_from_context(parse_remix_context(_read("renew_list.html")))
    listing = to_raw_listing(cars[2], "https://renewturkiye.com/ilan/renault-megane-sedan-1.5-bluedci-joy-365449")
    tramer = _facts(listing, FactField.TRAMER)
    assert tramer[0].value["total_tl"] == 81330 and tramer[0].source is FactSource.CORPORATE_JSON
    assert [f.value for f in _facts(listing, FactField.LEGAL)] == ["rehinli (Renew kaydı)"]
    report = _facts(listing, FactField.EKSPERTIZ)[0]
    assert report.value["present"] is True and report.evidence.endswith("ekspertiz.pdf")
    assert listing.extra["ekspertiz_url"].startswith("https://cdn.zugo.live/")
    hood = next(d for d in listing.damage if d.part is Part.HOOD)
    assert hood.status is PartStatus.LOCAL_PAINTED and "Motor kaputu=8" in (hood.evidence or "")


def test_renew_declared_no_claims_and_missing_data() -> None:
    car = {"id": "1", "marka": "Renault", "model": "Clio", "hasaradedi": "0", "hasartutari": "0", "satisfiyati": 1000000}
    listing = to_raw_listing(car, "https://renewturkiye.com/ilan/renault-clio-1")
    assert _facts(listing, FactField.TRAMER)[0].value["declared_none"] is True
    assert to_raw_listing({"marka": "Renault"}, "u") is None  # no id
    assert to_raw_listing({"id": "5"}, "u") is None  # no make


def test_renew_detail_page() -> None:
    source = RenewSource(SETTINGS)
    listing = source.parse_detail(_read("renew_detail.html"), RENEW_URL)
    assert listing is not None and listing.source_listing_id == "365453"
    assert listing.fields["km"] == "122282" and listing.fields["city"] == "İstanbul"
    assert listing.extra["dealer"] == "Örnek Otomotiv A.Ş."
    assert FAKE_GSM not in listing.model_dump_json()
    assert source.parse_detail(_read("renew_detail.html"), "https://renewturkiye.com/ilan/x-999") is None
    assert source.parse_detail("<html>no data</html>", RENEW_URL) is None


def test_renew_detail_url_rules() -> None:
    source = RenewSource(SETTINGS)
    assert source.is_detail_url(RENEW_URL)
    assert not source.is_detail_url("https://renewturkiye.com/otomobil/renault")
    assert not source.is_detail_url("https://www.sahibinden.com/ilan/renault-megane-365453")
    assert source.list_page_url(1) == "https://renewturkiye.com/otomobil?sort=priceasc"
    assert source.list_page_url(2).endswith("?sort=priceasc&page=2")


def test_renew_fingerprint_changes_with_price() -> None:
    car = cars_from_context(parse_remix_context(_read("renew_list.html")))[1]
    changed = {**car, "satisfiyati": 1_250_000}
    assert car_fingerprint(car) == car_fingerprint(dict(car))
    assert car_fingerprint(car) != car_fingerprint(changed)
    assert car_fingerprint(car) == car_fingerprint({**car, "photos": []})  # photos do not matter


# --------------------------------------------------------------------------- Toyota


def test_toyota_detail_from_hidden_state() -> None:
    html = _read("toyota_detail.html")
    assert parse_json_ld(html) == []  # observed: no JSON-LD on detail pages
    assert len(parse_data_divs(html)) == 1
    listing = ToyotaSource(SETTINGS).parse_detail(html, TOYOTA_URL)
    assert listing is not None
    assert listing.source is ListingSource.TOYOTA
    assert listing.source_listing_id == "b2b319cf-d672-4c5e-bd9e-3942fc058543"
    assert listing.title == "Toyota Corolla 1.8 Hybrid Passion X-Pack E-CVT 122HP"
    assert listing.price_text == "1.665.000 TL"
    assert listing.fields["km"] == "76000" and listing.fields["year"] == "2019"
    assert listing.fields["first_reg_year"] == "2019" and listing.fields["city"] == "Elazığ"
    assert listing.fields["gearbox"] == "Otomatik" and listing.fields["fuel"] == "Hibrit Benzin"
    assert listing.fields["plate"] == "23TST123" and listing.fields["warranty"] == "Driveline 6"
    assert listing.extra["katashiki"] == "ZWE211L-DEXGBW" and listing.extra["gearbox_code"] == "AT"
    assert listing.extra["ekspertiz_url"].startswith("https://ekspertiz.toyota.com.tr/")
    assert _facts(listing, FactField.EKSPERTIZ)
    dump = listing.model_dump_json()
    assert '"*****00000"' not in dump  # engine number dropped (KVKK)
    assert "04240000000" not in dump and "test@example.invalid" not in dump  # dealer contact dropped


def test_toyota_json_ld_fallback_and_rules() -> None:
    html = ('<script type="application/ld+json">{"@context":"https://schema.org","@type":"Car","name":"Toyota C-HR",'
            '"brand":{"@type":"Brand","name":"Toyota"},"model":"C-HR","vehicleModelDate":"2021",'
            '"mileageFromOdometer":{"@type":"QuantitativeValue","value":34000,"unitCode":"KMT"},'
            '"offers":{"@type":"Offer","price":"2235000","priceCurrency":"TRY"}}</script>')
    source = ToyotaSource(SETTINGS)
    listing = source.parse_detail(html, TOYOTA_URL)
    assert listing is not None and listing.price_text == "2.235.000 TL" and listing.fields["km"] == "34000"
    assert source.parse_detail("<html></html>", TOYOTA_URL) is None
    assert source.is_detail_url(TOYOTA_URL)
    assert not source.is_detail_url("https://www.toyota.com.tr/api/vehicles/b2b319cf-d672-4c5e-bd9e-3942fc058543")
    entries = parse_sitemap(_read("toyota_sitemap.xml"))
    kept = [e.url.split("arac-detay.")[1][:30] for e in entries if source.prefilter(e)]
    assert len(kept) == 7 and not any("manuel" in k for k in kept)


# --------------------------------------------------------------------------- Otokoç


def test_otokoc_detail_page() -> None:
    listing = OtokocSource(SETTINGS).parse_detail(_read("otokoc_detail.html"), OTOKOC_URL)
    assert listing is not None
    assert (listing.source, listing.source_listing_id) == (ListingSource.OTOKOC, "75261")
    assert listing.title == "FIAT EGEA 1.6 MJET 120 HP URBAN DCT"
    assert listing.price_text == "870.000 TL"
    assert listing.fields["version"] == "1.6 MJET 120 HP URBAN DCT"  # gearbox 'DCT' kept for F3
    assert listing.fields["plate"] == "55TST183" and listing.fields["km"] == "151270"
    assert (listing.fields["city"], listing.fields["district"]) == ("Samsun", "Tekkeköy")
    assert listing.fields["listing_date"] == "2026-11-11" and listing.fields["year"] == "2017"
    statuses = {d.part: d.status for d in listing.damage}
    assert statuses == {Part.ROOF: PartStatus.PAINTED, Part.FRONT_LEFT_FENDER: PartStatus.PAINTED,
                        Part.REAR_LEFT_FENDER: PartStatus.PAINTED, Part.FRONT_LEFT_DOOR: PartStatus.PAINTED,
                        Part.REAR_LEFT_DOOR: PartStatus.PAINTED}
    assert Part.HOOD not in statuses  # 'Belirtilmemiş' stays unknown, never original
    assert all(d.source is FactSource.CORPORATE_JSON for d in listing.damage)
    note = _facts(listing, FactField.NOTE)[0].value
    assert "Tavan: göçük, dolu hasarı" in note and "Sol Tavan Sütunu: göçük" in note
    dump = listing.model_dump_json()
    assert "Test Personel" not in dump  # advisor name (KVKK)
    assert listing.extra["branch"] == "Otokoç 2. El Samsun Tekkeköy Şubesi"


def test_otokoc_building_blocks() -> None:
    html = _read("otokoc_detail.html")
    flight = parse_flight_data(html)
    assert '"appearances":' in flight
    appearances = extract_json_after(flight, '"appearances":')
    assert isinstance(appearances, list) and len(appearances) == 15
    summary = parse_damage_summary(appearances)
    assert {(d.part, d.status) for d in summary} == {
        (Part.ROOF, PartStatus.PAINTED), (Part.REAR_LEFT_DOOR, PartStatus.PAINTED),
        (Part.REAR_LEFT_FENDER, PartStatus.PAINTED), (Part.FRONT_LEFT_FENDER, PartStatus.PAINTED),
        (Part.FRONT_LEFT_DOOR, PartStatus.PAINTED)}
    diagram = parse_diagram_labels(html)
    assert len(diagram) == 5 and all(d.status is PartStatus.PAINTED for d in diagram)
    assert micro_damage_notes(appearances)[0] == "Tavan: göçük, dolu hasarı"
    assert extract_json_after('x "k": {broken "k": [1, 2]', '"k":') == [1, 2]
    assert extract_json_after("nothing here", '"k":') is None


def test_otokoc_damage_summary_variants() -> None:
    data = [
        {"partNameTR": "Motor Kaputu", "damageNameTR": "Lokal Boyalı", "microDamage": False},
        {"partNameTR": "Motor Kaputu", "damageNameTR": "Değişmiş", "microDamage": False},  # worst wins
        {"partName": "SağÖnÇamurluk", "damageName": "Boyanmış"},
        {"partNameEN": "Right Back Door", "damageNameEN": "Changed"},
        {"partNameTR": "Tavan", "damageNameTR": "Göçük", "microDamage": True},
        {"partNameTR": "Bagaj Kaputu", "damageNameTR": "Belirtilmemiş", "microDamage": False},
        {"partNameTR": "SolTavanSütunu", "damageNameTR": "Boyalı", "microDamage": False},
        "garbage",
    ]
    summary = {d.part: d.status for d in parse_damage_summary(data)}  # type: ignore[arg-type]
    assert summary == {Part.HOOD: PartStatus.REPLACED, Part.FRONT_RIGHT_FENDER: PartStatus.PAINTED,
                       Part.REAR_RIGHT_DOOR: PartStatus.REPLACED}
    assert unmapped_work_notes(data) == ["Otokoç ekspertiz: Sol Tavan Sütunu boyalı (parça eşlenemedi)"]  # type: ignore[arg-type]
    assert parse_damage_summary([]) == []


def test_otokoc_prefilter_and_rules() -> None:
    source = OtokocSource(SETTINGS)
    entries = parse_sitemap(_read("otokoc_sitemap.xml"))
    skipped = [e.url.rsplit("/", 1)[1][:20] for e in entries if not source.prefilter(e)]
    assert skipped == ["vasita-kombi-fiat-fi", "vasita-camlivan-fiat"]
    assert source.is_detail_url(OTOKOC_URL)
    assert not source.is_detail_url("https://www.otokocikinciel.com/api/adverts/75261")
    assert source.parse_detail("<html></html>", OTOKOC_URL) is None


# --------------------------------------------------------------------------- shared helpers


@pytest.mark.parametrize(
    ("label", "part"),
    [("Sağ Ön Kapı", Part.FRONT_RIGHT_DOOR), ("SağÖnKapı", Part.FRONT_RIGHT_DOOR), ("ÖnTampon", Part.FRONT_BUMPER),
     ("Car Top", Part.ROOF), ("Left Front Mudguard", Part.FRONT_LEFT_FENDER), ("Bagaj Kaputu", Part.TRUNK_LID),
     ("Motor Kaputu", Part.HOOD), ("SAĞ ARKA ÇAMURLUK", Part.REAR_RIGHT_FENDER), ("SolTavanSütunu", None),
     ("", None), (None, None)],
)
def test_part_labels(label: str | None, part: Part | None) -> None:
    assert part_from_label(label) is part


@pytest.mark.parametrize(
    ("label", "status"),
    [("Orijinal", PartStatus.ORIGINAL), ("Boyalı", PartStatus.PAINTED), ("Boyanmış", PartStatus.PAINTED),
     ("Lokal Boyalı", PartStatus.LOCAL_PAINTED), ("Değişen", PartStatus.REPLACED), ("Değişmiş", PartStatus.REPLACED),
     ("Sökülüp Takılmış", PartStatus.REMOVED_REFITTED), ("Belirtilmemiş", PartStatus.UNKNOWN), ("Göçük", None)],
)
def test_status_labels(label: str, status: PartStatus | None) -> None:
    assert status_from_label(label) is status


def test_micro_damage_labels() -> None:
    assert is_micro_damage("Dolu Hasarı") and is_micro_damage("Çizik") and not is_micro_damage("Boyalı")


def test_json_ld_helpers() -> None:
    blocks = parse_json_ld_blocks(_read("otokoc_detail.html"))
    car = find_car_ld(blocks)
    assert car is not None and car["@type"] == "Car"
    assert parse_json_ld_blocks('<script type="application/ld+json">{bad json</script>') == []
    graph = parse_json_ld_blocks('<script type="application/ld+json">{"@graph": [{"@type": "Vehicle", "name": "x"}]}'
                                 "</script>")
    assert find_car_ld(graph) == {"@type": "Vehicle", "name": "x"}
