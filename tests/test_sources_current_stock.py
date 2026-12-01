"""Current stock, photos, links, dates, descriptions, daily re-checks (user requests 2026-11-30).

- every corporate source stores car photos in ``RawListing.extra['photos']`` (absolute, main first,
  max 8, no logos / placeholders / diagrams / other cars) and the canonical detail URL in ``url``;
- listing dates where the source shows one (Otokoç), descriptions where it has free text;
- ``run_source``: first-run budget until the current stock is ingested, parser-upgrade re-read,
  delivery in batches (URLs marked only after delivery), daily re-check of interesting listings,
  removed / listed listing ids.

All HTTP goes through kelepir.net.http with an httpx.MockTransport (no network).
"""

from __future__ import annotations

import asyncio
import re
from collections.abc import Callable
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest

from helpers_normalize import real_engine
from kelepir.config.loader import load_models
from kelepir.config.settings import CorporateSourceSection, Settings
from kelepir.core.enums import ListingSource, Severity, Visibility
from kelepir.core.models import Listing
from kelepir.core.timeutil import to_db, tr_tz
from kelepir.db import repo
from kelepir.db.connection import Database
from kelepir.net.http import make_async_client
from kelepir.normalize.listing import normalize_listing
from kelepir.sources import base
from kelepir.sources.base import (
    FIRST_RUN_BUDGET,
    clean_description,
    iso_date,
    link_source_url,
    load_known_urls,
    run_source,
)
from kelepir.sources.ford2el import Ford2ElSource, ekspertiz_note
from kelepir.sources.intercity import IntercitySource
from kelepir.sources.nissan_nic import NissanNicSource
from kelepir.sources.otokoc import OtokocSource, advert_note
from kelepir.sources.otoshops import OtoshopsSource, availability, description_text
from kelepir.sources.photos import MAX_PHOTOS, absolute_photo_url, is_car_photo, photo_list
from kelepir.sources.renew import RenewSource, cars_from_context, parse_remix_context, to_raw_listing
from kelepir.sources.toyota import ToyotaSource

FIXTURES = Path(__file__).resolve().parent / "fixtures" / "sources"
NEW = FIXTURES / "new"
OTOKOC_SITEMAP = "https://www.otokocikinciel.com/sitemap/adverts.xml"
OTOKOC_DETAIL = re.compile(r"^https://www\.otokocikinciel\.com/ilan/.+-(\d+)$")
OTOKOC_75261 = "https://www.otokocikinciel.com/ilan/vasita-sedan-fiat-egea-fiat-egea-16-mjet-120-hp-urban-dct-75261"
OTOKOC_75227 = ("https://www.otokocikinciel.com/ilan/vasita-vagon-renault-clio-hasar-kayitsiz-dizel-otomatik-icon-"
                "clio-75227")
OTOKOC_75393 = ("https://www.otokocikinciel.com/ilan/vasita-hatchback-volkswagen-golf-volkswagen-golf-16-tdi-bmt-115-"
                "ps-comfortline-dsg-75393")
OTOKOC_75200 = ("https://www.otokocikinciel.com/ilan/vasita-suv-kia-sportage-yetkili-servis-bakimli-sahibinden-"
                "hasarsiz-kia-sportage-4x4-75200")
FORD_CLIO = "https://www.fordikinciel.com/renault-clio-13_tce_icon_edc-2020-hatchback_5_kapi-benzin-araba-149694"
FORD_MEGANE = "https://www.fordikinciel.com/renault-megane-15_blue_dci_icon-2022-sedan-dizel-araba-151376"
OTO_CLIO = "https://www.otoshops.com/renault-clio-10_tce_joy_x_tronic_90hp-2021-ikinci-el-araba-31076"
OTO_MEGANE = "https://www.otoshops.com/renault-megane-sedan_15_dci_touch_edc_110hp-2019-ikinci-el-araba-31044"
TOYOTA_URL = ("https://www.toyota.com.tr/ikinci-el/arac-detay.toyota-corolla-2019-sedan-otomatik-hibrit-"
              "b2b319cf-d672-4c5e-bd9e-3942fc058543")
NISSAN_TALIANT = "https://ikinciel.nissan.com.tr/ikinci-el-detay/renault-taliant-1.0-turbo-joy-356841"
T0 = datetime(2026, 11, 30, 22, 0, tzinfo=tr_tz())
SECTION = CorporateSourceSection(sitemap_url="https://example.invalid/sitemap.xml", delay_s=0)


def _read(path: Path) -> str:
    return path.read_text(encoding="utf-8")


class Site:
    """Tiny fake web server: routes by full URL; records every request it receives."""

    def __init__(self) -> None:
        self.routes: dict[str, Callable[[httpx.Request], httpx.Response]] = {}
        self.fallback: Callable[[httpx.Request], httpx.Response] | None = None
        self.requests: list[str] = []

    def handler(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(str(request.url))
        route = self.routes.get(str(request.url))
        if route is not None:
            return route(request)
        if self.fallback is not None:
            return self.fallback(request)
        return httpx.Response(404)


async def _no_sleep(_seconds: float) -> None:
    return None


def _client(site: Site) -> httpx.AsyncClient:
    return make_async_client(transport_inner=httpx.MockTransport(site.handler), min_interval_s=0)


def _otokoc_site(*, drop: tuple[str, ...] = (), extra: tuple[str, ...] = (), detail: str | None = None) -> Site:
    site = Site()
    sitemap = _read(FIXTURES / "otokoc_sitemap.xml")
    for url in drop:
        sitemap = sitemap.replace(f"<url><loc>{url}</loc></url>", "")
    sitemap = sitemap.replace("</urlset>", "".join(f"<url><loc>{u}</loc></url>" for u in extra) + "</urlset>")
    site.routes[OTOKOC_SITEMAP] = lambda _r: httpx.Response(200, text=sitemap)
    body = detail or _read(FIXTURES / "otokoc_detail.html")
    site.fallback = lambda r: (httpx.Response(200, text=body) if OTOKOC_DETAIL.match(str(r.url))
                               else httpx.Response(404))
    return site


def _otokoc(budget: int = 20, **kwargs: object) -> OtokocSource:
    section = CorporateSourceSection(sitemap_url=OTOKOC_SITEMAP, max_details_per_run=budget, delay_s=0)
    return OtokocSource(section, sleep=_no_sleep, **kwargs)  # type: ignore[arg-type]


def _ids(result) -> list[str]:  # noqa: ANN001
    return [listing.source_listing_id for listing in result.listings]


async def _store(db: Database, result) -> dict[str, int]:  # noqa: ANN001
    """What the pipeline does for corporate rows: upsert + link the sitemap URL."""
    ids: dict[str, int] = {}
    for listing in result.listings:
        lid = await repo.upsert_listing(db, Listing(source=listing.source, source_listing_id=listing.source_listing_id,
                                                    visibility=Visibility.FULL_INVENTORY, url=listing.url))
        await link_source_url(db, listing.source, listing.extra["source_url"], lid)
        ids[listing.source_listing_id] = lid
    return ids


async def _verdict(db: Database, listing_id: int, category: str | None, *, rule_row: int | None = None,
                   at: datetime = T0) -> None:
    await db.execute("INSERT INTO evaluation (listing_id, stage, category, rule_row, created_at) "
                     "VALUES (?, 'quick', ?, ?, ?)", (listing_id, category, rule_row, to_db(at)))


# =========================================================================== photos (pure)


def test_photo_list_keeps_car_photos_only() -> None:
    urls = [
        "//cdn.example.invalid/a/1_Kucuk.jpg",
        "https://www.otoshops.com/https://file.otoshops.net/Documents//VehicleAdvertImage/1/x_7_Buyuk.jpg",
        "/Content/images/no-image460.jpg",
        "https://site.example/assets/img/nissan-logo.png",
        "https://site.example/assets/img/slider1280.jpg",
        "https://site.example/images/ekspertiz/EkspertizDurum/iyi.png",
        "http://otoshops.com/B2ELResim/AracEkspertizBolge/3/Sag_on_camurluk_405_90_64_110.png",
        "https://image5.sahibinden.com/photos/x.jpg",
        "https://cdn.example.invalid/a/1_Buyuk.jpg",
        "data:image/png;base64,AAAA",
        "https://cdn.example.invalid/doc.pdf",
        "https://cdn.example.invalid/staff/avatar_12.jpg",
        "https://intercity2.com/images/common/thumbnail-placeholder.jpg",
        None, 42, "",
    ]
    assert photo_list(urls, base="https://site.example") == [
        "https://cdn.example.invalid/a/1_Buyuk.jpg",  # largest size, first position kept
        "https://file.otoshops.net/Documents//VehicleAdvertImage/1/x_7_Buyuk.jpg",  # doubled prefix repaired
    ]
    assert len(photo_list([f"https://c.example/p{i}.jpg" for i in range(20)])) == MAX_PHOTOS == 8
    assert photo_list(["https://c.example/car/450x/a.webp", "https://c.example/car/640x/a.webp"]) == [
        "https://c.example/car/640x/a.webp"]
    # Live Nissan NIC: the full-size gallery original beats the card's mnresize/900 copy.
    original = "https://gpp.mncdn.com/File/AracHavuzDosya/54/A/B.jpeg"
    assert photo_list([original, "https://gpp.mncdn.com/mnresize/900/-/File/AracHavuzDosya/54/A/B.jpeg"]) == [original]
    assert photo_list(["https://gpp.mncdn.com/mnresize/300/-/File/AracHavuzDosya/54/A/B.jpeg", original]) == [original]
    assert absolute_photo_url("relative/p.jpg") is None
    assert absolute_photo_url("/p.jpg", base="https://x.example/a/b") == "https://x.example/p.jpg"
    assert absolute_photo_url("https:\\/\\/x.example\\/p.jpg") == "https://x.example/p.jpg"
    assert not is_car_photo("https://www.arabam.com/a.jpg") and is_car_photo("https://cdn.example/used-car/a.jpg")


# =========================================================================== photos + links per source


def test_renew_photos_and_link_from_the_list_fixture() -> None:
    cars = cars_from_context(parse_remix_context(_read(FIXTURES / "renew_list.html")))
    url = "https://renewturkiye.com/ilan/toyota-corolla-1.8-hybrid-dream-x-pack-e-cvt-365454"
    listing = to_raw_listing(cars[0], url)
    assert listing.url == url and listing.extra["photos"] == [
        "https://cdn.example.invalid/renew/365454/1.jpg", "https://cdn.example.invalid/renew/365454/2.jpg"]
    assert "photo_urls" not in listing.extra


def test_toyota_photos_in_sequence_order() -> None:
    listing = ToyotaSource(SECTION).parse_detail(_read(FIXTURES / "toyota_detail.html"), TOYOTA_URL)
    assert listing.url == TOYOTA_URL and listing.extra["photos"] == ["https://cdn.example.invalid/toyota/1.JPEG"]
    from kelepir.sources.toyota import vehicle_photos
    images = [{"sequence": 3, "url": "//c.example/3.JPEG"}, {"sequence": 1, "url": "//c.example/1.JPEG"},
              {"sequence": 2, "url": "//c.example/2.JPEG"}, "junk"]
    assert vehicle_photos({"images": images}) == ["https://c.example/1.JPEG", "https://c.example/2.JPEG",
                                                  "https://c.example/3.JPEG"]


async def test_toyota_incomplete_pages_stay_in_the_backlog(db: Database) -> None:
    sitemap_url = "https://www.toyota.com.tr/sitemap-cars.xml"
    sitemap = (f'<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9"><url><loc>{TOYOTA_URL}</loc>'
               "<lastmod>2026-11-27</lastmod></url></urlset>")
    ld_only = ('<script type="application/ld+json">{"@context":"https://schema.org","@type":"Car","name":"Toyota '
               'Corolla","brand":{"@type":"Brand","name":"Toyota"},"model":"Corolla","vehicleModelDate":"2019",'
               '"image":["https://used-car-publisher.toyota-europe.com/images/a.JPEG"],'
               '"offers":{"@type":"Offer","price":"1665000","priceCurrency":"TRY"}}</script>')
    pages = {"body": "<html>bakım</html>"}
    site = Site()
    site.routes[sitemap_url] = lambda _r: httpx.Response(200, text=sitemap)
    site.routes[TOYOTA_URL] = lambda _r: httpx.Response(200, text=pages["body"])
    section = CorporateSourceSection(sitemap_url=sitemap_url, delay_s=0)
    async with _client(site) as client:
        empty = await run_source(ToyotaSource(section, sleep=_no_sleep), db=db, client=client, at=T0)
        assert empty.listings == [] and "araç verisi olmadan" in empty.errors[0] and empty.backlog == 1
        pages["body"] = ld_only
        partial = await run_source(ToyotaSource(section, sleep=_no_sleep), db=db, client=client,
                                   at=T0 + timedelta(hours=4))
        assert _ids(partial) == ["b2b319cf-d672-4c5e-bd9e-3942fc058543"] and partial.backlog == 1  # re-read later
        assert partial.listings[0].extra["eksik_sayfa"] is True and partial.listings[0].extra["photos"]
        pages["body"] = _read(FIXTURES / "toyota_detail.html")
        full = await run_source(ToyotaSource(section, sleep=_no_sleep), db=db, client=client,
                                at=T0 + timedelta(hours=8))
    assert full.backlog == 0 and full.listings[0].fields["plate"] == "23TST123"
    assert full.listings[0].extra["discovery"] == "backlog" and "eksik_sayfa" not in full.listings[0].extra


def test_otokoc_photos_date_and_reserved_flag() -> None:
    html = _read(FIXTURES / "otokoc_detail.html")
    listing = OtokocSource(SECTION).parse_detail(html, OTOKOC_75261)
    assert listing.url == OTOKOC_75261
    assert listing.extra["photos"] == ["https://cdn.example.invalid/otokoc/1.webp",
                                       "https://cdn.example.invalid/otokoc/2.webp"]  # damage photos are not car photos
    assert listing.fields["listing_date"] == "2026-11-11"
    assert listing.extra["reserved"] is False
    placeholder = re.sub(r'(\\"advertDate\\":\\")[^\\"]+', r"\g<1>0001-01-01T00:00:00", html)
    assert placeholder != html
    assert OtokocSource(SECTION).parse_detail(placeholder, OTOKOC_75261).fields.get("listing_date") in (None, "2026-11-11")


def test_ford_gallery_photos_only_of_this_car_and_ekspertiz_note() -> None:
    clio = Ford2ElSource(SECTION).parse_detail(_read(NEW / "ford2el_detail_clio.html"), FORD_CLIO)
    assert clio.url == FORD_CLIO and clio.extra["photos"] == [
        "https://www.fordikinciel.com/B2ELResim/AracResim2El/149694/30bfc2f4-5953-49bb-b33e-5c2d1978f4f9_Buyuk.jpg",
        "https://www.fordikinciel.com/B2ELResim/AracResim2El/149694/5fbda055-98fd-42f8-99ad-2ac156234c43_Buyuk.jpg",
    ]  # '_Kucuk' thumbnails and the JSON-LD '_Orta' are the same photos; similar cars never taken
    assert clio.description is None  # 'Ekspertiz Açıklama' = '0'
    megane = Ford2ElSource(SECTION).parse_detail(_read(NEW / "ford2el_detail_megane.html"), FORD_MEGANE)
    assert megane.description == "1 ADET BEDELSİZ TRAMER"
    assert megane.extra["photos"][0].endswith("/AracResim2El/151376/646cb042-ead6-4787-b0fc-450f0be72d45_Orta.jpg")
    assert ekspertiz_note('<h5 class="ekspertiz-sabit-metin">Ekspertiz Açıklama</h5> - </div>') is None


def test_otoshops_gallery_flags_and_description() -> None:
    html = _read(NEW / "otoshops_detail_clio_hatchback.html")
    listing = OtoshopsSource(SECTION).parse_detail(html, OTO_CLIO)
    assert listing.url == OTO_CLIO and listing.extra["photos"] == [
        "https://file.otoshops.net/Documents//VehicleAdvertImage/31076/"
        "3c3e64e0a1b2c3d4e5ff1db4644dfe8bfb1611202603083672000_7_Buyuk.jpg",
        "https://file.otoshops.net/Documents//VehicleAdvertImage/31076/"
        "57affa6def8c445987b6a84d24b9e5951210202602100587455_8_Buyuk.jpg",
    ]  # the 30969 image (another car) is dropped
    assert listing.extra["reserved"] is False and listing.extra["sold"] is False and listing.description is None
    megane = OtoshopsSource(SECTION).parse_detail(_read(NEW / "otoshops_detail_megane_sedan.html"), OTO_MEGANE)
    assert megane.extra["photos"] == ["https://file.otoshops.net/Documents//VehicleAdvertImage/31044/"
                                      "1608bcf372bf4c2aa6e1d473d23689a21011202605290960329_7_Buyuk.jpg"]
    tab = ('<div class="Aciklama" id="tab-2"><h2>AÇIKLAMA</h2><p>Araç bakımlıdır.<br/>Detay için arayın: '
           '0532 111 22 33</p><p>Takas olur.</p></div><div class="EkspertizMob" id="tab-3">')
    described = OtoshopsSource(SECTION).parse_detail(html.replace('<div class="EkspertizMob" id="tab-3">', tab, 1),
                                                     OTO_CLIO)
    assert described.description == "Araç bakımlıdır.\nTakas olur."  # the phone line is dropped (KVKK)
    assert description_text("<div id='x'></div>") is None
    assert availability("REZERVE") == (True, False) and availability("SATILDI") == (False, True)
    assert availability("STOKTA") == (False, False) and availability(None) == (None, None)


def test_nissan_gallery_photos_skip_the_logo() -> None:
    html = _read(NEW / "nissan_nic_detail_taliant.html")
    listing = NissanNicSource(SECTION).parse_detail(html, NISSAN_TALIANT)
    photos = listing.extra["photos"]
    assert listing.url == NISSAN_TALIANT and len(photos) == 8
    assert photos[0] == ("https://gpp.mncdn.com/File/AracHavuzDosya/54/CBC90EA1-BA5F-4F33-85CC-E50A3BBCB402/"
                         "2224B3DC-56D2-448D-B348-ECBA5CFDAE42.jpeg")
    assert not any("logo" in p for p in photos)


@pytest.mark.parametrize(
    ("cls", "url"),
    [
        (RenewSource, "https://gpp.mncdn.com/mnresize/480/-/File/AracHavuzDosya/1/AA/BB.jpg"),
        (ToyotaSource, "https://used-car-publisher.toyota-europe.com/images/1ac9db0c_4a2be498.JPEG"),
        (OtokocSource, "https://2el-cdn.otokoc.com.tr/otokoc2el/car/450x/otokocikinciel_d5492de7.webp"),
        (Ford2ElSource, "https://www.fordikinciel.com/B2ELResim/AracResim2El/151564/87e2f33d_Buyuk.jpg"),
        (OtoshopsSource, "https://file.otoshops.net/Documents//VehicleAdvertImage/30785/54ad9812_17_Buyuk.jpg"),
        (IntercitySource, "https://intercity2.com/arac-resimleri/34ABC123_on_382dab_big.jpg"),
        (NissanNicSource, "https://gpp.mncdn.com/File/AracHavuzDosya/54/CBC90EA1/2224B3DC.jpeg"),
    ],
)
def test_each_sources_photo_hosts_cover_its_live_photo_urls(cls: type, url: str) -> None:
    """The pipeline downloads photos only from hosts the source declares (live URLs, 2026-11-30)."""
    from urllib.parse import urlsplit

    def covered(link: str) -> bool:
        host = urlsplit(link).hostname or ""
        hosts = (*cls.allowed_domains, *cls.extra_document_hosts, *cls.photo_hosts)
        return any(host == h or host.endswith("." + h) for h in hosts)

    assert covered(url) and photo_list([url]) == [url]
    assert not covered("https://img.example.net/x.jpg") and not covered("https://image5.sahibinden.com/x.jpg")


def test_intercity_search_row_has_the_front_photo() -> None:
    import json
    row = json.loads(_read(NEW / "intercity_search_page1.json"))["results"][0]
    from kelepir.sources.intercity import photo_urls
    assert photo_urls(row) == ["https://intercity2.com/arac-resimleri/34TST100_on_test_big.jpg"]
    assert photo_urls({"resim": "../../etc/passwd", "resimler": ["a b.jpg", "x.exe"]}) == []


# =========================================================================== dates, descriptions


@pytest.mark.parametrize(
    ("value", "expected"),
    [("2026-10-21T09:53:25.8553748", "2026-10-21"), ("21.10.2026", "2026-10-21"), ("0001-01-01T00:00:00", None),
     ("2026-02-30", None), ("", None), (None, None), ("yarın", None)],
)
def test_iso_date(value: object, expected: str | None) -> None:
    assert iso_date(value) == expected


def test_clean_description_drops_phone_lines_and_blank_lines() -> None:
    text = "Araç sorunsuz.\r\n\r\n  Ahmet Bey: 0555 000 11 22  \nTakas &amp; kredi olur."
    assert clean_description(text) == "Araç sorunsuz.\nTakas & kredi olur."
    assert clean_description("   ") is None and clean_description(None) is None
    assert len(clean_description("a" * 9000) or "") == base.MAX_DESCRIPTION_CHARS


def test_otokoc_advert_note_only_from_the_advert_itself() -> None:
    own = '"additionalNote":"Bakımları yetkili serviste.\\nSatış danışmanı: 0532 000 11 22","adverter":{}'
    assert advert_note(own + ',"similarVehicles":[]') == "Bakımları yetkili serviste.\nSatış danışmanı: 0532 000 11 22"
    assert advert_note('"similarVehicles":[{"additionalNote":"başka araç"}]') is None
    assert advert_note('"additionalNote":""') is None
    listing = OtokocSource(SECTION).parse_detail(
        _read(FIXTURES / "otokoc_detail.html").replace('"gtmPayload\\":', '"additionalNote\\":\\"Kış lastikleri '
                                                       'hediye.\\",\\"gtmPayload\\":', 1), OTOKOC_75261)
    assert listing.description == "Kış lastikleri hediye."


def test_corporate_descriptions_trigger_no_r_keywords() -> None:
    import json
    url = "https://intercity2.com/arac/204808/fiat-egea-sedan-easy-1-6-m-jet-130-dct"
    raws = [
        IntercitySource(SECTION).parse_detail(_read(NEW / "intercity_detail_204808.json"), url),
        IntercitySource(SECTION).parse_detail(_read(NEW / "intercity_detail_204858.json"),
                                              "https://intercity2.com/arac/204858/renault-megane"),
        Ford2ElSource(SECTION).parse_detail(_read(NEW / "ford2el_detail_megane.html"), FORD_MEGANE),
    ]
    rows = json.loads(_read(NEW / "intercity_search_page1.json"))["results"]
    from kelepir.sources.intercity import to_raw_listing as intercity_raw
    raws.extend(intercity_raw(row) for row in rows)
    engine, models, settings = real_engine(), load_models(), Settings()
    for raw in raws:
        assert raw is not None and raw.description
        norm = normalize_listing(raw, catalog=models, engine=engine, settings=settings, current_year=2026)
        hits = [h for h in norm.keyword_hits if h.active and h.severity is Severity.R]
        assert hits == [], (raw.source_listing_id, raw.description, hits)
        assert "0555" not in (norm.listing.description or "")


# =========================================================================== budgets / initial phase


def test_detail_budget_from_settings_and_constructor() -> None:
    stub = SimpleNamespace(max_details_per_run=20, first_run_max_details=50, delay_s=0)
    source = OtokocSource(stub)  # type: ignore[arg-type]
    assert source.detail_budget(True) == 50 and source.detail_budget(False) == 20
    assert OtokocSource(SimpleNamespace(max_details_per_run=20, first_run_max_details=0)).detail_budget(True) == 20  # type: ignore[arg-type]
    assert OtokocSource(SimpleNamespace(max_details_per_run=20)).detail_budget(True) == FIRST_RUN_BUDGET == 400  # type: ignore[arg-type]
    assert OtokocSource(SimpleNamespace(max_details_per_run=3), first_run_budget=7).detail_budget(True) == 7  # type: ignore[arg-type]
    assert OtokocSource(SimpleNamespace(max_details_per_run=30), first_run_budget=7).detail_budget(True) == 30  # type: ignore[arg-type]


async def test_first_run_ingests_the_whole_stock_then_the_regular_budget_applies(db: Database) -> None:
    site = _otokoc_site()
    async with _client(site) as client:
        first = await run_source(_otokoc(budget=1), db=db, client=client, at=T0)
    assert first.initial and first.initial_done and first.baseline and not first.budget_exhausted
    assert sorted(_ids(first)) == ["75200", "75227", "75261", "75393"] and first.skipped == 2  # vans: no request
    assert all(listing.extra["baseline"] is True for listing in first.listings)
    assert first.backlog == 0 and await repo.get_state(db, "sources.otokoc.initial_done_at") == to_db(T0)
    new = ("https://www.otokocikinciel.com/ilan/vasita-sedan-renault-clio-a-75600",
           "https://www.otokocikinciel.com/ilan/vasita-sedan-renault-clio-b-75601")
    site = _otokoc_site(extra=new)
    async with _client(site) as client:
        second = await run_source(_otokoc(budget=1), db=db, client=client, at=T0 + timedelta(hours=2))
    assert not second.initial and second.budget_exhausted and _ids(second) == ["75601"]
    assert second.listings[0].extra["baseline"] is False and second.listings[0].extra["discovery"] == "new"


async def test_initial_phase_spans_runs_until_the_listed_backlog_is_empty(db: Database) -> None:
    site = _otokoc_site()
    async with _client(site) as client:
        first = await run_source(_otokoc(budget=1, first_run_budget=2), db=db, client=client, at=T0)
        assert first.initial and not first.initial_done and len(first.listings) == 2 and first.budget_exhausted
        second = await run_source(_otokoc(budget=1, first_run_budget=2), db=db, client=client,
                                  at=T0 + timedelta(hours=2))
    assert second.initial and second.initial_done and len(second.listings) == 2
    assert all(l.extra["baseline"] is True and l.extra["discovery"] == "backlog" for l in second.listings)


async def test_parser_upgrade_rereads_the_current_stock_once(db: Database) -> None:
    site = _otokoc_site()
    async with _client(site) as client:
        await run_source(_otokoc(), db=db, client=client, at=T0)
        assert await repo.get_state(db, "sources.otokoc.parser_version") == base.PARSER_VERSION
        await repo.set_state(db, "sources.otokoc.parser_version", 1)  # stored by an older parser
        upgraded = await run_source(_otokoc(budget=1), db=db, client=client, at=T0 + timedelta(hours=2))
        assert upgraded.initial and upgraded.initial_done and len(upgraded.listings) == 4  # first-run budget
        assert all(l.extra["discovery"] == "backlog" and l.extra["baseline"] is True for l in upgraded.listings)
        assert all(l.extra.get("photos") for l in upgraded.listings)
        again = await run_source(_otokoc(budget=1), db=db, client=client, at=T0 + timedelta(hours=4))
    assert again.listings == [] and not again.initial


# =========================================================================== delivery / crash safety


async def test_sink_receives_batches_and_urls_are_marked_after_delivery(db: Database,
                                                                         monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(base, "SINK_BATCH", 2)
    batches: list[list[str]] = []
    marked_at_delivery: list[int] = []

    async def sink(listings) -> None:  # noqa: ANN001
        batches.append([l.source_listing_id for l in listings])
        known = await load_known_urls(db, ListingSource.OTOKOC)
        marked_at_delivery.append(sum(1 for row in known.values() if row["fetched_at"]))

    async with _client(_otokoc_site()) as client:
        result = await run_source(_otokoc(), db=db, client=client, sink=sink, at=T0)
    assert result.listings == [] and result.delivered == 4 and [len(b) for b in batches] == [2, 2]
    assert marked_at_delivery[0] < marked_at_delivery[1]  # the first batch was marked only after its delivery
    assert all(row["fetched_at"] for row in (await load_known_urls(db, ListingSource.OTOKOC)).values())


async def test_failing_sink_leaves_the_urls_for_the_next_run(db: Database) -> None:
    async def broken(_listings) -> None:  # noqa: ANN001
        raise RuntimeError("disk dolu")

    async with _client(_otokoc_site()) as client:
        failed = await run_source(_otokoc(), db=db, client=client, sink=broken, at=T0)
        assert failed.delivered == 0 and any("işlenemedi" in e for e in failed.errors)
        known = await load_known_urls(db, ListingSource.OTOKOC)
        assert sum(1 for row in known.values() if row["fetched_at"] is None) == 4  # only the 2 vans are processed
        got: list[str] = []

        async def ok(listings) -> None:  # noqa: ANN001
            got.extend(l.source_listing_id for l in listings)

        retry = await run_source(_otokoc(), db=db, client=client, sink=ok, at=T0 + timedelta(hours=2))
    assert sorted(got) == ["75200", "75227", "75261", "75393"] and retry.delivered == 4


async def test_a_crash_mid_run_refetches_instead_of_losing_listings(db: Database) -> None:
    class Crashing(OtokocSource):
        calls = 0

        async def fetch_outcome(self, client, url):  # noqa: ANN001, ANN201
            type(self).calls += 1
            if type(self).calls == 3:
                raise asyncio.CancelledError  # e.g. the app is closed during a long first crawl
            return await super().fetch_outcome(client, url)

    section = CorporateSourceSection(sitemap_url=OTOKOC_SITEMAP, delay_s=0)
    async with _client(_otokoc_site()) as client:
        with pytest.raises(asyncio.CancelledError):
            await run_source(Crashing(section, sleep=_no_sleep), db=db, client=client, at=T0)
        known = await load_known_urls(db, ListingSource.OTOKOC)
        # 2 listings were parsed before the crash but never handed over: still unprocessed, not lost
        # (the vans come last in the newest-first order and were not reached either).
        assert len(known) == 6 and all(row["fetched_at"] is None for row in known.values())
        rerun = await run_source(_otokoc(), db=db, client=client, at=T0 + timedelta(hours=1))
    assert sorted(_ids(rerun)) == ["75200", "75227", "75261", "75393"]


# =========================================================================== removals, returns


async def test_removed_and_listed_listing_ids(db: Database) -> None:
    async with _client(_otokoc_site()) as client:
        first = await run_source(_otokoc(), db=db, client=client, at=T0)
    ids = await _store(db, first)
    async with _client(_otokoc_site(drop=(OTOKOC_75393,))) as client:
        second = await run_source(_otokoc(), db=db, client=client, at=T0 + timedelta(hours=2))
    assert second.complete and second.removed == [OTOKOC_75393]
    assert second.removed_listing_ids == [ids["75393"]]
    assert sorted(second.listed_listing_ids) == sorted(ids[k] for k in ("75200", "75227", "75261"))
    async with _client(_otokoc_site()) as client:  # back on sale (e.g. a reservation fell through)
        third = await run_source(_otokoc(), db=db, client=client, at=T0 + timedelta(hours=4))
    assert third.returned == [OTOKOC_75393] and _ids(third) == ["75393"]
    assert third.listings[0].extra["discovery"] == "changed" and third.listings[0].extra["baseline"] is False


# =========================================================================== daily re-check


async def test_daily_recheck_of_interesting_listings_without_version(db: Database) -> None:
    async with _client(_otokoc_site()) as client:
        first = await run_source(_otokoc(), db=db, client=client, at=T0)
    ids = await _store(db, first)
    await repo.set_tracked(db, ids["75227"], True)
    await _verdict(db, ids["75261"], "ARA", rule_row=7)
    await _verdict(db, ids["75393"], "ALINMAZ", rule_row=10)  # price only: near miss
    await _verdict(db, ids["75200"], "ALINMAZ", rule_row=1)  # hard rule: never re-checked
    site = _otokoc_site()
    async with _client(site) as client:
        early = await run_source(_otokoc(), db=db, client=client, at=T0 + timedelta(hours=2))
        assert early.rechecked == 0 and early.listings == [] and site.requests == [OTOKOC_SITEMAP]
        site.requests.clear()
        day = await run_source(_otokoc(), db=db, client=client, at=T0 + timedelta(hours=25))
    assert site.requests == [OTOKOC_SITEMAP, OTOKOC_75227, OTOKOC_75261]  # tracked first, then ARA
    assert day.rechecked == 2 and _ids(day) == ["75227", "75261"]
    assert all(l.extra["discovery"] == "recheck" and l.extra["baseline"] is True for l in day.listings)
    cheaper = _read(FIXTURES / "otokoc_detail.html").replace("870000", "845000")
    site = _otokoc_site()
    site.routes[OTOKOC_75261] = lambda _r: httpx.Response(200, text=cheaper)
    site.routes[OTOKOC_75227] = lambda _r: httpx.Response(404)  # sold
    async with _client(site) as client:
        later = await run_source(_otokoc(), db=db, client=client, at=T0 + timedelta(hours=50))
    changed = next(l for l in later.listings if l.source_listing_id == "75261")
    assert changed.price_text == "845.000 TL" and changed.extra["discovery"] == "changed"
    assert changed.extra["baseline"] is False  # a price change on a candidate is alert-worthy
    assert later.gone == [OTOKOC_75227] and later.removed_listing_ids == [ids["75227"]]
    site = _otokoc_site()
    async with _client(site) as client:
        third_day = await run_source(_otokoc(), db=db, client=client, at=T0 + timedelta(hours=75))
    # 75227 answered gone (never asked again); the near-miss is due after 72 h; 75261 was checked 25 h ago.
    assert OTOKOC_75227 not in site.requests and OTOKOC_75393 in site.requests and OTOKOC_75261 in site.requests
    assert third_day.rechecked == 2


async def test_recheck_budget_and_versioned_sources_skip_it(db: Database) -> None:
    async with _client(_otokoc_site()) as client:
        first = await run_source(_otokoc(), db=db, client=client, at=T0)
    ids = await _store(db, first)
    for key in ids:
        await _verdict(db, ids[key], "ARA", rule_row=7)
    site = _otokoc_site()
    async with _client(site) as client:
        limited = await run_source(_otokoc(recheck_budget=1), db=db, client=client, at=T0 + timedelta(hours=30))
    assert limited.rechecked == 1 and len(site.requests) == 2


async def test_partial_listing_rechecks_interesting_cars_it_no_longer_shows(db: Database) -> None:
    import json

    def page(cars: list[dict], number: int, count: int) -> str:
        ctx = {"routeData": {"routes/otomobil": {"results": {
            "carList": cars, "pagination": {"activepage": number, "pagecount": count}}}}}
        return f"<html><script>window.__remixContext = {json.dumps(ctx, ensure_ascii=False)};</script></html>"

    def car(car_id: int, price: int) -> dict:
        return {"id": str(car_id), "marka": "Renault", "model": "Clio", "versiyon": "1.0 TCe Joy X-Tronic",
                "modelyili": "2022", "km": 80000, "vites": "Otomatik", "yakit": "Benzin", "binekticari": "Binek",
                "satisfiyati": price, "hasaradedi": "0", "hasartutari": "0"}

    listing_page = "https://renewturkiye.com/otomobil?sort=priceasc"
    site = Site()
    site.routes[listing_page] = lambda _r: httpx.Response(200, text=page([car(1, 990_000), car(2, 1_250_000)], 1, 2))
    site.routes[f"{listing_page}&page=2"] = lambda _r: httpx.Response(200, text=page([car(3, 1_600_000)], 2, 2))
    section = CorporateSourceSection(sitemap_url="https://renewturkiye.com/sitemap.xml", delay_s=0)
    async with _client(site) as client:
        first = await run_source(RenewSource(section, price_ceiling=1_300_000, sleep=_no_sleep), db=db, client=client, at=T0)
        ids = await _store(db, first)
        await _verdict(db, ids["2"], "ARA", rule_row=8)
        await run_source(RenewSource(section, price_ceiling=1_300_000, sleep=_no_sleep), db=db, client=client,
                         at=T0 + timedelta(hours=25))  # daily full pass: complete, nothing to re-check
        # Car 2's price went above the band: the cheapest-first run no longer shows it.
        site.routes[listing_page] = lambda _r: httpx.Response(
            200, text=page([car(1, 990_000), car(4, 1_400_000)], 1, 2))
        site.routes[f"{listing_page}&page=2"] = lambda _r: httpx.Response(
            200, text=page([car(2, 1_450_000), car(3, 1_600_000)], 2, 2))
        site.requests.clear()
        partial = await run_source(RenewSource(section, price_ceiling=1_300_000, sleep=_no_sleep), db=db, client=client,
                                   at=T0 + timedelta(hours=27))
    detail = "https://renewturkiye.com/ilan/renault-clio-1.0-tce-joy-x-tronic-2"
    assert not partial.complete and site.requests == [listing_page, detail]  # page 2 is above the ceiling
    assert partial.rechecked == 1 and partial.gone == [detail] and partial.removed_listing_ids == [ids["2"]]
    known = await load_known_urls(db, ListingSource.RENEW)
    assert known[detail]["lastmod"] == base.GONE_MARK  # not asked again tomorrow
