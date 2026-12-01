"""Ayarlar e-posta (IMAP) section and Telegram 'chat_id bul' (docs/kurulum/03, 05), the Durum
'Girdiler' table and attachment paths in both stored forms, with the real PanelBackend on a
temporary database (fake IMAP client and fake Telegram lookup: no network)."""

from __future__ import annotations

import html
import re
from dataclasses import dataclass
from datetime import timedelta
from typing import Any

import httpx
import pytest
from helpers_ui import make_ctx, seed_listing, telegram_secrets
from telegram.error import InvalidToken

from kelepir.config.settings import ResolvedPaths, Secrets, Settings
from kelepir.core.context import AppContext
from kelepir.core.timeutil import now
from kelepir.db import repo
from kelepir.db.connection import Database
from kelepir.notify.telegram_bot import ChatCandidate
from kelepir.ui.app import create_app
from kelepir.ui.backend import PanelBackend, imap_login_check, valid_imap_host

BASE = "http://127.0.0.1:8765"
CSRF_RE = re.compile(r'name="csrf" value="([^"]+)"')
FLASH_RE = re.compile(r'<div class="flash flash-(\w+)" role="status">(.*?)</div>', re.S)
BOT_TOKEN = "123456789:AAFakeTokenForTests_abcdefghijk"


def _client(app: Any) -> httpx.AsyncClient:
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url=BASE, headers={"Origin": BASE})


async def _csrf(ac: httpx.AsyncClient) -> str:
    match = CSRF_RE.search((await ac.get("/ayarlar")).text)
    assert match
    return match.group(1)


async def _post(ac: httpx.AsyncClient, url: str, **data: str) -> tuple[str, str, str]:
    """POST a form; returns (flash kind, flash text, page html after the redirect)."""
    response = await ac.post(url, data={"csrf": await _csrf(ac), **data})
    assert response.status_code == 303, response.text[:300]
    page = (await ac.get(response.headers["location"])).text
    match = FLASH_RE.search(page)
    assert match, "no flash message"
    return match.group(1), html.unescape(match.group(2)), page


# --------------------------------------------------------------------------- fake IMAP


@dataclass
class _Resp:
    result: str
    lines: tuple[bytes, ...] = ()


class FakeImap:
    def __init__(self, *, login_ok: bool = True, select_ok: bool = True, connect_error: Exception | None = None):
        self.login_ok, self.select_ok, self.connect_error = login_ok, select_ok, connect_error
        self.calls: list[Any] = []

    def factory(self, host: str, port: int, timeout: float) -> FakeImap:
        self.calls.append(("connect", host, port))
        if self.connect_error is not None:
            raise self.connect_error
        return self

    async def wait_hello_from_server(self) -> None:
        return None

    async def login(self, user: str, password: str) -> _Resp:
        self.calls.append(("login", user, password))
        return _Resp("OK" if self.login_ok else "NO")

    async def select(self, folder: str) -> _Resp:
        return _Resp("OK" if self.select_ok else "NO")

    async def logout(self) -> _Resp:
        self.calls.append(("logout",))
        return _Resp("OK")


async def test_imap_section_saves_secrets_and_server(db: Database, settings: Settings, paths: ResolvedPaths) -> None:
    ctx = make_ctx(db, settings, paths)
    async with _client(create_app(ctx)) as ac:
        page = (await ac.get("/ayarlar")).text
        assert 'id="eposta"' in page and "E-posta (IMAP)" in page and "imap.mail.me.com" in page
        kind, text, page = await _post(ac, "/ayarlar/eposta", kullanici="kelepir.radar@example.com",
                                       sifre="abcd efgh ijkl mnop", sunucu="imap.mail.me.com", port="993", etkin="1")
        assert kind == "ok" and "yeniden başlatılınca" in text
        assert "abcdefghijklmnop" not in page and "abcd efgh" not in page  # never echoed
        assert "adres ve uygulama şifresi kayıtlı" in page
    secrets_text = paths.secrets_path.read_text(encoding="utf-8")
    assert 'user: "kelepir.radar@example.com"' in secrets_text and 'app_password: "abcdefghijklmnop"' in secrets_text
    assert "# Gmail uygulama şifresi" in secrets_text  # comments kept
    assert ctx.config.secrets.imap_configured and ctx.config.settings.sources.imap.enabled
    assert ctx.config.settings.sources.imap.host == "imap.mail.me.com"
    overrides = await repo.get_settings_overrides(db)
    assert overrides["sources.imap.host"] == "imap.mail.me.com" and overrides["sources.imap.enabled"] is True
    assert "sources.imap.port" not in overrides  # unchanged values create no override


@pytest.mark.parametrize(
    ("fields", "needle"),
    [
        ({"sunucu": "sahibinden.com"}, "IMAP sunucusu geçersiz"),
        ({"sunucu": "https://imap.gmail.com"}, "IMAP sunucusu geçersiz"),
        ({"port": "abc"}, "Port 1–65535"),
        ({"port": "70000"}, "Port 1–65535"),
        ({"kullanici": "iki kelime"}, "kullanıcı adı geçersiz"),
    ],
)
async def test_imap_section_rejects_bad_values(db: Database, settings: Settings, paths: ResolvedPaths,
                                               fields: dict[str, str], needle: str) -> None:
    ctx = make_ctx(db, settings, paths)
    async with _client(create_app(ctx)) as ac:
        kind, text, _ = await _post(ac, "/ayarlar/eposta", **fields)
    assert kind == "error" and needle in text
    assert await repo.get_settings_overrides(db) == {}
    assert not ctx.config.secrets.imap_configured


def test_valid_imap_host() -> None:
    assert valid_imap_host("imap.gmail.com") and valid_imap_host("IMAP.mail.me.com.")
    for bad in ("", "localhost", "imap gmail.com", "imap.gmail.com:993", "http://x.com", "mail.arabam.com",
                "x.sahibinden.com", "-bad.com"):
        assert not valid_imap_host(bad), bad


async def test_imap_test_button(db: Database, settings: Settings, paths: ResolvedPaths) -> None:
    secrets = Secrets.model_validate({"imap": {"user": "kelepir@example.com", "app_password": "abcdefghijklmnop"}})
    fake = FakeImap()
    ctx = make_ctx(db, settings, paths, secrets=secrets)
    async with _client(create_app(ctx, backend=PanelBackend(ctx, imap_factory=fake.factory))) as ac:
        kind, text, _ = await _post(ac, "/ayarlar/eposta/test")
    assert kind == "ok" and "Bağlantı başarılı: imap.gmail.com" in text
    assert ("login", "kelepir@example.com", "abcdefghijklmnop") in fake.calls and ("logout",) in fake.calls
    unconfigured = make_ctx(db, settings, paths)
    async with _client(create_app(unconfigured, backend=PanelBackend(unconfigured, imap_factory=fake.factory))) as ac:
        kind, text, _ = await _post(ac, "/ayarlar/eposta/test")
    assert kind == "error" and "Önce e-posta adresini" in text


async def test_imap_login_check_messages() -> None:
    ok, text = await imap_login_check("imap.gmail.com", 993, "u", "gizli-sifre",
                                      factory=FakeImap(login_ok=False).factory)
    assert not ok and "Giriş reddedildi" in text and "gizli-sifre" not in text
    ok, text = await imap_login_check("imap.gmail.com", 993, "u", "gizli-sifre", factory=FakeImap(select_ok=False).factory)
    assert not ok and "INBOX" in text
    ok, text = await imap_login_check("imap.yok.example", 993, "u", "gizli-sifre",
                                      factory=FakeImap(connect_error=OSError("getaddrinfo failed")).factory)
    assert not ok and "bağlanılamadı" in text and "getaddrinfo" not in text
    ok, text = await imap_login_check("imap.gmail.com", 993, "u", "gizli-sifre",
                                      factory=FakeImap(connect_error=RuntimeError("gizli-sifre")).factory)
    assert not ok and "gizli-sifre" not in text


# --------------------------------------------------------------------------- Telegram chat_id bul


@dataclass
class _Bot:
    running: bool


class FakeLookup:
    def __init__(self, result: list[ChatCandidate] | None = None, error: Exception | None = None) -> None:
        self.result = result or []
        self.error = error
        self.tokens: list[str] = []

    async def __call__(self, token: str, *, http: Any = None) -> list[ChatCandidate]:
        self.tokens.append(token)
        if self.error is not None:
            raise self.error
        return self.result


def _backend(ctx: AppContext, lookup: FakeLookup) -> PanelBackend:
    return PanelBackend(ctx, telegram_lookup=lookup)


async def test_chat_id_lookup_lists_chats_saves_token_and_the_pick(db: Database, settings: Settings,
                                                                   paths: ResolvedPaths) -> None:
    lookup = FakeLookup([ChatCandidate(chat_id=987654321, name="Selim @selim_k", last_at=now() - timedelta(minutes=3))])
    ctx = make_ctx(db, settings, paths)
    async with _client(create_app(ctx, backend=_backend(ctx, lookup))) as ac:
        page = (await ac.get("/ayarlar")).text
        assert "chat_id bul" in page and "Test mesajı gönder" in page and "Telegram etkin" in page
        kind, text, page = await _post(ac, "/ayarlar/telegram/chat-bul", token=BOT_TOKEN)
        assert kind == "ok" and "1 sohbet bulundu" in text and "Bot token'ı kaydedildi" in text
        assert "Selim @selim_k" in page and 'value="987654321"' in page and "Bu sohbeti kullan" in page
        assert BOT_TOKEN not in page
        kind, text, page = await _post(ac, "/ayarlar/telegram/chat-sec", chat_id="987654321")
        assert kind == "ok" and "chat_id kaydedildi (987654321)" in text
        assert "token ve chat_id kayıtlı" in page
    assert lookup.tokens == [BOT_TOKEN]
    secrets_text = paths.secrets_path.read_text(encoding="utf-8")
    assert f'token: "{BOT_TOKEN}"' in secrets_text and "chat_id: 987654321" in secrets_text
    assert ctx.config.secrets.telegram_configured
    assert not ctx.config.settings.telegram.enabled  # picking a chat does not switch Telegram on
    assert await repo.get_settings_overrides(db) == {}


async def test_chat_id_lookup_refusals(db: Database, settings: Settings, paths: ResolvedPaths) -> None:
    lookup = FakeLookup()
    ctx = make_ctx(db, settings, paths)
    async with _client(create_app(ctx, backend=_backend(ctx, lookup))) as ac:
        kind, text, _ = await _post(ac, "/ayarlar/telegram/chat-bul")
        assert kind == "error" and "bot token" in text
        kind, text, _ = await _post(ac, "/ayarlar/telegram/chat-bul", token="12345")
        assert kind == "error" and "biçimi hatalı" in text
        ctx.extras["telegram_bot"] = _Bot(running=True)
        kind, text, _ = await _post(ac, "/ayarlar/telegram/chat-bul", token=BOT_TOKEN)
        assert kind == "error" and "şu an dinliyor" in text
        ctx.extras.pop("telegram_bot")
        kind, text, _ = await _post(ac, "/ayarlar/telegram/chat-bul", token=BOT_TOKEN)
        assert kind == "error" and "/start yazan özel sohbet yok" in text and "Bot token'ı kaydedildi" in text
    assert lookup.tokens == [BOT_TOKEN]  # Telegram is only asked when polling is off and the token looks valid


async def test_chat_id_lookup_with_a_rejected_token(db: Database, settings: Settings, paths: ResolvedPaths) -> None:
    lookup = FakeLookup(error=InvalidToken("Not Found"))
    ctx = make_ctx(db, settings, paths, secrets=telegram_secrets(token="111111:SavedTokenValue_abcdefghijkl"))
    async with _client(create_app(ctx, backend=_backend(ctx, lookup))) as ac:
        kind, text, _ = await _post(ac, "/ayarlar/telegram/chat-bul")  # blank field: the saved token is used
    assert kind == "error" and "token'ı geçersiz" in text and "Not Found" not in text
    assert lookup.tokens == ["111111:SavedTokenValue_abcdefghijkl"]
    assert not paths.secrets_path.exists() or BOT_TOKEN not in paths.secrets_path.read_text(encoding="utf-8")


# --------------------------------------------------------------------------- Durum: inputs


async def test_durum_page_shows_last_received_per_input(db: Database, settings: Settings,
                                                        paths: ResolvedPaths) -> None:
    await repo.mark_email_processed(db, 1, 10, message_id="<a@x>", received_at=now(), kind="sahibinden_alert")
    await repo.mark_email_processed(db, 1, 11, message_id="<b@x>", received_at=now(), kind="push")
    (paths.processed_dir / "2026-11-29_corolla_12").mkdir(parents=True)
    await seed_listing(db)
    ctx = make_ctx(db, settings, paths)
    async with _client(create_app(ctx)) as ac:
        page = (await ac.get("/durum")).text
    section = page.split("<h2>Girdiler</h2>", 1)[1].split("</table>", 1)[0]
    for name in ("sahibinden uyarı e-postası", "arabam uyarı e-postası", "Push e-postası (MacroDroid)",
                 "İzlenen klasör", "Kaynak renew", "Kaynak toyota", "Kaynak otokoc"):
        assert name in section, name
    sahibinden = section.split("sahibinden uyarı e-postası", 1)[1].split("</tr>", 1)[0]
    assert "az önce" in sahibinden and "son 7 günde 1 e-posta" in sahibinden
    arabam = section.split("arabam uyarı e-postası", 1)[1].split("</tr>", 1)[0]
    assert "henüz gelmedi" in arabam
    folder = section.split("İzlenen klasör", 1)[1].split("</tr>", 1)[0]
    assert "son işlenen dosya grubu" in folder


# --------------------------------------------------------------------------- attachments


async def test_attachments_in_both_path_forms_and_missing_files(db: Database, settings: Settings,
                                                                paths: ResolvedPaths) -> None:
    lid = await seed_listing(db)
    image = paths.analiz_dir / str(lid) / "20261129" / "foto.png"
    image.parent.mkdir(parents=True)
    image.write_bytes(b"\x89PNG fake")
    relative_id = await repo.add_attachment(db, lid, kind="arac_foto", path=f"analiz/{lid}/20261129/foto.png",
                                            sha256="r1")
    windows_rel_id = await repo.add_attachment(db, lid, kind="arac_foto",
                                               path=f"analiz\\{lid}\\20261129\\foto.png", sha256="r2")
    absolute_id = await repo.add_attachment(db, lid, kind="arac_foto", path=str(image), sha256="r3")
    foreign = f"C:\\Users\\eski\\kelepir-radar\\data\\analiz\\{lid}\\20261129\\foto.png"
    foreign_id = await repo.add_attachment(db, lid, kind="arac_foto", path=foreign, sha256="r4")
    gone_id = await repo.add_attachment(db, lid, kind="pdf", path=f"analiz/{lid}/20261129/kaynak/ilan.pdf",
                                        sha256="r5")
    escape_id = await repo.add_attachment(db, lid, kind="dosya", path="../../README.md", sha256="r6")
    ctx = make_ctx(db, settings, paths)
    async with _client(create_app(ctx)) as ac:
        for attachment_id in (relative_id, windows_rel_id, absolute_id, foreign_id):
            response = await ac.get(f"/ek/{attachment_id}")
            assert response.status_code == 200 and response.content == b"\x89PNG fake", attachment_id
        missing = await ac.get(f"/ek/{gone_id}")
        assert missing.status_code == 404 and "saklama süresi" in missing.text
        assert (await ac.get(f"/ek/{escape_id}")).status_code == 404
        detail = (await ac.get(f"/ilan/{lid}")).text
    assert f'<img src="/ek/{relative_id}/kucuk"' in detail  # small preview; the link opens the full file
    assert f'href="/ek/{relative_id}"' in detail
    assert "ilan.pdf" in detail and "dosya yok: 14 günlük saklama süresi dolmuş olabilir" in detail
    assert f'href="/ek/{gone_id}"' not in detail
    backend = PanelBackend(ctx)
    assert (await backend.attachment_file(relative_id)) is not None
    assert (await backend.attachment_file(gone_id)) is None


# --------------------------------------------------------------------------- remote access, live bot restart

PANEL_TOKEN = "Panel-Parola_0123456789abc"


async def test_remote_access_section_saves_the_panel_token(db: Database, settings: Settings,
                                                           paths: ResolvedPaths) -> None:
    ctx = make_ctx(db, settings, paths)
    async with _client(create_app(ctx)) as ac:
        page = (await ac.get("/ayarlar")).text
        assert 'id="uzaktan"' in page and "Uzaktan erişim" in page and "ui.allow_remote: true" in page
        suggestion = re.search(r"Öneri \(rastgele, kaydedilmedi\): <code>([^<]+)</code>", page)
        assert suggestion and len(suggestion.group(1)) >= 16
        kind, text, _ = await _post(ac, "/ayarlar/uzaktan", parola="kisa")
        assert kind == "error" and "en az 16 karakter" in text
        kind, text, _ = await _post(ac, "/ayarlar/uzaktan", parola="bosluk iceren parola 123")
        assert kind == "error" and "boşluk" in text
        kind, text, page = await _post(ac, "/ayarlar/uzaktan", parola=PANEL_TOKEN)
        assert kind == "ok" and "ui.allow_remote: true" in text and PANEL_TOKEN not in page
        section = " ".join(page.split('id="uzaktan"', 1)[1].split("</p>", 1)[0].split())
        assert "panel parolası kayıtlı · dinlenen adres 127.0.0.1:8765" in section
    secrets_text = paths.secrets_path.read_text(encoding="utf-8")
    assert f'token: "{PANEL_TOKEN}"' in secrets_text and "# Uzaktan (telefon / Tailscale)" in secrets_text
    assert ctx.config.secrets.panel.usable


async def test_new_panel_token_in_remote_mode_ends_the_session(db: Database, settings: Settings,
                                                               paths: ResolvedPaths) -> None:
    from kelepir.notify.actions import replace_config

    remote = settings.model_copy(update={"ui": settings.ui.model_copy(update={"allow_remote": True})})
    ctx = make_ctx(db, remote, paths, secrets=Secrets.model_validate({"panel": {"token": PANEL_TOKEN}}))
    async with _client(create_app(ctx)) as ac:
        assert (await ac.get("/ayarlar")).status_code == 303  # remote mode: login first, from this PC too
        login = await ac.post("/giris", data={"parola": PANEL_TOKEN, "sonra": "/ayarlar"})
        assert login.status_code == 303 and login.headers["location"] == "/ayarlar"
        token = CSRF_RE.search((await ac.get("/ayarlar")).text)
        assert token
        response = await ac.post("/ayarlar/uzaktan", data={"csrf": token.group(1), "parola": PANEL_TOKEN + "-yeni"})
        assert response.status_code == 303
        follow = await ac.get(response.headers["location"])
        assert follow.status_code == 303 and follow.headers["location"].startswith("/giris?sonra=%2Fayarlar")
    assert ctx.config.secrets.panel.token.get_secret_value() == PANEL_TOKEN + "-yeni"  # type: ignore[union-attr]
    replace_config(ctx, secrets=Secrets())


@dataclass
class _RestartableBot:
    running: bool = False
    restarts: int = 0
    last_error: str | None = None
    becomes_running: bool = True

    async def restart(self) -> None:
        self.restarts += 1
        self.running = self.becomes_running


async def test_saving_telegram_settings_restarts_the_running_apps_bot(db: Database, settings: Settings,
                                                                      paths: ResolvedPaths) -> None:
    ctx = make_ctx(db, settings, paths)
    bot = _RestartableBot()
    ctx.extras["telegram_bot"] = bot
    async with _client(create_app(ctx)) as ac:
        kind, text, _ = await _post(ac, "/ayarlar/telegram", token=BOT_TOKEN, chat_id="4242", etkin="1")
        assert kind == "ok" and "bot yeni ayarlarla dinliyor" in text and bot.restarts == 1
        bot.becomes_running = False
        bot.last_error = "Bot token'ı geçersiz (Ayarlar → Telegram)"
        kind, text, _ = await _post(ac, "/ayarlar/telegram", etkin="1")
        assert kind == "ok" and "bot başlamadı: Bot token'ı geçersiz" in text and bot.restarts == 2
        kind, text, _ = await _post(ac, "/ayarlar/telegram")
        assert kind == "ok" and "bot kapalı" in text and bot.restarts == 3
    assert BOT_TOKEN not in text


async def test_a_slow_bot_start_goes_on_in_the_background(db: Database, settings: Settings, paths: ResolvedPaths,
                                                           monkeypatch: pytest.MonkeyPatch) -> None:
    import asyncio

    from kelepir.ui import backend as backend_mod

    monkeypatch.setattr(backend_mod, "RESTART_WAIT_S", 0.05)

    class _SlowBot(_RestartableBot):
        async def restart(self) -> None:
            await asyncio.sleep(0.3)  # e.g. Telegram answers slowly
            await super().restart()

    ctx = make_ctx(db, settings, paths)
    bot = _SlowBot()
    ctx.extras["telegram_bot"] = bot
    async with _client(create_app(ctx)) as ac:
        kind, text, _ = await _post(ac, "/ayarlar/telegram", token=BOT_TOKEN, chat_id="4242", etkin="1")
        assert kind == "ok" and "bot başlatılıyor" in text and not bot.running
        for _ in range(50):
            if bot.running:
                break
            await asyncio.sleep(0.02)
    assert bot.running and bot.restarts == 1


async def test_picking_the_chat_starts_the_bot_when_telegram_is_on(db: Database, settings: Settings,
                                                                    paths: ResolvedPaths) -> None:
    """/start pairing: token saved, Telegram switched on, then 'chat_id bul' + pick -> the bot listens."""
    enabled = settings.model_copy(update={"telegram": settings.telegram.model_copy(update={"enabled": True})})
    ctx = make_ctx(db, enabled, paths, secrets=Secrets.model_validate({"telegram": {"token": BOT_TOKEN}}))
    bot = _RestartableBot()
    ctx.extras["telegram_bot"] = bot
    async with _client(create_app(ctx)) as ac:
        kind, text, _ = await _post(ac, "/ayarlar/telegram/chat-sec", chat_id="987654321")
    assert kind == "ok" and "chat_id kaydedildi (987654321); bot dinliyor" in text and bot.restarts == 1
    off = make_ctx(db, settings, paths)
    off_bot = _RestartableBot()
    off.extras["telegram_bot"] = off_bot
    async with _client(create_app(off)) as ac:
        kind, text, _ = await _post(ac, "/ayarlar/telegram/chat-sec", chat_id="987654321")
    assert kind == "ok" and "Telegram etkin" in text and off_bot.restarts == 0  # switched off: nothing starts


async def test_settings_page_lists_every_source_switch(db: Database, settings: Settings, paths: ResolvedPaths) -> None:
    view = await PanelBackend(make_ctx(db, settings, paths)).settings_view()
    names = [name for name, _ in view.sources]
    assert names[:3] == ["renew", "toyota", "otokoc"] or {"renew", "toyota", "otokoc"} <= set(names)
    assert names[-3:] == ["imap", "watch_folder", "tsb"]
    assert view.imap_host == settings.sources.imap.host and view.imap_port == settings.sources.imap.port
