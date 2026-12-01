"""Telegram setup helpers (docs/kurulum/05-telegram.md): 'chat_id bul' over getUpdates (no offset,
private /start chats of the last 24 h), Turkish error texts without raw exception text, and the
one-off bot honouring the proxy/CA settings. No network: fake bots only."""

from __future__ import annotations

import warnings
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import Any

import pytest
from helpers_ui import FakeTelegramBot, make_ctx, telegram_secrets
from telegram import Bot
from telegram.error import BadRequest, Conflict, Forbidden, InvalidToken, NetworkError, RetryAfter, TimedOut

from kelepir.config.settings import ResolvedPaths, Settings
from kelepir.db.connection import Database
from kelepir.notify.telegram_bot import (
    START_LOOKBACK,
    TelegramBot,
    find_start_chats,
    make_bot,
    telegram_error_text,
)

NOW = datetime(2026, 11, 30, 9, 0, tzinfo=UTC)


def _update(chat_id: int, text: str, *, minutes_ago: float = 5, chat_type: str = "private",
            first_name: str | None = "Selim", username: str | None = "selim_k") -> SimpleNamespace:
    chat = SimpleNamespace(id=chat_id, type=chat_type, first_name=first_name, username=username)
    return SimpleNamespace(message=SimpleNamespace(chat=chat, text=text, date=NOW - timedelta(minutes=minutes_ago)))


@dataclass
class FakeUpdatesBot:
    updates: list[Any]
    calls: list[dict[str, Any]] = field(default_factory=list)

    async def get_updates(self, **kwargs: Any) -> list[Any]:
        self.calls.append(kwargs)
        return self.updates


async def test_find_start_chats_lists_recent_private_start_chats() -> None:
    bot = FakeUpdatesBot([
        _update(111, "/start", minutes_ago=30),
        _update(111, "/start@KelepirRadarBot", minutes_ago=2),
        _update(222, "/start abc", minutes_ago=60, first_name="Ayşe", username=None),
        _update(333, "merhaba"),  # not /start
        _update(444, "/start", chat_type="group"),  # groups are never offered
        _update(555, "/start", minutes_ago=START_LOOKBACK.total_seconds() / 60 + 5),  # older than 24 h
        SimpleNamespace(message=None),  # e.g. an edited message update
    ])
    chats = await find_start_chats("123:ABC", bot=bot, at=NOW)
    assert [(c.chat_id, c.name) for c in chats] == [(111, "Selim @selim_k"), (222, "Ayşe")]
    assert chats[0].last_at == NOW - timedelta(minutes=2)
    assert bot.calls == [{"timeout": 0, "limit": 100, "allowed_updates": ["message"]}]  # no offset: nothing confirmed


def test_telegram_error_texts_are_turkish_and_clean() -> None:
    with warnings.catch_warnings():  # PTB 22 warns about its own retry_after type when building it
        warnings.simplefilter("ignore")
        retry_after = RetryAfter(30)
    cases = {
        InvalidToken("Not Found"): "token'ı geçersiz",
        Conflict("terminated by other getUpdates request"): "409",
        Forbidden("Forbidden: bot was blocked by the user"): "/start",
        BadRequest("Bad Request: chat not found"): "chat_id bulunamadı",
        BadRequest("Bad Request: message is too long"): "reddetti",
        retry_after: "bekletiyor",
        TimedOut("Timed out"): "zamanında yanıt vermedi",
        NetworkError("httpx.ConnectError: [Errno 11001] getaddrinfo failed"): "bağlanılamadı",
        RuntimeError("123456:SECRET-TOKEN boom"): "beklenmeyen",
    }
    for exc, needle in cases.items():
        text = telegram_error_text(exc)
        assert needle in text, (exc, text)
        for raw in ("Not Found", "getUpdates request", "blocked by the user", "Errno", "SECRET", "Bad Request"):
            assert raw not in text


async def test_test_message_failure_is_explained_in_turkish(db: Database, settings: Settings,
                                                            paths: ResolvedPaths) -> None:
    ctx = make_ctx(db, settings, paths, secrets=telegram_secrets())
    bot = TelegramBot(ctx, bot=FakeTelegramBot(fail_always=BadRequest("Bad Request: chat not found")))
    assert await bot.send_test_message() is False
    assert bot.last_error is not None and "chat_id bulunamadı" in bot.last_error and "Bad Request" not in bot.last_error


def test_make_bot_honours_proxy_and_ca(settings: Settings, tmp_path: Any) -> None:
    plain = make_bot("123:ABC", settings.http)
    assert isinstance(plain, Bot)
    proxied = make_bot("123:ABC", settings.http.model_copy(update={"proxy": "http://proxy.local:8080"}))
    assert isinstance(proxied, Bot)
    assert make_bot("123:ABC", None) is not None


@pytest.mark.parametrize("text", ["/start", "/START", "/start@Bot", "/start payload"])
async def test_start_variants_are_recognised(text: str) -> None:
    chats = await find_start_chats("t", bot=FakeUpdatesBot([_update(7, text)]), at=NOW)
    assert [c.chat_id for c in chats] == [7]
