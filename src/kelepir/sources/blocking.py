"""Bot-challenge / block detection for corporate sources. Owner: F (inputs).

Rules from docs/research/more_sources.json (``integrator_notes``, verified 2026-11-29). A response
is BLOCKED when any of these holds:

- HTTP 403/429/503 with a ``cf-mitigated`` header (Cloudflare managed challenge; Borusan Next
  answered even robots.txt with ``cf-mitigated: challenge``);
- a 'Just a moment...' page title (Cloudflare interstitial), whatever the status;
- Akamai 'Access Denied' (403/429/503 with ``Server: AkamaiGHost`` or that exact title; Spoticar and
  fiat.com.tr). A 404/410 from an Akamai edge is a sold car, not a block;
- the Akamai 'Challenge Validation' page (letgo);
- Cloudflare's own block pages on 403/429/503 ('Attention Required! | Cloudflare', 'Access denied |
  <site> used Cloudflare to restrict access', error 1020): a refusal like the others, never retried.

On BLOCKED the run stops at once (:class:`SourceBlockedError`), ``source_health.state`` becomes
``blocked`` and the source is not contacted again for at least :data:`BLOCK_BACKOFF` (24 h).
A block is never worked around: no User-Agent rotation, no cookies, no proxy, no retry.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from datetime import datetime, timedelta
from html import unescape
from typing import Literal

import httpx

from kelepir.core.errors import KelepirError
from kelepir.core.models import KModel
from kelepir.core.timeutil import from_db, now, to_db, to_tr
from kelepir.db import repo
from kelepir.db.connection import Database

BLOCK_BACKOFF = timedelta(hours=24)
BLOCKED_STATE = "blocked"
BLOCK_STATUSES = frozenset({403, 429, 503})
SNIFF_CHARS = 64_000  # only the head of a document is inspected
SMALL_PAGE_CHARS = 20_000  # 'Challenge Validation' outside <title> counts only on small HTML pages

BlockKind = Literal["cloudflare_challenge", "just_a_moment", "akamai_denied", "challenge_validation",
                    "cloudflare_block"]

_TITLE_RE = re.compile(r"<title[^>]*>(.*?)</title>", re.S | re.I)
_KIND_TR: dict[str, str] = {
    "cloudflare_challenge": "Cloudflare doğrulama sayfası (cf-mitigated)",
    "just_a_moment": "Cloudflare 'Just a moment...' sayfası",
    "akamai_denied": "Akamai 'Access Denied'",
    "challenge_validation": "Akamai 'Challenge Validation' sayfası",
    "cloudflare_block": "Cloudflare erişim engeli sayfası",
}


class BlockSignal(KModel):
    """Why a response counts as a bot block."""

    kind: BlockKind
    status: int

    @property
    def label_tr(self) -> str:
        return _KIND_TR[self.kind]


class SourceBlockedError(KelepirError):
    """A corporate site answered with a bot challenge / block page: stop, never work around it."""

    def __init__(self, source: str, url: str, signal: BlockSignal) -> None:
        self.source = source
        self.url = url
        self.signal = signal
        super().__init__(f"{source}: site bot engeli gösterdi ({signal.label_tr}, HTTP {signal.status}); "
                         "tarama durduruldu")

    @property
    def message(self) -> str:
        return str(self)


# --------------------------------------------------------------------------- detection (pure)


def _title(head: str) -> str:
    match = _TITLE_RE.search(head)
    if not match:
        return ""
    return " ".join(unescape(match.group(1)).split()).lower()


def detect_block(status: int, headers: Mapping[str, str], body: str | None, *,
                 body_size: int | None = None) -> BlockSignal | None:
    """Classify a response as a bot block (None = not blocked). Pure; ``headers`` in any case.

    ``body`` may be just the head of the document; ``body_size`` is then the full length (the
    'Challenge Validation' text outside the title counts only on small HTML pages).
    """
    lowered = {str(k).lower(): str(v) for k, v in headers.items()}
    if status in BLOCK_STATUSES and "cf-mitigated" in lowered:
        return BlockSignal(kind="cloudflare_challenge", status=status)
    head = (body or "")[:SNIFF_CHARS]
    title = _title(head)
    if title.startswith("just a moment"):
        return BlockSignal(kind="just_a_moment", status=status)
    server = lowered.get("server", "").lower()
    if status in BLOCK_STATUSES and "cloudflare" in title and (
            title.startswith("attention required") or title.startswith("access denied")):
        return BlockSignal(kind="cloudflare_block", status=status)
    # Only refusals count: a 404/410 from an Akamai edge is a removed listing ('gone' in sources.base).
    if status in BLOCK_STATUSES and ("akamaighost" in server or title == "access denied"):
        return BlockSignal(kind="akamai_denied", status=status)
    if "challenge validation" in title:
        return BlockSignal(kind="challenge_validation", status=status)
    content_type = lowered.get("content-type", "").lower()
    size = len(body or "") if body_size is None else body_size
    if ("html" in content_type or head.lstrip()[:1] == "<") and size <= SMALL_PAGE_CHARS \
            and "challenge validation" in head.lower():
        return BlockSignal(kind="challenge_validation", status=status)
    return None


def _sniff_text(response: httpx.Response) -> str:
    """Decoded head of a text-like body ('' for binaries such as PDFs or images)."""
    content_type = response.headers.get("content-type", "").lower()
    if content_type and not any(kind in content_type for kind in ("text", "html", "json", "xml")):
        return ""
    try:
        raw = response.content[: SNIFF_CHARS * 2]
    except httpx.ResponseNotRead:
        return ""
    return raw.decode(response.encoding or "utf-8", errors="replace")[:SNIFF_CHARS]


def detect_block_response(response: httpx.Response) -> BlockSignal | None:
    """:func:`detect_block` for an httpx response (body head only)."""
    try:
        size = len(response.content)
    except httpx.ResponseNotRead:
        size = 0
    return detect_block(response.status_code, response.headers, _sniff_text(response), body_size=size)


def _request_url(response: httpx.Response) -> str:
    try:
        return str(response.request.url)
    except RuntimeError:  # a response built without a request (tests)
        return ""


def raise_if_blocked(response: httpx.Response, *, source: str, url: str | None = None) -> None:
    """Raise :class:`SourceBlockedError` when ``response`` is a bot block."""
    signal = detect_block_response(response)
    if signal is not None:
        raise SourceBlockedError(source, url or _request_url(response), signal)


# --------------------------------------------------------------------------- back-off state (app_state)


def backoff_key(source: str) -> str:
    return f"sources.{source}.blocked_until"


async def blocked_until(db: Database, source: str, *, at: datetime | None = None) -> datetime | None:
    """End of an active block back-off for ``source`` (None when it may be contacted)."""
    raw = await repo.get_state(db, backoff_key(source))
    if not isinstance(raw, str):
        return None
    try:
        until = from_db(raw)
    except ValueError:
        return None
    if until is None or until <= to_tr(at or now()):
        return None
    return until


async def record_block(
    db: Database,
    source: str,
    error: SourceBlockedError,
    *,
    expected_gap_s: int | None = None,
    baseline_done: bool | None = None,
    at: datetime | None = None,
    backoff: timedelta = BLOCK_BACKOFF,
) -> datetime:
    """Persist the back-off (never shorter than 24 h) and set ``source_health`` to ``blocked``."""
    until = to_tr(at or now()) + max(backoff, BLOCK_BACKOFF)
    await repo.set_state(db, backoff_key(source), to_db(until))
    await repo.update_source_health(
        db, source, state=BLOCKED_STATE,
        error=f"{error.message}; {until:%d.%m %H:%M} sonrasına kadar istek atılmayacak",
        expected_gap_s=expected_gap_s, baseline_done=baseline_done,
    )
    return until


def backoff_message(source: str, until: datetime) -> str:
    """Turkish line for a skipped run."""
    return f"{source}: site bot engeli gösterdiği için {to_tr(until):%d.%m %H:%M} sonrasına kadar istek atılmıyor"
