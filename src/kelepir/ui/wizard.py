"""First-run wizard ``/kurulum`` (release 1.1, docs/release/CONTRACT-1.1.md section 5). Owner: D.

Twelve steps (mode, AI, storage, platforms, filters, makes + favourites, risky combinations, paint
rules, Gözcü pairing, schedule, Telegram, summary). The answers collect in a draft
(``<data_dir>/.kurulum-taslak.json``, no secrets in it); secrets go straight to ``secrets.yaml``
(atomic, never echoed back: the page shows only '•••• kayıtlı'); 'Kurulumu bitir' writes
``profile.yaml`` through :func:`kelepir.ui.profile_page.save_profile_change` (the live configuration is
rebuilt at once) and removes the draft.

When the panel must open the wizard: :func:`setup_needed` - no ``profile.yaml`` AND no existing data
(no listing, no panel setting in the DB) AND ``KELEPIR_SKIP_WIZARD`` not set. The owner's running
server (no profile, a full database) is therefore never redirected and nothing is generated for it.

The routes live in :mod:`kelepir.ui.app` (shared CSRF/flash helpers); this module holds the pure
logic (form parsing, validation, storage check, secrets writer, launcher file) so the terminal
version (``python -m kelepir kurulum``, :mod:`kelepir.ui.wizard_cli`) asks the same questions.
No side effects at import time.
"""

from __future__ import annotations

import contextlib
import json
import logging
import os
import re
import shutil
import socket
import sys
import tempfile
from collections.abc import Awaitable, Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml
from pydantic import ValidationError

from kelepir.ai import providers
from kelepir.config.loader import (
    ensure_secrets_file,
    load_secrets,
    secrets_file_is_external,
)
from kelepir.config.profile import (
    AiProfile,
    FamilyInfo,
    Profile,
    RiskyEntry,
    catalog_families,
    catalog_makes,
    profile_error_text,
    profile_from_config,
    profile_path,
    risky_entries,
)
from kelepir.config.settings import GOZCU_SITES, Secrets
from kelepir.core.context import AppContext
from kelepir.core.enums import Tier
from kelepir.core.errors import KelepirError
from kelepir.ops.launcher import launcher_path, save_launcher_config
from kelepir.ui.auth import configured_token, token_problem

log = logging.getLogger(__name__)

ENV_SKIP = "KELEPIR_SKIP_WIZARD"
GATE_KEY = "setup_gate"  # ctx.extras: True = the panel redirects to /kurulum while setup is needed
HAS_DATA_KEY = "setup_has_data"
DRAFT_FILE = ".kurulum-taslak.json"
WIZARD_PATH = "/kurulum"
MIN_FREE_BYTES = 2 * 1024**3
RECOMMENDED_FREE_BYTES = 5 * 1024**3
FORM_FIELDS = 800


@dataclass(frozen=True)
class Step:
    key: str
    title: str
    lead: str


STEPS: tuple[Step, ...] = (
    Step("mod", "Kurulum türü", "Uygulama yalnız bu bilgisayarda mı çalışacak, yoksa ağdaki bir sunucuda mı?"),
    Step("yz", "Yapay zekâ", "İlanları kuralların ötesinde değerlendirecek yapay zekâyı seçin (isteğe bağlı)."),
    Step("depolama", "Veri klasörü", "İlanlar, ekran görüntüleri ve yedekler nereye kaydedilsin?"),
    Step("platform", "Platformlar", "Gözcü hangi sitelerdeki aramalarınızı izlesin?"),
    Step("filtre", "Fiyat ve filtreler", "Bütçeniz ve aradığınız aracın sınırları."),
    Step("marka", "Markalar ve favoriler", "Hangi markalara bakıyorsunuz, hangi modeller favoriniz?"),
    Step("riskli", "Kronik sorunlu kombinasyonlar", "Bilinen kronik sorunları olan motor/şanzıman kombinasyonları."),
    Step("boya", "Boya kuralları", "Hangi boya/değişen durumunda araç hiç gösterilmesin?"),
    Step("gozcu", "Gözcü bağlantısı", "Chrome eklentisini uygulamaya bağlayın."),
    Step("takvim", "Çalışma saatleri", "Gözcü hangi saatlerde ve günlerde arama sayfalarını yenilesin?"),
    Step("telegram", "Telegram (isteğe bağlı)", "Fırsatlar telefonunuza Telegram mesajı olarak gelsin mi?"),
    Step("ozet", "Özet", "Seçimlerinizi kontrol edin ve kurulumu bitirin."),
)
STEP_KEYS: tuple[str, ...] = tuple(s.key for s in STEPS)

MODE_CHOICES: tuple[tuple[str, str, str], ...] = (
    ("local", "Yerel (bu bilgisayar)",
     "Panel yalnız bu bilgisayardan açılır (http://127.0.0.1). Tek kişilik kullanım için önerilir; parola gerekmez."),
    ("server", "Sunucu (ağdaki başka makine)",
     "Uygulama ev/iş ağındaki bir sunucuda çalışır; panel ağdaki diğer cihazlardan açılır. Bu yüzden bir "
     "panel parolası zorunludur (en az 16 karakter)."),
)
# Wizard order and wording of the AI providers (kelepir.ai.providers keys).
AI_CHOICES: tuple[tuple[str, str, str], ...] = (
    ("none", "Kapalı — yalnız kurallar",
     "Ücretsiz. Kesin kurallar ve fiyat hesabı çalışır; son kararı kurallar verir ('yapay zekâ kapalı')."),
    ("anthropic", "Claude (Anthropic API anahtarı)",
     "Anahtarı console.anthropic.com → API Keys bölümünden alın. Ücret ilan başına kullanılan kadar."),
    ("openai", "ChatGPT (OpenAI API anahtarı)",
     "Anahtarı platform.openai.com → API keys bölümünden alın. Ücret ilan başına kullanılan kadar."),
    ("gemini", "Gemini (Google API anahtarı)",
     "Anahtarı aistudio.google.com → Get API key bölümünden alın. Ücretsiz kotası olan hesaplar var."),
    ("claude_cli", "Claude aboneliği (bilgisayardaki claude programı)",
     "Claude Pro/Max aboneliğiniz varsa: bilgisayarda Claude Code (claude) kurulu ve oturum açık olmalı. "
     "Anahtar gerekmez; analizler aboneliğinizin kotasından düşer."),
)
CLI_MODELS: tuple[tuple[str, str], ...] = (
    ("opus", "en iyi sonuç · kotadan en çok düşer"),
    ("sonnet", "daha az kota · iyi denge"),
)
PLATFORM_LABELS: dict[str, str] = {"sahibinden": "sahibinden.com", "arabam": "arabam.com"}
WEEKDAY_LABELS: tuple[tuple[str, str], ...] = (
    ("mon", "Pazartesi"), ("tue", "Salı"), ("wed", "Çarşamba"), ("thu", "Perşembe"), ("fri", "Cuma"),
    ("sat", "Cumartesi"), ("sun", "Pazar"),
)
RISKY_INTRO = ("Bu kombinasyonları kronik sorunları yüzünden göstermiyorum: aşağıda her birinin sebebi yazıyor. "
               "Göstermemi istediklerini işaretle (o ilanlar en sıkı fiyat kademesiyle değerlendirilir ve "
               "sorun uyarı olarak yazılır).")


class WizardInputError(ValueError):
    """A Turkish message about the user's answer (shown as it is)."""


# =========================================================================== services (injectable)


KeyChecker = Callable[..., Awaitable[tuple[bool, str]]]
TelegramTester = Callable[[AppContext], Awaitable[tuple[bool, str]]]


async def default_telegram_tester(ctx: AppContext) -> tuple[bool, str]:
    """Send one test message with the saved token/chat id (a fresh bot; nothing is polled)."""
    from kelepir.notify.telegram_bot import TelegramBot  # noqa: PLC0415 - heavy import, only when used

    bot = TelegramBot(ctx)
    if await bot.send_test_message():
        return True, "Test mesajı gönderildi; Telegram'ı kontrol edin."
    return False, f"Test mesajı gönderilemedi: {getattr(bot, 'last_error', None) or 'bilinmeyen hata'}"


@dataclass
class WizardServices:
    """What the wizard calls outside itself (tests replace these)."""

    key_checker: KeyChecker = providers.check_key
    telegram_tester: TelegramTester = default_telegram_tester
    disk_usage: Callable[[str], Any] = shutil.disk_usage
    lan_addresses: Callable[[], list[str]] = field(default_factory=lambda: lan_addresses)
    # Is the claude program here? (claude_cli choice; the generic Docker image has none)
    cli_available: Callable[[Any], bool] = providers.claude_cli_available


# =========================================================================== typed values after an error

# Never echoed back into a page (passwords, keys, tokens) nor kept: the user types them again.
ECHO_SKIP_FIELDS = frozenset({"csrf", "eylem", "panel_password", "panel_password2", "ai_key", "telegram_token"})
ECHO_MAX_VALUES = 800


def echo_values(form: Any) -> dict[str, list[str]]:
    """The submitted form without secrets, as ``{name: [values]}`` (for :class:`FormEcho`)."""
    out: dict[str, list[str]] = {}
    keys = form.keys() if hasattr(form, "keys") else []
    for name in dict.fromkeys(keys):
        if not isinstance(name, str) or name in ECHO_SKIP_FIELDS:
            continue
        getter = getattr(form, "getlist", None)
        raw = getter(name) if getter is not None else [form.get(name)]
        values = [v for v in raw if isinstance(v, str)][:ECHO_MAX_VALUES]
        out[name] = values
    return out


@dataclass(frozen=True)
class FormEcho:
    """What the user just typed on a step that failed validation: the page shows these values again
    instead of the stored draft. Empty (``active`` False) = show the draft values."""

    values: Mapping[str, Sequence[str]] = field(default_factory=dict)
    active: bool = False

    @classmethod
    def of(cls, values: Mapping[str, Sequence[str]] | None) -> FormEcho:
        return cls(values=dict(values or {}), active=values is not None)

    def text(self, name: str, default: Any = "") -> str:
        """An input's value: the typed text when echoing, else ``default`` (None -> '')."""
        if self.active and name in self.values:
            items = self.values[name]
            return str(items[0]) if items else ""
        return "" if default is None else str(default)

    def checked(self, name: str, value: Any, default: bool) -> bool:
        """A checkbox / radio / option state: whether ``value`` was submitted when echoing (unchecked
        boxes are not submitted at all), else ``default``."""
        if self.active:
            return str(value) in [str(v) for v in self.values.get(name, ())]
        return bool(default)


# =========================================================================== when to show it


def skip_env(env: Mapping[str, str] | None = None) -> bool:
    value = str((os.environ if env is None else env).get(ENV_SKIP, "")).strip().lower()
    return value in ("1", "true", "yes", "evet", "on")


async def has_existing_data(ctx: AppContext) -> bool:
    """True when the database already holds listings or panel settings (an installed app, e.g. the
    owner's server): the wizard is then never forced. Errors count as 'has data' (never force)."""
    try:
        if await ctx.db.fetchval("SELECT 1 FROM listing LIMIT 1") is not None:
            return True
        return await ctx.db.fetchval("SELECT 1 FROM settings_override LIMIT 1") is not None
    except Exception:  # noqa: BLE001
        log.warning("existing data check failed; first-run wizard not forced", exc_info=True)
        return True


async def setup_needed(ctx: AppContext, *, env: Mapping[str, str] | None = None) -> bool:
    """Whether the panel should send the user to ``/kurulum`` (first start of a new install)."""
    if skip_env(env):
        return False
    config = ctx.config
    if getattr(config, "profile", None) is not None or profile_path(config.paths).exists():
        return False
    if ctx.extras.get(HAS_DATA_KEY):
        return False
    if await has_existing_data(ctx):
        ctx.extras[HAS_DATA_KEY] = True
        return False
    return True


# =========================================================================== draft


@dataclass
class Draft:
    profile: Profile
    done: list[str] = field(default_factory=list)
    gozcu_announced: bool = False

    def mark(self, step: str) -> None:
        if step not in self.done:
            self.done.append(step)


def draft_path(ctx: AppContext) -> Path:
    return Path(ctx.config.paths.data_dir) / DRAFT_FILE


def initial_profile(ctx: AppContext) -> Profile:
    """The starting answers: the stored profile when the wizard is re-run (Ayarlar), else sensible
    defaults for a new install (AI off until chosen, today's filter defaults)."""
    config = ctx.config
    if getattr(config, "profile", None) is not None or profile_path(config.paths).exists():
        try:
            return profile_from_config(config)
        except Exception:  # noqa: BLE001 - fall back to the defaults
            log.warning("profile defaults unavailable", exc_info=True)
    return Profile(ai=AiProfile(provider="none"))


def load_draft(ctx: AppContext) -> Draft:
    path = draft_path(ctx)
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
        profile = Profile.model_validate(raw.get("profile") or {})
        done = [s for s in raw.get("done") or [] if s in STEP_KEYS]
        return Draft(profile=profile, done=done, gozcu_announced=bool(raw.get("gozcu_announced")))
    except FileNotFoundError:
        pass
    except (OSError, ValueError, ValidationError, AttributeError):
        log.warning("wizard draft unreadable; starting over", exc_info=True)
    return Draft(profile=initial_profile(ctx))


def _atomic_write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as handle:
            handle.write(text)
            handle.flush()
            os.fsync(handle.fileno())
        if sys.platform != "win32":
            mode = path.stat().st_mode & 0o777 if path.exists() else 0o600
            with contextlib.suppress(OSError):
                os.chmod(tmp, mode or 0o600)
        os.replace(tmp, path)
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(tmp)
        raise


def save_draft(ctx: AppContext, draft: Draft) -> None:
    data = {"profile": draft.profile.model_dump(mode="json"), "done": draft.done,
            "gozcu_announced": draft.gozcu_announced}
    _atomic_write(draft_path(ctx), json.dumps(data, ensure_ascii=False, indent=1))


def drop_draft(ctx: AppContext) -> None:
    with contextlib.suppress(OSError):
        draft_path(ctx).unlink()


def step_index(key: str) -> int:
    return STEP_KEYS.index(key)


def next_step(key: str) -> str:
    i = step_index(key)
    return STEP_KEYS[min(i + 1, len(STEP_KEYS) - 1)]


def prev_step(key: str) -> str:
    return STEP_KEYS[max(step_index(key) - 1, 0)]


# =========================================================================== secrets


def secret_flags(secrets_obj: Secrets) -> dict[str, bool]:
    """Which secrets are set (the page shows '•••• kayıtlı', never a value)."""
    keys = secrets_obj.ai_keys
    return {
        "panel_password": configured_token(secrets_obj) is not None,
        "anthropic": keys.anthropic is not None,
        "openai": keys.openai is not None,
        "gemini": keys.gemini is not None,
        "telegram_token": secrets_obj.telegram.token is not None,
        "telegram_chat": secrets_obj.telegram.chat_id is not None,
    }


def _set_top_level(text: str, key: str, value: str) -> str:
    from kelepir.ui.api_gozcu import set_top_level_scalar  # noqa: PLC0415

    return set_top_level_scalar(text, key, value)


def _set_section(text: str, section: str, values: dict[str, Any]) -> str:
    from kelepir.ui.backend import set_yaml_section_values  # noqa: PLC0415

    return set_yaml_section_values(text, section, values)


def write_secrets(
    paths: Any, *, top: Mapping[str, str] | None = None, sections: Mapping[str, Mapping[str, Any]] | None = None
) -> Secrets:
    """Set values in ``secrets.yaml`` (comments kept; atomic temp file + ``os.replace``) and return
    the reloaded secrets. Values are never logged or echoed; problems raise :class:`KelepirError`
    with a Turkish message without any value."""
    if secrets_file_is_external(paths):
        raise KelepirError("Gizli bilgiler KELEPIR_SECRETS_FILE ile dışarıdan yönetiliyor; anahtarları o dosyaya "
                           "siz yazın.")
    path = Path(paths.secrets_path)
    try:
        if not path.exists():
            ensure_secrets_file(paths)
        text = path.read_text(encoding="utf-8")
    except Exception:  # noqa: BLE001 - never echo the file
        raise KelepirError("secrets.yaml okunamadı; dosyayı kontrol edin.") from None
    for key, value in (top or {}).items():
        text = _set_top_level(text, key, value)
    for section, values in (sections or {}).items():
        if values:
            text = _set_section(text, section, dict(values))
    try:
        Secrets.model_validate(yaml.safe_load(text) or {})
    except Exception:  # noqa: BLE001
        raise KelepirError("Gizli bilgi kaydedilemedi: değer geçersiz (secrets.yaml bozulmadı).") from None
    try:
        _atomic_write(path, text)
    except OSError:
        raise KelepirError("secrets.yaml yazılamadı (dosya açık ya da izin yok olabilir).") from None
    return load_secrets(path)


def apply_secrets(ctx: AppContext, secrets_obj: Secrets) -> None:
    from kelepir.notify.actions import replace_config  # noqa: PLC0415

    replace_config(ctx, secrets=secrets_obj)


# =========================================================================== storage


@dataclass(frozen=True)
class StorageCheck:
    ok: bool
    path: str
    free_bytes: int | None
    message: str
    warning: str | None = None


def _gb(value: int) -> str:
    return f"{value / 1024**3:.1f}".replace(".", ",") + " GB"


def check_storage(text: str, *, disk_usage: Callable[[str], Any] = shutil.disk_usage) -> StorageCheck:
    """Folder exists or can be created, is writable, has >= 2 GB free (5 GB recommended).

    Nothing is created here except a short-lived probe file inside an existing folder."""
    raw = (text or "").strip().strip('"')
    if not raw:
        return StorageCheck(False, "", None, "Bir klasör yolu yazın (ör. D:\\KelepirVeri).")
    path = Path(os.path.expandvars(raw)).expanduser()
    if not path.is_absolute():
        return StorageCheck(False, raw, None, "Tam yol yazın (ör. C:\\Users\\ad\\KelepirVeri ya da /srv/kelepir).")
    if path.exists() and not path.is_dir():
        return StorageCheck(False, str(path), None, "Bu yol bir dosya; bir klasör seçin.")
    existing = path
    while not existing.exists():
        if existing.parent == existing:
            return StorageCheck(False, str(path), None, "Bu yolun sürücüsü/diski bulunamadı.")
        existing = existing.parent
    if not os.access(existing, os.W_OK):
        return StorageCheck(False, str(path), None, f"'{existing}' klasörüne yazma izni yok; başka bir klasör seçin.")
    if path.exists():
        probe = path / f".kelepir-yazma-testi-{os.getpid()}"
        try:
            probe.write_bytes(b"ok")
            probe.unlink()
        except OSError:
            return StorageCheck(False, str(path), None, "Bu klasöre dosya yazılamadı; başka bir klasör seçin.")
    try:
        free = int(disk_usage(str(existing)).free)
    except OSError:
        return StorageCheck(False, str(path), None, "Diskteki boş alan okunamadı; başka bir klasör deneyin.")
    if free < MIN_FREE_BYTES:
        return StorageCheck(False, str(path), free,
                            f"Bu diskte yalnız {_gb(free)} boş yer var; en az 2 GB gerekir (5 GB önerilir). "
                            "Başka bir disk/klasör seçin ya da yer açın.")
    warning = None
    if free < RECOMMENDED_FREE_BYTES:
        warning = (f"Boş yer {_gb(free)}: çalışır, ama ekran görüntüleri ve yedekler için en az 5 GB önerilir.")
    state = "var" if path.exists() else "oluşturulacak"
    return StorageCheck(True, str(path), free, f"Klasör {state}; boş yer {_gb(free)}.", warning)


def remember_data_dir(root: Path, data_dir: str) -> tuple[bool, str]:
    """Write the chosen data folder into ``kelepir-launcher.json`` (kelepir.ops.launcher; read by the
    launchers and by ``python -m kelepir`` when ``KELEPIR_DATA_DIR`` is not set). Returns
    ``(written, Turkish note)``; when the install folder is not writable the note tells the user what
    to set instead."""
    try:
        path = save_launcher_config(root, {"data_dir": str(data_dir)})
    except OSError:
        log.warning("launcher file not writable in %s", root, exc_info=True)
        return False, (f"Başlatıcı ayar dosyası ({launcher_path(root)}) yazılamadı. Veri klasörünü kullanmak için "
                       f"KELEPIR_DATA_DIR={data_dir} ortam değişkenini ayarlayın ya da o dosyadaki data_dir "
                       "değerini değiştirin.")
    return True, (f"Veri klasörü '{data_dir}' olarak ayarlandı ({path.name}): uygulamayı kapatıp yeniden "
                  "başlatın (başlatıcı yeni klasörü kullanır).")


# =========================================================================== network


def _private_ipv4(value: str) -> bool:
    import ipaddress  # noqa: PLC0415

    try:
        ip = ipaddress.ip_address(value)
    except ValueError:
        return False
    return ip.version == 4 and not ip.is_loopback and not ip.is_link_local and ip.is_private


def lan_addresses() -> list[str]:
    """This machine's LAN IPv4 addresses (no packet is sent: a UDP 'connect' only picks a route)."""
    found: list[str] = []
    with contextlib.suppress(OSError):
        for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
            address = str(info[4][0])
            if _private_ipv4(address) and address not in found:
                found.append(address)
    with contextlib.suppress(OSError), socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
        sock.connect(("192.0.2.1", 9))  # TEST-NET-1: never routed anywhere; nothing is sent
        address = str(sock.getsockname()[0])
        if _private_ipv4(address) and address not in found:
            found.insert(0, address)
    return found


def app_addresses(profile: Profile, port: int, lan: Iterable[str]) -> list[str]:
    """The 'Uygulama adresi' to type into the extension."""
    if profile.mode == "server":
        addresses = [f"http://{ip}:{port}" for ip in lan]
        return addresses or [f"http://<sunucunun-ağ-adresi>:{port}"]
    return [f"http://127.0.0.1:{port}"]


# =========================================================================== form parsing

_NUMBER_CLEAN = re.compile(r"[\s.,]")


def _text(form: Any, name: str) -> str:
    value = form.get(name)
    return value.strip() if isinstance(value, str) else ""


def _list(form: Any, name: str) -> list[str]:
    getter = getattr(form, "getlist", None)
    values = getter(name) if getter is not None else form.get(name) or []
    if isinstance(values, str):
        values = [values]
    return [v.strip() for v in values if isinstance(v, str) and v.strip()]


def _int(form: Any, name: str, label: str, *, optional: bool = False) -> int | None:
    raw = _text(form, name).lower().replace("tl", "")
    cleaned = _NUMBER_CLEAN.sub("", raw)
    if not cleaned:
        if optional:
            return None
        raise WizardInputError(f"{label} boş bırakılamaz.")
    if not cleaned.isdigit():
        raise WizardInputError(f"{label} bir sayı olmalı (ör. 1150000).")
    return int(cleaned)


def _validated(data: dict[str, Any]) -> Profile:
    try:
        return Profile.model_validate(data)
    except ValidationError as exc:
        raise WizardInputError(f"{profile_error_text(exc).capitalize()}.") from None


def parse_mode(form: Any, profile: Profile, secrets_obj: Secrets) -> tuple[Profile, str | None]:
    """Step 1. Returns the profile and a new panel password to store (None = keep)."""
    mode = _text(form, "mode")
    if mode not in ("local", "server"):
        raise WizardInputError("Kurulum türünü seçin: Yerel ya da Sunucu.")
    password = _text(form, "panel_password")
    repeat = _text(form, "panel_password2")
    new_password: str | None = None
    if password or repeat:
        problem = token_problem(password)
        if problem:
            raise WizardInputError(problem)
        if password != repeat:
            raise WizardInputError("Panel parolası ile tekrarı aynı değil.")
        new_password = password
    if mode == "server" and new_password is None and configured_token(secrets_obj) is None:
        raise WizardInputError("Sunucu modunda panel parolası zorunlu: en az 16 karakterlik bir parola yazın.")
    data = profile.model_dump(mode="json")
    data["mode"] = mode
    return _validated(data), new_password


def model_choices(provider: str) -> list[tuple[str, str]]:
    """(model, short cost note) options of a provider; the first is the default."""
    if provider == providers.PROVIDER_CLAUDE_CLI:
        return list(CLI_MODELS)
    default = providers.default_model(provider)
    if default is None:
        return []
    alternatives = list(providers.ALTERNATIVE_MODELS.get(provider, ()))
    notes = ["önerilen · en iyi sonuç, ilan başına en pahalı", "daha ucuz · iyi denge",
             "en ucuz · daha yüzeysel değerlendirme"]
    out = [(default, notes[0])]
    for index, model in enumerate(alternatives, start=1):
        out.append((model, notes[min(index, len(notes) - 1)]))
    return out


def parse_ai(form: Any, profile: Profile) -> tuple[Profile, str | None]:
    """Step 2. Returns the profile and a typed API key (None = none typed)."""
    provider = _text(form, "ai_provider")
    if provider not in providers.PROVIDERS:
        raise WizardInputError("Bir yapay zekâ seçeneği seçin (Kapalı da olur).")
    model = _text(form, "ai_model") or None
    allowed = [m for m, _note in model_choices(provider)]
    if model is not None and model not in allowed and not (model == profile.ai.model and provider == profile.ai.provider):
        model = None  # a model of another provider (one select lists them all): the provider's default
    key = _text(form, "ai_key") or None
    if key is not None and (len(key) > 400 or any(ch.isspace() for ch in key)):
        raise WizardInputError("API anahtarı boşluk içeremez; anahtarı yeniden kopyalayıp yapıştırın.")
    data = profile.model_dump(mode="json")
    data["ai"] = {
        "provider": provider,
        "model": None if provider == providers.PROVIDER_NONE else model,
        "daily_limit": _int(form, "ai_daily_limit", "Günlük otomatik analiz sınırı"),
        "hourly_user_limit": _int(form, "ai_hourly_limit", "Saatlik elle analiz sınırı"),
    }
    return _validated(data), (key if provider in providers.API_PROVIDERS else None)


def parse_storage(form: Any, profile: Profile, *, disk_usage: Callable[[str], Any]) -> tuple[Profile, StorageCheck]:
    check = check_storage(_text(form, "data_dir"), disk_usage=disk_usage)
    if not check.ok:
        raise WizardInputError(check.message)
    data = profile.model_dump(mode="json")
    data["storage"] = {"data_dir": check.path}
    return _validated(data), check


def parse_platforms(form: Any, profile: Profile) -> Profile:
    chosen = [p for p in _list(form, "platform") if p in GOZCU_SITES]
    if not chosen:
        raise WizardInputError("En az bir platform seçin (ikisi birden önerilir).")
    data = profile.model_dump(mode="json")
    data["platforms"] = chosen
    return _validated(data)


def parse_filters(form: Any, profile: Profile) -> Profile:
    data = profile.model_dump(mode="json")
    f = data["filters"]
    f.update(
        price_min=_int(form, "price_min", "En düşük fiyat"),
        price_max=_int(form, "price_max", "En yüksek fiyat"),
        budget=_int(form, "budget", "Pazarlık sonrası bütçe", optional=True),
        year_min=_int(form, "year_min", "En eski model yılı", optional=True),
        year_max=_int(form, "year_max", "En yeni model yılı", optional=True),
        km_max=_int(form, "km_max", "En yüksek km", optional=True),
        km_max_exempt=_merge_shown(f.get("km_max_exempt") or [], form, "km_exempt", "km_exempt_shown"),
        automatic_only=_text(form, "automatic_only") == "1",
    )
    return _validated(data)


def _merge_shown(current: Sequence[str], form: Any, name: str, shown_name: str) -> list[str]:
    """Checked values of the boxes on the page; values that were not on the page (filtered list)
    stay as they were."""
    shown = set(_list(form, shown_name))
    checked = _list(form, name)
    kept = [v for v in current if v not in shown]
    return list(dict.fromkeys([*kept, *checked]))


def parse_makes(form: Any, profile: Profile) -> Profile:
    data = profile.model_dump(mode="json")
    f = data["filters"]
    f["makes"] = _merge_shown(f.get("makes") or [], form, "make", "make_shown")
    f["favourites"] = _merge_shown(f.get("favourites") or [], form, "favourite", "favourite_shown")
    return _validated(data)


def parse_risky(form: Any, profile: Profile) -> Profile:
    data = profile.model_dump(mode="json")
    data["filters"]["show_risky"] = _list(form, "risky")
    return _validated(data)


def parse_paint(form: Any, profile: Profile) -> Profile:
    data = profile.model_dump(mode="json")
    data["filters"]["paint"] = {"hide_hood_roof": _text(form, "hide_hood_roof") == "1",
                                "hide_heavy_paint": _text(form, "hide_heavy_paint") == "1",
                                "hide_structural": True}
    return _validated(data)


def parse_schedule(form: Any, profile: Profile) -> Profile:
    days = _list(form, "day")
    if not days:
        raise WizardInputError("En az bir gün seçin.")
    data = profile.model_dump(mode="json")
    data["schedule"] = {"active_hours": {"start": _text(form, "active_start"), "end": _text(form, "active_end")},
                        "days": days}
    return _validated(data)


_BOT_TOKEN_RE = re.compile(r"^\d{5,12}:[A-Za-z0-9_-]{20,80}$")


def parse_telegram(form: Any, profile: Profile, secrets_obj: Secrets) -> tuple[Profile, dict[str, Any]]:
    """Step 11. Returns the profile and the secrets to store (``telegram.token`` / ``chat_id``)."""
    enabled = _text(form, "telegram") == "1"
    token = _text(form, "telegram_token")
    chat = _text(form, "telegram_chat_id")
    values: dict[str, Any] = {}
    if token:
        if not _BOT_TOKEN_RE.match(token):
            raise WizardInputError("Bot token'ının biçimi hatalı (BotFather'ın verdiği 123456789:AA… gibi olmalı).")
        values["token"] = token
    if chat:
        if not chat.lstrip("-").isdigit():
            raise WizardInputError("chat_id bir sayı olmalı (ör. 123456789).")
        values["chat_id"] = int(chat)
    has_token = bool(token) or secrets_obj.telegram.token is not None
    has_chat = bool(chat) or secrets_obj.telegram.chat_id is not None
    if enabled and not (has_token and has_chat):
        raise WizardInputError("Telegram'ı açmak için bot token'ı ve chat_id gerekli (ya da kutuyu boş bırakıp geçin).")
    data = profile.model_dump(mode="json")
    data["notify"] = {"telegram": enabled}
    return _validated(data), values


# =========================================================================== view helpers


@dataclass
class CatalogView:
    makes: list[str]
    families_by_make: list[tuple[str, list[FamilyInfo]]]
    shown_families: list[FamilyInfo]
    risky: list[RiskyEntry]


def _fold(text: str) -> str:
    table = str.maketrans({"ı": "i", "ş": "s", "ğ": "g", "ç": "c", "ö": "o", "ü": "u", "İ": "i", "I": "i"})
    return text.translate(table).lower()


def catalog_view(ctx: AppContext, query: str = "") -> CatalogView:
    """Makes, families grouped by make (tier X left out) and the risky list, filtered by ``query``."""
    models = ctx.config.models
    families = [f for f in catalog_families(models) if f.tier != Tier.X.value]
    wanted = _fold(query.strip())
    if wanted:
        families = [f for f in families if wanted in _fold(f"{f.make} {f.model} {f.engine} {f.generation}")]
    grouped: dict[str, list[FamilyInfo]] = {}
    for fam in sorted(families, key=lambda f: (_fold(f.make), _fold(f.model), f.key)):
        grouped.setdefault(fam.make, []).append(fam)
    makes = catalog_makes(models)
    if wanted:
        makes = [m for m in makes if wanted in _fold(m)] or makes
    return CatalogView(makes=makes, families_by_make=list(grouped.items()), shown_families=families,
                       risky=risky_entries(models))


def family_labels(ctx: AppContext, keys: Iterable[str]) -> list[str]:
    labels = {f.key: f.label for f in catalog_families(ctx.config.models)}
    return [labels.get(k, k) for k in keys]


def risky_labels(ctx: AppContext, ids: Iterable[str]) -> list[str]:
    labels = {r.id: r.label for r in risky_entries(ctx.config.models)}
    return [labels.get(i, i) for i in ids]


def ai_label(provider: str) -> str:
    for key, label, _help in AI_CHOICES:
        if key == provider:
            return label
    return provider


def ai_cli_problem(provider: str, available: bool) -> str | None:
    """Why ``claude_cli`` cannot be chosen here (the claude program is missing), or None."""
    if provider == providers.PROVIDER_CLAUDE_CLI and not available:
        return providers.CLAUDE_CLI_MISSING_TEXT
    return None


def ai_key_problem(profile: Profile, secrets_obj: Secrets) -> str | None:
    """Why the chosen API provider cannot run yet (no key stored), or None."""
    provider = profile.ai.provider
    if provider in providers.API_PROVIDERS and getattr(secrets_obj.ai_keys, provider) is None:
        return f"{ai_label(provider)}: API anahtarı kayıtlı değil. Anahtarı yapıştırın ya da 'Kapalı'yı seçin."
    return None


def finish_problems(profile: Profile, secrets_obj: Secrets) -> list[str]:
    """What blocks 'Kurulumu bitir' (Turkish)."""
    problems: list[str] = []
    if profile.mode == "server" and configured_token(secrets_obj) is None:
        problems.append("Sunucu modu için panel parolası kayıtlı değil (1. adım).")
    key_problem = ai_key_problem(profile, secrets_obj)
    if key_problem:
        problems.append(key_problem + " (2. adım)")
    if not profile.platforms:
        problems.append("En az bir platform seçin (4. adım).")
    return problems


def copy_to_data_dir(ctx: AppContext, target_dir: Path) -> list[str]:
    """When another data folder was chosen: put profile.yaml (and secrets.yaml when the new folder has
    none) there too, so the next start (kelepir-launcher.json data_dir) finds them. Returns Turkish notes."""
    notes: list[str] = []
    target_dir.mkdir(parents=True, exist_ok=True)
    source_profile = profile_path(ctx.config.paths)
    if source_profile.exists():
        shutil.copyfile(source_profile, target_dir / source_profile.name)
    secrets_src = Path(ctx.config.paths.secrets_path)
    secrets_dst = target_dir / "secrets.yaml"
    if secrets_src.exists() and not secrets_file_is_external(ctx.config.paths):
        if secrets_dst.exists():
            notes.append(f"'{secrets_dst}' zaten vardı; değiştirilmedi.")
        else:
            shutil.copyfile(secrets_src, secrets_dst)
            if sys.platform != "win32":
                with contextlib.suppress(OSError):
                    os.chmod(secrets_dst, 0o600)
    return notes


__all__ = [
    "AI_CHOICES",
    "DRAFT_FILE",
    "ENV_SKIP",
    "GATE_KEY",
    "MIN_FREE_BYTES",
    "RECOMMENDED_FREE_BYTES",
    "RISKY_INTRO",
    "STEPS",
    "STEP_KEYS",
    "WIZARD_PATH",
    "Draft",
    "FormEcho",
    "StorageCheck",
    "WizardInputError",
    "WizardServices",
    "check_storage",
    "load_draft",
    "remember_data_dir",
    "save_draft",
    "setup_needed",
    "write_secrets",
]
