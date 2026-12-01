"""IMAP watcher (spec 4.2): UID catch-up, exactly-once via processed_email, IDLE loop, backoff.

A fake client mimics the aioimaplib API (Response(result, lines), literal data as bytearray).
"""

from __future__ import annotations

import asyncio
from collections import namedtuple
from datetime import date, datetime, timedelta
from email.message import EmailMessage
from pathlib import Path
from typing import Any

import pytest
from pydantic import SecretStr

from kelepir.config.settings import ImapSection, ImapSecrets, Secrets
from kelepir.core.timeutil import now, tr_tz
from kelepir.db import repo
from kelepir.db.connection import Database
from kelepir.inbox.imap_client import (
    STATE_LAST_MARKETPLACE,
    ImapWatcher,
    imap_date,
    last_marketplace_mail_at,
    marketplace_silence_hours,
    parse_fetch,
    parse_search_uids,
    parse_uidvalidity,
    silence_alert_due,
)

Response = namedtuple("Response", "result lines")
FIXTURES = Path(__file__).resolve().parent / "fixtures" / "inbox"
PASSWORD = "abcd efgh ijkl mnop"


def _raw(name: str) -> bytes:
    return (FIXTURES / name).read_bytes()


class Mailbox:
    def __init__(self, messages: dict[int, bytes], uidvalidity: int = 777) -> None:
        self.messages = dict(messages)
        self.uidvalidity = uidvalidity
        self.searches: list[tuple[str, ...]] = []
        self.fetches: list[int] = []
        self.logins = 0
        self.logouts = 0
        self.on_idle: list[Any] = []  # callables run when the client waits for a push


class FakeClient:
    def __init__(self, box: Mailbox, *, idle: bool = True, login_ok: bool = True) -> None:
        self.box = box
        self.idle = idle
        self.login_ok = login_ok
        self._idle_done = asyncio.Event()

    async def wait_hello_from_server(self) -> None:
        return None

    async def login(self, user: str, password: str) -> Response:
        self.box.logins += 1
        return Response("OK" if self.login_ok else "NO", [b"[AUTHENTICATIONFAILED] Invalid credentials"])

    async def select(self, folder: str = "INBOX") -> Response:
        return Response("OK", [b"FLAGS (\\Seen)", f"{len(self.box.messages)} EXISTS".encode(),
                               f"OK [UIDVALIDITY {self.box.uidvalidity}] UIDs valid".encode(),
                               b"[READ-WRITE] SELECT completed"])

    async def uid_search(self, *criteria: str, charset: str | None = "utf-8") -> Response:
        self.box.searches.append(criteria)
        uids = sorted(self.box.messages)
        if criteria[0] == "UID":
            low = int(criteria[1].split(":")[0])
            found = [u for u in uids if u >= low] or uids[-1:]  # RFC 3501: n:* always includes the max UID
        else:
            found = uids
        return Response("OK", [" ".join(map(str, found)).encode(), b"SEARCH completed"])

    async def uid(self, command: str, uid: str, parts: str) -> Response:
        self.box.fetches.append(int(uid))
        raw = self.box.messages.get(int(uid))
        if raw is None:
            return Response("OK", [b"FETCH completed"])
        return Response("OK", [f"1 FETCH (UID {uid} RFC822 {{{len(raw)}}}".encode(), bytearray(raw), b")",
                               b"FETCH completed"])

    def has_capability(self, capability: str) -> bool:
        return self.idle and capability == "IDLE"

    async def idle_start(self, timeout: float = 1740) -> asyncio.Future:
        self._idle_done.clear()
        return asyncio.ensure_future(self._idle_done.wait())

    async def wait_server_push(self, timeout: float = 1740) -> list[bytes]:
        if self.box.on_idle:
            action = self.box.on_idle.pop(0)
            result = action()
            if asyncio.iscoroutine(result):
                result = await result
            return result or [b"stop_wait_server_push"]
        await asyncio.sleep(3600)
        return []

    def idle_done(self) -> None:
        self._idle_done.set()

    async def logout(self) -> Response:
        self.box.logouts += 1
        return Response("OK", [b"BYE"])


def _secrets(configured: bool = True) -> Secrets:
    if not configured:
        return Secrets()
    return Secrets(imap=ImapSecrets(user="kelepir.test@example.com", app_password=SecretStr(PASSWORD)))


def _watcher(db: Database, box: Mailbox, handled: list[EmailMessage], *, enabled: bool = True,
             fail_on: set[str] | None = None, client_kwargs: dict[str, Any] | None = None,
             **kwargs: Any) -> ImapWatcher:
    async def handler(msg: EmailMessage) -> None:
        if fail_on and str(msg["message-id"]) in fail_on:
            raise RuntimeError(f"boom {PASSWORD}")
        handled.append(msg)

    def factory(host: str, port: int, timeout: float) -> FakeClient:
        assert (host, port) == ("imap.gmail.com", 993)
        return FakeClient(box, **(client_kwargs or {}))

    return ImapWatcher(ImapSection(enabled=enabled), _secrets(), db, handler, client_factory=factory, **kwargs)


def _ids(handled: list[EmailMessage]) -> list[str]:
    return [str(m["message-id"]) for m in handled]


# --------------------------------------------------------------------------- parsing helpers


def test_response_parsers() -> None:
    assert parse_uidvalidity([b"3 EXISTS", b"OK [UIDVALIDITY 12345] UIDs valid"]) == 12345
    assert parse_uidvalidity([b"nothing"]) is None
    assert parse_search_uids([b"101 102 105", b"SEARCH completed (0.001 secs)"]) == [101, 102, 105]
    assert parse_search_uids([b"SEARCH 7 8", b""]) == [7, 8]
    assert parse_search_uids([b"", b"Search completed"]) == []
    raw = b"Subject: x\r\n\r\nbody"
    assert parse_fetch([b"1 FETCH (UID 42 RFC822 {21}", bytearray(raw), b")", b"done"]) == [(42, raw)]
    assert parse_fetch([b"1 FETCH (RFC822 {21}", bytearray(raw), b" UID 43)", b"done"]) == [(43, raw)]
    assert parse_fetch([b"FETCH completed"]) == []
    assert imap_date(date(2026, 3, 5)) == "05-Mar-2026"


# --------------------------------------------------------------------------- catch-up


async def test_catch_up_processes_each_message_exactly_once(db: Database) -> None:
    box = Mailbox({101: _raw("sahibinden_alert.eml"), 102: _raw("push_sahibinden.eml")})
    handled: list[EmailMessage] = []
    watcher = _watcher(db, box, handled)
    assert await watcher.catch_up() == 2
    assert _ids(handled) == ["<s-alert-1@fixture.kelepir>", "<push-s-1@fixture.kelepir>"]
    assert box.searches[0][0] == "SINCE"  # first run: limited look-back, not the whole mailbox
    assert box.logouts == 1  # a standalone catch-up closes its connection

    rows = await db.fetchall("SELECT uid, kind, message_id FROM processed_email ORDER BY uid")
    assert [(r["uid"], r["kind"]) for r in rows] == [(101, "sahibinden_alert"), (102, "push")]
    assert await last_marketplace_mail_at(db) is not None

    # A restart (new watcher) must not deliver anything twice; 'UID 103:*' still returns UID 102.
    again = _watcher(db, box, handled)
    assert await again.catch_up() == 0
    assert box.searches[-1] == ("UID", "103:*")
    assert box.fetches == [101, 102]

    box.messages[103] = _raw("arabam_alert.eml")
    assert await again.catch_up() == 1
    assert _ids(handled)[-1] == "<a-alert-1@fixture.kelepir>"


async def test_duplicate_message_id_is_skipped(db: Database) -> None:
    box = Mailbox({5: _raw("arabam_alert.eml"), 6: _raw("arabam_alert.eml")})
    handled: list[EmailMessage] = []
    assert await _watcher(db, box, handled).catch_up() == 2
    assert len(handled) == 1
    kinds = [r["kind"] for r in await db.fetchall("SELECT kind FROM processed_email ORDER BY uid")]
    assert kinds == ["arabam_alert", "duplicate"]


async def test_uidvalidity_change_restarts_with_lookback(db: Database) -> None:
    box = Mailbox({1: _raw("sahibinden_alert.eml")}, uidvalidity=1)
    handled: list[EmailMessage] = []
    await _watcher(db, box, handled).catch_up()
    box.uidvalidity = 2
    box.messages = {1: _raw("sahibinden_alert.eml"), 2: _raw("arabam_alert.eml")}
    assert await _watcher(db, box, handled).catch_up() == 2
    assert _ids(handled) == ["<s-alert-1@fixture.kelepir>", "<a-alert-1@fixture.kelepir>"]  # old mail not re-sent


async def test_failing_handler_retries_then_gives_up(db: Database) -> None:
    box = Mailbox({10: _raw("sahibinden_alert.eml"), 11: _raw("arabam_alert.eml")})
    handled: list[EmailMessage] = []
    watcher = _watcher(db, box, handled, fail_on={"<s-alert-1@fixture.kelepir>"}, max_attempts=2)
    assert await watcher.catch_up() == 0  # stops at the failing UID so it is not skipped
    assert handled == []
    assert watcher.last_error is not None and PASSWORD not in watcher.last_error
    assert await watcher.catch_up() == 2  # second failure: recorded as error, the next mail flows
    assert _ids(handled) == ["<a-alert-1@fixture.kelepir>"]
    kinds = [r["kind"] for r in await db.fetchall("SELECT kind FROM processed_email ORDER BY uid")]
    assert kinds == ["error:sahibinden_alert", "arabam_alert"]


async def test_login_failure_and_missing_credentials(db: Database) -> None:
    box = Mailbox({})
    watcher = _watcher(db, box, [], client_kwargs={"login_ok": False})
    with pytest.raises(Exception, match="uygulama şifresini"):
        await watcher.catch_up()
    no_secrets = ImapWatcher(ImapSection(enabled=True), _secrets(False), db, lambda m: None)  # type: ignore[arg-type]
    assert not no_secrets.active
    with pytest.raises(Exception, match="secrets.yaml"):
        await no_secrets.catch_up()


# --------------------------------------------------------------------------- run loop


async def test_run_idles_and_catches_new_mail(db: Database) -> None:
    box = Mailbox({1: _raw("sahibinden_alert.eml")})
    handled: list[EmailMessage] = []
    stop = asyncio.Event()

    def new_mail() -> list[bytes]:
        box.messages[2] = _raw("arabam_alert.eml")
        return [b"2 EXISTS"]

    box.on_idle = [new_mail, lambda: stop.set()]
    watcher = _watcher(db, box, handled)
    await asyncio.wait_for(watcher.run(stop), timeout=10)
    assert _ids(handled) == ["<s-alert-1@fixture.kelepir>", "<a-alert-1@fixture.kelepir>"]
    assert box.logins == 1 and box.logouts == 1 and not watcher.connected


async def test_run_polls_without_idle(db: Database) -> None:
    box = Mailbox({1: _raw("arabam_alert.eml")})
    handled: list[EmailMessage] = []
    stop = asyncio.Event()

    async def handler_stop(msg: EmailMessage) -> None:
        handled.append(msg)
        stop.set()

    watcher = ImapWatcher(ImapSection(enabled=True), _secrets(), db, handler_stop,
                          client_factory=lambda h, p, t: FakeClient(box, idle=False))
    await asyncio.wait_for(watcher.run(stop), timeout=10)
    assert len(handled) == 1


async def test_run_reconnects_with_backoff(db: Database) -> None:
    box = Mailbox({1: _raw("arabam_alert.eml")})
    handled: list[EmailMessage] = []
    stop = asyncio.Event()
    attempts = {"n": 0}

    def factory(host: str, port: int, timeout: float) -> FakeClient:
        attempts["n"] += 1
        return FakeClient(box, login_ok=attempts["n"] > 2)  # two failed logins, then OK

    async def handler(msg: EmailMessage) -> None:
        handled.append(msg)
        stop.set()

    watcher = ImapWatcher(ImapSection(enabled=True), _secrets(), db, handler, client_factory=factory,
                          backoff_start_s=0.01, backoff_max_s=0.02)
    await asyncio.wait_for(watcher.run(stop), timeout=10)
    assert attempts["n"] == 3 and len(handled) == 1
    assert watcher.last_error is None


async def test_run_does_nothing_when_inactive(db: Database) -> None:
    box = Mailbox({1: _raw("arabam_alert.eml")})
    watcher = _watcher(db, box, [], enabled=False)
    assert not watcher.active
    await asyncio.wait_for(watcher.run(asyncio.Event()), timeout=2)
    assert box.logins == 0


def test_cycle_uses_the_shorter_interval(db: Database) -> None:
    watcher = ImapWatcher(ImapSection(enabled=True, idle_reissue_min=22, poll_fallback_min=5), _secrets(), db,
                          lambda m: None)  # type: ignore[arg-type]
    assert watcher.cycle_s == 300


# --------------------------------------------------------------------------- silence alert


async def test_silence_hours(db: Database) -> None:
    assert await marketplace_silence_hours(db) is None
    await repo.set_state(db, STATE_LAST_MARKETPLACE, (now() - timedelta(hours=40)).isoformat())
    hours = await marketplace_silence_hours(db)
    assert hours is not None and 39.9 < hours < 40.1
    assert silence_alert_due(hours, ImapSection()) and not silence_alert_due(10.0, ImapSection())
    assert not silence_alert_due(None, ImapSection())
    at = datetime(2026, 11, 29, 12, 0, tzinfo=tr_tz())
    await repo.set_state(db, STATE_LAST_MARKETPLACE, "2026-11-29T00:00:00.000000+03:00")
    assert await marketplace_silence_hours(db, at=at) == 12.0
