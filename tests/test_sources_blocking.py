"""Bot-challenge detection and the 24 h back-off (sources/blocking.py, hooked into sources/base.py).

Block signatures from docs/research/more_sources.json (integrator_notes): 403/429/503 with
``cf-mitigated``, a 'Just a moment...' title, Akamai 'Access Denied' (AkamaiGHost) and Akamai
'Challenge Validation'. All HTTP is an httpx.MockTransport behind kelepir.net.http (no network).
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import timedelta
from pathlib import Path

import httpx
import pytest

from kelepir.config.settings import CorporateSourceSection
from kelepir.core.timeutil import now, to_db
from kelepir.db import repo
from kelepir.db.connection import Database
from kelepir.net.http import make_async_client
from kelepir.sources.base import run_source
from kelepir.sources.blocking import (
    BLOCK_BACKOFF,
    BLOCKED_STATE,
    SourceBlockedError,
    backoff_key,
    blocked_until,
    detect_block,
    detect_block_response,
    raise_if_blocked,
    record_block,
)
from kelepir.sources.ford2el import Ford2ElSource

NEW = Path(__file__).resolve().parent / "fixtures" / "sources" / "new"
FORD_SITEMAP = "https://www.fordikinciel.com/sitemap.xml"
CF_PAGE = "<!DOCTYPE html><html><head><title>Just a moment...</title></head><body>cf</body></html>"
AKAMAI_PAGE = ("<HTML><HEAD><TITLE>Access Denied</TITLE></HEAD><BODY><H1>Access Denied</H1>You don't have permission "
               "to access this server. Reference #18.1234</BODY></HTML>")
CHALLENGE_PAGE = "<html><head><title>Challenge Validation</title></head><body>please wait</body></html>"


def _read(name: str) -> str:
    return (NEW / name).read_text(encoding="utf-8")


# --------------------------------------------------------------------------- detection (pure)


@pytest.mark.parametrize(
    ("status", "headers", "body", "kind"),
    [
        (403, {"cf-mitigated": "challenge", "server": "cloudflare"}, CF_PAGE, "cloudflare_challenge"),
        (429, {"CF-Mitigated": "challenge"}, "", "cloudflare_challenge"),
        (503, {"cf-mitigated": "challenge"}, "<html></html>", "cloudflare_challenge"),
        (200, {}, CF_PAGE, "just_a_moment"),
        (503, {"server": "cloudflare"}, "<title> Just a moment…</title>", "just_a_moment"),
        (403, {"Server": "AkamaiGHost"}, AKAMAI_PAGE, "akamai_denied"),
        (403, {"server": "nginx"}, AKAMAI_PAGE, "akamai_denied"),
        (200, {"content-type": "text/html"}, CHALLENGE_PAGE, "challenge_validation"),
        (200, {"content-type": "text/html"}, "<html><body><p>Challenge Validation</p></body></html>",
         "challenge_validation"),
        (403, {"server": "cloudflare"}, "<html><head><title>Attention Required! | Cloudflare</title></head></html>",
         "cloudflare_block"),
        (403, {"server": "cloudflare"},
         "<title>Access denied | intercity2.com used Cloudflare to restrict access</title>", "cloudflare_block"),
    ],
)
def test_block_signatures(status: int, headers: dict[str, str], body: str, kind: str) -> None:
    signal = detect_block(status, headers, body)
    assert signal is not None and signal.kind == kind and signal.status == status
    assert signal.label_tr  # Turkish label for health / errors


@pytest.mark.parametrize(
    ("status", "headers", "body"),
    [
        (200, {"content-type": "text/html"}, _read("ford2el_detail_megane.html")),
        (200, {"content-type": "application/json"}, _read("intercity_search_page1.json")),
        (403, {"server": "Microsoft-IIS/10.0"}, "<html><title>403 - Forbidden</title></html>"),  # plain 403: not a bot wall
        (429, {}, "Too Many Requests"),
        (200, {"cf-mitigated": "challenge"}, "<html>ok</html>"),  # the header counts only on 403/429/503
        (404, {"server": "cloudflare"}, "<html><title>Not found</title></html>"),
        (404, {"server": "AkamaiGHost"}, "<html><title>Not Found</title></html>"),  # sold car on an Akamai edge
        (410, {"server": "AkamaiGHost"}, ""),
        (404, {"server": "cloudflare"}, "<title>Attention Required! | Cloudflare</title>"),  # only refusals count
        (200, {"content-type": "text/html"}, "<html><body>" + "x" * 30_000 + "Challenge Validation</body></html>"),
    ],
)
def test_normal_pages_are_not_blocks(status: int, headers: dict[str, str], body: str) -> None:
    assert detect_block(status, headers, body) is None


def test_response_helpers() -> None:
    request = httpx.Request("GET", "https://www.example.com/x")
    blocked = httpx.Response(403, headers={"cf-mitigated": "challenge"}, text=CF_PAGE, request=request)
    assert detect_block_response(blocked).kind == "cloudflare_challenge"
    with pytest.raises(SourceBlockedError) as info:
        raise_if_blocked(blocked, source="ford2el")
    assert info.value.url == "https://www.example.com/x" and info.value.source == "ford2el"
    assert "bot engeli" in info.value.message and "HTTP 403" in info.value.message
    pdf = httpx.Response(200, headers={"content-type": "application/pdf"}, content=b"%PDF-1.4 Just a moment...")
    assert detect_block_response(pdf) is None  # binary bodies are never sniffed
    raise_if_blocked(httpx.Response(200, text="<html><title>Ford 2.El</title></html>"), source="ford2el")


# --------------------------------------------------------------------------- back-off state


async def test_record_block_sets_health_and_24h_backoff(db: Database) -> None:
    error = SourceBlockedError("intercity", "https://intercity2.com/api/search/", detect_block(403, {"cf-mitigated": "x"},
                                                                                              ""))
    at = now()
    until = await record_block(db, "intercity", error, expected_gap_s=7200, at=at,
                               backoff=timedelta(hours=1))  # shorter requests are raised to 24 h
    assert until - at == BLOCK_BACKOFF == timedelta(hours=24)
    health = await repo.get_source_health(db, "intercity")
    assert health["state"] == BLOCKED_STATE and "bot engeli" in health["last_error"]
    assert health["expected_gap_s"] == 7200 and health["last_ok_at"] is None
    assert await blocked_until(db, "intercity", at=at + timedelta(hours=23)) == until
    assert await blocked_until(db, "intercity", at=at + timedelta(hours=24, seconds=1)) is None
    assert await blocked_until(db, "otoshops") is None
    await repo.set_state(db, backoff_key("otoshops"), "garbage")
    assert await blocked_until(db, "otoshops") is None


# --------------------------------------------------------------------------- run_source integration


class Site:
    def __init__(self) -> None:
        self.routes: dict[str, Callable[[httpx.Request], httpx.Response]] = {}
        self.requests: list[str] = []

    def handler(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(str(request.url))
        route = self.routes.get(str(request.url))
        return route(request) if route else httpx.Response(404)


async def _no_sleep(_seconds: float) -> None:
    return None


def _client(site: Site) -> httpx.AsyncClient:
    return make_async_client(transport_inner=httpx.MockTransport(site.handler), min_interval_s=0)


def _ford(budget: int = 5) -> Ford2ElSource:
    section = CorporateSourceSection(sitemap_url=FORD_SITEMAP, max_details_per_run=budget, delay_s=0)
    return Ford2ElSource(section, sleep=_no_sleep, first_run_budget=0)  # the given budget also when initial


async def test_challenge_on_the_sitemap_blocks_the_source_for_24h(db: Database) -> None:
    site = Site()
    site.routes[FORD_SITEMAP] = lambda _r: httpx.Response(403, headers={"cf-mitigated": "challenge"}, text=CF_PAGE)
    async with _client(site) as client:
        first = await run_source(_ford(), db=db, client=client)
        assert first.blocked and first.requests == 1 and "bot engeli" in first.errors[0]
        health = await repo.get_source_health(db, "ford2el")
        assert health["state"] == "blocked" and health["baseline_done"] == 0
        second = await run_source(_ford(), db=db, client=client)  # within 24 h: not a single request
    assert second.blocked and second.requests == 0 and "istek atılmıyor" in second.errors[0]
    assert site.requests == [FORD_SITEMAP]

    # Back-off over (state moved into the past): the source is polled again.
    await repo.set_state(db, backoff_key("ford2el"), to_db(now() - timedelta(minutes=1)))
    site.routes[FORD_SITEMAP] = lambda _r: httpx.Response(200, text=_read("ford2el_sitemap.xml"))
    async with _client(site) as client:
        third = await run_source(_ford(budget=0), db=db, client=client)
    assert not third.blocked and third.discovered == 11 and third.errors == []
    assert (await repo.get_source_health(db, "ford2el"))["state"] == "ok"


async def test_challenge_on_a_detail_page_stops_at_once_and_keeps_earlier_listings(db: Database) -> None:
    site = Site()
    site.routes[FORD_SITEMAP] = lambda _r: httpx.Response(200, text=_read("ford2el_sitemap.xml"))
    # Candidates run newest id first: 151393 (answers normally), then 151376 (challenge), ...
    newest = "https://www.fordikinciel.com/fiat-egea-16_multijet_easy_plus-2025-sedan-dizel-araba-151393"
    site.routes[newest] = lambda _r: httpx.Response(200, text=_read("ford2el_detail_megane.html"))
    calls = {"n": 0}

    def akamai(_request: httpx.Request) -> httpx.Response:
        calls["n"] += 1
        return httpx.Response(403, headers={"server": "AkamaiGHost"}, text=AKAMAI_PAGE)

    for url in ("https://www.fordikinciel.com/renault-megane-15_blue_dci_icon-2022-sedan-dizel-araba-151376",
                "https://www.fordikinciel.com/renault-clio-13_tce_icon_edc-2020-hatchback_5_kapi-benzin-araba-149694",
                "https://www.fordikinciel.com/toyota-corolla-15_vision_multidrive_s-2024-sedan-benzin-araba-148108",
                "https://www.fordikinciel.com/audi-q2-16_tdi_design_stronic-2020-suv-dizel-araba-147088",
                "https://www.fordikinciel.com/dacia-duster-10_tce_comfort-2023-suv-benzin_lpg-araba-150782"):
        site.routes[url] = akamai
    async with _client(site) as client:
        result = await run_source(_ford(budget=10), db=db, client=client)
    assert result.blocked and calls["n"] == 1  # stopped after the first challenge, no further request
    assert [listing.source_listing_id for listing in result.listings] == ["151393"]  # fetched before the block
    assert result.requests == 3  # sitemap + 1 detail + the challenged detail
    health = await repo.get_source_health(db, "ford2el")
    assert health["state"] == "blocked" and health["baseline_done"] == 1  # inventory was recorded
    assert await blocked_until(db, "ford2el") is not None
    assert "Akamai" in result.errors[-1]


async def test_akamai_404_on_detail_pages_is_gone_not_a_block(db: Database) -> None:
    site = Site()
    site.routes[FORD_SITEMAP] = lambda _r: httpx.Response(200, text=_read("ford2el_sitemap.xml"))

    def handler(request: httpx.Request) -> httpx.Response:  # every detail: 404 from an Akamai edge (sold)
        site.requests.append(str(request.url))
        route = site.routes.get(str(request.url))
        if route is not None:
            return route(request)
        return httpx.Response(404, headers={"server": "AkamaiGHost"}, text="<title>Not Found</title>")

    async with make_async_client(transport_inner=httpx.MockTransport(handler), min_interval_s=0) as client:
        result = await run_source(_ford(budget=3), db=db, client=client)
    assert not result.blocked and len(result.gone) == 3 and result.errors == []
    assert await blocked_until(db, "ford2el") is None
    assert (await repo.get_source_health(db, "ford2el"))["state"] == "ok"


async def test_plain_rate_limit_is_not_a_block(db: Database) -> None:
    site = Site()
    site.routes[FORD_SITEMAP] = lambda _r: httpx.Response(429, text="Too Many Requests")
    async with _client(site) as client:
        result = await run_source(_ford(), db=db, client=client)
    assert not result.blocked and "liste alınamadı" in result.errors[0]
    assert (await repo.get_source_health(db, "ford2el"))["state"] == "error"
    assert await blocked_until(db, "ford2el") is None
