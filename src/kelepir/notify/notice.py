"""Panel notices: important news about followed listings (2026-12-01). Owner: NOTIFY.

U33 (2026-12-02): also every new listing of a source whose listings are all shown (Intercity Toyota,
``KIND_NEW``) and its sale / price changes (:mod:`kelepir.notify.takip`).

A followed listing that was sold / removed, whose price or verdict changed, is told to the user in
Telegram (loud) AND on the web: a row of ``notice`` (migration ``003_notice.sql``) stays at the top
of every panel page (``base.html``) and in '⭐ Takip' until the user marks it read ("Tamam").

Texts are plain Turkish (the templates escape them). ``dedupe_key`` makes every event one notice.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from kelepir.core.timeutil import from_db, now, to_db
from kelepir.db.connection import Database

KIND_REMOVED = "kaldirildi"
KIND_PRICE = "fiyat"
KIND_VERDICT = "karar"
KIND_INFO = "bilgi"
KIND_NEW = "yeni"  # U33: a new listing of a source whose every listing is shown (Intercity Toyota)
KIND_ICONS: dict[str, str] = {KIND_REMOVED: "🚫", KIND_PRICE: "💰", KIND_VERDICT: "🔁", KIND_INFO: "ℹ️",
                              KIND_NEW: "🆕"}
MAX_SHOWN = 20  # unread notices listed on a page (the count says how many there are)


@dataclass(frozen=True)
class Notice:
    id: int
    created_at: datetime
    listing_id: int | None
    kind: str
    text: str
    read_at: datetime | None = None

    @property
    def icon(self) -> str:
        return KIND_ICONS.get(self.kind, "ℹ️")


def _from_row(row: Mapping[str, Any]) -> Notice:
    created = from_db(row["created_at"]) if row.get("created_at") else None
    read = from_db(row["read_at"]) if row.get("read_at") else None
    return Notice(id=int(row["id"]), created_at=created or now(),
                  listing_id=int(row["listing_id"]) if row.get("listing_id") is not None else None,
                  kind=str(row["kind"]), text=str(row["text"]), read_at=read)


async def add_notice(db: Database, *, kind: str, text: str, listing_id: int | None = None,
                     key: str | None = None, at: datetime | None = None) -> tuple[int, bool]:
    """Store a notice (``key``: once per event). Returns ``(id, created)``."""
    stamp = to_db(at or now())

    def insert(conn: Any) -> tuple[int, bool]:
        row = conn.execute(
            "INSERT INTO notice (created_at, listing_id, kind, text, dedupe_key) VALUES (?, ?, ?, ?, ?) "
            "ON CONFLICT(dedupe_key) DO NOTHING RETURNING id",
            (stamp, listing_id, kind, text.strip(), key)).fetchone()
        if row is not None:
            return int(row[0]), True
        existing = conn.execute("SELECT id FROM notice WHERE dedupe_key = ?", (key,)).fetchone()
        return (int(existing[0]) if existing is not None else 0), False

    return await db.write(insert)


async def unread_notices(db: Database, *, limit: int = MAX_SHOWN) -> list[Notice]:
    """Unread notices, newest first."""
    rows = await db.fetchall("SELECT * FROM notice WHERE read_at IS NULL ORDER BY id DESC LIMIT ?", (int(limit),))
    return [_from_row(r) for r in rows]


async def unread_count(db: Database) -> int:
    return int(await db.fetchval("SELECT COUNT(*) FROM notice WHERE read_at IS NULL") or 0)


async def recent_notices(db: Database, *, limit: int = 30) -> list[Notice]:
    """Newest notices, read or not ('⭐ Takip' → Bildirimler)."""
    rows = await db.fetchall("SELECT * FROM notice ORDER BY id DESC LIMIT ?", (int(limit),))
    return [_from_row(r) for r in rows]


async def mark_read(db: Database, notice_id: int | None = None, *, at: datetime | None = None) -> int:
    """Mark one notice (or, with ``None``, every unread one) read; returns how many changed."""
    stamp = to_db(at or now())
    if notice_id is None:
        res = await db.execute("UPDATE notice SET read_at = ? WHERE read_at IS NULL", (stamp,))
    else:
        res = await db.execute("UPDATE notice SET read_at = ? WHERE id = ? AND read_at IS NULL",
                               (stamp, int(notice_id)))
    return int(res.rowcount or 0)
