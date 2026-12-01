"""Watched folder input (spec 0.5). Owner: F (inputs).

``%USERPROFILE%\\Downloads\\Kelepir\\gelen\\``: a subfolder = one listing; loose files arriving
within 90 s of each other = one listing. After processing, files move to
``Downloads\\Kelepir\\islenen\\<tarih>_<marka-model-yil>_<id>\\`` together with ``rapor.html``
(and the ekspertiz PDF if any). Folders are created on first run. Polling (no extra deps).

Arrival time of a file = when this watcher first saw it (moving a file inside one drive keeps
its old timestamps, so mtimes are unreliable); files already present on the first scan use their
modification time instead. A group is handed out only when all its files are unchanged since the
previous scan and no partial download (``.crdownload`` ...) is pending.

Chrome extension captures (extension/FORMAT.md, ``kelepir-capture/1``): a capture folder is handed
out only once its ``meta.json`` exists, parses and has the right schema (leftover ``*.crdownload``
files are then ignored); without a usable ``meta.json`` it is processed, with a warning, after
:data:`CAPTURE_FALLBACK_S` without any change and without a partial download. It is never handed
out on the 15 s quiet rule alone. One capture folder = one ``RawInput`` (``meta.json`` itself is
moved along but is not an input file).

Moving to islenen never stops the watcher: a file held open (image viewer, PDF reader, antivirus
scan) is retried 3 times; if it still cannot be moved the group stays "processed, move pending"
(keyed by path + size + mtime) and only the move is retried later with backoff -- the handler (and
with it EXTRACT) never runs twice for the same files. Pending moves survive a restart
(:data:`PENDING_STATE_NAME` in the processed folder, removed once nothing is pending).

Gözcü (extension 1.2, decisions.md U12): its result-page captures (``Gözcü: evet``), the listing
pages it opens by itself (``Gözcü detay: evet``, U20) and status files (``gozcu-durum.json``, in a
capture folder or loose) arrive every few minutes. They are machine output, not the user's
material, so after processing they go to ``gozcu_dir`` (the app passes ``data/raw/gozcu``: 14-day
retention, KVKK) in one folder per day instead of ``islenen``. A status file needs no
``meta.json``: it is ready as soon as it parses.
"""

from __future__ import annotations

import asyncio
import errno
import json
import logging
import os
import shutil
import sys
import time
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass, field
from datetime import date, datetime
from pathlib import Path
from typing import Any

from pydantic import Field

from kelepir.core.enums import Channel
from kelepir.core.hashing import short_hash
from kelepir.core.models import KModel, ProcessResult, RawInput
from kelepir.core.timeutil import tr_tz
from kelepir.ingest.capture import (
    META_NAME,
    PAGE_KIND_LIST,
    analysis_files,
    capture_page_kind,
    capture_raw_input,
    capture_stamp_site,
    capture_warnings,
    is_gozcu_status_name,
    is_page_text_name,
    load_meta,
    looks_like_capture,
)
from kelepir.ingest.gozcu import KIND_STATUS, gozcu_kind, read_json_file, status_files
from kelepir.ingest.intake import group_by_time, is_ignored_name
from kelepir.ingest.textutil import slugify
from kelepir.ingest.tiling import unique_path

log = logging.getLogger(__name__)

InputHandler = Callable[[RawInput], Awaitable[ProcessResult]]

REPORT_FILENAME = "rapor.html"
RESULT_FILENAME = "sonuc.txt"
ERROR_FILENAME = "hata.txt"
DEFAULT_SETTLE_S = 15.0  # a subfolder is complete after this many quiet seconds
PARTIAL_GRACE_S = 600.0  # a partial download older than this no longer blocks loose groups
# FORMAT.md asks for >= 2 minutes without meta.json; the extension downloads up to 3 report PDFs
# one after another with a 90 s timeout each, and Chrome creates no file until a server answers,
# so a healthy capture can sit unchanged for ~270 s. 5 minutes stays clear of that.
CAPTURE_FALLBACK_S = 300.0
MOVE_ATTEMPTS = 3  # per file, MOVE_RETRY_DELAY_S apart (sharing violation: file open elsewhere)
MOVE_RETRY_DELAY_S = 1.0
PENDING_BACKOFF_S = (30.0, 60.0, 120.0, 300.0, 600.0)  # later retries of a pending move
PENDING_STATE_NAME = ".kelepir-bekleyen.json"
MAX_WINDOWS_PATH = 250  # classic MAX_PATH (260) minus a margin
MAX_NAME_CHARS = 180
MAX_DONE_CAPTURES = 200
_PARTIAL_SUFFIXES = (".crdownload", ".part", ".partial", ".download", ".opdownload", ".tmp")


class ProcessedInfo(KModel):
    """What the caller knows after processing a group (used to name and fill the output folder)."""

    label: str | None = None  # e.g. listing.car_label -> 'corolla-1-8-hybrid-2020'
    listing_id: int | str | None = None
    report_html: str | None = None  # written as rapor.html
    extra_files: list[Path] = Field(default_factory=list)  # copied (e.g. a downloaded ekspertiz PDF)


ReportProvider = Callable[[RawInput, ProcessResult], Awaitable[ProcessedInfo | None]]


class PendingMoveError(OSError):
    """Some input files could not be moved to the processed folder (they are still in place).

    ``dest`` is the folder that was created (it holds the files that did move), ``remaining`` the
    files that did not.
    """

    def __init__(self, message: str, *, dest: Path | None, remaining: Sequence[Path]) -> None:
        super().__init__(message)
        self.dest = dest
        self.remaining = list(remaining)


def ensure_folders(watch_dir: Path, processed_dir: Path) -> None:
    """Create the watched and processed folders if missing."""
    Path(watch_dir).mkdir(parents=True, exist_ok=True)
    Path(processed_dir).mkdir(parents=True, exist_ok=True)


def processed_folder_name(day: date, label: str, listing_id: int | str) -> str:
    """'<YYYY-MM-DD>_<marka-model-yil>_<id>' with a filesystem-safe label."""
    slug = slugify(label or "", max_len=60) or "ilan"
    ident = slugify(str(listing_id), max_len=40) or "0"
    return f"{day.isoformat()}_{slug}_{ident}"


def _unique_dir(path: Path) -> Path:
    if not path.exists():
        return path
    counter = 2
    while True:
        candidate = path.with_name(f"{path.name}-{counter}")
        if not candidate.exists():
            return candidate
        counter += 1


def _path_limit() -> int:
    return MAX_WINDOWS_PATH if sys.platform == "win32" else 4000


def _fit_path(target: Path, *, limit: int | None = None) -> Path:
    """Shorten an over-long file name so the whole path stays under the platform limit.

    A name that cannot be shortened enough (the folder itself is too long) is returned as is; the
    move then fails and the group stays pending instead of losing the file.
    """
    limit = _path_limit() if limit is None else limit
    stem, suffix = target.stem, target.suffix
    if len(stem) > MAX_NAME_CHARS:
        stem = stem[:MAX_NAME_CHARS]
    room = limit - len(str(target.parent)) - 1 - len(suffix)
    if len(stem) > room:
        if room < 8:
            return target.with_name(stem + suffix)
        stem = stem[:room]
    return target.with_name(stem.rstrip(" .") + suffix)


def _is_cross_device(exc: OSError) -> bool:
    return exc.errno == errno.EXDEV or getattr(exc, "winerror", None) == 17  # ERROR_NOT_SAME_DEVICE


def _move_file(src: Path, target: Path) -> None:
    """Move one file, retrying a file that another program holds open (Windows sharing violation).

    Same volume: an atomic rename. Across volumes: copy, then delete the original; when the
    original cannot be deleted the copy is removed again, so a file never ends up in both places.
    """
    last: OSError | None = None
    for attempt in range(MOVE_ATTEMPTS):
        if attempt:
            time.sleep(MOVE_RETRY_DELAY_S)
        try:
            os.rename(src, target)
            return
        except PermissionError as exc:
            last = exc
            continue
        except OSError as exc:
            if not _is_cross_device(exc):
                raise
        try:
            shutil.copy2(src, target)
        except OSError:
            target.unlink(missing_ok=True)
            raise
        try:
            os.unlink(src)
            return
        except PermissionError as exc:
            target.unlink(missing_ok=True)  # no duplicate: the original stays, the copy goes
            last = exc
        except OSError:
            target.unlink(missing_ok=True)
            raise
    assert last is not None
    raise last


def move_into(dest: Path, files: Sequence[Path]) -> tuple[list[Path], str | None]:
    """Move ``files`` into the existing folder ``dest``.

    Returns (files that could not be moved -- still in place, first error text). Missing files
    are skipped; name clashes get ``-2``, ``-3``... suffixes.
    """
    failed: list[Path] = []
    first_error: str | None = None
    for src in files:
        src = Path(src)
        if not src.exists():
            log.warning("watch folder: %s vanished before it could be moved", src.name)
            continue
        target = unique_path(_fit_path(Path(dest) / src.name))
        try:
            _move_file(src, target)
        except OSError as exc:
            log.warning("watch folder: cannot move %s (%s)", src.name, exc)
            failed.append(src)
            first_error = first_error or f"{type(exc).__name__}: {exc}"
    return failed, first_error


def _copy_extras(dest: Path, extra_files: Sequence[Path]) -> None:
    for extra in extra_files:
        extra = Path(extra)
        try:
            if extra.is_file():
                shutil.copy2(extra, unique_path(_fit_path(Path(dest) / extra.name)))
        except OSError:
            log.warning("watch folder: could not copy %s", extra.name, exc_info=True)


def move_to_processed(files: Sequence[Path], dest_root: Path, name: str, *, extra_files: Sequence[Path] = ()) -> Path:
    """Move input files (and e.g. rapor.html) into ``dest_root/name``; returns the folder.

    Name clashes get ``-2``, ``-3``... suffixes (folder and files); ``extra_files`` are copied, not
    moved (they usually live in the analysis folder). Missing files are skipped. A file that
    cannot be moved (open in another program) is tried :data:`MOVE_ATTEMPTS` times; files that
    still cannot be moved raise :class:`PendingMoveError` after all others were moved.
    """
    dest = _unique_dir(Path(dest_root) / name)
    dest.mkdir(parents=True, exist_ok=False)
    failed, error = move_into(dest, files)
    _copy_extras(dest, extra_files)
    if failed:
        names = ", ".join(p.name for p in failed[:5])
        raise PendingMoveError(f"taşınamayan dosya(lar): {names} ({error})", dest=dest, remaining=failed)
    return dest


def _remove_if_empty(folder: Path, *, drop_partials: bool = False) -> None:
    """Remove a processed subfolder when only empty dirs / OS metadata files are left.

    ``drop_partials``: also delete leftover partial downloads (a completed extension capture's
    interrupted PDF; Chrome gave up on it, FORMAT.md watcher rule 1).
    """
    if not folder.is_dir():
        return
    for path in sorted(folder.rglob("*"), key=lambda p: len(p.parts), reverse=True):
        try:
            if path.is_file() and is_ignored_name(path.name):
                if drop_partials or not path.name.lower().endswith(_PARTIAL_SUFFIXES):
                    path.unlink(missing_ok=True)
            elif path.is_dir() and not any(path.iterdir()):
                path.rmdir()
        except OSError:
            log.debug("watch folder: could not tidy %s", path.name)
    if not any(folder.iterdir()):
        folder.rmdir()


@dataclass
class _Seen:
    first_seen: float  # arrival (epoch seconds)
    size: int
    mtime_ns: int
    stable: bool  # unchanged since the previous scan
    changed_at: float = 0.0  # last time size/mtime changed (arrival for new files)


@dataclass
class _Group:
    files: list[Path]  # everything that moves to islenen (an extension's meta.json included)
    folder: Path | None
    arrived_at: float
    warnings: list[str] = field(default_factory=list)  # written to sonuc.txt
    capture: bool = False
    capture_complete: bool = False  # meta.json was valid: leftover partial files can go
    list_capture: bool = False  # a search-result page ('Sayfa türü: liste'): many row listings
    gozcu: str | None = None  # 'liste' | 'detay' | 'durum': Gözcü output (moved to gozcu_dir, never islenen)


FileStamp = tuple[Path, int, int]  # path, size, mtime_ns (-1: could not stat)


@dataclass
class _PendingMove:
    """A processed group whose files could not all be moved yet."""

    key: str
    files: list[FileStamp]
    dest_name: str
    dest: Path | None = None
    extra_files: list[Path] = field(default_factory=list)
    outputs: dict[str, str] = field(default_factory=dict)  # still to write into dest
    folder: Path | None = None
    capture_complete: bool = False
    capture_name: str | None = None
    attempts: int = 0
    next_try: float = 0.0
    error: str = ""
    dest_root: Path | None = None  # None = the processed folder (Gözcü groups: their day folder)

    def to_json(self) -> dict[str, Any]:
        return {
            "key": self.key, "files": [[str(p), s, m] for p, s, m in self.files], "dest_name": self.dest_name,
            "dest": str(self.dest) if self.dest else None, "extra_files": [str(p) for p in self.extra_files],
            "outputs": self.outputs, "folder": str(self.folder) if self.folder else None,
            "capture_complete": self.capture_complete, "capture_name": self.capture_name,
            "attempts": self.attempts, "error": self.error,
            "dest_root": str(self.dest_root) if self.dest_root else None,
        }

    @classmethod
    def from_json(cls, data: dict[str, Any]) -> _PendingMove:
        return cls(
            key=str(data["key"]),
            files=[(Path(p), int(s), int(m)) for p, s, m in data["files"]],
            dest_name=str(data["dest_name"]),
            dest=Path(data["dest"]) if data.get("dest") else None,
            extra_files=[Path(p) for p in data.get("extra_files") or []],
            outputs={str(k): str(v) for k, v in (data.get("outputs") or {}).items()},
            folder=Path(data["folder"]) if data.get("folder") else None,
            capture_complete=bool(data.get("capture_complete")),
            capture_name=data.get("capture_name"),
            attempts=int(data.get("attempts") or 0),
            error=str(data.get("error") or ""),
            dest_root=Path(data["dest_root"]) if data.get("dest_root") else None,
        )


def _group_key(files: Sequence[Path]) -> tuple[str, ...]:
    return tuple(str(p) for p in files)


def _stamp(path: Path) -> FileStamp | None:
    try:
        stat = path.stat()
    except FileNotFoundError:
        return None
    except OSError:
        return (path, -1, -1)
    return (path, stat.st_size, stat.st_mtime_ns)


def _stamps(files: Sequence[Path]) -> list[FileStamp]:
    return [s for s in (_stamp(Path(p)) for p in files) if s is not None]


def _classify(files: Sequence[FileStamp]) -> tuple[list[FileStamp], list[Path], list[Path]]:
    """(unchanged and still waiting, changed since processing, gone)."""
    keep: list[FileStamp] = []
    changed: list[Path] = []
    gone: list[Path] = []
    for path, size, mtime in files:
        now_stamp = _stamp(path)
        if now_stamp is None:
            gone.append(path)
        elif size < 0 or now_stamp[1] < 0 or (now_stamp[1], now_stamp[2]) == (size, mtime):
            keep.append((path, size, mtime))
        else:
            changed.append(path)
    return keep, changed, gone


def _write_outputs_sync(dest: Path, outputs: dict[str, str]) -> dict[str, str]:
    """Write rapor.html / sonuc.txt / hata.txt; returns the ones that could not be written."""
    left: dict[str, str] = {}
    for name, text in outputs.items():
        try:
            (Path(dest) / name).write_text(text, encoding="utf-8")
        except OSError:
            log.warning("watch folder: could not write %s", name, exc_info=True)
            left[name] = text
    return left


def _backoff(attempts: int) -> float:
    return PENDING_BACKOFF_S[min(max(attempts, 1), len(PENDING_BACKOFF_S)) - 1]


class FolderWatcher:
    """Polls the watched folder and hands complete groups to ``handler``."""

    def __init__(
        self,
        watch_dir: Path,
        processed_dir: Path,
        handler: InputHandler,
        *,
        group_window_s: int = 90,
        poll_interval_s: float = 5.0,
        settle_s: float | None = None,
        report_provider: ReportProvider | None = None,
        clock: Callable[[], float] = time.time,
        state_path: Path | None = None,
        gozcu_dir: Path | None = None,
    ) -> None:
        self.watch_dir = Path(watch_dir)
        self.processed_dir = Path(processed_dir)
        # Processed Gözcü captures/status files: one folder per day under this root (the app passes
        # data/raw/gozcu; default: a 'gozcu' folder inside the processed folder).
        self.gozcu_dir = Path(gozcu_dir) if gozcu_dir is not None else self.processed_dir / "gozcu"
        self.handler = handler
        self.group_window_s = group_window_s
        self.poll_interval_s = poll_interval_s
        self.settle_s = settle_s if settle_s is not None else min(DEFAULT_SETTLE_S, float(group_window_s))
        self.report_provider = report_provider
        self._clock = clock
        self.state_path = Path(state_path) if state_path is not None else self.processed_dir / PENDING_STATE_NAME
        self._seen: dict[Path, _Seen] = {}
        self._partials: dict[Path, float] = {}
        self._claimed: set[Path] = set()
        self._groups: dict[tuple[str, ...], _Group] = {}
        self._pending: dict[str, _PendingMove] = {}
        self._done_captures: dict[str, Path] = {}
        self._state_loaded = False
        self._state_dirty = False
        self._first_scan_done = False
        self.last_error: str | None = None

    # ------------------------------------------------------------------ status

    @property
    def pending_moves(self) -> int:
        """Processed groups whose files are still waiting to be moved to islenen."""
        return len(self._pending)

    def status(self) -> tuple[str, str]:
        """('ok' | 'warn', Turkish detail) for the Durum page."""
        if not self._pending:
            return "ok", str(self.watch_dir)
        names = sorted({p.name for pending in self._pending.values() for p, _, _ in pending.files})
        listed = ", ".join(names[:3]) + (" …" if len(names) > 3 else "")
        return "warn", (f"{len(self._pending)} işlenmiş grup 'islenen' klasörüne taşınamadı ({listed}); "
                        "dosya başka bir programda açık olabilir, tekrar denenecek.")

    # ------------------------------------------------------------------ scanning

    def _observe(self, path: Path, now_ts: float) -> _Seen | None:
        try:
            stat = path.stat()
        except OSError:
            return None
        previous = self._seen.get(path)
        if previous is None:
            # A finished browser download ('x.pdf.crdownload' -> 'x.pdf') arrived when it started.
            started = [self._partials[c] for c in (path.with_name(path.name + s) for s in _PARTIAL_SUFFIXES)
                       if c in self._partials]
            if started:
                arrival = min(started)
            else:
                arrival = min(stat.st_mtime, now_ts) if not self._first_scan_done else now_ts
            info = _Seen(first_seen=arrival, size=stat.st_size, mtime_ns=stat.st_mtime_ns, stable=False,
                         changed_at=arrival)
        else:
            stable = previous.size == stat.st_size and previous.mtime_ns == stat.st_mtime_ns
            info = _Seen(first_seen=previous.first_seen, size=stat.st_size, mtime_ns=stat.st_mtime_ns, stable=stable,
                         changed_at=previous.changed_at if stable else now_ts)
        self._seen[path] = info
        return info

    def _is_processed_dir(self, path: Path) -> bool:
        try:
            targets = [Path(self.processed_dir).resolve(), Path(self.gozcu_dir).resolve()]
            candidate = path.resolve()
        except OSError:
            return False
        return any(candidate == target or candidate in target.parents for target in targets)

    def _note_partial(self, path: Path, now_ts: float, present_partials: set[Path]) -> None:
        present_partials.add(path)
        self._partials.setdefault(path, now_ts)

    def _claim(self, group: _Group, raw: RawInput | None = None) -> RawInput:
        if raw is None:
            raw = RawInput(
                files=list(group.files),
                channel=Channel.WATCH_FOLDER,
                received_at=datetime.fromtimestamp(group.arrived_at, tr_tz()),
            )
        self._claimed.update(group.files)
        self._groups[_group_key(raw.files)] = group
        return raw

    def _scan_folder(self, folder: Path, now_ts: float, present: set[Path],
                     present_partials: set[Path]) -> RawInput | None:
        found: list[tuple[Path, _Seen]] = []
        partial = False
        for path in sorted(folder.rglob("*")):
            if not path.is_file():
                continue
            if is_ignored_name(path.name):
                if path.name.lower().endswith(_PARTIAL_SUFFIXES):
                    partial = True
                    self._note_partial(path, now_ts, present_partials)
                continue
            present.add(path)
            info = self._observe(path, now_ts)
            if info is not None:
                found.append((path, info))
        if not found or any(path in self._claimed for path, _ in found):
            return None
        if looks_like_capture(folder, [p for p, _ in found]):
            return self._scan_capture(folder, found, partial, now_ts)
        if partial:
            return None
        newest = max(info.first_seen for _, info in found)
        if now_ts - newest < self.settle_s or not all(info.stable for _, info in found):
            return None
        ordered = [p for p, _ in sorted(found, key=lambda item: (item[1].first_seen, str(item[0]).lower()))]
        return self._claim(_Group(files=ordered, folder=folder, arrived_at=min(i.first_seen for _, i in found)))

    def _scan_capture(self, folder: Path, found: list[tuple[Path, _Seen]], partial: bool,
                      now_ts: float) -> RawInput | None:
        """FORMAT.md watcher rules: meta.json = complete; fallback after a long quiet period. A
        Gözcü status folder (a ``gozcu-durum.json``, no ``sayfa.txt``) is complete once it parses."""
        if not all(info.stable for _, info in found):
            return None
        state, meta = load_meta(folder / META_NAME)
        files = [p for p, _ in found]
        status_only = not any(is_page_text_name(p.name) for p in files) and any(
            read_json_file(p) is not None for p in status_files(files) if p.parent == folder)
        last_change = max(info.changed_at for _, info in found)
        if state != "ok" and not status_only and (partial or now_ts - last_change < CAPTURE_FALLBACK_S):
            return None  # still downloading (or the browser was closed: wait for the fallback)
        if folder.name in self._done_captures:
            # Files that arrived after this capture was processed (e.g. meta.json after the
            # fallback): move them next to the others, never a second analysis.
            self._queue_late_move(folder, files, state == "ok")
            return None
        arrived = min(info.first_seen for _, info in found)
        inputs = analysis_files(files)
        ordered = [*inputs, *(p for p in files if p not in inputs)]
        raw = capture_raw_input(folder, files, meta=meta if state == "ok" else None,
                                received_at=datetime.fromtimestamp(arrived, tr_tz()))
        gozcu = gozcu_kind(files, raw.text)
        warnings = capture_warnings(meta, state) if not (status_only and state == "missing") else []
        group = _Group(files=ordered, folder=folder, arrived_at=arrived, warnings=warnings,
                       capture=True, capture_complete=state == "ok" or status_only,
                       list_capture=capture_page_kind(raw.text) == PAGE_KIND_LIST, gozcu=gozcu)
        if group.warnings:
            log.warning("watch folder: capture %s: %s", folder.name, "; ".join(group.warnings))
        return self._claim(group, raw)

    def _queue_late_move(self, folder: Path, files: list[Path], complete: bool) -> None:
        dest = self._done_captures[folder.name]
        stamps = _stamps(files)
        if not stamps:
            return
        key = "late:" + short_hash(*(str(p) for p, _, _ in stamps), length=12)
        if key in self._pending:
            return
        self._pending[key] = _PendingMove(key=key, files=stamps, dest_name=dest.name, dest=dest, folder=folder,
                                          capture_complete=complete, capture_name=folder.name, next_try=0.0)
        self._claimed.update(p for p, _, _ in stamps)
        self._state_dirty = True

    def _scan_loose(self, files: Sequence[Path], now_ts: float, present: set[Path],
                    present_partials: set[Path]) -> list[RawInput]:
        observed: dict[Path, _Seen] = {}
        for path in files:
            present.add(path)
            info = self._observe(path, now_ts)
            if info is not None and path not in self._claimed:
                observed[path] = info
        if not observed:
            return []
        if any(now_ts - self._partials.get(p, now_ts) < PARTIAL_GRACE_S for p in present_partials
               if p.parent == self.watch_dir):
            return []  # a download is still running; it may belong to the newest group
        stamped = [(p, datetime.fromtimestamp(info.first_seen, tr_tz())) for p, info in observed.items()]
        out: list[RawInput] = []
        for paths in group_by_time(stamped, window_s=self.group_window_s):
            infos = [observed[p] for p in paths]
            if now_ts - max(i.first_seen for i in infos) < self.group_window_s:
                continue  # still collecting
            if not all(i.stable for i in infos):
                continue
            out.append(self._claim(_Group(files=list(paths), folder=None, arrived_at=min(i.first_seen for i in infos))))
        return out

    def _scan_status_files(self, files: Sequence[Path], now_ts: float, present: set[Path]) -> list[RawInput]:
        """Loose Gözcü status files: each one alone, as soon as it is stable and parses (no 90 s
        grouping: a heartbeat must not wait and is never part of a listing)."""
        out: list[RawInput] = []
        for path in files:
            present.add(path)
            info = self._observe(path, now_ts)
            if info is None or path in self._claimed or not info.stable:
                continue
            if read_json_file(path) is None and now_ts - info.changed_at < CAPTURE_FALLBACK_S:
                continue  # still being written by another tool: wait (a broken one goes through later)
            out.append(self._claim(_Group(files=[path], folder=None, arrived_at=info.first_seen, gozcu=KIND_STATUS)))
        return out

    def scan_once(self) -> list[RawInput]:
        """Return RawInputs for complete groups (subfolders, or loose files quiet for the window)."""
        if not self._state_loaded:
            self._load_state()
        now_ts = self._clock()
        watch = Path(self.watch_dir)
        if not watch.is_dir():
            self._first_scan_done = True
            return []
        present: set[Path] = set()
        present_partials: set[Path] = set()
        loose: list[Path] = []
        results: list[RawInput] = []
        for entry in sorted(watch.iterdir()):
            if entry.is_dir():
                if entry.name.startswith(".") or self._is_processed_dir(entry):
                    continue
                raw = self._scan_folder(entry, now_ts, present, present_partials)
                if raw is not None:
                    results.append(raw)
            elif entry.is_file():
                if is_ignored_name(entry.name):
                    if entry.name.lower().endswith(_PARTIAL_SUFFIXES):
                        self._note_partial(entry, now_ts, present_partials)
                    continue
                loose.append(entry)
        status = [p for p in loose if is_gozcu_status_name(p.name)]
        results.extend(self._scan_status_files(status, now_ts, present))
        results.extend(self._scan_loose([p for p in loose if p not in status], now_ts, present, present_partials))
        for path in list(self._seen):
            if path not in present:
                del self._seen[path]
        for path in list(self._partials):
            if path not in present_partials:
                del self._partials[path]
        self._claimed &= present
        self._first_scan_done = True
        return results

    # ------------------------------------------------------------------ pending-move state

    def _load_state(self) -> None:
        """Restore moves that were still pending when the app stopped (unchanged files only)."""
        self._state_loaded = True
        try:
            data = json.loads(self.state_path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return
        except (OSError, ValueError):
            log.warning("watch folder: pending-move state unreadable, ignored", exc_info=True)
            return
        for item in data if isinstance(data, list) else []:
            try:
                pending = _PendingMove.from_json(item)
            except (KeyError, TypeError, ValueError):
                continue
            keep, _changed, _gone = _classify(pending.files)
            if not keep:
                continue
            pending.files, pending.next_try = keep, 0.0
            self._pending[pending.key] = pending
            self._claimed.update(p for p, _, _ in keep)
        if self._pending:
            log.info("watch folder: %d pending move(s) restored", len(self._pending))
        self._state_dirty = True

    def _write_state_sync(self, payload: list[dict[str, Any]]) -> None:
        path = self.state_path
        try:
            if not payload:
                path.unlink(missing_ok=True)
                return
            path.parent.mkdir(parents=True, exist_ok=True)
            tmp = path.with_name(path.name + ".tmp")
            tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=1), encoding="utf-8")
            os.replace(tmp, path)
        except OSError:
            log.warning("watch folder: could not save the pending-move state", exc_info=True)

    async def _save_state(self) -> None:
        self._state_dirty = False
        payload = [p.to_json() for p in self._pending.values()]
        await asyncio.to_thread(self._write_state_sync, payload)

    # ------------------------------------------------------------------ processing

    def _release(self, files: Sequence[Path]) -> None:
        for path in files:
            self._claimed.discard(path)
            self._seen.pop(path, None)

    def _today(self) -> date:
        return datetime.fromtimestamp(self._clock(), tr_tz()).date()

    async def process(self, raw: RawInput) -> Path | None:
        """Run the handler for one group, then move its files to the processed folder.

        Returns the processed folder (None when it could not be created yet; the move is then
        pending and retried by :meth:`retry_pending_moves`).
        """
        key = _group_key(raw.files)
        group = self._groups.pop(key, None) or _Group(files=list(raw.files), folder=None, arrived_at=self._clock())
        fallback_id = short_hash(*key, length=8)
        # Gözcü output goes to its own day folder (data/raw/gozcu/<date>/), never to islenen.
        dest_root = self.gozcu_dir / self._today().isoformat() if group.gozcu else None
        try:
            result = await self.handler(raw)
        except Exception as exc:  # noqa: BLE001 - a failing group must not stop the watcher
            log.exception("watch folder: handler failed")
            name = processed_folder_name(self._today(), "hata", fallback_id)
            outputs = {ERROR_FILENAME: (f"Bu dosyalar işlenemedi ({type(exc).__name__}).\n"
                                        "Tekrar denemek için dosyaları 'gelen' klasörüne geri taşı.\n")}
            if group.warnings:
                outputs[RESULT_FILENAME] = "\n".join(group.warnings) + "\n"
            return await self._finish(group, name, outputs=outputs, dest_root=dest_root)
        info: ProcessedInfo | None = None
        if group.gozcu:
            # '<date>_gozcu-liste-sahibinden_<stamp>' / '<date>_gozcu-detay-sahibinden_<stamp>' /
            # '<date>_gozcu-durum_<stamp>': no report.
            stamp_site = capture_stamp_site(group.folder.name) if group.folder is not None else None
            site = stamp_site[1] if stamp_site and group.gozcu != KIND_STATUS else None
            label = " ".join(p for p in ("gozcu", group.gozcu, site) if p)
            listing_id = stamp_site[0] if stamp_site else fallback_id
        elif group.list_capture:
            # A result page holds many listings: no single-listing report; the folder is named
            # after the capture ('<date>_liste-<site>_<stamp>'), never after its first row.
            stamp_site = capture_stamp_site(group.folder.name) if group.folder is not None else None
            label = f"liste {stamp_site[1]}" if stamp_site else "liste"
            listing_id: int | str = stamp_site[0] if stamp_site else fallback_id
        else:
            if self.report_provider is not None:
                try:
                    info = await self.report_provider(raw, result)
                except Exception:  # noqa: BLE001 - files are still moved without a report
                    log.exception("watch folder: report provider failed")
            label = (info.label if info and info.label else None) or "ilan"
            if info is not None and info.listing_id is not None:
                listing_id = info.listing_id
            else:
                listing_id = result.listing_ids[0] if result.listing_ids else fallback_id
        name = processed_folder_name(self._today(), label, listing_id)
        outputs = {}
        if info is not None and info.report_html:
            outputs[REPORT_FILENAME] = info.report_html
        lines = [*result.messages, *(f"Hata: {e}" for e in result.errors), *group.warnings]
        if lines:
            outputs[RESULT_FILENAME] = "\n".join(lines) + "\n"
        return await self._finish(group, name, extra_files=list(info.extra_files) if info else [], outputs=outputs,
                                  dest_root=dest_root)

    async def _finish(self, group: _Group, name: str, *, extra_files: Sequence[Path] = (),
                      outputs: dict[str, str], dest_root: Path | None = None) -> Path | None:
        """Move a processed group; on failure keep it as a pending move (never re-run the handler).

        ``dest_root``: where the group's folder is created (default: the processed folder)."""
        stamps = await asyncio.to_thread(_stamps, group.files)
        dest: Path | None = None
        remaining: list[Path] = []
        error = ""
        try:
            dest = await asyncio.to_thread(move_to_processed, group.files, dest_root or self.processed_dir, name,
                                           extra_files=list(extra_files))
        except PendingMoveError as exc:
            dest, remaining, error = exc.dest, exc.remaining, str(exc)
        except OSError as exc:  # e.g. islenen not writable / path too long: nothing moved
            remaining, error = list(group.files), f"{type(exc).__name__}: {exc}"
            log.warning("watch folder: cannot create the processed folder %s (%s)", name, exc)
        if dest is not None and outputs:
            outputs = await asyncio.to_thread(_write_outputs_sync, dest, outputs)
        if not remaining:
            self._remember_capture(group, dest)
            await self._cleanup(group)
            if self._state_dirty:
                await self._save_state()
            return dest
        waiting = {Path(p) for p in remaining}
        pending = _PendingMove(
            key=short_hash(*(str(p) for p in group.files), name, length=16),
            files=[s for s in stamps if s[0] in waiting] or [(p, -1, -1) for p in remaining],
            dest_name=name,
            dest=dest,
            extra_files=[] if dest is not None else [Path(p) for p in extra_files],
            outputs=outputs if dest is None else {},
            folder=group.folder,
            capture_complete=group.capture_complete,
            capture_name=group.folder.name if group.capture and group.folder else None,
            attempts=1,
            next_try=self._clock() + _backoff(1),
            error=error,
            dest_root=dest_root,
        )
        self._pending[pending.key] = pending
        self.last_error = f"taşınamadı: {error}"
        log.warning("watch folder: %d file(s) of %s stay in 'gelen' until they can be moved (%s)",
                    len(pending.files), name, error)
        await self._save_state()
        return dest

    def _remember_capture(self, group: _Group, dest: Path | None) -> None:
        if group.capture and group.folder is not None and dest is not None:
            self._done_captures[group.folder.name] = dest
            while len(self._done_captures) > MAX_DONE_CAPTURES:
                self._done_captures.pop(next(iter(self._done_captures)))

    async def retry_pending_moves(self, *, force: bool = False) -> int:
        """Retry the due pending moves (only the move, never the handler); returns how many finished.

        A waiting file that changed since it was processed (size/mtime) is new input again; a file
        that is gone (moved by the user) is dropped from the move.
        """
        finished = 0
        now_ts = self._clock()
        for key, pending in list(self._pending.items()):
            if not force and now_ts < pending.next_try:
                continue
            if await self._retry(pending):
                self._pending.pop(key, None)
                finished += 1
        if not self._pending:
            self.last_error = None
        if self._state_dirty or finished:
            await self._save_state()
        return finished

    async def _retry(self, pending: _PendingMove) -> bool:
        keep, changed, gone = await asyncio.to_thread(_classify, pending.files)
        if changed:
            log.info("watch folder: %d waiting file(s) changed; they will be processed as new input", len(changed))
        self._release([*changed, *gone])
        error = ""
        if keep:
            try:
                if pending.dest is None:
                    dest = await asyncio.to_thread(_make_dest, pending.dest_root or self.processed_dir,
                                                   pending.dest_name)
                    pending.dest = dest
                    await asyncio.to_thread(_copy_extras, dest, pending.extra_files)
                    pending.extra_files = []
                elif not pending.dest.is_dir():  # the user removed the half-filled folder meanwhile
                    await asyncio.to_thread(pending.dest.mkdir, parents=True, exist_ok=True)
                if pending.outputs:
                    pending.outputs = await asyncio.to_thread(_write_outputs_sync, pending.dest, pending.outputs)
                failed, first = await asyncio.to_thread(move_into, pending.dest, [p for p, _, _ in keep])
                error = first or ""
            except OSError as exc:
                failed, error = [p for p, _, _ in keep], f"{type(exc).__name__}: {exc}"
            waiting = set(failed)
            keep = [entry for entry in keep if entry[0] in waiting]
        if keep:
            pending.files = keep
            pending.attempts += 1
            pending.next_try = self._clock() + _backoff(pending.attempts)
            pending.error = error or pending.error
            self.last_error = f"taşınamadı: {pending.error}"
            self._state_dirty = True
            return False
        group = _Group(files=[p for p, _, _ in pending.files], folder=pending.folder, arrived_at=0.0,
                       capture=pending.capture_name is not None, capture_complete=pending.capture_complete)
        if pending.capture_name and pending.dest is not None:
            self._done_captures.setdefault(pending.capture_name, pending.dest)
        await self._cleanup(group)
        log.info("watch folder: pending move to %s finished", pending.dest_name)
        return True

    async def _cleanup(self, group: _Group) -> None:
        if group.folder is not None:
            try:
                await asyncio.to_thread(_remove_if_empty, group.folder, drop_partials=group.capture_complete)
            except OSError:
                log.warning("watch folder: could not remove %s", group.folder)
        self._release(group.files)

    async def run(self, stop: asyncio.Event) -> None:
        """Poll until ``stop`` is set; process each group, then move its files."""
        await asyncio.to_thread(ensure_folders, self.watch_dir, self.processed_dir)
        while not stop.is_set():
            try:
                raws = await asyncio.to_thread(self.scan_once)
            except Exception:  # noqa: BLE001 - keep polling (e.g. folder temporarily unavailable)
                log.exception("watch folder: scan failed")
                raws = []
            for raw in raws:
                if stop.is_set():
                    break
                try:
                    await self.process(raw)
                except Exception:  # noqa: BLE001 - one group must never stop the watcher
                    log.exception("watch folder: processing a group failed")
            try:
                await self.retry_pending_moves()
            except Exception:  # noqa: BLE001
                log.exception("watch folder: retrying pending moves failed")
            try:
                await asyncio.wait_for(stop.wait(), timeout=self.poll_interval_s)
            except TimeoutError:
                pass


def _make_dest(dest_root: Path, name: str) -> Path:
    dest = _unique_dir(Path(dest_root) / name)
    dest.mkdir(parents=True, exist_ok=False)
    return dest
