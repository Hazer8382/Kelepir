"""Backups (VACUUM INTO + gzip, keep N) and retention pruning."""

from __future__ import annotations

import gzip
import os
import shutil
import sqlite3
import time
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from kelepir.core.timeutil import tr_tz
from kelepir.db import repo
from kelepir.db.connection import Database
from kelepir.ops.backup import (
    backup_now,
    list_backups,
    nightly_backup,
    prune_backups,
    prune_retention,
    prune_source_copies,
    stored_at,
)


async def test_backup_now_creates_a_valid_gzip_copy(db: Database, tmp_path: Path) -> None:
    await db.execute("INSERT INTO app_state (key, value_json, updated_at) VALUES ('k', '42', 't')")
    backups = tmp_path / "backups_out"
    path = backup_now(db.path, backups)
    assert path.name.startswith("kelepir_nightly_") and path.suffix == ".gz"
    assert list(backups.glob("*.db")) == []  # the uncompressed copy is removed
    restored = tmp_path / "restored.db"
    with gzip.open(path, "rb") as src:
        restored.write_bytes(src.read())
    conn = sqlite3.connect(restored)
    try:
        assert conn.execute("SELECT value_json FROM app_state WHERE key = 'k'").fetchone()[0] == "42"
        assert conn.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
    finally:
        conn.close()


def test_prune_backups_keeps_newest(tmp_path: Path) -> None:
    names = [f"kelepir_nightly_202612{day:02d}-033000-000000.db.gz" for day in range(1, 21)]
    for name in names:
        (tmp_path / name).write_bytes(b"x")
    (tmp_path / "kelepir_pre-migrate-v1-to-v2_20261201-000000-000000.db").write_bytes(b"y")
    deleted = prune_backups(tmp_path, keep=14)
    assert len(deleted) == 6
    remaining = [p.name for p in list_backups(tmp_path)]
    assert remaining == sorted(names, reverse=True)[:14]
    assert (tmp_path / "kelepir_pre-migrate-v1-to-v2_20261201-000000-000000.db").exists()
    assert prune_backups(tmp_path / "missing") == []


def _age(path: Path, days: float) -> None:
    stamp = time.time() - days * 86400
    os.utime(path, (stamp, stamp))


def _mtime(path: Path) -> float:
    return path.lstat().st_mtime


def test_prune_retention(tmp_path: Path) -> None:
    analiz, raw = tmp_path / "analiz", tmp_path / "raw"
    old, starred, fresh = analiz / "11", analiz / "12_extract", analiz / "13"
    for folder in (old, starred, fresh):
        folder.mkdir(parents=True)
        (folder / "a.png").write_bytes(b"x")
    for folder in (old, starred):
        _age(folder / "a.png", 40)
        _age(folder, 40)
    raw_old = raw / "telegram" / "20261001" / "x.jpg"
    raw_new = raw / "panel" / "new.pdf"
    raw_old.parent.mkdir(parents=True)
    raw_new.parent.mkdir(parents=True)
    raw_old.write_bytes(b"x")
    raw_new.write_bytes(b"y")
    _age(raw_old, 20)
    now = datetime.now(tr_tz())
    # ages are faked with os.utime, so judge files by their mtime here (default: storage time)
    deleted = prune_retention(analiz, raw, analiz_days=30, raw_days=14, keep_ids={12}, now=now, stamp=_mtime)
    assert deleted == 2
    assert not old.exists() and starred.exists() and fresh.exists()
    assert not raw_old.exists() and not raw_old.parent.exists() and raw_new.exists()
    assert prune_retention(tmp_path / "x", tmp_path / "y", analiz_days=1, raw_days=1, keep_ids=set(),
                           now=now + timedelta(days=1)) == 0


def test_raw_copies_in_kaynak_go_after_14_days_even_for_tracked_listings(tmp_path: Path) -> None:
    """KVKK (spec 1.6 / 9, decision D7): original page copies are raw documents."""
    analiz, raw = tmp_path / "analiz", tmp_path / "raw"
    tracked = analiz / "12" / "20261101-120000"
    old_page = tracked / "kaynak" / "01_ilan.pdf"
    old_html = tracked / "kaynak" / "alt" / "02_sayfa.html"
    tile = tracked / "01_ilan_p1.png"  # derived material stays with the (tracked) analysis
    text = tracked / "metin.txt"
    fresh = analiz / "13" / "20261128-090000" / "kaynak" / "03_foto.png"
    leftover = analiz / "_gelen_20261105-101010_abc123" / "kaynak" / "04_foto.jpg"
    for path in (old_page, old_html, tile, text, fresh, leftover):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"x")
    ages = {old_page: 20, old_html: 15, leftover: 25, tile: 20, text: 20, fresh: 2}
    now = datetime.now(tr_tz())
    stamps = {p.resolve(): now.timestamp() - days * 86400 for p, days in ages.items()}

    def stamp(path: Path) -> float:
        return stamps.get(path.resolve(), now.timestamp())

    deleted = prune_retention(analiz, raw, analiz_days=30, raw_days=14, keep_ids={12, 13}, now=now, stamp=stamp)
    assert deleted == 3
    assert not old_page.exists() and not old_html.exists() and not leftover.exists()
    assert not (tracked / "kaynak").exists() and not leftover.parent.exists()  # empty kaynak folders removed
    assert tile.exists() and text.exists() and fresh.exists()
    assert prune_source_copies(tmp_path / "yok", cutoff=now.timestamp()) == 0


def test_pruning_kaynak_does_not_postpone_the_folder_expiry(tmp_path: Path) -> None:
    analiz, raw = tmp_path / "analiz", tmp_path / "raw"
    tile = analiz / "15" / "20261110" / "01_p1.png"
    page = analiz / "15" / "20261110" / "kaynak" / "01_ilan.pdf"
    for path in (tile, page):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"x")
    start = datetime.now(tr_tz())
    stored = {tile.resolve(): (start - timedelta(days=20)).timestamp(), page.resolve(): (start - timedelta(days=20)).timestamp()}

    def stamp(path: Path) -> float:
        return stored.get(path.resolve(), start.timestamp())

    assert prune_retention(analiz, raw, analiz_days=30, raw_days=14, keep_ids=set(), now=start, stamp=stamp) == 1
    assert not page.exists() and tile.exists()  # the deletion touched the folder's mtime ...
    later = start + timedelta(days=11)  # ... but the folder still expires 30 days after its files
    assert prune_retention(analiz, raw, analiz_days=30, raw_days=14, keep_ids=set(), now=later, stamp=stamp) == 1
    assert not (analiz / "15").exists()


def test_a_fresh_copy_of_an_old_file_is_kept(tmp_path: Path) -> None:
    """Copies keep the source's mtime (shutil.copy2): the storage time must be used, not the mtime."""
    source = tmp_path / "Downloads" / "ekran.png"
    source.parent.mkdir()
    source.write_bytes(b"x")
    _age(source, 40)
    copy = tmp_path / "analiz" / "12" / "s" / "kaynak" / "01_ekran.png"
    copy.parent.mkdir(parents=True)
    shutil.copy2(source, copy)
    assert copy.stat().st_mtime < time.time() - 39 * 86400  # mtime came along with the copy
    assert stored_at(copy) > time.time() - 3600
    now = datetime.now(tr_tz())
    assert prune_retention(tmp_path / "analiz", tmp_path / "raw", analiz_days=30, raw_days=14, keep_ids=set(),
                           now=now) == 0
    assert copy.exists()


def _stored(path: Path, days: float) -> None:
    """Make a file look stored ``days`` ago for every stamp (Windows ctime cannot be set: patch)."""
    _age(path, days)


async def test_startup_cleanup_removes_old_kaynak_originals_once_a_day(db: Database, settings: Any,
                                                                      paths: Any, monkeypatch: Any) -> None:
    """D7: the kaynak/ copies of older versions go after 14 days at app start, tracked or not; the
    user's Downloads/Kelepir/islenen folder is never touched."""
    from helpers_ui import make_ctx

    from kelepir.ops import backup as backup_mod

    monkeypatch.setattr(backup_mod, "stored_at", _mtime)  # ages are faked with os.utime
    old_copy = paths.analiz_dir / "12" / "20261101-120000" / "kaynak" / "01_ilan.pdf"
    leftover = paths.analiz_dir / "_gelen_20261101-101010_abc" / "kaynak" / "02.jpg"
    fresh_copy = paths.analiz_dir / "13" / "20261129-090000" / "kaynak" / "03.png"
    derived = paths.analiz_dir / "12" / "20261101-120000" / "01_ilan_p1.png"
    old_raw = paths.raw_dir / "girdi" / "20261101" / "x.html"
    islenen = paths.processed_dir / "2026-11-01_clio_12" / "01_ilan.pdf"
    for path in (old_copy, leftover, fresh_copy, derived, old_raw, islenen):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"x")
    for path in (old_copy, leftover, old_raw, islenen, derived):
        _stored(path, 20)
    ctx = make_ctx(db, settings, paths)
    deleted = await backup_mod.run_startup_cleanup(ctx)
    assert deleted == 3
    assert not old_copy.exists() and not leftover.exists() and not old_raw.exists()
    assert fresh_copy.exists() and derived.exists()  # derived material follows the 30-day analysis rule
    assert islenen.exists()  # never pruned automatically (decided 2026-11-30)
    state = await repo.get_state(db, backup_mod.STATE_STARTUP_CLEANUP)
    assert state["deleted"] == 3 and state["day"] == datetime.now(tr_tz()).date().isoformat()
    assert await backup_mod.run_startup_cleanup(ctx) is None  # once per day


def test_user_folders_are_never_pruned(tmp_path: Path) -> None:
    from kelepir.ops.backup import user_folder_conflict

    downloads = tmp_path / "Downloads" / "Kelepir"
    assert user_folder_conflict([tmp_path / "data" / "analiz"], [downloads / "islenen", downloads / "gelen"]) is False
    assert user_folder_conflict([downloads / "islenen" / "analiz"], [downloads / "islenen"]) is True
    assert user_folder_conflict([tmp_path], [downloads / "islenen"]) is True  # a data folder above it


async def test_startup_cleanup_refuses_a_data_folder_inside_downloads(db: Database, settings: Any, paths: Any) -> None:
    from helpers_ui import make_config, make_ctx

    from kelepir.notify.actions import replace_config
    from kelepir.ops.backup import run_startup_cleanup

    copy = paths.processed_dir / "analiz" / "1" / "s" / "kaynak" / "a.pdf"
    copy.parent.mkdir(parents=True)
    copy.write_bytes(b"x")
    _stored(copy, 30)
    ctx = make_ctx(db, settings, paths)
    bad = paths.model_copy(update={"analiz_dir": paths.processed_dir / "analiz"})
    replace_config(ctx, paths=bad)
    assert await run_startup_cleanup(ctx) is None and copy.exists()
    assert make_config(settings, paths) is not None


async def test_nightly_backup_prunes_and_sends(db: Database, tmp_path: Path) -> None:
    backups = tmp_path / "nightly"
    backups.mkdir()
    for day in range(1, 4):
        (backups / f"kelepir_nightly_202601{day:02d}-033000-000000.db.gz").write_bytes(b"old")
    sent: list[Path] = []

    async def send(path: Path) -> None:
        sent.append(path)

    path = await nightly_backup(db.path, backups, keep=2, send=send)
    assert sent == [path]
    assert [p.name for p in list_backups(backups)] == [path.name, "kelepir_nightly_20260103-033000-000000.db.gz"]


async def test_nightly_backup_survives_send_failure(db: Database, tmp_path: Path) -> None:
    async def send(path: Path) -> None:
        raise RuntimeError("telegram down")

    path = await nightly_backup(db.path, tmp_path / "b", send=send)
    assert path.exists()
