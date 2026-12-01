"""Ford 2.El and Otoshops (B2EL platform) + the shared field helpers (sources/b2el.py, ford2el.py,
otoshops.py, fieldmap.py).

Fixtures: tests/fixtures/sources/new/, fetched once on 2026-11-29 through kelepir.net.http and trimmed
(scripts/styles/photos dropped). Plates, VIN digits, dealer phones/e-mails and the visitor IP echoed
by Ford's credit iframe were replaced by fake values; fake phones '0555 000 11 22' / '05550001122'
are planted where real ones were, so the KVKK drop can be checked.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from pathlib import Path

import httpx
import pytest

from kelepir.config.settings import CorporateSourceSection, Settings
from kelepir.core.enums import FactField, FactSource, ListingSource, Part, PartStatus, PriceStatus, SellerType
from kelepir.db.connection import Database
from kelepir.ingest.links import checklist_message, parse_link
from kelepir.net.http import make_async_client
from kelepir.normalize.price_status import classify_price
from kelepir.rules.filters import check_f2
from kelepir.sources.b2el import BOLGE_PARTS, part_from_image, status_label_from_image
from kelepir.sources.base import SitemapEntry, parse_sitemap, run_source
from kelepir.sources.fieldmap import (
    LPG_FUEL,
    PartMark,
    automatic_token,
    cut_contact_block,
    dedupe_key,
    display_title,
    fuel_label,
    gearbox_label,
    has_lpg,
    mask_vin,
    merge_damage,
    parse_kz_items,
    parse_tl,
    scrub_phones,
    tramer_from_items,
)
from kelepir.sources.ford2el import Ford2ElSource
from kelepir.sources.otoshops import OtoshopsSource, legal_facts, tramer_facts
from kelepir.sources.registry import build_source

NEW = Path(__file__).resolve().parent / "fixtures" / "sources" / "new"
SETTINGS = CorporateSourceSection(sitemap_url="https://example.invalid/sitemap.xml")
FORD_MEGANE = "https://www.fordikinciel.com/renault-megane-15_blue_dci_icon-2022-sedan-dizel-araba-151376"
FORD_CLIO = "https://www.fordikinciel.com/renault-clio-13_tce_icon_edc-2020-hatchback_5_kapi-benzin-araba-149694"
OTO_CLIO = "https://www.otoshops.com/renault-clio-10_tce_joy_x_tronic_90hp-2021-ikinci-el-araba-31076"
OTO_MEGANE = "https://www.otoshops.com/renault-megane-sedan_15_dci_touch_edc_110hp-2019-ikinci-el-araba-31044"
OTO_SITEMAP = "https://www.otoshops.com/sitemap-araclar.xml"
FAKE_PHONES = ("05550001122", "0555 000 11 22", "0555 000 33 44")
ALL_PARTS_13 = {Part.HOOD, Part.ROOF, Part.TRUNK_LID, Part.FRONT_BUMPER, Part.REAR_BUMPER, Part.FRONT_LEFT_FENDER,
                Part.FRONT_RIGHT_FENDER, Part.REAR_LEFT_FENDER, Part.REAR_RIGHT_FENDER, Part.FRONT_LEFT_DOOR,
                Part.FRONT_RIGHT_DOOR, Part.REAR_LEFT_DOOR, Part.REAR_RIGHT_DOOR}


def _read(name: str) -> str:
    return (NEW / name).read_text(encoding="utf-8")


def _facts(listing, field: FactField) -> list:  # noqa: ANN001
    return [f for f in listing.facts if f.field == field.value]


def _statuses(listing) -> dict[Part, PartStatus]:  # noqa: ANN001
    return {d.part: d.status for d in listing.damage}


def _assert_no_personal_data(listing) -> None:  # noqa: ANN001
    dump = listing.model_dump_json()
    for secret in (*FAKE_PHONES, "example.invalid", "203.0.113.7", "TEST01", "TEST02", "kocfinans"):
        assert secret not in dump, secret


# --------------------------------------------------------------------------- Ford 2.El


def test_ford_megane_detail() -> None:
    listing = Ford2ElSource(SETTINGS).parse_detail(_read("ford2el_detail_megane.html"), FORD_MEGANE)
    assert listing is not None
    assert (listing.source, listing.source_listing_id, listing.seller_type) == (
        ListingSource.FORD2EL, "151376", SellerType.CORPORATE_FIXED)
    assert listing.title == "RENAULT MEGANE 1.5 Blue DCI Icon"
    assert listing.price_text == "1.480.000 TL"
    assert listing.fields == {
        "make": "RENAULT", "model": "MEGANE", "version": "1.5 Blue DCI Icon", "year": "2022", "km": "111564",
        "gearbox": "Yarı Otomatik", "fuel": "Dizel", "body": "Sedan", "color": "Gri", "plate": "27TST101",
        "city": "Bursa", "engine_power": "114 hp", "engine_volume": "1461 cc", "warranty": "Yok",
        "seller": "OTOKOÇ BURSA (Ford 2.El yetkili satıcı)",
    }
    # No EDC token in '1.5 Blue DCI Icon': the label stays, normalize.gearbox decides via models.yaml.
    assert listing.extra["dealer"] == "OTOKOÇ BURSA" and listing.extra["arac_tip"] == "Binek"
    assert listing.extra["dedupe_key"] == "plaka:27TST101"
    assert "vin_mask" not in listing.extra  # the site shows 'VF1R*************': no usable tail
    assert _statuses(listing) == dict.fromkeys(ALL_PARTS_13, PartStatus.ORIGINAL)
    assert all(d.source is FactSource.CORPORATE_JSON for d in listing.damage)
    assert _facts(listing, FactField.TRAMER) == []  # Ford 2.El shows no tramer: stays unknown
    _assert_no_personal_data(listing)


def test_ford_clio_paint_status_plus_minor_marks() -> None:
    listing = Ford2ElSource(SETTINGS).parse_detail(_read("ford2el_detail_clio.html"), FORD_CLIO)
    assert listing is not None and listing.source_listing_id == "149694"
    assert listing.price_text == "1.230.000 TL" and listing.fields["km"] == "49059"
    assert (listing.fields["version"], listing.fields["gearbox"]) == ("1.3 TCE ICON EDC", "Otomatik")
    assert listing.fields["body"] == "Hatchback 5 Kapı" and listing.fields["city"] == "Manisa"
    statuses = _statuses(listing)
    assert statuses.pop(Part.FRONT_LEFT_FENDER) is PartStatus.PAINTED
    assert set(statuses.values()) == {PartStatus.ORIGINAL}  # 'Orjinal' + 'Çizik'/'Hasarlı' marks stay original
    note = _facts(listing, FactField.NOTE)[0].value
    assert note.startswith("Ford 2.El ekspertiz küçük hasarlar:")
    assert "Sağ ön çamurluk: hasarlı" in note and "Motor kaputu: çizik" in note and "Sol ön kapı: hasarlı" in note
    _assert_no_personal_data(listing)


def test_ford_semi_automatic_label_with_edc_token() -> None:
    html = _read("ford2el_detail_clio.html").replace("Otomatik", "Yarı Otomatik")
    listing = Ford2ElSource(SETTINGS).parse_detail(html, FORD_CLIO)
    assert listing.fields["gearbox"] == "Otomatik"  # EDC in the version text
    assert listing.extra["gearbox_label"] == "Yarı Otomatik"


def test_ford_lpg_fuel_and_commercial_usage_note() -> None:
    html = _read("ford2el_detail_megane.html").replace("Dizel", "LPG & Benzin").replace(">Binek<", ">Ticari<")
    listing = Ford2ElSource(SETTINGS).parse_detail(html, FORD_MEGANE.replace("-dizel-", "-benzin_lpg-"))
    assert listing.fields["fuel"] == LPG_FUEL and listing.extra["fuel_label"] == "LPG & Benzin"
    assert listing.extra["slug_fuel"] == "benzin_lpg"
    assert any("araç tipi 'Ticari'" in f.value for f in _facts(listing, FactField.NOTE))


def test_ford_fallbacks_kaporta_list_and_region_table() -> None:
    html = _read("ford2el_detail_clio.html")
    expected = _statuses(Ford2ElSource(SETTINGS).parse_detail(html, FORD_CLIO))
    without_table = re.sub(r'<div class="ekpertizBolgeId[^"]*"[^>]*>[^<]*</div>', "", html)
    assert _statuses(Ford2ElSource(SETTINGS).parse_detail(without_table, FORD_CLIO)) == expected
    nameless = re.sub(r'data-bolgeadi="[^"]*"', 'data-bolgeadi=""', html)
    listing = Ford2ElSource(SETTINGS).parse_detail(nameless, FORD_CLIO)
    assert _statuses(listing) == expected  # region ids alone map to the same parts (BOLGE_PARTS)
    assert listing.damage[0].evidence.startswith("Ford 2.El ekspertiz: Bölge ")


def test_ford_sitemap_prefilter() -> None:
    source = Ford2ElSource(SETTINGS)
    entries = parse_sitemap(_read("ford2el_sitemap.xml"))
    details = [e for e in entries if source.is_detail_url(e.url)]
    assert len(entries) == 16 and len(details) == 11  # home, city/dealer pages, a price list, a category
    skipped = {e.url.rsplit("/", 1)[1]: source.skip_reason(source.slug_info(e.url)) for e in details
               if not source.prefilter(e)}
    assert skipped == {
        "citroen-berlingo-15_bluehdi-2024-panel_van-dizel-araba-151593": "hafif ticari / binek dışı kasa",
        "citroen-berlingo-15_bluehdi_feel_bold-2024-combi_camli-dizel-araba-150252": "hafif ticari / binek dışı kasa",
        "fiat-ducato-115_m-2021-tek_kabin_pick_up-dizel-araba-150618": "hafif ticari / binek dışı kasa",
        "byd-atto_2-boost-2025-suv-elektrik-araba-150913": "kapsam dışı yakıt",
        "citroen-c4-14_i_sx-2006-hatchback_5_kapi-benzin-araba-148563": "eski model yılı",
    }
    lpg = next(e for e in details if "-benzin_lpg-" in e.url)
    assert source.prefilter(lpg)  # LPG is fetched: F4 rejects it visibly (Elenenler page)
    assert not source.prefilter(SitemapEntry(url="https://www.fordikinciel.com/traktor-x-2020-sedan-dizel-araba-1"))
    assert source.prefilter(SitemapEntry(url="https://www.fordikinciel.com/renault-x-2020-tarim-dizel-araba-1"))
    assert source.prefilter(SitemapEntry(url="https://www.fordikinciel.com/konya"))  # not a detail URL


def test_ford_url_rules() -> None:
    source = Ford2ElSource(SETTINGS)
    second_shape = "https://www.fordikinciel.com/renault-megane-15_blue_dci_icon-2022-ikinci-el-araba-151376"
    assert source.is_detail_url(FORD_MEGANE) and source.is_detail_url(second_shape)
    info = source.slug_info(second_shape)
    assert (info.listing_id, info.year, info.make, info.body, info.fuel) == ("151376", 2022, "renault", None, None)
    info = source.slug_info(FORD_CLIO)
    assert (info.body, info.fuel, info.slug) == ("hatchback_5_kapi", "benzin", "renault-clio-13_tce_icon_edc")
    for url in ("https://www.fordikinciel.com/konya", "https://www.fordikinciel.com/araba-fiyatlari?bitisFiyat=250000",
                FORD_MEGANE + "?kmBaslangic=1", "https://m.fordikinciel.com/renault-x-2020-sedan-dizel-araba-1"):
        assert not source.is_detail_url(url), url
    assert source.is_allowed_url("https://www.fordikinciel.com/sitemap.xml") and source.is_allowed_url(FORD_MEGANE)
    for url in ("https://www.fordikinciel.com/arama?q=clio", FORD_MEGANE + "?kmBaslangic=1",
                "https://www.fordikinciel.com/renault-x-yazdir-2020-sedan-dizel-araba-1",
                "https://www.fordikinciel.com/arac-karsilastir?id=1", "https://www.fordikinciel.com/konya",
                "https://www.sahibinden.com/ilan/renault-megane-1", "https://fordweb.b2el.net/AracEkspertizResim.aspx"):
        assert not source.is_allowed_url(url), url


async def test_ford_refuses_disallowed_urls_without_requesting() -> None:
    seen: list[str] = []
    transport = httpx.MockTransport(lambda r: seen.append(str(r.url)) or httpx.Response(200, text="x"))
    async with make_async_client(transport_inner=transport, min_interval_s=0) as client:
        source = Ford2ElSource(SETTINGS)
        for url in ("https://www.fordikinciel.com/arama", FORD_MEGANE + "?garanti=1", "https://www.arabam.com/ilan/1"):
            with pytest.raises(Exception, match="izin verilmeyen"):
                await source.fetch_detail(client, url)
    assert seen == []


# --------------------------------------------------------------------------- Otoshops


def test_otoshops_hatchback_detail() -> None:
    listing = OtoshopsSource(SETTINGS).parse_detail(_read("otoshops_detail_clio_hatchback.html"), OTO_CLIO)
    assert listing is not None
    assert (listing.source, listing.source_listing_id) == (ListingSource.OTOSHOPS, "31076")
    assert listing.title == "Renault Clio 1.0 Tce Joy X-Tronic 90HP" and listing.price_text == "1.020.000 TL"
    assert listing.fields == {
        "make": "Renault", "model": "Clio", "version": "1.0 Tce Joy X-Tronic 90HP", "year": "2021", "km": "103000",
        "gearbox": "Otomatik", "fuel": "Benzin", "body": "Hatchback", "plate": "41TST201", "city": "Kocaeli",
        "district": "İzmit", "engine_power": "90 hp", "engine_volume": "999 cc", "drive": "Önden Çekiş",
        "seller": "Otoshops Dede Otomotiv (Otoshops yetkili satıcı)",
    }
    painted = {Part.HOOD, Part.FRONT_RIGHT_FENDER, Part.REAR_RIGHT_FENDER, Part.FRONT_RIGHT_DOOR, Part.REAR_RIGHT_DOOR}
    assert _statuses(listing) == {p: PartStatus.PAINTED if p in painted else PartStatus.ORIGINAL for p in ALL_PARTS_13}
    tramer = _facts(listing, FactField.TRAMER)
    assert len(tramer) == 1 and tramer[0].value["declared_none"] is True  # 'HASAR KAYDI YOKTUR.'
    assert "sorgu 16.11.2026" in tramer[0].evidence
    assert _facts(listing, FactField.LEGAL) == []  # 'haciz / rehin bulunmamaktadır'
    assert listing.extra["kasa_tipi_id"] == "11" and listing.extra["stock_status"] == "STOKTA"
    assert listing.extra["vin_mask"] == "**************743" and listing.extra["tramer_sorgu_tarihi"] == "16.11.2026"
    assert listing.extra["dedupe_key"] == "plaka:41TST201"
    _assert_no_personal_data(listing)


def test_otoshops_sedan_itemised_tramer() -> None:
    listing = OtoshopsSource(SETTINGS).parse_detail(_read("otoshops_detail_megane_sedan.html"), OTO_MEGANE)
    assert listing.source_listing_id == "31044" and listing.price_text == "1.165.000 TL"
    assert listing.fields["version"] == "Sedan 1.5 Dci Touch Edc 110HP" and listing.fields["km"] == "199850"
    statuses = _statuses(listing)
    assert statuses[Part.FRONT_RIGHT_DOOR] is PartStatus.LOCAL_PAINTED  # 'Yarım Boyalı'
    assert statuses[Part.REAR_LEFT_FENDER] is PartStatus.PAINTED and statuses[Part.HOOD] is PartStatus.ORIGINAL
    tramer = _facts(listing, FactField.TRAMER)[0].value
    assert [(r["amount_tl"], r["year"], r["month"]) for r in tramer["records"]] == [
        (0, 2024, 11), (7080, 2024, 6), (81397, 2024, 1), (11310, 2024, 1), (12485, 2021, 3)]
    assert tramer["records"][0]["note"] == "bedelsiz" and tramer["total_tl"] == 112272
    _assert_no_personal_data(listing)


def test_otoshops_region_table_matches_part_images_on_both_bodies() -> None:
    for name, url in (("otoshops_detail_clio_hatchback.html", OTO_CLIO), ("otoshops_detail_megane_sedan.html", OTO_MEGANE)):
        html = _read(name)
        expected = _statuses(OtoshopsSource(SETTINGS).parse_detail(html, url))
        no_images = re.sub(r'<img id="[^"]*_Parca_\d+"[^>]*>', "", html)
        assert _statuses(OtoshopsSource(SETTINGS).parse_detail(no_images, url)) == expected, name
    assert part_from_image("http://otoshops.com/B2ELResim/AracEkspertizBolge/3/Sag_on_camurluk_405_90_64_110.png") \
        is Part.FRONT_RIGHT_FENDER is BOLGE_PARTS[3]
    assert part_from_image("/AracEkspertizBolge/6/On_kaput_182_82_146_137.png?id=1") is Part.HOOD is BOLGE_PARTS[4]
    assert status_label_from_image("/images/ekspertiz/EkspertizDurum/yarim_boyali.png?id=1") == "Yarım Boyalı"
    assert status_label_from_image("images/ekspertiz/EkspertizDurum/iyi.png") == "Orjinal"
    assert status_label_from_image("other.png") is None


def test_otoshops_hidden_price_is_unknown_not_rejected(settings: Settings) -> None:
    html = (_read("otoshops_detail_clio_hatchback.html").replace('data-price="1020000"', 'data-price="0"')
            .replace("1.020.000,00", "0,00").replace('data-situation="STOKTA" data-price="0"',
                                                     'data-situation="REZERVE" data-price="0"'))
    listing = OtoshopsSource(SETTINGS).parse_detail(html, OTO_CLIO)
    assert listing.price_text == "Fiyat gizli" and listing.extra["price_hidden"] is True
    assert "price_tl" not in listing.extra
    # 'REZERVE' is a flag the pipeline turns into "ALINIR blocked + 'Araç hâlâ satışta mı?'" (no extra note).
    assert listing.extra["reserved"] is True and listing.extra["sold"] is False
    assert not any("REZERVE" in f.value for f in _facts(listing, FactField.NOTE))
    price = classify_price(listing.price_text, settings=settings.price)
    assert price.status is PriceStatus.BELIRSIZ and price.cash is None
    f2 = check_f2(price, settings)
    assert f2.passed and f2.questions[0].code == "soru_nakit_fiyat"  # asks, never an F2 reject


def test_otoshops_lien_and_tramer_variants() -> None:
    legal = legal_facts("01.11.2026", "Bu araç üzerinde rehin bulunmaktadır")
    assert legal[0].value == "Bu araç üzerinde rehin bulunmaktadır (Otoshops kaydı, sorgu 01.11.2026)"
    assert legal_facts(None, "Bu araç üzerinde haciz / rehin bulunmamaktadır") == []
    assert legal_facts(None, "Rehin yok") == [] and legal_facts(None, "Sorgulanamadı") == []  # none / unknown
    mixed = legal_facts("01.11.2026", "Bu araç üzerinde rehin bulunmaktadır, haciz yoktur")
    assert len(mixed) == 1 and mixed[0].field == FactField.LEGAL.value  # the stated lien wins
    assert len(legal_facts(None, "Haciz var")) == 1
    facts, notes = tramer_facts("30.07.2026", "09.09.2023 ERP-Carpma 11.100,00 TL")  # 2022 Corolla 30289 (research)
    assert facts[0].value["records"] == [{"amount_tl": 11100, "year": 2023, "month": 9, "note": "ERP-Carpma"}]
    assert facts[0].value["total_tl"] == 11100 and notes == []
    facts, notes = tramer_facts(None, "Sorgulanamadı")
    assert facts == [] and notes == ["Otoshops tramer: bilgi anlaşılamadı: Sorgulanamadı"]
    assert tramer_facts(None, "TRAMER YOK")[0][0].value["declared_none"] is True
    facts, notes = tramer_facts(None, "Tramer: 0 TL")  # no claim line: unknown, never assumed zero
    assert facts == [] and "anlaşılamadı" in notes[0]


def test_otoshops_url_rules() -> None:
    source = OtoshopsSource(SETTINGS)
    assert source.request_timeout_s == 90.0
    assert source.is_detail_url(OTO_CLIO) and not source.is_detail_url(OTO_CLIO + "?p=2")
    assert source.is_allowed_url(OTO_SITEMAP) and source.is_allowed_url(OTO_CLIO)
    for url in (OTO_CLIO + "?p=2", "https://www.otoshops.com/tum-arabalar?q=clio", "https://www.otoshops.com/renault-clio",
                "https://www.otoshops.com/clio-yazdir-2021-ikinci-el-araba-1", "https://www.otoshops.com/makale/x",
                "https://file.otoshops.net/Documents/x.jpg"):
        assert not source.is_allowed_url(url), url
    entries = parse_sitemap(_read("otoshops_sitemap.xml"))
    assert len(entries) == 7
    assert [e.url.rsplit("-", 1)[1] for e in entries if not source.prefilter(e)] == ["30794"]  # 2009 Transporter


class Site:
    def __init__(self) -> None:
        self.routes: dict[str, Callable[[httpx.Request], httpx.Response]] = {}
        self.requests: list[httpx.Request] = []

    def handler(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        route = self.routes.get(str(request.url))
        return route(request) if route else httpx.Response(404)


async def _no_sleep(_seconds: float) -> None:
    return None


async def test_otoshops_run_source_end_to_end(db: Database) -> None:
    site = Site()
    site.routes[OTO_SITEMAP] = lambda _r: httpx.Response(200, text=_read("otoshops_sitemap.xml"))
    site.routes[OTO_CLIO] = lambda _r: httpx.Response(200, text=_read("otoshops_detail_clio_hatchback.html"))
    site.routes[OTO_MEGANE] = lambda _r: httpx.Response(200, text=_read("otoshops_detail_megane_sedan.html"))
    section = CorporateSourceSection(sitemap_url=OTO_SITEMAP, max_details_per_run=10, delay_s=0)
    async with make_async_client(transport_inner=httpx.MockTransport(site.handler), min_interval_s=0) as client:
        result = await run_source(OtoshopsSource(section, sleep=_no_sleep), db=db, client=client)
    assert result.baseline and result.discovered == 7 and result.skipped == 1
    assert [listing.source_listing_id for listing in result.listings] == ["31076", "31044"]
    assert len(result.gone) == 4 and result.errors == [] and result.requests == 7
    assert all(listing.extra["baseline"] is True for listing in result.listings)
    assert site.requests[0].extensions["timeout"]["read"] == 90.0  # slow sitemap: longer timeout
    assert all("?" not in str(r.url) for r in site.requests)  # robots.txt '*?*'


async def test_redirects_are_followed_only_to_allowed_urls(db: Database) -> None:
    site = Site()
    second_shape = "https://www.fordikinciel.com/renault-megane-15_blue_dci_icon-2022-ikinci-el-araba-151376"
    site.routes[second_shape] = lambda _r: httpx.Response(301, headers={"Location": FORD_MEGANE})
    site.routes[FORD_MEGANE] = lambda _r: httpx.Response(200, text=_read("ford2el_detail_megane.html"))
    # A sold car sent to a search URL: robots.txt '*?*' -> the target must never be requested.
    site.routes[OTO_CLIO] = lambda _r: httpx.Response(302, headers={"Location": "/tum-arabalar?q=renault-clio"})
    site.routes[OTO_SITEMAP] = lambda _r: httpx.Response(301, headers={"Location": "/sitemap.aspx?tip=arac"})
    section = CorporateSourceSection(sitemap_url=OTO_SITEMAP, delay_s=0)
    async with make_async_client(transport_inner=httpx.MockTransport(site.handler), min_interval_s=0) as client:
        listing = await Ford2ElSource(SETTINGS, sleep=_no_sleep).fetch_detail(client, second_shape)
        assert listing is not None and listing.source_listing_id == "151376"  # allowed hop: followed
        assert (await OtoshopsSource(SETTINGS, sleep=_no_sleep).fetch_outcome(client, OTO_CLIO)).status == "gone"
        result = await run_source(OtoshopsSource(section, sleep=_no_sleep), db=db, client=client)
    assert "liste alınamadı" in result.errors[0] and "301" in result.errors[0]
    assert [str(r.url) for r in site.requests] == [second_shape, FORD_MEGANE, OTO_CLIO, OTO_SITEMAP]
    assert all("?" not in str(r.url) for r in site.requests)


def test_registry_builds_b2el_sources(settings: Settings) -> None:
    ford = build_source("ford2el", settings)
    otoshops = build_source(ListingSource.OTOSHOPS, settings)
    assert isinstance(ford, Ford2ElSource) and ford.settings.sitemap_url == "https://www.fordikinciel.com/sitemap.xml"
    assert isinstance(otoshops, OtoshopsSource) and otoshops.settings.sitemap_url.endswith("/sitemap-araclar.xml")
    assert ford.settings.interval_min == otoshops.settings.interval_min == 240  # research polling budget: 4 h
    assert {"fordikinciel.com", "otoshops.com"} <= set(settings.http.corporate_domains)


# --------------------------------------------------------------------------- user-sent links


def test_links_to_the_new_sites() -> None:
    ford = parse_link(FORD_MEGANE + "?utm_source=x#foto")
    assert (ford.kind, ford.source, ford.listing_id, ford.fetchable) == ("corporate", ListingSource.FORD2EL, "151376",
                                                                         True)
    assert ford.url == FORD_MEGANE  # query and fragment dropped before any fetch
    assert ford.slug_words[:3] == ["renault", "megane", "15"]
    oto = parse_link(OTO_CLIO + "?p=1")
    assert (oto.source, oto.listing_id, oto.fetchable, oto.url) == (ListingSource.OTOSHOPS, "31076", True, OTO_CLIO)
    assert parse_link("https://www.fordikinciel.com/konya").fetchable is False
    assert parse_link("https://www.fordikinciel.com/arama-renault-x-2020-sedan-dizel-araba-1").fetchable is False
    assert parse_link("https://www.otoshops.com/renault-clio").fetchable is False
    assert "çekip analiz" in checklist_message(oto, None, None)
    assert "fordikinciel.com" in checklist_message(parse_link("https://example.com/x"), None, None)


# --------------------------------------------------------------------------- shared helpers (fieldmap)


@pytest.mark.parametrize(
    ("value", "amount"),
    [("1.165.000,00", 1_165_000), ("1.480.000", 1_480_000), ("₺ 970.000", 970_000), ("1080000", 1_080_000),
     ("1480000,00", 1_480_000), ("0,00", 0), ("51343TL", 51_343), ("111.564 Km", 111_564), ("1.461 (cc)", 1461),
     ("yok", None), (None, None), ("", None), (970000, 970_000)],
)
def test_parse_tl(value: object, amount: int | None) -> None:
    assert parse_tl(value) == amount


@pytest.mark.parametrize(
    ("label", "version", "expected"),
    [("Düz", "SEDAN EASY 1.3 M.JET 95 E6D", "Manuel"), ("DÜZ VİTES", None, "Manuel"),
     ("Yarı Otomatik", "1.3 TCE ICON EDC", "Otomatik"), ("Yarı Otomatik", "1.5 Blue DCI Icon", "Yarı Otomatik"),
     ("Otomatik", "1.0 Tce Joy X-Tronic 90HP", "Otomatik"), ("Manuel", None, "Manuel"), (None, "EDC", None)],
)
def test_gearbox_label(label: str | None, version: str | None, expected: str | None) -> None:
    assert gearbox_label(label, version) == expected


def test_automatic_tokens_need_whole_words() -> None:
    assert automatic_token("1.6 M.JET 130 DCT") == "DCT" and automatic_token("1.4 MPI 100 JUMP 6AT") == "6AT"
    assert automatic_token("2.0 TDI DSG") == "DSG" and automatic_token("1.8 Hybrid e-CVT") == "e-CVT"
    assert automatic_token("STATION WAGON", "LAUREATE") is None and automatic_token("mesaj at") is None
    assert automatic_token("1.4 MPI AT") == "AT"


@pytest.mark.parametrize(
    ("value", "slug", "expected"),
    [("Benzin& LPG", None, LPG_FUEL), ("Benzin + LPG", None, LPG_FUEL), (None, "benzin_lpg", LPG_FUEL),
     ("Benzin", "benzin_lpg", LPG_FUEL), ("LPG", None, LPG_FUEL), ("Benzin", None, "Benzin"), (None, "dizel", "Dizel"),
     (None, "benzin_hibrit", "Hibrit (Benzin)"), (None, None, None)],
)
def test_fuel_label(value: str | None, slug: str | None, expected: str | None) -> None:
    assert fuel_label(value, slug) == expected


def test_lpg_detection_is_word_based() -> None:
    assert has_lpg("benzin_lpg") and has_lpg("Benzin& LPG") and not has_lpg("Alpgaz") and not has_lpg(None)


def test_kvkk_helpers() -> None:
    note = ("HASAR KAYDI: YOK\n\nKREDİ KARTI İLE ...\n\nSATIŞ DEPARTMANI İLETİŞİM\nTEST PERSONEL : 0555 000 11 22\n"
            "KREDİ TAHSİS UZMANI\nÖRNEK KİŞİ : 05550003344")
    head = cut_contact_block(note)
    assert "TEST PERSONEL" not in head and "ÖRNEK" not in head and head.startswith("HASAR KAYDI: YOK")
    scrubbed = scrub_phones("Ara: 0530 000 00 01, 05300000002, (530) 000 00 03, 3320000004; fiyat 1.080.000 TL")
    assert re.sub(r"[^\d]", "", scrubbed) == "1080000"  # every phone gone, the price kept
    assert scrub_phones("KZ2: 06.06.2024 7.080 TL") == "KZ2: 06.06.2024 7.080 TL"
    assert mask_vin("NM4TST0000U000460") == "**************460"
    assert mask_vin("***********654158") == "**************158"
    assert mask_vin("VF1R*************") is None and mask_vin(None) is None and mask_vin("AB") is None


def test_dedupe_key_and_display_title() -> None:
    assert dedupe_key(plate="27 TST 025", make="Renault") == "plaka:27TST025"
    assert dedupe_key(make="Renault", model="Taliant", year="2024", km=99942, price=970000) == \
        "arac:renault|taliant|2024|99942|970000"
    assert dedupe_key(make="Renault") is None
    assert display_title("FIAT") == "Fiat" and display_title("GRI (KURSUN)") == "Gri (kursun)"
    assert display_title("İZMİR") == "İzmir" and display_title("otoshops dede otomotiv") == "Otoshops Dede Otomotiv"
    assert display_title(None) is None


def test_kz_lines() -> None:
    items = parse_kz_items("10.11.2026\nKZ1: 06.11.2024  BEDELSİZ\nKZ2: 06.06.2024  7.080 TL\nKZ3: 20.01.2024 81.397 TL")
    assert [(i.index, i.year, i.month, i.amount_tl, i.free) for i in items] == [
        (1, 2024, 11, 0, True), (2, 2024, 6, 7080, False), (3, 2024, 1, 81397, False)]  # the query date is no claim
    one_line = parse_kz_items("KZ1: 18/03/2024 Carpma KZ2: 19/02/2024 ERP-Carpma 51343TL")
    assert [(i.kind, i.amount_tl) for i in one_line] == [("Carpma", None), ("ERP-Carpma", 51343)]
    assert one_line[0].summary() == "KZ1 18.03.2024 Carpma"


def test_tramer_from_items_rules() -> None:
    items = parse_kz_items("KZ1: 19/09/2023 Carpisma 4400TL")
    info, notes = tramer_from_items(items, total_tl=4400)
    assert info.total_tl == 4400 and info.records[0].amount_tl == 4400 and notes == []
    info, notes = tramer_from_items(items, total_tl=5000)  # lines do not add up: the stated total wins
    assert info.total_tl == 5000 and info.records == [] and "tutmuyor" in notes[0]
    unknown = parse_kz_items("KZ1: 18/03/2024 Carpma\nKZ2: 02/04/2024 7.000 TL")
    info, notes = tramer_from_items(unknown)
    assert info is None and notes == ["KZ1 18.03.2024 Carpma: tutar yazılmamış"]  # never a partial total
    info, notes = tramer_from_items(unknown[:1], total_tl=0)
    assert info.total_tl == 0 and info.known_total == 0 and len(notes) == 1
    assert tramer_from_items([], declared_none=True)[0].declared_none is True
    assert tramer_from_items([]) == (None, [])


def test_merge_damage_rules() -> None:
    marks = [
        PartMark(part=Part.HOOD, part_text="ön kaput", status_text="Orjinal"),
        PartMark(part=Part.HOOD, part_text="ön kaput", status_text="Çizik"),
        PartMark(part=Part.ROOF, part_text="tavan", status_text="Boyalı"),
        PartMark(part=Part.ROOF, part_text="tavan", status_text="Değişen"),  # worst wins
        PartMark(part=Part.TRUNK_LID, part_text="bagaj", status_text="Belirtilmemiş"),  # unknown, never original
        PartMark(part=None, part_text="sol tavan sütunu", status_text="Boyalı"),
        PartMark(part=Part.FRONT_BUMPER, part_text="ön tampon", status_text="kod 9"),
    ]
    damage, notes = merge_damage(marks, source_label="Test")
    assert {d.part: d.status for d in damage} == {Part.HOOD: PartStatus.ORIGINAL, Part.ROOF: PartStatus.REPLACED}
    assert notes == ["Test ekspertiz küçük hasarlar: Motor kaputu: çizik",
                     "Test ekspertiz (eşlenemeyen): sol tavan sütunu: Boyalı (parça eşlenemedi); Ön tampon: kod 9"]
