"""run_source (spec 4.3): sitemap diff in source_url, budgets, baseline, health, politeness.

All HTTP goes through kelepir.net.http with an httpx.MockTransport (no network). The live smoke
test at the end is marked ``network`` (skipped unless KELEPIR_NETWORK_TESTS=1).
"""

from __future__ import annotations

import re
from collections.abc import Callable
from pathlib import Path

import httpx
import pytest

from kelepir.config.settings import CorporateSourceSection, Settings
from kelepir.core.enums import ListingSource, Visibility
from kelepir.core.models import Listing
from kelepir.db import repo
from kelepir.db.connection import Database
from kelepir.net.http import make_async_client
from kelepir.sources.base import SourceError, link_source_url, load_known_urls, run_source
from kelepir.sources.otokoc import OtokocSource
from kelepir.sources.registry import build_source, enabled_sources
from kelepir.sources.renew import RenewSource
from kelepir.sources.toyota import ToyotaSource

FIXTURES = Path(__file__).resolve().parent / "fixtures" / "sources"
OTOKOC_SITEMAP = "https://www.otokocikinciel.com/sitemap/adverts.xml"
TOYOTA_SITEMAP = "https://www.toyota.com.tr/sitemap-cars.xml"
RENEW_LIST = "https://renewturkiye.com/otomobil?sort=priceasc"
OTOKOC_DETAIL = re.compile(r"^https://www\.otokocikinciel\.com/ilan/.+-(\d+)$")


def _read(name: str) -> str:
    return (FIXTURES / name).read_text(encoding="utf-8")


class Site:
    """Tiny fake web server: routes by full URL; records every request it receives."""

    def __init__(self) -> None:
        self.routes: dict[str, Callable[[httpx.Request], httpx.Response]] = {}
        self.fallback: Callable[[httpx.Request], httpx.Response] | None = None
        self.requests: list[httpx.Request] = []

    def handler(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        route = self.routes.get(str(request.url))
        if route is not None:
            return route(request)
        if self.fallback is not None:
            return self.fallback(request)
        return httpx.Response(404)

    def text(self, url: str, body: str, status: int = 200, headers: dict[str, str] | None = None) -> None:
        self.routes[url] = lambda _r: httpx.Response(status, text=body, headers=headers or {})

    def urls(self) -> list[str]:
        return [str(r.url) for r in self.requests]


class Sleeper:
    def __init__(self) -> None:
        self.calls: list[float] = []

    async def __call__(self, seconds: float) -> None:
        self.calls.append(round(seconds, 3))


def _client(site: Site) -> httpx.AsyncClient:
    return make_async_client(transport_inner=httpx.MockTransport(site.handler), min_interval_s=0)


def _settings(url: str, *, budget: int = 2, baseline: bool = True) -> CorporateSourceSection:
    return CorporateSourceSection(sitemap_url=url, max_details_per_run=budget, delay_s=2.5, baseline_first_run=baseline)


def _otokoc_site(extra_urls: tuple[str, ...] = (), drop: tuple[str, ...] = ()) -> Site:
    site = Site()
    sitemap = _read("otokoc_sitemap.xml")
    for url in drop:
        sitemap = sitemap.replace(f"<url><loc>{url}</loc></url>", "")
    extra = "".join(f"<url><loc>{u}</loc></url>" for u in extra_urls)
    site.text(OTOKOC_SITEMAP, sitemap.replace("</urlset>", extra + "</urlset>"))
    detail = _read("otokoc_detail.html")
    site.fallback = lambda r: (httpx.Response(200, text=detail) if OTOKOC_DETAIL.match(str(r.url))
                               else httpx.Response(404))
    return site


def _ids(result) -> list[str]:  # noqa: ANN001
    return [listing.source_listing_id for listing in result.listings]


# --------------------------------------------------------------------------- baseline / budget / backlog


async def test_baseline_budget_backlog_and_removal(db: Database) -> None:
    site = _otokoc_site()
    async with _client(site) as client:
        # first_run_budget=0: the regular budget also in the initial phase (tested on its own below)
        source = OtokocSource(_settings(OTOKOC_SITEMAP, budget=2), sleep=Sleeper(), first_run_budget=0)
        first = await run_source(source, db=db, client=client)
    assert first.baseline is True
    assert first.discovered == 6 and first.new_urls == 6
    assert _ids(first) == ["75393", "75261"]  # newest advert numbers first, budget 2
    assert all(listing.extra["baseline"] is True and listing.extra["discovery"] == "new" for listing in first.listings)
    assert all(listing.visibility is Visibility.FULL_INVENTORY for listing in first.listings)
    assert first.budget_exhausted and first.backlog == 4
    assert first.requests == 3 and first.completeness == 1.0
    health = await repo.get_source_health(db, "otokoc")
    assert health["state"] == "ok" and health["baseline_done"] == 1 and health["expected_gap_s"] == 7200

    new_url = "https://www.otokocikinciel.com/ilan/vasita-sedan-toyota-corolla-18-hybrid-dream-e-cvt-75500"
    site = _otokoc_site(extra_urls=(new_url,))
    async with _client(site) as client:
        second = await run_source(OtokocSource(_settings(OTOKOC_SITEMAP, budget=2), sleep=Sleeper(),
                                               first_run_budget=0), db=db, client=client)
    assert second.baseline is False and second.new_urls == 1
    assert _ids(second) == ["75500", "75227"]
    assert second.listings[0].extra["baseline"] is False  # really new -> alert-worthy
    assert second.listings[1].extra == {**second.listings[1].extra, "baseline": True, "discovery": "backlog"}

    async with _client(site) as client:
        third = await run_source(OtokocSource(_settings(OTOKOC_SITEMAP, budget=10), sleep=Sleeper()), db=db,
                                 client=client)
    assert _ids(third) == ["75200"]
    assert third.skipped == 2  # commercial vans (kombi, camlivan) filtered by URL, no request
    assert third.backlog == 0 and not third.budget_exhausted

    gone_url = "https://www.otokocikinciel.com/ilan/vasita-hatchback-volkswagen-golf-volkswagen-golf-16-tdi-bmt-115-ps-comfortline-dsg-75393"
    site = _otokoc_site(extra_urls=(new_url,), drop=(gone_url,))
    async with _client(site) as client:
        fourth = await run_source(OtokocSource(_settings(OTOKOC_SITEMAP), sleep=Sleeper()), db=db, client=client)
    assert fourth.removed == [gone_url]
    assert fourth.listings == [] and fourth.requests == 1  # nothing new: only the sitemap was read
    known = await load_known_urls(db, ListingSource.OTOKOC)
    assert len(known) == 7 and all(row["fetched_at"] for row in known.values())


async def test_without_baseline_setting_everything_is_new(db: Database) -> None:
    site = _otokoc_site()
    async with _client(site) as client:
        result = await run_source(OtokocSource(_settings(OTOKOC_SITEMAP, budget=1, baseline=False), sleep=Sleeper()),
                                  db=db, client=client)
    assert result.baseline is False and result.listings[0].extra["baseline"] is False


# --------------------------------------------------------------------------- conditional requests / lastmod


async def test_conditional_sitemap_and_lastmod_changes(db: Database) -> None:
    site = Site()
    sitemap = _read("toyota_sitemap.xml")

    def sitemap_route(request: httpx.Request) -> httpx.Response:
        if request.headers.get("if-none-match") == '"v1"':
            return httpx.Response(304)
        return httpx.Response(200, text=sitemap, headers={"ETag": '"v1"', "Last-Modified": "Sat, 28 Nov 2026 23:36:57 GMT"})

    site.routes[TOYOTA_SITEMAP] = sitemap_route
    detail = _read("toyota_detail.html")
    site.fallback = lambda r: httpx.Response(200, text=detail) if "/ikinci-el/arac-detay." in str(r.url) \
        else httpx.Response(404)
    async with _client(site) as client:
        first = await run_source(ToyotaSource(_settings(TOYOTA_SITEMAP, budget=1), sleep=Sleeper(),
                                              first_run_budget=0), db=db, client=client)
        second = await run_source(ToyotaSource(_settings(TOYOTA_SITEMAP, budget=1), sleep=Sleeper(),
                                               first_run_budget=0), db=db, client=client)
    assert first.discovered == 8 and len(first.listings) == 1
    assert "volkswagen-passat-2022" in first.listings[0].extra["source_url"]  # newest lastmod (2026-11-28) first
    assert second.not_modified is True
    assert site.requests[2].headers.get("if-none-match") == '"v1"'
    assert len(second.listings) == 1  # backlog continues although the sitemap did not change
    assert second.listings[0].extra["discovery"] == "backlog"
    assert "toyota-corolla-2019" in second.listings[0].extra["source_url"]  # next newest lastmod (2026-11-27)

    # A changed lastmod makes a processed URL a candidate again (before the backlog).
    changed = sitemap.replace("<lastmod>2026-11-28</lastmod>", "<lastmod>2026-11-29</lastmod>", 1)
    site.routes[TOYOTA_SITEMAP] = lambda _r: httpx.Response(200, text=changed)
    async with _client(site) as client:
        third = await run_source(ToyotaSource(_settings(TOYOTA_SITEMAP, budget=1), sleep=Sleeper(),
                                              first_run_budget=0), db=db, client=client)
    assert third.changed_urls == 1
    assert third.listings[0].extra["discovery"] == "changed"
    assert "volkswagen-passat-2022" in third.listings[0].extra["source_url"]


# --------------------------------------------------------------------------- failures


async def test_consecutive_errors_stop_the_run(db: Database) -> None:
    site = _otokoc_site()
    site.fallback = lambda _r: httpx.Response(500)
    async with _client(site) as client:
        result = await run_source(OtokocSource(_settings(OTOKOC_SITEMAP, budget=10), sleep=Sleeper()), db=db,
                                  client=client)
    assert result.listings == [] and result.fetched == 0
    assert len(result.errors) == 4 and "art arda 3 hata" in result.errors[-1]
    assert result.requests == 4  # sitemap + 3 failing details
    assert (await repo.get_source_health(db, "otokoc"))["state"] == "degraded"
    assert result.backlog == 6  # failed URLs stay unprocessed and are retried next run


async def test_rate_limit_stops_immediately(db: Database) -> None:
    site = _otokoc_site()
    site.fallback = lambda _r: httpx.Response(429)
    async with _client(site) as client:
        result = await run_source(OtokocSource(_settings(OTOKOC_SITEMAP, budget=10), sleep=Sleeper()), db=db,
                                  client=client)
    assert result.requests == 2 and result.errors == [f"{site.urls()[1]}: HTTP 429"]


async def test_gone_detail_is_recorded_and_not_retried(db: Database) -> None:
    site = _otokoc_site()
    site.fallback = lambda _r: httpx.Response(404)
    async with _client(site) as client:
        result = await run_source(OtokocSource(_settings(OTOKOC_SITEMAP, budget=1), sleep=Sleeper(),
                                               first_run_budget=0), db=db, client=client)
    assert len(result.gone) == 1 and result.fetched == 1 and result.errors == []
    known = await load_known_urls(db, ListingSource.OTOKOC)
    assert known[result.gone[0]]["fetched_at"] is not None


async def test_discovery_failure_marks_health_error(db: Database) -> None:
    site = Site()
    site.text(OTOKOC_SITEMAP, "oops", status=500)
    async with _client(site) as client:
        result = await run_source(OtokocSource(_settings(OTOKOC_SITEMAP), sleep=Sleeper()), db=db, client=client)
    assert result.errors == ["otokoc: liste alınamadı (HTTP 500)"]
    health = await repo.get_source_health(db, "otokoc")
    assert health["state"] == "error" and health["baseline_done"] == 0
    site = _otokoc_site()
    async with _client(site) as client:
        retry = await run_source(OtokocSource(_settings(OTOKOC_SITEMAP, budget=1), sleep=Sleeper()), db=db,
                                 client=client)
    assert retry.baseline is True  # the first *successful* run is the baseline


EMPTY_SITEMAP = '<?xml version="1.0"?><urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9"></urlset>'


async def test_empty_sitemap_does_not_remove_everything(db: Database) -> None:
    site = _otokoc_site()
    async with _client(site) as client:
        await run_source(OtokocSource(_settings(OTOKOC_SITEMAP, budget=0), sleep=Sleeper()), db=db, client=client)
    site.text(OTOKOC_SITEMAP, EMPTY_SITEMAP)
    async with _client(site) as client:
        result = await run_source(OtokocSource(_settings(OTOKOC_SITEMAP), sleep=Sleeper()), db=db, client=client)
    assert result.removed == [] and "liste boş geldi" in result.errors[0]
    assert (await repo.get_source_health(db, "otokoc"))["state"] == "error"
    assert len(await load_known_urls(db, ListingSource.OTOKOC)) == 6


async def test_empty_first_discovery_does_not_complete_the_baseline(db: Database) -> None:
    site = Site()
    site.text(OTOKOC_SITEMAP, EMPTY_SITEMAP)
    async with _client(site) as client:
        first = await run_source(OtokocSource(_settings(OTOKOC_SITEMAP), sleep=Sleeper()), db=db, client=client)
    assert first.errors and not first.baseline
    assert (await repo.get_source_health(db, "otokoc"))["baseline_done"] == 0
    site = _otokoc_site()
    async with _client(site) as client:
        second = await run_source(OtokocSource(_settings(OTOKOC_SITEMAP, budget=1), sleep=Sleeper()), db=db,
                                  client=client)
    assert second.baseline is True and second.listings[0].extra["baseline"] is True


# --------------------------------------------------------------------------- Renew (list pages)


async def test_renew_list_pages_need_no_detail_requests(db: Database) -> None:
    site = Site()
    body = _read("renew_list.html")
    site.text(RENEW_LIST, body)
    async with _client(site) as client:
        source = RenewSource(_settings("https://renewturkiye.com/sitemap.xml", budget=0), list_pages=1, sleep=Sleeper())
        first = await run_source(source, db=db, client=client)
        assert first.baseline and _ids(first) == ["365454", "365453", "365449"]
        assert first.requests == 1 and source.detail_requests == 0 and not first.budget_exhausted
        assert site.urls() == [RENEW_LIST]
        second = await run_source(RenewSource(_settings("x", budget=0), list_pages=1, sleep=Sleeper()), db=db,
                                  client=client)
        assert second.listings == [] and second.removed == []  # partial discovery never reports removals
        site.text(RENEW_LIST, body.replace("1310000", "1250000"))
        third = await run_source(RenewSource(_settings("x", budget=0), list_pages=1, sleep=Sleeper()), db=db,
                                 client=client)
    assert _ids(third) == ["365453"] and third.changed_urls == 1
    assert third.listings[0].price_text == "1.250.000 TL"
    assert third.listings[0].extra["discovery"] == "changed" and third.listings[0].extra["baseline"] is False


async def test_renew_missing_context_is_a_discovery_error(db: Database) -> None:
    site = Site()
    site.text(RENEW_LIST, "<html>bakım çalışması</html>")
    async with _client(site) as client:
        result = await run_source(RenewSource(_settings("x"), list_pages=1, sleep=Sleeper()), db=db, client=client)
    assert "liste alınamadı" in result.errors[0]


# --------------------------------------------------------------------------- politeness / safety


async def test_requests_are_spaced_by_delay(db: Database) -> None:
    site = _otokoc_site()
    sleeper = Sleeper()
    async with _client(site) as client:
        source = OtokocSource(_settings(OTOKOC_SITEMAP, budget=2), sleep=sleeper, clock=lambda: 100.0,
                              first_run_budget=0)
        await run_source(source, db=db, client=client)
    assert sleeper.calls == [2.5, 2.5]  # 3 requests, frozen clock -> full delay before #2 and #3


async def test_denied_and_foreign_urls_are_never_requested(db: Database) -> None:
    site = Site()
    site.text(OTOKOC_SITEMAP, '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">'
              "<url><loc>https://www.sahibinden.com/ilan/vasita-otomobil-x-1310352887/detay</loc></url>"
              "<url><loc>https://www.arabam.com/ilan/galeriden-satilik-x/y/45710672</loc></url>"
              "<url><loc>https://www.otokocikinciel.com/api/adverts/1</loc></url>"
              "<url><loc>https://renewturkiye.com/ilan/renault-clio-1</loc></url></urlset>")
    async with _client(site) as client:
        source = OtokocSource(_settings(OTOKOC_SITEMAP, budget=10), sleep=Sleeper())
        result = await run_source(source, db=db, client=client)
        assert result.discovered == 0 and result.listings == []
        for url in ("https://www.sahibinden.com/ilan/1310352887", "https://m.arabam.com/ilan/45710672",
                    "https://www.otokocikinciel.com/api/adverts/1", "https://example.com/ilan/x-1"):
            with pytest.raises(SourceError):
                await source.fetch_detail(client, url)
    assert site.urls() == [OTOKOC_SITEMAP]


async def test_download_document(tmp_path: Path) -> None:
    site = Site()
    pdf_url = "https://cdn.zugo.live/File/AracHavuzDosya/000/TEST/ekspertiz.pdf"
    site.routes[pdf_url] = lambda _r: httpx.Response(200, content=b"%PDF-1.4 test",
                                                     headers={"Content-Type": "application/pdf"})
    source = RenewSource(_settings("x"), sleep=Sleeper())
    async with _client(site) as client:
        path = await source.download_document(client, pdf_url, tmp_path / "docs")
        assert path is not None and path.suffix == ".pdf" and path.read_bytes() == b"%PDF-1.4 test"
        assert await source.download_document(client, "https://cdn.zugo.live/missing.pdf", tmp_path) is None
        with pytest.raises(SourceError):
            await source.download_document(client, "https://evil.example/x.pdf", tmp_path)
        with pytest.raises(SourceError):
            await source.download_document(client, "https://image5.sahibinden.com/expertise/x.pdf", tmp_path)
        with pytest.raises(SourceError):  # documents only: listing pages of the CDN host are not allowed
            await source.fetch_detail(client, "https://cdn.zugo.live/ilan/x-1")
    assert site.urls() == [pdf_url, "https://cdn.zugo.live/missing.pdf"]


def test_registry_builds_sources(settings: Settings) -> None:
    source = build_source("otokoc", settings)
    assert isinstance(source, OtokocSource) and source.settings.sitemap_url.endswith("/sitemap/adverts.xml")
    assert isinstance(build_source(ListingSource.RENEW, settings, list_pages=1), RenewSource)
    # U27 (2026-11-30 evening): only sahibinden + arabam (through the user's browser) - no corporate
    # crawler runs; every crawler stays registered, switched off
    assert [s.name.value for s in enabled_sources(settings)] == []
    settings.sources.renew.enabled = True
    settings.sources.otoshops.enabled = True
    settings.sources.toyota.enabled = True
    settings.sources.otokoc.enabled = True
    assert [type(s) for s in enabled_sources(settings)][:3] == [RenewSource, ToyotaSource, OtokocSource]
    assert [s.name.value for s in enabled_sources(settings)] == ["renew", "toyota", "otokoc", "otoshops"]
    with pytest.raises(ValueError, match="bilinmeyen kaynak"):
        build_source("sahibinden", settings)


async def test_link_source_url(db: Database) -> None:
    site = _otokoc_site()
    async with _client(site) as client:
        result = await run_source(OtokocSource(_settings(OTOKOC_SITEMAP, budget=1), sleep=Sleeper()), db=db,
                                  client=client)
    listing = result.listings[0]
    listing_id = await repo.upsert_listing(db, Listing(source=listing.source, source_listing_id=listing.source_listing_id,
                                                       visibility=listing.visibility, url=listing.url))
    await link_source_url(db, ListingSource.OTOKOC, listing.extra["source_url"], listing_id)
    known = await load_known_urls(db, ListingSource.OTOKOC)
    assert known[listing.extra["source_url"]]["listing_id"] == listing_id


# --------------------------------------------------------------------------- live (opt-in)


@pytest.mark.network
async def test_live_renew_newest_list_page() -> None:
    """One real request to renewturkiye.com (robots.txt allows /otomobil): cheapest-first list parses."""
    source = RenewSource(CorporateSourceSection(sitemap_url="https://renewturkiye.com/sitemap.xml"), list_pages=1)
    async with make_async_client() as client:
        entries = await source.discover(client)
    assert len(entries) >= 10
    prices = [(await source.fetch_detail(client, e.url)).price_text for e in entries[:5]]  # cached, no request
    amounts = [int(p.replace(".", "").replace(" TL", "")) for p in prices if p]
    assert amounts == sorted(amounts)  # 'priceasc' = cheapest first
    listing = await source.fetch_detail(client, entries[0].url)  # served from the list page, no request
    assert listing is not None and listing.price_text and listing.fields.get("km")
    assert source.requests == 1
