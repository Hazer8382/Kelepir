"""Migration runner: user_version, idempotency, VACUUM INTO backup, rollback on failure."""

from __future__ import annotations

import shutil
import sqlite3
from contextlib import closing
from pathlib import Path

import pytest

from kelepir.db.migrate import (
    MIGRATIONS_DIR,
    MigrationError,
    backup_database,
    database_version,
    latest_version,
    list_migrations,
    migrate,
)

EXPECTED_TABLES = {
    "vehicle", "listing", "observation", "fact", "attachment", "evaluation", "job", "claude_run",
    "outbox", "intake_session", "processed_email", "tsb_file", "tsb_value", "model_research_cache",
    "source_health", "source_url", "user_outcome", "tracked", "call_list", "settings_override",
    "app_state",
}


def _tables(db_path: Path) -> set[str]:
    with closing(sqlite3.connect(db_path)) as conn:
        rows = conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'").fetchall()
    return {r[0] for r in rows}


def _copy_migrations(target: Path) -> Path:
    target.mkdir()
    for path in MIGRATIONS_DIR.glob("*.sql"):
        shutil.copy(path, target / path.name)
    return target


def test_fresh_migration_creates_schema(tmp_path: Path) -> None:
    db_path = tmp_path / "k.db"
    report = migrate(db_path, backups_dir=tmp_path / "backups")
    assert report.from_version == 0
    assert report.to_version == latest_version() >= 1
    assert report.applied[0] == "001_init"
    assert report.backup is None  # nothing to back up for a new database
    assert EXPECTED_TABLES <= _tables(db_path)
    assert database_version(db_path) == latest_version()
    with closing(sqlite3.connect(db_path)) as conn:
        assert conn.execute("PRAGMA journal_mode").fetchone()[0] == "wal"


def test_migrate_is_idempotent(tmp_path: Path) -> None:
    db_path = tmp_path / "k.db"
    migrate(db_path)
    again = migrate(db_path, backups_dir=tmp_path / "backups")
    assert again.applied == [] and again.backup is None
    assert not (tmp_path / "backups").exists()


def test_check_constraints(tmp_path: Path) -> None:
    db_path = tmp_path / "k.db"
    migrate(db_path)
    with closing(sqlite3.connect(db_path)) as conn:
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute(
                "INSERT INTO listing (source, source_listing_id, visibility, first_seen, last_seen) "
                "VALUES ('user', 'x', 'public', 't', 't')"
            )
        conn.execute(
            "INSERT INTO listing (source, source_listing_id, visibility, first_seen, last_seen) "
            "VALUES ('user', 'x', 'user_submitted', 't', 't')"
        )
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute(
                "INSERT INTO fact (listing_id, field, value_json, source, created_at) "
                "VALUES (1, 'lpg', '\"none\"', 'gossip', 't')"
            )
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute(
                "INSERT INTO job (lane, kind, idem_key, created_at, updated_at) VALUES ('B', 'extract', 'k', 't', 't')"
            )


def test_backup_before_migrating_existing_db(tmp_path: Path) -> None:
    mig_dir = _copy_migrations(tmp_path / "migrations")
    db_path = tmp_path / "k.db"
    migrate(db_path, directory=mig_dir)
    with closing(sqlite3.connect(db_path)) as conn:
        conn.execute("INSERT INTO app_state (key, value_json, updated_at) VALUES ('a', '1', 't')")
        conn.commit()
    next_version = latest_version(mig_dir) + 1
    (mig_dir / f"{next_version:03d}_extra.sql").write_text(
        "CREATE TABLE extra_test (id INTEGER PRIMARY KEY);", encoding="utf-8"
    )
    report = migrate(db_path, backups_dir=tmp_path / "backups", directory=mig_dir)
    assert report.applied == [f"{next_version:03d}_extra"]
    assert report.backup is not None and report.backup.exists()
    assert "extra_test" in _tables(db_path)
    # The backup is a consistent copy of the pre-migration state (data kept, new table absent).
    assert "extra_test" not in _tables(report.backup)
    with closing(sqlite3.connect(report.backup)) as conn:
        assert conn.execute("SELECT value_json FROM app_state WHERE key = 'a'").fetchone()[0] == "1"


def test_failed_migration_rolls_back(tmp_path: Path) -> None:
    mig_dir = _copy_migrations(tmp_path / "migrations")
    db_path = tmp_path / "k.db"
    migrate(db_path, directory=mig_dir)
    before = database_version(db_path)
    (mig_dir / f"{before + 1:03d}_broken.sql").write_text(
        "CREATE TABLE half_done (id INTEGER);\nTHIS IS NOT SQL;", encoding="utf-8"
    )
    with pytest.raises(MigrationError, match="broken"):
        migrate(db_path, directory=mig_dir)
    assert database_version(db_path) == before
    assert "half_done" not in _tables(db_path)


def test_bad_migration_files(tmp_path: Path) -> None:
    bad_name = tmp_path / "bad_name"
    bad_name.mkdir()
    (bad_name / "init.sql").write_text("SELECT 1;", encoding="utf-8")
    with pytest.raises(MigrationError, match="bad migration file name"):
        list_migrations(bad_name)
    dup = tmp_path / "dup"
    dup.mkdir()
    (dup / "001_a.sql").write_text("SELECT 1;", encoding="utf-8")
    (dup / "0001_b.sql").write_text("SELECT 1;", encoding="utf-8")
    with pytest.raises(MigrationError, match="duplicate"):
        list_migrations(dup)


def test_database_newer_than_code(tmp_path: Path) -> None:
    db_path = tmp_path / "k.db"
    migrate(db_path)
    with closing(sqlite3.connect(db_path)) as conn:
        conn.execute("PRAGMA user_version = 999")
    with pytest.raises(MigrationError, match="newer than the code"):
        migrate(db_path)


def test_backup_database_copy(tmp_path: Path) -> None:
    db_path = tmp_path / "k.db"
    migrate(db_path)
    target = backup_database(db_path, tmp_path / "b", label="manual")
    assert target.exists() and target.name.startswith("kelepir_manual_")
    assert EXPECTED_TABLES <= _tables(target)
