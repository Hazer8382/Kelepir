"""Corporate source interface (spec 4.3). Owner: F (inputs).

Sitemap diff (table ``source_url``) -> fetch at most ``max_details_per_run`` new/changed detail
pages, ``delay_s`` apart (conditional requests where possible) via ``kelepir.net.http`` ->
``parse_detail`` (pure) -> RawListing (visibility full_inventory, seller corporate_fixed,
channel corporate, structured facts with source corporate_json). Drop personal data (personelgsm
etc.). First successful run = baseline (``source_health.baseline_done``): the current stock, which
the pipeline evaluates quietly ('Mevcut stok': panel only, no alerts, no automatic AI).

Per-listing flags for the pipeline live in ``RawListing.extra``:
- ``baseline``: True for listings that were already online during the baseline run (current
  stock: quiet verdict, no alert, no automatic AI) -- including ones fetched later from the backlog;
- ``discovery``: ``new`` (first seen after the baseline), ``changed`` (lastmod / data changed) or
  ``backlog`` (known URL fetched later because of the request budget);
- ``source_url``: the detail URL (call :func:`link_source_url` after ``repo.upsert_listing``).

``source_url.lastmod`` stores a version marker (sitemap lastmod as ISO text, or a data fingerprint
``fp:<hash>`` for sources without lastmod): for processed rows the version they were processed
with (a newer one triggers a refetch), for unprocessed rows the newest one seen (keeps the backlog
ordered when the sitemap answers 304). ``fetched_at`` NULL = not processed yet, so a failed fetch
is retried in the next run.

Every response passes ``blocking.raise_if_blocked``: a bot challenge stops the run at once, sets
``source_health.state = 'blocked'`` and a back-off of at least 24 h during which ``run_source``
sends no request at all (``SourceRunResult.blocked``). Blocks are never worked around.

Current stock (user request 2026-11-30: the app must not miss opportunities already on sale):
- **initial phase**: until every URL of the current listing has been processed once
  (``app_state sources.<name>.initial_done_at``), a run may fetch up to the first-run budget
  (``sources.<name>.first_run_max_details``, default :data:`FIRST_RUN_BUDGET` = 400 detail pages,
  still ``delay_s`` >= 2.5 s apart) instead of the small regular ``max_details_per_run``. A parser
  upgrade (:attr:`CorporateSource.parser_version`, e.g. photos added) puts the processed URLs of
  the current listing back into the backlog once, so stored listings get the new fields;
- **daily re-check** (small budget, :data:`RECHECK_BUDGET` per run): listings that are tracked or
  whose latest verdict is ALINIR / ARA / RİSKLİ AMA UCUZ are fetched again once a day when the
  discovery cannot see their changes -- sources without any version marker (Otokoç, Ford 2.El,
  Otoshops: no sitemap lastmod) while they are still listed, and partial discoveries (Renew below
  the price ceiling, Intercity's price band) when they were not seen; a price-only ALINMAZ
  (decision row 10) is re-checked every 3 days on the unversioned sources. A changed data
  fingerprint makes the listing ``discovery='changed'`` (alert-worthy), otherwise ``'recheck'``;
- ``run_source(..., sink=)`` hands listings over in batches during a long run; a URL is marked
  processed only after its listing was delivered (or returned), so a crash re-fetches instead of
  losing it;
- ``SourceRunResult.removed_listing_ids`` (left a complete listing / answered gone) and
  ``listed_listing_ids`` (still listed) carry stored listing ids for the pipeline.
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
import time
import xml.etree.ElementTree as ET
from abc import ABC, abstractmethod
from collections.abc import Awaitable, Callable, Iterable, Mapping, Sequence
from datetime import date, datetime, timedelta
from datetime import time as dtime
from html import unescape
from pathlib import Path
from typing import Any, Literal
from urllib.parse import urlsplit

import httpx
from pydantic import Field

from kelepir.config.settings import CorporateSourceSection
from kelepir.core.enums import Channel, ListingSource, SellerType, Visibility
from kelepir.core.errors import KelepirError
from kelepir.core.hashing import short_hash
from kelepir.core.models import DamagePart, Fact, KModel, RawListing, canonical_json
from kelepir.core.timeutil import from_db, now, to_db, to_tr, tr_tz
from kelepir.db import repo
from kelepir.db.connection import Database
from kelepir.net.http import ForbiddenDomainError, check_url
from kelepir.sources.blocking import (
    SourceBlockedError,
    backoff_message,
    blocked_until,
    raise_if_blocked,
    record_block,
)
from kelepir.sources.fieldmap import drop_phone_lines
from kelepir.sources.textutil import clean, format_tl

log = logging.getLogger(__name__)

MAX_CHILD_SITEMAPS = 5
MAX_CONSECUTIVE_ERRORS = 3
MAX_DOCUMENT_BYTES = 25 * 1024 * 1024
_STOP_STATUSES = frozenset({403, 429, 503})  # blocked / rate limited / down -> stop this run
_GONE_STATUSES = frozenset({404, 410})

# Initial phase (current stock): detail pages per run until every listed URL was processed once.
# Overridden by settings ``sources.<name>.first_run_max_details`` (0 = regular budget only).
FIRST_RUN_BUDGET = 400
# Daily re-check of interesting listings whose changes the discovery cannot see.
RECHECK_BUDGET = 6
RECHECK_INTERVAL = timedelta(hours=24)
NEAR_MISS_RECHECK_INTERVAL = timedelta(hours=72)  # price-only ALINMAZ (decision row 10)
RECHECK_CATEGORIES = ("ALINIR", "ARA", "RISKLI_UCUZ")
NEAR_MISS_RULE_ROW = 10
GONE_MARK = "gone"  # source_url.lastmod of a re-checked listing that answered gone (no daily retry)
SINK_BATCH = 20
PARSER_VERSION = 2  # 2 = photos, descriptions, listing dates (2026-11-30)

Sleep = Callable[[float], Awaitable[None]]
Sink = Callable[[list[RawListing]], Awaitable[Any]]


class SourceError(KelepirError):
    """A corporate source request was refused locally or failed (message is Turkish)."""


class SitemapEntry(KModel):
    url: str
    lastmod: datetime | None = None
    kind: Literal["url", "sitemap"] = "url"  # 'sitemap' = child of a sitemapindex
    fingerprint: str | None = None  # data version for sources without lastmod (Renew list pages)

    @property
    def version(self) -> str | None:
        """Marker stored in ``source_url.lastmod`` after processing."""
        if self.fingerprint:
            return self.fingerprint
        return to_db(self.lastmod) if self.lastmod else None


class SourceRunResult(KModel):
    source: ListingSource
    discovered: int = 0
    fetched: int = 0
    listings: list[RawListing] = Field(default_factory=list)
    baseline: bool = False
    errors: list[str] = Field(default_factory=list)
    new_urls: int = 0
    changed_urls: int = 0
    backlog: int = 0  # known but never processed URLs still waiting after this run
    skipped: int = 0  # cheap URL prefilter (e.g. manual gearbox, commercial vans)
    requests: int = 0
    budget_exhausted: bool = False
    not_modified: bool = False  # sitemap answered 304
    removed: list[str] = Field(default_factory=list)  # URLs that left the sitemap in this run
    gone: list[str] = Field(default_factory=list)  # detail pages answering 404/410
    completeness: float | None = None  # share of fetched listings with price, km and year (drift check)
    blocked: bool = False  # bot challenge (now or earlier): health 'blocked', >= 24 h back-off
    initial: bool = False  # the current stock was still being ingested (first-run budget)
    initial_done: bool = False  # this run finished ingesting the current stock
    complete: bool = False  # discovery listed the whole inventory (removals are reliable)
    returned: list[str] = Field(default_factory=list)  # URLs back in a complete listing after being absent
    rechecked: int = 0  # re-check requests of interesting listings (daily)
    delivered: int = 0  # listings handed to ``sink`` during the run (then ``listings`` stays empty)
    removed_listing_ids: list[int] = Field(default_factory=list)  # stored listings of removed/gone URLs
    listed_listing_ids: list[int] = Field(default_factory=list)  # stored listings still listed this run


# --------------------------------------------------------------------------- sitemap parsing


def _local(tag: str) -> str:
    return tag.rsplit("}", 1)[-1].lower()


def parse_lastmod(value: str | None) -> datetime | None:
    """Sitemap lastmod (W3C datetime) -> aware datetime; a bare date is Istanbul midnight."""
    if not value:
        return None
    text = value.strip()
    try:
        if len(text) == 10:
            return datetime.combine(date.fromisoformat(text), dtime(0, 0), tzinfo=tr_tz())
        return to_tr(datetime.fromisoformat(text.replace("Z", "+00:00")))
    except ValueError:
        return None


def parse_sitemap(xml_text: str) -> list[SitemapEntry]:
    """Parse a sitemap ``urlset`` (loc + optional lastmod).

    A ``sitemapindex`` yields entries with ``kind='sitemap'``. Duplicate URLs are dropped;
    malformed XML falls back to a tolerant regex scan.
    """
    text = xml_text.strip().lstrip("﻿")
    raw: list[tuple[str, str | None, str]] = []
    try:
        root = ET.fromstring(text)
        kind = "sitemap" if _local(root.tag) == "sitemapindex" else "url"
        for node in root:
            if _local(node.tag) not in ("url", "sitemap"):
                continue
            loc = lastmod = None
            for child in node:
                name = _local(child.tag)
                if name == "loc":
                    loc = (child.text or "").strip()
                elif name == "lastmod":
                    lastmod = child.text
            if loc:
                raw.append((loc, lastmod, kind))
    except ET.ParseError:
        for match in re.finditer(r"<(url|sitemap)>(.*?)</\1>", text, re.S | re.I):
            loc_m = re.search(r"<loc>\s*(.*?)\s*</loc>", match.group(2), re.S | re.I)
            mod_m = re.search(r"<lastmod>\s*(.*?)\s*</lastmod>", match.group(2), re.S | re.I)
            if loc_m:
                raw.append((unescape(loc_m.group(1)), mod_m.group(1) if mod_m else None,
                            "sitemap" if match.group(1).lower() == "sitemap" else "url"))
    seen: set[str] = set()
    entries: list[SitemapEntry] = []
    for loc, lastmod, kind in raw:
        if loc in seen:
            continue
        seen.add(loc)
        entries.append(SitemapEntry(url=loc, lastmod=parse_lastmod(lastmod), kind=kind))  # type: ignore[arg-type]
    return entries


def trailing_number(url: str) -> int | None:
    """Numeric listing ID at the end of a URL path ('...-75261' -> 75261)."""
    match = re.search(r"(\d+)/?$", urlsplit(url).path)
    return int(match.group(1)) if match else None


# --------------------------------------------------------------------------- JSON-LD helpers


_LD_RE = re.compile(r"<script[^>]*type\s*=\s*[\"']application/ld\+json[\"'][^>]*>(.*?)</script>", re.S | re.I)
_CAR_TYPES = frozenset({"car", "vehicle", "motorvehicle", "product"})


def parse_json_ld_blocks(html: str) -> list[dict[str, Any]]:
    """All JSON-LD objects of a page (arrays and ``@graph`` flattened, invalid blocks skipped)."""
    out: list[dict[str, Any]] = []

    def add(obj: Any) -> None:
        if isinstance(obj, list):
            for item in obj:
                add(item)
        elif isinstance(obj, dict):
            if isinstance(obj.get("@graph"), list):
                add(obj["@graph"])
            out.append(obj)

    for match in _LD_RE.finditer(html):
        body = match.group(1).strip()
        try:
            add(json.loads(body))
        except ValueError:
            try:
                add(json.loads(unescape(body)))
            except ValueError:
                log.debug("invalid JSON-LD block skipped")
    return out


def _ld_types(obj: Mapping[str, Any]) -> set[str]:
    value = obj.get("@type")
    values = value if isinstance(value, list) else [value]
    return {str(v).lower() for v in values if v}


def find_car_ld(objects: Iterable[Mapping[str, Any]]) -> dict[str, Any] | None:
    """The first schema.org Car/Vehicle object (a Product with offers as a fallback)."""
    candidates = list(objects)
    for obj in candidates:
        if _ld_types(obj) & {"car", "vehicle", "motorvehicle"}:
            return dict(obj)
    for obj in candidates:
        if "product" in _ld_types(obj) and obj.get("offers"):
            return dict(obj)
    return None


def _ld_name(value: Any) -> str | None:
    if isinstance(value, Mapping):
        return clean(value.get("name"))
    return clean(value)


def ld_offer_price(obj: Mapping[str, Any]) -> int | None:
    """``offers.price`` in TRY as int (None for other currencies or missing prices)."""
    offers = obj.get("offers")
    if isinstance(offers, list):
        offers = offers[0] if offers else None
    if not isinstance(offers, Mapping):
        return None
    currency = str(offers.get("priceCurrency") or "TRY").upper()
    if currency not in ("TRY", "TL"):
        return None
    try:
        return int(float(str(offers.get("price")).replace(",", ".")))
    except (TypeError, ValueError):
        return None


def fields_from_car_ld(obj: Mapping[str, Any]) -> dict[str, str]:
    """RawField-keyed fields from a schema.org Car object."""
    engine = obj.get("vehicleEngine")
    fuel = obj.get("fuelType") or (engine.get("fuelType") if isinstance(engine, Mapping) else None)
    mileage = obj.get("mileageFromOdometer")
    km = mileage.get("value") if isinstance(mileage, Mapping) else mileage
    fields = {
        "make": _ld_name(obj.get("brand")) or _ld_name(obj.get("manufacturer")),
        "model": _ld_name(obj.get("model")),
        "package": clean(obj.get("vehicleConfiguration")),
        "year": clean(obj.get("vehicleModelDate") or obj.get("modelDate") or obj.get("productionDate")),
        "km": clean(km),
        "fuel": _ld_name(fuel),
        "gearbox": _ld_name(obj.get("vehicleTransmission")),
        "body": _ld_name(obj.get("bodyType")),
        "color": clean(obj.get("color")),
    }
    return {k: v for k, v in fields.items() if v}


# --------------------------------------------------------------------------- RawListing builder

MAX_DESCRIPTION_CHARS = 4000
_DATE_ISO_RE = re.compile(r"((?:19|20)\d\d)-(\d{1,2})-(\d{1,2})")
_DATE_TR_RE = re.compile(r"(\d{1,2})[./](\d{1,2})[./]((?:19|20)\d\d)")
MIN_LISTING_YEAR = 2000  # '0001-01-01T00:00:00' is a placeholder (Otokoç 'advertDate'/'createdAt')


def iso_date(value: object) -> str | None:
    """'2026-10-21T09:53:25.85' / '21.10.2026' -> '2026-10-21'; placeholders and nonsense -> None."""
    text = clean(value)
    if not text:
        return None
    match = _DATE_ISO_RE.search(text)
    if match:
        year, month, day = (int(g) for g in match.groups())
    elif match := _DATE_TR_RE.search(text):
        day, month, year = (int(g) for g in match.groups())
    else:
        return None
    try:
        parsed = date(year, month, day)
    except ValueError:
        return None
    return parsed.isoformat() if parsed.year >= MIN_LISTING_YEAR else None


def clean_description(text: object) -> str | None:
    """Free text of a listing: NFC, trimmed lines, no empty lines, no line holding a phone number
    (KVKK: a name usually sits on the same line), at most :data:`MAX_DESCRIPTION_CHARS`."""
    if not isinstance(text, str) or not text.strip():
        return None
    body = drop_phone_lines(unescape(text).replace("\r\n", "\n").replace("\r", "\n")) or ""
    lines = [line for line in (clean(raw) for raw in body.split("\n")) if line]
    joined = "\n".join(lines)
    return joined[:MAX_DESCRIPTION_CHARS] or None


def corporate_raw_listing(
    *,
    source: ListingSource,
    listing_id: str,
    url: str,
    title: str | None,
    price_tl: int | None,
    fields: Mapping[str, Any],
    damage: Sequence[DamagePart] = (),
    facts: Sequence[Fact] = (),
    extra: Mapping[str, Any] | None = None,
    description: str | None = None,
    photos: Sequence[str] = (),
) -> RawListing:
    """A RawListing with the corporate defaults (full_inventory, corporate channel/seller).

    ``url`` is the canonical detail page (the panel's listing link); ``photos`` (absolute car
    photo URLs, main first, see :func:`kelepir.sources.photos.photo_list`) go to
    ``extra['photos']``; ``description`` is the source's own free text (scanned by the keyword
    engine), already free of staff names and phone numbers.
    """
    clean_fields = {k: c for k, v in fields.items() if (c := clean(v)) is not None}
    payload: dict[str, Any] = {"source_url": url}
    if price_tl is not None:
        payload["price_tl"] = price_tl
    payload.update({k: v for k, v in (extra or {}).items() if v not in (None, "", [], {})})
    if photos:
        payload["photos"] = list(photos)
    return RawListing(
        source=source,
        source_listing_id=listing_id,
        url=url,
        visibility=Visibility.FULL_INVENTORY,
        channel=Channel.CORPORATE,
        title=clean(title),
        description=clean_description(description),
        price_text=format_tl(price_tl) if price_tl else None,
        fields=clean_fields,
        damage=list(damage),
        facts=list(facts),
        seller_type=SellerType.CORPORATE_FIXED,
        extra=payload,
    )


# --------------------------------------------------------------------------- source base class


class _DetailOutcome(KModel):
    status: Literal["ok", "gone", "skip"]
    listing: RawListing | None = None
    retry: bool = False  # incomplete page: deliver the listing but keep the URL in the backlog


class CorporateSource(ABC):
    """One corporate source. Subclasses set ``name`` and implement the parsing hooks."""

    name: ListingSource
    allowed_domains: tuple[str, ...] = ()
    disallowed_paths: tuple[str, ...] = ()  # robots.txt Disallow prefixes, never requested
    extra_document_hosts: tuple[str, ...] = ()  # e.g. a CDN serving ekspertiz PDFs
    # Hosts of the car photos in ``extra['photos']`` that ``is_allowed_url`` does not cover (image
    # CDNs, or the site itself when its page allowlist is narrow). Read by the pipeline's photo
    # download (app.photos.photo_host_allowed); robots.txt checked 2026-11-30 (see each source).
    photo_hosts: tuple[str, ...] = ()
    complete_discovery = True  # discover() lists the whole inventory (so missing URLs = removed)
    request_timeout_s: float | None = None  # per-request timeout override (slow sitemaps)
    follow_redirects = True  # False: the client never follows a redirect by itself (see b2el)
    # True when discovery carries no version marker at all (no sitemap lastmod, no list data):
    # price changes are only seen by the daily re-check of interesting listings.
    recheck_unversioned = False
    parser_version = PARSER_VERSION  # bump to re-read the processed URLs of the current listing once

    def __init__(
        self,
        settings: CorporateSourceSection,
        *,
        sleep: Sleep = asyncio.sleep,
        clock: Callable[[], float] = time.monotonic,
        first_run_budget: int | None = None,
        recheck_budget: int | None = None,
    ) -> None:
        self.settings = settings
        self._sleep = sleep
        self._clock = clock
        self._last_request: float | None = None
        self.requests = 0
        self.detail_requests = 0
        self.not_modified = False
        self.validators_in: dict[str, str] = {}  # sitemap ETag / Last-Modified from the last run
        self.validators_out: dict[str, str] = {}
        self.first_run_budget = first_run_budget  # None = settings / FIRST_RUN_BUDGET
        self.recheck_budget = RECHECK_BUDGET if recheck_budget is None else max(0, recheck_budget)
        self.initial_phase = False  # set by run_source before discover()

    # ------------------------------------------------------------------ run planning

    def detail_budget(self, initial: bool) -> int:
        """Detail requests allowed in this run: the first-run budget while the current stock is
        ingested (never below the regular budget), else ``max_details_per_run``."""
        regular = max(0, self.settings.max_details_per_run)
        if not initial:
            return regular
        first = self.first_run_budget
        if first is None:
            first = getattr(self.settings, "first_run_max_details", None)
        if first is None:
            first = FIRST_RUN_BUDGET
        return max(regular, int(first))

    def plan_run(self, *, initial: bool, last_complete: datetime | None, at: datetime) -> None:
        """Hook called before :meth:`discover` (e.g. Renew decides on a full list pass)."""
        self.initial_phase = initial

    @property
    def discovery_complete(self) -> bool:
        """True when the last :meth:`discover` listed the whole inventory (removals are reliable)."""
        return bool(self.complete_discovery)

    @property
    def empty_discovery_ok(self) -> bool:
        """True when an empty :meth:`discover` result is a real answer (no car at all, e.g. Intercity
        with ``makes`` after the site's brand list agreed); default: empty = site changed (error)."""
        return False

    def in_discovery_scope(self, url: str) -> bool:
        """Whether a known URL belongs to what :meth:`discover` lists (only those can be 'removed').
        Default: every URL; Intercity with ``makes`` (U33): URLs of those makes only."""
        return True

    # ------------------------------------------------------------------ hooks

    @abstractmethod
    def is_detail_url(self, url: str) -> bool:
        """True for listing detail URLs of this source (others in the sitemap are ignored)."""

    @abstractmethod
    def parse_detail(self, html: str, url: str) -> RawListing | None:
        """Parse a detail page (pure, fixture-tested); None if it is not a car listing."""

    def prefilter(self, entry: SitemapEntry) -> bool:
        """Cheap URL-only check before spending budget (True = fetch). Default: everything."""
        return True

    # ------------------------------------------------------------------ requests

    def reset_run(self) -> None:
        self.requests = 0
        self.detail_requests = 0
        self.not_modified = False
        self.validators_out = {}

    def host_allowed(self, host: str, *, documents: bool = False) -> bool:
        allowed = (*self.allowed_domains, *(self.extra_document_hosts if documents else ()))
        host = host.lower().rstrip(".")
        return any(host == d or host.endswith("." + d) for d in allowed)

    def is_allowed_url(self, url: str, *, documents: bool = False) -> bool:
        """Allowed domain, http(s), not robots-disallowed and never a denied marketplace host."""
        parts = urlsplit(url)
        if parts.scheme not in ("http", "https") or not parts.hostname:
            return False
        try:
            check_url(url)
        except ForbiddenDomainError:
            return False
        if not self.host_allowed(parts.hostname, documents=documents):
            return False
        path = parts.path.lower() or "/"
        return not any(path.startswith(prefix) for prefix in self.disallowed_paths)

    async def _pace(self) -> None:
        if self._last_request is not None:
            wait = self.settings.delay_s - (self._clock() - self._last_request)
            if wait > 0:
                await self._sleep(wait)
        self._last_request = self._clock()

    async def _request(self, client: httpx.AsyncClient, url: str, *, headers: Mapping[str, str] | None = None,
                       documents: bool = False) -> httpx.Response:
        if not self.is_allowed_url(url, documents=documents):
            raise SourceError(f"{self.name.value}: izin verilmeyen adres istenmedi: {url}")
        await self._pace()
        self.requests += 1
        options: dict[str, Any] = {"timeout": self.request_timeout_s} if self.request_timeout_s else {}
        if not self.follow_redirects:
            options["follow_redirects"] = False
        response = await client.get(url, headers=dict(headers or {}), **options)
        raise_if_blocked(response, source=self.name.value, url=url)  # bot challenge -> SourceBlockedError
        return response

    async def _get_text(self, client: httpx.AsyncClient, url: str) -> str:
        response = await self._request(client, url)
        response.raise_for_status()
        return response.text

    # ------------------------------------------------------------------ discovery / details

    async def discover(self, client: httpx.AsyncClient) -> list[SitemapEntry]:
        """Fetch and parse the sitemap; keep detail URLs only.

        Sends ``If-None-Match`` / ``If-Modified-Since`` from ``validators_in``; a 304 answer sets
        ``not_modified`` and returns an empty list (the caller keeps its known URLs).
        """
        headers = {}
        if etag := self.validators_in.get("etag"):
            headers["If-None-Match"] = etag
        if modified := self.validators_in.get("last_modified"):
            headers["If-Modified-Since"] = modified
        response = await self._request(client, self.settings.sitemap_url, headers=headers)
        if response.status_code == 304:
            self.not_modified = True
            self.validators_out = dict(self.validators_in)
            return []
        response.raise_for_status()
        self.validators_out = {k: v for k, v in (("etag", response.headers.get("etag")),
                                                  ("last_modified", response.headers.get("last-modified"))) if v}
        entries = parse_sitemap(response.text)
        children = [e for e in entries if e.kind == "sitemap"]
        urls = [e for e in entries if e.kind == "url"]
        for child in children[:MAX_CHILD_SITEMAPS]:
            if self.is_allowed_url(child.url):
                urls.extend(e for e in parse_sitemap(await self._get_text(client, child.url)) if e.kind == "url")
        seen: set[str] = set()
        out: list[SitemapEntry] = []
        for entry in urls:
            if entry.url not in seen and self.is_detail_url(entry.url):
                seen.add(entry.url)
                out.append(entry)
        return out

    async def _fetch(self, client: httpx.AsyncClient, url: str) -> _DetailOutcome:
        response = await self._request(client, url)
        self.detail_requests += 1
        # An unfollowed redirect (follow_redirects=False, target not allowed) left the detail page.
        if response.status_code in _GONE_STATUSES or response.is_redirect:
            return _DetailOutcome(status="gone")
        response.raise_for_status()
        listing = self.parse_detail(response.text, url)
        return _DetailOutcome(status="ok" if listing is not None else "skip", listing=listing)

    def has_cached(self, url: str) -> bool:
        """True when discovery already holds the listing data (no request needed, no budget used)."""
        return False

    async def fetch_outcome(self, client: httpx.AsyncClient, url: str) -> _DetailOutcome:
        """Detail data for ``url`` with its status (ok / gone / skip); overridden by cached sources."""
        return await self._fetch(client, url)

    async def fetch_detail(self, client: httpx.AsyncClient, url: str) -> RawListing | None:
        """Fetch one detail page and parse it."""
        return (await self.fetch_outcome(client, url)).listing

    async def download_document(self, client: httpx.AsyncClient, url: str, dest_dir: Path) -> Path | None:
        """Download a linked document (e.g. a Renew ekspertiz PDF) into ``dest_dir``.

        Only this source's domains (plus ``extra_document_hosts``) are allowed; at most
        ``MAX_DOCUMENT_BYTES``. Returns None on 404 or oversize.
        """
        response = await self._request(client, url, documents=True)
        if response.status_code in _GONE_STATUSES:
            return None
        response.raise_for_status()
        if len(response.content) > MAX_DOCUMENT_BYTES:
            return None
        ctype = response.headers.get("content-type", "").split(";")[0].strip().lower()
        suffix = {"application/pdf": ".pdf", "text/html": ".html", "image/jpeg": ".jpg", "image/png": ".png"}.get(
            ctype, Path(urlsplit(url).path).suffix or ".bin")
        dest_dir.mkdir(parents=True, exist_ok=True)
        stem = re.sub(r"[^A-Za-z0-9_-]+", "_", Path(urlsplit(url).path).stem)[:60] or "belge"
        target = dest_dir / f"{self.name.value}_{stem}{suffix}"
        target.write_bytes(response.content)
        return target


# --------------------------------------------------------------------------- DB (table source_url, owner F)


def _state_key(source: ListingSource, item: str) -> str:
    return f"sources.{source.value}.{item}"


async def load_known_urls(db: Database, source: ListingSource) -> dict[str, dict[str, Any]]:
    rows = await db.fetchall(
        "SELECT url, lastmod, first_seen, last_seen, fetched_at, listing_id FROM source_url WHERE source = ?",
        (source.value,),
    )
    return {row["url"]: row for row in rows}


async def _record_seen(db: Database, source: ListingSource, entries: Sequence[SitemapEntry], ts: str) -> None:
    """Upsert sitemap URLs. Unprocessed rows keep the newest sitemap version (for ordering after a
    304); processed rows keep the version they were processed with (for change detection)."""
    if entries:
        await db.executemany(
            "INSERT INTO source_url (source, url, lastmod, first_seen, last_seen) VALUES (?, ?, ?, ?, ?) "
            "ON CONFLICT(source, url) DO UPDATE SET last_seen = excluded.last_seen, "
            "lastmod = CASE WHEN source_url.fetched_at IS NULL THEN excluded.lastmod ELSE source_url.lastmod END",
            [(source.value, e.url, e.version, ts, ts) for e in entries],
        )


def _entry_from_row(url: str, row: Mapping[str, Any]) -> SitemapEntry:
    """Rebuild a sitemap entry from ``source_url`` (used when the sitemap answered 304)."""
    version = row.get("lastmod")
    if isinstance(version, str) and version.startswith("fp:"):
        return SitemapEntry(url=url, fingerprint=version)
    try:
        return SitemapEntry(url=url, lastmod=from_db(version) if version else None)
    except ValueError:
        return SitemapEntry(url=url)


async def mark_processed(db: Database, source: ListingSource, url: str, *, version: str | None, ts: str) -> None:
    """Remember that a URL was handled (fetched, gone or skipped by the prefilter)."""
    await db.execute(
        "UPDATE source_url SET fetched_at = ?, lastmod = ? WHERE source = ? AND url = ?",
        (ts, version, source.value, url),
    )


async def link_source_url(db: Database, source: ListingSource, url: str, listing_id: int) -> None:
    """Pipeline hook: connect a sitemap URL with the stored listing (``listing.id``)."""
    await db.execute("UPDATE source_url SET listing_id = ? WHERE source = ? AND url = ?",
                     (listing_id, source.value, url))


async def unprocessed_count(db: Database, source: ListingSource) -> int:
    return int(await db.fetchval("SELECT COUNT(*) FROM source_url WHERE source = ? AND fetched_at IS NULL",
                                 (source.value,), default=0))


async def _mark_many(db: Database, source: ListingSource, items: Sequence[tuple[str, str | None]], *,
                     ts: str) -> None:
    """:func:`mark_processed` for several URLs in one write."""
    if items:
        await db.executemany("UPDATE source_url SET fetched_at = ?, lastmod = ? WHERE source = ? AND url = ?",
                             [(ts, version, source.value, url) for url, version in items])


async def listed_backlog(db: Database, source: ListingSource, ts: str) -> int:
    """Unprocessed URLs of the listing recorded at ``ts`` (0 = the current stock is ingested)."""
    return int(await db.fetchval(
        "SELECT COUNT(*) FROM source_url WHERE source = ? AND fetched_at IS NULL AND last_seen = ?",
        (source.value, ts), default=0))


async def _requeue_listed(db: Database, source: ListingSource, ts: str) -> list[str]:
    """Parser upgrade: processed URLs of the current listing become backlog again (once)."""
    rows = await db.fetchall(
        "SELECT url FROM source_url WHERE source = ? AND last_seen = ? AND fetched_at IS NOT NULL",
        (source.value, ts))
    urls = [row["url"] for row in rows]
    if urls:
        await db.execute(
            "UPDATE source_url SET fetched_at = NULL WHERE source = ? AND last_seen = ? AND fetched_at IS NOT NULL",
            (source.value, ts))
    return urls


async def listing_ids_for_urls(db: Database, source: ListingSource, urls: Iterable[str]) -> list[int]:
    """Stored listing ids linked (``link_source_url``) to the given URLs, in URL order."""
    wanted = list(dict.fromkeys(urls))
    found: dict[str, int] = {}
    for start in range(0, len(wanted), 400):
        chunk = wanted[start:start + 400]
        marks = ", ".join("?" for _ in chunk)
        rows = await db.fetchall(
            f"SELECT url, listing_id FROM source_url WHERE source = ? AND listing_id IS NOT NULL AND url IN ({marks})",
            (source.value, *chunk))
        found.update({row["url"]: int(row["listing_id"]) for row in rows})
    return list(dict.fromkeys(found[url] for url in wanted if url in found))


async def listed_listing_ids(db: Database, source: ListingSource, ts: str) -> list[int]:
    """Stored listing ids whose URL was listed at ``ts`` (still on sale)."""
    rows = await db.fetchall(
        "SELECT DISTINCT listing_id FROM source_url WHERE source = ? AND last_seen = ? AND listing_id IS NOT NULL "
        "ORDER BY listing_id", (source.value, ts))
    return [int(row["listing_id"]) for row in rows]


_RECHECK_SQL = """
SELECT su.url, su.listing_id, su.first_seen, su.last_seen, su.fetched_at, su.lastmod,
       CASE WHEN t.listing_id IS NULL THEN 0 ELSE 1 END AS tracked,
       ev.category AS category, ev.rule_row AS rule_row
FROM source_url su
LEFT JOIN tracked t ON t.listing_id = su.listing_id
LEFT JOIN evaluation ev ON ev.id = (
    SELECT e.id FROM evaluation e WHERE e.listing_id = su.listing_id ORDER BY e.created_at DESC, e.id DESC LIMIT 1)
WHERE su.source = ? AND su.listing_id IS NOT NULL AND su.fetched_at IS NOT NULL AND su.fetched_at < ?
  AND (su.lastmod IS NULL OR su.lastmod <> ?)
"""


async def recheck_rows(db: Database, source: ListingSource, *, ts: str, at: datetime, listed: bool,
                       near_miss: bool, limit: int) -> list[dict[str, Any]]:
    """Interesting listings due for a re-check, most important first.

    Tracked listings, then latest verdict ALINIR / ARA / RİSKLİ AMA UCUZ (not checked for 24 h);
    with ``near_miss`` also a price-only ALINMAZ (decision row 10, not checked for 72 h). ``listed``
    selects URLs present in the listing recorded at ``ts`` (sources without version markers);
    otherwise URLs the (partial) listing did not show.
    """
    if limit <= 0:
        return []
    sql = _RECHECK_SQL + ("  AND su.last_seen = ?" if listed else "  AND su.last_seen < ?")
    rows = await db.fetchall(sql, (source.value, to_db(at - RECHECK_INTERVAL), GONE_MARK, ts))
    near_cutoff = to_db(at - NEAR_MISS_RECHECK_INTERVAL) or ""
    ranked: list[tuple[int, str, dict[str, Any]]] = []
    for row in rows:
        if row["tracked"]:
            tier = 0
        elif row["category"] in RECHECK_CATEGORIES:
            tier = 1
        elif (near_miss and row["category"] == "ALINMAZ" and row["rule_row"] == NEAR_MISS_RULE_ROW
              and str(row["fetched_at"]) < near_cutoff):
            tier = 2
        else:
            continue
        ranked.append((tier, str(row["fetched_at"]), dict(row)))
    ranked.sort(key=lambda item: (item[0], item[1]))
    return [row for _tier, _at, row in ranked[:limit]]


def listing_fingerprint(listing: RawListing) -> str:
    """Version marker of a parsed listing (price, km, damage, facts, availability) for sources
    whose discovery has no version at all; stored in ``source_url.lastmod``."""
    data = {
        "price": listing.price_text,
        "km": listing.fields.get("km"),
        "damage": sorted(f"{d.part.value}:{d.status.value}" for d in listing.damage),
        "facts": sorted(f"{f.field}:{canonical_json(f.value)}" for f in listing.facts),
        "flags": [listing.extra.get(key) for key in ("reserved", "sold", "stock_status", "price_hidden")],
    }
    return "fp:" + short_hash(canonical_json(data), length=12)


class _RunState(KModel):
    initial_done_at: str | None = None
    parser_version: int = 1
    complete_at: str | None = None


async def _load_run_state(db: Database, name: ListingSource) -> _RunState:
    done = await repo.get_state(db, _state_key(name, "initial_done_at"))
    version = await repo.get_state(db, _state_key(name, "parser_version"))
    complete = await repo.get_state(db, _state_key(name, "complete_at"))
    return _RunState(initial_done_at=done if isinstance(done, str) else None,
                     parser_version=version if isinstance(version, int) and not isinstance(version, bool) else 1,
                     complete_at=complete if isinstance(complete, str) else None)


def _parse_ts(value: str | None) -> datetime | None:
    try:
        return from_db(value) if value else None
    except ValueError:
        return None


class _Candidate(KModel):
    entry: SitemapEntry
    reason: Literal["new", "changed", "backlog", "recheck"]
    first_seen: str


def _sort_key(candidate: _Candidate) -> tuple[float, int]:
    lastmod = candidate.entry.lastmod.timestamp() if candidate.entry.lastmod else 0.0
    return (-lastmod, -(trailing_number(candidate.entry.url) or 0))


def plan_candidates(entries: Sequence[SitemapEntry], known: Mapping[str, Mapping[str, Any]], run_ts: str,
                    *, returned: Iterable[str] = ()) -> tuple[list[_Candidate], int, int]:
    """Order work: new URLs, then changed versions (and URLs back after being absent from a
    complete listing), then never-processed backlog (newest first)."""
    back = set(returned)
    new: list[_Candidate] = []
    changed: list[_Candidate] = []
    backlog: list[_Candidate] = []
    for entry in entries:
        row = known.get(entry.url)
        if row is None:
            new.append(_Candidate(entry=entry, reason="new", first_seen=run_ts))
        elif row["fetched_at"] is None:
            backlog.append(_Candidate(entry=entry, reason="backlog", first_seen=row["first_seen"]))
        elif entry.url in back or (entry.version is not None and entry.version != row["lastmod"]):
            changed.append(_Candidate(entry=entry, reason="changed", first_seen=row["first_seen"]))
    new.sort(key=_sort_key)
    changed.sort(key=_sort_key)
    backlog.sort(key=_sort_key)  # secondary key first (stable sorts) ...
    backlog.sort(key=lambda c: c.first_seen, reverse=True)  # ... then most recently discovered first
    return [*new, *changed, *backlog], len(new), len(changed)


def _complete(listing: RawListing) -> bool:
    return bool(listing.price_text and listing.fields.get("km") and listing.fields.get("year"))


def _short(exc: BaseException) -> str:
    if isinstance(exc, httpx.HTTPStatusError):
        return f"HTTP {exc.response.status_code}"
    return type(exc).__name__ if not str(exc) else f"{type(exc).__name__}: {str(exc)[:120]}"


class _Emitter:
    """Collects parsed listings; marks their URLs processed only once they were handed over.

    Without a sink the listings are returned in ``SourceRunResult.listings`` and marked at the end
    of the run (a crash in between re-fetches instead of losing them). With a sink they are
    delivered every :data:`SINK_BATCH` listings and marked right after a successful delivery; a
    failing sink stops the run and leaves the batch unprocessed for the next run.
    """

    def __init__(self, db: Database, name: ListingSource, ts: str, sink: Sink | None,
                 result: SourceRunResult) -> None:
        self.db = db
        self.name = name
        self.ts = ts
        self.sink = sink
        self.result = result
        self.items: list[tuple[RawListing, str, str | None]] = []
        self.complete = 0
        self.total = 0
        self.failed = False

    async def add(self, listing: RawListing, url: str, version: str | None, *, mark: bool = True) -> None:
        """Queue a listing; ``mark=False`` delivers it but leaves the URL unprocessed (re-read later)."""
        self.items.append((listing, url if mark else "", version))
        self.total += 1
        self.complete += _complete(listing)
        if self.sink is not None and len(self.items) >= SINK_BATCH:
            await self.flush()

    async def flush(self) -> None:
        if not self.items or self.failed:
            return
        items, self.items = self.items, []
        listings = [listing for listing, _url, _version in items]
        if self.sink is None:
            self.result.listings.extend(listings)
        else:
            try:
                await self.sink(listings)
            except Exception as exc:  # noqa: BLE001 - keep the batch for the next run
                log.exception("%s: delivering %d listings failed", self.name.value, len(listings))
                self.result.errors.append(f"{self.name.value}: {len(listings)} ilan işlenemedi ({_short(exc)}); "
                                          "bir sonraki taramada yeniden alınacak")
                self.failed = True
                return
            self.result.delivered += len(listings)
        await _mark_many(self.db, self.name, [(url, version) for _listing, url, version in items if url],
                         ts=self.ts)


async def run_source(source: CorporateSource, *, db: Database, client: httpx.AsyncClient,
                     sink: Sink | None = None, at: datetime | None = None) -> SourceRunResult:
    """Diff the inventory against ``source_url``, fetch within budget, re-check interesting
    listings, update health / baseline / initial-phase state.

    ``sink`` (e.g. ``pipeline.process_raw_listings``) receives the listings in batches during the
    run; then ``result.listings`` stays empty and ``result.delivered`` counts them. ``at`` is the
    run time (tests).
    """
    name = source.name
    result = SourceRunResult(source=name)
    source.reset_run()
    until = await blocked_until(db, name.value, at=at)
    if until is not None:  # a bot challenge was seen: not a single request until the back-off ends
        result.blocked = True
        result.errors.append(backoff_message(name.value, until))
        return result
    run_at = to_tr(at or now())
    run_ts = to_db(run_at) or ""
    health = await repo.get_source_health(db, name.value)
    baseline_done = bool(health and health.get("baseline_done"))
    is_baseline = source.settings.baseline_first_run and not baseline_done
    baseline_at = await repo.get_state(db, _state_key(name, "baseline_at"))
    source.validators_in = await repo.get_state(db, _state_key(name, "sitemap_validators"), {}) or {}
    run_state = await _load_run_state(db, name)
    upgrade = run_state.parser_version < source.parser_version
    initial = run_state.initial_done_at is None or upgrade
    result.initial = initial
    source.plan_run(initial=initial, last_complete=_parse_ts(run_state.complete_at), at=run_at)

    try:
        entries = await source.discover(client)
    except SourceBlockedError as exc:
        return await _stop_blocked(result, source, db, exc, baseline_done=None)
    except Exception as exc:  # noqa: BLE001 - network/parse errors become a health state
        message = f"{name.value}: liste alınamadı ({_short(exc)})"
        log.warning(message)
        result.errors.append(message)
        result.requests = source.requests
        await repo.update_source_health(db, name.value, state="error", error=message,
                                        expected_gap_s=source.settings.interval_min * 60)
        return result

    complete = source.discovery_complete
    known = await load_known_urls(db, name)
    previous_ts = max((row["last_seen"] for row in known.values()), default=None)
    if source.not_modified:
        # Unchanged sitemap: the URLs it listed last time are still listed.
        result.not_modified = True
        if previous_ts is not None:
            await db.execute("UPDATE source_url SET last_seen = ? WHERE source = ? AND last_seen = ?",
                             (run_ts, name.value, previous_ts))
    elif not entries and not source.empty_discovery_ok:
        # Never a valid state for these inventories: keep records, do not complete the baseline
        # (an empty baseline would make the next run alert on the whole stock).
        message = f"{name.value}: liste boş geldi (site değişmiş olabilir), kayıtlar korunuyor"
        result.errors.append(message)
        result.requests = source.requests
        await repo.update_source_health(db, name.value, state="error", error=message,
                                        expected_gap_s=source.settings.interval_min * 60)
        return result
    else:
        seen_urls = {e.url for e in entries}
        await _record_seen(db, name, entries, run_ts)
        if complete and previous_ts is not None:
            # Rows seen since the last complete listing and missing now left the inventory.
            floor = run_state.complete_at or previous_ts
            result.removed = sorted(url for url, row in known.items()
                                    if url not in seen_urls and row["last_seen"] >= floor
                                    and source.in_discovery_scope(url))
            if run_state.complete_at:
                result.returned = sorted(
                    url for url in seen_urls
                    if (row := known.get(url)) is not None and row["fetched_at"] is not None
                    and row["last_seen"] < run_state.complete_at)
    if upgrade:  # new parser fields (photos, descriptions): re-read the current stock once
        for url in await _requeue_listed(db, name, run_ts):
            if url in known:
                known[url] = {**known[url], "fetched_at": None}
        await repo.set_state(db, _state_key(name, "parser_version"), source.parser_version)
        await repo.delete_state(db, _state_key(name, "initial_done_at"))
    if source.not_modified:  # keep working through the backlog of the URLs listed last time
        entries = [_entry_from_row(url, row) for url, row in known.items()
                   if row["fetched_at"] is None and row["last_seen"] == previous_ts]
    result.discovered = len(entries)
    result.complete = complete
    candidates, result.new_urls, result.changed_urls = plan_candidates(entries, known, run_ts,
                                                                       returned=result.returned)

    emitter = _Emitter(db, name, run_ts, sink, result)
    budget = source.detail_budget(initial)
    consecutive = 0
    stopped = False
    blocked: SourceBlockedError | None = None
    for candidate in candidates:
        if emitter.failed:
            stopped = True
            break
        entry = candidate.entry
        if not source.prefilter(entry):
            result.skipped += 1
            await mark_processed(db, name, entry.url, version=entry.version, ts=run_ts)
            continue
        if source.detail_requests >= budget and not source.has_cached(entry.url):
            result.budget_exhausted = True
            break
        try:
            outcome = await source.fetch_outcome(client, entry.url)
        except SourceBlockedError as exc:
            blocked = exc
            break
        except httpx.HTTPStatusError as exc:
            result.errors.append(f"{entry.url}: {_short(exc)}")
            if exc.response.status_code in _STOP_STATUSES:
                stopped = True
                break
            consecutive += 1
        except Exception as exc:  # noqa: BLE001 - network, refused URL or a parser bug: keep the run alive
            result.errors.append(f"{entry.url}: {_short(exc)}")
            consecutive += 1
        else:
            consecutive = 0
            result.fetched += 1
            if outcome.status == "gone":
                result.gone.append(entry.url)
                await mark_processed(db, name, entry.url, version=entry.version, ts=run_ts)
            elif outcome.listing is None:
                await mark_processed(db, name, entry.url, version=entry.version, ts=run_ts)
            else:
                tagged = _tag(outcome.listing, candidate, is_baseline=is_baseline, baseline_at=baseline_at)
                await emitter.add(tagged, entry.url, entry.version or listing_fingerprint(outcome.listing),
                                  mark=not outcome.retry)
        if consecutive >= MAX_CONSECUTIVE_ERRORS:
            result.errors.append(f"{name.value}: art arda {consecutive} hata, tarama durduruldu")
            stopped = True
            break

    if blocked is None and not stopped and not emitter.failed:
        blocked = await _recheck(source, db, client, result, emitter, run_ts=run_ts, run_at=run_at,
                                 complete=complete, is_baseline=is_baseline, baseline_at=baseline_at)
    await emitter.flush()

    result.requests = source.requests
    result.baseline = is_baseline
    result.backlog = await unprocessed_count(db, name)
    if emitter.total:
        result.completeness = round(emitter.complete / emitter.total, 3)
    await repo.set_state(db, _state_key(name, "sitemap_validators"), source.validators_out)
    if is_baseline:
        await repo.set_state(db, _state_key(name, "baseline_at"), run_ts)
    if complete:
        await repo.set_state(db, _state_key(name, "complete_at"), run_ts)
    # Done when every listed URL is processed, or every one was tried (a URL that keeps failing
    # is retried by the regular runs; it must not keep the first-run budget / Renew full pass on).
    tried_all = not result.budget_exhausted and not stopped
    if initial and blocked is None and not emitter.failed and (
            tried_all or await listed_backlog(db, name, run_ts) == 0):
        await repo.set_state(db, _state_key(name, "initial_done_at"), run_ts)
        result.initial_done = True
    result.removed_listing_ids = await listing_ids_for_urls(db, name, [*result.removed, *result.gone])
    result.listed_listing_ids = await listed_listing_ids(db, name, run_ts)
    if blocked is not None:  # listings fetched before the challenge are kept; the inventory was recorded
        return await _stop_blocked(result, source, db, blocked, baseline_done=True)
    state = "ok" if not result.errors else "degraded"
    await repo.update_source_health(
        db, name.value, state=state, ok=True, error="; ".join(result.errors[:3]) or None,
        expected_gap_s=source.settings.interval_min * 60, baseline_done=True,
    )
    return result


async def _recheck(source: CorporateSource, db: Database, client: httpx.AsyncClient, result: SourceRunResult,
                   emitter: _Emitter, *, run_ts: str, run_at: datetime, complete: bool, is_baseline: bool,
                   baseline_at: str | None) -> SourceBlockedError | None:
    """Daily re-check of interesting listings whose changes the discovery cannot see (see module
    docstring). Returns the bot challenge that stopped it, if any."""
    if source.recheck_unversioned:
        listed, near_miss = True, True
    elif not complete:
        listed, near_miss = False, False
    else:
        return None
    rows = await recheck_rows(db, source.name, ts=run_ts, at=run_at, listed=listed, near_miss=near_miss,
                              limit=source.recheck_budget)
    for row in rows:
        if emitter.failed:
            break
        url = str(row["url"])
        try:
            outcome = await source.fetch_outcome(client, url)
        except SourceBlockedError as exc:
            return exc
        except httpx.HTTPStatusError as exc:
            result.errors.append(f"{url}: {_short(exc)}")
            if exc.response.status_code in _STOP_STATUSES:
                break
            continue
        except Exception as exc:  # noqa: BLE001 - a failed re-check is retried the next run
            result.errors.append(f"{url}: {_short(exc)}")
            continue
        result.rechecked += 1
        stored = row["lastmod"] if isinstance(row["lastmod"], str) else None
        if outcome.status == "gone":
            result.gone.append(url)
            await mark_processed(db, source.name, url, version=GONE_MARK, ts=run_ts)
        elif outcome.listing is None:
            await mark_processed(db, source.name, url, version=stored, ts=run_ts)
        else:
            if source.recheck_unversioned:
                version: str | None = listing_fingerprint(outcome.listing)
                changed = bool(stored and stored.startswith("fp:") and stored != version)
            else:  # not in the partial listing: keep its list version (a change shows when it is back)
                version, changed = stored, False
            result.changed_urls += changed
            candidate = _Candidate(entry=SitemapEntry(url=url), reason="changed" if changed else "recheck",
                                   first_seen=str(row["first_seen"]))
            tagged = _tag(outcome.listing, candidate, is_baseline=is_baseline, baseline_at=baseline_at)
            await emitter.add(tagged, url, version, mark=not outcome.retry)
    return None


async def _stop_blocked(result: SourceRunResult, source: CorporateSource, db: Database,
                        exc: SourceBlockedError, *, baseline_done: bool | None) -> SourceRunResult:
    """Bot challenge: stop the run, health 'blocked', no request to this source for >= 24 h."""
    until = await record_block(db, source.name.value, exc, expected_gap_s=source.settings.interval_min * 60,
                               baseline_done=baseline_done)
    log.warning("%s; next request after %s", exc.message, to_db(until))
    result.blocked = True
    result.errors.append(exc.message)
    result.requests = source.requests
    return result


def _tag(listing: RawListing, candidate: _Candidate, *, is_baseline: bool, baseline_at: str | None) -> RawListing:
    """Pipeline flags: a listing that was already on sale at the baseline stays silent (backlog,
    unchanged re-check); new and changed listings are alert-worthy."""
    baseline = is_baseline or (candidate.reason in ("backlog", "recheck") and baseline_at is not None
                               and candidate.first_seen <= baseline_at)
    extra = {**listing.extra, "baseline": baseline, "discovery": candidate.reason, "source_url": candidate.entry.url}
    return listing.model_copy(update={"extra": extra})
