"""Intercity, decisions.md U33: only the chosen makes (Toyota), the whole stock, no price band.

Fixture: tests/fixtures/sources/new/intercity_search_toyota.json (SYNTHETIC, shaped like the live
``/api/search/?marka=toyota`` and ``/api/filter/`` answers of 2026-12-02; fake plates/VINs/staff).
"""

from __future__ import annotations

import json
from collections.abc import Callable
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlsplit

import httpx
import pytest

from kelepir.config.settings import IntercitySection, Settings, make_key
from kelepir.core.enums import ListingSource
from kelepir.db.connection import Database
from kelepir.net.http import make_async_client
from kelepir.sources.base import run_source
from kelepir.sources.intercity import (
    FILTER_PATH,
    IntercitySource,
    listing_url,
    make_slug,
    to_raw_listing,
)
from kelepir.sources.registry import build_source, scoped_source_names, source_scope

NEW = Path(__file__).resolve().parent / "fixtures" / "sources" / "new"
SEARCH = "https://intercity2.com/api/search/"
FILTER_URL = f"https://intercity2.com{FILTER_PATH}"
TOYOTA = IntercitySection(sitemap_url=SEARCH, max_details_per_run=30, delay_s=0, makes=["Toyota"], show_all=True)
BAND = IntercitySection(sitemap_url=SEARCH, max_details_per_run=30, delay_s=0)


def _fixture() -> dict[str, Any]:
    return json.loads((NEW / "intercity_search_toyota.json").read_text(encoding="utf-8"))


def _band_page() -> dict[str, Any]:
    return json.loads((NEW / "intercity_search_page1.json").read_text(encoding="utf-8"))


async def _no_sleep(_seconds: float) -> None:
    return None


class Site:
    def __init__(self) -> None:
        self.routes: dict[str, Callable[[httpx.Request], httpx.Response]] = {}
        self.requests: list[str] = []
        self.rows: dict[str, dict[str, Any]] = {}

    def handler(self, request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        self.requests.append(url)
        if url in self.routes:
            return self.routes[url](request)
        parts = urlsplit(url)
        if parts.path == "/api/detail/":
            no = parse_qs(parts.query).get("no", [""])[0]
            row = self.rows.get(no)
            return httpx.Response(200, json={**row, "ekspertiz": {"kaput": "original"}}) if row else httpx.Response(404)
        return httpx.Response(404)

    def serve(self, url: str, data: dict[str, Any]) -> None:
        self.routes[url] = lambda _r: httpx.Response(200, json=data)
        for row in data.get("results") or []:
            if "no" in row:
                self.rows[str(row["no"])] = row


def _client(site: Site) -> httpx.AsyncClient:
    return make_async_client(transport_inner=httpx.MockTransport(site.handler), min_interval_s=0)


def _toyota_site(pages: dict[str, Any] | None = None, *, brands: dict[str, Any] | None = None) -> Site:
    fixture = _fixture()
    site = Site()
    source = IntercitySource(TOYOTA)
    for number, page in (pages if pages is not None else fixture["pages"]).items():
        site.serve(source.search_url(int(number), "Toyota"), page)
    site.serve(FILTER_URL, brands if brands is not None else fixture["filter"])
    return site


# --------------------------------------------------------------------------- settings / URLs


def test_make_keys_and_the_scope_of_a_section() -> None:
    assert make_key(" TOYOTA ") == make_key("toyota") == make_key("Toyota")
    assert make_key("İsuzu") == make_key("ISUZU") and make_key("Škoda") == make_key("skoda")
    assert TOYOTA.make_allowed("TOYOTA") and not TOYOTA.make_allowed("Fiat") and not TOYOTA.make_allowed(None)
    assert BAND.make_allowed("Fiat") and BAND.make_allowed(None)  # no makes = every make (today's behaviour)
    assert (make_slug("Toyota"), make_slug("Land Rover"), make_slug("Citroën")) == ("toyota", "land-rover", "citroen")


def test_search_url_reads_the_make_without_the_price_band() -> None:
    source = IntercitySource(TOYOTA)
    url = source.search_url(3, "Toyota")
    assert url == f"{SEARCH}?marka=toyota&siralama=fiyat-artan&sayfa=3"
    assert "fiyatMin" not in url and source.is_allowed_url(url)
    assert source.is_allowed_url(FILTER_URL)  # the brand list, only without parameters and only with makes
    assert not source.is_allowed_url(FILTER_URL + "?marka=toyota")
    assert not IntercitySource(BAND).is_allowed_url(FILTER_URL)
    assert "fiyatMin=" in IntercitySource(BAND).search_url(1)  # no makes: the band search of before


def test_registry_scope_follows_the_settings(settings: Settings) -> None:
    assert "intercity" in scoped_source_names(settings)
    assert source_scope(settings, ListingSource.INTERCITY, "TOYOTA") == (True, True)
    assert source_scope(settings, ListingSource.INTERCITY, "Fiat") == (False, False)  # out of scope: never shown
    assert source_scope(settings, ListingSource.RENEW, "Fiat") == (True, False)  # other sources: unchanged
    off = settings.model_copy(deep=True)
    off.sources.intercity.makes = []
    off.sources.intercity.show_all = False
    assert source_scope(off, ListingSource.INTERCITY, "Fiat") == (True, False)
    assert build_source("intercity", off).makes == []


def test_hybrid_fuel_codes_map_to_labels() -> None:
    row = _fixture()["pages"]["1"]["results"][0]
    listing = to_raw_listing(row)
    assert listing is not None and listing.fields["make"] == "Toyota" and listing.fields["model"] == "COROLLA"
    assert "hibrit" in (listing.fields["fuel"] or "").lower()
    dump = listing.model_dump_json()
    for secret in ("TEST PERSONEL", "0555 000", "TESTMOTOR", "TESTVINXXXXXX", "Örnek Mah."):
        assert secret not in dump, secret


# --------------------------------------------------------------------------- discovery


async def test_every_page_of_the_make_is_read_and_other_makes_are_dropped() -> None:
    site = _toyota_site()
    source = IntercitySource(TOYOTA, sleep=_no_sleep)
    async with _client(site) as client:
        entries = await source.discover(client)
    numbers = sorted(urlsplit(e.url).path.split("/")[2] for e in entries)
    assert numbers == ["700101", "700102", "700103", "700104"]  # the Fiat row of page 1 is dropped
    assert site.requests == [source.search_url(1, "Toyota"), source.search_url(2, "Toyota")]
    assert source.discovery_complete and FILTER_URL not in site.requests


async def test_the_page_cap_makes_the_view_incomplete() -> None:
    site = _toyota_site()
    source = IntercitySource(TOYOTA, sleep=_no_sleep, max_pages_all=1)
    async with _client(site) as client:
        entries = await source.discover(client)
    assert len(entries) == 2 and not source.discovery_complete  # no removals from a cut view


def test_removal_scope_is_the_chosen_makes() -> None:
    source = IntercitySource(TOYOTA)
    assert source.in_discovery_scope("https://intercity2.com/arac/700101/toyota-corolla-hybrid-1-8")
    assert not source.in_discovery_scope("https://intercity2.com/arac/205006/fiat-egea-sedan-easy-1-3-m-jet-95-e6d")
    assert not source.in_discovery_scope("https://intercity2.com/arac/1/toyotaxx-foo")
    assert IntercitySource(BAND).in_discovery_scope("https://intercity2.com/arac/205006/fiat-egea")


async def test_run_detects_a_sold_toyota_but_never_the_other_makes(db: Database) -> None:
    # 1) the band run of before U33 stored Fiats and others
    band_site = Site()
    band_source = IntercitySource(BAND)
    page = _band_page()
    page["total_page"] = 1
    band_site.serve(band_source.search_url(1), page)
    async with _client(band_site) as client:
        first = await run_source(IntercitySource(BAND, sleep=_no_sleep), db=db, client=client)
    assert first.discovered == 15 and first.errors == []
    # 2) U33: the Toyota view is complete; the stored Fiats are not 'removed'
    async with _client(_toyota_site()) as client:
        second = await run_source(IntercitySource(TOYOTA, sleep=_no_sleep), db=db, client=client)
    assert second.errors == [] and second.discovered == 4 and second.complete and second.removed == []
    assert {listing.source_listing_id for listing in second.listings} == {"700101", "700102", "700103", "700104"}
    # 3) one Toyota sold: removed, the Fiats still not
    pages = _fixture()["pages"]
    pages["2"]["results"] = pages["2"]["results"][:1]  # the Camry left
    async with _client(_toyota_site(pages)) as client:
        third = await run_source(IntercitySource(TOYOTA, sleep=_no_sleep), db=db, client=client)
    camry = listing_url(_fixture()["pages"]["2"]["results"][1])
    assert third.errors == [] and third.removed == [camry]


async def test_no_toyota_left_is_believed_only_when_the_brand_list_agrees(db: Database) -> None:
    async with _client(_toyota_site()) as client:
        await run_source(IntercitySource(TOYOTA, sleep=_no_sleep), db=db, client=client)
    empty = {"1": {"count": 0, "per_page": 15, "current_page": 1, "total_page": 0, "results": []}}
    brands = _fixture()["filter"]
    # the brand list still shows 4 Toyotas: the empty search is a site change, nothing is removed
    site = _toyota_site(empty, brands=brands)
    async with _client(site) as client:
        broken = await run_source(IntercitySource(TOYOTA, sleep=_no_sleep), db=db, client=client)
    assert broken.removed == [] and len(broken.errors) == 1 and "marka listesinde araç var" in broken.errors[0]
    assert FILTER_URL in site.requests
    # the brand list shows no Toyota: every stored Toyota was sold
    brands = {"results": [row for row in brands["results"] if row["url"] != "toyota"]}
    async with _client(_toyota_site(empty, brands=brands)) as client:
        sold = await run_source(IntercitySource(TOYOTA, sleep=_no_sleep), db=db, client=client)
    assert sold.errors == [] and len(sold.removed) == 4


@pytest.mark.parametrize("makes", [[], ["Toyota"]])
def test_constructor_makes_override_the_section(makes: list[str]) -> None:
    source = IntercitySource(TOYOTA, makes=makes)
    assert source.makes == makes
    assert IntercitySource(BAND, makes=["toyota", "TOYOTA", " "]).makes == ["toyota"]  # one search per brand slug
