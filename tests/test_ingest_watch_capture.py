"""Folder watcher + Chrome extension captures (extension/FORMAT.md watcher rules 1-4)."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from kelepir.core.enums import Channel, ListingSource
from kelepir.core.models import ProcessResult, RawInput
from kelepir.ingest import watch_folder
from kelepir.ingest.capture import CAPTURE_SCHEMA
from kelepir.ingest.watch_folder import CAPTURE_FALLBACK_S, FolderWatcher, ensure_folders

URL = "https://www.sahibinden.com/ilan/vasita-otomobil-toyota-corolla-1-8-hybrid-dream-1310352887/detay"
CAPTURE = "20261129-213005_sahibinden_1310352887"
PAGE = (f"URL: {URL}\nBaşlık: Corolla\nYakalama zamanı: 2026-11-29T21:30:05+03:00\nKullanıcı notu: -\n"
        "Site: sahibinden\nİlan no: 1310352887\n\n--- SAYFA METNİ ---\nToyota Corolla\n1.199.000 TL\n\n"
        "--- HASAR ŞEMASI (sayfa kodundan) ---\nÖn Tampon: Orijinal\nMotor Kaputu: Orijinal\nTavan: Orijinal\n")


class Clock:
    def __init__(self, start: float = 1_764_400_000.0) -> None:
        self.t = start

    def __call__(self) -> float:
        return self.t

    def advance(self, seconds: float) -> None:
        self.t += seconds


def _meta(**overrides: object) -> str:
    data: dict[str, object] = {"schema": CAPTURE_SCHEMA, "capture_id": CAPTURE, "url": URL, "site": "sahibinden",
                               "listing_id": "1310352887", "note": "satıcı kaput orijinal dedi",
                               "report_links": [], "errors": ["ekspertiz-2.pdf indirilemedi: zaman aşımı (TIMEOUT)"]}
    data.update(overrides)
    return json.dumps(data, ensure_ascii=False)


@pytest.fixture
def dirs(tmp_path: Path) -> tuple[Path, Path]:
    watch, done = tmp_path / "gelen", tmp_path / "islenen"
    ensure_folders(watch, done)
    return watch, done


def _capture(watch: Path, *, meta: str | None = None, partial: bool = False, name: str = CAPTURE) -> Path:
    folder = watch / name
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "sayfa.txt").write_text(PAGE, encoding="utf-8")
    (folder / "ekran-01.jpg").write_bytes(b"\xff\xd8\xff\xe0jpeg-1")
    (folder / "ekran-02.jpg").write_bytes(b"\xff\xd8\xff\xe0jpeg-2")
    (folder / "ekspertiz-1.pdf").write_bytes(b"%PDF-1.4 rapor")
    if partial:
        (folder / "ekspertiz-2.pdf.crdownload").write_bytes(b"%PDF-1.4 yar")
    if meta is not None:
        (folder / "meta.json").write_text(meta, encoding="utf-8")
    return folder


async def _never(raw: RawInput) -> ProcessResult:  # pragma: no cover - scanning tests only
    raise AssertionError("handler must not be called")


def test_capture_with_meta_is_one_raw_input_and_ignores_leftover_partials(dirs: tuple[Path, Path]) -> None:
    watch, done = dirs
    clock = Clock()
    watcher = FolderWatcher(watch, done, _never, clock=clock)
    watcher.scan_once()
    folder = _capture(watch, meta=_meta(), partial=True)  # Chrome gave up on ekspertiz-2 (FORMAT.md rule 1)
    assert watcher.scan_once() == []  # just appeared: one stable poll first
    clock.advance(5)
    [raw] = watcher.scan_once()  # no 15 s wait: meta.json is the completion marker
    assert [p.name for p in raw.files] == ["sayfa.txt", "ekran-01.jpg", "ekran-02.jpg", "ekspertiz-1.pdf"]
    assert raw.text == PAGE and raw.note == "satıcı kaput orijinal dedi"
    assert raw.links[0] == URL and raw.source is ListingSource.SAHIBINDEN and raw.channel is Channel.WATCH_FOLDER
    assert all(p.parent == folder for p in raw.files)
    clock.advance(100)
    assert watcher.scan_once() == []  # handed out once


def test_capture_is_never_handed_out_on_the_quiet_rule_alone(dirs: tuple[Path, Path]) -> None:
    watch, done = dirs
    clock = Clock()
    watcher = FolderWatcher(watch, done, _never, clock=clock)
    watcher.scan_once()
    folder = _capture(watch)  # PDFs may still be on their way (up to 90 s each, no file on disk)
    for _ in range(int(CAPTURE_FALLBACK_S // 30) - 1):
        clock.advance(30)
        assert watcher.scan_once() == []
    (folder / "meta.json").write_text(_meta(errors=[]), encoding="utf-8")
    clock.advance(5)
    assert watcher.scan_once() == []  # meta.json just arrived
    clock.advance(5)
    [raw] = watcher.scan_once()
    assert len(raw.files) == 4


def test_capture_without_meta_falls_back_after_a_long_quiet_period(dirs: tuple[Path, Path]) -> None:
    watch, done = dirs
    clock = Clock()
    watcher = FolderWatcher(watch, done, _never, clock=clock)
    watcher.scan_once()
    _capture(watch, name="20261129-220000_arabam_45710672")
    watcher.scan_once()
    clock.advance(CAPTURE_FALLBACK_S - 10)
    assert watcher.scan_once() == []
    clock.advance(20)
    [raw] = watcher.scan_once()
    assert [p.name for p in raw.files][0] == "sayfa.txt" and raw.links == [URL]  # from the sayfa.txt header
    group = next(iter(watcher._groups.values()))
    assert group.warnings and "meta.json yok" in group.warnings[0]


def test_capture_with_a_partial_download_and_no_meta_waits(dirs: tuple[Path, Path]) -> None:
    watch, done = dirs
    clock = Clock()
    watcher = FolderWatcher(watch, done, _never, clock=clock)
    watcher.scan_once()
    _capture(watch, partial=True)
    for _ in range(4):
        clock.advance(CAPTURE_FALLBACK_S)
        assert watcher.scan_once() == []


def test_invalid_meta_is_treated_like_a_missing_one(dirs: tuple[Path, Path]) -> None:
    watch, done = dirs
    clock = Clock()
    watcher = FolderWatcher(watch, done, _never, clock=clock)
    watcher.scan_once()
    _capture(watch, meta=json.dumps({"schema": "baska/1"}))
    clock.advance(30)
    assert watcher.scan_once() == []
    clock.advance(CAPTURE_FALLBACK_S)
    [raw] = watcher.scan_once()
    assert "meta.json" not in [p.name for p in raw.files]
    assert "okunamadı" in next(iter(watcher._groups.values())).warnings[0]


def test_user_folder_keeps_the_quiet_rule(dirs: tuple[Path, Path]) -> None:
    watch, done = dirs
    clock = Clock()
    watcher = FolderWatcher(watch, done, _never, clock=clock)
    watcher.scan_once()
    (watch / "corolla").mkdir()
    (watch / "corolla" / "Ekran görüntüsü (1).png").write_bytes(b"\x89PNG\r\n\x1a\nx")
    watcher.scan_once()
    clock.advance(20)
    assert len(watcher.scan_once()) == 1


async def test_processing_moves_meta_and_drops_the_leftover_partial(dirs: tuple[Path, Path]) -> None:
    watch, done = dirs
    clock = Clock()
    seen: list[RawInput] = []

    async def handler(raw: RawInput) -> ProcessResult:
        seen.append(raw)
        return ProcessResult(listing_ids=[7], messages=["❌ ALINMAZ · Corolla"])

    watcher = FolderWatcher(watch, done, handler, clock=clock)
    watcher.scan_once()
    folder = _capture(watch, meta=_meta(), partial=True)
    watcher.scan_once()
    clock.advance(5)
    [raw] = watcher.scan_once()
    dest = await watcher.process(raw)
    assert dest is not None and len(seen) == 1
    assert sorted(p.name for p in dest.iterdir()) == [
        "ekran-01.jpg", "ekran-02.jpg", "ekspertiz-1.pdf", "meta.json", "sayfa.txt", "sonuc.txt"]
    result = (dest / "sonuc.txt").read_text(encoding="utf-8")
    assert "ALINMAZ" in result and "Eklenti uyarısı: ekspertiz-2.pdf indirilemedi" in result
    assert not folder.exists()  # the interrupted download's leftover went with the folder


async def test_meta_arriving_after_the_fallback_is_moved_without_a_second_analysis(dirs: tuple[Path, Path]) -> None:
    watch, done = dirs
    clock = Clock()
    calls: list[RawInput] = []

    async def handler(raw: RawInput) -> ProcessResult:
        calls.append(raw)
        return ProcessResult(listing_ids=[9])

    watcher = FolderWatcher(watch, done, handler, clock=clock)
    watcher.scan_once()
    folder = _capture(watch)
    watcher.scan_once()
    clock.advance(CAPTURE_FALLBACK_S + 1)
    [raw] = watcher.scan_once()
    dest = await watcher.process(raw)
    assert dest is not None and not folder.exists()
    folder.mkdir()  # Chrome writes the late completion marker
    (folder / "meta.json").write_text(_meta(), encoding="utf-8")
    watcher.scan_once()
    clock.advance(5)
    assert watcher.scan_once() == []
    assert await watcher.retry_pending_moves() == 1
    assert len(calls) == 1  # never analysed twice
    assert (dest / "meta.json").is_file() and not folder.exists()


def test_capture_fallback_is_at_least_two_minutes() -> None:
    assert watch_folder.CAPTURE_FALLBACK_S >= 120  # FORMAT.md watcher rule 2
