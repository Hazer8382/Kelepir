"""Watched folder: a file that cannot be moved never stops the watcher (robustness review, finding 1).

Moves are retried per file; a group that still cannot be moved stays 'processed, move pending'
(path + size + mtime) and only the move is retried with backoff -- the handler never runs twice.
"""

from __future__ import annotations

import asyncio
import errno
import json
import os
import sys
from pathlib import Path

import pytest

from kelepir.core.models import ProcessResult, RawInput
from kelepir.ingest import watch_folder
from kelepir.ingest.watch_folder import (
    PENDING_STATE_NAME,
    FolderWatcher,
    PendingMoveError,
    _fit_path,
    ensure_folders,
    move_to_processed,
)


class Clock:
    def __init__(self, start: float = 1_764_400_000.0) -> None:
        self.t = start

    def __call__(self) -> float:
        return self.t

    def advance(self, seconds: float) -> None:
        self.t += seconds


@pytest.fixture(autouse=True)
def fast_retries(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(watch_folder, "MOVE_RETRY_DELAY_S", 0.0)


@pytest.fixture
def dirs(tmp_path: Path) -> tuple[Path, Path]:
    watch, done = tmp_path / "gelen", tmp_path / "islenen"
    ensure_folders(watch, done)
    return watch, done


def _touch(path: Path, content: bytes = b"x") -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(content)
    return path


class Locks:
    """os.rename stand-in: refuses (WinError 32-like PermissionError) for locked file names."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch, *names: str, times: int = 10**6) -> None:
        self.names = set(names)
        self.left = {n: times for n in names}
        self.calls: list[str] = []
        self._real = os.rename
        monkeypatch.setattr(watch_folder.os, "rename", self)

    def __call__(self, src: object, dst: object) -> None:
        name = Path(str(src)).name
        self.calls.append(name)
        if name in self.names and self.left[name] > 0:
            self.left[name] -= 1
            raise PermissionError(errno.EACCES, "The process cannot access the file because it is being used", str(src))
        self._real(src, dst)

    def release(self) -> None:
        self.names.clear()


class Counter:
    def __init__(self) -> None:
        self.calls: list[list[str]] = []

    async def __call__(self, raw: RawInput) -> ProcessResult:
        self.calls.append([p.name for p in raw.files])
        return ProcessResult(listing_ids=[len(self.calls)], messages=["işlendi"])


async def _ready(watcher: FolderWatcher, clock: Clock) -> RawInput:
    watcher.scan_once()
    clock.advance(100)
    [raw] = watcher.scan_once()
    return raw


# --------------------------------------------------------------------------- move_to_processed


def test_locked_file_is_retried_three_times(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    locks = Locks(monkeypatch, "a.png", times=2)  # an antivirus scan that ends quickly
    src = _touch(tmp_path / "in" / "a.png")
    dest = move_to_processed([src], tmp_path / "out", "2026-11-30_x_1")
    assert (dest / "a.png").is_file() and not src.exists()
    assert locks.calls.count("a.png") == 3


def test_still_locked_file_raises_pending_after_moving_the_others(tmp_path: Path,
                                                                  monkeypatch: pytest.MonkeyPatch) -> None:
    Locks(monkeypatch, "kilitli.pdf")
    free = _touch(tmp_path / "in" / "serbest.png")
    locked = _touch(tmp_path / "in" / "kilitli.pdf")
    with pytest.raises(PendingMoveError) as info:
        move_to_processed([free, locked], tmp_path / "out", "2026-11-30_x_1")
    assert isinstance(info.value, OSError)
    assert info.value.remaining == [locked] and info.value.dest is not None
    assert (info.value.dest / "serbest.png").is_file() and locked.is_file()


def test_cross_volume_copy_is_removed_when_the_original_cannot_be_deleted(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def cross_device(src: object, dst: object) -> None:
        raise OSError(errno.EXDEV, "Invalid cross-device link")

    real_unlink = os.unlink

    def unlink(path: object, *args: object, **kwargs: object) -> None:
        if Path(str(path)).parent.name == "in":
            raise PermissionError(errno.EACCES, "in use", str(path))
        real_unlink(path, *args, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(watch_folder.os, "rename", cross_device)
    monkeypatch.setattr(watch_folder.os, "unlink", unlink)
    src = _touch(tmp_path / "in" / "a.png")
    with pytest.raises(PendingMoveError) as info:
        move_to_processed([src], tmp_path / "out", "2026-11-30_x_1")
    assert src.is_file()
    assert list(info.value.dest.iterdir()) == []  # no duplicate left in islenen


def test_over_long_names_are_shortened(tmp_path: Path) -> None:
    target = tmp_path / ("x" * 300 + ".pdf")
    short = _fit_path(target, limit=len(str(tmp_path)) + 60)
    assert short.suffix == ".pdf" and len(str(short)) <= len(str(tmp_path)) + 60
    assert _fit_path(tmp_path / "kisa.png", limit=4000) == tmp_path / "kisa.png"


# --------------------------------------------------------------------------- watcher


async def test_locked_file_keeps_the_watcher_alive_and_is_moved_later(
        dirs: tuple[Path, Path], monkeypatch: pytest.MonkeyPatch) -> None:
    watch, done = dirs
    clock = Clock()
    handler = Counter()
    locks = Locks(monkeypatch, "ilan.txt")
    watcher = FolderWatcher(watch, done, handler, clock=clock)
    _touch(watch / "ilan1" / "ilan.txt")
    _touch(watch / "ilan1" / "ekran.png")
    dest = await watcher.process(await _ready(watcher, clock))
    assert dest is not None and (dest / "ekran.png").is_file() and (dest / "sonuc.txt").is_file()
    assert (watch / "ilan1" / "ilan.txt").is_file()
    assert watcher.pending_moves == 1 and watcher.status()[0] == "warn" and "ilan.txt" in watcher.status()[1]
    assert (done / PENDING_STATE_NAME).is_file()

    # Another group goes through while the move waits; the waiting file is never handed out again.
    _touch(watch / "ilan2" / "b.png")
    clock.advance(1)
    watcher.scan_once()
    clock.advance(100)
    [raw2] = watcher.scan_once()
    await watcher.process(raw2)
    assert handler.calls == [["ekran.png", "ilan.txt"], ["b.png"]]

    assert await watcher.retry_pending_moves() == 0  # backoff not due yet
    clock.advance(watch_folder.PENDING_BACKOFF_S[0] + 1)
    assert await watcher.retry_pending_moves() == 0  # still locked
    locks.release()
    clock.advance(watch_folder.PENDING_BACKOFF_S[1] + 1)
    assert await watcher.retry_pending_moves() == 1
    assert (dest / "ilan.txt").is_file() and not (watch / "ilan1").exists()
    assert watcher.pending_moves == 0 and watcher.status()[0] == "ok"
    assert not (done / PENDING_STATE_NAME).exists()
    assert len(handler.calls) == 2  # the handler (EXTRACT) never ran twice
    clock.advance(500)
    assert watcher.scan_once() == []


async def test_handler_failure_with_a_locked_file(dirs: tuple[Path, Path], monkeypatch: pytest.MonkeyPatch) -> None:
    watch, done = dirs
    clock = Clock()

    async def boom(raw: RawInput) -> ProcessResult:
        raise RuntimeError("boom")

    Locks(monkeypatch, "a.png")
    watcher = FolderWatcher(watch, done, boom, clock=clock)
    _touch(watch / "a.png")
    dest = await watcher.process(await _ready(watcher, clock))
    assert dest is not None and dest.name.startswith("2025-11-29_hata_") and (dest / "hata.txt").is_file()
    assert watcher.pending_moves == 1


async def test_unwritable_processed_folder_keeps_everything_pending(
        dirs: tuple[Path, Path], monkeypatch: pytest.MonkeyPatch) -> None:
    watch, done = dirs
    clock = Clock()
    handler = Counter()
    watcher = FolderWatcher(watch, done, handler, clock=clock)
    _touch(watch / "a.png")
    real_mkdir = Path.mkdir

    def refuse(self: Path, *args: object, **kwargs: object) -> None:
        if self.parent == done:
            raise PermissionError(errno.EACCES, "denied", str(self))
        real_mkdir(self, *args, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(Path, "mkdir", refuse)
    assert await watcher.process(await _ready(watcher, clock)) is None
    assert watcher.pending_moves == 1 and (watch / "a.png").is_file()
    monkeypatch.setattr(Path, "mkdir", real_mkdir)
    assert await watcher.retry_pending_moves(force=True) == 1
    [dest] = [p for p in done.iterdir() if p.is_dir()]
    assert sorted(p.name for p in dest.iterdir()) == ["a.png", "sonuc.txt"]  # the result file waited too
    assert handler.calls == [["a.png"]]


async def test_changed_waiting_file_becomes_new_input(dirs: tuple[Path, Path], monkeypatch: pytest.MonkeyPatch) -> None:
    watch, done = dirs
    clock = Clock()
    handler = Counter()
    Locks(monkeypatch, "a.png")
    watcher = FolderWatcher(watch, done, handler, clock=clock)
    path = _touch(watch / "a.png", b"eski")
    await watcher.process(await _ready(watcher, clock))
    path.write_bytes(b"yeni icerik")  # replaced by a new download with the same name
    await watcher.retry_pending_moves(force=True)
    assert watcher.pending_moves == 0
    watcher.scan_once()
    clock.advance(100)
    [again] = watcher.scan_once()
    assert again.files == [path]  # new content: processed as a new input


async def test_waiting_file_removed_by_the_user_is_dropped(dirs: tuple[Path, Path],
                                                           monkeypatch: pytest.MonkeyPatch) -> None:
    watch, done = dirs
    clock = Clock()
    Locks(monkeypatch, "a.png")
    watcher = FolderWatcher(watch, done, Counter(), clock=clock)
    path = _touch(watch / "a.png")
    await watcher.process(await _ready(watcher, clock))
    path.unlink()
    assert await watcher.retry_pending_moves(force=True) == 1
    assert watcher.pending_moves == 0


async def test_removed_destination_is_recreated(dirs: tuple[Path, Path], monkeypatch: pytest.MonkeyPatch) -> None:
    watch, done = dirs
    clock = Clock()
    locks = Locks(monkeypatch, "a.png")
    watcher = FolderWatcher(watch, done, Counter(), clock=clock)
    _touch(watch / "ilan" / "a.png")
    _touch(watch / "ilan" / "b.png")
    dest = await watcher.process(await _ready(watcher, clock))
    assert dest is not None
    for path in dest.iterdir():
        path.unlink()
    dest.rmdir()  # the user tidied islenen while the move was waiting
    locks.release()
    assert await watcher.retry_pending_moves(force=True) == 1
    assert (dest / "a.png").is_file() and not (watch / "ilan").exists()


async def test_pending_moves_survive_a_restart(dirs: tuple[Path, Path], monkeypatch: pytest.MonkeyPatch) -> None:
    watch, done = dirs
    clock = Clock()
    first_handler = Counter()
    locks = Locks(monkeypatch, "a.png")
    first = FolderWatcher(watch, done, first_handler, clock=clock)
    _touch(watch / "a.png")
    dest = await first.process(await _ready(first, clock))
    state = json.loads((done / PENDING_STATE_NAME).read_text(encoding="utf-8"))
    assert state[0]["files"][0][0].endswith("a.png") and state[0]["dest"] == str(dest)

    locks.release()
    second_handler = Counter()
    second = FolderWatcher(watch, done, second_handler, clock=clock)  # app restarted
    assert second.scan_once() == []
    clock.advance(100)
    assert second.scan_once() == []  # not handed out again: it was processed before the restart
    assert await second.retry_pending_moves() == 1
    assert (dest / "a.png").is_file() and second_handler.calls == []
    assert not (done / PENDING_STATE_NAME).exists()


async def test_run_survives_an_unexpected_processing_error(dirs: tuple[Path, Path]) -> None:
    watch, done = dirs
    stop = asyncio.Event()
    handled: list[str] = []

    async def handler(raw: RawInput) -> ProcessResult:
        handled.append(raw.files[0].name)
        if raw.files[0].name == "2.png":
            stop.set()
        return ProcessResult(listing_ids=[1])

    times = iter(range(1_000, 10_000_000, 100))
    watcher = FolderWatcher(watch, done, handler, poll_interval_s=0.01, clock=lambda: float(next(times)))
    real_process = watcher.process
    failures: list[int] = []

    async def flaky(raw: RawInput) -> Path | None:
        if not failures:
            failures.append(1)
            raise RuntimeError("beklenmeyen hata")
        return await real_process(raw)

    watcher.process = flaky  # type: ignore[method-assign]
    _touch(watch / "bir" / "1.png")
    task = asyncio.create_task(watcher.run(stop))
    for _ in range(300):
        if failures:
            break
        await asyncio.sleep(0.01)
    _touch(watch / "iki" / "2.png")
    await asyncio.wait_for(task, timeout=10)
    assert failures == [1] and "2.png" in handled  # the watcher kept polling after the error


@pytest.mark.skipif(sys.platform != "win32", reason="Windows sharing violation (file open in another program)")
async def test_real_windows_lock(dirs: tuple[Path, Path]) -> None:
    watch, done = dirs
    clock = Clock()
    handler = Counter()
    watcher = FolderWatcher(watch, done, handler, clock=clock)
    path = _touch(watch / "ilan" / "rapor.pdf", b"%PDF-1.4")
    raw = await _ready(watcher, clock)
    with path.open("rb"):  # a PDF reader holding the file
        dest = await watcher.process(raw)
        assert watcher.pending_moves == 1 and path.is_file()
        assert dest is not None and not (dest / "rapor.pdf").exists()  # no duplicate
    assert await watcher.retry_pending_moves(force=True) == 1
    assert (dest / "rapor.pdf").is_file() and not path.exists() and len(handler.calls) == 1
