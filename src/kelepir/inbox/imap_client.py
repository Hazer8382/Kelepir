"""Gmail IMAP client with IDLE (spec 4.2). Owner: F (inputs).

aioimaplib IDLE; on every (re)connect ``UID SEARCH UID <last+1>:*`` catch-up before IDLE
(repo.last_processed_uid); re-issue IDLE every 20-25 min; fallback polling every 5 min;
``processed_email`` for exactly-once (repo.mark_email_processed). Credentials from
data/secrets.yaml (app password). Alert when no marketplace mail arrives for 36 h.

Details:
- Active only when ``sources.imap.enabled`` is true AND user + app password are configured.
- The IDLE wait is ``min(idle_reissue_min, poll_fallback_min)`` minutes, so the same cycle
  re-issues IDLE and doubles as the 5-minute polling fallback; servers without IDLE are polled.
- First run for a mailbox (or after a UIDVALIDITY change): only mails of the last
  ``initial_lookback_days`` days are processed, and Message-IDs already seen are skipped.
- A message whose handler fails is retried on the next cycle (later UIDs wait, so the
  ``last+1`` catch-up never skips it); after ``max_attempts`` failures it is recorded as
  ``error:<kind>`` and processing moves on.
- The app password is never logged and never part of an error message.
"""

from __future__ import annotations

import asyncio
import logging
import re
from collections.abc import Awaitable, Callable, Sequence
from datetime import date, datetime, timedelta
from email import message_from_bytes, policy
from email.message import EmailMessage
from email.utils import parsedate_to_datetime
from typing import Any

from kelepir.config.settings import ImapSection, Secrets
from kelepir.core.errors import KelepirError, NotReadyError
from kelepir.core.timeutil import from_db, now, to_db, to_tr
from kelepir.db import repo
from kelepir.db.connection import Database
from kelepir.inbox.router import MARKETPLACE_KINDS, route

log = logging.getLogger(__name__)

MessageHandler = Callable[[EmailMessage], Awaitable[None]]
ClientFactory = Callable[[str, int, float], Any]  # -> aioimaplib.IMAP4_SSL-like client

STATE_LAST_MARKETPLACE = "imap.last_marketplace_mail_at"
STATE_LAST_CHECK = "imap.last_check_at"
INITIAL_LOOKBACK_DAYS = 2
MAX_ATTEMPTS = 3
MAX_FETCH_PER_CYCLE = 200
CONNECT_TIMEOUT_S = 30.0
_MONTHS = ("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec")
_UIDVALIDITY = re.compile(rb"UIDVALIDITY (\d+)", re.IGNORECASE)
_UID = re.compile(rb"UID (\d+)", re.IGNORECASE)


class ImapError(KelepirError):
    """IMAP protocol / login failure (Turkish message, never contains the password)."""


# --------------------------------------------------------------------------- response parsing


def _as_bytes(line: Any) -> bytes:
    if isinstance(line, (bytes, bytearray)):
        return bytes(line)
    return str(line).encode("utf-8", errors="replace")


def parse_uidvalidity(lines: Sequence[Any]) -> int | None:
    """UIDVALIDITY from a SELECT response."""
    for line in lines:
        if match := _UIDVALIDITY.search(_as_bytes(line)):
            return int(match.group(1))
    return None


def parse_search_uids(lines: Sequence[Any]) -> list[int]:
    """UIDs of a (UID) SEARCH response; status lines are ignored."""
    uids: list[int] = []
    for line in lines:
        text = _as_bytes(line).decode("ascii", errors="ignore").strip()
        if text.upper().startswith("SEARCH"):
            text = text[6:].strip()
        tokens = text.split()
        if tokens and all(t.isdigit() for t in tokens):
            uids.extend(int(t) for t in tokens)
    return uids


def parse_fetch(lines: Sequence[Any]) -> list[tuple[int | None, bytes]]:
    """(uid, raw message) pairs of a FETCH response (literal data follows a '... {n}' line)."""
    out: list[tuple[int | None, bytes]] = []
    items = list(lines)
    for index, line in enumerate(items):
        if not isinstance(line, (bytes, bytearray)) or isinstance(line, bytearray):
            continue
        if b"FETCH" not in line.upper() or not line.rstrip().endswith(b"}"):
            continue
        if index + 1 >= len(items):
            break
        literal = bytes(items[index + 1])
        uid_match = _UID.search(line)
        if uid_match is None and index + 2 < len(items):
            uid_match = _UID.search(_as_bytes(items[index + 2]))
        out.append((int(uid_match.group(1)) if uid_match else None, literal))
    return out


def imap_date(day: date) -> str:
    """IMAP SEARCH date ('29-Nov-2026'), independent of the process locale."""
    return f"{day.day:02d}-{_MONTHS[day.month - 1]}-{day.year}"


def _received_at(msg: EmailMessage) -> datetime | None:
    try:
        parsed = parsedate_to_datetime(str(msg.get("date", "")))
    except (TypeError, ValueError, IndexError):
        return None
    return to_tr(parsed) if parsed else None


def _default_factory(host: str, port: int, timeout: float) -> Any:
    from aioimaplib import aioimaplib  # lazy: no import-time cost/side effects

    return aioimaplib.IMAP4_SSL(host=host, port=port, timeout=timeout)


# --------------------------------------------------------------------------- watcher


class ImapWatcher:
    """Keeps an IDLE connection and hands every new message to ``handler`` exactly once."""

    def __init__(
        self,
        settings: ImapSection,
        secrets: Secrets,
        db: Database,
        handler: MessageHandler,
        *,
        client_factory: ClientFactory | None = None,
        initial_lookback_days: int = INITIAL_LOOKBACK_DAYS,
        max_attempts: int = MAX_ATTEMPTS,
        backoff_start_s: float = 5.0,
        backoff_max_s: float = 300.0,
    ) -> None:
        self.settings = settings
        self.secrets = secrets
        self.db = db
        self.handler = handler
        self._factory = client_factory or _default_factory
        self.initial_lookback_days = initial_lookback_days
        self.max_attempts = max(1, max_attempts)
        self.backoff_start_s = backoff_start_s
        self.backoff_max_s = backoff_max_s
        self._client: Any = None
        self._uidvalidity: int | None = None
        self._attempts: dict[tuple[int, int], int] = {}
        self.connected = False
        self.last_error: str | None = None

    @property
    def active(self) -> bool:
        """Enabled in settings and user + app password present in data/secrets.yaml."""
        return bool(self.settings.enabled and self.secrets.imap_configured)

    @property
    def cycle_s(self) -> float:
        """IDLE re-issue / polling interval in seconds."""
        return 60.0 * max(1, min(self.settings.idle_reissue_min, self.settings.poll_fallback_min))

    def _safe(self, exc: BaseException) -> str:
        text = f"{type(exc).__name__}: {exc}" if str(exc) else type(exc).__name__
        password = self.secrets.imap.app_password
        if password is not None:
            text = text.replace(password.get_secret_value(), "***")
        return text[:300]

    # ------------------------------------------------------------------ connection

    async def _connect(self) -> Any:
        if not self.secrets.imap_configured:
            raise NotReadyError("IMAP kullanıcı adı / uygulama şifresi data/secrets.yaml içinde yok")
        user = self.secrets.imap.user or ""
        password = self.secrets.imap.app_password.get_secret_value() if self.secrets.imap.app_password else ""
        client = self._factory(self.settings.host, self.settings.port, CONNECT_TIMEOUT_S)
        await client.wait_hello_from_server()
        response = await client.login(user, password)
        if response.result != "OK":
            raise ImapError("IMAP girişi reddedildi (Gmail uygulama şifresini kontrol et)")
        response = await client.select(self.settings.folder)
        if response.result != "OK":
            raise ImapError(f"IMAP klasörü açılamadı: {self.settings.folder}")
        uidvalidity = parse_uidvalidity(response.lines)
        if uidvalidity is None:
            raise ImapError("IMAP UIDVALIDITY alınamadı")
        self._client, self._uidvalidity, self.connected = client, uidvalidity, True
        return client

    async def _disconnect(self) -> None:
        client, self._client = self._client, None
        self.connected = False
        if client is None:
            return
        try:
            await asyncio.wait_for(client.logout(), timeout=10)
        except Exception:  # noqa: BLE001 - the connection may already be gone
            pass

    # ------------------------------------------------------------------ catch-up

    async def _search_new(self, client: Any) -> list[int]:
        assert self._uidvalidity is not None
        last = await repo.last_processed_uid(self.db, self._uidvalidity)
        if last is None:
            since = imap_date((now() - timedelta(days=self.initial_lookback_days)).date())
            response = await client.uid_search("SINCE", since, charset=None)
        else:
            response = await client.uid_search("UID", f"{last + 1}:*", charset=None)
        if response.result != "OK":
            raise ImapError("IMAP UID SEARCH başarısız")
        # 'UID n:*' always returns the highest UID, even when it is below n.
        uids = sorted({u for u in parse_search_uids(response.lines) if last is None or u > last})
        return uids[:MAX_FETCH_PER_CYCLE]

    async def _process_uid(self, client: Any, uid: int) -> bool:
        """Process one UID; False = stop this cycle and retry later."""
        assert self._uidvalidity is not None
        uidvalidity = self._uidvalidity
        if await repo.is_email_processed(self.db, uidvalidity, uid):
            return True
        response = await client.uid("fetch", str(uid), "(RFC822)")
        if response.result != "OK":
            raise ImapError(f"IMAP FETCH başarısız (UID {uid})")
        raw = next((data for fetched_uid, data in parse_fetch(response.lines) if fetched_uid in (uid, None)), None)
        if raw is None:  # expunged meanwhile
            await repo.mark_email_processed(self.db, uidvalidity, uid, kind="missing")
            return True
        msg = message_from_bytes(raw, policy=policy.default)
        assert isinstance(msg, EmailMessage)
        message_id = str(msg.get("message-id", "") or "").strip() or None
        received_at = _received_at(msg)
        if message_id and await repo.is_message_id_processed(self.db, message_id):
            await repo.mark_email_processed(self.db, uidvalidity, uid, message_id=message_id,
                                            received_at=received_at, kind="duplicate")
            return True
        kind = route(msg)
        recorded = kind.value
        try:
            await self.handler(msg)
        except Exception as exc:  # noqa: BLE001 - one bad mail must not stop the inbox
            key = (uidvalidity, uid)
            self._attempts[key] = self._attempts.get(key, 0) + 1
            self.last_error = f"e-posta işlenemedi (UID {uid}): {self._safe(exc)}"
            log.exception("imap handler failed for uid %s", uid)
            if self._attempts[key] < self.max_attempts:
                return False
            recorded = f"error:{kind.value}"
        await repo.mark_email_processed(self.db, uidvalidity, uid, message_id=message_id, received_at=received_at,
                                        kind=recorded)
        self._attempts.pop((uidvalidity, uid), None)
        if kind in MARKETPLACE_KINDS and not recorded.startswith("error:"):
            await repo.set_state(self.db, STATE_LAST_MARKETPLACE, to_db(received_at or now()))
        return True

    async def _catch_up_with(self, client: Any) -> int:
        count = 0
        for uid in await self._search_new(client):
            if not await self._process_uid(client, uid):
                break
            count += 1
        await repo.set_state(self.db, STATE_LAST_CHECK, to_db(now()))
        return count

    async def catch_up(self) -> int:
        """Fetch and process messages after the last processed UID; returns the count."""
        temporary = self._client is None
        client = self._client if self._client is not None else await self._connect()
        try:
            return await self._catch_up_with(client)
        finally:
            if temporary:
                await self._disconnect()

    # ------------------------------------------------------------------ IDLE loop

    @staticmethod
    def _supports_idle(client: Any) -> bool:
        checker = getattr(client, "has_capability", None)
        return bool(checker("IDLE")) if callable(checker) else False

    @staticmethod
    async def _wait(stop: asyncio.Event, seconds: float) -> None:
        try:
            await asyncio.wait_for(stop.wait(), timeout=seconds)
        except TimeoutError:
            pass

    async def _idle_once(self, client: Any, stop: asyncio.Event) -> None:
        """One IDLE cycle: ends on server push (new mail), timeout (re-issue/poll) or stop."""
        idle_task = await client.idle_start(timeout=self.cycle_s)
        push_task = asyncio.ensure_future(client.wait_server_push(timeout=self.cycle_s + 30))
        stop_task = asyncio.ensure_future(stop.wait())
        try:
            await asyncio.wait({push_task, stop_task}, return_when=asyncio.FIRST_COMPLETED)
        finally:
            for task in (push_task, stop_task):
                if not task.done():
                    task.cancel()
            await asyncio.gather(push_task, stop_task, return_exceptions=True)
            client.idle_done()
            try:
                await asyncio.wait_for(idle_task, timeout=10)
            except Exception:  # noqa: BLE001 - DONE without a tagged answer: reconnect handles it
                pass

    async def _session(self, client: Any, stop: asyncio.Event) -> None:
        while not stop.is_set():
            await self._catch_up_with(client)
            if stop.is_set():
                break
            if self._supports_idle(client):
                await self._idle_once(client, stop)
            else:
                await self._wait(stop, self.cycle_s)

    async def run(self, stop: asyncio.Event) -> None:
        """Connect, catch up, IDLE (re-issued periodically), reconnect with backoff until stopped."""
        if not self.active:
            log.info("IMAP watcher inactive (disabled or no credentials)")
            return
        backoff = self.backoff_start_s
        while not stop.is_set():
            try:
                client = await self._connect()
                backoff = self.backoff_start_s
                self.last_error = None
                await self._session(client, stop)
            except asyncio.CancelledError:
                await self._disconnect()
                raise
            except Exception as exc:  # noqa: BLE001 - reconnect with backoff
                self.last_error = self._safe(exc)
                log.warning("imap: %s", self.last_error)
            await self._disconnect()
            if stop.is_set():
                break
            await self._wait(stop, backoff)
            backoff = min(backoff * 2, self.backoff_max_s)


# --------------------------------------------------------------------------- silence check


async def last_marketplace_mail_at(db: Database) -> datetime | None:
    """When the last sahibinden/arabam mail was processed (for the 36 h silence alert)."""
    value = await repo.get_state(db, STATE_LAST_MARKETPLACE)
    try:
        return from_db(value) if isinstance(value, str) else None
    except ValueError:
        return None


async def marketplace_silence_hours(db: Database, *, at: datetime | None = None) -> float | None:
    """Hours since the last marketplace mail (None before the first one)."""
    last = await last_marketplace_mail_at(db)
    if last is None:
        return None
    return max(0.0, ((at or now()) - last).total_seconds() / 3600)


def silence_alert_due(hours: float | None, settings: ImapSection) -> bool:
    """True when no marketplace mail arrived for ``silence_alert_h`` hours (default 36)."""
    return hours is not None and hours >= settings.silence_alert_h
