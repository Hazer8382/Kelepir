"""'Değerlendirilemeyenler' (decisions.md U21): inputs the app received but could not evaluate. Owner: G.

Typical case: screenshots sent while Claude is unavailable (usage limit, login expired), so no
listing could be read from them; or a Gözcü detail page whose text gave no listing. The panel lists
them with the listing link and the pictures so the user can look himself, retry or dismiss them.

Stored in ``app_state`` (:data:`STATE_KEY`, a JSON list, newest first, at most :data:`MAX_ITEMS`,
:data:`KEEP_DAYS` days); picture paths are relative to the data folder (``notify.files.stored_path``)
and point at the intake copies under ``data/analiz`` / ``data/raw`` (their retention applies: a
missing file is shown as such). Nothing here sends anything.
"""

from __future__ import annotations

import asyncio
import weakref
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from kelepir.core.hashing import short_hash
from kelepir.core.timeutil import from_db, now, to_db
from kelepir.db import repo
from kelepir.db.connection import Database
from kelepir.notify.files import stored_path

STATE_KEY = "inputs.unevaluated"
MAX_ITEMS = 50
MAX_FILES = 8
KEEP_DAYS = 15
MAX_REASON_CHARS = 400
_IMAGE_SUFFIXES = frozenset({".jpg", ".jpeg", ".png", ".webp", ".gif", ".bmp"})

CHANNEL_LABELS_TR: dict[str, str] = {
    "panel": "panelden gönderdiğin",
    "cli": "komut satırı",
    "watch_folder": "eklenti / klasör",
    "telegram": "Telegram",
    "gozcu": "Gözcü",
    "extension": "eklenti",
    "user_screen": "ekran görüntüsü",
}


@dataclass(frozen=True)
class UnevaluatedInput:
    """One input that could not be evaluated."""

    id: str
    at: datetime
    channel: str
    reason: str
    link: str | None = None
    files: list[str] = field(default_factory=list)  # stored paths (relative to the data folder)
    title: str | None = None

    @property
    def channel_label(self) -> str:
        return CHANNEL_LABELS_TR.get(self.channel, self.channel)

    def to_json(self) -> dict[str, Any]:
        return {"id": self.id, "at": to_db(self.at), "channel": self.channel, "reason": self.reason,
                "link": self.link, "files": list(self.files), "title": self.title}

    @classmethod
    def from_json(cls, data: Mapping[str, Any]) -> UnevaluatedInput | None:
        try:
            at = from_db(data.get("at"))
        except (TypeError, ValueError):
            return None
        ident = data.get("id")
        if at is None or not isinstance(ident, str) or not ident:
            return None
        files = [str(f) for f in data.get("files") or [] if isinstance(f, str)][:MAX_FILES]
        link = data.get("link") if isinstance(data.get("link"), str) else None
        title = data.get("title") if isinstance(data.get("title"), str) else None
        return cls(id=ident, at=at, channel=str(data.get("channel") or ""), reason=str(data.get("reason") or ""),
                   link=link, files=files, title=title)


_LOCKS: weakref.WeakKeyDictionary[Database, asyncio.Lock] = weakref.WeakKeyDictionary()


def _lock(db: Database) -> asyncio.Lock:
    lock = _LOCKS.get(db)
    if lock is None:
        lock = _LOCKS[db] = asyncio.Lock()
    return lock


def _http(url: str | None) -> str | None:
    text = str(url or "").strip()
    return text if text.lower().startswith(("http://", "https://")) and len(text) <= 2000 else None


def _items(raw: Any, *, at: datetime) -> list[UnevaluatedInput]:
    cutoff = at - timedelta(days=KEEP_DAYS)
    out = []
    for entry in raw if isinstance(raw, list) else []:
        item = UnevaluatedInput.from_json(entry) if isinstance(entry, Mapping) else None
        if item is not None and item.at >= cutoff:
            out.append(item)
    return out[:MAX_ITEMS]


async def list_unevaluated(db: Database, *, at: datetime | None = None) -> list[UnevaluatedInput]:
    """The stored inputs, newest first (older than :data:`KEEP_DAYS` days left out)."""
    return _items(await repo.get_state(db, STATE_KEY), at=at or now())


async def record_unevaluated(
    db: Database,
    *,
    channel: str,
    reason: str,
    data_dir: Path,
    link: str | None = None,
    files: Iterable[Path] = (),
    title: str | None = None,
    at: datetime | None = None,
) -> str:
    """Remember one input that could not be evaluated; returns its id. The same link (or the same
    pictures) replaces an older entry instead of adding a second one."""
    at = at or now()
    pictures: list[str] = []
    for path in files:
        candidate = Path(path)
        if candidate.suffix.lower() in _IMAGE_SUFFIXES:
            stored = stored_path(candidate, data_dir)
            if stored not in pictures:
                pictures.append(stored)
        if len(pictures) >= MAX_FILES:
            break
    link = _http(link)
    ident = short_hash(link or "", *pictures, to_db(at) if not (link or pictures) else "", length=12)
    text = " ".join(str(reason or "").split())[:MAX_REASON_CHARS] or "Değerlendirilemedi."
    item = UnevaluatedInput(id=ident, at=at, channel=str(channel), reason=text, link=link, files=pictures,
                            title=" ".join(title.split())[:120] if title else None)
    async with _lock(db):
        current = _items(await repo.get_state(db, STATE_KEY), at=at)
        kept = [i for i in current if i.id != ident and not (link and i.link == link)]
        await repo.set_state(db, STATE_KEY, [i.to_json() for i in [item, *kept][:MAX_ITEMS]])
    return ident


async def get_unevaluated(db: Database, item_id: str) -> UnevaluatedInput | None:
    return next((i for i in await list_unevaluated(db) if i.id == item_id), None)


async def dismiss_unevaluated(db: Database, item_id: str) -> bool:
    """Remove one entry (the user's 'Kaldır' button or a successful retry)."""
    async with _lock(db):
        current = _items(await repo.get_state(db, STATE_KEY), at=now())
        kept = [i for i in current if i.id != item_id]
        if len(kept) == len(current):
            return False
        await repo.set_state(db, STATE_KEY, [i.to_json() for i in kept])
    return True


async def resolve_links(db: Database, links: Sequence[str]) -> int:
    """Drop the entries of links that were evaluated meanwhile (e.g. the user sent the listing again)."""
    wanted = {link for link in (_http(u) for u in links) if link}
    if not wanted:
        return 0
    async with _lock(db):
        current = _items(await repo.get_state(db, STATE_KEY), at=now())
        kept = [i for i in current if i.link not in wanted]
        if len(kept) == len(current):
            return 0
        await repo.set_state(db, STATE_KEY, [i.to_json() for i in kept])
    return len(current) - len(kept)
