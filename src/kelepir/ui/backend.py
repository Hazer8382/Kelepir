"""Data access and actions of the web panel. Owner: G (interface).

:class:`PanelBackend` is the default implementation over an :class:`AppContext` (reads through
``notify.queries``/``repo``, actions through ``ctx.pipeline`` and ``notify.actions``).
``ui.app.create_app(ctx, backend=...)`` accepts any object with the same async methods, so the
routes can be tested with fakes.
"""

from __future__ import annotations

import asyncio
import contextlib
import io
import json
import logging
import os
import re
import secrets as secrets_mod
import sys
from collections import OrderedDict
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any

import yaml

from kelepir.config.loader import ensure_secrets_file, load_secrets, secrets_file_is_external
from kelepir.config.settings import Secrets
from kelepir.core.context import AppContext
from kelepir.core.enums import CallStatus, Category, Channel, FilterStep, JobLane, OutcomeKind, Stage
from kelepir.core.errors import NotReadyError
from kelepir.core.models import Evaluation, Fact, Listing, Observation, ProcessResult, RawInput, Verdict
from kelepir.core.timeutil import from_db, now
from kelepir.db import repo
from kelepir.net.http import is_forbidden_host
from kelepir.notify import actions, istek, istek_belgeler, notice, queries, takip, unevaluated
from kelepir.notify import verdicts as vv
from kelepir.notify.files import confine, is_image, resolve_stored_path
from kelepir.notify.templates import (
    AI_VERDICT_LABELS,
    ai_alinmaz_only,
    ai_section_lines,
    build_verdict,
    delta_text,
    listing_source_label,
    report_sections,
)
from kelepir.ops.health import HealthReport, collect_health
from kelepir.ui.auth import configured_token, token_problem
from kelepir.ui.charts import ScatterChart, price_km_chart

log = logging.getLogger(__name__)

IMAP_TEST_TIMEOUT_S = 20.0
IMAP_HINTS: tuple[tuple[str, str, int], ...] = (("Gmail", "imap.gmail.com", 993), ("iCloud", "imap.mail.me.com", 993))
_HOSTNAME_RE = re.compile(r"^(?=.{1,253}$)(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z][a-z0-9-]{0,62}$")
_BOT_TOKEN_RE = re.compile(r"^\d{3,}:[A-Za-z0-9_-]{20,}$")
ImapFactory = Callable[[str, int, float], Any]  # -> aioimaplib.IMAP4_SSL-like client
PAGE_SIZE = 60
THUMB_BOX = (320, 320)
THUMB_CACHE_ITEMS = 400
THUMB_CACHE_BYTES = 32 * 1024 * 1024
CHART_YEARS = 1  # model years either side of the listing on the price/km chart
CHART_DAYS = 90  # only listings seen in this many days (the market moves)
RESTART_WAIT_S = 10.0  # Ayarlar → Telegram → Kaydet waits this long for the bot to start


@dataclass
class IstekView:
    """One U29 Gözcü request on the '⭐ Takip' page."""

    request: istek.GozcuRequest
    listing: Listing | None = None
    evaluation: Evaluation | None = None
    verdict: str | None = None
    hidden_reason: str | None = None
    prices: list[tuple[datetime, int]] = field(default_factory=list)


@dataclass
class LinkAnalysis:
    """'Yeni analiz' with a sahibinden/arabam link: the Gözcü request it created (U29) and what
    happened to the documents sent with it (attached to the stored listing, or waiting for the
    Gözcü's capture)."""

    request_id: int
    created: bool
    listing_id: int | None = None
    waiting_files: int = 0
    result: ProcessResult = field(default_factory=ProcessResult)


@dataclass
class IstekStatus:
    """Live state of one Gözcü request for the 'Yeni analiz' result page."""

    request: istek.GozcuRequest
    listing_id: int | None = None
    verdict: str | None = None
    hidden_reason: str | None = None
    waiting_files: int = 0  # documents sent with the link, waiting for the Gözcü's capture
    waiting_text: bool = False

    @property
    def open(self) -> bool:
        """Still waiting for the Gözcü (the result page keeps refreshing)."""
        return self.request.waiting and self.request.status not in ("kaldirildi",)


@dataclass
class VerdictCard:
    """One listing line on the list pages."""

    listing: Listing
    evaluation: Evaluation | None
    verdict: Verdict | None = None
    call_status: CallStatus | None = None
    call_note: str | None = None
    tracked: bool = False
    first_price: int | None = None
    photo_id: int | None = None  # first car photo (attachment kind 'photo') that still exists
    ai_review: vv.AiReview | None = None  # '🤖 AI incelemesi' (U21)

    @property
    def listing_id(self) -> int:
        return int(self.listing.id or 0)

    @property
    def category(self) -> Category | None:
        return self.evaluation.category if self.evaluation is not None else None

    @property
    def group(self) -> str | None:
        """Panel group key (U15/U16/U21); None = Elenenler."""
        return vv.group_key(self.listing, self.evaluation)

    @property
    def label(self) -> str:
        """'⭐ FIRSAT', '⏳ İnceleniyor', '✅ ALINIR' ... (the system's verdict as shown)."""
        return vv.display_label(self.evaluation)

    @property
    def css(self) -> str:
        return vv.display_css(self.evaluation)

    @property
    def pending(self) -> bool:
        return vv.is_pending(self.evaluation)

    @property
    def hidden_reason(self) -> str | None:
        """Why it is on 'Elenenler': the user's own ❌ (U25 'Senin kararın'), else the hidden verdict
        (U33: for a show_all listing the reason of its visible ❌)."""
        return vv.user_hidden_reason(self.listing) or vv.hidden_reason(self.evaluation)

    @property
    def shown_all(self) -> bool:
        """U33: every listing of its source is shown (a hard-rule verdict is a visible ❌); U34: also a
        listing of the focus families."""
        return vv.shown_all(self.listing)

    @property
    def focused(self) -> bool:
        """U34: a listing of the focus families (every one shown and announced)."""
        return vv.focused(self.listing)

    @property
    def summary_line(self) -> str | None:
        """U24/U25 one line: the İnceleme reason, the AI's short reason or '🤖 AI değerlendiriyor'."""
        return vv.summary_line(self.evaluation)

    @property
    def inceleme_reason(self) -> str | None:
        return vv.inceleme_reason(self.evaluation)

    @property
    def ai_short(self) -> str | None:
        return vv.ai_short_reason(self.evaluation)

    @property
    def ai_label(self) -> str | None:
        decision = vv.ai_decision(self.evaluation)
        return AI_VERDICT_LABELS.get(str(decision.get("verdict"))) if decision is not None else None

    @property
    def ai_lines(self) -> list[str]:
        """The 'Yapay zekâ' block of the detail page (details only for an AI ALINIR/ARA, U24)."""
        return ai_section_lines(self.evaluation) if self.evaluation is not None else []

    @property
    def ai_alinmaz_only(self) -> bool:
        """U24: an AI ❌ shows only its short reason (no report, no details)."""
        return self.evaluation is not None and ai_alinmaz_only(self.evaluation)

    @property
    def user_verdict(self) -> str | None:
        return vv.user_verdict(self.listing)

    @property
    def user_verdict_label(self) -> str | None:
        return vv.user_verdict_label(self.listing)

    @property
    def offer(self) -> vv.Offer | None:
        return vv.offer_for(self.evaluation, self.listing)

    @property
    def olur(self) -> vv.Olur | None:
        return vv.olur_of(self.evaluation)

    @property
    def favourite(self) -> vv.Favourite | None:
        return vv.favourite_of(self.evaluation)

    @property
    def current_price(self) -> int | None:
        return self.listing.price.cash if self.listing.price is not None else None

    @property
    def is_stock(self) -> bool:
        """Part of a corporate source's stock at its first crawl (quiet baseline evaluation)."""
        return bool(self.listing.extra.get("baseline"))

    @property
    def reserved(self) -> bool:
        return self.listing.extra.get("reserved") is True

    @property
    def gone(self) -> bool:
        """No longer for sale (left the inventory or marked sold)."""
        return bool(self.listing.extra.get("removed_at")) or self.listing.extra.get("sold") is True

    @property
    def source_label(self) -> str:
        return listing_source_label(self.listing.source)

    @property
    def listed_on(self) -> date | None:
        """Listing date, else the day the app first saw the listing."""
        if self.listing.listing_date is not None:
            return self.listing.listing_date
        return self.listing.first_seen.date() if self.listing.first_seen is not None else None


@dataclass
class CardGroup:
    """One verdict group's cards on the current page of the grouped panel list
    (:data:`kelepir.notify.queries.GROUP_SORT`)."""

    group: queries.VerdictGroup | None  # None: listings without a verdict (never in the panel lists)
    cards: list[VerdictCard] = field(default_factory=list)
    total: int | None = None  # listings of the group on all pages (None: unknown)
    continued: bool = False  # the group already began on an earlier page

    @property
    def key(self) -> str:
        return self.group.key if self.group is not None else "diger"

    @property
    def heading(self) -> str:
        return self.group.heading if self.group is not None else "Diğer"

    @property
    def hint(self) -> str:
        return self.group.hint if self.group is not None else ""


def _rows_before(group: queries.VerdictGroup | None, totals: Mapping[str, int]) -> int:
    """Rows of the grouped list ahead of ``group`` (None: after every verdict group)."""
    keys = [g.key for g in queries.VERDICT_GROUPS]
    end = keys.index(group.key) if group is not None else len(keys)
    return sum(int(totals.get(k, 0)) for k in keys[:end])


def group_cards(cards: Sequence[VerdictCard], *, offset: int = 0,
                totals: Mapping[str, int] | None = None) -> list[CardGroup]:
    """Split one page of the grouped panel list into its verdict groups (:data:`queries.VERDICT_GROUPS`
    order, cards without a group last, card order kept inside a group). ``totals`` (listings per group
    key on all pages, :func:`queries.group_counts`) gives each heading its count and, with ``offset``
    (rows on the pages before), tells whether the page's first group began on an earlier page."""
    buckets: dict[str | None, CardGroup] = {}
    for card in cards:
        group = queries.group_of(card.listing, card.evaluation)
        key = group.key if group is not None else None
        if key not in buckets:
            total = totals.get(key) if totals and key is not None else None
            buckets[key] = CardGroup(group=group, total=total)
        buckets[key].cards.append(card)
    order: list[str | None] = [*(g.key for g in queries.VERDICT_GROUPS), None]
    groups = [buckets[key] for key in order if key in buckets]
    if groups and totals and offset > 0:
        groups[0].continued = offset > _rows_before(groups[0].group, totals)
    return groups


@dataclass
class PanelPage:
    """One page of the main panel list."""

    cards: list[VerdictCard] = field(default_factory=list)
    counts: dict[Category, int] = field(default_factory=dict)
    total: int = 0
    page: int = 1
    pages: int = 1
    offset: int = 0  # rows on the pages before this one
    group_counts: dict[str, int] = field(default_factory=dict)  # listings per verdict group key, all pages
    chip_counts: dict[str, int] = field(default_factory=dict)  # per group without the group/category filter
    pending: int = 0  # round 5: '⏳ Okunuyor: N' - rows waiting for their page, counted, never listed
    olur_counts: dict[str, int] = field(default_factory=dict)  # per olur band without the olur filter

    @property
    def groups(self) -> list[CardGroup]:
        """The cards under their verdict group headings (default sort, :data:`queries.GROUP_SORT`)."""
        return group_cards(self.cards, offset=self.offset, totals=self.group_counts)


@dataclass
class UnevaluatedView:
    """One 'Değerlendirilemeyenler' entry for the panel (U21) with the pictures that still exist."""

    item: unevaluated.UnevaluatedInput
    pictures: list[int] = field(default_factory=list)  # indexes into item.files whose file exists
    missing: int = 0  # pictures removed by the retention meanwhile


@dataclass
class AttachmentView:
    id: int
    kind: str
    name: str
    is_image: bool
    created_at: datetime | None = None
    missing: bool = False  # file gone (e.g. 14-day raw retention) or outside the app folders

    @property
    def is_photo(self) -> bool:
        return self.kind in queries.PHOTO_KINDS


@dataclass
class ListingDetail:
    card: VerdictCard
    evaluations: list[Evaluation] = field(default_factory=list)
    facts: list[Fact] = field(default_factory=list)
    observations: list[Observation] = field(default_factory=list)
    attachments: list[AttachmentView] = field(default_factory=list)
    outcomes: list[dict[str, Any]] = field(default_factory=list)
    report: dict[str, str] = field(default_factory=dict)
    distance_km: float | None = None  # never filled any more: the distance to the base city is never shown (U21)
    chart: ScatterChart | None = None
    chart_note: str | None = None

    @property
    def listing(self) -> Listing:
        return self.card.listing

    @property
    def photos(self) -> list[AttachmentView]:
        """Car photos that still exist (gallery)."""
        return [a for a in self.attachments if a.is_photo and a.is_image and not a.missing]

    @property
    def files(self) -> list[AttachmentView]:
        """Everything else: screenshots, PDFs, the text bundle, expired files."""
        shown = {a.id for a in self.photos}
        return [a for a in self.attachments if a.id not in shown]


@dataclass
class SettingsView:
    preset: str
    presets: dict[str, int]
    sources: list[tuple[str, bool]]
    overrides: dict[str, Any]
    telegram_enabled: bool
    telegram_configured: bool
    telegram_chat_id: int | None
    telegram_running: bool
    secrets_path: str
    telegram_token_saved: bool = False
    imap_enabled: bool = False
    imap_configured: bool = False
    imap_user: str | None = None
    imap_host: str = "imap.gmail.com"
    imap_port: int = 993
    imap_folder: str = "INBOX"
    remote_enabled: bool = False
    panel_token_saved: bool = False
    panel_token_short: bool = False
    ui_host: str = "127.0.0.1"
    ui_port: int = 8765
    allowed_hosts: list[str] = field(default_factory=list)
    token_suggestion: str = ""
    secrets_external: bool = False
    # Telegram minimal mode and its opportunity filter (decisions.md U14, policy of U15-U21; settings
    # telegram.*; the defaults mirror config.settings.FirsatSection).
    telegram_minimal: bool = True
    firsat_tiers: list[str] = field(default_factory=lambda: ["P1", "P2"])
    firsat_min_discount_pct: float = 3.0
    firsat_min_confidence: str = "low"
    firsat_min_budget_pct: float = 0.0


@dataclass
class ChatLookup:
    """Result of Ayarlar → Telegram → 'chat_id bul'."""

    chats: list[Any] = field(default_factory=list)  # notify.telegram_bot.ChatCandidate
    error: str | None = None
    token_saved: bool = False


def _form_number(value: str | float | None) -> float | None:
    """A number typed into a form ('5', '5,5', '%50'); None when it is not one."""
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return float(value)
    text = str(value or "").strip().lstrip("%").strip().replace(",", ".")
    try:
        number = float(text)
    except ValueError:
        return None
    return number if number == number and abs(number) != float("inf") else None


def valid_imap_host(host: str) -> bool:
    """A plain DNS name (no scheme/port/path); never a marketplace domain."""
    text = host.strip().lower().rstrip(".")
    return bool(_HOSTNAME_RE.match(text)) and not is_forbidden_host(text)


async def imap_login_check(
    host: str,
    port: int,
    user: str,
    password: str,
    folder: str = "INBOX",
    *,
    factory: ImapFactory | None = None,
    timeout: float = IMAP_TEST_TIMEOUT_S,
) -> tuple[bool, str]:
    """Log in, open ``folder`` and log out (Ayarlar → E-posta → Test). Turkish result; never the password."""
    if factory is None:
        def factory(h: str, p: int, t: float) -> Any:
            from aioimaplib import aioimaplib  # lazy: no import-time cost

            return aioimaplib.IMAP4_SSL(host=h, port=p, timeout=t)

    client: Any = None
    try:
        client = factory(host, port, timeout)
        await asyncio.wait_for(client.wait_hello_from_server(), timeout)
        response = await asyncio.wait_for(client.login(user, password), timeout)
        if getattr(response, "result", None) != "OK":
            return False, ("Giriş reddedildi: e-posta adresini ve uygulama şifresini kontrol edin (Gmail'de 2 Adımlı "
                           "Doğrulama ve uygulama şifresi gerekir; iCloud'da kullanıcı adı olarak önce @'ten önceki "
                           "kısmı deneyin).")
        response = await asyncio.wait_for(client.select(folder), timeout)
        if getattr(response, "result", None) != "OK":
            return False, f"Giriş başarılı ama '{folder}' klasörü açılamadı."
        return True, f"Bağlantı başarılı: {host} · {folder} okunabiliyor."
    except TimeoutError:
        return False, f"{host}:{port} zamanında yanıt vermedi; sunucu adını, portu ve internet bağlantısını kontrol edin."
    except OSError as exc:
        log.warning("imap test: cannot connect to %s:%s (%s)", host, port, type(exc).__name__)
        return False, f"{host}:{port} adresine bağlanılamadı; sunucu adını ve portu kontrol edin."
    except Exception as exc:  # noqa: BLE001 - the panel shows a Turkish message, details go to the log
        log.warning("imap test failed (%s)", type(exc).__name__)
        return False, "Bağlantı denemesi başarısız oldu; ayrıntılar log dosyasında."
    finally:
        if client is not None:
            with contextlib.suppress(Exception):
                await asyncio.wait_for(client.logout(), 5)


def make_thumbnail(path: Path, box: tuple[int, int] = THUMB_BOX) -> bytes | None:
    """JPEG thumbnail that fits ``box`` (EXIF rotation applied); None when Pillow cannot read it.

    Blocking (Pillow): call through ``asyncio.to_thread``.
    """
    from PIL import Image, ImageOps  # lazy: no import-time cost for the panel

    try:
        with Image.open(path) as image:
            image.draft("RGB", box)  # JPEG: decode at a reduced size (fast for big photos)
            picture = ImageOps.exif_transpose(image) or image
            picture.thumbnail(box)
            if picture.mode not in ("RGB", "L"):
                picture = picture.convert("RGB")
            out = io.BytesIO()
            picture.save(out, "JPEG", quality=72, optimize=True)
            return out.getvalue()
    except Exception:  # noqa: BLE001 - unreadable/odd image: the caller serves nothing
        log.debug("thumbnail failed for %s", path.name, exc_info=True)
        return None


def _verdict_for(listing: Listing, evaluation: Evaluation | None, settings: Any) -> Verdict | None:
    if evaluation is None or evaluation.category is None:
        return None
    try:
        return build_verdict(listing, evaluation, settings=settings)
    except Exception:
        log.warning("verdict build failed for listing %s", listing.id, exc_info=True)
        return None


_TOP_KEY = re.compile(r"^([A-Za-z_][\w-]*)\s*:")
_SUB_KEY = re.compile(r"^(\s+)([A-Za-z_][\w-]*)(\s*:\s*)(.*?)(\s+#.*)?$")


def set_yaml_section_values(text: str, section: str, values: dict[str, Any]) -> str:
    """Set ``section.key`` scalars in a simple two-level YAML file, keeping comments and layout."""
    lines = text.splitlines(keepends=True)
    in_section = False
    section_index: int | None = None
    found: set[str] = set()
    for index, line in enumerate(lines):
        body = line.rstrip("\r\n")
        ending = line[len(body):] or "\n"
        top = _TOP_KEY.match(body)
        if top:
            in_section = top.group(1) == section
            if in_section:
                section_index = index
            continue
        if not in_section:
            continue
        match = _SUB_KEY.match(body)
        if match and match.group(2) in values and match.group(2) not in found:
            key = match.group(2)
            lines[index] = f"{match.group(1)}{key}{match.group(3)}{_yaml_scalar(values[key])}{match.group(5) or ''}{ending}"
            found.add(key)
    missing = [k for k in values if k not in found]
    if missing:
        extra = [f"  {k}: {_yaml_scalar(values[k])}\n" for k in missing]
        if section_index is None:
            if lines and not lines[-1].endswith("\n"):
                lines[-1] += "\n"
            lines.extend([f"{section}:\n", *extra])
        else:
            lines[section_index + 1 : section_index + 1] = extra
    return "".join(lines)


def _yaml_scalar(value: Any) -> str:
    if value is None:
        return '""'
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, int):
        return str(value)
    return json.dumps(str(value), ensure_ascii=False)


class PanelBackend:
    """Default panel backend over a live :class:`AppContext`."""

    def __init__(self, ctx: AppContext, *, imap_factory: ImapFactory | None = None,
                 telegram_lookup: Callable[..., Any] | None = None) -> None:
        self.ctx = ctx
        self._imap_factory = imap_factory
        self._telegram_lookup = telegram_lookup  # tests: replaces notify.telegram_bot.find_start_chats
        self._chat_lock: asyncio.Lock | None = None
        self._thumbs: OrderedDict[tuple[int, int, int], bytes] = OrderedDict()
        self._thumb_bytes = 0
        self._background: set[asyncio.Future[Any]] = set()

    def _attachment_roots(self) -> tuple[Path, ...]:
        paths = self.ctx.config.paths
        return (paths.data_dir, paths.processed_dir, paths.watch_dir)

    @property
    def settings(self) -> Any:
        return self.ctx.config.settings

    @property
    def pipeline_ready(self) -> bool:
        return self.ctx.pipeline is not None

    # ------------------------------------------------------------------ reads

    def _first_photo(self, rows: list[dict[str, Any]]) -> int | None:
        data_dir, roots = self.ctx.config.paths.data_dir, self._attachment_roots()
        for row in rows:
            path = confine(resolve_stored_path(str(row["path"]), data_dir), roots)
            if path is not None and is_image(path):
                return int(row["id"])
        return None

    async def _cards(self, rows: list[queries.ListingRow], *, with_first_price: bool = False) -> list[VerdictCard]:
        photos = await queries.photo_attachments(self.ctx.db, [row.listing_id for row in rows])
        try:
            reviews = await queries.ai_reviews(self.ctx.db, rows)
        except Exception:  # informative only; a list must render anyway
            log.warning("AI review states unreadable", exc_info=True)
            reviews = {}
        cards = []
        for row in rows:
            first_price = None
            if with_first_price:
                priced = [o for o in await repo.get_observations(self.ctx.db, row.listing_id) if o.price_cash]
                first_price = priced[0].price_cash if priced else None
            cards.append(
                VerdictCard(
                    listing=row.listing,
                    evaluation=row.evaluation,
                    verdict=_verdict_for(row.listing, row.evaluation, self.settings),
                    call_status=row.call_status,
                    call_note=row.call_note,
                    tracked=row.tracked,
                    first_price=first_price,
                    photo_id=self._first_photo(photos.get(row.listing_id, [])),
                    ai_review=reviews.get(row.listing_id),
                )
            )
        return cards

    async def cards(self, *, category: Category | None = None, limit: int = 100) -> list[VerdictCard]:
        rows = await queries.latest_rows(
            self.ctx.db, categories=[category] if category else None, shown_only=True, limit=limit
        )
        return await self._cards(rows)

    async def category_counts(self) -> dict[Category, int]:
        return await queries.category_counts(self.ctx.db)

    async def panel_page(self, flt: queries.ListFilter, *, page: int = 1, page_size: int | None = None) -> PanelPage:
        """Main panel list: tabs (Yeni / Mevcut stok), last N days, origin, category, sort, paging
        (by default grouped by verdict: :attr:`PanelPage.groups`)."""
        page = max(1, int(page))
        page_size = int(page_size or PAGE_SIZE)
        result = await queries.listing_page(self.ctx.db, flt, limit=page_size, offset=(page - 1) * page_size)
        pages = max(1, -(-result.total // page_size))
        if page > pages:  # an old link past the end: show the last page instead of an empty one
            page = pages
            result = await queries.listing_page(self.ctx.db, flt, limit=page_size, offset=(page - 1) * page_size)
        try:
            pending = await queries.pending_count(self.ctx.db)
        except Exception:  # informative only: the list must render anyway
            log.warning("pending count unreadable", exc_info=True)
            pending = 0
        return PanelPage(cards=await self._cards(result.rows), counts=result.counts, total=result.total,
                         page=page, pages=pages, offset=(page - 1) * page_size,
                         group_counts=result.group_counts, chip_counts=result.chip_counts, pending=pending,
                         olur_counts=result.olur_counts)

    async def call_cards(self, *, include_eliminated: bool = False) -> list[VerdictCard]:
        rows = await queries.call_list_rows(self.ctx.db, include_eliminated=include_eliminated, limit=100)
        return await self._cards(rows)

    async def tracked_cards(self) -> list[VerdictCard]:
        return await self._cards(await queries.tracked_rows(self.ctx.db), with_first_price=True)

    async def istek_views(self) -> list[IstekView]:
        """U29 '⭐ Takip': the Gözcü requests (newest first) with status, price history and verdict;
        hidden cars show ALINMAZ + the reason here (never in the normal lists)."""
        views: list[IstekView] = []
        for request in await istek.list_requests(self.ctx.db, limit=100):
            listing, evaluation = await istek.listing_of(self.ctx.db, request)
            history: list[tuple[datetime, int]] = []
            reason = None
            if listing is not None and listing.id is not None:
                history = istek.price_history(await repo.get_observations(self.ctx.db, listing.id))
                if evaluation is not None:
                    reason = istek.hidden_reason_text(listing, evaluation)
            views.append(IstekView(request=request, listing=listing, evaluation=evaluation,
                                   verdict=istek.verdict_key(evaluation) if evaluation is not None else None,
                                   hidden_reason=vv.clean_reason(reason) if reason else None, prices=history))
        return views

    async def create_istek(self, url: str) -> str:
        """Panel paste-link box: a sahibinden/arabam listing link becomes a Gözcü request (the URL
        string is only parsed; the server never opens it)."""
        info = istek.request_link(url)
        if info is None:
            raise ValueError("not a Gözcü link")
        request, created = await istek.create_request(self.ctx.db, info, source="panel")
        await istek.write_request_file(self.ctx.db, self.ctx.config.paths.watch_dir)
        return f"👁 Gözcü'ye gönderildi (No {request.id}); inceleyince burada ve Telegram'da görünür." if created \
            else f"👁 No {request.id} yeniden Gözcü'ye gönderildi."

    async def stop_istek(self, request_id: int) -> str:
        request = await istek.stop_request(self.ctx.db, request_id)
        if request is None:
            raise ValueError("unknown request")
        if request.listing_id is not None:
            # like Telegram /birak: the listing leaves ⭐ Takip too (else the follow sync re-follows it)
            await takip.unfollow_listing(self.ctx, request.listing_id)
        await istek.write_request_file(self.ctx.db, self.ctx.config.paths.watch_dir)
        return f"Takip bırakıldı: No {request.id}."

    async def link_analysis(self, url: str, *, files: Sequence[Path] = (), text: str | None = None) -> LinkAnalysis:
        """'Yeni analiz' with a sahibinden/arabam link (U29, like the Telegram flow): a Gözcü request
        (the URL string is only parsed; the server never opens it). Documents / text sent with it join
        the same listing: attached at once when the listing is already stored (rules re-evaluated; the
        AI review waits for the Gözcü's fresh read so one AI run sees everything), otherwise kept with
        the request until the Gözcü's capture creates the listing (:mod:`kelepir.notify.istek_belgeler`,
        attached by the pipeline before its AI review)."""
        info = istek.request_link(url)
        if info is None:
            raise ValueError("not a Gözcü link")
        db = self.ctx.db
        request, created = await istek.create_request(db, info, source="panel")
        await istek.write_request_file(db, self.ctx.config.paths.watch_dir)
        result = ProcessResult(messages=[
            f"👁 Gözcü'ye gönderildi (No {request.id}): Gözcü ilanı kendi Chrome'unda açıp okuyunca karar burada "
            "ve Telegram'da görünür." if created else f"👁 No {request.id} yeniden Gözcü'ye gönderildi."])
        known = request.listing_id
        if known is None and info.listing_id:
            found = await repo.find_listing(db, info.source.value, info.listing_id)
            known = found.id if found is not None else None
        out = LinkAnalysis(request_id=request.id, created=created, listing_id=known, result=result)
        note = text.strip() if text and text.strip() else None
        if not (files or note):
            if known is not None:
                result.listing_ids.append(known)
            return out
        if known is not None and self.ctx.pipeline is not None:
            raw = RawInput(files=list(files), note=note, listing_id=known, channel=Channel.PANEL, received_at=now())
            attached = await self.ctx.pipeline.process_input(raw, deep=False)
            result.messages.extend(attached.messages)
            result.errors.extend(attached.errors)
            result.evaluations.extend(attached.evaluations)
            result.messages.append(f"📎 Belgeler kayıtlı ilana (#{known}) eklendi; yapay zekâ, Gözcü sayfayı okuyunca "
                                   "ilanla birlikte hepsine bakacak.")
            result.listing_ids.append(known)
            return out
        docs = await istek_belgeler.store(db, request.id, files, note, data_dir=self.ctx.config.paths.data_dir)
        out.waiting_files = len(docs.files)
        parts = [f"{len(docs.files)} belge"] if docs.files else []
        if docs.text:
            parts.append("not")
        result.messages.append(f"📎 {' ve '.join(parts)} bu istekle saklandı; Gözcü ilanı açınca ilana eklenip "
                               "birlikte değerlendirilecek.")
        if known is not None:
            result.listing_ids.append(known)
        return out

    async def istek_status(self, request_id: int) -> IstekStatus | None:
        """Live state of a Gözcü request ('Yeni analiz' result page)."""
        db = self.ctx.db
        request = await istek.get_request(db, request_id)
        if request is None:
            return None
        listing, evaluation = await istek.listing_of(db, request)
        if listing is None and request.listing_no:  # a stored listing the Gözcü has not re-read yet
            listing = await repo.find_listing(db, request.site, request.listing_no)
            if listing is not None and listing.id is not None:
                evaluation = await repo.latest_evaluation(db, listing.id)
        reason = None
        if listing is not None and evaluation is not None:
            reason = istek.hidden_reason_text(listing, evaluation)
        docs = await istek_belgeler.get(db, request_id)
        return IstekStatus(
            request=request,
            listing_id=listing.id if listing is not None else None,
            verdict=istek.verdict_key(evaluation) if evaluation is not None else None,
            hidden_reason=vv.clean_reason(reason) if reason else None,
            waiting_files=len(docs.files) if docs is not None else 0,
            waiting_text=bool(docs is not None and docs.text),
        )

    async def add_documents(self, listing_id: int, files: Sequence[Path], note: str | None = None) -> ProcessResult:
        """'Ek rapor / belge ekle' on a listing: the files become its attachments (ekspertiz PDFs read
        as report facts, KVKK-scrubbed), the note a user note; the rules re-evaluate and a deep AI
        analysis is queued in lane U with the new documents and the earlier analysis."""
        if await repo.get_listing(self.ctx.db, listing_id) is None:
            raise NotReadyError("İlan bulunamadı.")
        clean = note.strip() if note and note.strip() else None
        raw = RawInput(files=list(files), note=clean, listing_id=listing_id, channel=Channel.PANEL, received_at=now())
        return await self._pipeline().process_input(raw)

    async def rejected_cards(self, *, days: int = 7) -> tuple[list[VerdictCard], dict[FilterStep, int]]:
        since = now() - timedelta(days=days)
        rows = await queries.latest_rows(self.ctx.db, filtered_only=True, since=since, limit=300)
        rows = [r for r in rows if not vv.out_of_scope(r.listing)]  # U33: a make the source no longer watches
        counts = await queries.filter_counts(self.ctx.db, since=since)
        return await self._cards(rows), counts

    async def inceleme_cards(self) -> list[VerdictCard]:
        """'🔍 İnceleme' (U25): the cars the user decides with one click."""
        return await self._cards(await queries.inceleme_rows(self.ctx.db))

    async def nav_counts(self) -> dict[str, int]:
        """Count chips of the navigation: '🔍 İnceleme' waiting for the user (U25), unread news of
        followed listings on '⭐ Takip'."""
        return {"inceleme": await queries.inceleme_count(self.ctx.db), "takip": await notice.unread_count(self.ctx.db)}

    async def hidden_cards(self, *, days: int = 7) -> list[VerdictCard]:
        """'Elenenler' part 1 (U15): verdicts hidden from the main lists (hard-rule failures, 🚨)."""
        since = now() - timedelta(days=days)
        return await self._cards(await queries.hidden_rows(self.ctx.db, since=since, limit=300))

    async def unevaluated_inputs(self, *, limit: int = 50) -> list[UnevaluatedView]:
        """'Değerlendirilemeyenler' (U21): inputs that could not be evaluated, newest first."""
        data_dir, roots = self.ctx.config.paths.data_dir, self._attachment_roots()
        views: list[UnevaluatedView] = []
        for item in (await unevaluated.list_unevaluated(self.ctx.db))[:limit]:
            pictures, missing = [], 0
            for index, stored in enumerate(item.files):
                path = confine(resolve_stored_path(stored, data_dir), roots)
                if path is not None and path.is_file() and is_image(path):
                    pictures.append(index)
                else:
                    missing += 1
            views.append(UnevaluatedView(item=item, pictures=pictures, missing=missing))
        return views

    async def unevaluated_file(self, item_id: str, index: int) -> Path | None:
        """A picture of a 'Değerlendirilemeyenler' entry (inside the app folders only)."""
        item = await unevaluated.get_unevaluated(self.ctx.db, item_id)
        if item is None or not 0 <= index < len(item.files):
            return None
        path = confine(resolve_stored_path(item.files[index], self.ctx.config.paths.data_dir),
                       self._attachment_roots())
        return path if path is not None and path.is_file() and is_image(path) else None

    async def unevaluated_thumbnail(self, item_id: str, index: int) -> bytes | None:
        path = await self.unevaluated_file(item_id, index)
        return await asyncio.to_thread(make_thumbnail, path, THUMB_BOX) if path is not None else None

    async def dismiss_unevaluated(self, item_id: str) -> bool:
        return await unevaluated.dismiss_unevaluated(self.ctx.db, item_id)

    async def retry_input(self, item_id: str) -> RawInput | None:
        """A new panel input from a 'Değerlendirilemeyenler' entry (its pictures that still exist + its
        link); None when nothing is left to send."""
        item = await unevaluated.get_unevaluated(self.ctx.db, item_id)
        if item is None:
            return None
        files = [p for p in [await self.unevaluated_file(item_id, i) for i in range(len(item.files))] if p]
        links = [item.link] if item.link else []
        if not files and not links:
            return None
        return RawInput(files=files, links=links, channel=Channel.PANEL, received_at=now())

    async def set_user_verdict(self, listing_id: int, verdict: str | None) -> str:
        """'Benim kararım: Alınır / Ara / Alınmaz' (U21); None removes the mark. 2026-12-01: a car the
        user marks ✅ Alınır gets its AI analysis in the user lane (not behind the automatic queue)."""
        message = await actions.set_user_verdict(self.ctx.db, listing_id, verdict)
        if (verdict or "").strip().lower() == "alinir":
            ai = await self._user_ai(listing_id)
            if ai:
                message += f" {ai}"
        return message

    async def detail(self, listing_id: int) -> ListingDetail | None:
        rows = await queries.rows_for(self.ctx.db, [listing_id])
        if not rows:
            return None
        card = (await self._cards(rows))[0]
        evaluations = await self._evaluations(listing_id)
        data_dir, roots = self.ctx.config.paths.data_dir, self._attachment_roots()
        attachments = []
        for a in await repo.list_attachments(self.ctx.db, listing_id):
            resolved = resolve_stored_path(str(a["path"]), data_dir)
            present = confine(resolved, roots) is not None
            attachments.append(
                AttachmentView(
                    id=int(a["id"]),
                    kind=str(a["kind"]),
                    name=resolved.name,
                    is_image=present and is_image(resolved),
                    created_at=from_db(a.get("created_at")),
                    missing=not present,
                )
            )
        deep = next((e for e in evaluations if e.report), None)
        chart, chart_note = await self._chart(card.listing)
        return ListingDetail(
            card=card,
            evaluations=evaluations,
            facts=await repo.get_facts(self.ctx.db, listing_id),
            observations=await repo.get_observations(self.ctx.db, listing_id),
            attachments=attachments,
            outcomes=await repo.list_user_outcomes(self.ctx.db, listing_id),
            report=report_sections(deep.report) if deep is not None else {},
            chart=chart,
            chart_note=chart_note,
        )

    async def _chart(self, listing: Listing) -> tuple[ScatterChart | None, str | None]:
        """Price/km chart against stored listings of the same family and model-year range."""
        if listing.model_year is None or not (listing.family_key or (listing.make and listing.model)):
            return None, "Model yılı veya model bilinmediği için karşılaştırma grafiği çizilmedi."
        points = await queries.market_points(
            self.ctx.db, listing, years=CHART_YEARS, days=CHART_DAYS,
            exclude_prices=self.settings.price.placeholder_prices,
        )
        years = (listing.model_year - CHART_YEARS, listing.model_year + CHART_YEARS)
        chart = price_km_chart(points, listing.id, years=years)
        if chart is None:
            others = len([p for p in points if p.listing_id != listing.id])
            return None, (f"Karşılaştırma için yeterli ilan yok: aynı modelden ({years[0]}–{years[1]}) son "
                          f"{CHART_DAYS} günde fiyatı ve km'si bilinen {others} ilan var.")
        return chart, None

    async def thumbnail(self, attachment_id: int) -> bytes | None:
        """Small JPEG of an image attachment (panel lists and gallery; cached in memory, never on disk)."""
        path = await self.attachment_file(attachment_id)
        if path is None or not is_image(path):
            return None
        try:
            stat = path.stat()
        except OSError:
            return None
        key = (int(attachment_id), int(stat.st_mtime_ns), int(stat.st_size))
        cached = self._thumbs.get(key)
        if cached is not None:
            self._thumbs.move_to_end(key)
            return cached
        data = await asyncio.to_thread(make_thumbnail, path, THUMB_BOX)
        if data is None:
            return None
        self._thumbs[key] = data
        self._thumb_bytes += len(data)
        while self._thumbs and (len(self._thumbs) > THUMB_CACHE_ITEMS or self._thumb_bytes > THUMB_CACHE_BYTES):
            _, old = self._thumbs.popitem(last=False)
            self._thumb_bytes -= len(old)
        return data

    async def _evaluations(self, listing_id: int) -> list[Evaluation]:
        """Latest overall, latest quick and latest deep evaluation (newest first, no duplicates)."""
        found: dict[int, Evaluation] = {}
        for stage in (None, Stage.QUICK, Stage.DEEP):
            ev = await repo.latest_evaluation(self.ctx.db, listing_id, stage=stage)
            if ev is not None and ev.id is not None:
                found[ev.id] = ev
        return sorted(found.values(), key=lambda e: (e.created_at, e.id or 0), reverse=True)

    async def health(self) -> HealthReport:
        return await collect_health(self.ctx)

    async def gozcu_status(self) -> queries.GozcuStatus:
        """Durum page 'Gözcü' block (U12): app_state written by INTEGRATION, 'henüz veri yok' before."""
        return await queries.gozcu_status(self.ctx.db, self.ctx.config.settings)

    async def settings_view(self) -> SettingsView:
        settings = self.settings
        sources = [
            (name, bool(getattr(getattr(settings.sources, name, None), "enabled", False)))
            for name in actions.source_switch_names(settings)
        ]
        bot = self.ctx.extras.get("telegram_bot")
        secrets: Secrets = self.ctx.config.secrets
        imap = settings.sources.imap
        raw_panel = getattr(getattr(secrets, "panel", None), "token", None)
        return SettingsView(
            preset=settings.notifications.loud_budget_preset,
            presets=dict(settings.notifications.loud_budget_presets),
            sources=sources,
            overrides=await repo.get_settings_overrides(self.ctx.db),
            telegram_enabled=settings.telegram.enabled,
            telegram_configured=secrets.telegram_configured,
            telegram_chat_id=secrets.telegram.chat_id,
            telegram_running=bool(getattr(bot, "running", False)),
            secrets_path=str(self.ctx.config.paths.secrets_path),
            telegram_token_saved=secrets.telegram.token is not None,
            imap_enabled=bool(imap.enabled),
            imap_configured=secrets.imap_configured,
            imap_user=secrets.imap.user,
            imap_host=imap.host,
            imap_port=int(imap.port),
            imap_folder=imap.folder,
            remote_enabled=bool(getattr(settings.ui, "allow_remote", False)),
            panel_token_saved=configured_token(secrets) is not None,
            panel_token_short=raw_panel is not None and configured_token(secrets) is None,
            ui_host=str(settings.ui.host),
            ui_port=int(settings.ui.port),
            allowed_hosts=list(getattr(settings.ui, "allowed_hosts", []) or []),
            token_suggestion=secrets_mod.token_urlsafe(18),
            secrets_external=secrets_file_is_external(self.ctx.config.paths),
            telegram_minimal=bool(settings.telegram.minimal),
            firsat_tiers=[t.value for t in settings.telegram.firsat.tiers],
            firsat_min_discount_pct=float(settings.telegram.firsat.min_discount_pct),
            firsat_min_confidence=settings.telegram.firsat.min_confidence.value,
            firsat_min_budget_pct=round(float(settings.telegram.firsat.min_budget_p) * 100, 1),
        )

    async def attachment_file(self, attachment_id: int) -> Path | None:
        """Attachment file if it lies inside the data, processed or watched folders (no arbitrary reads).

        The stored path may be relative to the data folder or absolute (see notify.files).
        """
        raw = await self.ctx.db.fetchval("SELECT path FROM attachment WHERE id = ?", (attachment_id,))
        if raw is None:
            return None
        return confine(resolve_stored_path(str(raw), self.ctx.config.paths.data_dir), self._attachment_roots())

    def upload_dir(self) -> Path:
        return self.ctx.config.paths.raw_dir / "panel"

    # ------------------------------------------------------------------ actions

    def _pipeline(self) -> Any:
        if self.ctx.pipeline is None:
            raise NotReadyError("İşlem hattı henüz hazır değil (entegrasyon adımı bekleniyor).")
        return self.ctx.pipeline

    async def process_input(self, raw: RawInput) -> ProcessResult:
        return await self._pipeline().process_input(raw)

    async def set_tracked(self, listing_id: int, tracked: bool) -> str:
        """'⭐ Takibe al' / 'Takipten çıkar' (2026-12-01: like the Telegram button, a sahibinden/arabam
        listing goes to the Gözcü, which re-opens it every ``gozcu.request_followup_h`` hours; the AI
        of a followed car runs in the user lane). Returns the Turkish confirmation."""
        if not tracked:
            await takip.unfollow_listing(self.ctx, listing_id)
            return "Takipten çıkarıldı."
        if await repo.get_listing(self.ctx.db, listing_id) is None:
            raise ValueError(f"listing {listing_id} not found")
        request = await takip.follow_listing(self.ctx, listing_id, source="panel")
        ai = await self._user_ai(listing_id)
        hours = int(self.settings.gozcu.request_followup_h)
        every = "saatte bir" if hours == 1 else f"{hours} saatte bir"
        text = (f"⭐ Takibe alındı. Gözcü şimdi açıp bakacak, sonra {every} kontrol edecek; satılırsa, fiyatı ya da "
                "kararı değişirse burada ve Telegram'da haber veririm." if request is not None else
                "⭐ Takibe alındı. Satılırsa, fiyatı ya da kararı değişirse burada ve Telegram'da haber veririm.")
        return text + (f" {ai}" if ai else "")

    async def _user_ai(self, listing_id: int) -> str | None:
        """The AI of the user's own car runs in the user lane (never fails the action)."""
        try:
            done = await takip.promote_user_ai(self.ctx, listing_id)
        except Exception:  # noqa: BLE001
            log.warning("AI of listing %s could not be moved to the user lane", listing_id, exc_info=True)
            return None
        if done is None:
            return None
        return "🤖 Yapay zekâ analizi öne alındı." if done == "promoted" else "🤖 Yapay zekâ analizi kuyruğa alındı."

    # ------------------------------------------------------------------ notices (2026-12-01)

    async def unread_notices(self) -> list[notice.Notice]:
        return await notice.unread_notices(self.ctx.db)

    async def recent_notices(self) -> list[notice.Notice]:
        return await notice.recent_notices(self.ctx.db)

    async def mark_notice_read(self, notice_id: int | None) -> str:
        count = await notice.mark_read(self.ctx.db, notice_id)
        return "Bildirim okundu." if notice_id is not None else f"{count} bildirim okundu."

    async def skip(self, listing_id: int, reason: str, note: str | None = None) -> str:
        return await actions.skip_listing(self.ctx.db, listing_id, reason, note)

    async def outcome(self, listing_id: int, outcome: OutcomeKind, note: str | None = None) -> None:
        await actions.record_outcome(self.ctx.db, listing_id, outcome, note)

    async def set_call_status(self, listing_id: int, status: CallStatus, note: str | None = None) -> None:
        await repo.set_call_status(self.ctx.db, listing_id, status, note=note)

    async def request_deep(self, listing_id: int) -> str:
        pipeline = self._pipeline()
        enabled = getattr(pipeline, "ai_enabled", None)
        if callable(enabled) and not enabled():
            return ("Yapay zekâ kapalı (Ayarlar → Arama profili → Yapay zekâ ya da settings.yaml ai.provider): derin "
                    "analiz yapılmaz, karar kurallara göre verilir.")
        job_id = await pipeline.request_deep(listing_id, lane=JobLane.U)
        if job_id is None:
            return "Derin analiz kuyruğa alınamadı (zaten kuyrukta olabilir)."
        return f"Derin analiz kuyruğa alındı (iş #{job_id}). Sonuç birkaç dakika içinde bu sayfada görünür."

    async def add_note(self, listing_id: int, text: str) -> str:
        pipeline = self._pipeline()
        old = await repo.latest_evaluation(self.ctx.db, listing_id)
        new = await pipeline.add_user_note(listing_id, text)
        if new is None:
            return "Not kaydedildi."
        if old is None:
            return f"Not kaydedildi. Karar: {new.category.label_tr if new.category else 'elendi'}"
        return "Not kaydedildi. " + delta_text(old, new)

    async def set_preset(self, preset: str) -> list[str]:
        return await actions.set_loud_preset(self.ctx, preset)

    async def set_source(self, name: str, enabled: bool) -> list[str]:
        return await actions.set_source_enabled(self.ctx, name, enabled)

    async def reset_override(self, key: str) -> list[str]:
        return await actions.reset_setting(self.ctx, key)

    async def save_telegram_policy(
        self,
        *,
        minimal: bool,
        tiers: Sequence[str],
        min_discount_pct: str | float | None,
        min_confidence: str | None,
        min_budget_pct: str | float | None,
    ) -> list[str]:
        """Ayarlar → Telegram bildirimleri: minimal mode and its opportunity filter (decisions.md
        U14) as panel overrides (``telegram.minimal``, ``telegram.firsat.*``); only changed values
        are stored. Returns Turkish errors (nothing is saved when one value is invalid)."""
        current = self.settings.telegram
        errors: list[str] = []
        wanted_tiers = [t for t in ("P1", "P2", "P3", "P4") if t in {str(x).strip().upper() for x in tiers}]
        if not wanted_tiers:
            errors.append("En az bir model önceliği seçin (ör. P1 ve P2).")
        discount = _form_number(min_discount_pct)
        if discount is None or not 0 <= discount <= 50:
            errors.append("İndirim eşiği 0 ile 50 arasında bir sayı olmalı (yüzde).")
        budget = _form_number(min_budget_pct)
        if budget is None or not 0 <= budget <= 100:
            errors.append("Bütçe olasılığı 0 ile 100 arasında bir sayı olmalı (yüzde).")
        confidence = (min_confidence or "").strip().lower()
        if confidence not in ("low", "medium", "high"):
            errors.append("Fiyat güveni düşük, orta ya da yüksek olmalı.")
        if errors:
            return errors
        assert discount is not None and budget is not None
        changes: dict[str, Any] = {}
        if bool(minimal) != bool(current.minimal):
            changes["telegram.minimal"] = bool(minimal)
        if wanted_tiers != [t.value for t in current.firsat.tiers]:
            changes["telegram.firsat.tiers"] = wanted_tiers
        if abs(discount - float(current.firsat.min_discount_pct)) > 1e-9:
            changes["telegram.firsat.min_discount_pct"] = discount
        if confidence != current.firsat.min_confidence.value:
            changes["telegram.firsat.min_confidence"] = confidence
        if abs(budget / 100 - float(current.firsat.min_budget_p)) > 1e-9:
            changes["telegram.firsat.min_budget_p"] = round(budget / 100, 4)
        for key, value in changes.items():
            errors.extend(await actions.apply_setting(self.ctx, key, value))
        return errors

    def _write_secrets(self, section: str, values: dict[str, Any], *, invalid: str) -> list[str]:
        """Set ``section.key`` values in data/secrets.yaml (comments kept, atomic) and apply them live.

        Secret values are never logged or echoed: a parse/validation problem returns ``invalid``.
        """
        if not values:
            return []
        paths = self.ctx.config.paths
        path = paths.secrets_path
        if secrets_file_is_external(paths):  # KELEPIR_SECRETS_FILE: managed outside the app
            return ["Gizli bilgiler KELEPIR_SECRETS_FILE ile dışarıdan yönetiliyor; panelden kaydedilemez."]
        try:
            if not path.exists():
                ensure_secrets_file(paths)
            original = path.read_text(encoding="utf-8")
        except Exception:
            log.warning("secrets file could not be read", exc_info=False)
            return ["data/secrets.yaml okunamadı; dosyayı kontrol edin."]
        updated = set_yaml_section_values(original, section, values)
        try:
            Secrets.model_validate(yaml.safe_load(updated) or {})
        except Exception:
            return [invalid]
        tmp = path.with_name(path.name + ".tmp")
        try:
            tmp.write_text(updated, encoding="utf-8")
            if sys.platform != "win32":
                with contextlib.suppress(OSError):
                    os.chmod(tmp, path.stat().st_mode & 0o777 or 0o600)
            os.replace(tmp, path)
        except OSError:
            log.warning("secrets file could not be written", exc_info=False)
            with contextlib.suppress(OSError):
                tmp.unlink()
            return ["data/secrets.yaml yazılamadı (dosya açık ya da izin yok olabilir)."]
        actions.replace_config(self.ctx, secrets=load_secrets(path))
        return []

    async def save_telegram(self, *, token: str | None, chat_id: int | None, enabled: bool) -> list[str]:
        """Write token/chat_id into data/secrets.yaml (comments kept) and apply them live; a running
        app's bot is restarted with the new settings (no app restart needed)."""
        values: dict[str, Any] = {}
        if token:
            values["token"] = token.strip()
        if chat_id is not None:
            values["chat_id"] = int(chat_id)
        errors = self._write_secrets("telegram", values, invalid="Telegram bilgileri geçersiz (chat_id bir sayı olmalı).")
        if errors:
            return errors
        errors = await actions.apply_setting(self.ctx, "telegram.enabled", bool(enabled))
        if not errors:
            await self.restart_telegram()
        return errors

    async def restart_telegram(self) -> bool | None:
        """Restart this app's bot so new Telegram settings apply at once. None = no bot in this
        process (CLI); otherwise whether the bot polls now. A slow start (network) goes on in the
        background after RESTART_WAIT_S; the bot then reports on Durum."""
        bot = self.ctx.extras.get("telegram_bot")
        restart = getattr(bot, "restart", None)
        if not callable(restart):
            return None
        task = asyncio.ensure_future(restart())
        done, _pending = await asyncio.wait({task}, timeout=RESTART_WAIT_S)
        if done:
            with contextlib.suppress(Exception):  # the settings are saved; the bot shows its own error
                task.result()
        else:
            self._background.add(task)  # keep a reference until the slow start finishes
            task.add_done_callback(self._background.discard)
        return bool(getattr(bot, "running", False))

    async def save_panel_token(self, token: str) -> list[str]:
        """Ayarlar → Uzaktan erişim: the remote panel password into data/secrets.yaml (>= 16 chars).

        Used only with ``ui.allow_remote: true``; a new password ends every open remote session.
        """
        value = (token or "").strip()
        problem = token_problem(value)
        if problem:
            return [problem]
        return self._write_secrets("panel", {"token": value}, invalid="Panel parolası kaydedilemedi.")

    async def set_telegram_chat(self, chat_id: int) -> list[str]:
        """Save the chat picked from 'chat_id bul' (Telegram enabled state unchanged); when Telegram
        is already switched on, the running app's bot starts listening right away."""
        errors = self._write_secrets("telegram", {"chat_id": int(chat_id)},
                                     invalid="Telegram bilgileri geçersiz (chat_id bir sayı olmalı).")
        if not errors and self.settings.telegram.enabled:
            await self.restart_telegram()
        return errors

    async def telegram_test(self) -> tuple[bool, str]:
        bot = self.ctx.extras.get("telegram_bot")
        if bot is None:
            from kelepir.notify.telegram_bot import TelegramBot

            bot = TelegramBot(self.ctx)
        ok = await bot.send_test_message()
        if ok:
            return True, "Test mesajı gönderildi; Telegram'ı kontrol edin."
        return False, f"Test mesajı gönderilemedi: {getattr(bot, 'last_error', None) or 'bilinmeyen hata'}"

    async def find_telegram_chats(self, token: str | None = None) -> ChatLookup:
        """'chat_id bul': private chats that sent /start in the last 24 h (getUpdates, polling off only).

        ``token`` typed into the form is used (and saved once Telegram accepted it); otherwise the
        saved token. Never runs while this app's bot polls (Telegram allows one getUpdates consumer).
        """
        bot = self.ctx.extras.get("telegram_bot")
        if bool(getattr(bot, "running", False)):
            return ChatLookup(error="Telegram botu şu an dinliyor; chat_id aranamaz. Değiştirmek için 'Telegram "
                                    "etkin' kutusunu kaldırıp Kaydet'e basın (bot durur), sonra tekrar deneyin.")
        typed = (token or "").strip()
        saved = self.ctx.config.secrets.telegram.token
        use = typed or (saved.get_secret_value() if saved is not None else "")
        if not use:
            return ChatLookup(error="Önce BotFather'ın verdiği bot token'ını yazın.")
        if not _BOT_TOKEN_RE.match(use):
            return ChatLookup(error="Bot token'ının biçimi hatalı (123456789:AA… gibi olmalı).")
        if self._chat_lock is None:
            self._chat_lock = asyncio.Lock()
        if self._chat_lock.locked():
            return ChatLookup(error="chat_id araması zaten sürüyor; birkaç saniye sonra sayfayı yenileyin.")
        async with self._chat_lock:
            from kelepir.notify.telegram_bot import find_start_chats, telegram_error_text

            lookup = self._telegram_lookup or find_start_chats
            try:
                chats = list(await lookup(use, http=self.settings.http))
            except Exception as exc:  # noqa: BLE001 - shown as a Turkish message, never the token
                log.warning("telegram chat lookup failed (%s)", type(exc).__name__)
                return ChatLookup(error=telegram_error_text(exc))
        token_saved = False
        if typed and (saved is None or saved.get_secret_value() != typed):
            errors = self._write_secrets("telegram", {"token": typed}, invalid="Bot token'ı kaydedilemedi.")
            token_saved = not errors
        if not chats:
            return ChatLookup(token_saved=token_saved,
                              error="Son 24 saatte bota /start yazan özel sohbet yok. Telegram'da botunuzu açıp "
                                    "Başlat'a (/start) basın, sonra tekrar deneyin.")
        return ChatLookup(chats=chats, token_saved=token_saved)

    async def save_imap(
        self,
        *,
        user: str | None,
        app_password: str | None,
        host: str | None,
        port: str | int | None,
        enabled: bool,
    ) -> list[str]:
        """Ayarlar → E-posta (IMAP): user + app password into data/secrets.yaml, server and the
        ``sources.imap`` switch as panel overrides. Blank fields keep their saved value."""
        imap = self.settings.sources.imap
        errors: list[str] = []
        values: dict[str, Any] = {}
        user_text = (user or "").strip()
        if user_text:
            if len(user_text) > 254 or any(ch.isspace() for ch in user_text):
                errors.append("E-posta adresi / kullanıcı adı geçersiz.")
            else:
                values["user"] = user_text
        password = "".join((app_password or "").split())  # Google shows it as 'abcd efgh ijkl mnop'
        if password:
            if len(password) > 128:
                errors.append("Uygulama şifresi çok uzun.")
            else:
                values["app_password"] = password
        overrides: dict[str, Any] = {}
        host_text = (host or "").strip().lower().rstrip(".")
        if host_text and host_text != imap.host:
            if not valid_imap_host(host_text):
                errors.append("IMAP sunucusu geçersiz (örn. imap.gmail.com ya da iCloud için imap.mail.me.com).")
            else:
                overrides["sources.imap.host"] = host_text
        port_text = str(port).strip() if port is not None else ""
        if port_text:
            if not port_text.isdigit() or not 1 <= int(port_text) <= 65535:
                errors.append("Port 1–65535 arasında bir sayı olmalı (genelde 993).")
            elif int(port_text) != int(imap.port):
                overrides["sources.imap.port"] = int(port_text)
        if errors:
            return errors
        errors = self._write_secrets("imap", values, invalid="E-posta bilgileri kaydedilemedi (geçersiz değer).")
        if errors:
            return errors
        for key, value in overrides.items():
            errors.extend(await actions.apply_setting(self.ctx, key, value))
        if bool(enabled) != bool(self.settings.sources.imap.enabled):
            errors.extend(await actions.set_source_enabled(self.ctx, "imap", bool(enabled)))
        return errors

    async def imap_test(self) -> tuple[bool, str]:
        """Try the saved IMAP login (Ayarlar → E-posta → Bağlantıyı test et)."""
        secrets = self.ctx.config.secrets
        if not secrets.imap_configured or secrets.imap.app_password is None:
            return False, "Önce e-posta adresini ve uygulama şifresini kaydedin."
        imap = self.settings.sources.imap
        if not valid_imap_host(imap.host):
            return False, "IMAP sunucusu geçersiz; ayarı düzeltin."
        return await imap_login_check(imap.host, int(imap.port), secrets.imap.user or "",
                                      secrets.imap.app_password.get_secret_value(), imap.folder,
                                      factory=self._imap_factory)
