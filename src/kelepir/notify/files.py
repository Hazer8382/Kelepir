"""File-name helpers for user uploads and files sent back to the user. Owner: G (interface).

Also the attachment path helpers (robustness review 11): ``attachment.path`` may be stored
relative to the data folder (portable: ``analiz/12/x/kaynak/a.pdf``, written by
:func:`stored_path`) or absolute (older rows, possibly from another machine or OS).
:func:`resolve_stored_path` reads both; :func:`confine` keeps reads inside the app's folders.
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from datetime import date
from pathlib import Path, PurePath, PurePosixPath, PureWindowsPath

from kelepir.core.models import Listing

_TR_ASCII = str.maketrans("çğıöşüÇĞİÖŞÜâîûÂÎÛ", "cgiosuCGIOSUaiuAIU")
_UNSAFE = re.compile(r"[^A-Za-z0-9._-]+")

IMAGE_SUFFIXES = frozenset({".png", ".jpg", ".jpeg", ".webp", ".gif", ".bmp", ".heic"})
DOCUMENT_SUFFIXES = frozenset({".pdf"})
TEXT_SUFFIXES = frozenset({".txt", ".json", ".html", ".htm"})
UPLOAD_SUFFIXES = IMAGE_SUFFIXES | DOCUMENT_SUFFIXES | TEXT_SUFFIXES


def slugify(text: str, *, max_len: int = 60) -> str:
    """ASCII, filesystem-safe slug: 'Corolla 1.8 Hybrid' -> 'Corolla-1.8-Hybrid'."""
    ascii_text = text.translate(_TR_ASCII)
    slug = _UNSAFE.sub("-", ascii_text.replace(" ", "-")).strip("-.")
    slug = re.sub(r"-{2,}", "-", slug)
    return slug[:max_len].strip("-.") or "dosya"


def safe_filename(name: str | None, *, default: str = "dosya", max_len: int = 80) -> str:
    """Base name only (no directories), ASCII-safe, keeps the extension; never empty or hidden."""
    base = PurePath((name or "").replace("\\", "/")).name
    stem, dot, suffix = base.rpartition(".")
    if not dot:
        stem, suffix = base, ""
    clean_stem = slugify(stem, max_len=max_len) if stem else default
    clean_suffix = _UNSAFE.sub("", suffix.translate(_TR_ASCII)).lower()[:10]
    result = f"{clean_stem}.{clean_suffix}" if clean_suffix else clean_stem
    return result.lstrip(".") or default


def is_image(path: Path | str) -> bool:
    return Path(path).suffix.lower() in IMAGE_SUFFIXES


# Sub folders of the data dir that hold attachments (used to re-anchor foreign absolute paths,
# e.g. rows written on the PC and read on the server after the data move; 'foto' = car photos).
DATA_SUBDIRS: tuple[str, ...] = ("analiz", "raw", "tsb", "foto")


def _split_stored(text: str) -> tuple[tuple[str, ...], bool]:
    """(path parts, is_absolute) of a stored path string, Windows or POSIX style, on any OS."""
    windows = PureWindowsPath(text)
    if "\\" in text or windows.drive:
        return windows.parts, bool(windows.drive) or text.startswith("\\")
    posix = PurePosixPath(text)
    return posix.parts, posix.is_absolute()


def resolve_stored_path(raw: str | Path, data_dir: Path) -> Path:
    """A stored attachment path -> a path on this machine (it may not exist any more).

    Relative paths are joined to ``data_dir``. An absolute path that does not exist here (e.g.
    ``C:\\...\\data\\analiz\\12\\...`` read on the Linux server, or a moved data folder) is
    re-anchored at its data sub folder (``<data_dir>/analiz/12/...``) when that file exists.
    """
    text = str(raw).strip()
    parts, absolute = _split_stored(text)
    base = Path(data_dir)
    if not absolute:
        return base.joinpath(*parts) if parts else base
    native = Path(text)
    try:
        if native.is_absolute() and native.exists():
            return native
    except OSError:
        pass
    lowered = [p.lower() for p in parts]
    for index, part in enumerate(lowered):
        if part in DATA_SUBDIRS and index + 1 < len(parts):
            candidate = base.joinpath(*parts[index:])
            try:
                if candidate.exists():
                    return candidate
            except OSError:
                continue
    return native


def confine(path: Path, roots: Iterable[Path]) -> Path | None:
    """``path`` (symlinks resolved) if it is an existing file inside one of ``roots``, else None."""
    try:
        target = Path(path).resolve()
    except (OSError, RuntimeError):
        return None
    for root in roots:
        try:
            if target.is_relative_to(Path(root).resolve()) and target.is_file():
                return target
        except (OSError, RuntimeError):
            continue
    return None


def stored_path(path: Path | str, data_dir: Path) -> str:
    """How to store a file path in the DB: POSIX-relative to ``data_dir`` when inside it."""
    target = Path(path)
    try:
        return target.resolve().relative_to(Path(data_dir).resolve()).as_posix()
    except (ValueError, OSError):
        return str(target)


def ekspertiz_filename(listing: Listing, *, day: date, suffix: str = ".pdf") -> str:
    """Descriptive name (spec 8): '2026-12-03_Corolla-Hybrid-2020_148bin_Konya_<ilanNo>.pdf'."""
    parts = [day.isoformat(), slugify(listing.car_label, max_len=40)]
    if listing.km is not None:
        parts.append(f"{round(listing.km / 1000)}bin")
    if listing.city:
        parts.append(slugify(listing.city, max_len=20))
    parts.append(slugify(listing.source_listing_id, max_len=24))
    return "_".join(parts) + (suffix if suffix.startswith(".") else f".{suffix}")
