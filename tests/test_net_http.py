"""Shared HTTP client: the denylist (spec 1.1) is enforced before any byte is sent.

All tests use httpx.MockTransport; no real request is made. The mock records every request it
receives, so "never requested" is asserted directly.
"""

from __future__ import annotations

import time

import httpx
import pytest

from kelepir.config.settings import HttpSection, Settings
from kelepir.net import http as khttp
from kelepir.net.http import ForbiddenDomainError, HostGate, check_url, is_forbidden_host


class Recorder:
    """Mock handler: records requests, redirects a.example to ``redirect_to``."""

    def __init__(self, redirect_to: str | None = None) -> None:
        self.seen: list[httpx.Request] = []
        self.redirect_to = redirect_to

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.seen.append(request)
        if self.redirect_to and request.url.host == "a.example":
            return httpx.Response(302, headers={"Location": self.redirect_to})
        return httpx.Response(200, text="ok")

    @property
    def hosts(self) -> list[str]:
        return [r.url.host for r in self.seen]


@pytest.mark.parametrize(
    "host",
    [
        "sahibinden.com",
        "SAHIBINDEN.COM",
        "www.sahibinden.com",
        "secure.sahibinden.com",
        "image5.sahibinden.com",
        "www.sahibinden.com.",
        "arabam.com",
        "www.arabam.com",
        "Foo.Bar.ARABAM.com",
        "i0.shbdn.com",
        " arabam.com ",
    ],
)
def test_forbidden_hosts(host: str) -> None:
    assert is_forbidden_host(host)


@pytest.mark.parametrize(
    "host",
    ["", None, "example.com", "notsahibinden.com", "sahibinden.com.evil.org", "arabam.co", "arabamcom.net",
     "renewturkiye.com", "www.toyota.com.tr", "api.telegram.org", "tsb.org.tr"],
)
def test_allowed_hosts(host: str | None) -> None:
    assert not is_forbidden_host(host)


def test_extra_denylist_only_adds() -> None:
    assert is_forbidden_host("cdn.example.org", extra=["example.org"])
    assert is_forbidden_host("www.sahibinden.com", extra=[])


@pytest.mark.parametrize(
    "url",
    [
        "https://www.sahibinden.com/ilan/vasita-otomobil-toyota-1234567890/detay",
        "http://ARABAM.COM/ilan/galeriden-satilik/40010839",
        "https://user:pw@m.sahibinden.com:443/x?y=1",
        "www.sahibinden.com/ilan/1234567890",
    ],
)
def test_check_url_raises(url: str) -> None:
    with pytest.raises(ForbiddenDomainError) as excinfo:
        check_url(url)
    assert excinfo.value.host and excinfo.value.url
    assert "yasaklı" in str(excinfo.value)


def test_check_url_allows_corporate() -> None:
    check_url("https://renewturkiye.com/ilan/renault-megane-123")
    check_url("/relative/path")


@pytest.mark.parametrize(
    "url",
    [
        "https://www.dod.com.tr/",
        "https://carvak.com/tr/ikinci-el/renault-megane?id=541499",
        "https://m.borusannext.com/",
        "https://www.spoticar.com.tr/ikinci-el-araclar",
        "borusannext.com/arac/123456",
    ],
)
def test_browser_only_gozcu_sites_are_built_in(url: str) -> None:
    """decisions.md U12: the four Gözcü sites are refused by every client, without extra_denylist."""
    with pytest.raises(ForbiddenDomainError):
        check_url(url)
    assert set(khttp.BROWSER_ONLY_DOMAINS) <= set(khttp.NEVER_FETCH_DOMAINS)
    assert set(khttp.DENYLIST_DOMAINS) <= set(khttp.NEVER_FETCH_DOMAINS)


@pytest.mark.parametrize("host", ["dod.com", "notcarvak.com", "spoticar.com", "borusan.com", "carvak.com.evil.org"])
def test_browser_only_lookalikes_are_allowed(host: str) -> None:
    assert not is_forbidden_host(host)


def test_sync_client_blocks_gozcu_sites_without_sending() -> None:
    rec = Recorder(redirect_to="https://www.spoticar.com.tr/arac/1")
    with khttp.make_client(transport_inner=httpx.MockTransport(rec), min_interval_s=0) as client:
        for url in ("https://www.dod.com.tr/arac/123456", "https://carvak.com/tr/x?id=541499"):
            with pytest.raises(ForbiddenDomainError):
                client.get(url)
        assert rec.seen == []
        with pytest.raises(ForbiddenDomainError):
            client.get("https://a.example/r")  # a redirect hop to a Gözcü site is refused too
    assert rec.hosts == ["a.example"]


def test_sync_client_blocks_without_sending() -> None:
    rec = Recorder()
    with khttp.make_client(transport_inner=httpx.MockTransport(rec), min_interval_s=0) as client:
        for url in ("https://www.sahibinden.com/ilan/1", "https://WWW.ARABAM.COM/x", "https://sahibinden.com./"):
            with pytest.raises(ForbiddenDomainError):
                client.get(url)
        assert rec.seen == []
        assert client.get("https://example.com/ok").status_code == 200
    assert rec.hosts == ["example.com"]


def test_sync_client_blocks_redirect_to_forbidden() -> None:
    rec = Recorder(redirect_to="https://www.arabam.com/ilan/galeriden/40010839")
    with khttp.make_client(transport_inner=httpx.MockTransport(rec), min_interval_s=0) as client:
        with pytest.raises(ForbiddenDomainError) as excinfo:
            client.get("https://a.example/track?id=1")
        assert excinfo.value.host == "www.arabam.com"
        assert excinfo.value.url.endswith("/40010839")  # ID can be parsed offline
    assert rec.hosts == ["a.example"]  # the redirect target was never requested


def test_redirect_blocked_even_without_follow() -> None:
    rec = Recorder(redirect_to="//m.sahibinden.com/ilan/123")
    with khttp.make_client(transport_inner=httpx.MockTransport(rec), min_interval_s=0,
                           follow_redirects=False) as client:
        with pytest.raises(ForbiddenDomainError):
            client.get("https://a.example/r")
    assert rec.hosts == ["a.example"]


def test_allowed_redirects_are_followed() -> None:
    rec = Recorder(redirect_to="https://b.example/final")
    with khttp.make_client(transport_inner=httpx.MockTransport(rec), min_interval_s=0) as client:
        response = client.get("https://a.example/start")
    assert response.status_code == 200 and rec.hosts == ["a.example", "b.example"]


def test_user_agent_and_settings() -> None:
    rec = Recorder()
    settings = Settings(http=HttpSection(extra_denylist=["blocked.example"], min_interval_s=0))
    with khttp.make_client(settings, transport_inner=httpx.MockTransport(rec)) as client:
        client.get("https://example.com/")
        with pytest.raises(ForbiddenDomainError):
            client.get("https://x.blocked.example/")
        with pytest.raises(ForbiddenDomainError):
            client.get("https://www.sahibinden.com/")  # built-ins stay even with extra entries
    assert rec.seen[0].headers["User-Agent"] == "KelepirRadar/1.0 (kisisel kullanim)"
    assert len(rec.seen) == 1


def test_bypass_kwargs_are_rejected() -> None:
    with pytest.raises(TypeError):
        khttp.make_client(mounts={"all://": httpx.MockTransport(Recorder())})
    with pytest.raises(TypeError):
        khttp.make_client(transport=httpx.MockTransport(Recorder()))
    with pytest.raises(ValueError):
        khttp.make_client(user_agent="Kişisel")


def test_extra_request_hooks_still_guarded() -> None:
    rec = Recorder()
    calls: list[str] = []
    hooks = {"request": [lambda r: calls.append(str(r.url))]}
    with khttp.make_client(transport_inner=httpx.MockTransport(rec), min_interval_s=0, event_hooks=hooks) as client:
        with pytest.raises(ForbiddenDomainError):
            client.get("https://www.sahibinden.com/")
        client.get("https://example.com/")
    assert calls == ["https://example.com/"]  # the guard hook runs first and stops the request


async def test_async_client_blocks_and_redirects() -> None:
    rec = Recorder(redirect_to="https://www.sahibinden.com/ilan/1234567890")
    async with khttp.make_async_client(transport_inner=httpx.MockTransport(rec), min_interval_s=0) as client:
        with pytest.raises(ForbiddenDomainError):
            await client.get("https://arabam.com/")
        with pytest.raises(ForbiddenDomainError):
            await client.get("https://a.example/redirect")
        assert (await client.get("https://example.com/")).status_code == 200
    assert rec.hosts == ["a.example", "example.com"]


def test_host_gate_reserves_slots() -> None:
    clock = [100.0]
    gate = HostGate(2.5, clock=lambda: clock[0])
    assert gate.reserve("a.example") == 0.0
    assert gate.reserve("A.EXAMPLE") == pytest.approx(2.5)
    assert gate.reserve("a.example") == pytest.approx(5.0)
    assert gate.reserve("b.example") == 0.0
    clock[0] = 110.0
    assert gate.reserve("a.example") == 0.0
    assert HostGate(0).reserve("x") == 0.0


# time.monotonic() ticks in ~15.6 ms steps on Windows / Python 3.12 (GetTickCount64); the gate and
# the test both read it, so an exact 0.15 s wait can measure up to two ticks shorter. The exact
# slot arithmetic is covered with a fake clock above; these tests only prove that a wait happens.
CLOCK_SLACK_S = 0.035


def test_min_interval_is_applied_per_host() -> None:
    rec = Recorder()
    with khttp.make_client(transport_inner=httpx.MockTransport(rec), min_interval_s=0.15) as client:
        start = time.monotonic()
        client.get("https://a1.example/")
        client.get("https://b1.example/")  # other host: no wait
        assert time.monotonic() - start < 0.12
        client.get("https://a1.example/again")  # same host: waits for the slot
        assert time.monotonic() - start >= 0.15 - CLOCK_SLACK_S


async def test_async_min_interval() -> None:
    rec = Recorder()
    async with khttp.make_async_client(transport_inner=httpx.MockTransport(rec), min_interval_s=0.1) as client:
        start = time.monotonic()
        await client.get("https://c.example/1")
        await client.get("https://c.example/2")
        assert time.monotonic() - start >= 0.1 - CLOCK_SLACK_S


@pytest.mark.network
def test_network_denylist_real_client() -> None:
    """With real transports the guard still raises before connecting (no request is made)."""
    with khttp.make_client() as client:
        with pytest.raises(ForbiddenDomainError):
            client.get("https://www.sahibinden.com/")
