"""Documents sent together with a Gözcü link request (panel 'Yeni analiz'). Owner: G (interface).

The user pastes a sahibinden/arabam link and, in the same form, adds an ekspertiz PDF, photos or
screenshots and/or a short text. The server never opens the link (decisions.md U29): the Gözcü
(the user's own Chrome) does. When the listing is already stored, the panel attaches the files to
it at once; otherwise they wait here - ``app_state`` key ``istek_belgeler:<request id>``, file
paths relative to the data folder - until the Gözcü's capture answering that request arrives. The
pipeline (``Pipeline._gozcu_detail``) then attaches them to the listing before the AI review, so
one evaluation sees the listing page and the documents together.

Pure table access; the uploaded files stay where the panel stored them (under ``data/raw``,
14-day retention: a capture arriving later finds no files and only the text is used).
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any

from kelepir.core.timeutil import from_db, now, to_db
from kelepir.db import repo
from kelepir.db.connection import Database
from kelepir.normalize.text import scrub_pii
from kelepir.notify.files import resolve_stored_path, stored_path

STATE_PREFIX = "istek_belgeler:"
MAX_TEXT_CHARS = 20_000
MAX_FILES = 60


@dataclass(frozen=True)
class PendingDocs:
    """Files (stored paths) and text waiting for the capture of request ``request_id``."""

    request_id: int
    files: tuple[str, ...] = ()
    text: str | None = None
    at: datetime | None = None

    def paths(self, data_dir: Path) -> list[Path]:
        """The files that still exist on this machine (the raw retention may have removed some)."""
        out: list[Path] = []
        for value in self.files:
            path = resolve_stored_path(value, data_dir)
            try:
                if path.is_file():
                    out.append(path)
            except OSError:
                continue
        return out

    @property
    def empty(self) -> bool:
        return not self.files and not (self.text and self.text.strip())


def state_key(request_id: int) -> str:
    return f"{STATE_PREFIX}{int(request_id)}"


def _from_value(request_id: int, value: Any) -> PendingDocs | None:
    if not isinstance(value, dict):
        return None
    files = tuple(str(f) for f in value.get("files") or [] if isinstance(f, str) and f.strip())
    text = value.get("text") if isinstance(value.get("text"), str) else None
    at_raw = value.get("at")
    try:
        at = from_db(at_raw) if isinstance(at_raw, str) and at_raw else None
    except ValueError:
        at = None
    return PendingDocs(request_id=int(request_id), files=files, text=text or None, at=at)


async def get(db: Database, request_id: int) -> PendingDocs | None:
    """The documents waiting for request ``request_id`` (None when there are none)."""
    docs = _from_value(request_id, await repo.get_state(db, state_key(request_id)))
    return docs if docs is not None and not docs.empty else None


async def store(
    db: Database,
    request_id: int,
    files: Sequence[Path],
    text: str | None,
    *,
    data_dir: Path,
    at: datetime | None = None,
) -> PendingDocs:
    """Remember ``files`` / ``text`` for the request (added to documents already waiting for it).
    The text is PII-scrubbed here (KVKK: nothing personal is stored, not even for a while)."""
    current = await get(db, request_id)
    stored = list(current.files) if current is not None else []
    for path in files:
        value = stored_path(path, data_dir)
        if value not in stored:
            stored.append(value)
    clean = scrub_pii(text.strip())[:MAX_TEXT_CHARS] if text and text.strip() else None
    texts = [t for t in ((current.text if current is not None else None), clean) if t]
    joined = "\n\n".join(dict.fromkeys(texts)) or None
    when = at or now()
    await repo.set_state(db, state_key(request_id),
                         {"files": stored[:MAX_FILES], "text": joined, "at": to_db(when)})
    return PendingDocs(request_id=int(request_id), files=tuple(stored[:MAX_FILES]), text=joined, at=when)


async def discard(db: Database, request_id: int) -> bool:
    """Forget the documents of a request (after they were attached to its listing)."""
    return await repo.delete_state(db, state_key(request_id))
