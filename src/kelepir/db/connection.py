"""Async SQLite access with a single writer (spec 2).

- **Writes** run one at a time on a dedicated writer thread: the single-worker executor is the
  FIFO write queue. Every write call is exactly one transaction (``BEGIN IMMEDIATE`` ... ``COMMIT``,
  ``ROLLBACK`` on error). :meth:`Database.write` takes a *synchronous* callable, so a transaction
  can never span an ``await``.
- **Reads** use a separate aiosqlite connection in ``query_only`` mode; WAL lets reads run while
  the writer works.
- PRAGMAs: ``journal_mode=WAL``, ``busy_timeout=5000``, ``synchronous=NORMAL``, ``foreign_keys=ON``.

Usage::

    db = await Database.connect(paths.db_path, backups_dir=paths.backups_dir)  # migrates first
    rows = await db.fetchall("SELECT id FROM listing WHERE make = ?", ("Toyota",))
    res = await db.execute("UPDATE listing SET km = ? WHERE id = ?", (120000, 7))
    new_id = await db.write(lambda conn: my_multi_statement_tx(conn))
    await db.close()
"""

from __future__ import annotations

import asyncio
import sqlite3
from collections.abc import Callable, Iterable, Mapping, Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Self, TypeVar

import aiosqlite

from kelepir.db.migrate import MigrationReport, migrate

T = TypeVar("T")
Params = Sequence[Any] | Mapping[str, Any]

BUSY_TIMEOUT_MS = 5000


@dataclass(frozen=True)
class WriteResult:
    lastrowid: int | None
    rowcount: int


def _apply_pragmas(conn: sqlite3.Connection) -> None:
    conn.execute(f"PRAGMA busy_timeout = {BUSY_TIMEOUT_MS}")
    conn.execute("PRAGMA synchronous = NORMAL")
    conn.execute("PRAGMA foreign_keys = ON")


class Database:
    """Single-writer SQLite database (see module docstring)."""

    def __init__(self, path: Path) -> None:
        self.path = Path(path)
        self.migration: MigrationReport | None = None
        self._executor: ThreadPoolExecutor | None = None
        self._wconn: sqlite3.Connection | None = None
        self._reader: aiosqlite.Connection | None = None

    # ------------------------------------------------------------------ lifecycle

    @classmethod
    async def connect(
        cls,
        path: Path,
        *,
        run_migrations: bool = True,
        backups_dir: Path | None = None,
    ) -> Self:
        """Migrate (in a worker thread, with a pre-migration backup) and open the database."""
        db = cls(path)
        if run_migrations:
            db.migration = await asyncio.to_thread(migrate, db.path, backups_dir=backups_dir)
        await db.open()
        return db

    async def open(self) -> None:
        if self._executor is not None:
            raise RuntimeError("database is already open")
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="kelepir-db-writer")
        loop = asyncio.get_running_loop()
        try:
            self._wconn = await loop.run_in_executor(self._executor, self._open_writer)
            reader = await aiosqlite.connect(self.path, isolation_level=None)
            reader.row_factory = aiosqlite.Row
            await reader.execute(f"PRAGMA busy_timeout = {BUSY_TIMEOUT_MS}")
            await reader.execute("PRAGMA synchronous = NORMAL")
            await reader.execute("PRAGMA foreign_keys = ON")
            await reader.execute("PRAGMA query_only = ON")
            self._reader = reader
        except BaseException:
            await self.close()
            raise

    def _open_writer(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.path, isolation_level=None, check_same_thread=False)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode = WAL")
        _apply_pragmas(conn)
        return conn

    def _close_writer(self) -> None:
        if self._wconn is not None:
            try:
                self._wconn.close()
            finally:
                self._wconn = None

    async def close(self) -> None:
        """Close both connections (pending writes finish first). Safe to call twice."""
        if self._reader is not None:
            reader, self._reader = self._reader, None
            await reader.close()
        if self._executor is not None:
            executor, self._executor = self._executor, None
            loop = asyncio.get_running_loop()
            try:
                await loop.run_in_executor(executor, self._close_writer)
            finally:
                executor.shutdown(wait=True)

    @property
    def is_open(self) -> bool:
        return self._executor is not None and self._reader is not None

    async def __aenter__(self) -> Self:
        if not self.is_open:
            await self.open()
        return self

    async def __aexit__(self, *exc_info: object) -> None:
        await self.close()

    # ------------------------------------------------------------------ writes

    def _require_executor(self) -> ThreadPoolExecutor:
        if self._executor is None:
            raise RuntimeError("database is not open")
        return self._executor

    def _run_transaction(self, fn: Callable[[sqlite3.Connection], T]) -> T:
        conn = self._wconn
        if conn is None:
            raise RuntimeError("database writer is closed")
        conn.execute("BEGIN IMMEDIATE")
        try:
            result = fn(conn)
        except BaseException:
            if conn.in_transaction:
                conn.execute("ROLLBACK")
            raise
        conn.execute("COMMIT")
        return result

    async def write(self, fn: Callable[[sqlite3.Connection], T]) -> T:
        """Run ``fn(conn)`` as one transaction on the writer thread and return its result.

        ``fn`` must be synchronous and fast (no network, no sleeping); rows are ``sqlite3.Row``.
        """
        executor = self._require_executor()
        loop = asyncio.get_running_loop()
        return await loop.run_in_executor(executor, self._run_transaction, fn)

    async def execute(self, sql: str, params: Params = ()) -> WriteResult:
        """Run one write statement in its own transaction."""

        def _fn(conn: sqlite3.Connection) -> WriteResult:
            cur = conn.execute(sql, params)
            return WriteResult(lastrowid=cur.lastrowid, rowcount=cur.rowcount)

        return await self.write(_fn)

    async def executemany(self, sql: str, seq_of_params: Iterable[Params]) -> WriteResult:
        """Run one statement for many parameter sets in a single transaction."""
        rows = list(seq_of_params)

        def _fn(conn: sqlite3.Connection) -> WriteResult:
            cur = conn.executemany(sql, rows)
            return WriteResult(lastrowid=cur.lastrowid, rowcount=cur.rowcount)

        return await self.write(_fn)

    async def execute_returning(self, sql: str, params: Params = ()) -> list[dict[str, Any]]:
        """Run a write statement with ``RETURNING`` and return the rows as dicts."""

        def _fn(conn: sqlite3.Connection) -> list[dict[str, Any]]:
            return [dict(row) for row in conn.execute(sql, params).fetchall()]

        return await self.write(_fn)

    # ------------------------------------------------------------------ reads

    def _require_reader(self) -> aiosqlite.Connection:
        if self._reader is None:
            raise RuntimeError("database is not open")
        return self._reader

    async def fetchall(self, sql: str, params: Params = ()) -> list[dict[str, Any]]:
        reader = self._require_reader()
        async with reader.execute(sql, params) as cur:
            rows = await cur.fetchall()
        return [dict(row) for row in rows]

    async def fetchone(self, sql: str, params: Params = ()) -> dict[str, Any] | None:
        reader = self._require_reader()
        async with reader.execute(sql, params) as cur:
            row = await cur.fetchone()
        return dict(row) if row is not None else None

    async def fetchval(self, sql: str, params: Params = (), default: Any = None) -> Any:
        """First column of the first row (``default`` when there is no row)."""
        reader = self._require_reader()
        async with reader.execute(sql, params) as cur:
            row = await cur.fetchone()
        return row[0] if row is not None else default
