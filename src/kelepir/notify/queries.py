"""Read-only views shared by the web panel, the digests and the Telegram bot. Owner: G.

Read-only SQL through ``db.fetch*`` is allowed anywhere (docs/contracts.md §6); models are built
with the public ``repo`` functions (one query per listing is fine at panel scale).

Panel lists (:class:`ListFilter`, :func:`listing_page`): tabs 'Yeni' / 'Mevcut stok', the last N
days, the origin (each corporate source, user-sent, extension/folder, alert mails), the category
and a sort order. Conventions read from ``listing.extra_json`` (written by the pipeline):

- ``baseline`` (bool): a corporate listing that was already online at the source's first crawl;
  the pipeline evaluates it quietly (no alert, no AI). 'Mevcut stok' = these listings, and every
  quiet 'Mevcut stok' evaluation (``scores.extra['current_stock']``), while they are still for
  sale; 'Yeni' = everything else.
- ``removed_at`` (ISO text) / ``sold`` (bool): no longer for sale (left the inventory, 'Satıldı');
  hidden from 'Mevcut stok', shown with a badge elsewhere. ``reserved`` (bool): 'Rezerve' badge.

'Son N gün' uses the listing date (``listing.listing_date``) and falls back to the day the app
first saw the listing (``first_seen``), except for the first crawl's stock (its first-seen day is
the crawl day, not the day the car went on sale). Car photos are attachments of kind ``photo``
(:data:`PHOTO_KINDS`).

Gözcü (U12, the extension's watcher mode in the Windows VM): :func:`gozcu_status` wraps
:func:`kelepir.ingest.gozcu.load_state` (the app_state keys INTEGRATION writes) and adds the new
listings of the last 24 hours per site and today's alerts; it is shown on Durum, in /durum and in
the 21:30 summary, and renders 'henüz veri yok' until the first data arrives.
"""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import PurePosixPath
from statistics import median
from typing import Any

from kelepir.ai.facts import merge_facts
from kelepir.config.settings import Settings
from kelepir.core.enums import CallStatus, Category, FilterStep
from kelepir.core.models import Evaluation, FactSheet, Listing, loads
from kelepir.core.timeutil import from_db, now, start_of_day, to_db, to_tr
from kelepir.db import repo
from kelepir.db.connection import Database
from kelepir.ingest.gozcu import STATE_ALERTS as GOZCU_STATE_ALERTS
from kelepir.ingest.gozcu import GozcuSiteView, GozcuView, TabState
from kelepir.ingest.gozcu import load_state as load_gozcu_state
from kelepir.notify import verdicts as vv
from kelepir.notify.templates import gozcu_site_label

CALL_CATEGORIES: tuple[Category, ...] = (Category.ALINIR, Category.ARA, Category.RISKLI_UCUZ)
CATEGORY_ORDER: dict[Category, int] = {
    Category.ALINIR: 0,
    Category.ARA: 1,
    Category.RISKLI_UCUZ: 2,
    Category.DOLANDIRICILIK: 3,
    Category.ALINMAZ: 4,
}

_LATEST_EVAL_JOIN = (
    "JOIN evaluation e ON e.id = (SELECT e2.id FROM evaluation e2 WHERE e2.listing_id = l.id "
    "ORDER BY e2.created_at DESC, e2.id DESC LIMIT 1)"
)


@dataclass
class ListingRow:
    """A listing with its latest evaluation and user state (call list status, tracked)."""

    listing: Listing
    evaluation: Evaluation | None
    call_status: CallStatus | None = None
    call_note: str | None = None
    tracked: bool = False

    @property
    def category(self) -> Category | None:
        return self.evaluation.category if self.evaluation is not None else None

    @property
    def listing_id(self) -> int:
        return int(self.listing.id or 0)

    @property
    def group_key(self) -> str | None:
        """Panel group (U15/U16/U21; None: Elenenler)."""
        return vv.group_key(self.listing, self.evaluation)


@dataclass(frozen=True)
class PriceChange:
    listing_id: int
    old_price: int
    new_price: int
    changed_at: datetime

    @property
    def change_fraction(self) -> float:
        return (self.new_price - self.old_price) / self.old_price if self.old_price else 0.0


@dataclass(frozen=True)
class MarketRow:
    label: str
    n: int
    median_price: int
    low: int
    high: int


def _marks(values: Sequence[object]) -> str:
    return ", ".join("?" for _ in values)


async def latest_listing_ids(
    db: Database,
    *,
    categories: Sequence[Category] | None = None,
    shown_only: bool = False,
    filtered_only: bool = False,
    since: datetime | None = None,
    until: datetime | None = None,
    limit: int = 100,
) -> list[int]:
    """Listing ids ordered by their latest evaluation (newest first), filtered on that evaluation."""
    clauses: list[str] = []
    params: list[object] = []
    if categories:
        clauses.append(f"e.category IN ({_marks(categories)})")
        params.extend(Category(c).value for c in categories)
    if shown_only:
        clauses.append("e.category IS NOT NULL")
    if filtered_only:
        clauses.append("e.filter_failed IS NOT NULL")
    if since is not None:
        clauses.append("e.created_at >= ?")
        params.append(to_db(since))
    if until is not None:
        clauses.append("e.created_at < ?")
        params.append(to_db(until))
    where = f" WHERE {' AND '.join(clauses)}" if clauses else ""
    rows = await db.fetchall(
        f"SELECT l.id AS listing_id FROM listing l {_LATEST_EVAL_JOIN}{where} "
        "ORDER BY e.created_at DESC, e.id DESC LIMIT ?",
        [*params, limit],
    )
    return [int(r["listing_id"]) for r in rows]


async def rows_for(db: Database, listing_ids: Sequence[int]) -> list[ListingRow]:
    """Build :class:`ListingRow` objects (order kept; missing listings skipped)."""
    ids = list(dict.fromkeys(int(i) for i in listing_ids))
    if not ids:
        return []
    call = {
        r["listing_id"]: r
        for r in await db.fetchall(
            f"SELECT listing_id, status, note FROM call_list WHERE listing_id IN ({_marks(ids)})", ids
        )
    }
    tracked = {
        r["listing_id"]
        for r in await db.fetchall(f"SELECT listing_id FROM tracked WHERE listing_id IN ({_marks(ids)})", ids)
    }
    rows: list[ListingRow] = []
    for lid in ids:
        listing = await repo.get_listing(db, lid)
        if listing is None:
            continue
        evaluation = await repo.latest_evaluation(db, lid)
        entry = call.get(lid)
        rows.append(
            ListingRow(
                listing=listing,
                evaluation=evaluation,
                call_status=CallStatus(entry["status"]) if entry else None,
                call_note=entry["note"] if entry else None,
                tracked=lid in tracked,
            )
        )
    return rows


async def latest_rows(
    db: Database,
    *,
    categories: Sequence[Category] | None = None,
    shown_only: bool = False,
    filtered_only: bool = False,
    since: datetime | None = None,
    until: datetime | None = None,
    limit: int = 100,
) -> list[ListingRow]:
    """Listings with their latest evaluation, newest first (filters apply to that evaluation)."""
    ids = await latest_listing_ids(
        db,
        categories=categories,
        shown_only=shown_only,
        filtered_only=filtered_only,
        since=since,
        until=until,
        limit=limit,
    )
    return await rows_for(db, ids)


async def category_counts(db: Database, *, since: datetime | None = None) -> dict[Category, int]:
    """How many listings currently sit in each category (latest evaluation per listing)."""
    params: list[object] = []
    where = " WHERE e.category IS NOT NULL"
    if since is not None:
        where += " AND e.created_at >= ?"
        params.append(to_db(since))
    rows = await db.fetchall(
        f"SELECT e.category AS category, COUNT(*) AS n FROM listing l {_LATEST_EVAL_JOIN}{where} "
        "GROUP BY e.category",
        params,
    )
    return {Category(r["category"]): int(r["n"]) for r in rows}


def sort_call_rows(rows: Sequence[ListingRow]) -> list[ListingRow]:
    """ALINIR first, then ARA, then RİSKLİ AMA UCUZ; newest first inside a category."""
    dated = sorted(
        rows,
        key=lambda r: r.evaluation.created_at if r.evaluation is not None else datetime.min.replace(
            tzinfo=now().tzinfo
        ),
        reverse=True,
    )
    return sorted(dated, key=lambda r: CATEGORY_ORDER.get(r.category, 9) if r.category else 9)


async def call_list_rows(
    db: Database,
    *,
    include_eliminated: bool = False,
    days: int = 14,
    limit: int = 50,
    at: datetime | None = None,
) -> list[ListingRow]:
    """'Aranacaklar': the ⭐/✅ and 📞 groups (ALINIR/ARA/RİSKLİ AMA UCUZ, the user's own 'Alınır' /
    'Ara' marks; never ⏳ İnceleniyor or a hidden listing, U15/U16) evaluated in the last ``days`` days."""
    since = (at or now()) - timedelta(days=days)
    flt = ListFilter(groups=vv.CALL_GROUPS, sort="son", evaluated_since=since)
    rows = (await listing_page(db, flt, limit=max(limit * 3, 100), at=at, with_counts=False)).rows
    if not include_eliminated:
        rows = [r for r in rows if r.call_status is not CallStatus.ELENDI]
    return sort_call_rows(rows)[:limit]


async def tracked_rows(db: Database, *, limit: int = 100) -> list[ListingRow]:
    """'Takip' listings (newest first), with their latest evaluation (may be None)."""
    ids = await repo.list_tracked_ids(db)
    return await rows_for(db, ids[:limit])


async def filter_counts(db: Database, *, since: datetime, until: datetime | None = None) -> dict[FilterStep, int]:
    """Distinct listings rejected per filter step (F1-F4) in the window."""
    params: list[object] = [to_db(since)]
    extra = ""
    if until is not None:
        extra = " AND created_at < ?"
        params.append(to_db(until))
    rows = await db.fetchall(
        "SELECT filter_failed AS step, COUNT(DISTINCT listing_id) AS n FROM evaluation "
        f"WHERE filter_failed IS NOT NULL AND created_at >= ?{extra} GROUP BY filter_failed",
        params,
    )
    return {FilterStep(r["step"]): int(r["n"]) for r in rows}


async def price_changes(db: Database, listing_ids: Sequence[int], *, since: datetime) -> list[PriceChange]:
    """Latest cash-price change of each listing if it happened at/after ``since``."""
    changes: list[PriceChange] = []
    for lid in listing_ids:
        priced = [o for o in await repo.get_observations(db, lid) if o.price_cash is not None]
        if len(priced) < 2:
            continue
        latest, previous = priced[-1], priced[-2]
        if latest.observed_at >= since and latest.price_cash != previous.price_cash:
            changes.append(
                PriceChange(
                    listing_id=lid,
                    old_price=int(previous.price_cash or 0),
                    new_price=int(latest.price_cash or 0),
                    changed_at=latest.observed_at,
                )
            )
    return changes


async def market_summary(
    db: Database, *, days: int = 30, at: datetime | None = None, limit: int = 15
) -> list[MarketRow]:
    """Per family (or make+model): listing count and median/min/max latest cash price."""
    since = (at or now()) - timedelta(days=days)
    rows = await db.fetchall(
        "SELECT l.family_key AS family_key, l.make AS make, l.model AS model, o.price_cash AS price "
        "FROM listing l JOIN observation o ON o.id = (SELECT o2.id FROM observation o2 "
        "WHERE o2.listing_id = l.id AND o2.price_cash IS NOT NULL ORDER BY o2.observed_at DESC, o2.id DESC "
        "LIMIT 1) WHERE l.last_seen >= ?",
        (to_db(since),),
    )
    groups: dict[str, list[int]] = {}
    for r in rows:
        label = r["family_key"] or " ".join(p for p in (r["make"], r["model"]) if p) or "diğer"
        groups.setdefault(label, []).append(int(r["price"]))
    summary = [
        MarketRow(label=k, n=len(v), median_price=int(median(v)), low=min(v), high=max(v)) for k, v in groups.items()
    ]
    summary.sort(key=lambda m: (-m.n, m.label))
    return summary[:limit]


async def listing_for_message(db: Database, message_id: int, *, chat_id: str | None = None) -> int | None:
    """Listing whose notification contains Telegram ``message_id`` (replies become notes)."""
    params: list[object] = [int(message_id)]
    chat_clause = ""
    if chat_id is not None:
        chat_clause = " AND (o.chat_id = ? OR o.chat_id IS NULL)"
        params.append(str(chat_id))
    value = await db.fetchval(
        "SELECT o.listing_id FROM outbox o, json_each(o.message_ids_json) j "
        f"WHERE o.listing_id IS NOT NULL AND o.message_ids_json IS NOT NULL AND j.value = ?{chat_clause} "
        "ORDER BY o.id DESC LIMIT 1",
        params,
    )
    return int(value) if value is not None else None


async def last_message_id(db: Database, listing_id: int, *, chat_id: str | None = None) -> int | None:
    """First Telegram message id of the latest delivered verdict card of a listing (a deep result
    or a follow-up replies to it; '📋 Detay' answers recorded in the outbox do not count)."""
    params: list[object] = [int(listing_id)]
    chat_clause = ""
    if chat_id is not None:
        chat_clause = " AND (chat_id = ? OR chat_id IS NULL)"
        params.append(str(chat_id))
    raw = await db.fetchval(
        "SELECT message_ids_json FROM outbox WHERE listing_id = ? AND state = 'sent' AND kind = 'verdict' "
        f"AND message_ids_json IS NOT NULL AND message_ids_json != '[]'{chat_clause} "
        "ORDER BY sent_at DESC, id DESC LIMIT 1",
        params,
    )
    ids = loads(raw) if raw else None
    return int(ids[0]) if ids else None


@dataclass(frozen=True)
class CardRecord:
    """The newest verdict card of a listing that is queued or was sent (U14 repeat rule, upgrade rule)."""

    id: int
    category: str | None
    price_cash: int | None
    state: str
    firsat: bool = False  # a ⭐ FIRSAT card (payload 'firsat' or the ':firsat' dedupe key suffix)


_VERDICT_KEY_PRICE_RE = re.compile(r"^verdict:\d+:([A-Z_]+):(\d+|na):")


async def last_verdict_card(db: Database, listing_id: int) -> CardRecord | None:
    """The newest verdict card of a listing that is pending or was sent (failed or expired items
    never reached the user), with the cash price it showed: payload ``price_cash``, else the price
    in its dedupe key (items queued before 2026-11-30)."""
    row = await db.fetchone(
        "SELECT id, dedupe_key, payload_json, state FROM outbox WHERE listing_id = ? AND kind = 'verdict' "
        "AND state IN ('pending', 'sent') ORDER BY id DESC LIMIT 1",
        (int(listing_id),),
    )
    if row is None:
        return None
    try:
        payload = loads(row["payload_json"]) if row["payload_json"] else {}
    except ValueError:
        payload = {}
    payload = payload if isinstance(payload, Mapping) else {}
    match = _VERDICT_KEY_PRICE_RE.match(str(row["dedupe_key"] or ""))
    price = payload.get("price_cash")
    if not isinstance(price, int) or isinstance(price, bool):
        price = int(match.group(2)) if match and match.group(2) != "na" else None
    category = payload.get("category") or (match.group(1) if match else None)
    firsat = payload.get("firsat") is True or str(row["dedupe_key"] or "").endswith(":firsat")
    return CardRecord(id=int(row["id"]), category=str(category) if category else None, price_cash=price,
                      state=str(row["state"]), firsat=firsat)


# =========================================================================== card data (U13)

CARD_PHOTO_KINDS: tuple[str, ...] = ("photo", "photo_thumb")
SCREENSHOT_KINDS: tuple[str, ...] = ("gorsel",)
# What Telegram's sendPhoto takes; anything else (heic, gif, bmp) never becomes the card photo.
CARD_PHOTO_SUFFIXES = frozenset({".jpg", ".jpeg", ".png", ".webp"})
MAX_CARD_PHOTO_REFS = 4
_PHOTO_NUMBER_RE = re.compile(r"(\d+)(?:_k)?\.[A-Za-z0-9]+$")


async def fact_sheet(db: Database, listing_id: int) -> FactSheet:
    """The merged facts of a listing, as the pipeline evaluates them (``ai.facts.merge_facts``)."""
    return merge_facts(await repo.get_facts(db, int(listing_id)))


async def fact_sheets(db: Database, listing_ids: Sequence[int]) -> dict[int, FactSheet]:
    """:func:`fact_sheet` per listing (one query each; bot lists hold at most a few dozen rows)."""
    return {lid: await fact_sheet(db, lid) for lid in dict.fromkeys(int(i) for i in listing_ids)}


def _photo_number(path: str) -> int:
    """'foto/12/01.jpg' -> 1, 'foto-03.jpg' -> 3, '02_k.jpg' -> 2; 999 without a number."""
    match = _PHOTO_NUMBER_RE.search(PurePosixPath(str(path).replace("\\", "/")).name)
    return int(match.group(1)) if match else 999


async def card_photo_refs(db: Database, listing_id: int, *, screenshots: bool = False) -> list[str]:
    """Stored attachment paths for the card photo, best first: the car's photos (``photo``: the
    corporate main photo, extension ``foto-NN``, a Gözcü row thumbnail; lowest number first), then
    thumbnails, then (``screenshots``: listings the user sent) the first screenshots. The bot
    resolves them against the data folder and takes the first file that exists."""
    kinds = CARD_PHOTO_KINDS + (SCREENSHOT_KINDS if screenshots else ())
    rows = await db.fetchall(
        f"SELECT id, kind, path FROM attachment WHERE listing_id = ? AND kind IN ({_marks(kinds)}) ORDER BY id",
        [int(listing_id), *kinds],
    )
    usable = [r for r in rows if PurePosixPath(str(r["path"]).replace("\\", "/")).suffix.lower() in CARD_PHOTO_SUFFIXES]

    def rank(row: Mapping[str, Any]) -> tuple[int, int, int]:
        numbered = row["kind"] in CARD_PHOTO_KINDS
        return kinds.index(row["kind"]), _photo_number(str(row["path"])) if numbered else 0, int(row["id"])

    return [str(r["path"]) for r in sorted(usable, key=rank)][:MAX_CARD_PHOTO_REFS]


# =========================================================================== Gözcü (U12)

# Observation channels of rows that came from result-page captures (the Gözcü's list captures;
# a 'gozcu' channel is accepted too should INTEGRATION introduce one).
GOZCU_ROW_CHANNELS: tuple[str, ...] = ("user_screen", "gozcu")
GOZCU_INCIDENT_STATES = (TabState.VERIFICATION, TabState.ERROR)
# Outbox dedupe keys of Gözcü incident alerts: kelepir.app.gozcu ('gozcu:olay:<site>:…' for a tab that
# stopped, 'gozcu:sessiz:…' for a silence) and templates.gozcu_alert_key ('challenge' / 'silent' /
# 'error'). Reminders ('gozcu:hatirlatma:') and recovery notes are not counted.
GOZCU_INCIDENT_KEY_PREFIXES: tuple[str, ...] = (
    "gozcu:olay:", "gozcu:sessiz:", "gozcu:challenge:", "gozcu:silent:", "gozcu:error:",
)


def _gozcu_time(value: Any) -> datetime | None:
    try:
        return from_db(value) if isinstance(value, str) and value else None
    except ValueError:
        return None


def _short_moment(value: datetime, at: datetime) -> str:
    local = to_tr(value)
    return f"{local:%H:%M}" if local.date() == to_tr(at).date() else f"{local:%d.%m %H:%M}"


@dataclass(frozen=True)
class GozcuSite:
    """One watched site on Durum (a :class:`kelepir.ingest.gozcu.GozcuSiteView` plus the new rows)."""

    view: GozcuSiteView
    new_24h: int = 0

    @property
    def label(self) -> str:
        return gozcu_site_label(self.view.site)

    @property
    def state_tr(self) -> str:
        return self.view.state_tr

    @property
    def needs_user(self) -> bool:
        """A verification wall or an error: the user solves it by hand in the VM."""
        return self.view.state in GOZCU_INCIDENT_STATES

    @property
    def status(self) -> str:
        """Durum badge class: ok / error (needs the user) / off."""
        if self.view.state is TabState.WATCHING:
            return "ok"
        return "error" if self.needs_user else "off"

    @property
    def last_seen_at(self) -> datetime | None:
        """Newest news of the site: its last capture, else its last scan / status update."""
        stamps = [t for t in (self.view.last_capture_at, self.view.last_scan_at, self.view.updated_at) if t]
        return max(stamps) if stamps else None

    @property
    def detail(self) -> str | None:
        return self.view.detail or self.view.state_text


@dataclass
class GozcuStatus:
    """Gözcü state for Durum, /durum and the 21:30 summary: the app_state snapshot of
    :func:`kelepir.ingest.gozcu.load_state`, the new rows per site (last 24 h) and today's alerts."""

    view: GozcuView
    sites: list[GozcuSite] = field(default_factory=list)
    incidents_today: int = 0

    @property
    def has_data(self) -> bool:
        """Anything heard from the Gözcü yet (else Durum shows 'henüz veri yok')."""
        return self.view.last_activity_at is not None or self.new_24h > 0

    @property
    def heartbeat_at(self) -> datetime | None:
        """The last status file or capture (app clock)."""
        return self.view.last_activity_at

    @property
    def watching(self) -> list[GozcuSite]:
        return [s for s in self.sites if s.view.state is TabState.WATCHING]

    @property
    def waiting(self) -> list[GozcuSite]:
        return [s for s in self.sites if s.needs_user]

    @property
    def new_24h(self) -> int:
        return sum(s.new_24h for s in self.sites)

    def one_line(self, *, at: datetime | None = None) -> str:
        """'👁 Gözcü: 6 site izleniyor · son veri 21:12 · son 24 saatte 14 yeni ilan · bugün 1 olay'
        (+ '· ⚠️ doğrulama/hata: arabam', '· ⚠️ sessiz')."""
        if not self.view.enabled:
            return "👁 Gözcü: ayarlarda kapalı"
        if not self.has_data:
            return "👁 Gözcü: henüz veri yok"
        at = at or now()
        heard = self.heartbeat_at
        parts = [f"{len(self.watching)} site izleniyor",
                 f"son veri {_short_moment(heard, at)}" if heard is not None else "henüz durum bilgisi yok",
                 f"son 24 saatte {self.new_24h} yeni ilan",
                 f"bugün {self.incidents_today} olay"]
        text = "👁 Gözcü: " + " · ".join(parts)
        if self.waiting:
            text += " · ⚠️ " + ", ".join(f"{s.label} {s.state_tr.lower()}" for s in self.waiting)
        if self.view.silence_alerted_at is not None:
            text += " · ⚠️ sessiz"
        return text


async def _gozcu_new_rows(db: Database, sites: Sequence[str], *, since: datetime) -> dict[str, int]:
    """New listings per watched site since ``since`` that came from result-page captures
    (:data:`GOZCU_ROW_CHANNELS`) or carry ``extra.gozcu``; listings the user sent are not counted."""
    sites = list(dict.fromkeys(sites))
    if not sites:
        return {}
    rows = await db.fetchall(
        "SELECT l.source AS site, COUNT(*) AS n FROM listing l "
        f"WHERE l.first_seen >= ? AND l.source IN ({_marks(sites)}) "
        "AND COALESCE(json_extract(l.extra_json, '$.user_sent'), 0) = 0 "
        "AND (COALESCE(json_extract(l.extra_json, '$.gozcu'), 0) != 0 OR EXISTS (SELECT 1 FROM observation o "
        f"WHERE o.listing_id = l.id AND o.channel IN ({_marks(GOZCU_ROW_CHANNELS)}))) GROUP BY l.source",
        [to_db(since), *sites, *GOZCU_ROW_CHANNELS],
    )
    return {str(r["site"]): int(r["n"]) for r in rows}


def _incidents_today(alerts: Any, day: datetime) -> int:
    """Open incidents in ``gozcu.alerts`` that began or were alerted today, plus a silence alerted
    today (resolved incidents leave that state, see :func:`_incident_alerts_since`)."""
    data = alerts if isinstance(alerts, Mapping) else {}
    sites = data.get("sites") if isinstance(data.get("sites"), Mapping) else {}
    count = 0
    for entry in sites.values():
        if not isinstance(entry, Mapping):
            continue
        stamps = [_gozcu_time(entry.get("since")), _gozcu_time(entry.get("alerted_at"))]
        count += any(t is not None and t >= day for t in stamps)
    silence = data.get("silence")
    if isinstance(silence, Mapping):
        alerted = _gozcu_time(silence.get("alerted_at"))
        count += alerted is not None and alerted >= day
    return count


async def _incident_alerts_since(db: Database, since: datetime) -> int:
    """Gözcü incident alerts queued since ``since`` (outbox keys of :data:`GOZCU_INCIDENT_KEY_PREFIXES`;
    reminders and recovery notes are not incidents)."""
    clause = " OR ".join("substr(dedupe_key, 1, ?) = ?" for _ in GOZCU_INCIDENT_KEY_PREFIXES)
    params: list[object] = [to_db(since)]
    for prefix in GOZCU_INCIDENT_KEY_PREFIXES:
        params.extend([len(prefix), prefix])
    return int(await db.fetchval(f"SELECT COUNT(*) FROM outbox WHERE created_at >= ? AND ({clause})", params, 0) or 0)


async def gozcu_status(db: Database, settings: Settings, *, at: datetime | None = None) -> GozcuStatus:
    """Read the Gözcü state for display: the app_state keys INTEGRATION writes (``gozcu.sites``,
    ``gozcu.heartbeat``, ``gozcu.last_capture``, ``gozcu.alerts``; :mod:`kelepir.ingest.gozcu`),
    the new listings of the last 24 hours per site and today's incidents (the incident alerts
    queued today, or the open incidents that began today when that is more)."""
    at = to_tr(at or now())
    view = await load_gozcu_state(db, settings, at=at)
    counts = await _gozcu_new_rows(db, [v.site for v in view.sites], since=at - timedelta(hours=24))
    sites = [GozcuSite(view=v, new_24h=counts.get(v.site, 0)) for v in view.sites]
    day = start_of_day(at)
    open_today = _incidents_today(await repo.get_state(db, GOZCU_STATE_ALERTS), day)
    today = max(open_today, await _incident_alerts_since(db, day))  # an open, alerted incident is in both
    return GozcuStatus(view=view, sites=sites, incidents_today=today)


# =========================================================================== panel lists

CORPORATE_ORIGINS: tuple[str, ...] = ("renew", "toyota", "otokoc", "ford2el", "otoshops", "intercity", "nissan_nic")
# Origins that are not a listing.source: the channel of any observation of the listing decides.
CHANNEL_ORIGINS: dict[str, tuple[str, ...]] = {
    "kullanici": ("panel", "telegram", "cli"),
    "eklenti": ("watch_folder", "extension"),
    "eposta": ("imap",),
}
ORIGIN_LABELS_TR: dict[str, str] = {
    "renew": "Renew",
    "toyota": "Toyota 2. El",
    "otokoc": "Otokoç",
    "ford2el": "Ford 2.El",
    "otoshops": "Otoshops",
    "intercity": "Intercity",
    "nissan_nic": "Nissan 2. El",
    "kullanici": "Benim gönderdiklerim",
    "eklenti": "Eklenti / klasör",
    "eposta": "E-posta uyarıları",
}
VIEW_LABELS_TR: dict[str, str] = {"yeni": "Yeni", "stok": "Mevcut stok"}
# The owner's own tab (2026-12-04): every Corolla hybrid family (E210 sedan/HB/TS, older E170/E180).
COROLLA_HYBRID_SQL = "(lower(COALESCE(l.family_key, '')) LIKE 'corolla%hybrid%')"
GROUP_SORT = "grup"  # the default panel order: verdict groups (VERDICT_GROUPS), each under a heading
SORT_LABELS_TR: dict[str, str] = {
    GROUP_SORT: "Karara göre (gruplu)",
    "olur": "Olur ihtimali",
    "son": "Son karar",
    "karar": "Karar",
    "fiyat": "Fiyat",
    "km": "Km",
    "tarih": "İlan tarihi",
}
RECENT_DAYS = 15
PHOTO_KINDS: tuple[str, ...] = ("photo",)
MAX_PAGE_SIZE = 200


@dataclass(frozen=True)
class VerdictGroup:
    """One heading of the default panel list (sort :data:`GROUP_SORT`, decisions.md U21)."""

    key: str  # CSS class / anchor suffix and the key of ListingPage.group_counts (verdicts.GROUP_KEYS)
    title: str  # Turkish heading
    emoji: str
    categories: tuple[Category, ...]  # verdict categories of the group (⏳ İnceleniyor: row level, any)
    by_discount: bool  # inside the group: biggest discount against the fair value first, else newest first
    hint: str  # Turkish: what the group holds and how it is ordered (shown under the heading)

    @property
    def heading(self) -> str:
        return f"{self.emoji} {self.title}"


# Default panel order (U21): ⭐/✅ 'Alınabilir', 📞 'Aranacaklar' (ARA, RİSKLİ AMA UCUZ), ⏳ 'İnceleniyor'
# (known only from a result row, U16), ❌ 'Alınmaz'. Hidden verdicts (U15: hard-rule failures, 🚨) are
# not in any group: they are listed on 'Elenenler'. The user's own mark (Benim kararım) wins.
VERDICT_GROUPS: tuple[VerdictGroup, ...] = (
    VerdictGroup(key=vv.GROUP_ALINABILIR, title="Alınabilir", emoji="⭐/✅", categories=(Category.ALINIR,),
                 by_discount=True, hint="⭐ FIRSAT ve ✅ ALINIR: oluru iyi olan (🟢) önce; aynı olurda piyasa "
                                        "değerinin en altındaki."),
    VerdictGroup(key=vv.GROUP_ARANACAKLAR, title="Aranacaklar", emoji="📞",
                 categories=(Category.ARA, Category.RISKLI_UCUZ), by_discount=True,
                 hint="Ara, teklif ver: oluru iyi olan (🟢) önce; aynı olurda piyasa değerinin en altındaki "
                      "(değeri bilinmeyenler sonra). '🤖 AI değerlendiriyor' yazanların son kararını yapay zekâ "
                      "verecek."),
    VerdictGroup(key=vv.GROUP_INCELEME, title="İnceleme", emoji="🔍", categories=(), by_discount=False,
                 hint="Kafanın karıştığı ilanlar (değişen ön çamurluk, direkte/podyede lokal boya, eksik ya da "
                      "çelişkili kaput/tavan/çamurluk/direk bilgisi): tek tıkla ✅ Alınır / 📞 Ara / ❌ Alınmaz de. "
                      "Oluru iyi olan önce."),
    VerdictGroup(key=vv.GROUP_ALINMAZ, title="Alınmaz", emoji="❌", categories=(Category.ALINMAZ,),
                 by_discount=False, hint="Oluru iyi olan önce; aynı olurda en yeni karar. Kesin kurala takılanlar "
                                         "(kaput, tavan, direk, ağır hasar, LPG, şüpheli ilan …) burada değil: "
                                         "Elenenler."),
)
_GROUP_OF: dict[Category, VerdictGroup] = {c: g for g in VERDICT_GROUPS for c in g.categories}
_GROUP_BY_KEY: dict[str, VerdictGroup] = {g.key: g for g in VERDICT_GROUPS}


def verdict_group(category: Category | str | None) -> VerdictGroup | None:
    """The panel group of a verdict category (None without a category, for 🚨 (hidden, U15) or for an
    unknown value). A row-level verdict is ⏳ İnceleniyor whatever its category: :func:`group_of`."""
    if category is None:
        return None
    try:
        return _GROUP_OF.get(Category(category))
    except ValueError:
        return None


def group_by_key(key: str | None) -> VerdictGroup | None:
    return _GROUP_BY_KEY.get(key) if key else None


def group_of(listing: Listing | None, evaluation: Evaluation | None) -> VerdictGroup | None:
    """The panel group of a listing (U15/U21: hidden -> None; round 5: a row waiting for its page ->
    None, only counted in '⏳ Okunuyor'; U25: İnceleme; the user's mark wins)."""
    return group_by_key(vv.group_key(listing, evaluation))


def group_counts(counts: Mapping[Category, int], categories: Sequence[Category] = ()) -> dict[str, int]:
    """Listings per :class:`VerdictGroup` key from per-category ``counts`` (İnceleme is not told apart
    here: it counts 0); with ``categories`` only those categories count."""
    wanted = {Category(c) for c in categories}
    return {g.key: sum(int(counts.get(c, 0)) for c in g.categories if not wanted or c in wanted)
            for g in VERDICT_GROUPS}


def _sql_true(path: str, column: str = "e.scores_json") -> str:
    """SQL for a JSON flag written as true / 1 / 'evet' (the same values as verdicts._true)."""
    return f"lower(COALESCE(json_extract({column}, '{path}'), '')) IN ('1', 'true', 'evet', 'yes')"


# SQL mirror of kelepir.notify.verdicts (tests check that both agree).
HIDDEN_SQL = (f"(e.category = '{Category.DOLANDIRICILIK.value}' OR COALESCE(e.rule_row, 0) = 1 "
              f"OR {_sql_true('$.extra.hard_rule_reject')} OR {_sql_true('$.extra.hidden')})")
PENDING_SQL = (f"({_sql_true('$.extra.pending_detail')} OR ({_sql_true('$.row_level')} AND NOT "
               f"(COALESCE(e.rule_row, 0) = {vv.ROW_LEVEL_RULE_ROW} "
               "AND COALESCE(json_type(e.scores_json, '$.extra.pending_detail'), '') = 'false')))")
USER_MARK_SQL = f"json_extract(l.extra_json, '$.{vv.USER_VERDICT_KEY}')"
INCELEME_SQL = "(COALESCE(json_type(e.scores_json, '$.extra.inceleme'), '') = 'object')"
# U33 (verdicts.shown_all / verdicts.out_of_scope): flags the pipeline writes into listing.extra.
# U34: a focus listing (verdicts.focused) is shown like a show_all one
SHOW_ALL_SQL = (f"({_sql_true(f'$.{vv.SHOW_ALL_KEY}', 'l.extra_json')} "
                f"OR {_sql_true(f'$.{vv.FOCUS_KEY}', 'l.extra_json')})")
OUT_OF_SCOPE_SQL = _sql_true(f"$.{vv.OUT_OF_SCOPE_KEY}", "l.extra_json")
GROUP_SQL = (
    f"(CASE WHEN {OUT_OF_SCOPE_SQL} THEN NULL "
    f"WHEN {USER_MARK_SQL} = 'alinir' THEN '{vv.GROUP_ALINABILIR}' "
    f"WHEN {USER_MARK_SQL} = 'ara' THEN '{vv.GROUP_ARANACAKLAR}' "
    f"WHEN {USER_MARK_SQL} = 'alinmaz' THEN NULL "
    "WHEN e.category IS NULL THEN NULL "
    f"WHEN {HIDDEN_SQL} THEN (CASE WHEN {SHOW_ALL_SQL} THEN '{vv.GROUP_ALINMAZ}' END) "
    f"WHEN {PENDING_SQL} THEN NULL "
    f"WHEN {INCELEME_SQL} THEN '{vv.GROUP_INCELEME}' "
    f"WHEN e.category = '{Category.ALINIR.value}' THEN '{vv.GROUP_ALINABILIR}' "
    f"WHEN e.category IN ('{Category.ARA.value}', '{Category.RISKLI_UCUZ.value}') THEN '{vv.GROUP_ARANACAKLAR}' "
    f"ELSE '{vv.GROUP_ALINMAZ}' END)"
)


# U19 'olur ihtimali' (verdicts.olur_of / Olur.band): the rules write scores.extra['olur'] = {score,
# level, ...} (rules.olur, rules.verdict.EXTRA_OLUR) for every shown verdict; the AI's deep evaluation
# goes through the same rules.decision.evaluate, so it carries the rules' score too (the AI never sets
# it). SQL mirror of the shape the rules write: an object with 'score' (and 'level', which wins over the
# 70/40 thresholds) or a bare number; olur_of's legacy aliases ('olur_ihtimali', 'puan', 'seviye' ...)
# are not mirrored (nothing writes them). Tests check that both agree.
OLUR_LEVELS: tuple[str, ...] = ("yuksek", "orta", "dusuk")  # best first
OLUR_LABELS_TR: dict[str, str] = {"yuksek": "🟢 Oluru iyi", "orta": "🟡 Oluru orta", "dusuk": "🔴 Oluru kötü"}
_OLUR_PATH = "$.extra.olur"  # rules.verdict.EXTRA_OLUR, the first key verdicts.olur_of reads


def _json_int_sql(path: str) -> str:
    """The integer of a JSON number or an all-digit text at ``path`` (verdicts._int), else NULL."""
    value = f"json_extract(e.scores_json, '{path}')"
    return (f"(CASE json_type(e.scores_json, '{path}') WHEN 'integer' THEN {value} "
            f"WHEN 'real' THEN CAST(round({value}) AS INTEGER) "
            f"WHEN 'text' THEN (CASE WHEN {value} != '' AND {value} NOT GLOB '*[^0-9]*' "
            f"THEN CAST({value} AS INTEGER) END) END)")


def _olur_sql() -> tuple[str, str]:
    """(score 0-100 or NULL, band 'yuksek' | 'orta' | 'dusuk' or NULL) as SQL."""
    raw = (f"(CASE json_type(e.scores_json, '{_OLUR_PATH}') WHEN 'object' THEN {_json_int_sql(_OLUR_PATH + '.score')} "
           f"ELSE {_json_int_sql(_OLUR_PATH)} END)")
    score = f"(CASE WHEN {raw} IS NOT NULL THEN MAX(0, MIN(100, {raw})) END)"
    level_path = _OLUR_PATH + ".level"
    folded = f"json_extract(e.scores_json, '{level_path}')"
    for src, dst in (("Ü", "u"), ("ü", "u"), ("Ş", "s"), ("ş", "s"), (" ", "")):  # fold('Yüksek') == 'yuksek'
        folded = f"replace({folded}, '{src}', '{dst}')"
    level = (f"(CASE WHEN json_type(e.scores_json, '{_OLUR_PATH}') = 'object' "
             f"AND json_type(e.scores_json, '{level_path}') = 'text' THEN lower({folded}) END)")
    known = ", ".join(f"'{lv}'" for lv in OLUR_LEVELS)
    band = (f"(CASE WHEN {raw} IS NULL THEN NULL WHEN {level} IN ({known}) THEN {level} "  # clamping never moves a band
            f"WHEN {raw} >= {vv.OLUR_HIGH} THEN 'yuksek' WHEN {raw} >= {vv.OLUR_MID} THEN 'orta' "
            "ELSE 'dusuk' END)")
    return score, band


OLUR_SCORE_SQL, OLUR_SQL = _olur_sql()
# 🟢 first, then 🟡, then 🔴, an unknown olur last; the higher score first inside a band.
_OLUR_ORDER = (f"(CASE {OLUR_SQL} " + " ".join(f"WHEN '{lv}' THEN {i}" for i, lv in enumerate(OLUR_LEVELS))
               + f" ELSE {len(OLUR_LEVELS)} END), {OLUR_SCORE_SQL} IS NULL, {OLUR_SCORE_SQL} DESC")
# Gözcü sites removed by the user (U20: 'sil, aklında kalmasın'): never in the panel lists.
REMOVED_SOURCES: tuple[str, ...] = ("dod", "carvak")
# Gözcü sites retired by U22 (only sahibinden and arabam stay in the Gözcü; their hosts stay refused,
# so the CLAUDE.md hard rule still names them): their stored rows never show either.
RETIRED_SOURCES: tuple[str, ...] = ("borusannext", "spoticar")
# ... nor do listings of a make their source no longer watches (U33, ``out_of_scope``).
_REMOVED_SQL = ("l.source NOT IN (" + ", ".join(f"'{s}'" for s in (*REMOVED_SOURCES, *RETIRED_SOURCES)) + ")"
                f" AND NOT {OUT_OF_SCOPE_SQL}")

_BASELINE = "COALESCE(json_extract(l.extra_json, '$.baseline'), 0)"
# Corporate stock: a baseline listing or a quiet 'Mevcut stok' evaluation (pipeline
# scores.extra['current_stock'], also given to stock stored by older versions and evaluated later).
_STOCK = (f"({_BASELINE} = 1 OR COALESCE(json_extract(e.scores_json, '$.extra.current_stock'), 0) = 1)")
_GONE = ("(json_extract(l.extra_json, '$.removed_at') IS NOT NULL "
         "OR COALESCE(json_extract(l.extra_json, '$.sold'), 0) = 1)")
# Latest observed cash price (same rule as repo._latest_price: only rows that saw a price).
_PRICE = ("(SELECT o.price_cash FROM observation o WHERE o.listing_id = l.id "
          "AND (o.price_raw IS NOT NULL OR o.price_cash IS NOT NULL) ORDER BY o.observed_at DESC, o.id DESC LIMIT 1)")
_LISTED_ON = "COALESCE(l.listing_date, substr(l.first_seen, 1, 10))"
_CATEGORY_RANK = ("CASE e.category WHEN 'ALINIR' THEN 0 WHEN 'ARA' THEN 1 WHEN 'RISKLI_UCUZ' THEN 2 "
                  "WHEN 'DOLANDIRICILIK' THEN 3 ELSE 4 END")
_R = "json_extract(e.scores_json, '$.r')"


def _group_order_sql() -> str:
    """ORDER BY of :data:`GROUP_SORT`: the panel group (:data:`VERDICT_GROUPS` order, the user's mark
    deciding when set, U21); inside a ``by_discount`` group the biggest discount (most negative r)
    first and an unknown r after the known ones; newest verdict first otherwise and on ties. Inside
    every group the olur ihtimali comes before that: 🟢, 🟡, 🔴, unknown (higher score first)."""
    rank = " ".join(f"WHEN '{g.key}' THEN {i}" for i, g in enumerate(VERDICT_GROUPS))
    priced = ", ".join(f"'{g.key}'" for g in VERDICT_GROUPS if g.by_discount)
    discount = f"(CASE WHEN {GROUP_SQL} IN ({priced}) THEN {_R} END)" if priced else "NULL"
    return (f"CASE {GROUP_SQL} {rank} ELSE {len(VERDICT_GROUPS)} END, {_OLUR_ORDER}, "
            f"{discount} IS NULL, {discount}, e.created_at DESC, e.id DESC")


_ORDER_BY: dict[str, str] = {
    GROUP_SORT: _group_order_sql(),
    "olur": f"{_OLUR_ORDER}, e.created_at DESC, e.id DESC",
    "son": "e.created_at DESC, e.id DESC",
    "karar": f"{_CATEGORY_RANK}, {_OLUR_ORDER}, {_R} IS NULL, {_R}, e.created_at DESC, e.id DESC",
    "fiyat": "price IS NULL, price, e.created_at DESC, e.id DESC",
    "km": "l.km IS NULL, l.km, e.created_at DESC, e.id DESC",
    "tarih": f"{_LISTED_ON} DESC, l.first_seen DESC, l.id DESC",
}


@dataclass(frozen=True)
class ListFilter:
    """What a panel list (or a bot command) shows; empty values mean 'all'. The default order is
    :data:`GROUP_SORT` (verdict groups, see :data:`VERDICT_GROUPS`)."""

    categories: tuple[Category, ...] = ()
    view: str = ""  # '' | 'yeni' | 'stok'
    origin: str = ""  # '' | a CORPORATE_ORIGINS name | a CHANNEL_ORIGINS key
    days: int | None = None  # listing date (else first seen) within the last N days
    sort: str = GROUP_SORT
    # In a panel group (U15: hidden verdicts and F1-F4 rejects are not, unless the user marked them;
    # removed Gözcü sites never are).
    shown_only: bool = True
    evaluated_since: datetime | None = None  # latest evaluation at/after this moment
    groups: tuple[str, ...] = ()  # only these panel groups (verdicts.GROUP_KEYS)
    olur: str = ""  # '' | an OLUR_LEVELS band (U19 olur ihtimali 🟢 / 🟡 / 🔴)

    @classmethod
    def parse(
        cls,
        *,
        kategori: str | None = None,
        gorunum: str | None = None,
        kaynak: str | None = None,
        gun: int | str | None = None,
        sirala: str | None = None,
        grup: str | None = None,
        olur: str | None = None,
    ) -> ListFilter:
        """Build a filter from the panel's query parameters; unknown values are ignored."""
        categories: tuple[Category, ...] = ()
        if kategori:
            try:
                categories = (Category(kategori),)
            except ValueError:
                categories = ()
        view = gorunum if gorunum in VIEW_LABELS_TR else ""
        origin = kaynak if kaynak in ORIGIN_LABELS_TR else ""
        days: int | None = None
        try:
            if gun not in (None, ""):
                days = max(1, min(int(gun), 365))
        except (TypeError, ValueError):
            days = None
        sort = sirala if sirala in _ORDER_BY else GROUP_SORT
        groups = (grup,) if grup in vv.GROUP_KEYS else ()
        return cls(categories=categories, view=view, origin=origin, days=days, sort=sort, groups=groups,
                   olur=olur if olur in OLUR_LEVELS else "")

    @property
    def grouped(self) -> bool:
        """Shown under verdict group headings (sort :data:`GROUP_SORT`)."""
        return self.sort == GROUP_SORT

    def query(self, **changes: Any) -> dict[str, str]:
        """Query parameters of this filter (with ``changes``; None removes a key) for links."""
        values: dict[str, Any] = {
            "kategori": self.categories[0].value if self.categories else None,
            "grup": self.groups[0] if len(self.groups) == 1 else None,
            "gorunum": self.view or None,
            "kaynak": self.origin or None,
            "gun": self.days,
            "sirala": self.sort if self.sort != GROUP_SORT else None,
            "olur": self.olur or None,
        }
        values.update(changes)
        return {k: str(v) for k, v in values.items() if v not in (None, "")}


@dataclass
class ListingPage:
    rows: list[ListingRow] = field(default_factory=list)
    total: int = 0
    counts: dict[Category, int] = field(default_factory=dict)
    # Listings per VerdictGroup key on all pages (every filter applied: the headings); empty without counts.
    group_counts: dict[str, int] = field(default_factory=dict)
    # Listings per VerdictGroup key without the group and category filters (the group chips).
    chip_counts: dict[str, int] = field(default_factory=dict)
    # Listings per olur band (OLUR_LEVELS) with every filter but the olur one (the olur chips).
    olur_counts: dict[str, int] = field(default_factory=dict)


def _filter_sql(flt: ListFilter, *, at: datetime, with_category: bool = True,
                with_groups: bool = True, with_olur: bool = True) -> tuple[list[str], list[object]]:
    clauses: list[str] = []
    params: list[object] = []
    if flt.shown_only:
        clauses.append(f"{GROUP_SQL} IS NOT NULL")
        clauses.append(_REMOVED_SQL)
    if with_groups and flt.groups:
        clauses.append(f"{GROUP_SQL} IN ({_marks(flt.groups)})")
        params.extend(flt.groups)
    if with_olur and flt.olur:
        clauses.append(f"{OLUR_SQL} = ?")
        params.append(flt.olur)
    if with_category and flt.categories:
        clauses.append(f"e.category IN ({_marks(flt.categories)})")
        params.extend(Category(c).value for c in flt.categories)
    if flt.view == "stok":
        clauses.append(f"{_STOCK} AND NOT {_GONE}")
    elif flt.view == "yeni":
        clauses.append(f"NOT {_STOCK}")
    elif flt.view == "corolla":
        clauses.append(COROLLA_HYBRID_SQL)
    if flt.origin in CORPORATE_ORIGINS:
        clauses.append("l.source = ?")
        params.append(flt.origin)
    elif flt.origin in CHANNEL_ORIGINS:
        channels = CHANNEL_ORIGINS[flt.origin]
        clauses.append("EXISTS (SELECT 1 FROM observation oc WHERE oc.listing_id = l.id "
                       f"AND oc.channel IN ({_marks(channels)}))")
        params.extend(channels)
    if flt.days:
        # Listing date, else the day the app first saw it -- but not for the first crawl's stock:
        # there 'first seen' is the crawl day, not the day the car was put on sale (verifier).
        since = (to_tr(at).date() - timedelta(days=int(flt.days))).isoformat()
        clauses.append(f"(l.listing_date >= ? OR (l.listing_date IS NULL AND {_BASELINE} != 1 "
                       "AND substr(l.first_seen, 1, 10) >= ?))")
        params.extend([since, since])
    if flt.evaluated_since is not None:
        clauses.append("e.created_at >= ?")
        params.append(to_db(flt.evaluated_since))
    return clauses, params


def _where(clauses: Sequence[str]) -> str:
    return f" WHERE {' AND '.join(clauses)}" if clauses else ""


async def listing_page(
    db: Database,
    flt: ListFilter,
    *,
    limit: int = 60,
    offset: int = 0,
    at: datetime | None = None,
    with_counts: bool = True,
) -> ListingPage:
    """One page of a panel list: rows (latest evaluation each), the total and per-category counts
    (counts ignore the category and group filters, so every chip shows what clicking it would give),
    the listings per panel group with every filter applied (the group headings) and without the group
    and category filters (the group chips), and the listings per olur band with every filter but the
    olur one (the olur chips)."""
    at = at or now()
    limit = max(1, min(int(limit), MAX_PAGE_SIZE))
    offset = max(0, int(offset))
    clauses, params = _filter_sql(flt, at=at)
    base = f"FROM listing l {_LATEST_EVAL_JOIN}{_where(clauses)}"
    total = int(await db.fetchval(f"SELECT COUNT(*) {base}", params, 0) or 0)
    order = _ORDER_BY.get(flt.sort, _ORDER_BY[GROUP_SORT])
    rows = await db.fetchall(
        f"SELECT l.id AS listing_id, {_PRICE} AS price {base} ORDER BY {order} LIMIT ? OFFSET ?",
        [*params, limit, offset],
    )
    counts: dict[Category, int] = {}
    groups: dict[str, int] = {}
    chips: dict[str, int] = {}
    olur: dict[str, int] = {}
    if with_counts:
        count_clauses, count_params = _filter_sql(flt, at=at, with_category=False, with_groups=False)
        for row in await db.fetchall(
            f"SELECT e.category AS category, COUNT(*) AS n FROM listing l {_LATEST_EVAL_JOIN}"
            f"{_where([*count_clauses, 'e.category IS NOT NULL'])} GROUP BY e.category",
            count_params,
        ):
            counts[Category(row["category"])] = int(row["n"])
        groups = await _group_count_map(db, clauses, params)
        chips = await _group_count_map(db, count_clauses, count_params)
        olur_clauses, olur_params = _filter_sql(flt, at=at, with_olur=False)
        found = {str(r["o"]): int(r["n"]) for r in await db.fetchall(
            f"SELECT {OLUR_SQL} AS o, COUNT(*) AS n FROM listing l {_LATEST_EVAL_JOIN}"
            f"{_where([*olur_clauses, f'{OLUR_SQL} IS NOT NULL'])} GROUP BY o", olur_params)}
        olur = {level: found.get(level, 0) for level in OLUR_LEVELS}
    return ListingPage(rows=await rows_for(db, [int(r["listing_id"]) for r in rows]), total=total,
                       counts=counts, group_counts=groups, chip_counts=chips, olur_counts=olur)


async def _group_count_map(db: Database, clauses: Sequence[str], params: Sequence[object]) -> dict[str, int]:
    found = {str(r["g"]): int(r["n"]) for r in await db.fetchall(
        f"SELECT {GROUP_SQL} AS g, COUNT(*) AS n FROM listing l {_LATEST_EVAL_JOIN}"
        f"{_where([*clauses, f'{GROUP_SQL} IS NOT NULL'])} GROUP BY g", list(params))}
    return {g.key: found.get(g.key, 0) for g in VERDICT_GROUPS}


async def stock_rows(db: Database, *, limit: int = 10, at: datetime | None = None) -> list[ListingRow]:
    """Best candidates of the corporate stock (quiet baseline evaluations): the ⭐/✅ and 📞 groups
    (ALINIR, ARA, RİSKLİ AMA UCUZ; never ⏳ İnceleniyor or hidden), best verdict and cheapest first."""
    flt = ListFilter(groups=vv.CALL_GROUPS, view="stok", sort="karar")
    return (await listing_page(db, flt, limit=limit, at=at, with_counts=False)).rows


async def today_rows(db: Database, *, limit: int = 15, at: datetime | None = None) -> list[ListingRow]:
    """Today's new ⭐/✅ and 📞 verdicts (corporate stock excluded: see /stok; ⏳ İnceleniyor and hidden
    listings never: U15/U16)."""
    at = at or now()
    flt = ListFilter(groups=vv.CALL_GROUPS, view="yeni", sort="karar", evaluated_since=start_of_day(at))
    return (await listing_page(db, flt, limit=limit, at=at, with_counts=False)).rows


async def pending_count(db: Database, *, at: datetime | None = None) -> int:
    """Listings waiting for their detail page ('⏳ Okunuyor: N', U16 + round 5: counted, never listed;
    the user's own mark takes a listing out of the count, like hidden ones)."""
    del at
    return int(await db.fetchval(
        f"SELECT COUNT(*) FROM listing l {_LATEST_EVAL_JOIN} WHERE e.category IS NOT NULL AND NOT {HIDDEN_SQL} "
        f"AND {PENDING_SQL} AND {USER_MARK_SQL} IS NULL AND {_REMOVED_SQL}", (), 0) or 0)


# 'Elenenler' part 1: hidden verdicts (U15) the user did not take back, and every listing the user
# marked ❌ himself (U25 'Senin kararın'). U33: a show_all listing's hidden verdict is a visible ❌ instead.
_ELENEN_SQL = (f"(({HIDDEN_SQL} AND NOT {SHOW_ALL_SQL} AND {USER_MARK_SQL} IS NULL) OR {USER_MARK_SQL} = 'alinmaz')")


async def hidden_rows(db: Database, *, since: datetime, limit: int = 300) -> list[ListingRow]:
    """Shown verdicts hidden by U15 (hard-rule failures, 🚨, a P3/P4 model that is not very cheap) and
    listings the user marked ❌ (U25), whose latest evaluation is at/after ``since``, newest first;
    listings the user marked ✅ / 📞 are in the main lists instead."""
    rows = await db.fetchall(
        f"SELECT l.id AS listing_id FROM listing l {_LATEST_EVAL_JOIN} WHERE e.category IS NOT NULL "
        f"AND {_ELENEN_SQL} AND {_REMOVED_SQL} "
        f"AND (e.created_at >= ? OR json_extract(l.extra_json, '$.{vv.USER_VERDICT_AT_KEY}') >= ?) "
        "ORDER BY e.created_at DESC, e.id DESC LIMIT ?",
        [to_db(since), to_db(since), int(limit)],
    )
    return await rows_for(db, [int(r["listing_id"]) for r in rows])


async def hidden_count(db: Database, *, since: datetime, until: datetime | None = None) -> int:
    """How many hidden verdicts (U15, not taken back by the user) have their latest evaluation inside
    the window."""
    params: list[object] = [to_db(since)]
    extra = ""
    if until is not None:
        extra = " AND e.created_at < ?"
        params.append(to_db(until))
    return int(await db.fetchval(
        f"SELECT COUNT(*) FROM listing l {_LATEST_EVAL_JOIN} WHERE e.category IS NOT NULL AND {HIDDEN_SQL} "
        f"AND NOT {SHOW_ALL_SQL} AND {USER_MARK_SQL} IS NULL AND {_REMOVED_SQL} AND e.created_at >= ?{extra}",
        params, 0) or 0)


async def inceleme_rows(db: Database, *, limit: int = 200, at: datetime | None = None) -> list[ListingRow]:
    """'🔍 İnceleme' (U25): the cars the user decides with one click, newest verdict first."""
    flt = ListFilter(groups=(vv.GROUP_INCELEME,), sort="son")
    return (await listing_page(db, flt, limit=limit, at=at, with_counts=False)).rows


async def inceleme_count(db: Database, *, at: datetime | None = None) -> int:
    """How many cars wait in '🔍 İnceleme' (the nav count chip)."""
    flt = ListFilter(groups=(vv.GROUP_INCELEME,))
    clauses, params = _filter_sql(flt, at=at or now())
    return int(await db.fetchval(f"SELECT COUNT(*) FROM listing l {_LATEST_EVAL_JOIN}{_where(clauses)}",
                                 params, 0) or 0)


async def ai_reviews(db: Database, rows: Sequence[ListingRow]) -> dict[int, vv.AiReview]:
    """'🤖 AI incelemesi' of each row (U21): its newest ANALYZE job and newest deep evaluation."""
    ids = list(dict.fromkeys(r.listing_id for r in rows))
    if not ids:
        return {}
    jobs: dict[int, Mapping[str, Any]] = {}
    for row in await db.fetchall(
        f"SELECT id, listing_id, state, error, updated_at FROM job WHERE kind = 'analyze' "
        f"AND listing_id IN ({_marks(ids)}) ORDER BY id DESC", ids,
    ):
        jobs.setdefault(int(row["listing_id"]), row)
    deep = {int(r["listing_id"]): r["at"] for r in await db.fetchall(
        f"SELECT listing_id, MAX(created_at) AS at FROM evaluation WHERE stage = 'deep' "
        f"AND listing_id IN ({_marks(ids)}) GROUP BY listing_id", ids)}
    out: dict[int, vv.AiReview] = {}
    for row in rows:
        job = jobs.get(row.listing_id)
        out[row.listing_id] = vv.ai_review(
            row.listing, row.evaluation,
            job_state=str(job["state"]) if job is not None else None,
            job_error=str(job["error"]) if job is not None and job["error"] else None,
            job_at=_gozcu_time(job["updated_at"]) if job is not None else None,
            deep_at=_gozcu_time(deep.get(row.listing_id)),
        )
    return out


async def photo_attachments(db: Database, listing_ids: Sequence[int]) -> dict[int, list[dict[str, Any]]]:
    """Car-photo attachments (kind ``photo``) per listing, in their stored order."""
    ids = list(dict.fromkeys(int(i) for i in listing_ids))
    if not ids:
        return {}
    rows = await db.fetchall(
        f"SELECT id, listing_id, kind, path FROM attachment WHERE kind IN ({_marks(PHOTO_KINDS)}) "
        f"AND listing_id IN ({_marks(ids)}) ORDER BY listing_id, id",
        [*PHOTO_KINDS, *ids],
    )
    found: dict[int, list[dict[str, Any]]] = {}
    for row in rows:
        found.setdefault(int(row["listing_id"]), []).append(dict(row))
    return found


@dataclass(frozen=True)
class MarketPoint:
    """One stored listing on the price/km chart of a listing page."""

    listing_id: int
    price: int
    km: int
    model_year: int | None
    city: str | None
    label: str


async def market_points(
    db: Database,
    listing: Listing,
    *,
    years: int = 1,
    days: int = 90,
    limit: int = 150,
    min_price: int = 100_000,
    max_price: int = 20_000_000,
    exclude_prices: Sequence[int] = (),
    at: datetime | None = None,
) -> list[MarketPoint]:
    """Listings of the same family (else make + model) within ``years`` model years of ``listing``,
    seen in the last ``days`` days, with a cash price and km (the listing itself included)."""
    if listing.model_year is None:
        return []
    if listing.family_key:
        same = "l.family_key = ?"
        same_params: list[object] = [listing.family_key]
    elif listing.make and listing.model:
        same = "LOWER(l.make) = LOWER(?) AND LOWER(l.model) = LOWER(?)"
        same_params = [listing.make, listing.model]
    else:
        return []
    since = to_db((at or now()) - timedelta(days=days))
    rows = await db.fetchall(
        f"SELECT l.id AS id, l.km AS km, l.model_year AS model_year, l.city AS city, l.make AS make, "
        f"l.model AS model, l.engine_text AS engine_text, {_PRICE} AS price FROM listing l "
        f"WHERE {same} AND l.model_year BETWEEN ? AND ? AND l.km IS NOT NULL AND (l.last_seen >= ? OR l.id = ?) "
        "ORDER BY l.last_seen DESC, l.id DESC LIMIT ?",
        [*same_params, listing.model_year - years, listing.model_year + years, since, listing.id or 0, limit],
    )
    excluded = {int(p) for p in exclude_prices}
    points: list[MarketPoint] = []
    for row in rows:
        price = row["price"]
        if price is None or not (min_price <= int(price) <= max_price) or int(price) in excluded:
            continue
        label = " ".join(str(p) for p in (row["model"] or row["make"] or "Araç", row["engine_text"],
                                          row["model_year"]) if p not in (None, ""))
        points.append(MarketPoint(listing_id=int(row["id"]), price=int(price), km=int(row["km"]),
                                  model_year=row["model_year"], city=row["city"], label=label))
    return points
