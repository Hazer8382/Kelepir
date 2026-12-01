"""SQLite migration runner (spec 3).

- Migrations are ``src/kelepir/db/migrations/NNN_name.sql`` files, applied in numeric order.
- ``PRAGMA user_version`` holds the number of the last applied migration.
- Before migrating an existing database, a consistent copy is written with ``VACUUM INTO``.
- Each file runs in one transaction together with the ``user_version`` update; on error the
  transaction is rolled back and the version stays unchanged. Files must not contain
  BEGIN/COMMIT themselves. Never edit an applied migration; add a new file instead.

The runner is synchronous (stdlib sqlite3); ``Database.connect`` calls it in a worker thread.
"""

from __future__ import annotations

import re
import sqlite3
from contextlib import closing
from dataclasses import dataclass, field
from pathlib import Path

from kelepir.core.errors import KelepirError
from kelepir.core.timeutil import now

MIGRATIONS_DIR = Path(__file__).with_name("migrations")
_NAME_PATTERN = re.compile(r"^(\d{3,})_([a-z0-9_]+)\.sql$")


class MigrationError(KelepirError):
    """Bad migration files, a failed migration, or a database newer than the code."""


@dataclass(frozen=True)
class Migration:
    version: int
    name: str
    path: Path

    def read_sql(self) -> str:
        return self.path.read_text(encoding="utf-8")


@dataclass
class MigrationReport:
    from_version: int
    to_version: int
    applied: list[str] = field(default_factory=list)
    backup: Path | None = None


def list_migrations(directory: Path = MIGRATIONS_DIR) -> list[Migration]:
    """All migration files in ``directory`` sorted by number; validates names and uniqueness."""
    items: list[Migration] = []
    for path in sorted(Path(directory).glob("*.sql")):
        match = _NAME_PATTERN.match(path.name)
        if match is None:
            raise MigrationError(f"bad migration file name {path.name!r} (expected NNN_name.sql)")
        version = int(match.group(1))
        if version <= 0:
            raise MigrationError(f"migration numbers start at 001: {path.name}")
        items.append(Migration(version=version, name=path.stem, path=path))
    versions = [m.version for m in items]
    if len(versions) != len(set(versions)):
        raise MigrationError(f"duplicate migration numbers in {directory}")
    return sorted(items, key=lambda m: m.version)


def latest_version(directory: Path = MIGRATIONS_DIR) -> int:
    migrations = list_migrations(directory)
    return migrations[-1].version if migrations else 0


def current_version(conn: sqlite3.Connection) -> int:
    return int(conn.execute("PRAGMA user_version").fetchone()[0])


def database_version(db_path: Path) -> int:
    """``user_version`` of a database file (0 if the file does not exist)."""
    if not Path(db_path).exists():
        return 0
    with closing(sqlite3.connect(db_path)) as conn:
        return current_version(conn)


def backup_database(db_path: Path, backups_dir: Path, *, label: str = "backup") -> Path:
    """Write a consistent copy with ``VACUUM INTO`` (safe with WAL). Returns the new file."""
    backups_dir = Path(backups_dir)
    backups_dir.mkdir(parents=True, exist_ok=True)
    stamp = now().strftime("%Y%m%d-%H%M%S-%f")
    target = backups_dir / f"kelepir_{label}_{stamp}.db"
    with closing(sqlite3.connect(db_path)) as conn:
        conn.execute("PRAGMA busy_timeout = 5000")
        conn.execute("VACUUM INTO ?", (str(target),))
    return target


def migrate(
    db_path: Path,
    *,
    backups_dir: Path | None = None,
    directory: Path = MIGRATIONS_DIR,
) -> MigrationReport:
    """Apply pending migrations to ``db_path`` (created if missing). Idempotent."""
    db_path = Path(db_path)
    migrations = list_migrations(directory)
    latest = migrations[-1].version if migrations else 0
    existed = db_path.exists() and db_path.stat().st_size > 0
    db_path.parent.mkdir(parents=True, exist_ok=True)

    from_version = database_version(db_path) if existed else 0
    if from_version > latest:
        raise MigrationError(
            f"database version {from_version} is newer than the code (latest migration {latest})"
        )
    report = MigrationReport(from_version=from_version, to_version=from_version)
    pending = [m for m in migrations if m.version > from_version]
    if not pending:
        return report

    if existed and from_version > 0 and backups_dir is not None:
        report.backup = backup_database(
            db_path, backups_dir, label=f"pre-migrate-v{from_version}-to-v{pending[-1].version}"
        )

    with closing(sqlite3.connect(db_path, isolation_level=None)) as conn:
        conn.execute("PRAGMA busy_timeout = 5000")
        conn.execute("PRAGMA journal_mode = WAL")
        conn.execute("PRAGMA foreign_keys = ON")
        for migration in pending:
            script = (
                "BEGIN IMMEDIATE;\n"
                f"{migration.read_sql()}\n"
                f";\nPRAGMA user_version = {migration.version};\n"
                "COMMIT;\n"
            )
            try:
                conn.executescript(script)
            except sqlite3.Error as exc:
                if conn.in_transaction:
                    conn.execute("ROLLBACK")
                raise MigrationError(f"migration {migration.path.name} failed: {exc}") from exc
            report.applied.append(migration.name)
            report.to_version = migration.version
    return report
