"""Shared HTTP client factory (spec 1.1). ALL outgoing HTTP of the app goes through here.

Guarantees:
- Requests to sahibinden.com, arabam.com (plus sahibinden's static CDN shbdn.com), the browser-only
  Gözcü sites (sahibinden, arabam; decisions.md U12, U20, U22; the hosts of the removed Gözcü sites
  stay refused) or any of their subdomains raise :class:`ForbiddenDomainError` *before anything is
  sent*. Matching is case-insensitive and ignores a trailing dot. Redirect hops are checked too: a
  redirect whose ``Location`` points to a denied host raises (the target is never requested), and
  every hop httpx follows passes the same guard (event hook + transport, defence in depth).
- Polite ASCII User-Agent ``KelepirRadar/1.0 (kisisel kullanim)``.
- Per-host minimum interval between requests (slots are reserved, so it also holds under
  concurrency).

The built-in denylist cannot be reduced; settings (``http.extra_denylist``) can only add hosts.
"""

from __future__ import annotations

import asyncio
import ssl
import threading
import time
from collections.abc import Callable, Iterable, Mapping
from typing import Any

import httpx

from kelepir.core.errors import KelepirError

# shbd.io: sahibinden's share short links (2026-12-01) - only the user's browser (Gözcü) follows them.
DENYLIST_DOMAINS: tuple[str, ...] = ("sahibinden.com", "arabam.com", "shbdn.com", "shbd.io")
# Hosts of the Gözcü sites the user removed (decisions.md U12, U20, U22): the app never requests them
# either (a link to them is only parsed).
BROWSER_ONLY_DOMAINS: tuple[str, ...] = ("borusannext.com", "dod.com.tr", "spoticar.com.tr", "carvak.com")
# Everything the shared clients refuse before sending (the built-in part cannot be reduced).
NEVER_FETCH_DOMAINS: tuple[str, ...] = (*DENYLIST_DOMAINS, *BROWSER_ONLY_DOMAINS)
USER_AGENT = "KelepirRadar/1.0 (kisisel kullanim)"
DEFAULT_TIMEOUT_S = 20.0
DEFAULT_MIN_INTERVAL_S = 2.5
_REDIRECT_CODES = frozenset({301, 302, 303, 307, 308})
_FORBIDDEN_KWARGS = frozenset({"transport", "mounts", "proxy", "app"})


class ForbiddenDomainError(KelepirError):
    """A request (or redirect) targeted a denied host. ``url`` lets callers parse IDs offline."""

    def __init__(self, url: str, host: str) -> None:
        super().__init__(f"istek engellendi: {host} yasaklı alan adı (yalnız tarayıcıdan okunan site; "
                         "uygulama asla istek göndermez)")
        self.url = url
        self.host = host


# --------------------------------------------------------------------------- host checks


def normalize_host(host: str) -> str:
    """Lower-case, strip brackets/whitespace/trailing dot, IDNA-encode non-ASCII names."""
    value = host.strip().lower()
    if value.startswith("[") and value.endswith("]"):
        value = value[1:-1]
    value = value.rstrip(".")
    if not value.isascii():
        try:
            value = value.encode("idna").decode("ascii")
        except UnicodeError:
            pass
    return value


def is_forbidden_host(host: str | None, extra: Iterable[str] = ()) -> bool:
    """True if ``host`` is a denied domain (:data:`NEVER_FETCH_DOMAINS` or ``extra``) or a
    subdomain of one."""
    if not host:
        return False
    candidate = normalize_host(host)
    for domain in (*NEVER_FETCH_DOMAINS, *extra):
        denied = normalize_host(domain)
        if denied and (candidate == denied or candidate.endswith("." + denied)):
            return True
    return False


def _parse(url: str | httpx.URL) -> httpx.URL:
    if isinstance(url, httpx.URL):
        return url
    text = str(url).strip()
    parsed = httpx.URL(text)
    if not parsed.host and text and not text.startswith("/"):
        # Scheme-less input such as "www.sahibinden.com/ilan/123".
        parsed = httpx.URL("http://" + text)
    return parsed


def check_url(url: str | httpx.URL, *, extra: Iterable[str] = ()) -> None:
    """Raise :class:`ForbiddenDomainError` if ``url`` targets a denied host (no network)."""
    parsed = _parse(url)
    if is_forbidden_host(parsed.host, extra):
        raise ForbiddenDomainError(str(parsed), parsed.host)


def _guard_request(request: httpx.Request, extra: tuple[str, ...]) -> None:
    if is_forbidden_host(request.url.host, extra):
        raise ForbiddenDomainError(str(request.url), request.url.host)


def _guard_redirect(request: httpx.Request, response: httpx.Response, extra: tuple[str, ...]) -> None:
    if response.status_code not in _REDIRECT_CODES:
        return
    location = response.headers.get("location")
    if not location:
        return
    try:
        target = request.url.join(location)
    except httpx.InvalidURL:
        return
    if is_forbidden_host(target.host, extra):
        raise ForbiddenDomainError(str(target), target.host)


# --------------------------------------------------------------------------- rate limiting


class HostGate:
    """Per-host minimum interval. ``reserve`` books the next slot and returns the wait time."""

    def __init__(self, min_interval_s: float, *, clock: Callable[[], float] = time.monotonic) -> None:
        self.min_interval_s = max(0.0, float(min_interval_s))
        self._clock = clock
        self._next_free: dict[str, float] = {}
        self._lock = threading.Lock()

    def reserve(self, host: str) -> float:
        if self.min_interval_s <= 0:
            return 0.0
        key = normalize_host(host)
        with self._lock:
            current = self._clock()
            start = max(current, self._next_free.get(key, current))
            self._next_free[key] = start + self.min_interval_s
            return start - current


# --------------------------------------------------------------------------- transports


class GuardedTransport(httpx.BaseTransport):
    """Sync transport wrapper: denylist check, redirect check and per-host pacing."""

    def __init__(self, inner: httpx.BaseTransport, *, extra: tuple[str, ...], gate: HostGate) -> None:
        self._inner = inner
        self._extra = extra
        self._gate = gate

    def handle_request(self, request: httpx.Request) -> httpx.Response:
        _guard_request(request, self._extra)
        wait = self._gate.reserve(request.url.host)
        if wait > 0:
            time.sleep(wait)
        response = self._inner.handle_request(request)
        try:
            _guard_redirect(request, response, self._extra)
        except ForbiddenDomainError:
            response.close()
            raise
        return response

    def close(self) -> None:
        self._inner.close()


class AsyncGuardedTransport(httpx.AsyncBaseTransport):
    """Async transport wrapper: denylist check, redirect check and per-host pacing."""

    def __init__(self, inner: httpx.AsyncBaseTransport, *, extra: tuple[str, ...], gate: HostGate) -> None:
        self._inner = inner
        self._extra = extra
        self._gate = gate

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        _guard_request(request, self._extra)
        wait = self._gate.reserve(request.url.host)
        if wait > 0:
            await asyncio.sleep(wait)
        response = await self._inner.handle_async_request(request)
        try:
            _guard_redirect(request, response, self._extra)
        except ForbiddenDomainError:
            await response.aclose()
            raise
        return response

    async def aclose(self) -> None:
        await self._inner.aclose()


# --------------------------------------------------------------------------- factories


def _http_settings(settings: Any) -> Any:
    """Accept a full Settings object, its ``http`` section, or None."""
    if settings is None:
        return None
    return getattr(settings, "http", settings)


def _options(
    settings: Any,
    *,
    timeout: float | None,
    min_interval_s: float | None,
    extra_denylist: Iterable[str],
    user_agent: str | None,
    headers: Mapping[str, str] | None,
    kwargs: Mapping[str, Any],
) -> tuple[dict[str, str], float, HostGate, tuple[str, ...], str | None, Any]:
    bad = _FORBIDDEN_KWARGS & set(kwargs)
    if bad:
        raise TypeError(f"not allowed (would bypass the guard): {sorted(bad)}; use transport_inner/proxy")
    cfg = _http_settings(settings)
    agent = user_agent or (cfg.user_agent if cfg is not None else USER_AGENT)
    if not agent.isascii():
        raise ValueError("User-Agent must be ASCII")
    merged_headers = {"User-Agent": agent}
    merged_headers.update(headers or {})
    effective_timeout = timeout if timeout is not None else (cfg.timeout_s if cfg is not None else DEFAULT_TIMEOUT_S)
    interval = (
        min_interval_s
        if min_interval_s is not None
        else (cfg.min_interval_s if cfg is not None else DEFAULT_MIN_INTERVAL_S)
    )
    extra = tuple(getattr(cfg, "extra_denylist", ()) or ()) + tuple(extra_denylist)
    proxy = getattr(cfg, "proxy", None) if cfg is not None else None
    ca_bundle: Any = getattr(cfg, "ca_bundle", None) if cfg is not None else None
    # httpx 0.28 deprecates string paths for ``verify``; pass an SSL context instead.
    verify: Any = ssl.create_default_context(cafile=str(ca_bundle)) if ca_bundle else True
    return merged_headers, effective_timeout, HostGate(interval), extra, proxy, verify


def make_client(
    settings: Any = None,
    *,
    transport_inner: httpx.BaseTransport | None = None,
    timeout: float | None = None,
    min_interval_s: float | None = None,
    extra_denylist: Iterable[str] = (),
    user_agent: str | None = None,
    headers: Mapping[str, str] | None = None,
    follow_redirects: bool = True,
    event_hooks: Mapping[str, list[Callable[..., Any]]] | None = None,
    **kwargs: Any,
) -> httpx.Client:
    """Create the guarded synchronous client.

    ``settings``: ``Settings`` or its ``http`` section (UA, timeout, interval, extra denylist,
    proxy, CA bundle). ``transport_inner`` replaces the network transport (tests:
    ``httpx.MockTransport``); it is always wrapped by the guard.
    """
    hdrs, tmo, gate, extra, proxy, verify = _options(
        settings,
        timeout=timeout,
        min_interval_s=min_interval_s,
        extra_denylist=extra_denylist,
        user_agent=user_agent,
        headers=headers,
        kwargs=kwargs,
    )
    inner = transport_inner or httpx.HTTPTransport(proxy=proxy, verify=verify)

    def _hook(request: httpx.Request) -> None:
        _guard_request(request, extra)

    hooks = {k: list(v) for k, v in (event_hooks or {}).items()}
    hooks["request"] = [_hook, *hooks.get("request", [])]
    return httpx.Client(
        transport=GuardedTransport(inner, extra=extra, gate=gate),
        timeout=tmo,
        follow_redirects=follow_redirects,
        headers=hdrs,
        event_hooks=hooks,
        **kwargs,
    )


def make_async_client(
    settings: Any = None,
    *,
    transport_inner: httpx.AsyncBaseTransport | None = None,
    timeout: float | None = None,
    min_interval_s: float | None = None,
    extra_denylist: Iterable[str] = (),
    user_agent: str | None = None,
    headers: Mapping[str, str] | None = None,
    follow_redirects: bool = True,
    event_hooks: Mapping[str, list[Callable[..., Any]]] | None = None,
    **kwargs: Any,
) -> httpx.AsyncClient:
    """Create the guarded asynchronous client (same options as :func:`make_client`)."""
    hdrs, tmo, gate, extra, proxy, verify = _options(
        settings,
        timeout=timeout,
        min_interval_s=min_interval_s,
        extra_denylist=extra_denylist,
        user_agent=user_agent,
        headers=headers,
        kwargs=kwargs,
    )
    inner = transport_inner or httpx.AsyncHTTPTransport(proxy=proxy, verify=verify)

    async def _hook(request: httpx.Request) -> None:
        _guard_request(request, extra)

    hooks = {k: list(v) for k, v in (event_hooks or {}).items()}
    hooks["request"] = [_hook, *hooks.get("request", [])]
    return httpx.AsyncClient(
        transport=AsyncGuardedTransport(inner, extra=extra, gate=gate),
        timeout=tmo,
        follow_redirects=follow_redirects,
        headers=hdrs,
        event_hooks=hooks,
        **kwargs,
    )
