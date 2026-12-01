"""Backups and retention (spec 9). Owner: G (interface).

Nightly ``VACUUM INTO`` -> gzip -> keep 14 locally (+ optional Telegram sendDocument; never
include secrets). Retention: data/analiz 30 days (starred kept), raw documents 14 days.
``kelepir.db.migrate.backup_database`` provides the VACUUM INTO step.

Raw documents (KVKK, spec 1.6 / 9; decision D7) are every file under ``data/raw`` and the original
copies the intake kept in ``kaynak/`` sub folders of ``data/analiz`` (printed listing pages,
saved HTML, original screenshots and PDFs: they show seller names and phones). Both go after 14
days, tracked listings included. A file's age is the time the app stored it: copies keep the
source's modification time (``shutil.copy2``), so the newest of mtime/ctime/birthtime counts.
Since 2026-11-30 new inputs keep their originals under ``data/raw`` only; the ``kaynak/`` folders
left by older versions are removed by the same 14-day rule, both in the nightly pass and in the
one-time pass at app start (:func:`run_startup_cleanup`), so they never wait for a backup night.
The user's own ``Downloads/Kelepir/islenen`` folder is never pruned automatically (spec 0.5,
decided 2026-11-30): every pass refuses to work inside the processed or watched folders.

The database holds no secrets (they live only in data/secrets.yaml), so the backup file can be
sent to the user's chat. ``backup_now``/``prune_*`` are blocking: call them via
``asyncio.to_thread`` (or use :func:`nightly_backup`).
"""

from __future__ import annotations

import asyncio
import gzip
import logging
import re
import shutil
from collections.abc import Awaitable, Callable, Iterable
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from kelepir.core.timeutil import now as now_tr
from kelepir.db import repo
from kelepir.db.migrate import backup_database

log = logging.getLogger(__name__)

BACKUP_LABEL = "nightly"
BACKUP_GLOB = f"kelepir_{BACKUP_LABEL}_*.db.gz"
TELEGRAM_DOCUMENT_LIMIT = 50 * 1024 * 1024
SOURCE_SUBDIR = "kaynak"  # = kelepir.ingest.intake.SOURCE_SUBDIR (ops must not import ingest)
_LEADING_ID = re.compile(r"^(\d+)")

BackupSender = Callable[[Path], Awaitable[Any]]
FileStamp = Callable[[Path], float]


def stored_at(path: Path) -> float:
    """When the app stored ``path`` (epoch s): newest of mtime, ctime and birthtime (no symlink follow)."""
    st = Path(path).lstat()
    return max(st.st_mtime, st.st_ctime, float(getattr(st, "st_birthtime", 0.0) or 0.0))


def backup_now(db_path: Path, backups_dir: Path) -> Path:
    """Consistent gzip-compressed copy of the database; returns the .gz path."""
    raw = backup_database(Path(db_path), Path(backups_dir), label=BACKUP_LABEL)
    target = raw.with_name(raw.name + ".gz")
    try:
        with raw.open("rb") as src, gzip.open(target, "wb", compresslevel=6) as dst:
            shutil.copyfileobj(src, dst, length=1 << 20)
    except BaseException:
        target.unlink(missing_ok=True)
        raise
    finally:
        raw.unlink(missing_ok=True)
    return target


def list_backups(backups_dir: Path) -> list[Path]:
    """Nightly backups, newest first (the timestamp in the name is fixed-width)."""
    directory = Path(backups_dir)
    if not directory.is_dir():
        return []
    return sorted(directory.glob(BACKUP_GLOB), key=lambda p: p.name, reverse=True)


def prune_backups(backups_dir: Path, *, keep: int = 14) -> list[Path]:
    """Delete all but the newest ``keep`` nightly backups; returns deleted paths."""
    deleted = []
    for path in list_backups(backups_dir)[max(0, keep):]:
        try:
            path.unlink()
            deleted.append(path)
        except OSError:
            log.warning("cannot delete old backup %s", path.name, exc_info=True)
    return deleted


def _folder_age(path: Path, stamp: FileStamp) -> float:
    """Newest storage time of the files in an analysis folder (its own mtime when it has none).

    Folder mtimes are ignored: deleting expired ``kaynak`` copies touches them and would postpone
    the folder's own expiry.
    """
    newest: float | None = None
    for child in path.rglob("*"):
        try:
            if child.is_symlink() or child.is_file():
                value = stamp(child)
                newest = value if newest is None else max(newest, value)
        except OSError:
            continue
    return newest if newest is not None else path.stat().st_mtime


def _prune_tree(root: Path, cutoff: float, stamp: FileStamp, *, remove_root: bool) -> int:
    """Delete files under ``root`` stored before ``cutoff`` and empty folders; returns files deleted."""
    deleted = 0
    for path in sorted(root.rglob("*"), key=lambda p: len(p.parts), reverse=True):
        try:
            if path.is_symlink() or path.is_file():
                if stamp(path) < cutoff:
                    path.unlink()
                    deleted += 1
            elif path.is_dir() and not any(path.iterdir()):
                path.rmdir()
        except OSError:
            log.warning("cannot prune raw file %s", path.name, exc_info=True)
    if remove_root:
        try:
            if root.is_dir() and not any(root.iterdir()):
                root.rmdir()
        except OSError:
            log.warning("cannot remove empty folder %s", root.name, exc_info=True)
    return deleted


def prune_source_copies(analiz_dir: Path, *, cutoff: float, stamp: FileStamp = stored_at) -> int:
    """Delete original copies in every ``kaynak/`` folder under ``analiz_dir`` stored before ``cutoff``.

    Tracked listings are NOT exempt (KVKK: no raw page copies beyond 14 days). Empty ``kaynak``
    folders are removed. Returns the number of deleted files.
    """
    analiz = Path(analiz_dir)
    if not analiz.is_dir():
        return 0
    deleted = 0
    folders = [p for p in analiz.rglob(SOURCE_SUBDIR) if p.is_dir() and not p.is_symlink()]
    for folder in sorted(folders, key=lambda p: len(p.parts), reverse=True):
        deleted += _prune_tree(folder, cutoff, stamp, remove_root=True)
    return deleted


def prune_retention(
    analiz_dir: Path,
    raw_dir: Path,
    *,
    analiz_days: int,
    raw_days: int,
    keep_ids: set[int],
    now: datetime,
    stamp: FileStamp = stored_at,
) -> int:
    """Delete expired analysis folders (except tracked/starred ``keep_ids``) and raw documents.

    Analysis folders are ``data/analiz/<listing_id>...``; their age is the newest file inside.
    Raw documents (``raw_dir`` and every ``*/kaynak/`` under ``analiz_dir``) go after
    ``raw_days`` whatever ``keep_ids`` says; ``stamp`` gives a file's storage time (all ages).
    Returns the number of deleted analysis folders + raw files (empty folders are removed
    without being counted).
    """
    deleted = 0
    analiz_cutoff = (now - timedelta(days=analiz_days)).timestamp()
    raw_cutoff = (now - timedelta(days=raw_days)).timestamp()
    analiz = Path(analiz_dir)
    if analiz.is_dir():
        for folder in analiz.iterdir():
            if not folder.is_dir():
                continue
            match = _LEADING_ID.match(folder.name)
            if match and int(match.group(1)) in keep_ids:
                continue
            try:
                if _folder_age(folder, stamp) < analiz_cutoff:
                    shutil.rmtree(folder)
                    deleted += 1
            except OSError:
                log.warning("cannot prune analysis folder %s", folder.name, exc_info=True)
        deleted += prune_source_copies(analiz, cutoff=raw_cutoff, stamp=stamp)
    raw = Path(raw_dir)
    if raw.is_dir():
        deleted += _prune_tree(raw, raw_cutoff, stamp, remove_root=False)
    return deleted


STATE_STARTUP_CLEANUP = "ops.startup_cleanup"


def _inside(path: Path, root: Path) -> bool:
    try:
        return Path(path).resolve().is_relative_to(Path(root).resolve())
    except (OSError, RuntimeError, ValueError):
        return True  # unknown: treat as unsafe


def user_folder_conflict(folders: Iterable[Path], protected: Iterable[Path]) -> bool:
    """True when a folder to prune is (inside) a protected user folder or contains one
    (Downloads/Kelepir/islenen and gelen are never pruned automatically)."""
    shielded = [Path(p) for p in protected if p]
    for folder in folders:
        for root in shielded:
            if _inside(folder, root) or _inside(root, folder):
                return True
    return False


def legacy_source_cleanup(analiz_dir: Path, *, now: datetime, raw_days: int, stamp: FileStamp = stored_at) -> int:
    """KVKK (D7) pass over the ``kaynak/`` original copies of older versions: files stored more than
    ``raw_days`` days ago are deleted, tracked listings included; empty ``kaynak`` folders go.
    Returns the number of deleted files (blocking: run it in a worker thread)."""
    return prune_source_copies(Path(analiz_dir), cutoff=(now - timedelta(days=raw_days)).timestamp(), stamp=stamp)


async def run_startup_cleanup(ctx: Any, *, at: datetime | None = None) -> int | None:
    """One-time retention pass at app start (once per day; never raises).

    Deletes ``kaynak/`` originals and ``data/raw`` files older than ``ops.raw_retention_days``
    without waiting for the nightly backup, and records ``{"day", "deleted"}`` in app_state
    (``ops.startup_cleanup``). Returns the deleted count, or None when it already ran today or
    was refused (a data folder inside the user's Downloads/Kelepir folders).
    """
    at = at or now_tr()
    paths, ops = ctx.config.paths, ctx.config.settings.ops
    day = at.date().isoformat()
    try:
        state = await repo.get_state(ctx.db, STATE_STARTUP_CLEANUP)
        if isinstance(state, dict) and state.get("day") == day:
            return None
        if user_folder_conflict((paths.analiz_dir, paths.raw_dir), (paths.processed_dir, paths.watch_dir)):
            log.error("startup cleanup refused: a data folder overlaps Downloads/Kelepir (never pruned)")
            return None
        raw_days = int(ops.raw_retention_days)
        deleted = await asyncio.to_thread(legacy_source_cleanup, paths.analiz_dir, now=at, raw_days=raw_days,
                                          stamp=stored_at)
        cutoff = (at - timedelta(days=raw_days)).timestamp()
        if Path(paths.raw_dir).is_dir():
            deleted += await asyncio.to_thread(_prune_tree, Path(paths.raw_dir), cutoff, stored_at, remove_root=False)
        await repo.set_state(ctx.db, STATE_STARTUP_CLEANUP, {"day": day, "deleted": deleted})
    except Exception:  # retention must never stop the app from starting
        log.warning("startup retention pass failed", exc_info=True)
        return None
    if deleted:
        log.info("startup retention pass: %d raw/original file(s) older than %d days deleted", deleted, raw_days)
    return deleted


async def nightly_backup(
    db_path: Path,
    backups_dir: Path,
    *,
    keep: int = 14,
    send: BackupSender | None = None,
) -> Path:
    """Backup + prune in a worker thread, then optionally send the file (e.g. Telegram document).

    A send failure is logged, never raised (the local backup already exists).
    """
    path = await asyncio.to_thread(backup_now, db_path, backups_dir)
    await asyncio.to_thread(prune_backups, backups_dir, keep=keep)
    if send is not None:
        size = path.stat().st_size
        if size > TELEGRAM_DOCUMENT_LIMIT:
            log.warning("backup %s is %d bytes; too large to send", path.name, size)
        else:
            try:
                await send(path)
            except Exception:
                log.warning("sending backup %s failed", path.name, exc_info=True)
    return path
