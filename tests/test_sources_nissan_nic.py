"""Nissan NIC, Konya dealer (sources/nissan_nic.py): list cards, 15-part damage codes, cookie-less run.

Fixtures: tests/fixtures/sources/new/nissan_nic_*.html, fetched once on 2026-11-29 through
kelepir.net.http (the Konya list page and two detail pages: Taliant CVT with one painted door, i20
Active with 'Benzin + LPG' and a painted trunk lid). Phone numbers were replaced by '05550001122'.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from pathlib import Path

import httpx
import pytest

from kelepir.config.settings import CorporateSourceSection, Settings
from kelepir.core.enums import FactField, ListingSource, Part, PartStatus
from kelepir.db import repo
from kelepir.db.connection import Database
from kelepir.ingest.links import parse_link
from kelepir.net.http import make_async_client
from kelepir.sources.base import SitemapEntry, SourceError, run_source
from kelepir.sources.nissan_nic import (
    DAMAGE_CODES,
    FK_PARTS,
    NissanNicSource,
    damage_marks,
    drop_cookies,
    listed_count,
    parse_cards,
    split_title,
)
from kelepir.sources.registry import build_source

NEW = Path(__file__).resolve().parent / "fixtures" / "sources" / "new"
LIST_URL = "https://ikinciel.nissan.com.tr/ikinci-el/konya"
TALIANT = "https://ikinciel.nissan.com.tr/ikinci-el-detay/renault-taliant-1.0-turbo-joy-356841"
I20 = "https://ikinciel.nissan.com.tr/ikinci-el-detay/hyundai-i20-active-1.4-mpi-elite-otomatik-362526"
TRAFIC = "https://ikinciel.nissan.com.tr/ikinci-el-detay/renault-trafic-2.0-dci-6m3-grand-confort-81-eag9-338739"
SETTINGS = CorporateSourceSection(sitemap_url=LIST_URL, max_details_per_run=10, delay_s=0)
SIDES_15 = {*FK_PARTS.values()}


def _read(name: str) -> str:
    return (NEW / name).read_text(encoding="utf-8")


def _facts(listing, field: FactField) -> list:  # noqa: ANN001
    return [f for f in listing.facts if f.field == field.value]


def _source_with_cards() -> NissanNicSource:
    source = NissanNicSource(SETTINGS)
    source._cards = {card.url: card for card in parse_cards(_read("nissan_nic_konya_list.html"))}
    return source


# --------------------------------------------------------------------------- list page


def test_list_cards() -> None:
    html = _read("nissan_nic_konya_list.html")
    cards = parse_cards(html)
    assert len(cards) == 10 and listed_count(html) == 10
    first = cards[0]
    assert first.model_dump() == {
        "listing_id": "356841", "url": TALIANT, "title": "Renault Taliant Sedan", "version": "1.0 Turbo Joy",
        "year": "2024", "km": 99942, "fuel": "Benzin", "gearbox": "Otomatik", "price": 970000,
        "warranty": "12 AY/20.000 KM GARANTİ",
        # <picture> sources: the largest size (900) wins; the onerror placeholder is never taken
        "image": "https://gpp.mncdn.com/mnresize/900/-/File/AracHavuzDosya/54/CBC90EA1-BA5F-4F33-85CC-E50A3BBCB402/"
                 "2224B3DC-56D2-448D-B348-ECBA5CFDAE42.jpeg",
    }
    assert cards[1].image is None  # a card without a picture
    i20 = next(c for c in cards if c.listing_id == "362526")
    assert (i20.fuel, i20.title, i20.price) == ("Benzin + LPG", "Hyundai i20 Active Hatchback/5", 1120000)
    hybrid = next(c for c in cards if c.listing_id == "345014")
    assert hybrid.url.endswith("/renault-duster-1.6-e-tech-techno-(full-hybrid)-345014")
    assert first.fingerprint() == parse_cards(html)[0].fingerprint()
    assert first.fingerprint() != first.model_copy(update={"price": 950000}).fingerprint()
    assert parse_cards("<html>bakım</html>") == [] and listed_count("<html></html>") is None


@pytest.mark.parametrize(
    ("title", "expected"),
    [("Renault Taliant Sedan", ("Renault", "Taliant", "Sedan")),
     ("Fiat Egea Cross Crossover", ("Fiat", "Egea Cross", "Crossover")),
     ("Hyundai i20 Active Hatchback/5", ("Hyundai", "i20 Active", "Hatchback/5")),
     ("Renault Trafic Camlıvan", ("Renault", "Trafic", "Camlıvan")),
     ("Volvo V60 Station Wagon", ("Volvo", "V60", "Station Wagon")),
     ("Toyota Corolla", ("Toyota", "Corolla", None)), ("", (None, None, None)), (None, (None, None, None))],
)
def test_split_title(title: str | None, expected: tuple[str | None, str | None, str | None]) -> None:
    assert split_title(title) == expected


def test_prefilter_skips_light_commercial_bodies() -> None:
    source = _source_with_cards()
    skipped = [url for url in source._cards if not source.prefilter(SitemapEntry(url=url))]
    assert skipped == [TRAFIC]  # 'Renault Trafic Camlıvan'
    assert source.prefilter(SitemapEntry(url="https://ikinciel.nissan.com.tr/ikinci-el-detay/unknown-1"))


# --------------------------------------------------------------------------- detail pages


def test_taliant_detail_with_card() -> None:
    listing = _source_with_cards().parse_detail(_read("nissan_nic_detail_taliant.html"), TALIANT)
    assert listing is not None
    assert (listing.source, listing.source_listing_id) == (ListingSource.NISSAN_NIC, "356841")
    assert listing.title == "Renault Taliant 1.0 Turbo Joy" and listing.price_text == "970.000 TL"
    assert listing.fields == {
        "make": "Renault", "model": "Taliant", "version": "1.0 Turbo Joy", "year": "2024", "km": "99942",
        "gearbox": "Otomatik", "fuel": "Benzin", "body": "Sedan", "color": "Gri", "city": "Konya",
        "district": "Karatay", "warranty": "12 AY/20.000 KM GARANTİ",
        "seller": "Nissan Çelik (Nissan NIC yetkili satıcı)",
    }
    statuses = {d.part: d.status for d in listing.damage}
    assert set(statuses) == SIDES_15 and statuses.pop(Part.FRONT_RIGHT_DOOR) is PartStatus.PAINTED  # code 1
    assert set(statuses.values()) == {PartStatus.ORIGINAL}  # code 0 = no mark
    assert statuses[Part.SILL_LEFT] is PartStatus.ORIGINAL and statuses[Part.SILL_RIGHT] is PartStatus.ORIGINAL
    assert _facts(listing, FactField.TRAMER) == []  # NIC shows no tramer: stays unknown (ask)
    assert "plate" not in listing.fields
    assert listing.extra["dedupe_key"] == "arac:renault|taliant|2024|99942|970000"  # no plate on this source
    assert listing.extra["ekspertiz_kodlari"]["FKOnKapiSag"] == "1" and listing.extra["dealer"] == "Çelik"
    assert "05550001122" not in listing.model_dump_json()  # dealer phone never read


def test_i20_lpg_detail() -> None:
    listing = _source_with_cards().parse_detail(_read("nissan_nic_detail_i20_lpg.html"), I20)
    assert listing.fields["fuel"] == "Benzin & LPG" and listing.extra["fuel_label"] == "Benzin + LPG"
    assert (listing.fields["model"], listing.fields["body"]) == ("i20 Active", "Hatchback/5")
    statuses = {d.part: d.status for d in listing.damage}
    assert statuses.pop(Part.TRUNK_LID) is PartStatus.PAINTED and set(statuses.values()) == {PartStatus.ORIGINAL}


def test_detail_without_card_uses_heading_and_og_title() -> None:
    listing = NissanNicSource(SETTINGS).parse_detail(_read("nissan_nic_detail_taliant.html"), TALIANT)
    assert (listing.fields["make"], listing.fields["model"], listing.fields["version"]) == (
        "Renault", "Taliant", "1.0 Turbo Joy")
    assert (listing.fields["year"], listing.fields["km"], listing.price_text) == ("2024", "99942", "970.000 TL")
    assert (listing.fields["gearbox"], listing.fields["fuel"], listing.fields["color"]) == ("Otomatik", "Benzin", "Gri")
    assert "body" not in listing.fields and "warranty" not in listing.fields
    assert NissanNicSource(SETTINGS).parse_detail("<html>yok</html>", TALIANT) is None


def test_damage_code_table() -> None:
    assert DAMAGE_CODES == {"0": "Orijinal", "1": "Boyalı", "2": "Çizik", "3": "Değişen", "4": "Ezik", "6": "Vuruk",
                            "8": "Lokal Boyalı"}
    html = _read("nissan_nic_detail_taliant.html")
    for css, code in (("FKOnKaputDiger", 3), ("FKTavanDiger", 8), ("FKArkaTamponDiger", 2), ("FKOnTamponDiger", 6),
                      ("FKMarspiyeSol", 4), ("FKArkaKapiSol", 5)):
        html = re.sub(rf'class="{css} KaportaHasar-\d+"', f'class="{css} KaportaHasar-{code}"', html)
    assert len(damage_marks(html)) == 15
    listing = NissanNicSource(SETTINGS).parse_detail(html, TALIANT)
    statuses = {d.part: d.status for d in listing.damage}
    assert statuses[Part.HOOD] is PartStatus.REPLACED and statuses[Part.ROOF] is PartStatus.LOCAL_PAINTED
    for part in (Part.REAR_BUMPER, Part.FRONT_BUMPER, Part.SILL_LEFT, Part.REAR_LEFT_DOOR):
        assert part not in statuses  # minor marks / unknown codes never mean 'original'
    notes = " | ".join(f.value for f in _facts(listing, FactField.NOTE))
    assert "Arka tampon: çizik" in notes and "Ön tampon: vuruk" in notes and "Sol marşpiyel: ezik" in notes
    assert "Sol arka kapı: kod 5" in notes


# --------------------------------------------------------------------------- URLs / runs


def test_url_rules() -> None:
    source = NissanNicSource(SETTINGS)
    assert source.is_detail_url(TALIANT) and source.is_detail_url(
        "https://ikinciel.nissan.com.tr/ikinci-el-detay/renault-duster-1.6-e-tech-techno-(full-hybrid)-345014")
    assert not source.is_detail_url(LIST_URL) and not source.is_detail_url(TALIANT + "?x=1")
    assert source.is_allowed_url(LIST_URL) and source.is_allowed_url(TALIANT)
    for url in ("https://ikinciel.nissan.com.tr/ikinci-el/?page=2", TALIANT + "?x=1",
                "https://ikinciel.nissan.com.tr/assets/css/main.css", "https://www.nissan.com.tr/yasal-uyari.html",
                "https://ikinciel.nissan.com.tr/favoriler"):
        assert not source.is_allowed_url(url), url
    assert not source.is_allowed_url(TALIANT, documents=True)


class Site:
    def __init__(self) -> None:
        self.routes: dict[str, Callable[[httpx.Request], httpx.Response]] = {}
        self.requests: list[httpx.Request] = []

    def handler(self, request: httpx.Request) -> httpx.Response:
        """Every answer sets the site's filter-state cookie, as the real list/detail pages do."""
        self.requests.append(request)
        route = self.routes.get(str(request.url))
        base = route(request) if route else httpx.Response(404)
        headers = {"Set-Cookie": "NissanSelect=sehir=konya&sayfa=1; path=/",
                   "Content-Type": "text/html; charset=utf-8"}
        return httpx.Response(base.status_code, headers=headers, content=base.content)


async def _no_sleep(_seconds: float) -> None:
    return None


def _site(list_html: str | None = None) -> Site:
    site = Site()
    body = list_html if list_html is not None else _read("nissan_nic_konya_list.html")
    site.routes[LIST_URL] = lambda _r: httpx.Response(200, text=body)
    site.routes[TALIANT] = lambda _r: httpx.Response(200, text=_read("nissan_nic_detail_taliant.html"))
    site.routes[I20] = lambda _r: httpx.Response(200, text=_read("nissan_nic_detail_i20_lpg.html"))
    return site


async def test_run_is_cookie_less_and_reads_one_list_page(db: Database) -> None:
    site = _site()
    async with make_async_client(transport_inner=httpx.MockTransport(site.handler), min_interval_s=0) as client:
        source = NissanNicSource(SETTINGS, sleep=_no_sleep)
        result = await run_source(source, db=db, client=client)
        assert len(client.cookies.jar) == 0  # every 'NissanSelect' cookie was dropped
    assert result.baseline and result.discovered == 10 and result.skipped == 1 and result.errors == []
    assert {listing.source_listing_id for listing in result.listings} == {"356841", "362526"}
    assert len(result.gone) == 7 and result.requests == 1 + 9 and source.complete_discovery
    assert all("cookie" not in {k.lower() for k in r.headers} for r in site.requests)
    assert str(site.requests[0].url) == LIST_URL
    assert all(listing.extra["baseline"] for listing in result.listings)
    assert (await repo.get_source_health(db, "nissan_nic"))["state"] == "ok"


async def test_cookie_stored_while_pacing_is_never_sent() -> None:
    site = _site()
    async with make_async_client(transport_inner=httpx.MockTransport(site.handler), min_interval_s=0) as client:

        async def other_task_stores_a_cookie(_seconds: float) -> None:  # shared client, concurrent task
            client.cookies.set("NissanSelect", "sehir=istanbul&sayfa=3", domain="ikinciel.nissan.com.tr")

        source = NissanNicSource(SETTINGS.model_copy(update={"delay_s": 5.0}), sleep=other_task_stores_a_cookie,
                                 clock=lambda: 0.0)
        await source.discover(client)
        assert await source.fetch_detail(client, TALIANT) is not None  # paced: the fake sleep ran first
    assert len(site.requests) == 2
    assert all("cookie" not in {k.lower() for k in r.headers} for r in site.requests)


async def test_longer_list_is_a_partial_view(db: Database) -> None:
    html = _read("nissan_nic_konya_list.html").replace('<span class="fw-semibold">10</span>',
                                                       '<span class="fw-semibold">25</span>')
    site = _site(html)
    async with make_async_client(transport_inner=httpx.MockTransport(site.handler), min_interval_s=0) as client:
        source = NissanNicSource(SETTINGS, sleep=_no_sleep)
        entries = await source.discover(client)
    assert len(entries) == 10 and listed_count(html) == 25
    assert source.complete_discovery is False  # page 2 needs the filter cookie: never reported as removals


async def test_changed_page_is_an_error(db: Database) -> None:
    site = _site("<html><body>Bakım çalışması</body></html>")
    async with make_async_client(transport_inner=httpx.MockTransport(site.handler), min_interval_s=0) as client:
        with pytest.raises(SourceError, match="araç kartı bulunamadı"):
            await NissanNicSource(SETTINGS, sleep=_no_sleep).discover(client)
        result = await run_source(NissanNicSource(SETTINGS, sleep=_no_sleep), db=db, client=client)
    assert "liste alınamadı" in result.errors[0]
    assert (await repo.get_source_health(db, "nissan_nic"))["state"] == "error"


async def test_drop_cookies_only_touches_nissan() -> None:
    async with httpx.AsyncClient() as client:
        client.cookies.set("NissanSelect", "x", domain="ikinciel.nissan.com.tr")
        client.cookies.set("a", "b", domain=".nissan.com.tr")
        client.cookies.set("keep", "1", domain="example.com")
        drop_cookies(client)
        assert [c.name for c in client.cookies.jar] == ["keep"]


def test_registry_and_user_links(settings: Settings) -> None:
    source = build_source("nissan_nic", settings)
    assert isinstance(source, NissanNicSource) and source.settings.sitemap_url == LIST_URL
    assert source.settings.interval_min == 240 and source.settings.max_details_per_run == 10
    link = parse_link(TALIANT + "?utm=1")
    assert (link.kind, link.source, link.listing_id, link.fetchable, link.url) == (
        "corporate", ListingSource.NISSAN_NIC, "356841", True, TALIANT)
    assert parse_link(LIST_URL).fetchable is False
    assert parse_link("https://www.nissan.com.tr/yasal-uyari.html").kind == "other"
