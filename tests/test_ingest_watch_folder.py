"""Watched folder (spec 0.5): subfolder = one listing, loose files within 90 s = one listing,
processed files move to islenen/<tarih>_<etiket>_<id>/ with rapor.html."""

from __future__ import annotations

import asyncio
from datetime import date
from pathlib import Path

import pytest

from kelepir.core.enums import Channel
from kelepir.core.models import ProcessResult, RawInput
from kelepir.ingest.watch_folder import (
    FolderWatcher,
    ProcessedInfo,
    ensure_folders,
    move_to_processed,
    processed_folder_name,
)


class Clock:
    def __init__(self, start: float = 1_000.0) -> None:
        self.t = start

    def __call__(self) -> float:
        return self.t

    def advance(self, seconds: float) -> None:
        self.t += seconds


def _touch(path: Path, content: bytes = b"x") -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(content)
    return path


@pytest.fixture
def dirs(tmp_path: Path) -> tuple[Path, Path]:
    watch = tmp_path / "Kelepir" / "gelen"
    done = tmp_path / "Kelepir" / "islenen"
    ensure_folders(watch, done)
    return watch, done


async def _no_handler(raw: RawInput) -> ProcessResult:  # pragma: no cover - scanning tests only
    raise AssertionError("handler must not be called")


# --------------------------------------------------------------------------- helpers


def test_ensure_folders_creates_both(tmp_path: Path) -> None:
    watch, done = tmp_path / "a" / "gelen", tmp_path / "a" / "islenen"
    ensure_folders(watch, done)
    ensure_folders(watch, done)  # idempotent
    assert watch.is_dir() and done.is_dir()


@pytest.mark.parametrize(
    ("label", "listing_id", "expected"),
    [
        ("Corolla 1.8 Hybrid 2020", 1310352887, "2026-12-03_corolla-1-8-hybrid-2020_1310352887"),
        ("Şahin / Doğan: Ç Ü İ ı", "abc/123", "2026-12-03_sahin-dogan-c-u-i-i_abc-123"),
        ("", 7, "2026-12-03_ilan_7"),
        ("x" * 200, "a" * 80, "2026-12-03_" + "x" * 60 + "_" + "a" * 40),
    ],
)
def test_processed_folder_name(label: str, listing_id: int | str, expected: str) -> None:
    assert processed_folder_name(date(2026, 12, 3), label, listing_id) == expected


def test_move_to_processed_handles_clashes(tmp_path: Path) -> None:
    a = _touch(tmp_path / "in" / "x" / "1.png", b"a")
    b = _touch(tmp_path / "in" / "y" / "1.png", b"b")
    report = _touch(tmp_path / "analiz" / "ekspertiz.pdf", b"%PDF")
    dest = move_to_processed([a, b, tmp_path / "missing.png"], tmp_path / "out", "2026-12-03_x_1",
                             extra_files=[report])
    assert dest.name == "2026-12-03_x_1"
    assert sorted(p.name for p in dest.iterdir()) == ["1-2.png", "1.png", "ekspertiz.pdf"]
    assert not a.exists() and not b.exists() and report.exists()  # extras are copied
    again = move_to_processed([_touch(tmp_path / "in" / "z.png")], tmp_path / "out", "2026-12-03_x_1")
    assert again.name == "2026-12-03_x_1-2"


# --------------------------------------------------------------------------- scanning


def test_loose_files_within_window_form_one_listing(dirs: tuple[Path, Path]) -> None:
    watch, done = dirs
    clock = Clock()
    watcher = FolderWatcher(watch, done, _no_handler, clock=clock)
    assert watcher.scan_once() == []  # first scan: empty folder

    clock.advance(10)
    a, b = _touch(watch / "a.png"), _touch(watch / "b.png")
    assert watcher.scan_once() == []  # just arrived
    clock.advance(30)
    c = _touch(watch / "c.png")
    assert watcher.scan_once() == []  # still collecting (c is 30 s after a/b)
    clock.advance(150)
    d = _touch(watch / "d.png")  # 150 s after c -> next listing
    [first] = watcher.scan_once()
    assert first.files == [a, b, c]
    assert first.channel is Channel.WATCH_FOLDER
    assert watcher.scan_once() == []  # claimed group is not handed out twice; d not quiet yet
    clock.advance(91)
    [second] = watcher.scan_once()
    assert second.files == [d]
    assert first.received_at < second.received_at


def test_subfolder_is_one_listing_after_settling(dirs: tuple[Path, Path]) -> None:
    watch, done = dirs
    clock = Clock()
    watcher = FolderWatcher(watch, done, _no_handler, clock=clock)
    watcher.scan_once()
    files = [_touch(watch / "corolla" / n) for n in ("1.png", "2.png", "alt/3.pdf")]
    _touch(watch / "corolla" / "desktop.ini")
    clock.advance(5)
    assert watcher.scan_once() == []
    clock.advance(5)
    assert watcher.scan_once() == []  # stable but not yet 15 s quiet
    clock.advance(10)
    [raw] = watcher.scan_once()
    assert sorted(raw.files) == sorted(files)
    assert all(p.name != "desktop.ini" for p in raw.files)


def test_files_present_at_startup_use_their_timestamps(dirs: tuple[Path, Path]) -> None:
    import os

    watch, done = dirs
    old = _touch(watch / "eski.png")
    newer = _touch(watch / "yeni.png")
    os.utime(old, (500.0, 500.0))
    os.utime(newer, (800.0, 800.0))  # 300 s apart -> two listings
    clock = Clock(2_000.0)
    watcher = FolderWatcher(watch, done, _no_handler, clock=clock)
    assert watcher.scan_once() == []  # first sighting: not yet known to be stable
    clock.advance(5)
    groups = watcher.scan_once()
    assert [g.files for g in groups] == [[old], [newer]]


def test_partial_download_blocks_loose_groups(dirs: tuple[Path, Path]) -> None:
    watch, done = dirs
    clock = Clock()
    watcher = FolderWatcher(watch, done, _no_handler, clock=clock)
    watcher.scan_once()
    a = _touch(watch / "a.png")
    partial = _touch(watch / "b.pdf.crdownload")
    clock.advance(5)
    watcher.scan_once()
    clock.advance(120)
    assert watcher.scan_once() == []  # download still running
    partial.rename(watch / "b.pdf")
    clock.advance(5)
    assert watcher.scan_once() == []  # b.pdf just appeared and joins a's group
    clock.advance(95)
    [raw] = watcher.scan_once()
    assert raw.files == [a, watch / "b.pdf"]


def test_changing_file_waits_until_stable(dirs: tuple[Path, Path]) -> None:
    watch, done = dirs
    clock = Clock()
    watcher = FolderWatcher(watch, done, _no_handler, group_window_s=10, clock=clock)
    watcher.scan_once()
    f = _touch(watch / "a.png", b"1")
    clock.advance(1)
    watcher.scan_once()
    clock.advance(20)
    f.write_bytes(b"12345")  # still being written
    assert watcher.scan_once() == []
    clock.advance(1)
    [raw] = watcher.scan_once()
    assert raw.files == [f]


def test_processed_dir_inside_watch_dir_is_ignored(tmp_path: Path) -> None:
    watch = tmp_path / "gelen"
    done = watch / "islenen"
    ensure_folders(watch, done)
    _touch(done / "2026-12-01_x_1" / "1.png")
    clock = Clock()
    watcher = FolderWatcher(watch, done, _no_handler, clock=clock)
    watcher.scan_once()
    clock.advance(100)
    assert watcher.scan_once() == []


def test_missing_watch_dir_is_not_an_error(tmp_path: Path) -> None:
    watcher = FolderWatcher(tmp_path / "yok", tmp_path / "islenen", _no_handler)
    assert watcher.scan_once() == []


# --------------------------------------------------------------------------- processing


async def _ready_group(watcher: FolderWatcher, clock: Clock) -> RawInput:
    watcher.scan_once()
    clock.advance(100)
    [raw] = watcher.scan_once()
    return raw


async def test_process_moves_files_and_writes_report(dirs: tuple[Path, Path]) -> None:
    watch, done = dirs
    clock = Clock(1_764_400_000.0)  # 2025-11-29 (Istanbul)
    seen: list[RawInput] = []

    async def handler(raw: RawInput) -> ProcessResult:
        seen.append(raw)
        return ProcessResult(listing_ids=[42], messages=["✅ ALINIR · Corolla"])

    async def provider(raw: RawInput, result: ProcessResult) -> ProcessedInfo:
        return ProcessedInfo(label="Corolla 1.8 Hybrid 2020", listing_id=1310352887,
                             report_html="<html><body>rapor</body></html>")

    watcher = FolderWatcher(watch, done, handler, report_provider=provider, clock=clock)
    files = [_touch(watch / "ilan" / "1.png"), _touch(watch / "ilan" / "rapor.pdf")]
    raw = await _ready_group(watcher, clock)
    dest = await watcher.process(raw)
    assert seen == [raw]
    assert dest is not None and dest.parent == done
    assert dest.name == "2025-11-29_corolla-1-8-hybrid-2020_1310352887"
    assert sorted(p.name for p in dest.iterdir()) == ["1.png", "rapor.html", "rapor.pdf", "sonuc.txt"]
    assert (dest / "rapor.html").read_text(encoding="utf-8").startswith("<html>")
    assert "ALINIR" in (dest / "sonuc.txt").read_text(encoding="utf-8")
    assert not any(f.exists() for f in files)
    assert not (watch / "ilan").exists()  # emptied subfolder removed


async def test_process_without_provider_uses_listing_id(dirs: tuple[Path, Path]) -> None:
    watch, done = dirs
    clock = Clock(1_764_400_000.0)

    async def handler(raw: RawInput) -> ProcessResult:
        return ProcessResult(listing_ids=[7])

    watcher = FolderWatcher(watch, done, handler, clock=clock)
    _touch(watch / "a.png")
    dest = await watcher.process(await _ready_group(watcher, clock))
    assert dest is not None and dest.name == "2025-11-29_ilan_7"
    assert [p.name for p in dest.iterdir()] == ["a.png"]


async def test_handler_failure_moves_files_to_error_folder(dirs: tuple[Path, Path]) -> None:
    watch, done = dirs
    clock = Clock(1_764_400_000.0)

    async def handler(raw: RawInput) -> ProcessResult:
        raise RuntimeError("boom")

    watcher = FolderWatcher(watch, done, handler, clock=clock)
    _touch(watch / "a.png")
    dest = await watcher.process(await _ready_group(watcher, clock))
    assert dest is not None and dest.name.startswith("2025-11-29_hata_")
    assert "geri taşı" in (dest / "hata.txt").read_text(encoding="utf-8")
    assert not (watch / "a.png").exists()
    clock.advance(200)
    assert watcher.scan_once() == []


async def test_run_creates_folders_and_processes(tmp_path: Path) -> None:
    watch = tmp_path / "Downloads" / "Kelepir" / "gelen"
    done = tmp_path / "Downloads" / "Kelepir" / "islenen"
    stop = asyncio.Event()
    handled: list[RawInput] = []

    async def handler(raw: RawInput) -> ProcessResult:
        handled.append(raw)
        stop.set()
        return ProcessResult(listing_ids=[1])

    times = iter(range(1_000, 1_000_000, 100))
    watcher = FolderWatcher(watch, done, handler, poll_interval_s=0.01, clock=lambda: float(next(times)))
    task = asyncio.create_task(watcher.run(stop))
    for _ in range(100):
        if watch.is_dir():
            break
        await asyncio.sleep(0.01)
    assert watch.is_dir() and done.is_dir()  # created on first run
    _touch(watch / "ekran.png")
    await asyncio.wait_for(task, timeout=10)
    assert [r.files[0].name for r in handled] == ["ekran.png"]
    assert not (watch / "ekran.png").exists()
    assert len(list(done.iterdir())) == 1
