"""Folder watcher + Gözcü files (extension 1.2, decisions.md U12): status files are ready without
meta.json, loose status files skip the 90 s grouping, Gözcü output goes to its own day folder
(the app passes data/raw/gozcu) and never to the user's islenen folder."""

from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path

import pytest

from kelepir.core.models import ProcessResult, RawInput
from kelepir.core.timeutil import tr_tz
from kelepir.ingest.capture import CAPTURE_SCHEMA
from kelepir.ingest.watch_folder import CAPTURE_FALLBACK_S, FolderWatcher, ensure_folders, _PendingMove

START = 1_764_527_400.0  # 2026-11-30 21:30 (Istanbul)
ROW = ("https://www.sahibinden.com/ilan/vasita-otomobil-toyota-corolla-1-8-hybrid-dream-1310352801/detay | "
       "Toyota Corolla 1.8 Hybrid Dream | 990.000 TL | 2020 | 85.000 km | Beyaz | Konya / Selçuklu | Bugün | -")
STATUS = {"zaman": "2026-11-30T21:30:05+03:00", "sekmeler": [{"site": "sahibinden", "durum": "izleniyor"}]}


class Clock:
    def __init__(self, start: float = START) -> None:
        self.t = start

    def __call__(self) -> float:
        return self.t

    def advance(self, seconds: float) -> None:
        self.t += seconds


def _page(*, gozcu: bool = True) -> str:
    header = ["URL: https://www.sahibinden.com/toyota-corolla?sorting=date_desc", "Başlık: Corolla",
              "Yakalama zamanı: 2026-11-30T21:30:05+03:00", "Kullanıcı notu: -", "Site: sahibinden", "İlan no: -",
              "Sayfa türü: liste"]
    if gozcu:
        header.append("Gözcü: evet")
    return ("\n".join(header) + "\n\n--- SAYFA METNİ ---\nsonuç\n\n--- LİSTE SATIRLARI ---\n"
            "# url | başlık | fiyat | yıl | km | renk | il / ilçe | ilan tarihi | kimden\n" + ROW + "\n")


def _meta(capture: str) -> str:
    return json.dumps({"schema": CAPTURE_SCHEMA, "capture_id": capture,
                       "url": "https://www.sahibinden.com/toyota-corolla?sorting=date_desc", "site": "sahibinden",
                       "listing_id": None, "note": "", "report_links": [], "errors": []}, ensure_ascii=False)


def _list_capture(watch: Path, name: str = "20261130-213005_sahibinden", *, gozcu: bool = True) -> Path:
    folder = watch / name
    folder.mkdir(parents=True)
    (folder / "sayfa.txt").write_text(_page(gozcu=gozcu), encoding="utf-8")
    (folder / "ekran-01.jpg").write_bytes(b"\xff\xd8\xff\xe0jpeg")
    (folder / "foto-1310352801.jpg").write_bytes(b"\xff\xd8\xff\xe0foto")
    (folder / "rows.json").write_text(json.dumps([{"url": ROW.split(" | ")[0], "foto": "foto-1310352801.jpg"}]),
                                      encoding="utf-8")
    (folder / "meta.json").write_text(_meta(name), encoding="utf-8")
    return folder


@pytest.fixture
def dirs(tmp_path: Path) -> tuple[Path, Path, Path]:
    watch, done, gozcu = tmp_path / "gelen", tmp_path / "islenen", tmp_path / "data" / "raw" / "gozcu"
    ensure_folders(watch, done)
    return watch, done, gozcu


async def _ok(raw: RawInput) -> ProcessResult:
    return ProcessResult(messages=["Gözcü (sahibinden.com): 1 satır — 1 yeni."])


def test_a_status_folder_needs_no_meta_and_no_fallback_wait(dirs: tuple[Path, Path, Path]) -> None:
    watch, done, gozcu = dirs
    clock = Clock()
    watcher = FolderWatcher(watch, done, _ok, clock=clock, gozcu_dir=gozcu)
    watcher.scan_once()
    folder = watch / "20261130-213010_gozcu-durum"
    folder.mkdir()
    (folder / "gozcu-durum.json").write_text(json.dumps(STATUS), encoding="utf-8")
    assert watcher.scan_once() == []  # one stable poll first
    clock.advance(5)
    [raw] = watcher.scan_once()
    assert [p.name for p in raw.files] == ["gozcu-durum.json"] and raw.text is None and raw.links == []
    group = next(iter(watcher._groups.values()))
    assert group.gozcu == "durum" and group.warnings == []  # no 'meta.json yok' warning for a status file


def test_an_incomplete_status_file_waits_for_the_fallback(dirs: tuple[Path, Path, Path]) -> None:
    watch, done, gozcu = dirs
    clock = Clock()
    watcher = FolderWatcher(watch, done, _ok, clock=clock, gozcu_dir=gozcu)
    watcher.scan_once()
    folder = watch / "20261130-213010_gozcu-durum"
    folder.mkdir()
    (folder / "gozcu-durum.json").write_text('{"sekmeler": [', encoding="utf-8")
    watcher.scan_once()
    clock.advance(30)
    assert watcher.scan_once() == []
    clock.advance(CAPTURE_FALLBACK_S)
    assert len(watcher.scan_once()) == 1  # processed as is (the pipeline reports it as unreadable)


def test_a_loose_status_file_is_handed_out_alone_without_the_group_window(dirs: tuple[Path, Path, Path]) -> None:
    watch, done, gozcu = dirs
    clock = Clock()
    watcher = FolderWatcher(watch, done, _ok, clock=clock, gozcu_dir=gozcu)
    watcher.scan_once()
    (watch / "gozcu-durum-20261130-213010.json").write_text(json.dumps(STATUS), encoding="utf-8")
    (watch / "Ekran görüntüsü.png").write_bytes(b"\x89PNG\r\n\x1a\nx")
    watcher.scan_once()
    clock.advance(5)
    [raw] = watcher.scan_once()  # the screenshot keeps waiting for its 90 s window
    assert [p.name for p in raw.files] == ["gozcu-durum-20261130-213010.json"]
    assert next(iter(watcher._groups.values())).gozcu == "durum"
    clock.advance(100)
    [screenshot] = watcher.scan_once()
    assert [p.name for p in screenshot.files] == ["Ekran görüntüsü.png"]


async def test_a_gozcu_list_capture_goes_to_the_gozcu_day_folder(dirs: tuple[Path, Path, Path]) -> None:
    watch, done, gozcu = dirs
    clock = Clock()
    seen: list[RawInput] = []

    async def handler(raw: RawInput) -> ProcessResult:
        seen.append(raw)
        return ProcessResult(listing_ids=[1], messages=["Gözcü (sahibinden.com): 1 satır — 1 yeni."])

    watcher = FolderWatcher(watch, done, handler, clock=clock, gozcu_dir=gozcu)
    watcher.scan_once()
    folder = _list_capture(watch)
    watcher.scan_once()
    clock.advance(5)
    [raw] = watcher.scan_once()
    assert next(iter(watcher._groups.values())).gozcu == "liste"
    assert {"sayfa.txt", "foto-1310352801.jpg", "rows.json"} <= {p.name for p in raw.files}
    dest = await watcher.process(raw)
    day = datetime.fromtimestamp(START, tr_tz()).date().isoformat()
    assert dest is not None and dest.parent == gozcu / day
    assert dest.name == f"{day}_gozcu-liste-sahibinden_20261130-213005"
    assert "sonuc.txt" in {p.name for p in dest.iterdir()} and "rapor.html" not in {p.name for p in dest.iterdir()}
    assert not folder.exists() and list(done.iterdir()) == []  # islenen untouched
    assert len(seen) == 1


async def test_a_users_own_list_capture_still_goes_to_islenen(dirs: tuple[Path, Path, Path]) -> None:
    watch, done, gozcu = dirs
    clock = Clock()
    watcher = FolderWatcher(watch, done, _ok, clock=clock, gozcu_dir=gozcu)
    watcher.scan_once()
    _list_capture(watch, gozcu=False)
    watcher.scan_once()
    clock.advance(5)
    [raw] = watcher.scan_once()
    dest = await watcher.process(raw)
    assert dest is not None and dest.parent == done and "liste-sahibinden" in dest.name
    assert not gozcu.exists()


async def test_a_failing_gozcu_group_never_lands_in_islenen(dirs: tuple[Path, Path, Path]) -> None:
    watch, done, gozcu = dirs
    clock = Clock()

    async def broken(raw: RawInput) -> ProcessResult:
        raise RuntimeError("bozuk")

    watcher = FolderWatcher(watch, done, broken, clock=clock, gozcu_dir=gozcu)
    watcher.scan_once()
    (watch / "gozcu-durum.json").write_text(json.dumps(STATUS), encoding="utf-8")
    watcher.scan_once()
    clock.advance(5)
    [raw] = watcher.scan_once()
    dest = await watcher.process(raw)
    assert dest is not None and gozcu in dest.parents and "hata" in dest.name
    assert (dest / "hata.txt").is_file() and list(done.iterdir()) == []


def test_default_gozcu_folder_is_inside_the_processed_folder(dirs: tuple[Path, Path, Path]) -> None:
    watch, done, _gozcu = dirs
    watcher = FolderWatcher(watch, done, _ok)
    assert watcher.gozcu_dir == done / "gozcu"


async def test_a_pending_gozcu_move_keeps_its_destination_across_a_restart(dirs: tuple[Path, Path, Path]) -> None:
    watch, done, gozcu = dirs
    pending = _PendingMove(key="k", files=[(watch / "gozcu-durum.json", 10, 1)], dest_name="2026-11-30_gozcu-durum_x",
                           dest_root=gozcu / "2026-11-30")
    again = _PendingMove.from_json(json.loads(json.dumps(pending.to_json())))
    assert again.dest_root == gozcu / "2026-11-30"
    assert _PendingMove.from_json({**pending.to_json(), "dest_root": None}).dest_root is None
    # retry creates the folder under the stored root
    (watch / "gozcu-durum.json").write_text(json.dumps(STATUS), encoding="utf-8")
    stat = (watch / "gozcu-durum.json").stat()
    real = _PendingMove(key="k2", files=[(watch / "gozcu-durum.json", stat.st_size, stat.st_mtime_ns)],
                        dest_name="2026-11-30_gozcu-durum_x", dest_root=gozcu / "2026-11-30")
    watcher = FolderWatcher(watch, done, _ok, gozcu_dir=gozcu)
    watcher._state_loaded = True
    watcher._pending[real.key] = real
    assert await watcher.retry_pending_moves(force=True) == 1
    assert (gozcu / "2026-11-30" / "2026-11-30_gozcu-durum_x" / "gozcu-durum.json").is_file()
