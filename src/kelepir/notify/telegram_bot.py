"""Telegram bot (spec 2, 8). Owner: G (interface).

python-telegram-bot v21+ started manually (``initialize(); start(); updater.start_polling()``),
not ``run_polling()``; AIORateLimiter; answers only the configured chat_id. A listing arrives as
the simple card of U13 (``templates.listing_card``, one item per line since U14): the car photo with
the card as its caption (<= 1024), or the card as one message, and one row of buttons "🔗 İlana git"
(a URL button, :func:`card_keyboard`) and "📋 Detay"; Detay answers with
the full analysis as a reply to the card (split to 4096), carrying the action buttons ⭐ Takibe al
· 💬 Not ekle · ❌ Elendi · 🙈 Geç ▾ · 📞 Sonuç ▾ · 🔁 Yeniden · 📄 Ekspertiz. On a parse error a
message is resent as plain text. Replies to a card or to its Detay answer (or 'Not ekle' + the
next message) = user note -> facts -> re-evaluation. Commands: /bugun /aranacaklar (/ara) /stok
/takip /karsilastir /piyasa /durum /rapor /yardim /ekspertizler /ayar /kaynak (with on/off
buttons) /sessiz /duraklat /devam /aldim /eklenti /bitti; their lists use the card's wording
(``templates.card_row``). Tests use a separate bot token; log/alert on 409 Conflict. Optional
locally (secrets.telegram); the token is entered in the panel (Ayarlar → Telegram), the chat is
paired with 'chat_id bul' (/start), and :meth:`TelegramBot.restart` applies new settings without
an app restart. User-facing texts never contain raw exception text (Turkish causes; details in the
log).

Structure: thin PTB adapters (``_on_*``) extract plain values from updates and call the
``handle_*`` methods, which hold the logic and return :class:`Reply` objects (unit-testable
without Telegram). Collaborators are injected (defaults come from the context):

- ``intake(raw) -> ProcessResult``: default ``ctx.pipeline.process_input``.
- ``sessions``: an ``IntakeSessionManager`` (ingest; groups album/files/links within 90 s).
- ``link_reply(url) -> str | None``: immediate checklist for marketplace links (never fetched).
- ``note(listing_id, text) -> Evaluation | None``: default ``ctx.pipeline.add_user_note``.
- ``status_text()`` / ``health_line()``: texts for /durum and the report (ops.health, wired by
  INTEGRATION; notify cannot import ops).
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import re
import traceback
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any, Protocol

from telegram import (
    Bot,
    BotCommand,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    LinkPreviewOptions,
    ReplyKeyboardMarkup,
    ReplyParameters,
    Update,
)
from telegram.error import (
    BadRequest,
    Conflict,
    Forbidden,
    InvalidToken,
    NetworkError,
    RetryAfter,
    TelegramError,
    TimedOut,
)
from telegram.ext import (
    AIORateLimiter,
    Application,
    CallbackQueryHandler,
    CommandHandler,
    ContextTypes,
    MessageHandler,
    filters,
)

from kelepir.config.settings import TelegramSection
from kelepir.core.context import AppContext
from kelepir.core.enums import CallStatus, JobLane, OutcomeKind, Stage
from kelepir.core.errors import KelepirError
from kelepir.core.models import Evaluation, OutboxItem, ProcessResult, RawInput
from kelepir.core.timeutil import now
from kelepir.db import repo
from kelepir.ingest.intake import IntakeSessionManager
from kelepir.ingest.links import checklist_message, extract_links, parse_link
from kelepir.notify import actions, istek, queries, takip
from kelepir.notify.digests import evening_digest
from kelepir.notify.files import confine, ekspertiz_filename, resolve_stored_path, safe_filename
from kelepir.notify.outbox import DeliveryError, flush, record_sent
from kelepir.notify.templates import (
    DETAIL_BUTTON_TEXT,
    LINK_BUTTON_TEXT,
    LISTING_SOURCE_LABELS_TR,
    card_row,
    category_name,
    delta_text,
    detail_texts,
    escape_html,
    format_km,
    format_number,
    format_tl,
    r_phrase,
    split_html_lines,
    strip_html,
    tg_len,
)

log = logging.getLogger(__name__)

IntakeCallback = Callable[[RawInput], Awaitable[ProcessResult]]
LinkReplier = Callable[[str], Awaitable[str | None]]
NoteCallback = Callable[[int, str], Awaitable[Evaluation | None]]
TextProvider = Callable[[], Awaitable[str]]
Keyboard = list[list[tuple[str, str]]]

COMMANDS: tuple[tuple[str, str], ...] = (
    ("bugun", "Bugünün ALINIR / ARA kararları"),
    ("aranacaklar", "Aranacaklar listesi"),
    ("stok", "Kurumsal stoktaki en iyi adaylar"),
    ("ara", "Aranacaklar listesi (kısa yol)"),
    ("takip", "Takip ettiğin ilanlar"),
    ("birak", "Takibi bırak (/birak 12)"),
    ("karsilastir", "Adayları karşılaştır"),
    ("piyasa", "Piyasa özeti"),
    ("durum", "Sistem durumu"),
    ("rapor", "Akşam raporu (şimdi)"),
    ("yardim", "Nasıl kullanılır"),
    ("ekspertizler", "Ekspertiz dosyaları"),
    ("ayar", "Bildirim ön ayarı (az/normal/çok)"),
    ("kaynak", "Kaynakları aç/kapat"),
    ("sessiz", "Bildirimleri sessize al"),
    ("duraklat", "Otomatik taramayı duraklat"),
    ("devam", "Duraklatmayı kaldır"),
    ("aldim", "Aracı aldım"),
    ("eklenti", "Chrome eklentisi"),
    ("bitti", "Gönderimi bitir ve analiz et"),
)
REPLY_KEYBOARD: tuple[tuple[str, ...], ...] = (("Bugün", "Aranacaklar"), ("Stok", "Takip"), ("Rapor", "Durum"))
_KEYBOARD_COMMANDS = {"aranacaklar": "ara", "takip": "takip", "rapor": "rapor", "durum": "durum",
                      "bugün": "bugun", "bugun": "bugun", "stok": "stok"}
_URL_RE = re.compile(r"https?://[^\s<>\"']+", re.IGNORECASE)
SESSION_POLL_S = 5.0
MAX_DOWNLOAD_BYTES = 20 * 1024 * 1024  # Bot API getFile limit
DEFAULT_SILENT_HOURS = 2.0
MESSAGE_LIMIT = 4096
RETRY_START_S = 30.0
RETRY_START_MAX_S = 600.0
START_LOOKBACK = timedelta(hours=24)  # Telegram keeps unconfirmed updates for 24 h
AWAIT_TTL = timedelta(minutes=10)  # 'Not ekle' / 'X'e iner' wait this long for the next message
LIST_LIMIT = 15
SWITCH_LABELS_TR: dict[str, str] = {
    **LISTING_SOURCE_LABELS_TR,
    "imap": "E-posta (IMAP)",
    "watch_folder": "İzlenen klasör",
    "tsb": "TSB kasko listesi",
}
NETWORK_RETRY_TR = "Telegram'a bağlanılamadı; arka planda yeniden deneniyor (internet bağlantısını kontrol edin)"
HANDLER_ERROR_TR = "Bir Telegram mesajı işlenirken hata oluştu (ayrıntılar günlük dosyasında)"


def telegram_error_text(exc: BaseException) -> str:
    """Turkish, token-free explanation of a Telegram error for the panel (no raw exception text)."""
    if isinstance(exc, InvalidToken):
        return "Bot token'ı geçersiz; BotFather'ın verdiği token'ı kontrol edin."
    if isinstance(exc, Conflict):
        return ("Bot şu anda başka bir yerde dinliyor (409): çalışan başka bir Kelepir Radar ya da webhook var; "
                "onu kapatıp tekrar deneyin.")
    if isinstance(exc, Forbidden):
        return "Bot bu sohbete yazamıyor: Telegram'da bota /start yazın (engellediyseniz engeli kaldırın)."
    if isinstance(exc, BadRequest):
        if "chat not found" in str(exc).lower():
            return "chat_id bulunamadı: önce Telegram'da bota /start yazın, sonra chat_id'yi kontrol edin."
        return "Telegram isteği reddetti; token ve chat_id'yi kontrol edin."
    if isinstance(exc, RetryAfter):
        return "Telegram çok sık istek yüzünden bekletiyor; biraz sonra tekrar deneyin."
    if isinstance(exc, TimedOut):
        return "Telegram zamanında yanıt vermedi; internet bağlantısını kontrol edip tekrar deneyin."
    if isinstance(exc, NetworkError):
        return "Telegram'a bağlanılamadı; internet bağlantısını kontrol edin."
    return "Telegram'da beklenmeyen bir hata oluştu; ayrıntılar log dosyasında."


def failure_text(prefix: str, exc: BaseException) -> str:
    """'<prefix>: <Turkish cause> (ayrıntılar günlük dosyasında).' for bot replies; never the raw
    exception text (robustness review 14). Module errors (KelepirError subclasses) carry curated
    Turkish messages; notify may not import app, so this mirrors ``app.runtime.user_error``."""
    if isinstance(exc, KelepirError):
        cause = str(getattr(exc, "message", None) or exc).strip() or "işlem tamamlanamadı"
    elif isinstance(exc, TimeoutError):
        cause = "işlem zaman aşımına uğradı"
    elif isinstance(exc, PermissionError):
        cause = "dosyaya erişilemedi (başka bir program kullanıyor olabilir)"
    elif isinstance(exc, OSError):
        cause = "dosya işlemi başarısız oldu"
    elif isinstance(exc, (ValueError, TypeError, KeyError, IndexError)):
        cause = "veri beklenen biçimde değil"
    else:
        cause = "beklenmeyen bir hata oluştu"
    return f"{prefix}: {cause} (ayrıntılar günlük dosyasında)."


def make_bot(token: str, http: Any = None) -> Bot:
    """A PTB ``Bot`` for one-off calls (test message, chat_id lookup) honouring http.proxy/ca_bundle."""
    kwargs: dict[str, Any] = {}
    ca_bundle = getattr(http, "ca_bundle", None)
    proxy = getattr(http, "proxy", None)
    if ca_bundle:
        import ssl

        kwargs["httpx_kwargs"] = {"verify": ssl.create_default_context(cafile=ca_bundle)}
    if proxy:
        kwargs["proxy"] = proxy
    if not kwargs:
        return Bot(token)
    from telegram.request import HTTPXRequest

    return Bot(token, request=HTTPXRequest(**kwargs))


@dataclass(frozen=True)
class ChatCandidate:
    """A private chat that sent /start to the bot (Ayarlar → 'chat_id bul'). Shown, never stored."""

    chat_id: int
    name: str
    last_at: datetime


def _is_start(text: str | None) -> bool:
    head = (text or "").strip().split(maxsplit=1)
    return bool(head) and head[0].split("@", 1)[0].lower() == "/start"


async def find_start_chats(
    token: str,
    *,
    http: Any = None,
    within: timedelta = START_LOOKBACK,
    at: datetime | None = None,
    bot: Any = None,
) -> list[ChatCandidate]:
    """Private chats that sent /start within ``within`` (newest first).

    Uses getUpdates WITHOUT an offset, so nothing is confirmed (the bot still gets these updates
    later). Call it only while this app's polling is off: Telegram allows one getUpdates consumer.
    Raises PTB errors (map them with :func:`telegram_error_text`).
    """
    at = at or now()
    owned = bot is None
    client = make_bot(token, http) if owned else bot
    try:
        if owned:
            await client.initialize()  # getMe: validates the token (InvalidToken)
        updates = await client.get_updates(timeout=0, limit=100, allowed_updates=["message"])
    finally:
        if owned:
            with contextlib.suppress(Exception):
                await client.shutdown()
    found: dict[int, ChatCandidate] = {}
    for update in updates or ():
        message = getattr(update, "message", None)
        chat = getattr(message, "chat", None)
        if chat is None or getattr(chat, "type", None) != "private" or not _is_start(getattr(message, "text", None)):
            continue
        sent = getattr(message, "date", None)
        if not isinstance(sent, datetime) or at - sent > within:
            continue
        first = str(getattr(chat, "first_name", None) or "").strip()
        username = str(getattr(chat, "username", None) or "").strip()
        name = " ".join(p for p in (first, f"@{username}" if username else "") if p) or f"sohbet {chat.id}"
        previous = found.get(int(chat.id))
        if previous is None or sent > previous.last_at:
            found[int(chat.id)] = ChatCandidate(chat_id=int(chat.id), name=name, last_at=sent)
    return sorted(found.values(), key=lambda c: c.last_at, reverse=True)


class SessionManager(Protocol):
    """What the bot needs from ``kelepir.ingest.intake.IntakeSessionManager``."""

    def add(self, chat_id: str, item: Path | str, *, at: datetime, media_group_id: str | None = None) -> None: ...

    def close_due(self, *, at: datetime) -> list[RawInput]: ...

    def close(self, chat_id: str) -> RawInput | None: ...


@dataclass
class Reply:
    """One outgoing message (HTML unless ``html=False``) or document.

    ``reply_to``: answer this Telegram message (the card a '📋 Detay' belongs to). ``listing_id``:
    the message is about that listing; its message ids are recorded in the outbox so a reply to
    it becomes a note (:func:`kelepir.notify.outbox.record_sent`)."""

    text: str = ""
    html: bool = True
    keyboard: Keyboard | None = None
    reply_keyboard: bool = False
    document: Path | None = None
    filename: str | None = None
    reply_to: int | None = None
    listing_id: int | None = None


@dataclass
class CallbackOutcome:
    """Result of a button press: toast, optional new inline keyboard, extra replies."""

    toast: str | None = None
    keyboard: Keyboard | None = None
    replies: list[Reply] = field(default_factory=list)


# --------------------------------------------------------------------------- keyboards


def detail_keyboard(listing_id: int) -> Keyboard:
    """The '📋 Detay' button (U13): the full analysis on demand."""
    return [[(DETAIL_BUTTON_TEXT, f"d:{listing_id}")]]


FOLLOW_BUTTON_TEXT = "⭐ Takibe al"
FOLLOWING_BUTTON_TEXT = "✅ Takipte"


def card_keyboard(listing_id: int, url: str | None = None, *, tracked: bool = False) -> Keyboard:
    """The buttons under a card (U14): '🔗 İlana git' (a link button, only for an http(s) URL) and
    '📋 Detay'; below them '⭐ Takibe al' / '✅ Takipte' (2026-12-01: the Gözcü follows the listing,
    callback ``tk:`` so the press can redraw this keyboard)."""
    row: list[tuple[str, str]] = []
    if url and _is_link(url):
        row.append((LINK_BUTTON_TEXT, url))
    row.append((DETAIL_BUTTON_TEXT, f"d:{listing_id}"))
    follow = (FOLLOWING_BUTTON_TEXT if tracked else FOLLOW_BUTTON_TEXT, f"tk:{listing_id}")
    return [row, [follow]]


# A reply to a card that only asks to follow it ('takip et', 'bunu takibe al', 'izle') is no note.
_FOLLOW_REPLY = re.compile(
    r"^\W*(?:bunu\s+|bu\s+aracı\s+|bunu\s+da\s+)?(?:takip(?:e|i)?(?:\s*(?:et|al|le|edelim|edin|et\s+takip))?|"
    r"takibe\s+al(?:alım)?|izle|izlemeye\s+al|favori(?:ye\s+al)?)\W*(?:takip\W*)?$",
    re.IGNORECASE,
)


def is_follow_reply(text: str) -> bool:
    """Whether a reply to a card is only 'follow this' ('takip et', 'takibe al', 'izle')."""
    folded = text.replace("İ", "i").replace("I", "ı").lower().strip()
    return len(folded) <= 40 and _FOLLOW_REPLY.match(folded) is not None


def _is_link(data: str) -> bool:
    """A button whose data is an http(s) URL is a link button (callback data never starts so)."""
    return data.lower().startswith(("http://", "https://"))


def main_keyboard(listing_id: int) -> Keyboard:
    """Action buttons under the '📋 Detay' answer (and under verdicts queued by older versions)."""
    return [
        [("⭐ Takibe al", f"t:{listing_id}"), ("💬 Not ekle", f"n:{listing_id}"), ("❌ Elendi", f"x:{listing_id}")],
        [("🙈 Geç ▾", f"g:{listing_id}"), ("📞 Sonuç ▾", f"s:{listing_id}")],
        [("🔁 Yeniden", f"r:{listing_id}"), ("📄 Ekspertiz", f"e:{listing_id}")],
    ]


def source_keyboard(states: Sequence[tuple[str, str, bool]]) -> Keyboard:
    """/kaynak buttons: one per source ``(name, label, enabled)``; a tap flips it."""
    return [[(f"{label}: {'açık ✅' if enabled else 'kapalı ⏸'}", f"kaynak:{name}:{0 if enabled else 1}")]
            for name, label, enabled in states]


def skip_keyboard(listing_id: int) -> Keyboard:
    return [
        [("Pahalı", f"g:{listing_id}:pahali"), ("Uzak", f"g:{listing_id}:uzak")],
        [("Km", f"g:{listing_id}:km"), ("Renk", f"g:{listing_id}:renk")],
        [("Diğer", f"g:{listing_id}:diger"), ("‹ Geri", f"m:{listing_id}")],
    ]


def outcome_keyboard(listing_id: int) -> Keyboard:
    return [
        [("Satılmış", f"s:{listing_id}:satilmis"), ("Cevap yok", f"s:{listing_id}:cevap_yok")],
        [("X'e iner", f"s:{listing_id}:fiyat_iner"), ("Ekspertiz gönderecek", f"s:{listing_id}:ekspertiz_gonderecek")],
        [("‹ Geri", f"m:{listing_id}")],
    ]


def preset_keyboard(presets: dict[str, int]) -> Keyboard:
    labels = {"az": "Az", "normal": "Normal", "cok": "Çok"}
    return [[(f"{labels.get(k, k)} ({v}/gün)", f"ayar:{k}") for k, v in presets.items()]]


def to_markup(keyboard: Keyboard | None) -> InlineKeyboardMarkup | None:
    """Inline keyboard; a button whose data is an http(s) URL opens that URL (:func:`card_keyboard`)."""
    if not keyboard:
        return None
    return InlineKeyboardMarkup(
        [[InlineKeyboardButton(text, url=data) if _is_link(data) else InlineKeyboardButton(text, callback_data=data)
          for text, data in row] for row in keyboard]
    )


def _is_parse_error(exc: BadRequest) -> bool:
    text = str(exc).lower()
    return "parse" in text or "entit" in text or "tag" in text


def notify_help_line(telegram: TelegramSection | None = None) -> str:
    """The '🔔' paragraph of /yardim (HTML): what arrives without being asked, per mode (U13 / U14)."""
    telegram = telegram or TelegramSection()
    if not telegram.minimal:
        return ("🔔 ✅ ALINIR sesli gelir; 📞 ARA, ⚠️ RİSKLİ AMA UCUZ ve 🚨 DOLANDIRICILIK sessiz gelir. ❌ ALINMAZ kart "
                "olarak gelmez, 21:30 özetinde listelenir (kendi gönderdiğin ilanlar hariç: onların kartı her zaman "
                "gelir).")
    firsat = telegram.firsat
    tiers = "/".join(t.value for t in firsat.tiers)
    extra = []
    if firsat.min_confidence.rank > 0:
        extra.append(f"fiyat güveni en az {firsat.min_confidence.label_tr}")
    if firsat.min_budget_p > 0:
        extra.append(f"bütçeye girme olasılığı en az %{format_number(firsat.min_budget_p * 100)}")
    conditions = ", ".join([f"piyasanın en az %{format_number(firsat.min_discount_pct)} altında", *extra])
    return (f"🔔 <b>Sade mod:</b> kendiliğinden yalnız gerçek fırsat gelir: ⭐ FIRSAT ve ✅ ALINIR (sesli), "
            f"⚠️ RİSKLİ AMA UCUZ (sessiz), {tiers} modelde {conditions} olan 📞 ARA ya da olur ihtimali 🟢 "
            "favori model (sessiz). Kartta 🤝 açılış teklifi yazar. ⏳ İnceleniyor (ilan sayfası henüz okunmadı) ve "
            "elenen ilanlar (kaput, tavan, direk, ağır hasar, şüpheli …) kart olmaz. Bir ilana tek kart gelir; "
            "📞 → ✅/⭐ olursa ya da fiyatı en az %3 düşerse bir kez daha. ❌ ALINMAZ kart olarak gelmez; kendi "
            "gönderdiğin ilanın kartı her zaman gelir. Özet, paket, yedek ve durum mesajı gelmez; yalnız kritik "
            "uyarılar (Gözcü doğrulama bekliyor / sessiz, Claude oturumu). Listeler: /bugun, /aranacaklar, /stok, "
            "/rapor.")


def help_text(telegram: TelegramSection | None = None) -> str:
    """/yardim (HTML) for the current Telegram settings (minimal mode by default)."""
    return (
        "<b>Kelepir Radar — kullanım</b>\n"
        "📋 <b>Günlük:</b> /bugun bugünün kararları · /aranacaklar aranacak ilanlar · /stok kurumsal stoktaki "
        "en iyi adaylar · /durum sistem durumu · /rapor akşam raporu\n"
        "📥 <b>İlan gönder:</b> link, ekran görüntüleri (uzun ekran görüntüsü olur), PDF (ekspertiz veya "
        "yazdır→PDF) ya da ilan metni. Fotoğrafları <i>dosya olarak</i> gönderirsen yazılar daha net okunur. "
        "Hepsini gönderince <b>Analiz et</b>'e bas, /bitti yaz ya da 90 sn bekle.\n"
        "🪪 <b>İlan kartı:</b> fotoğraf, karar, model, yıl · km, fiyat, boya, değişen, tramer; altında "
        "<b>🔗 İlana git</b> ve <b>📋 Detay</b> düğmeleri. Tam analiz (gerekçeler, sorular, pazarlık) için 📋 Detay'a "
        "bas; diğer düğmeler Detay mesajının altındadır.\n"
        f"{notify_help_line(telegram)}\n"
        "💬 <b>Not ekle:</b> bir karta ya da Detay mesajına <i>yanıt</i> olarak yaz ya da 💬 Not ekle'ye basıp yaz "
        "(örn. \"kaput orijinal, tramer 2023 12 bin, LPG yok\"); karar yeniden hesaplanır.\n"
        "🔘 <b>Detay düğmeleri:</b> ⭐ Takibe al · 💬 Not ekle · ❌ Elendi · 🙈 Geç · 📞 Sonuç · 🔁 Yeniden · "
        "📄 Ekspertiz\n"
        "⚙️ <b>Ayarlar:</b> /kaynak kaynakları aç/kapat · /ayar bildirim sayısı · /sessiz 3 (saat) · /duraklat · "
        "/devam · /aldim\n"
        "🌙 23:00–08:00 arası da yalnız ✅ ALINIR sesli gelir.\n"
        "👁 <b>sahibinden/arabam linki:</b> yapıştır, yeter. Gözcü (kendi Chrome'un) ilanı açar, inceler; karar "
        "buraya yanıt olarak gelir ve ilan takibe girer (fiyat değişirse, ilan kalkarsa ya da karar değişirse haber "
        "veririm). /takip listeler, /birak 12 takibi bırakır. Sunucu bu sitelere hiç bağlanmaz."
    )


HELP_TEXT = help_text()  # the default (minimal mode); /yardim renders the current settings


class TelegramBot:
    """Lifecycle wrapper around the PTB Application; also an outbox ``Sender``."""

    def __init__(
        self,
        ctx: AppContext,
        *,
        intake: IntakeCallback | None = None,
        sessions: SessionManager | None = None,
        link_reply: LinkReplier | None = None,
        note: NoteCallback | None = None,
        status_text: TextProvider | None = None,
        health_line: TextProvider | None = None,
        bot: Any | None = None,
    ) -> None:
        self.ctx = ctx
        self._intake = intake
        self._sessions = sessions
        self._link_reply = link_reply
        self._note = note
        self._status_text = status_text
        self._health_line = health_line
        self._bot = bot
        self._app: Application | None = None
        self._session_task: asyncio.Task[None] | None = None
        self._retry_task: asyncio.Task[None] | None = None
        self._awaiting: dict[str, tuple[str, int, datetime]] = {}  # chat -> (kind, listing id, since)
        self._restart_lock = asyncio.Lock()
        self._acked_groups: set[str] = set()
        self._ignored_chats: set[int] = set()
        self._alerted: set[str] = set()
        self._background: set[asyncio.Task[Any]] = set()
        self.running = False
        self.conflict = False
        self.last_error: str | None = None

    # ------------------------------------------------------------------ configuration

    @property
    def chat_id(self) -> int | None:
        return self.ctx.config.secrets.telegram.chat_id

    @property
    def chat_key(self) -> str:
        return str(self.chat_id) if self.chat_id is not None else ""

    def _token(self) -> str | None:
        token = self.ctx.config.secrets.telegram.token
        return token.get_secret_value() if token is not None else None

    @property
    def configured(self) -> bool:
        """Enabled in settings and token + chat_id present in data/secrets.yaml."""
        return bool(self.ctx.config.settings.telegram.enabled and self._token() and self.chat_id is not None)

    @property
    def sessions(self) -> SessionManager:
        if self._sessions is None:
            window = self.ctx.config.settings.sources.watch_folder.group_window_s
            self._sessions = IntakeSessionManager(window_s=window)
        return self._sessions

    def _sanitize(self, text: str) -> str:
        """Never leak the bot token (PTB puts it into some error messages)."""
        token = self._token()
        return text.replace(token, "***") if token else text

    # ------------------------------------------------------------------ lifecycle

    def _build_application(self) -> Application:
        token = self._token()
        if not token:
            raise RuntimeError("telegram token missing")
        builder = Application.builder().token(token).rate_limiter(AIORateLimiter(max_retries=3)).job_queue(None)
        http = self.ctx.config.settings.http
        if http.ca_bundle:
            import ssl

            from telegram.request import HTTPXRequest

            kwargs = {"verify": ssl.create_default_context(cafile=http.ca_bundle)}
            builder = builder.request(HTTPXRequest(proxy=http.proxy, httpx_kwargs=kwargs)).get_updates_request(
                HTTPXRequest(proxy=http.proxy, httpx_kwargs=kwargs)
            )
        elif http.proxy:
            builder = builder.proxy(http.proxy).get_updates_proxy(http.proxy)
        return builder.build()

    def _register_handlers(self, app: Application) -> None:
        chat_filter = filters.Chat(chat_id=self.chat_id)
        names = ["start", "rapor", *(name for name, _ in COMMANDS)]
        app.add_handler(CommandHandler(names, self._on_command, filters=chat_filter))
        app.add_handler(CallbackQueryHandler(self._on_callback))
        app.add_handler(MessageHandler(chat_filter & (filters.PHOTO | filters.Document.ALL), self._on_file))
        app.add_handler(MessageHandler(chat_filter & filters.TEXT & ~filters.COMMAND, self._on_text))
        app.add_handler(MessageHandler(~chat_filter, self._on_foreign))
        app.add_error_handler(self._on_error)

    async def start(self) -> None:
        """Initialise, register handlers/commands, start polling (no-op if not configured).

        Never raises for Telegram problems: an invalid token is logged (health shows it); a network
        error (e.g. the PC just booted) is retried in the background with backoff.
        """
        if self.running or self._retry_task is not None:
            return
        if not self.configured:
            log.info("Telegram kapalı (settings.telegram.enabled + data/secrets.yaml token/chat_id gerekli)")
            return
        try:
            await self._start_once()
        except InvalidToken:
            self.last_error = "Bot token'ı geçersiz (Ayarlar → Telegram)"
            log.error("Telegram: %s", self.last_error)
        except (NetworkError, TimedOut) as exc:
            self.last_error = NETWORK_RETRY_TR
            log.warning("Telegram start failed (%s); retrying in the background", self._sanitize(repr(exc)))
            self._retry_task = asyncio.create_task(self._retry_start(), name="kelepir-telegram-retry")

    async def _start_once(self) -> None:
        app = self._build_application()
        self._register_handlers(app)
        try:
            await app.initialize()
            try:
                await app.bot.set_my_commands([BotCommand(name, desc) for name, desc in COMMANDS])
            except TelegramError as exc:
                log.warning("setMyCommands başarısız: %s", self._sanitize(str(exc)))
            await app.start()
            assert app.updater is not None
            await app.updater.start_polling(
                timeout=timedelta(seconds=self.ctx.config.settings.telegram.poll_timeout_s),
                allowed_updates=["message", "callback_query"],
                error_callback=self._on_polling_error,
            )
        except BaseException:
            with contextlib.suppress(Exception):
                if app.running:
                    await app.stop()
                await app.shutdown()
            raise
        self._app = app
        self._bot = app.bot
        self.running = True
        self.conflict = False
        self.last_error = None
        self._session_task = asyncio.create_task(self._session_loop(), name="kelepir-telegram-sessions")
        log.info("Telegram botu başladı")

    async def _retry_start(self) -> None:
        delay = RETRY_START_S
        try:
            while not self.running:
                await asyncio.sleep(delay)
                try:
                    await self._start_once()
                except InvalidToken:
                    self.last_error = "Bot token'ı geçersiz (Ayarlar → Telegram)"
                    return
                except (NetworkError, TimedOut) as exc:
                    self.last_error = NETWORK_RETRY_TR
                    log.info("Telegram start retry failed (%s)", self._sanitize(repr(exc)))
                    delay = min(delay * 2, RETRY_START_MAX_S)
        finally:
            self._retry_task = None

    async def restart(self) -> None:
        """Apply new Telegram settings (Ayarlar → Telegram → Kaydet) without restarting the app:
        stop polling, then start again with the current context (no-op start when not configured)."""
        async with self._restart_lock:
            await self.stop()
            self.last_error = None
            self._ignored_chats.clear()
            await self.start()

    async def stop(self) -> None:
        """Stop polling and shut the application down."""
        self.running = False
        for task in (self._retry_task, self._session_task):
            if task is None:
                continue
            task.cancel()
            try:
                await task
            except (asyncio.CancelledError, Exception):
                pass
        self._retry_task = None
        self._session_task = None
        app, self._app = self._app, None
        if app is None:
            return
        try:
            if app.updater is not None and app.updater.running:
                await app.updater.stop()
            if app.running:
                await app.stop()
            await app.shutdown()
        except Exception:
            log.warning("Telegram botu kapatılırken hata", exc_info=True)

    def _on_polling_error(self, exc: TelegramError) -> None:
        if isinstance(exc, Conflict):
            self.conflict = True
            self.last_error = "409 Conflict: aynı bot token'ı ile başka bir süreç çalışıyor"
            log.error("Telegram %s — diğer süreci kapatın (testler ayrı bot token'ı kullanmalı)", self.last_error)
            # Minimal mode (U14): no status notice in the chat; Durum shows the conflict.
            if "conflict" not in self._alerted and not self.ctx.config.settings.telegram.minimal:
                self._alerted.add("conflict")
                task = asyncio.get_running_loop().create_task(
                    self._safe_message("⚠️ Telegram 409 Conflict: aynı bot ile başka bir program çalışıyor; "
                                       "yalnız bir tane açık kalmalı.")
                )
                self._background.add(task)
                task.add_done_callback(self._background.discard)
        else:
            self.last_error = telegram_error_text(exc)  # shown on Durum: Turkish, never the raw text
            log.warning("Telegram polling error: %s", self._sanitize(repr(exc)))

    async def _on_error(self, update: object, context: ContextTypes.DEFAULT_TYPE) -> None:
        error = context.error
        self.last_error = HANDLER_ERROR_TR
        detail = "".join(traceback.format_exception(error)) if isinstance(error, BaseException) else repr(error)
        log.error("Telegram handler error:\n%s", self._sanitize(detail))  # token masked even in tracebacks

    # ------------------------------------------------------------------ PTB adapters

    def _authorized_chat(self, update: Update) -> int | None:
        chat = update.effective_chat
        if chat is None:
            return None
        if self.chat_id is not None and chat.id == self.chat_id:
            return chat.id
        if chat.id not in self._ignored_chats:
            self._ignored_chats.add(chat.id)
            log.warning("Yetkisiz sohbetten gelen mesaj yok sayıldı (chat_id=%s)", chat.id)
        return None

    async def _on_foreign(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        self._authorized_chat(update)

    async def _on_command(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        chat_id = self._authorized_chat(update)
        message = update.effective_message
        if chat_id is None or message is None or not message.text:
            return
        name = message.text.split()[0][1:].split("@")[0].lower()
        replies = await self.handle_command(name, list(context.args or []))
        await self._send_replies(chat_id, replies)

    async def _on_text(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        chat_id = self._authorized_chat(update)
        message = update.effective_message
        if chat_id is None or message is None or not message.text:
            return
        reply_to = message.reply_to_message.message_id if message.reply_to_message else None
        replies = await self.handle_text(message.text, message_id=message.message_id, reply_to_message_id=reply_to)
        await self._send_replies(chat_id, replies)

    async def _on_file(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        chat_id = self._authorized_chat(update)
        message = update.effective_message
        if chat_id is None or message is None:
            return
        if message.document is not None:
            file_id, name, size = message.document.file_id, message.document.file_name, message.document.file_size
        elif message.photo:
            photo = message.photo[-1]
            file_id, name, size = photo.file_id, f"foto_{message.message_id}.jpg", photo.file_size
        else:
            return
        if size and size > MAX_DOWNLOAD_BYTES:
            await self._send_replies(chat_id, [Reply("⚠️ Dosya 20 MB'tan büyük; Telegram botları indiremiyor.", html=False)])
            return
        dest = self._download_path(name, message.message_id)
        try:
            tg_file = await context.bot.get_file(file_id)
            await tg_file.download_to_drive(custom_path=dest)
        except TelegramError as exc:
            log.warning("Telegram file download failed: %s", self._sanitize(repr(exc)))
            await self._send_replies(chat_id, [Reply(f"⚠️ Dosya indirilemedi: {telegram_error_text(exc)}", html=False)])
            return
        except OSError as exc:
            log.warning("Telegram file could not be stored: %s", type(exc).__name__)
            await self._send_replies(chat_id, [Reply("⚠️ " + failure_text("Dosya kaydedilemedi", exc), html=False)])
            return
        reply_to = message.reply_to_message.message_id if message.reply_to_message else None
        replies = await self.handle_file(dest, media_group_id=message.media_group_id, caption=message.caption,
                                         reply_to_message_id=reply_to)
        await self._send_replies(chat_id, replies)

    async def _on_callback(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        query = update.callback_query
        if query is None:
            return
        chat_id = self._authorized_chat(update)
        if chat_id is None:
            await query.answer()
            return
        message_id = getattr(query.message, "message_id", None) if query.message is not None else None
        outcome = await self.handle_callback(query.data or "", message_id=message_id)
        try:
            await query.answer(outcome.toast)
        except TelegramError:
            log.debug("callback answer failed", exc_info=True)
        if outcome.keyboard is not None and query.message is not None:
            try:
                await query.edit_message_reply_markup(reply_markup=to_markup(outcome.keyboard))
            except BadRequest:
                log.debug("keyboard unchanged", exc_info=True)
        await self._send_replies(chat_id, outcome.replies)

    def _download_path(self, name: str | None, message_id: int) -> Path:
        stamp = now()
        folder = self.ctx.config.paths.raw_dir / "telegram" / stamp.strftime("%Y%m%d")
        folder.mkdir(parents=True, exist_ok=True)
        return folder / f"{stamp:%H%M%S}_{message_id}_{safe_filename(name)}"

    # ------------------------------------------------------------------ sending

    def _require_bot(self) -> Any:
        if self._bot is None:
            raise DeliveryError("Telegram botu çalışmıyor", permanent=False)
        return self._bot

    async def _guard(self, call: Callable[[], Awaitable[Any]]) -> Any:
        """Map PTB errors to DeliveryError (BadRequest is a NetworkError subclass: check it first).

        The DeliveryError text is Turkish (it reaches the outbox row and the Durum page); the raw
        Telegram error goes to the log only, with the token masked."""
        try:
            return await call()
        except TelegramError as exc:
            log.warning("Telegram delivery failed: %s", self._sanitize(repr(exc)))
            permanent = not isinstance(exc, (RetryAfter, TimedOut)) and (
                isinstance(exc, (BadRequest, Forbidden)) or not isinstance(exc, NetworkError))
            raise DeliveryError(telegram_error_text(exc), permanent=permanent) from exc

    @staticmethod
    def _reply_params(message_id: int | None) -> ReplyParameters | None:
        if message_id is None:
            return None
        return ReplyParameters(message_id=int(message_id), allow_sending_without_reply=True)

    async def _send_html(
        self,
        bot: Any,
        chat_id: int | str,
        text: str,
        *,
        silent: bool = False,
        reply_to: int | None = None,
        markup: Any = None,
        html: bool = True,
    ) -> Any:
        common = {
            "chat_id": chat_id,
            "disable_notification": silent,
            "reply_parameters": self._reply_params(reply_to),
            "reply_markup": markup,
            "link_preview_options": LinkPreviewOptions(is_disabled=True),
        }
        if not html:
            return await self._guard(lambda: bot.send_message(text=text, **common))
        try:
            return await self._guard(lambda: bot.send_message(text=text, parse_mode="HTML", **common))
        except DeliveryError as exc:
            cause = exc.__cause__
            if not (isinstance(cause, BadRequest) and _is_parse_error(cause)):
                raise
            log.warning("Telegram HTML hatası, düz metin olarak yeniden gönderiliyor: %s", cause)
            return await self._guard(lambda: bot.send_message(text=strip_html(text), **common))

    async def _send_photo(
        self,
        bot: Any,
        chat_id: int | str,
        photo: Path,
        caption_html: str,
        *,
        silent: bool,
        reply_to: int | None,
        markup: Any = None,
    ) -> Any:
        common = {"chat_id": chat_id, "disable_notification": silent, "reply_parameters": self._reply_params(reply_to),
                  "reply_markup": markup}
        data = photo.read_bytes()
        try:
            return await self._guard(lambda: bot.send_photo(photo=data, caption=caption_html, parse_mode="HTML", **common))
        except DeliveryError as exc:
            cause = exc.__cause__
            if not (isinstance(cause, BadRequest) and _is_parse_error(cause)):
                raise
            return await self._guard(lambda: bot.send_photo(photo=data, caption=strip_html(caption_html), **common))

    def _card_photo(self, payload: dict[str, Any]) -> Path | None:
        """The card's photo: the caller's absolute path, else the first stored attachment path that
        exists inside the data folder (relative POSIX or an older absolute form)."""
        given = payload.get("photo")
        if isinstance(given, str) and given:
            path = Path(given)
            try:
                if path.is_file():
                    return path
            except OSError:
                pass
        data_dir = self.ctx.config.paths.data_dir
        for ref in payload.get("photo_refs") or []:
            if not isinstance(ref, str) or not ref.strip():
                continue
            found = confine(resolve_stored_path(ref, data_dir), (data_dir,))
            if found is not None:
                return found
        return None

    async def _send_card(self, bot: Any, chat_id: int | str, item: OutboxItem, card: str) -> list[int]:
        """U13 card: photo + card caption (or the card alone, no link preview) with one row of
        buttons '🔗 İlana git' (the listing URL, U14) and '📋 Detay'. A photo Telegram refuses (size,
        format) falls back to the text card; a refused message with a link button is sent once more
        with '📋 Detay' only (an odd URL must never cost the card)."""
        payload = item.payload
        silent = bool(payload.get("silent", False))
        reply_to = payload.get("reply_to_message_id")
        keyboard = None
        if payload.get("buttons") and item.listing_id is not None:
            url = payload.get("url")
            try:
                tracked = await repo.is_tracked(self.ctx.db, item.listing_id)
            except Exception:  # the button state must never cost the card
                tracked = False
            keyboard = card_keyboard(item.listing_id, url if isinstance(url, str) else None, tracked=tracked)
        markup = to_markup(keyboard)
        photo = self._card_photo(payload)
        if photo is not None:
            try:
                message = await self._send_photo(bot, chat_id, photo, card, silent=silent, reply_to=reply_to,
                                                 markup=markup)
                return [int(message.message_id)]
            except DeliveryError as exc:
                if not isinstance(exc.__cause__, BadRequest):
                    raise
                log.warning("card photo refused for outbox item %s; sending the card as text", item.id)
            except OSError:
                log.warning("card photo of outbox item %s could not be read; sending the card as text", item.id)
        try:
            message = await self._send_html(bot, chat_id, card, silent=silent, reply_to=reply_to, markup=markup)
        except DeliveryError as exc:
            has_link = bool(keyboard) and any(_is_link(data) for row in keyboard or [] for _text, data in row)
            if not (has_link and isinstance(exc.__cause__, BadRequest) and item.listing_id is not None):
                raise
            log.warning("card of outbox item %s refused with its link button; sending it without", item.id)
            message = await self._send_html(bot, chat_id, card, silent=silent, reply_to=reply_to,
                                            markup=to_markup(detail_keyboard(item.listing_id)))
        return [int(message.message_id)]

    async def send(self, item: OutboxItem) -> Sequence[int]:
        """Deliver one outbox item; returns Telegram message ids."""
        bot = self._require_bot()
        chat_id: int | str | None = item.chat_id or (self.chat_id if self.chat_id is not None else None)
        if chat_id is None:
            raise DeliveryError("Telegram chat_id ayarlı değil", permanent=True)
        payload = item.payload
        card = payload.get("card")
        if isinstance(card, str) and card.strip():
            return await self._send_card(bot, chat_id, item, card)
        silent = bool(payload.get("silent", False))
        reply_to = payload.get("reply_to_message_id")
        texts = [t for t in payload.get("texts") or [] if t]
        keyboard = main_keyboard(item.listing_id) if payload.get("buttons") and item.listing_id is not None else None
        ids: list[int] = []
        try:
            photo = payload.get("photo")
            if photo and Path(photo).is_file():
                message = await self._send_photo(
                    bot, chat_id, Path(photo), payload.get("caption") or "", silent=silent, reply_to=reply_to
                )
                ids.append(int(message.message_id))
            for index, text in enumerate(texts):
                last = index == len(texts) - 1
                message = await self._send_html(
                    bot,
                    chat_id,
                    text,
                    silent=silent,
                    reply_to=reply_to if not ids else None,
                    markup=to_markup(keyboard) if last else None,
                )
                ids.append(int(message.message_id))
        except DeliveryError as exc:
            if ids:  # partly delivered: never resend what already arrived
                log.warning("outbox item %s partly delivered: %s", item.id, exc)
                return ids
            raise
        return ids

    async def _safe_message(self, text: str, *, html: bool = False) -> int | None:
        if self._bot is None or self.chat_id is None:
            return None
        try:
            message = await self._send_html(self._bot, self.chat_id, text, html=html)
            return int(message.message_id)
        except DeliveryError as exc:
            log.warning("Telegram mesajı gönderilemedi: %s", exc)
            return None

    async def _send_replies(self, chat_id: int | str, replies: Sequence[Reply]) -> list[int]:
        """Send replies in order; returns the message ids. Messages of a reply with ``listing_id``
        are recorded in the outbox (a reply to them is a note for that listing)."""
        sent: list[int] = []
        if not replies or self._bot is None:
            return sent
        for reply in replies:
            ids: list[int] = []
            try:
                if reply.document is not None:
                    path = reply.document
                    message = await self._guard(
                        lambda p=path, r=reply: self._bot.send_document(
                            chat_id=chat_id, document=p.read_bytes(), filename=r.filename or p.name,
                            caption=r.text or None,
                        )
                    )
                    sent.append(int(message.message_id))
                    continue
                markup: Any = to_markup(reply.keyboard)
                if markup is None and reply.reply_keyboard:
                    markup = ReplyKeyboardMarkup(
                        [list(row) for row in REPLY_KEYBOARD], resize_keyboard=True, is_persistent=True
                    )
                chunks = (
                    split_html_lines(reply.text, max_len=MESSAGE_LIMIT)
                    if reply.html
                    else _plain_chunks(reply.text, MESSAGE_LIMIT)
                )
                for index, chunk in enumerate(chunks):
                    last = index == len(chunks) - 1
                    message = await self._send_html(self._bot, chat_id, chunk, markup=markup if last else None,
                                                    html=reply.html, reply_to=reply.reply_to if index == 0 else None)
                    ids.append(int(message.message_id))
            except DeliveryError as exc:
                log.warning("Telegram yanıtı gönderilemedi: %s", exc)
            sent.extend(ids)
            if ids and reply.listing_id is not None:
                await self._record_listing_messages(reply.listing_id, chat_id, ids)
        return sent

    async def _record_listing_messages(self, listing_id: int, chat_id: int | str, ids: Sequence[int]) -> None:
        try:
            await record_sent(self.ctx.db, key=f"detail:{listing_id}:{ids[0]}", listing_id=listing_id,
                              chat_id=str(chat_id), message_ids=ids)
        except Exception:  # a missing record only means a reply to it is not taken as a note
            log.warning("Detay mesajları kaydedilemedi (ilan %s)", listing_id, exc_info=True)

    async def send_document(self, path: Path, *, filename: str | None = None, caption: str | None = None) -> int | None:
        """Send a file to the configured chat (nightly backup, ekspertiz). Returns the message id."""
        bot = self._require_bot()
        if self.chat_id is None:
            return None
        message = await self._guard(
            lambda: bot.send_document(
                chat_id=self.chat_id, document=path.read_bytes(), filename=filename or path.name, caption=caption
            )
        )
        return int(message.message_id)

    async def send_test_message(self) -> bool:
        """Ayarlar page 'test' button: send a short message to the configured chat."""
        token, chat_id = self._token(), self.chat_id
        if not token or chat_id is None:
            self.last_error = "Telegram token veya chat_id ayarlı değil"
            return False
        text = "✅ Kelepir Radar test mesajı: bağlantı çalışıyor."
        try:
            if self._bot is not None:
                await self._bot.send_message(chat_id=chat_id, text=text)
            else:
                async with make_bot(token, self.ctx.config.settings.http) as bot:
                    await bot.send_message(chat_id=chat_id, text=text)
        except Exception as exc:
            log.warning("Telegram test mesajı başarısız: %s", self._sanitize(f"{type(exc).__name__}: {exc}"))
            self.last_error = telegram_error_text(exc)
            return False
        return True

    async def flush_outbox(self) -> int:
        """Deliver pending notifications now (after an intake, so verdicts arrive quickly)."""
        if self._bot is None:
            return 0
        try:
            return await flush(self.ctx.db, self, settings=self.ctx.config.settings)
        except Exception:
            log.exception("outbox flush failed")
            return 0

    # ------------------------------------------------------------------ intake sessions

    def _session_add(self, item: Path | str, *, at: datetime, media_group_id: str | None = None,
                     listing_id: int | None = None) -> str | None:
        """Add to the chat's intake session; returns an error text if intake is unavailable.
        ``listing_id``: the item replies to that listing's card (its material joins that listing)."""
        try:
            if listing_id is not None:
                self.sessions.add(self.chat_key, item, at=at, media_group_id=media_group_id, listing_id=listing_id)
            else:
                self.sessions.add(self.chat_key, item, at=at, media_group_id=media_group_id)
        except NotImplementedError:
            return "⚠️ Gönderim alınamadı: alım modülü henüz hazır değil."
        return None

    @staticmethod
    def _session_prompt(prefix: str) -> Reply:
        return Reply(
            f"{prefix} Başka ekran görüntüsü/PDF varsa gönder; bitince <b>Analiz et</b>'e bas, /bitti yaz "
            "ya da 90 sn bekle.",
            keyboard=[[("🔍 Analiz et", "analiz")]],
        )

    async def _session_loop(self) -> None:
        while self.running:
            await asyncio.sleep(SESSION_POLL_S)
            try:
                due = self.sessions.close_due(at=now())
            except NotImplementedError:
                log.warning("intake sessions not available yet; session loop stopped")
                return
            except Exception:
                log.exception("intake session check failed")
                continue
            for raw in due:
                replies = await self.process_raw(raw)
                if self.chat_id is not None:
                    await self._send_replies(self.chat_id, replies)

    async def process_raw(self, raw: RawInput) -> list[Reply]:
        """Run one closed intake session through the pipeline; returns the replies."""
        intake = self._intake or (self.ctx.pipeline.process_input if self.ctx.pipeline is not None else None)
        if intake is None:
            return [Reply("⚠️ İşlem hattı henüz hazır değil; gönderim analiz edilemedi.", html=False)]
        try:
            result = await intake(raw)
        except Exception as exc:
            log.exception("intake failed")
            return [Reply("⚠️ " + failure_text("Analiz başarısız", exc), html=False)]
        replies = [Reply(m, html=False) for m in result.messages]
        replies.extend(Reply(f"⚠️ {e}", html=False) for e in result.errors)
        if not replies:
            replies.append(Reply("🔍 Analiz başladı; karar birazdan gelecek.", html=False))
        await self.flush_outbox()
        return replies

    # ------------------------------------------------------------------ logic: text & files

    async def _reply_for_link(self, url: str) -> str | None:
        if self._link_reply is not None:
            return await self._link_reply(url)
        try:
            info = parse_link(url)
            if info.kind != "marketplace":
                return None
            known = (
                await repo.find_listing(self.ctx.db, info.source.value, info.listing_id) if info.listing_id else None
            )
            last = await repo.latest_evaluation(self.ctx.db, known.id) if known and known.id else None
            return checklist_message(info, known, last)
        except NotImplementedError:
            return "🔗 Link alındı. sahibinden/arabam linkleri açılmaz: bilgi tablosu, boya/değişen şeması, açıklama ve ekspertizi ekran görüntüsü veya dosya olarak gönder."

    async def handle_text(
        self, text: str, *, message_id: int | None = None, reply_to_message_id: int | None = None,
        at: datetime | None = None,
    ) -> list[Reply]:
        at = at or now()
        stripped = text.strip()
        if not stripped:
            return []
        keyboard_command = _KEYBOARD_COMMANDS.get(stripped.casefold())
        if keyboard_command:
            return await self.handle_command(keyboard_command, [])
        pending = self._awaiting.pop(self.chat_key, None)
        if pending is not None and at - pending[2] <= AWAIT_TTL:
            kind, listing_id, _since = pending
            if kind == "not":
                return await self.add_note(listing_id, stripped)
            amount = actions.parse_amount(stripped)
            if amount is None:
                return [Reply("Tutar anlaşılamadı; işlem iptal edildi.", html=False)]
            await actions.record_outcome(self.ctx.db, listing_id, OutcomeKind.FIYAT_INER, format_tl(amount))
            return [Reply(f"📞 Kaydedildi: satıcı {format_tl(amount)} seviyesine inebilir.", html=False)]
        if reply_to_message_id is not None:
            listing_id = await queries.listing_for_message(self.ctx.db, reply_to_message_id, chat_id=self.chat_key)
            if listing_id is not None:
                if is_follow_reply(stripped):
                    _toast, replies = await self.set_follow(listing_id, True, message_id=reply_to_message_id, at=at)
                    return replies
                return await self.add_note(listing_id, stripped)
        replies: list[Reply] = []
        links = list(dict.fromkeys(_URL_RE.findall(stripped)))
        if any(parse_link(u).kind == "marketplace" for u in extract_links(stripped)):
            # U29: a sahibinden/arabam link goes to the Gözcü; one short line, nothing else (no
            # checklist, no question, no intake session).
            return await self._gozcu_requests(stripped, message_id=message_id, at=at)
        for url in links[:5]:
            answer = await self._reply_for_link(url.rstrip(").,;"))
            if answer:
                replies.append(Reply(answer, html=False))
        error = self._session_add(stripped, at=at)
        if error:
            replies.append(Reply(error, html=False))
            return replies
        replies.append(self._session_prompt("🔗 Link alındı." if links else "📝 Metin alındı."))
        return replies

    async def _gozcu_requests(self, text: str, *, message_id: int | None, at: datetime) -> list[Reply]:
        """U29: every sahibinden/arabam listing link of the message becomes a Gözcü request (the URL
        string is only parsed, never fetched); the answer is one short line replying to the message.
        A marketplace link that is no listing page (search page, photo link) gets one short note."""
        infos = istek.request_links(text)
        if not infos:
            return [Reply("🔗 Bu bir ilan sayfası değil; ilanın kendi linkini gönder.", html=False, reply_to=message_id)]
        try:
            for info in infos[:5]:
                await istek.create_request(self.ctx.db, info, source="telegram", chat_id=self.chat_key or None,
                                           message_id=message_id, at=at)
            await istek.write_request_file(self.ctx.db, self.ctx.config.paths.watch_dir, at=at)
        except Exception as exc:
            log.exception("Gözcü request could not be stored")
            return [Reply("⚠️ " + failure_text("Gözcü'ye gönderilemedi", exc), html=False, reply_to=message_id)]
        return [Reply(istek.ACK_TEXT, html=False, reply_to=message_id)]

    async def set_follow(
        self, listing_id: int, on: bool, *, message_id: int | None = None, at: datetime | None = None,
    ) -> tuple[str, list[Reply]]:
        """'⭐ Takibe al' (card button, Detay menu, a 'takip et' reply): mark the listing ⭐ Takip and,
        for a sahibinden/arabam listing, hand it to the Gözcü (U29 request linked to the listing: it
        is opened now, the verdict replies to ``message_id``, then a follow-up every few hours).
        ``on=False`` stops it. Returns the toast and the replies."""
        at = at or now()
        if not on:
            await takip.unfollow_listing(self.ctx, listing_id, at=at)
            return "Takipten çıkarıldı", []
        try:
            # 2026-12-01 (notify.takip): the same follow as the panel's; the watcher tells the news
            request = await takip.follow_listing(self.ctx, listing_id, source="telegram",
                                                 chat_id=self.chat_key or None, message_id=message_id, at=at)
        except Exception as exc:
            log.exception("follow request could not be stored")
            await repo.set_tracked(self.ctx.db, listing_id, True)
            return "⭐ Takibe alındı", [Reply("⚠️ " + failure_text("Gözcü'ye gönderilemedi", exc), html=False,
                                               reply_to=message_id)]
        try:  # the AI of a car the user follows runs in the user lane
            await takip.promote_user_ai(self.ctx, listing_id)
        except Exception:  # noqa: BLE001
            log.warning("AI of listing %s could not be moved to the user lane", listing_id, exc_info=True)
        if request is None:
            return "⭐ Takibe alındı", [Reply(
                f"⭐ #{listing_id} takibe alındı (bu ilanı Gözcü açamıyor; satılırsa, fiyatı ya da kararı değişirse "
                "haber vereceğim).", html=False, reply_to=message_id)]
        hours = int(self.ctx.config.settings.gozcu.request_followup_h)
        every = "saatte bir" if hours == 1 else f"{hours} saatte bir"
        return "⭐ Takibe alındı", [Reply(
            f"⭐ Takibe alındı. Gözcü şimdi açıp bakacak, sonucu buraya yazacağım; sonra {every} "
            "kontrol edip fiyat değişirse, ilan kalkarsa ya da karar değişirse haber vereceğim.",
            html=False, reply_to=message_id)]

    async def handle_file(
        self, path: Path, *, media_group_id: str | None = None, caption: str | None = None,
        at: datetime | None = None, reply_to_message_id: int | None = None,
    ) -> list[Reply]:
        """A file (photo, PDF …) for the chat's intake session. Replying to a listing card adds the
        session's material to that listing (extra ekspertiz report after talking to the seller): the
        pipeline's follow-up path attaches it, re-evaluates and queues a deep analysis in lane U."""
        at = at or now()
        listing_id: int | None = None
        if reply_to_message_id is not None:
            try:
                listing_id = await queries.listing_for_message(self.ctx.db, reply_to_message_id, chat_id=self.chat_key)
            except Exception:  # noqa: BLE001 - then it is a normal intake item
                log.warning("card lookup for a file reply failed", exc_info=True)
        error = self._session_add(path, at=at, media_group_id=media_group_id, listing_id=listing_id)
        if error:
            return [Reply(error, html=False)]
        if caption and caption.strip():
            self._session_add(caption.strip(), at=at, media_group_id=media_group_id)
        if media_group_id:
            if media_group_id in self._acked_groups:
                return []
            self._acked_groups.add(media_group_id)
        if listing_id is not None:
            return [self._session_prompt(f"📎 #{listing_id} ilanına eklenecek.")]
        return [self._session_prompt("📥 Alındı.")]

    async def add_note(self, listing_id: int, text: str) -> list[Reply]:
        """A reply to a notification: store as a note and answer with the verdict delta."""
        note = self._note or (self.ctx.pipeline.add_user_note if self.ctx.pipeline is not None else None)
        if note is None:
            return [Reply("⚠️ Not işlenemedi: işlem hattı henüz hazır değil.", html=False)]
        old = await repo.latest_evaluation(self.ctx.db, listing_id)
        try:
            new = await note(listing_id, text)
        except Exception as exc:
            log.exception("note failed")
            return [Reply("⚠️ " + failure_text("Not işlenemedi", exc), html=False)]
        if new is None:
            return [Reply("📝 Not kaydedildi.", html=False)]
        if old is None:
            return [Reply(f"📝 Not kaydedildi. Karar: {category_name(new.category)}", html=False)]
        return [Reply("📝 " + delta_text(old, new), html=False)]

    # ------------------------------------------------------------------ logic: commands

    async def handle_command(self, name: str, args: Sequence[str]) -> list[Reply]:
        handlers: dict[str, Callable[[Sequence[str]], Awaitable[list[Reply]]]] = {
            "start": self._cmd_help,
            "yardim": self._cmd_help,
            "bugun": self._cmd_bugun,
            "aranacaklar": self._cmd_ara,
            "stok": self._cmd_stok,
            "ara": self._cmd_ara,
            "takip": self._cmd_takip,
            "birak": self._cmd_birak,
            "karsilastir": self._cmd_karsilastir,
            "piyasa": self._cmd_piyasa,
            "durum": self._cmd_durum,
            "rapor": self._cmd_rapor,
            "ekspertizler": self._cmd_ekspertizler,
            "ayar": self._cmd_ayar,
            "kaynak": self._cmd_kaynak,
            "sessiz": self._cmd_sessiz,
            "duraklat": self._cmd_duraklat,
            "devam": self._cmd_devam,
            "aldim": self._cmd_aldim,
            "eklenti": self._cmd_eklenti,
            "bitti": self._cmd_bitti,
        }
        self._awaiting.pop(self.chat_key, None)  # a command cancels a pending 'Not ekle' / amount
        handler = handlers.get(name.lower())
        if handler is None:
            return [Reply("Bilinmeyen komut. Yardım için /yardim", html=False)]
        try:
            return await handler(args)
        except Exception as exc:
            log.exception("command /%s failed", name)
            return [Reply("⚠️ " + failure_text(f"/{name} çalışmadı", exc), html=False)]

    async def _row_lines(self, rows: Sequence[queries.ListingRow]) -> list[str]:
        """List entries in the card's wording (title + #id, price · km · city + link, boya/değişen +
        tramer); the merged facts are read per row."""
        sheets = await queries.fact_sheets(self.ctx.db, [r.listing_id for r in rows])
        lines: list[str] = []
        for index, row in enumerate(rows, 1):
            status = row.call_status.label_tr if row.call_status not in (None, CallStatus.ARANMADI) else None
            lines.append(card_row(row.listing, row.evaluation, sheets.get(row.listing_id), index=index, status=status))
        return lines

    async def _cmd_help(self, args: Sequence[str]) -> list[Reply]:
        return [Reply(help_text(self.ctx.config.settings.telegram), reply_keyboard=True)]

    async def _cmd_ara(self, args: Sequence[str]) -> list[Reply]:
        rows = await queries.call_list_rows(self.ctx.db, limit=LIST_LIMIT)
        if not rows:
            return [Reply("Aranacak ilan yok.", html=False)]
        lines = ["📞 <b>Aranacaklar</b>", *await self._row_lines(rows)]
        lines.append("Karşılaştırmak için: /karsilastir 12 15 · Kurumsal stok: /stok")
        return [Reply("\n".join(lines))]

    async def _cmd_bugun(self, args: Sequence[str]) -> list[Reply]:
        """Today's new ⭐ FIRSAT / ✅ ALINIR / 📞 ARA / ⚠️ RİSKLİ AMA UCUZ verdicts (corporate stock: /stok;
        ⏳ İnceleniyor and hidden listings never, U15/U16: only their count)."""
        rows = [r for r in await queries.today_rows(self.ctx.db, limit=LIST_LIMIT * 2)
                if r.call_status is not CallStatus.ELENDI][:LIST_LIMIT]
        pending = await queries.pending_count(self.ctx.db)
        waiting = (f"⏳ Okunuyor: {pending} ilan (Gözcü ilan sayfasını açıp okuyunca karar verilir)."
                   if pending else None)
        if not rows:
            text = "Bugün yeni ⭐ FIRSAT / ✅ ALINIR / 📞 ARA kararı yok. Tüm liste: /aranacaklar · Stok: /stok"
            return [Reply("\n".join(t for t in (text, waiting) if t), html=False)]
        lines = [f"📅 <b>Bugün</b> — {len(rows)} aday", *await self._row_lines(rows)]
        if waiting:
            lines.append(escape_html(waiting))
        lines.append("Tam analiz için karttaki 📋 Detay'a bas; not eklemek için karta yanıt yaz.")
        return [Reply("\n".join(lines))]

    async def _cmd_stok(self, args: Sequence[str]) -> list[Reply]:
        """Best candidates of the corporate stock (Renew, Toyota, Otokoç, Ford, Otoshops, Intercity, Nissan)."""
        rows = [r for r in await queries.stock_rows(self.ctx.db, limit=LIST_LIMIT * 2)
                if r.call_status is not CallStatus.ELENDI][:10]
        if not rows:
            return [Reply("Kurumsal stokta şu an ✅ ALINIR / 📞 ARA adayı yok (ya da kaynakların ilk taraması "
                          "henüz bitmedi; /durum).", html=False)]
        lines = ["🏢 <b>Kurumsal stoktaki en iyi adaylar</b>", *await self._row_lines(rows)]
        lines.append("Bu ilanlar için ayrıca bildirim gelmez; panelde: Mevcut stok.")
        return [Reply("\n".join(lines))]

    async def _cmd_takip(self, args: Sequence[str]) -> list[Reply]:
        """U29: the followed Gözcü requests (No = /birak number), then the other ⭐ Takip listings."""
        requests = await istek.list_requests(self.ctx.db, following_only=True, limit=20)
        request_listings = {r.listing_id for r in requests if r.listing_id is not None}
        rows = [r for r in await queries.tracked_rows(self.ctx.db, limit=20) if r.listing_id not in request_listings]
        if not requests and not rows:
            return [Reply("Takipte ilan yok. sahibinden/arabam linki gönder (Gözcü açıp inceler) ya da Detay "
                          "mesajlarındaki ⭐ Takibe al'a bas.", html=False)]
        lines = ["⭐ <b>Takip</b>"]
        for request in requests:
            listing, evaluation = await istek.listing_of(self.ctx.db, request)
            lines.append(istek.takip_line(request, listing, evaluation))
        if requests:
            lines.append("Takibi bırakmak için: /birak &lt;No&gt;")
        if rows:
            lines.extend(await self._row_lines(rows))
        return [Reply("\n".join(lines))]

    async def _cmd_birak(self, args: Sequence[str]) -> list[Reply]:
        """U29 '/birak <No>': stop following a Gözcü request (the listing stays in the panel)."""
        number = next((int(a.lstrip("#")) for a in args if a.lstrip("#").isdigit()), None)
        if number is None:
            return [Reply("Kullanım: /birak 12 (No'yu /takip listesinde görürsün)", html=False)]
        request = await istek.stop_request(self.ctx.db, number)
        if request is None:
            return [Reply(f"No {number} bulunamadı. /takip ile listeye bak.", html=False)]
        if request.listing_id is not None:
            await repo.set_tracked(self.ctx.db, request.listing_id, False)
        await istek.write_request_file(self.ctx.db, self.ctx.config.paths.watch_dir)
        return [Reply(f"Takip bırakıldı: No {number} ({request.site_label} {request.listing_no or ''}).".replace(
            " )", ")"), html=False)]

    async def _cmd_karsilastir(self, args: Sequence[str]) -> list[Reply]:
        ids = [int(a.lstrip("#")) for a in args if a.lstrip("#").isdigit()]
        rows = await queries.rows_for(self.ctx.db, ids) if ids else await queries.call_list_rows(self.ctx.db, limit=5)
        if not rows:
            return [Reply("Karşılaştırılacak ilan yok. Örnek: /karsilastir 12 15", html=False)]
        lines = ["⚖️ <b>Karşılaştırma</b>"]
        for row in rows:
            listing, ev = row.listing, row.evaluation
            price = format_tl(listing.price.cash) if listing.price and listing.price.cash is not None else "fiyat ?"
            parts = [
                f"<b>#{row.listing_id}</b> {escape_html(listing.car_label)}",
                price,
                format_km(listing.km),
                escape_html(listing.city or "şehir ?"),
            ]
            if ev is not None:
                parts.append(escape_html(ev.category.label_tr if ev.category else "elendi"))
                phrase = r_phrase(ev.scores.r)
                if phrase:
                    parts.append(escape_html(phrase))
            lines.append(" · ".join(parts))
        return [Reply("\n".join(lines))]

    async def _cmd_piyasa(self, args: Sequence[str]) -> list[Reply]:
        rows = await queries.market_summary(self.ctx.db)
        if not rows:
            return [Reply("Henüz yeterli fiyat verisi yok.", html=False)]
        lines = ["📈 <b>Piyasa özeti</b> (son 30 gün, son nakit fiyatlar)"]
        lines.extend(
            f"• {escape_html(r.label)}: {r.n} ilan · medyan {format_tl(r.median_price)} "
            f"({format_tl(r.low)} – {format_tl(r.high)})"
            for r in rows
        )
        return [Reply("\n".join(lines))]

    async def _gozcu_line(self) -> str | None:
        try:
            return (await queries.gozcu_status(self.ctx.db, self.ctx.config.settings)).one_line()
        except Exception:  # the Gözcü line is informative; /durum must answer anyway
            log.warning("Gözcü durumu okunamadı", exc_info=True)
            return None

    async def _cmd_durum(self, args: Sequence[str]) -> list[Reply]:
        if self._status_text is not None:
            lines = [await self._status_text()]
        else:
            counts = await self.ctx.db.fetchall("SELECT lane, state, COUNT(*) AS n FROM job GROUP BY lane, state")
            queue = ", ".join(f"{r['lane']}/{r['state']}: {r['n']}" for r in counts) or "boş"
            pending = await self.ctx.db.fetchval("SELECT COUNT(*) FROM outbox WHERE state = 'pending'", default=0)
            lines = [f"Kuyruk: {queue}", f"Bekleyen bildirim: {pending}"]
            if await actions.is_paused(self.ctx.db):
                lines.append("⏸ Otomatik tarama duraklatıldı")
        gozcu = await self._gozcu_line()
        if gozcu:
            lines.append(gozcu)
        return [Reply("\n".join(lines), html=False)]

    async def _cmd_rapor(self, args: Sequence[str]) -> list[Reply]:
        line = await self._health_line() if self._health_line is not None else None
        text = await evening_digest(self.ctx.db, self.ctx.config.settings, at=now(), health_line=line)
        return [Reply(text)]

    async def _ekspertiz_attachments(self, listing_id: int | None = None) -> list[dict[str, Any]]:
        sql = (
            "SELECT id, listing_id, kind, path, created_at FROM attachment WHERE "
            "(kind LIKE '%ekspertiz%' OR kind LIKE '%report%' OR LOWER(path) LIKE '%.pdf')"
        )
        params: list[Any] = []
        if listing_id is not None:
            sql += " AND listing_id = ?"
            params.append(listing_id)
        return await self.ctx.db.fetchall(sql + " ORDER BY id DESC LIMIT 10", params)

    async def _cmd_ekspertizler(self, args: Sequence[str]) -> list[Reply]:
        rows = await self._ekspertiz_attachments()
        if not rows:
            return [Reply("Kayıtlı ekspertiz dosyası yok.", html=False)]
        lines = ["📄 <b>Son ekspertiz dosyaları</b>"]
        keyboard: Keyboard = []
        for row in rows:
            listing = await repo.get_listing(self.ctx.db, row["listing_id"])
            label = listing.car_label if listing is not None else f"ilan #{row['listing_id']}"
            lines.append(f"• #{row['listing_id']} {escape_html(label)}")
            keyboard.append([(f"📄 #{row['listing_id']}", f"e:{row['listing_id']}")])
        unique: Keyboard = []
        for row_buttons in keyboard:
            if row_buttons not in unique:
                unique.append(row_buttons)
        return [Reply("\n".join(lines), keyboard=unique[:8])]

    async def _cmd_ayar(self, args: Sequence[str]) -> list[Reply]:
        notifications = self.ctx.config.settings.notifications
        if args:
            choice = args[0].casefold().replace("ç", "c")
            errors = await actions.set_loud_preset(self.ctx, choice)
            if errors:
                return [Reply("⚠️ " + "; ".join(errors), html=False)]
            return [Reply(f"🔔 Bildirim ön ayarı: {choice} ({notifications.loud_budget_presets.get(choice)}/gün sesli)",
                          html=False)]
        current = notifications.loud_budget_preset
        return [
            Reply(
                f"🔔 Bildirim ön ayarı: <b>{escape_html(current)}</b> (günde en çok {notifications.loud_budget} sesli "
                "bildirim). Değiştirmek için seç:",
                keyboard=preset_keyboard(notifications.loud_budget_presets),
            )
        ]

    def _source_states(self) -> list[tuple[str, str, bool]]:
        sources = self.ctx.config.settings.sources
        states = []
        for name in actions.source_switch_names(self.ctx.config.settings):
            section = getattr(sources, name, None)
            if section is not None:
                states.append((name, SWITCH_LABELS_TR.get(name, name), bool(section.enabled)))
        return states

    async def _cmd_kaynak(self, args: Sequence[str]) -> list[Reply]:
        if len(args) >= 2:
            verb, name = args[0].casefold(), args[1].casefold()
            if verb not in ("kapat", "ac", "aç"):
                return [Reply("Kullanım: /kaynak kapat renew  ·  /kaynak ac renew", html=False)]
            enabled = verb != "kapat"
            errors = await actions.set_source_enabled(self.ctx, name, enabled)
            if errors:
                return [Reply("⚠️ " + "; ".join(errors), html=False)]
            return [Reply(f"Kaynak {name}: {'açık' if enabled else 'kapalı'}", html=False)]
        states = self._source_states()
        lines = ["Kaynaklar (dokunarak aç/kapat):"]
        lines.extend(f"• {label} ({name}): {'açık' if on else 'kapalı'}" for name, label, on in states)
        lines.append("Yazarak da olur: /kaynak kapat renew  ·  /kaynak ac renew")
        return [Reply("\n".join(lines), html=False, keyboard=source_keyboard(states))]

    async def _cmd_sessiz(self, args: Sequence[str]) -> list[Reply]:
        if args and args[0].casefold() in ("kapat", "kapa", "off", "0"):
            await actions.set_silent(self.ctx.db, None)
            return [Reply("🔔 Sessiz mod kapatıldı.", html=False)]
        hours = DEFAULT_SILENT_HOURS
        if args:
            try:
                hours = max(0.25, min(48.0, float(args[0].replace(",", "."))))
            except ValueError:
                return [Reply("Kullanım: /sessiz 3 (saat) · /sessiz kapat", html=False)]
        until = now() + timedelta(hours=hours)
        await actions.set_silent(self.ctx.db, until)
        return [Reply(f"🔕 Bildirimler {until:%H:%M} saatine kadar sessiz gelecek. (/sessiz kapat)", html=False)]

    async def _cmd_duraklat(self, args: Sequence[str]) -> list[Reply]:
        await actions.set_paused(self.ctx.db, True)
        return [Reply("⏸ Otomatik tarama ve otomatik analizler duraklatıldı. Gönderdiğin ilanlar yine analiz edilir. "
                      "/devam ile açılır.", html=False)]

    async def _cmd_devam(self, args: Sequence[str]) -> list[Reply]:
        await actions.set_paused(self.ctx.db, False)
        return [Reply("▶️ Otomatik tarama devam ediyor.", html=False)]

    async def _cmd_aldim(self, args: Sequence[str]) -> list[Reply]:
        listing_id = next((int(a.lstrip("#")) for a in args if a.lstrip("#").isdigit()), None)
        if listing_id is not None and await repo.get_listing(self.ctx.db, listing_id) is not None:
            await actions.record_outcome(self.ctx.db, listing_id, OutcomeKind.ALDIM)
        await actions.set_paused(self.ctx.db, True)
        return [Reply("🎉 Hayırlı olsun! Otomatik tarama ve bildirimler durduruldu (/devam ile yeniden başlar). "
                      "Noter öncesi: trafik sigortası, ödeme yalnız GÖS ile.", html=False)]

    async def _cmd_eklenti(self, args: Sequence[str]) -> list[Reply]:
        return [Reply("🧩 Chrome eklentisi: ilan ya da arama sonucu sayfasında eklenti düğmesine bas; sayfa "
                      "Downloads\\Kelepir\\gelen klasörüne kaydedilir ve analiz edilir. Gözcü modu (Windows VM'deki "
                      "Chrome) seçtiğin aramaları kendisi izler; bir site doğrulama isterse durur ve buradan haber "
                      "verir. Eklenti yoksa ekran görüntüsü veya yazdır→PDF çıktısı da olur.", html=False)]

    async def _cmd_bitti(self, args: Sequence[str]) -> list[Reply]:
        try:
            raw = self.sessions.close(self.chat_key)
        except NotImplementedError:
            return [Reply("⚠️ Alım modülü henüz hazır değil.", html=False)]
        if raw is None:
            return [Reply("Açık gönderim yok. Ekran görüntüsü, PDF, link veya metin gönderebilirsin.", html=False)]
        return await self.process_raw(raw)

    # ------------------------------------------------------------------ logic: buttons

    async def handle_callback(self, data: str, *, message_id: int | None = None) -> CallbackOutcome:
        """A button press. ``message_id``: the message carrying the button (a '📋 Detay' answer
        replies to it)."""
        if data == "analiz":
            try:
                raw = self.sessions.close(self.chat_key)
            except NotImplementedError:
                return CallbackOutcome(toast="Alım modülü henüz hazır değil")
            if raw is None:
                return CallbackOutcome(toast="Açık gönderim yok")
            return CallbackOutcome(toast="🔍 Analiz ediliyor…", replies=await self.process_raw(raw))
        if data.startswith("ayar:"):
            errors = await actions.set_loud_preset(self.ctx, data.split(":", 1)[1])
            return CallbackOutcome(toast="⚠️ " + "; ".join(errors) if errors else "🔔 Ön ayar değişti")
        if data.startswith("kaynak:"):
            return await self._source_switch(data)
        parts = data.split(":")
        if len(parts) < 2 or not parts[1].isdigit():
            return CallbackOutcome(toast="Geçersiz buton")
        kind, listing_id = parts[0], int(parts[1])
        if await repo.get_listing(self.ctx.db, listing_id) is None:
            return CallbackOutcome(toast="İlan bulunamadı")
        if kind == "d":
            return await self._detail_outcome(listing_id, message_id=message_id)
        if kind in ("t", "tk"):
            on = not await repo.is_tracked(self.ctx.db, listing_id)
            toast, replies = await self.set_follow(listing_id, on, message_id=message_id)
            keyboard = None
            if kind == "tk":  # the card's own button: redraw the card keyboard with the new state
                listing = await repo.get_listing(self.ctx.db, listing_id)
                keyboard = card_keyboard(listing_id, listing.url if listing is not None else None, tracked=on)
            return CallbackOutcome(toast=toast, keyboard=keyboard, replies=replies)
        if kind == "n":
            self._awaiting[self.chat_key] = ("not", listing_id, now())
            return CallbackOutcome(toast="Notunu yaz", replies=[Reply(
                f"💬 #{listing_id} için notunu yaz (ör. \"kaput orijinal, tramer yok, LPG yok\"); karar yeniden "
                "hesaplanır. Vazgeçmek için başka bir komut yaz.", html=False)])
        if kind == "x":
            await actions.eliminate_listing(self.ctx.db, listing_id)
            return CallbackOutcome(toast="❌ Elendi: aranacaklar listesinden çıktı")
        if kind == "m":
            return CallbackOutcome(keyboard=main_keyboard(listing_id))
        if kind == "g":
            if len(parts) == 2:
                return CallbackOutcome(keyboard=skip_keyboard(listing_id))
            label = await actions.skip_listing(self.ctx.db, listing_id, parts[2])
            return CallbackOutcome(toast=f"🙈 Geçildi: {label}", keyboard=main_keyboard(listing_id))
        if kind == "s":
            if len(parts) == 2:
                return CallbackOutcome(keyboard=outcome_keyboard(listing_id))
            try:
                outcome = OutcomeKind(parts[2])
            except ValueError:
                return CallbackOutcome(toast="Geçersiz sonuç")
            if outcome is OutcomeKind.FIYAT_INER:
                self._awaiting[self.chat_key] = ("fiyat_iner", listing_id, now())
                return CallbackOutcome(
                    toast="Tutarı yaz",
                    keyboard=main_keyboard(listing_id),
                    replies=[Reply("Satıcı kaça iner? Yalnız tutarı yaz (örn. 1.100.000).", html=False)],
                )
            await actions.record_outcome(self.ctx.db, listing_id, outcome)
            return CallbackOutcome(toast=f"📞 Kaydedildi: {actions.OUTCOME_LABELS[outcome]}",
                                   keyboard=main_keyboard(listing_id))
        if kind == "r":
            if self.ctx.pipeline is None:
                return CallbackOutcome(toast="İşlem hattı hazır değil")
            enabled = getattr(self.ctx.pipeline, "ai_enabled", None)
            if callable(enabled) and not enabled():  # U34: ai.provider none
                return CallbackOutcome(toast="🤖 Yapay zekâ kapalı: karar kurallara göre")
            job_id = await self.ctx.pipeline.request_deep(listing_id, lane=JobLane.U)
            return CallbackOutcome(toast="🔁 Derin analiz kuyruğa alındı" if job_id else "Zaten kuyrukta / yapılamadı")
        if kind == "e":
            return await self._ekspertiz_outcome(listing_id)
        return CallbackOutcome(toast="Geçersiz buton")

    async def _deep_pending(self, listing_id: int) -> bool:
        value = await self.ctx.db.fetchval(
            "SELECT 1 FROM job WHERE listing_id = ? AND kind = 'analyze' AND state IN ('pending', 'running', 'parked') "
            "LIMIT 1",
            (listing_id,),
        )
        return value is not None

    async def _detail_outcome(self, listing_id: int, *, message_id: int | None) -> CallbackOutcome:
        """'📋 Detay': the full analysis of the listing's latest evaluation (plus the latest deep report
        after a later quick re-evaluation), replying to the card, with the action buttons under it."""
        listing = await repo.get_listing(self.ctx.db, listing_id)
        evaluation = await repo.latest_evaluation(self.ctx.db, listing_id)
        if listing is None or evaluation is None:
            return CallbackOutcome(toast="Bu ilan için değerlendirme yok")
        deep = None
        if evaluation.stage is Stage.QUICK:
            deep = await repo.latest_evaluation(self.ctx.db, listing_id, stage=Stage.DEEP)
        review = None
        try:  # '🤖 AI incelemesi: yapıldı / bekliyor / yapılamadı' (U21)
            row = queries.ListingRow(listing=listing, evaluation=evaluation)
            review = (await queries.ai_reviews(self.ctx.db, [row])).get(listing_id)
        except Exception:  # informative only; Detay must answer anyway
            log.warning("AI review state unreadable for listing %s", listing_id, exc_info=True)
        texts = detail_texts(listing, evaluation, settings=self.ctx.config.settings, deep=deep,
                             deep_pending=await self._deep_pending(listing_id), max_len=MESSAGE_LIMIT,
                             ai_review=review)
        replies = [
            Reply(text, reply_to=message_id if index == 0 else None, listing_id=listing_id,
                  keyboard=main_keyboard(listing_id) if index == len(texts) - 1 else None)
            for index, text in enumerate(texts)
        ]
        return CallbackOutcome(toast="📋 Ayrıntılar gönderiliyor", replies=replies)

    async def _source_switch(self, data: str) -> CallbackOutcome:
        """/kaynak button 'kaynak:<name>:<0|1>': switch the source and redraw the buttons."""
        _, _, rest = data.partition(":")
        name, _, value = rest.partition(":")
        if value not in ("0", "1"):
            return CallbackOutcome(toast="Geçersiz buton")
        enabled = value == "1"
        errors = await actions.set_source_enabled(self.ctx, name, enabled)
        if errors:
            return CallbackOutcome(toast="⚠️ " + "; ".join(errors))
        label = SWITCH_LABELS_TR.get(name, name)
        return CallbackOutcome(toast=f"{label}: {'açıldı' if enabled else 'kapatıldı'}",
                               keyboard=source_keyboard(self._source_states()))

    async def _ekspertiz_outcome(self, listing_id: int) -> CallbackOutcome:
        listing = await repo.get_listing(self.ctx.db, listing_id)
        replies: list[Reply] = []
        paths = self.ctx.config.paths
        roots = (paths.data_dir, paths.processed_dir, paths.watch_dir)
        for row in await self._ekspertiz_attachments(listing_id):
            # Stored relative to the data folder or absolute; only files inside the app folders.
            path = confine(resolve_stored_path(str(row["path"]), paths.data_dir), roots)
            if path is None or listing is None:
                continue
            day = (row.get("created_at") or "")[:10]
            try:
                when = date.fromisoformat(day)
            except ValueError:
                when = now().date()
            name = ekspertiz_filename(listing, day=when, suffix=path.suffix or ".pdf")
            replies.append(Reply(text="", document=path, filename=name))
        if not replies:
            return CallbackOutcome(toast="Bu ilan için ekspertiz dosyası yok")
        return CallbackOutcome(toast="📄 Gönderiliyor", replies=replies)


def _plain_chunks(text: str, limit: int) -> list[str]:
    """Split plain text at line boundaries into chunks of at most ``limit`` UTF-16 units."""
    chunks: list[str] = []
    current = ""
    for line in text.split("\n"):
        while tg_len(line) > limit:
            head, line = line[: limit // 2], line[limit // 2 :]
            if current:
                chunks.append(current)
                current = ""
            chunks.append(head)
        candidate = f"{current}\n{line}" if current else line
        if tg_len(candidate) <= limit:
            current = candidate
        else:
            chunks.append(current)
            current = line
    if current:
        chunks.append(current)
    return chunks or [""]
