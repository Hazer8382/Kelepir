"""User link requests to the Gözcü (decisions.md U29). Owner: G (interface).

The user pastes a sahibinden/arabam listing link into Telegram (or the panel). The server NEVER
requests those sites (CLAUDE.md hard rule): only the URL string is parsed (:func:`request_link`).
A row of ``gozcu_request`` is stored and every waiting token is written to
``<dosyalar>/gozcu/istekler.json`` (:func:`write_request_file`, atomic; ``<dosyalar>`` is the parent
of the watched ``gelen`` folder = ``/opt/kelepir/dosyalar`` on the VM). The Gözcü's sync script
pulls the file, the extension opens each token once and answers with a normal ``Gözcü detay: evet``
capture whose header says ``Kelepir isteği: <token>`` and with ``request_results`` in its next status
file. The pipeline side (matching, the verdict reply, follow-ups) lives in :mod:`kelepir.app.istek`.

Token = ``r<request id>-<rev>``; ``rev`` grows with every new visit (a follow-up every
``gozcu.request_followup_h`` hours while ``follow`` is on; an unanswered follow-up token is
re-issued after a few hours: :func:`reissue_stale_followups`). ``kind_state``: ``ilk`` (the user just
sent it: opened ASAP, also outside the active hours) or ``takip`` (a follow-up).

This module holds the table access, the request file and the Turkish texts (pure helpers).
"""

from __future__ import annotations

import json
import logging
import os
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from kelepir.core.enums import Category, ListingSource
from kelepir.core.models import Evaluation, FactSheet, Listing, Observation, dumps, loads
from kelepir.core.timeutil import from_db, now, to_db, to_tr
from kelepir.db import repo
from kelepir.db.connection import Database
from kelepir.ingest.links import LinkInfo, extract_links, parse_link
from kelepir.notify import verdicts as vv
from kelepir.notify.templates import (
    card_damage_lines,
    card_price_html,
    card_title,
    card_year_km_text,
    escape_html,
    filtered_text,
    format_tl,
)

log = logging.getLogger(__name__)

FILE_FORMAT = "kelepir-istek/1"
REQUEST_DIR = "gozcu"
REQUEST_FILE = "istekler.json"
SITES: dict[ListingSource, str] = {ListingSource.SAHIBINDEN: "sahibinden", ListingSource.ARABAM: "arabam"}
SITE_LABELS_TR = {"sahibinden": "sahibinden", "arabam": "arabam"}
KIND_FIRST = "ilk"
KIND_FOLLOWUP = "takip"
STATUS_LABELS_TR: dict[str, str] = {
    "sirada": "sırada",
    "acildi": "açıldı",
    "degerlendirildi": "değerlendirildi",
    "kaldirildi": "kaldırıldı",
    "acilamadi": "açılamadı",
}
ACK_TEXT = "👁 Gözcü'ye gönderildi, inceleyince buraya yazacağım."
NOT_OPENED_TEXT = ("⏳ Gözcü bu ilanı henüz açmadı (Gözcü bilgisayarı kapalı ya da meşgul olabilir); "
                   "açınca buraya yazacağım.")
GONE_TEXT = "🚫 İlan kaldırılmış/satılmış görünüyor; takibi bıraktım."
RESULT_TEXTS_TR: dict[str, str] = {
    "no_tab": "⚠️ Gözcü açamadı: {site} sekmesi izlenmiyor (Gözcü'de {site} sekmesini açık tut).",
    "failed": "⚠️ Gözcü açamadı: {site} sayfası açılmadı ya da doğrulama istedi; sonra yeniden denenecek.",
}
MAX_FILE_REQUESTS = 50
_TOKEN_RE = re.compile(r"^r(?P<id>\d{1,9})-(?P<rev>\d{1,6})$")
_COLUMNS = ("id, site, listing_no, url, source, chat_id, message_id, created_at, updated_at, rev, kind_state, "
            "waiting, status, last_sent_token, last_sent_at, last_result, last_result_at, next_followup_at, "
            "follow, listing_id, open_note_at, snapshot_json")


@dataclass
class GozcuRequest:
    """One row of ``gozcu_request``."""

    id: int
    site: str
    listing_no: str | None
    url: str
    source: str
    chat_id: str | None = None
    message_id: int | None = None
    created_at: datetime | None = None
    updated_at: datetime | None = None
    rev: int = 0
    kind_state: str = KIND_FIRST
    waiting: bool = True
    status: str = "sirada"
    last_sent_token: str | None = None
    last_sent_at: datetime | None = None
    last_result: str | None = None
    last_result_at: datetime | None = None
    next_followup_at: datetime | None = None
    follow: bool = True
    listing_id: int | None = None
    open_note_at: datetime | None = None
    snapshot: dict[str, Any] = field(default_factory=dict)

    @property
    def token(self) -> str:
        return make_token(self.id, self.rev)

    @property
    def status_tr(self) -> str:
        if not self.follow and self.status not in ("kaldirildi",):
            return f"{STATUS_LABELS_TR.get(self.status, self.status)} · takip bırakıldı"
        return STATUS_LABELS_TR.get(self.status, self.status)

    @property
    def site_label(self) -> str:
        return SITE_LABELS_TR.get(self.site, self.site)

    def file_entry(self) -> dict[str, Any]:
        return {"token": self.token, "site": self.site, "listing_id": self.listing_no, "url": self.url,
                "kind": self.kind_state}


def make_token(request_id: int, rev: int) -> str:
    return f"r{int(request_id)}-{int(rev)}"


def parse_token(token: str | None) -> tuple[int, int] | None:
    """``(request id, rev)`` of ``r12-3``; None for anything else."""
    match = _TOKEN_RE.match((token or "").strip())
    return (int(match.group("id")), int(match.group("rev"))) if match else None


def _dt(value: Any) -> datetime | None:
    try:
        return from_db(value) if isinstance(value, str) and value else None
    except ValueError:
        return None


def _from_row(row: Mapping[str, Any]) -> GozcuRequest:
    try:
        snapshot = loads(row.get("snapshot_json") or "{}")
    except ValueError:
        snapshot = {}
    return GozcuRequest(
        id=int(row["id"]), site=str(row["site"]), listing_no=row.get("listing_no"), url=str(row["url"]),
        source=str(row["source"]), chat_id=row.get("chat_id"),
        message_id=int(row["message_id"]) if row.get("message_id") is not None else None,
        created_at=_dt(row.get("created_at")), updated_at=_dt(row.get("updated_at")), rev=int(row["rev"]),
        kind_state=str(row["kind_state"]), waiting=bool(row["waiting"]), status=str(row["status"]),
        last_sent_token=row.get("last_sent_token"), last_sent_at=_dt(row.get("last_sent_at")),
        last_result=row.get("last_result"), last_result_at=_dt(row.get("last_result_at")),
        next_followup_at=_dt(row.get("next_followup_at")), follow=bool(row["follow"]),
        listing_id=int(row["listing_id"]) if row.get("listing_id") is not None else None,
        open_note_at=_dt(row.get("open_note_at")), snapshot=snapshot if isinstance(snapshot, dict) else {},
    )


# --------------------------------------------------------------------------- links (URL string only)


def request_link(url: str) -> LinkInfo | None:
    """A sahibinden/arabam listing link the Gözcü can open (parsed from the string, never fetched);
    None for every other link (corporate, other sites, the sahibinden photo CDN, search pages)."""
    info = parse_link(url)
    if info.kind != "marketplace" or info.source not in SITES:
        return None
    parts = urlsplit(info.url)
    host = (parts.hostname or "").lower().rstrip(".")
    if host == "shbd.io" or host.endswith(".shbd.io"):
        # sahibinden's share link (extension 1.4.1): never followed here; the Gözcü opens it and reads
        # the listing page it lands on (no listing id in the URL).
        if not parts.path.strip("/"):
            return None
        url = parts._replace(scheme="https", netloc=host).geturl()
        return info.model_copy(update={"url": url, "listing_id": None})
    if not any(host == d or host.endswith("." + d) for d in ("sahibinden.com", "arabam.com")):
        return None  # the extension opens only these two sites (the photo CDN shbdn.com is no listing)
    if parts.scheme.lower() != "https" or parts.username or parts.password or parts.port not in (None, 443):
        info = info.model_copy(update={"url": parts._replace(scheme="https", netloc=parts.hostname or host).geturl()})
    if info.listing_id is not None and not re.fullmatch(r"\d{5,15}", info.listing_id):
        info = info.model_copy(update={"listing_id": None})
    path = urlsplit(info.url).path.lower().strip("/")
    if info.listing_id is None and "ilan" not in path.split("/")[:1] and "listing" not in path.split("/")[:2] \
            and not (0 < len(path) <= 12):
        return None  # the home page or a search / category page: nothing to open as one listing
    return info


def request_links(text: str) -> list[LinkInfo]:
    """The Gözcü-openable links of a message (order kept, one per listing)."""
    out: list[LinkInfo] = []
    seen: set[tuple[str, str]] = set()
    for url in extract_links(text or ""):
        info = request_link(url)
        if info is None:
            continue
        key = (info.source.value, info.listing_id or info.url)
        if key not in seen:
            seen.add(key)
            out.append(info)
    return out


# --------------------------------------------------------------------------- table access


async def get_request(db: Database, request_id: int) -> GozcuRequest | None:
    row = await db.fetchone(f"SELECT {_COLUMNS} FROM gozcu_request WHERE id = ?", (int(request_id),))
    return _from_row(row) if row is not None else None


async def list_requests(db: Database, *, following_only: bool = False, limit: int = 100) -> list[GozcuRequest]:
    """Newest first; ``following_only``: still followed (or still waiting)."""
    where = "WHERE follow = 1 OR waiting = 1" if following_only else ""
    rows = await db.fetchall(f"SELECT {_COLUMNS} FROM gozcu_request {where} ORDER BY id DESC LIMIT ?", (int(limit),))
    return [_from_row(r) for r in rows]


async def requests_for_listing(db: Database, listing_id: int) -> list[GozcuRequest]:
    rows = await db.fetchall(f"SELECT {_COLUMNS} FROM gozcu_request WHERE listing_id = ? ORDER BY id DESC",
                             (int(listing_id),))
    return [_from_row(r) for r in rows]


async def waiting_requests(db: Database) -> list[GozcuRequest]:
    """Tokens the Gözcü should open (oldest first): ``ilk`` always, ``takip`` while followed."""
    rows = await db.fetchall(
        f"SELECT {_COLUMNS} FROM gozcu_request WHERE waiting = 1 AND (follow = 1 OR kind_state = 'ilk') "
        "ORDER BY id LIMIT ?", (MAX_FILE_REQUESTS,))
    return [_from_row(r) for r in rows]


async def update_request(db: Database, request_id: int, **values: Any) -> None:
    """Set columns of one request (datetimes stored with ``to_db``, booleans as 0/1, ``snapshot`` as JSON)."""
    if not values:
        return
    cols: list[str] = []
    params: list[Any] = []
    for key, value in values.items():
        if key == "snapshot":
            key, value = "snapshot_json", dumps(value or {})
        elif isinstance(value, bool):
            value = int(value)
        elif isinstance(value, datetime):
            value = to_db(value)
        cols.append(f"{key} = ?")
        params.append(value)
    cols.append("updated_at = ?")
    params.append(to_db(now()))
    params.append(int(request_id))
    await db.execute(f"UPDATE gozcu_request SET {', '.join(cols)} WHERE id = ?", params)


async def find_existing(db: Database, site: str, listing_no: str | None, url: str) -> GozcuRequest | None:
    if listing_no:
        row = await db.fetchone(f"SELECT {_COLUMNS} FROM gozcu_request WHERE site = ? AND listing_no = ? "
                                "ORDER BY id DESC LIMIT 1", (site, listing_no))
    else:
        row = await db.fetchone(f"SELECT {_COLUMNS} FROM gozcu_request WHERE site = ? AND listing_no IS NULL "
                                "AND url = ? ORDER BY id DESC LIMIT 1", (site, url))
    return _from_row(row) if row is not None else None


async def create_request(
    db: Database,
    info: LinkInfo,
    *,
    source: str,
    chat_id: str | None = None,
    message_id: int | None = None,
    at: datetime | None = None,
) -> tuple[GozcuRequest, bool]:
    """Store a request for a Gözcü-openable link (:func:`request_link`) or refresh the existing one
    of the same listing (a new ``ilk`` token, followed again, replies go to the new message).
    Returns ``(request, created)``."""
    site = SITES.get(info.source)
    if site is None or source not in ("telegram", "panel"):
        raise ValueError("not a Gözcü request link")
    at = to_tr(at or now())
    stamp = to_db(at)
    existing = await find_existing(db, site, info.listing_id, info.url)
    if existing is not None:
        rev = existing.rev + 1
        status = existing.status if existing.status in ("acildi", "degerlendirildi") else "sirada"
        await update_request(db, existing.id, rev=rev, kind_state=KIND_FIRST, waiting=True, follow=True,
                             status=status, url=info.url, source=source,
                             chat_id=chat_id if chat_id is not None else existing.chat_id,
                             message_id=message_id if message_id is not None else existing.message_id,
                             last_sent_token=make_token(existing.id, rev), last_sent_at=at, open_note_at=None)
        refreshed = await get_request(db, existing.id)
        assert refreshed is not None
        return refreshed, False

    def insert(conn: Any) -> int:
        cur = conn.execute(
            "INSERT INTO gozcu_request (site, listing_no, url, source, chat_id, message_id, created_at, updated_at, "
            "rev, kind_state, waiting, status, last_sent_at, follow) VALUES (?, ?, ?, ?, ?, ?, ?, ?, 0, 'ilk', 1, "
            "'sirada', ?, 1)",
            (site, info.listing_id, info.url, source, chat_id, message_id, stamp, stamp, stamp))
        request_id = int(cur.lastrowid)
        conn.execute("UPDATE gozcu_request SET last_sent_token = ? WHERE id = ?", (make_token(request_id, 0), request_id))
        return request_id

    request_id = await db.write(insert)
    created = await get_request(db, request_id)
    assert created is not None
    return created, True


async def stop_request(db: Database, request_id: int) -> GozcuRequest | None:
    """'Takibi bırak': no more follow-ups, the token leaves the request file. The listing stays."""
    request = await get_request(db, request_id)
    if request is None:
        return None
    await update_request(db, request_id, follow=False, waiting=False, next_followup_at=None)
    return await get_request(db, request_id)


async def bump_due_followups(db: Database, *, at: datetime | None = None) -> list[GozcuRequest]:
    """Followed requests whose next visit is due get a new ``takip`` token (rev + 1)."""
    at = to_tr(at or now())
    rows = await db.fetchall(
        f"SELECT {_COLUMNS} FROM gozcu_request WHERE follow = 1 AND waiting = 0 AND status != 'kaldirildi' "
        "AND next_followup_at IS NOT NULL AND next_followup_at <= ? ORDER BY id", (to_db(at),))
    bumped: list[GozcuRequest] = []
    for row in rows:
        request = _from_row(row)
        rev = request.rev + 1
        await update_request(db, request.id, rev=rev, kind_state=KIND_FOLLOWUP, waiting=True,
                             last_sent_token=make_token(request.id, rev), last_sent_at=at, next_followup_at=None)
        refreshed = await get_request(db, request.id)
        if refreshed is not None:
            bumped.append(refreshed)
    return bumped


async def reissue_stale_followups(db: Database, *, older_than: timedelta,
                                  at: datetime | None = None) -> list[GozcuRequest]:
    """``takip`` tokens the Gözcü has not answered for ``older_than`` get a new token (rev + 1).

    The extension takes each token once and keeps it in its per-site queue for at most 24 h; a
    token dropped there (or never read: the tab waited for a verification, the Gözcü PC was off)
    would leave the request waiting forever, and a waiting request gets no follow-up. A new token
    is queued again by the extension (it replaces the old entry of the same listing)."""
    at = to_tr(at or now())
    rows = await db.fetchall(
        f"SELECT {_COLUMNS} FROM gozcu_request WHERE follow = 1 AND waiting = 1 AND kind_state = 'takip' "
        "AND status != 'kaldirildi' AND last_sent_at IS NOT NULL AND last_sent_at <= ? ORDER BY id",
        (to_db(at - older_than),))
    out: list[GozcuRequest] = []
    for row in rows:
        request = _from_row(row)
        rev = request.rev + 1
        await update_request(db, request.id, rev=rev, last_sent_token=make_token(request.id, rev), last_sent_at=at)
        refreshed = await get_request(db, request.id)
        if refreshed is not None:
            out.append(refreshed)
    return out


async def due_open_notes(db: Database, *, minutes: int, at: datetime | None = None) -> list[GozcuRequest]:
    """``ilk`` tokens still unanswered after ``minutes`` that got no 'henüz açmadı' note yet."""
    at = to_tr(at or now())
    rows = await db.fetchall(
        f"SELECT {_COLUMNS} FROM gozcu_request WHERE waiting = 1 AND kind_state = 'ilk' AND open_note_at IS NULL "
        "AND last_sent_at IS NOT NULL AND last_sent_at <= ? ORDER BY id", (to_db(at - timedelta(minutes=minutes)),))
    return [_from_row(r) for r in rows]


# --------------------------------------------------------------------------- request file


def request_file_path(watch_dir: Path) -> Path:
    """``<dosyalar>/gozcu/istekler.json``: next to the watched ``gelen`` folder (in Docker
    ``/home/kelepir/Downloads/Kelepir`` = ``/opt/kelepir/dosyalar`` on the VM)."""
    return Path(watch_dir).parent / REQUEST_DIR / REQUEST_FILE


def request_file_data(requests: Sequence[GozcuRequest], *, at: datetime) -> dict[str, Any]:
    return {"format": FILE_FORMAT, "generated_at": to_tr(at).isoformat(timespec="seconds"),
            "requests": [r.file_entry() for r in requests]}


def _write_atomic(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    tmp.write_text(text, encoding="utf-8")
    os.replace(tmp, path)


async def write_request_file(db: Database, watch_dir: Path, *, at: datetime | None = None) -> Path:
    """Write every waiting token to the request file (tmp file + rename)."""
    import asyncio

    path = request_file_path(watch_dir)
    data = request_file_data(await waiting_requests(db), at=at or now())
    await asyncio.to_thread(_write_atomic, path, json.dumps(data, ensure_ascii=False, indent=1))
    return path


# --------------------------------------------------------------------------- snapshots and changes


def damage_key(facts: FactSheet | None) -> str:
    """The paint / replaced / tramer lines of the card: equal keys = the same damage data."""
    return " | ".join(card_damage_lines(facts))


def verdict_key(evaluation: Evaluation | None) -> str:
    """What the user sees as the verdict: hidden/filtered = ALINMAZ (+ reason), else the label."""
    if evaluation is None:
        return "yok"
    if evaluation.category is None or vv.is_hidden(evaluation):
        return "ALINMAZ"
    return vv.display_label(evaluation)


def snapshot_of(listing: Listing | None, evaluation: Evaluation | None, facts: FactSheet | None) -> dict[str, Any]:
    price = listing.price.cash if listing is not None and listing.price is not None else None
    return {"price": price, "verdict": verdict_key(evaluation), "damage": damage_key(facts),
            "removed": bool(listing is not None and listing.extra.get("removed_at"))}


@dataclass(frozen=True)
class Change:
    """What changed between two reads of a followed listing."""

    old_price: int | None = None
    new_price: int | None = None
    old_verdict: str | None = None
    new_verdict: str | None = None
    damage_changed: bool = False

    @property
    def price_changed(self) -> bool:
        return self.old_price is not None and self.new_price is not None and self.old_price != self.new_price

    @property
    def price_pct(self) -> float:
        if not self.price_changed or not self.old_price:
            return 0.0
        assert self.new_price is not None
        return (self.new_price - self.old_price) * 100.0 / self.old_price

    @property
    def verdict_changed(self) -> bool:
        return bool(self.old_verdict) and bool(self.new_verdict) and self.old_verdict != self.new_verdict

    @property
    def notify(self) -> bool:
        """The user hears about any price change and a verdict change; nothing else."""
        return self.price_changed or self.verdict_changed


def compare(old: Mapping[str, Any], new: Mapping[str, Any]) -> Change:
    def price(value: Any) -> int | None:
        return int(value) if isinstance(value, int) and not isinstance(value, bool) else None

    return Change(old_price=price(old.get("price")), new_price=price(new.get("price")),
                  old_verdict=old.get("verdict") if isinstance(old.get("verdict"), str) else None,
                  new_verdict=new.get("verdict") if isinstance(new.get("verdict"), str) else None,
                  damage_changed=bool(old.get("damage") is not None and new.get("damage") is not None
                                      and old.get("damage") != new.get("damage")))


def needs_ai_again(change: Change, *, price_pct: float) -> bool:
    """U29: on a follow-up the AI runs again only for a price move of at least ``price_pct`` % or
    changed damage/paint data (AI usage is limited)."""
    return change.damage_changed or (change.price_changed and abs(change.price_pct) >= price_pct - 1e-9)


def change_text(listing: Listing, change: Change) -> str | None:
    """HTML note for a followed listing ('📉 Fiyat düştü …', '🔁 Karar değişti …'), None when nothing
    the user hears about changed."""
    if not change.notify:
        return None
    lines = [f"⭐ <b>Takip</b>: {escape_html(card_title(listing))}"]
    if change.price_changed:
        assert change.old_price is not None and change.new_price is not None
        arrow = "📉 Fiyat düştü" if change.new_price < change.old_price else "📈 Fiyat arttı"
        pct = f"{change.price_pct:+.1f}".replace(".", ",")
        lines.append(f"{arrow}: {escape_html(format_tl(change.old_price))} → "
                     f"<b>{escape_html(format_tl(change.new_price))}</b> (%{pct})")
    if change.verdict_changed:
        lines.append(f"🔁 Karar değişti: {escape_html(change.old_verdict or '?')} → "
                     f"<b>{escape_html(change.new_verdict or '?')}</b>")
    return "\n".join(lines)


# --------------------------------------------------------------------------- the verdict reply


def hidden_reason_text(listing: Listing, evaluation: Evaluation) -> str | None:
    """Why the car is not in the normal lists (hard rule, scam, F1-F4), None when it is shown."""
    if evaluation.category is None:
        reasons = ", ".join(dict.fromkeys(r.message for r in evaluation.filter_result.reasons if r.message))
        return reasons or filtered_text(listing, evaluation)
    return vv.hidden_reason(evaluation)


def verdict_reply_html(listing: Listing, evaluation: Evaluation, facts: FactSheet | None, *, card: str | None,
                       ai_line: str | None = None, follow: bool = True) -> str:
    """The answer to the user's link (U29): the listing card (``card``, built by the caller from the
    shown verdict) - or, for a car a hard rule hides, ❌ ALINMAZ with the reason (the user asked about
    this car, so he gets its verdict; the normal lists still never show it)."""
    lines = ["👁 <b>Gözcü ilanı açıp inceledi</b>"]
    reason = hidden_reason_text(listing, evaluation)
    if reason is not None and (card is None or evaluation.category in (None, Category.ALINMAZ)):
        lines += ["❌ <b>ALINMAZ</b>", f"<b>{escape_html(card_title(listing))}</b>",
                  escape_html(card_year_km_text(listing)), card_price_html(listing.price),
                  *(escape_html(line) for line in card_damage_lines(facts))]
    elif card:
        lines.append(card)
    if reason is not None:
        lines.append(f"🚫 Neden: {escape_html(vv.clean_reason(reason))}")
        lines.append("Listelerde gösterilmez; yalnız ⭐ Takip'te durur.")
    if ai_line:
        lines.append(escape_html(ai_line))
    if follow:
        lines.append("⭐ Takipte: fiyat değişirse, ilan kalkarsa ya da karar değişirse haber veririm (/takip).")
    return "\n".join(lines)


REPLY_HEADER_HTML = "👁 <b>Gözcü ilanı açıp inceledi</b>"
FOLLOW_LINE_HTML = "⭐ Takipte: fiyat değişirse, ilan kalkarsa ya da karar değişirse haber veririm (/takip)."
# 2026-12-01: while the AI runs, the answer to the user's link waits for the AI's card (one message
# instead of a rules card + an AI card with the same facts); ``snapshot['card_pending']`` marks it.
CARD_PENDING_KEY = "card_pending"


def pending_card_of(request: GozcuRequest) -> dict[str, Any] | None:
    value = request.snapshot.get(CARD_PENDING_KEY) if isinstance(request.snapshot, dict) else None
    return value if isinstance(value, dict) else None


async def take_pending_card(db: Database, listing_id: int) -> GozcuRequest | None:
    """The request of this listing whose answer waits for the AI card; the mark is cleared (the
    caller sends the card as that answer)."""
    for request in await requests_for_listing(db, listing_id):
        if pending_card_of(request) is not None:
            snapshot = {k: v for k, v in request.snapshot.items() if k != CARD_PENDING_KEY}
            await update_request(db, request.id, snapshot=snapshot)
            return request
    return None


async def pending_card_requests(db: Database) -> list[GozcuRequest]:
    """Requests whose answer still waits for the AI card."""
    rows = await db.fetchall(f"SELECT {_COLUMNS} FROM gozcu_request WHERE snapshot_json LIKE ? ORDER BY id",
                             (f'%"{CARD_PENDING_KEY}"%',))
    return [r for r in (_from_row(row) for row in rows) if pending_card_of(r) is not None]


def result_text(request: GozcuRequest, result: str) -> str | None:
    """Turkish note for a request outcome the user hears about (gone / failed / no_tab)."""
    if result == "gone":
        return GONE_TEXT
    template = RESULT_TEXTS_TR.get(result)
    return template.format(site=request.site_label) if template else None


def price_history(observations: Sequence[Observation], *, limit: int = 6) -> list[tuple[datetime, int]]:
    """Cash price changes of a listing, oldest first (one entry per change)."""
    out: list[tuple[datetime, int]] = []
    for obs in observations:
        if obs.price_cash is None:
            continue
        if out and out[-1][1] == obs.price_cash:
            continue
        out.append((obs.observed_at, int(obs.price_cash)))
    return out[-limit:]


def takip_line(request: GozcuRequest, listing: Listing | None, evaluation: Evaluation | None) -> str:
    """One /takip line (HTML): 'No 12 · sahibinden 1234567890 · Toyota … · 990.000 TL · ✅ ALINIR · değerlendirildi'."""
    parts = [f"<b>No {request.id}</b>", escape_html(f"{request.site_label} {request.listing_no or ''}".strip())]
    if listing is not None:
        parts.append(escape_html(card_title(listing, max_len=40)))
        if listing.price is not None and listing.price.cash is not None:
            parts.append(escape_html(format_tl(listing.price.cash)))
    if evaluation is not None:
        parts.append(escape_html(verdict_key(evaluation)))
    parts.append(escape_html(request.status_tr))
    return " · ".join(parts)


async def listing_of(db: Database, request: GozcuRequest) -> tuple[Listing | None, Evaluation | None]:
    if request.listing_id is None:
        return None, None
    listing = await repo.get_listing(db, request.listing_id)
    evaluation = await repo.latest_evaluation(db, request.listing_id) if listing is not None else None
    return listing, evaluation
