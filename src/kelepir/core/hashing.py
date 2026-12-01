"""Hash helpers for attachments, idempotency keys and stable IDs (pure functions)."""

from __future__ import annotations

import hashlib
from pathlib import Path

_CHUNK = 1 << 20


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def sha256_file(path: Path) -> str:
    """SHA-256 hex digest of a file, read in chunks."""
    digest = hashlib.sha256()
    with Path(path).open("rb") as fh:
        for chunk in iter(lambda: fh.read(_CHUNK), b""):
            digest.update(chunk)
    return digest.hexdigest()


def content_hash(*parts: str | bytes | Path | None) -> str:
    """Order-sensitive SHA-256 over several parts (files are hashed by content).

    ``None`` parts are skipped but still separate their neighbours, so ``("a", None, "b")``
    differs from ``("a", "b")``.
    """
    digest = hashlib.sha256()
    for part in parts:
        if part is None:
            chunk = b"\x00none"
        elif isinstance(part, Path):
            chunk = sha256_file(part).encode("ascii")
        elif isinstance(part, str):
            chunk = part.encode("utf-8")
        else:
            chunk = part
        digest.update(len(chunk).to_bytes(8, "big"))
        digest.update(chunk)
    return digest.hexdigest()


def short_hash(*parts: str | bytes | Path | None, length: int = 16) -> str:
    """Prefix of :func:`content_hash` (e.g. a stable ``source_listing_id`` for user material)."""
    return content_hash(*parts)[:length]
