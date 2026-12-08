"""AI providers for the deep analysis (release 1.1 contract section 3). Owner: B (ai).

``AnalyzeProvider.analyze(request) -> AnalyzeOutcome``: ``request`` is the
:class:`~kelepir.ai.claude_cli.ClaudeRequest` that :mod:`kelepir.ai.tasks` builds today (Turkish task
text, the material files inside ``cwd``, the JSON schema of :mod:`kelepir.ai.schemas`); the outcome is
the validated JSON the pipeline consumes plus token usage and the provider name. EXTRACT (screenshots,
scans, report pages) and MODEL_RESEARCH requests go through the same provider
(:func:`run_api_request`; the ``claude_cli`` callers keep calling ``run_claude`` directly).

Providers (``profile.ai.provider``; no profile = ``claude_cli``, the owner's server):

- ``claude_cli``: :func:`kelepir.ai.claude_cli.run_claude`, unchanged (subscription login, Read +
  WebSearch, WebFetch allowlist, marketplace denylist, no ANTHROPIC_* key in the child env).
- ``anthropic`` / ``openai`` / ``gemini``: the official SDKs (imported lazily, never at import time).
  The same task text and system prompt (``uzman.md``) plus a short API preamble; the files become inline
  images (page screenshots foto-91/92 and gallery photos, already capped by
  ``claude.max_images_per_call``; resized to JPEG, :data:`PHOTO_MAX_SIDE` / :data:`PAGE_SHOT_MAX_SIDE`).
  JSON comes from each API's structured-output feature where the schema fits it, and is always checked
  with :func:`kelepir.ai.schemas.validate`; unparsable or schema-invalid output is retried once.
- ``none``: rules only; the UI says "yapay zekâ kapalı".

Web research: provider-native search only, never a fetch tool.

- Anthropic: ``web_search`` server tool with ``blocked_domains`` = the marketplace denylist
  (:func:`kelepir.ai.claude_cli.blocked_domains`: settings + ``kelepir.net.http.NEVER_FETCH_DOMAINS``).
  No ``web_fetch`` tool.
- OpenAI: ``web_search`` with ``filters.blocked_domains`` (same list) and
  ``external_web_access: false`` (cache-only: the tool fetches no live page, so its ``open_page``
  action can never reach a marketplace host).
- Gemini: ``google_search`` grounding (search only; ``exclude_domains`` is not supported by the
  Gemini API and ``url_context`` is never enabled); the prompt states the denylist rule.

Errors are mapped onto the :class:`~kelepir.ai.claude_cli.ClaudeError` classes, so the job queue keeps
its behaviour (auth -> pause + alert, quota -> park lane A, transient -> backoff, schema/timeout ->
retry with fewer images). The queue caps (``claude.caps.*``) apply to every provider. API keys come
from ``secrets.yaml`` ``ai_keys`` and are never logged (details are redacted) nor put in an
environment.

Wizard / Ayarlar: :data:`PROVIDER_CHOICES`, :func:`default_model` and :func:`check_key` (one tiny call,
Turkish message). Runtime: :func:`get_provider` (profile ``ai`` -> settings ``ai`` -> ``claude_cli``)
and :func:`probe_provider` for the queue's usage-limit/auth probe.
"""

from __future__ import annotations

import asyncio
import base64
import contextlib
import copy
import importlib
import io
import json
import logging
import re
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, ClassVar, Protocol, runtime_checkable

from pydantic import Field

from kelepir.ai import claude_cli
from kelepir.ai.claude_cli import (
    ClaudeAuthError,
    ClaudeError,
    ClaudeNotFoundError,
    ClaudeRequest,
    ClaudeResult,
    ClaudeSchemaError,
    ClaudeTimeoutError,
    ClaudeTransientError,
    ClaudeUsageLimitError,
)
from kelepir.ai.schemas import validate as validate_schema
from kelepir.config.settings import Settings
from kelepir.core.enums import JobKind
from kelepir.core.models import KModel
from kelepir.core.timeutil import now

logger = logging.getLogger(__name__)

# =========================================================================== provider names

PROVIDER_NONE = "none"
PROVIDER_CLAUDE_CLI = "claude_cli"
PROVIDER_ANTHROPIC = "anthropic"
PROVIDER_OPENAI = "openai"
PROVIDER_GEMINI = "gemini"
PROVIDERS: tuple[str, ...] = (PROVIDER_NONE, PROVIDER_CLAUDE_CLI, PROVIDER_ANTHROPIC, PROVIDER_OPENAI, PROVIDER_GEMINI)
API_PROVIDERS: tuple[str, ...] = (PROVIDER_ANTHROPIC, PROVIDER_OPENAI, PROVIDER_GEMINI)
DEFAULT_PROVIDER = PROVIDER_CLAUDE_CLI  # no profile: today's behaviour (the owner's server)

# Provider defaults (2026-12-01): Anthropic per the claude-api skill (Claude Opus 5.5); OpenAI's models
# page names gpt-6.2-astra as the starting point; Gemini's models page recommends gemini-4-carbon for
# complex reasoning and lists it among the models that combine structured output with Google Search.
DEFAULT_MODELS: dict[str, str] = {
    PROVIDER_ANTHROPIC: "claude-opus-5-5",
    PROVIDER_OPENAI: "gpt-6.2-astra",
    PROVIDER_GEMINI: "gemini-4-carbon",
}
# Cheaper alternatives the wizard may offer (same pages).
ALTERNATIVE_MODELS: dict[str, tuple[str, ...]] = {
    PROVIDER_ANTHROPIC: ("claude-sonnet-5-5", "claude-haiku-5-5"),
    PROVIDER_OPENAI: ("gpt-6.2-sol", "gpt-6.1-terra"),
    PROVIDER_GEMINI: ("gemini-4-argon", "gemini-3.8-flash"),
}
PROVIDER_LABELS: dict[str, str] = {
    PROVIDER_NONE: "Yapay zekâ kapalı (yalnız kurallar)",
    PROVIDER_CLAUDE_CLI: "Claude Code (abonelik; bilgisayardaki claude programı)",
    PROVIDER_ANTHROPIC: "Anthropic API (Claude)",
    PROVIDER_OPENAI: "OpenAI API (GPT)",
    PROVIDER_GEMINI: "Google Gemini API",
}
AI_DISABLED_TEXT = "yapay zekâ kapalı"
SDK_PACKAGES: dict[str, str] = {PROVIDER_ANTHROPIC: "anthropic", PROVIDER_OPENAI: "openai",
                                PROVIDER_GEMINI: "google-genai"}


@dataclass(frozen=True)
class ProviderChoice:
    """One option of the wizard's AI step."""

    key: str
    label: str
    needs_key: bool
    default_model: str | None
    alternatives: tuple[str, ...] = ()


PROVIDER_CHOICES: tuple[ProviderChoice, ...] = tuple(
    ProviderChoice(
        key=name,
        label=PROVIDER_LABELS[name],
        needs_key=name in API_PROVIDERS,
        default_model=DEFAULT_MODELS.get(name),
        alternatives=ALTERNATIVE_MODELS.get(name, ()),
    )
    for name in PROVIDERS
)


def default_model(provider: str) -> str | None:
    """The model used when ``profile.ai.model`` is null (None for ``none`` / ``claude_cli``: the CLI
    keeps ``settings.claude.model``)."""
    return DEFAULT_MODELS.get(provider)


# =========================================================================== limits

PHOTO_MAX_SIDE = 1568  # Anthropic's no-resize long side; plenty for paint/panel cues
PAGE_SHOT_MAX_SIDE = 2000  # page screenshots keep more pixels: prices and damage lists are text
JPEG_QUALITY = 85
MAX_IMAGE_BYTES = 3_500_000  # raw JPEG; base64 stays under Anthropic's 5 MB per image
MAX_TOTAL_IMAGE_BYTES = 14_000_000  # raw; ~19 MB base64, under every provider's request limit
IMAGE_SUFFIXES = frozenset({".jpg", ".jpeg", ".png", ".webp", ".gif", ".bmp", ".tif", ".tiff"})
MAX_OUTPUT_TOKENS = 32_000
ANALYZE_EFFORT = "high"  # intelligence-sensitive work (claude-api skill: at least 'high')
ANTHROPIC_WEB_SEARCH_MAX_USES = 5
ANTHROPIC_MAX_CONTINUATIONS = 4  # pause_turn resumes of a server-tool turn
# Anthropic structured-output grammar limits (structured-outputs docs, "Schema complexity limits").
ANTHROPIC_MAX_UNION_PARAMS = 16
ANTHROPIC_MAX_OPTIONAL_PARAMS = 24
ANTHROPIC_FALLBACK_BETA = "server-side-fallback-2026-07-01"
# Models that accept the server-side refusal fallback (claude-api skill).
_ANTHROPIC_FALLBACK_MODELS = frozenset(
    {"claude-fable-5-2", "claude-fable-5-1", "claude-opus-5-5", "claude-opus-5", "claude-sonnet-5-5"}
)
# Adaptive thinking + output_config.effort (Claude 4.6+ and the 5 family).
_ANTHROPIC_MODERN_RE = re.compile(r"^claude-(fable|mythos|opus-5|opus-4-[678]|sonnet-5|sonnet-4-6|haiku-5)")
# web_search_20260209 (dynamic filtering): Fable/Mythos, Opus 5.5/5/4.8/4.7/4.6, Sonnet 5.5/5/4.6.
_ANTHROPIC_SEARCH_2026_RE = re.compile(r"^claude-(fable|mythos|opus-5|opus-4-[678]|sonnet-5|sonnet-4-6)")
CHECK_TIMEOUT_S = 30.0
CHECK_PROMPT = "Bu bir bağlantı testidir. Yalnızca 'tamam' yaz."
_TOP_LEVEL_STRIP = ("$schema", "$id", "title")

# =========================================================================== errors and outcome


class AiDisabledError(ClaudeError):
    """``ai.provider: none``: rules only (the queue gets no ANALYZE / MODEL_RESEARCH jobs then and no
    EXTRACT call is made)."""

    error_class: ClassVar[str] = "disabled"
    default_message: ClassVar[str] = "Yapay zekâ kapalı: yalnız kurallar çalışıyor."


class AnalyzeOutcome(KModel):
    """Validated JSON of one analysis plus provider, model and token usage.

    Mirrors the :class:`~kelepir.ai.claude_cli.ClaudeResult` attributes the pipeline reads
    (``structured_output``, ``usage_summary()``, ``num_turns``, ``total_cost_usd``, ``schema_errors``).
    """

    provider: str
    model: str | None = None
    structured_output: dict[str, Any] | None = None
    usage: dict[str, Any] = Field(default_factory=dict)
    num_turns: int | None = None
    total_cost_usd: float | None = None
    schema_errors: list[str] = Field(default_factory=list)
    attempts: int = 1

    @property
    def ok(self) -> bool:
        return self.structured_output is not None

    def usage_summary(self) -> dict[str, int]:
        """Token counts (input, output, cache read/creation, web searches) for logs and job results."""
        return ClaudeResult(usage=self.usage).usage_summary()

    @classmethod
    def from_claude_result(cls, result: ClaudeResult, *, model: str | None) -> AnalyzeOutcome:
        """Tolerant of duck-typed results (tests patch ``run_claude`` with small fakes)."""
        usage = getattr(result, "usage", None)
        if not isinstance(usage, Mapping):
            summary = getattr(result, "usage_summary", None)
            counts = summary() if callable(summary) else {}
            usage = {"input_tokens": counts.get("input"), "output_tokens": counts.get("output")} if counts else {}
        return cls(
            provider=PROVIDER_CLAUDE_CLI,
            model=model,
            structured_output=getattr(result, "structured_output", None),
            usage={k: v for k, v in dict(usage).items() if v is not None},
            num_turns=getattr(result, "num_turns", None),
            total_cost_usd=getattr(result, "total_cost_usd", None),
            schema_errors=list(getattr(result, "schema_errors", None) or []),
        )


@runtime_checkable
class AnalyzeProvider(Protocol):
    """One AI backend for the deep analysis."""

    name: str
    enabled: bool

    async def analyze(self, request: ClaudeRequest) -> AnalyzeOutcome:
        """Run one request; raises a ClaudeError subclass (queue semantics)."""
        ...

    async def probe(self) -> None:
        """One tiny call (queue probe after a usage-limit/auth pause); raises a ClaudeError subclass."""
        ...


# =========================================================================== small helpers


def _redact(text: str, secret: str | None) -> str:
    if secret and len(secret) >= 6:
        text = text.replace(secret, "***")
    return text


def _shorten(text: str, limit: int = 400) -> str:
    text = " ".join(str(text).split())
    return text if len(text) <= limit else text[: limit - 1] + "…"


def _get(obj: Any, name: str, default: Any = None) -> Any:
    """Attribute or mapping key (SDK objects and plain dicts alike)."""
    if obj is None:
        return default
    if isinstance(obj, Mapping):
        return obj.get(name, default)
    return getattr(obj, name, default)


def _int(value: Any) -> int:
    return int(value) if isinstance(value, (int, float)) and not isinstance(value, bool) else 0


def _secret_value(value: Any) -> str | None:
    if value is None:
        return None
    getter = getattr(value, "get_secret_value", None)
    raw = getter() if callable(getter) else value
    text = str(raw).strip() if raw is not None else ""
    return text or None


async def _aclose(client: Any) -> None:
    for name in ("aclose", "close"):
        closer = getattr(client, name, None)
        if callable(closer):
            with contextlib.suppress(Exception):
                result = closer()
                if asyncio.iscoroutine(result):
                    await result
            return


def api_schema(schema: Mapping[str, Any]) -> dict[str, Any]:
    """The schema for an API's JSON mode: a deep copy without the top-level ``$schema``/``$id``/``title``."""
    return {k: copy.deepcopy(v) for k, v in schema.items() if k not in _TOP_LEVEL_STRIP}


def _schema_counts(schema: Any) -> tuple[int, int]:
    """(union-typed parameters, optional parameters) of a JSON schema (Anthropic's grammar limits)."""
    unions = optional = 0
    if isinstance(schema, Mapping):
        if isinstance(schema.get("type"), list) or "anyOf" in schema:
            unions += 1
        props = schema.get("properties")
        if isinstance(props, Mapping):
            required = set(schema.get("required") or [])
            optional += sum(1 for key in props if key not in required)
            for sub in props.values():
                u, o = _schema_counts(sub)
                unions, optional = unions + u, optional + o
        items = schema.get("items")
        if isinstance(items, Mapping):
            u, o = _schema_counts(items)
            unions, optional = unions + u, optional + o
        for sub in schema.get("anyOf") or []:
            u, o = _schema_counts(sub)
            unions, optional = unions + u, optional + o
    return unions, optional


def anthropic_schema_fits(schema: Mapping[str, Any]) -> bool:
    """True when ``output_config.format`` can take the schema (16 union-typed / 24 optional parameters
    at most). The ANALYZE schema has 23 nullable fields, so it goes in the system prompt instead and
    is validated here (plus one retry)."""
    unions, optional = _schema_counts(schema)
    return unions <= ANTHROPIC_MAX_UNION_PARAMS and optional <= ANTHROPIC_MAX_OPTIONAL_PARAMS


def gemini_schema(schema: Mapping[str, Any]) -> dict[str, Any]:
    """``response_json_schema`` form: Gemini supports ``enum`` for strings and numbers only, so ``null``
    is dropped from enums (the type array keeps ``"null"``); the answer is validated against the
    original schema afterwards."""

    def walk(node: Any) -> Any:
        if isinstance(node, Mapping):
            out: dict[str, Any] = {}
            for key, value in node.items():
                if key == "enum" and isinstance(value, list):
                    out[key] = [v for v in value if v is not None]
                else:
                    out[key] = walk(value)
            return out
        if isinstance(node, list):
            return [walk(v) for v in node]
        return node

    return walk(api_schema(schema))


_FENCE_RE = re.compile(r"^```(?:json)?\s*|\s*```$", re.IGNORECASE)


def parse_json_object(text: str | None) -> dict[str, Any] | None:
    """The JSON object in a model answer (plain, fenced, or the outermost ``{...}``); None if absent."""
    if not text:
        return None
    candidate = _FENCE_RE.sub("", text.strip()).strip()
    for attempt in (candidate, candidate[candidate.find("{"): candidate.rfind("}") + 1]):
        if not attempt:
            continue
        try:
            data = json.loads(attempt)
        except (ValueError, TypeError):
            continue
        if isinstance(data, dict):
            return data
    return None


# =========================================================================== images and payload


@dataclass(frozen=True)
class PreparedImage:
    """One inline image: JPEG bytes plus the label the prompt uses."""

    index: int
    name: str
    role: str | None
    media_type: str
    data: bytes

    @property
    def label(self) -> str:
        return f"Dosya {self.index}: {self.name}" + (f" ({self.role})" if self.role else "")

    def b64(self) -> str:
        return base64.standard_b64encode(self.data).decode("ascii")

    def data_url(self) -> str:
        return f"data:{self.media_type};base64,{self.b64()}"


def _is_page_shot(role: str | None) -> bool:
    return bool(role) and str(role).startswith("sayfa")


def encode_image(raw: bytes, *, max_side: int, max_bytes: int = MAX_IMAGE_BYTES) -> bytes:
    """RGB JPEG with the long side <= ``max_side`` (EXIF orientation applied); smaller quality/size
    until it is <= ``max_bytes``. Raises ValueError for unreadable images."""
    from PIL import Image, ImageOps, UnidentifiedImageError

    try:
        with Image.open(io.BytesIO(raw)) as img:
            img.load()
            work = ImageOps.exif_transpose(img).convert("RGB")
    except (UnidentifiedImageError, OSError) as exc:
        raise ValueError("unreadable image") from exc
    side = max_side
    quality = JPEG_QUALITY
    while True:
        frame = work.copy()
        frame.thumbnail((side, side), Image.Resampling.LANCZOS)
        buf = io.BytesIO()
        frame.save(buf, format="JPEG", quality=quality, optimize=True)
        data = buf.getvalue()
        if len(data) <= max_bytes or side <= 512:
            return data
        if quality > 70:
            quality = 70
        else:
            side = int(side * 0.8)


_CAR_PHOTO_ROLE = "araç fotoğrafı"


def _max_side(role: str | None, kind: JobKind | None) -> int:
    """Long-side cap of one image. EXTRACT reads text (listing screenshots, scrolling-screenshot tiles,
    scanned or rendered report pages): every image except a known gallery photo keeps the page-shot
    resolution there; elsewhere only the page screenshots (foto-91/92, ekran-NN) do."""
    if kind is JobKind.EXTRACT:
        return PHOTO_MAX_SIDE if role == _CAR_PHOTO_ROLE else PAGE_SHOT_MAX_SIDE
    return PAGE_SHOT_MAX_SIDE if _is_page_shot(role) else PHOTO_MAX_SIDE


def _prepare_images_sync(files: Sequence[Path], kind: JobKind | None = None) -> tuple[list[PreparedImage], list[str]]:
    from kelepir.ai.tasks import file_role

    images: list[PreparedImage] = []
    notes: list[str] = []
    total = 0
    for index, path in enumerate(files, start=1):
        path = Path(path)
        role = file_role(path)
        if path.suffix.lower() not in IMAGE_SUFFIXES:
            notes.append(f"Dosya {index} ({path.name}) görsel değil; bu çağrıda gönderilmedi.")
            continue
        try:
            data = encode_image(path.read_bytes(), max_side=_max_side(role, kind))
        except (OSError, ValueError):
            notes.append(f"Dosya {index} ({path.name}) okunamadı; bu çağrıda gönderilmedi.")
            continue
        if total + len(data) > MAX_TOTAL_IMAGE_BYTES:
            notes.append(f"Dosya {index} ({path.name}) boyut sınırı nedeniyle gönderilmedi.")
            continue
        total += len(data)
        images.append(PreparedImage(index=index, name=path.name, role=role, media_type="image/jpeg", data=data))
    return images, notes


async def prepare_images(files: Sequence[Path], *, kind: JobKind | None = None) -> tuple[list[PreparedImage], list[str]]:
    """Inline images for ``files`` (in prompt order, numbered like the task's file list) and Turkish
    notes about files that were skipped (not an image, unreadable, over the total size). ``kind``
    EXTRACT keeps text-sized resolution for every non-photo image (:func:`_max_side`)."""
    return await asyncio.to_thread(_prepare_images_sync, list(files), kind)


def _api_preamble(*, domains: Sequence[str], web_search: bool, domain_blocking: bool, schema_in_prompt: bool) -> str:
    lines = [
        "## Bu çağrının çalışma şekli (API)",
        "- Dosya okuma aracı yok: görevde 'Read ile aç' / 'Read aracıyla aç' denen dosyalar bu mesaja aynı "
        "sırayla görsel olarak eklendi; her görselin önünde 'Dosya n: ad' etiketi var. Bu talimatı 'eklenen "
        "görsele bak' olarak uygula. Görevde listelenen ama eklenmemiş bir dosya varsa onu görmemiş say.",
    ]
    hosts = ", ".join(domains)
    if web_search:
        lines.append("- Web için yalnız arama aracını kullan; sayfa açma/indirme aracı yok. 'WebFetch' geçen "
                     "talimatları yok say; arama sonuçlarındaki özetler yeterli.")
        if domain_blocking:
            lines.append(f"- Şu alan adları sistemce engelli: {hosts}. Bu sitelerde arama yapmaya çalışma.")
        else:
            lines.append(f"- Bu sağlayıcıda alan adı engeli yok, kural sende: {hosts} (alt alan adları dahil) "
                         "sitelerine ASLA erişme, sorgularında bu siteleri hedefleme, bu sitelerden gelen "
                         "sonuçları kullanma.")
    else:
        lines.append(f"- Bu çağrıda web araması yok. {hosts} sitelerine hiçbir şekilde erişilmez.")
    if schema_in_prompt:
        lines.append("- Yanıtın yalnızca aşağıdaki JSON şemasına uyan TEK bir JSON nesnesi olsun: önünde/arkasında "
                     "metin, açıklama veya kod çiti olmasın. Bilinmeyen değer için şemanın izin verdiği null'u yaz.")
    else:
        lines.append("- Yanıtın yalnızca verilen JSON şemasına uyan tek bir JSON nesnesi olsun.")
    return "\n".join(lines)


@dataclass
class ApiPayload:
    """Provider-neutral material of one API call (built from a ClaudeRequest)."""

    kind: JobKind
    label: str
    system: str
    prompt: str
    images: list[PreparedImage]
    schema: dict[str, Any]
    web_search: bool
    blocked_domains: list[str]
    timeout_s: float
    effort: str | None = None
    notes: list[str] = field(default_factory=list)

    def user_text(self) -> str:
        text = self.prompt
        if self.notes:
            text += "\n\n## Gönderilemeyen dosyalar\n" + "\n".join(f"- {n}" for n in self.notes)
        return text


def _local_prompt(request: ClaudeRequest) -> str:
    """The task text with absolute local paths replaced by file names (the user's folders and user
    name never leave the machine)."""
    text = request.prompt
    for path in sorted({str(Path(p)) for p in request.files}, key=len, reverse=True):
        text = text.replace(path, Path(path).name)
    cwd = str(Path(request.cwd))
    if cwd and cwd not in (".", "/"):
        text = text.replace(cwd, "<analiz klasörü>")
    return text


async def build_api_payload(
    request: ClaudeRequest,
    settings: Settings,
    *,
    domain_blocking: bool,
    schema_in_prompt: bool,
) -> ApiPayload:
    """System prompt (``uzman.md`` + API preamble [+ schema]), task text, images and limits."""
    kind = JobKind(request.kind)
    prompt_path = Path(request.system_prompt_file or claude_cli.default_prompt_file(kind))
    try:
        system = await asyncio.to_thread(prompt_path.read_text, "utf-8")
    except OSError as exc:
        raise ClaudeError("Yapay zekâ sistem talimatı dosyası bulunamadı.", detail=str(prompt_path)) from exc
    tools = claude_cli.resolve_tools(request, settings)
    web_search = "WebSearch" in tools
    domains = claude_cli.blocked_domains(settings)
    schema = api_schema(request.output_schema)
    parts = [system.strip(), _api_preamble(domains=domains, web_search=web_search, domain_blocking=domain_blocking,
                                           schema_in_prompt=schema_in_prompt)]
    if schema_in_prompt:
        parts.append("## Yanıt şeması (JSON Schema)\n```json\n" + json.dumps(schema, ensure_ascii=False) + "\n```")
    images, notes = await prepare_images(request.files, kind=kind)
    return ApiPayload(
        kind=kind,
        label=request.label or kind.value,
        system="\n\n".join(parts),
        prompt=_local_prompt(request),
        images=images,
        schema=request.output_schema,
        web_search=web_search,
        blocked_domains=domains,
        timeout_s=float(request.timeout_s or settings.claude.timeouts_s.for_kind(kind)),
        effort=request.effort or (ANALYZE_EFFORT if kind in (JobKind.ANALYZE, JobKind.MODEL_RESEARCH) else None),
        notes=notes,
    )


# =========================================================================== error mapping

_QUOTA_RE = re.compile(r"credit balance|insufficient[_ ]quota|billing|quota|spend limit|payment|exceeded your current",
                       re.IGNORECASE)


def _status_code(exc: BaseException) -> int | None:
    for attr in ("status_code", "code", "status"):
        value = getattr(exc, attr, None)
        if isinstance(value, int) and not isinstance(value, bool) and 100 <= value <= 599:
            return value
    response = getattr(exc, "response", None)
    value = getattr(response, "status_code", None)
    return value if isinstance(value, int) else None


def map_api_error(provider: str, exc: BaseException, *, model: str | None = None, key: str | None = None) -> ClaudeError:
    """An SDK exception as the matching ClaudeError subclass (Turkish message, redacted detail)."""
    if isinstance(exc, ClaudeError):
        return exc
    label = PROVIDER_LABELS.get(provider, provider)
    detail = _redact(_shorten(f"{type(exc).__name__}: {exc}"), key)
    status = _status_code(exc)
    name = type(exc).__name__
    text = str(exc)
    if status is None:
        if "Timeout" in name:
            return ClaudeTimeoutError(f"{label} zaman aşımına uğradı.", detail=detail)
        if "Connection" in name or isinstance(exc, (ConnectionError, OSError)):
            return ClaudeTransientError(f"{label} sunucusuna bağlanılamadı (ağ veya vekil sunucu).", detail=detail)
        return ClaudeError(f"{label} çağrısı başarısız oldu.", detail=detail)
    if status == 401:
        return ClaudeAuthError(f"{label} API anahtarı geçersiz (401). Ayarlar'dan anahtarı kontrol edin.", detail=detail)
    if status == 403:
        if _QUOTA_RE.search(text):
            return ClaudeUsageLimitError(f"{label} hesabında kredi/kota yok (403).", detail=detail)
        return ClaudeAuthError(f"{label} anahtarının bu işlem veya model için izni yok (403).", detail=detail)
    if status == 402:
        return ClaudeUsageLimitError(f"{label} hesabında kredi kalmadı (402).", detail=detail)
    if status == 404:
        return ClaudeError(f"{label}: model bulunamadı ({model or '?'}). Ayarlar'da model adını kontrol edin.",
                           detail=detail)
    if status == 429:
        if _QUOTA_RE.search(text):
            return ClaudeUsageLimitError(f"{label} kullanım kotası/kredisi doldu (429).", detail=detail)
        return ClaudeTransientError(f"{label} hız sınırına takıldı (429); biraz sonra tekrar denenecek.", detail=detail)
    if status == 400 and _QUOTA_RE.search(text):
        return ClaudeUsageLimitError(f"{label} hesabında kredi yetersiz.", detail=detail)
    if status in (408, 409) or status >= 500:
        return ClaudeTransientError(f"{label} geçici olarak yanıt vermiyor ({status}).", detail=detail)
    return ClaudeError(f"{label} isteği reddetti ({status}).", detail=detail)


# =========================================================================== provider classes


class NoneProvider:
    """``ai.provider: none``: rules only."""

    name = PROVIDER_NONE
    enabled = False
    model: str | None = None

    async def analyze(self, request: ClaudeRequest) -> AnalyzeOutcome:
        raise AiDisabledError()

    async def probe(self) -> None:
        return None


class ClaudeCliProvider:
    """Today's path: :func:`kelepir.ai.claude_cli.run_claude` (looked up at call time, so tests that
    patch ``claude_cli.run_claude`` keep working)."""

    name = PROVIDER_CLAUDE_CLI
    enabled = True

    def __init__(self, settings: Settings, *, binary: Any = None, model: str | None = None) -> None:
        self.settings = settings
        self.binary = binary
        self.model = model

    async def analyze(self, request: ClaudeRequest) -> AnalyzeOutcome:
        if self.model and not request.model:
            request = request.model_copy(update={"model": self.model})
        result = await claude_cli.run_claude(request, self.settings, binary=self.binary)
        model = request.model or self.settings.claude.model_for(JobKind(request.kind))
        return AnalyzeOutcome.from_claude_result(result, model=model)

    async def probe(self) -> None:
        from kelepir.config.loader import resolve_paths

        workdir = resolve_paths(self.settings).analiz_dir / "_test"
        await claude_cli.test_call(self.settings, workdir=workdir, binary=self.binary)


@dataclass
class _Reply:
    """One model answer: its text, usage and what a retry needs to continue the conversation."""

    text: str | None
    usage: dict[str, int]
    history: list[Any]  # messages/contents to send before a fix-up request


ClientFactory = Callable[[str], Any]


class _ApiProvider:
    """Shared flow of the SDK providers: payload -> call -> parse/validate -> one retry -> record."""

    name: ClassVar[str] = ""
    enabled = True
    domain_blocking: ClassVar[bool] = True

    def __init__(
        self,
        settings: Settings,
        *,
        api_key: str | None,
        model: str | None = None,
        client_factory: ClientFactory | None = None,
    ) -> None:
        self.settings = settings
        self._key = (api_key or "").strip() or None
        self.model = model or DEFAULT_MODELS[self.name]
        self._client_factory = client_factory

    def __repr__(self) -> str:  # never show the key
        return f"{type(self).__name__}(model={self.model!r}, key={'set' if self._key else 'missing'})"

    @property
    def label(self) -> str:
        return PROVIDER_LABELS[self.name]

    # -- provider hooks -------------------------------------------------------------------------

    def _default_client(self, key: str, timeout_s: float) -> Any:  # pragma: no cover - real SDK
        raise NotImplementedError

    def _schema_in_prompt(self, schema: Mapping[str, Any]) -> bool:
        return False

    async def _generate(self, client: Any, payload: ApiPayload, model: str,
                        fix: tuple[list[Any], str] | None) -> _Reply:
        raise NotImplementedError

    async def _tiny_call(self, client: Any) -> None:
        raise NotImplementedError

    # -- shared ---------------------------------------------------------------------------------

    def _client(self, timeout_s: float) -> Any:
        if not self._key:
            raise ClaudeAuthError(f"{self.label} API anahtarı yok: secrets.yaml → ai_keys.{self.name}. "
                                  "Ayarlar'dan anahtarı ekleyin.")
        if self._client_factory is not None:
            return self._client_factory(self._key)
        try:
            return self._default_client(self._key, timeout_s)
        except ImportError as exc:
            raise ClaudeNotFoundError(f"'{SDK_PACKAGES[self.name]}' paketi kurulu değil: "
                                      "pip install -r requirements.txt", detail=str(exc)) from exc

    async def analyze(self, request: ClaudeRequest) -> AnalyzeOutcome:
        ctx = claude_cli._RUN_CONTEXT.get()
        db = ctx.db if ctx is not None else None
        job_id = ctx.job_id if ctx is not None else None
        lane = ctx.lane if ctx is not None else None
        kind = JobKind(request.kind)
        model = request.model or self.model
        started = now()
        record_model = f"{self.name}:{model}"
        t0 = time.monotonic()
        outcome: AnalyzeOutcome | None = None
        error: ClaudeError | None = None
        try:
            payload = await build_api_payload(request, self.settings, domain_blocking=self.domain_blocking,
                                              schema_in_prompt=self._schema_in_prompt(request.output_schema))
            async with claude_cli._process_slot(self.settings.claude.max_concurrent, claude_cli.slot_rank(kind, lane)):
                t0 = time.monotonic()
                client = self._client(payload.timeout_s)
                try:
                    async with asyncio.timeout(payload.timeout_s):
                        outcome = await self._run(client, payload, model)
                finally:
                    await _aclose(client)
        except TimeoutError:
            error = ClaudeTimeoutError(f"{self.label} zaman aşımına uğradı.")
        except ClaudeError as exc:
            error = exc
        except Exception as exc:  # noqa: BLE001 - SDK errors -> queue semantics
            error = map_api_error(self.name, exc, model=model, key=self._key)
        duration_ms = int((time.monotonic() - t0) * 1000)
        result = (ClaudeResult(structured_output=outcome.structured_output, subtype="success",
                               num_turns=outcome.num_turns, usage=outcome.usage, schema_errors=outcome.schema_errors)
                  if outcome is not None else None)
        claude_cli._log_run(kind, record_model, duration_ms, result, error)
        await claude_cli._record_run(db, kind=kind, model=record_model, started=started, duration_ms=duration_ms,
                                     result=result, error=error, job_id=job_id, lane=lane)
        if error is not None:
            raise error
        assert outcome is not None
        return outcome

    async def _run(self, client: Any, payload: ApiPayload, model: str) -> AnalyzeOutcome:
        usage: dict[str, int] = {}
        reply = await self._generate(client, payload, model, None)
        _add_usage(usage, reply.usage)
        data = parse_json_object(reply.text)
        problems = validate_schema(data, payload.schema) if data is not None else ["yanıt JSON nesnesi değil"]
        calls = 1
        if problems:
            logger.warning("%s %s: invalid JSON answer (%s); retrying once", self.name, payload.kind.value,
                           problems[:3])
            fix_text = ("Önceki yanıtın şemaya uygun tek bir JSON nesnesi değildi. Sorunlar: "
                        + "; ".join(problems[:10])
                        + ". Web araması yapmadan, yalnızca şemaya uyan JSON nesnesini yeniden ver.")
            reply = await self._generate(client, payload, model, (reply.history, fix_text))
            _add_usage(usage, reply.usage)
            calls = 2
            data = parse_json_object(reply.text)
            if data is None:
                raise ClaudeSchemaError(f"{self.label} şemaya uygun JSON üretmedi (2 deneme).",
                                        detail=_shorten(reply.text or "<boş yanıt>", 300))
            problems = validate_schema(data, payload.schema)
            if problems:  # lenient like the CLI path: the converters tolerate gaps
                logger.warning("%s %s: answer deviates from the schema: %s", self.name, payload.kind.value, problems[:5])
        return AnalyzeOutcome(
            provider=self.name,
            model=model,
            structured_output=data,
            usage=_usage_record(usage),
            num_turns=calls,
            schema_errors=list(problems),
            attempts=calls,
        )

    async def probe(self) -> None:
        client = self._client(CHECK_TIMEOUT_S)
        try:
            async with asyncio.timeout(CHECK_TIMEOUT_S):
                await self._tiny_call(client)
        except TimeoutError as exc:
            raise ClaudeTimeoutError(f"{self.label} zaman aşımına uğradı.") from exc
        except ClaudeError:
            raise
        except Exception as exc:  # noqa: BLE001
            raise map_api_error(self.name, exc, model=self.model, key=self._key) from None
        finally:
            await _aclose(client)


def _add_usage(total: dict[str, int], part: Mapping[str, int]) -> None:
    for key, value in part.items():
        total[key] = total.get(key, 0) + _int(value)


def _usage_record(usage: Mapping[str, int]) -> dict[str, Any]:
    """Usage in the claude-run shape (``ClaudeResult.usage_summary`` reads these keys)."""
    out: dict[str, Any] = {
        "input_tokens": usage.get("input", 0),
        "output_tokens": usage.get("output", 0),
    }
    if usage.get("cache_read"):
        out["cache_read_input_tokens"] = usage["cache_read"]
    if usage.get("cache_creation"):
        out["cache_creation_input_tokens"] = usage["cache_creation"]
    if usage.get("reasoning"):
        out["reasoning_tokens"] = usage["reasoning"]
    out["server_tool_use"] = {"web_search_requests": usage.get("web_search", 0)}
    return out


# --------------------------------------------------------------------------- Anthropic


def anthropic_web_search_tool(model: str, domains: Sequence[str]) -> dict[str, Any]:
    """The web_search server tool with the marketplace denylist (never web_fetch)."""
    tool_type = "web_search_20260209" if _ANTHROPIC_SEARCH_2026_RE.match(model) else "web_search_20250305"
    return {"type": tool_type, "name": "web_search", "max_uses": ANTHROPIC_WEB_SEARCH_MAX_USES,
            "blocked_domains": list(domains)}


class AnthropicProvider(_ApiProvider):
    """Claude via the Anthropic SDK: adaptive thinking, effort, streaming, web_search with
    blocked_domains, JSON via output_config.format when the schema fits the grammar limits."""

    name: ClassVar[str] = PROVIDER_ANTHROPIC

    def _default_client(self, key: str, timeout_s: float) -> Any:
        import anthropic

        return anthropic.AsyncAnthropic(api_key=key, timeout=timeout_s, max_retries=2)

    def _schema_in_prompt(self, schema: Mapping[str, Any]) -> bool:
        return not anthropic_schema_fits(api_schema(schema))

    def build_params(self, payload: ApiPayload, model: str, messages: list[Any]) -> dict[str, Any]:
        params: dict[str, Any] = {
            "model": model,
            "max_tokens": MAX_OUTPUT_TOKENS,
            "system": payload.system,
            "messages": messages,
            "cache_control": {"type": "ephemeral"},  # the retry / pause_turn resumes reuse the prefix
        }
        output_config: dict[str, Any] = {}
        if _ANTHROPIC_MODERN_RE.match(model):
            params["thinking"] = {"type": "adaptive"}
            if payload.effort:
                output_config["effort"] = payload.effort
        if anthropic_schema_fits(api_schema(payload.schema)):
            output_config["format"] = {"type": "json_schema", "schema": api_schema(payload.schema)}
        if output_config:
            params["output_config"] = output_config
        if payload.web_search:
            params["tools"] = [anthropic_web_search_tool(model, payload.blocked_domains)]
        if model in _ANTHROPIC_FALLBACK_MODELS:  # refusal -> server-side fallback model (claude-api skill)
            params["betas"] = [ANTHROPIC_FALLBACK_BETA]
            params["fallbacks"] = "default"
        return params

    @staticmethod
    def user_content(payload: ApiPayload) -> list[dict[str, Any]]:
        content: list[dict[str, Any]] = []
        for image in payload.images:
            content.append({"type": "text", "text": image.label})
            content.append({"type": "image", "source": {"type": "base64", "media_type": image.media_type,
                                                         "data": image.b64()}})
        content.append({"type": "text", "text": payload.user_text()})
        return content

    async def _generate(self, client: Any, payload: ApiPayload, model: str,
                        fix: tuple[list[Any], str] | None) -> _Reply:
        if fix is None:
            messages: list[Any] = [{"role": "user", "content": self.user_content(payload)}]
        else:
            messages = [*fix[0], {"role": "user", "content": fix[1]}]
        usage: dict[str, int] = {}
        for _ in range(ANTHROPIC_MAX_CONTINUATIONS + 1):
            # The fix-up keeps the tool list: its history holds the first turn's server-tool blocks, which
            # the API accepts only with the tool defined; the fix-up text asks for no new searches.
            params = self.build_params(payload, model, messages)
            async with client.beta.messages.stream(**params) as stream:
                message = await stream.get_final_message()
            _add_usage(usage, _anthropic_usage(_get(message, "usage")))
            stop = _get(message, "stop_reason")
            content = list(_get(message, "content") or [])
            if stop == "pause_turn":  # a long server-tool turn: resume with the assistant content
                messages = [*messages, {"role": "assistant", "content": content}]
                continue
            if stop == "refusal":
                raise ClaudeError(f"{self.label} bu isteği güvenlik nedeniyle reddetti.")
            if stop == "max_tokens":
                raise ClaudeSchemaError(f"{self.label} yanıtı token sınırına ulaştı.")
            history = [*messages, {"role": "assistant", "content": content}]
            return _Reply(text=_anthropic_final_text(content), usage=usage, history=history)
        raise ClaudeSchemaError(f"{self.label} yanıtı tamamlanmadı (pause_turn).")

    async def _tiny_call(self, client: Any) -> None:
        params: dict[str, Any] = {"model": self.model, "max_tokens": 16,
                                  "messages": [{"role": "user", "content": CHECK_PROMPT}]}
        if _ANTHROPIC_MODERN_RE.match(self.model):
            params["output_config"] = {"effort": "low"}
        await client.messages.create(**params)


def _anthropic_usage(usage: Any) -> dict[str, int]:
    server = _get(usage, "server_tool_use")
    return {
        "input": _int(_get(usage, "input_tokens")),
        "output": _int(_get(usage, "output_tokens")),
        "cache_read": _int(_get(usage, "cache_read_input_tokens")),
        "cache_creation": _int(_get(usage, "cache_creation_input_tokens")),
        "web_search": _int(_get(server, "web_search_requests")),
    }


def _anthropic_final_text(content: Sequence[Any]) -> str | None:
    """The text after the last server-tool block (earlier text is commentary between searches)."""
    last_tool = -1
    for idx, block in enumerate(content):
        if _get(block, "type") not in ("text", "thinking", "redacted_thinking"):
            last_tool = idx
    texts = [str(_get(b, "text") or "") for b in content[last_tool + 1:] if _get(b, "type") == "text"]
    text = "".join(texts).strip()
    if text:
        return text
    every = [str(_get(b, "text") or "") for b in content if _get(b, "type") == "text"]
    return every[-1].strip() if every else None


# --------------------------------------------------------------------------- OpenAI


def openai_web_search_tool(domains: Sequence[str]) -> dict[str, Any]:
    """web_search with the denylist and cache-only access (no live page fetch, so no open_page on a
    marketplace host)."""
    return {"type": "web_search", "filters": {"blocked_domains": list(domains)[:100]}, "external_web_access": False}


class OpenAIProvider(_ApiProvider):
    """GPT via the OpenAI SDK Responses API: strict json_schema output, web_search with
    blocked_domains (cache-only), reasoning effort, store=False."""

    name: ClassVar[str] = PROVIDER_OPENAI

    def _default_client(self, key: str, timeout_s: float) -> Any:
        import openai

        return openai.AsyncOpenAI(api_key=key, timeout=timeout_s, max_retries=2)

    @staticmethod
    def user_content(payload: ApiPayload) -> list[dict[str, Any]]:
        content: list[dict[str, Any]] = []
        for image in payload.images:
            content.append({"type": "input_text", "text": image.label})
            content.append({"type": "input_image", "image_url": image.data_url(), "detail": "high"})
        content.append({"type": "input_text", "text": payload.user_text()})
        return content

    def build_params(self, payload: ApiPayload, model: str, input_items: list[Any], *, tools: bool) -> dict[str, Any]:
        name = re.sub(r"[^A-Za-z0-9_-]", "_", f"kelepir_{payload.label}")[:64]
        params: dict[str, Any] = {
            "model": model,
            "instructions": payload.system,
            "input": input_items,
            "text": {"format": {"type": "json_schema", "name": name, "schema": api_schema(payload.schema),
                                "strict": True}},
            "max_output_tokens": MAX_OUTPUT_TOKENS,
            "store": False,
        }
        if payload.effort:
            params["reasoning"] = {"effort": payload.effort}
        if tools and payload.web_search:
            params["tools"] = [openai_web_search_tool(payload.blocked_domains)]
        return params

    async def _generate(self, client: Any, payload: ApiPayload, model: str,
                        fix: tuple[list[Any], str] | None) -> _Reply:
        if fix is None:
            items: list[Any] = [{"role": "user", "content": self.user_content(payload)}]
        else:
            items = [*fix[0], {"role": "user", "content": [{"type": "input_text", "text": fix[1]}]}]
        response = await client.responses.create(**self.build_params(payload, model, items, tools=fix is None))
        usage = _openai_usage(response)
        status = _get(response, "status")
        reason = _get(_get(response, "incomplete_details"), "reason")
        if status == "incomplete" and reason == "max_output_tokens":
            raise ClaudeSchemaError(f"{self.label} yanıtı token sınırına ulaştı.")
        if status == "incomplete" and reason == "content_filter":
            raise ClaudeError(f"{self.label} yanıtı içerik filtresine takıldı.")
        if _openai_refusal(response):
            raise ClaudeError(f"{self.label} bu isteği reddetti.")
        text = _get(response, "output_text")
        history = [*items, {"role": "assistant", "content": text or ""}]
        return _Reply(text=text, usage=usage, history=history)

    async def _tiny_call(self, client: Any) -> None:
        await client.responses.create(model=self.model, input=CHECK_PROMPT, max_output_tokens=16, store=False)


def _openai_usage(response: Any) -> dict[str, int]:
    usage = _get(response, "usage")
    searches = sum(1 for item in (_get(response, "output") or []) if _get(item, "type") == "web_search_call")
    return {
        "input": _int(_get(usage, "input_tokens")),
        "output": _int(_get(usage, "output_tokens")),
        "cache_read": _int(_get(_get(usage, "input_tokens_details"), "cached_tokens")),
        "reasoning": _int(_get(_get(usage, "output_tokens_details"), "reasoning_tokens")),
        "web_search": searches,
    }


def _openai_refusal(response: Any) -> bool:
    for item in _get(response, "output") or []:
        if _get(item, "type") != "message":
            continue
        for part in _get(item, "content") or []:
            if _get(part, "type") == "refusal":
                return True
    return False


# --------------------------------------------------------------------------- Gemini


class GeminiProvider(_ApiProvider):
    """Gemini via google-genai: response_json_schema output, google_search grounding (search only, no
    domain blocking in the Gemini API -> the rule is in the prompt; url_context is never enabled)."""

    name: ClassVar[str] = PROVIDER_GEMINI
    domain_blocking: ClassVar[bool] = False

    def _default_client(self, key: str, timeout_s: float) -> Any:
        from google import genai

        return genai.Client(api_key=key, http_options={"timeout": int(timeout_s * 1000)}).aio

    @staticmethod
    def user_parts(payload: ApiPayload) -> list[dict[str, Any]]:
        parts: list[dict[str, Any]] = []
        for image in payload.images:
            parts.append({"text": image.label})
            parts.append({"inline_data": {"mime_type": image.media_type, "data": image.data}})
        parts.append({"text": payload.user_text()})
        return parts

    def build_config(self, payload: ApiPayload, *, tools: bool) -> dict[str, Any]:
        config: dict[str, Any] = {
            "system_instruction": payload.system,
            "response_mime_type": "application/json",
            "response_json_schema": gemini_schema(payload.schema),
            "max_output_tokens": MAX_OUTPUT_TOKENS,
        }
        if tools and payload.web_search:
            config["tools"] = [{"google_search": {}}]
        return config

    async def _generate(self, client: Any, payload: ApiPayload, model: str,
                        fix: tuple[list[Any], str] | None) -> _Reply:
        if fix is None:
            contents: list[Any] = [{"role": "user", "parts": self.user_parts(payload)}]
        else:
            contents = [*fix[0], {"role": "user", "parts": [{"text": fix[1]}]}]
        response = await client.models.generate_content(model=model, contents=contents,
                                                        config=self.build_config(payload, tools=fix is None))
        candidates = list(_get(response, "candidates") or [])
        first = candidates[0] if candidates else None
        finish = str(_get(first, "finish_reason") or "")
        if finish.endswith("MAX_TOKENS"):
            raise ClaudeSchemaError(f"{self.label} yanıtı token sınırına ulaştı.")
        if any(finish.endswith(r) for r in ("SAFETY", "PROHIBITED_CONTENT", "BLOCKLIST", "SPII")):
            raise ClaudeError(f"{self.label} yanıtı güvenlik filtresine takıldı.")
        try:
            text = _get(response, "text")
        except Exception:  # noqa: BLE001 - the SDK property may raise on blocked answers
            text = None
        model_turn = _get(first, "content") or {"role": "model", "parts": [{"text": text or ""}]}
        history = [*contents, model_turn]
        return _Reply(text=text, usage=_gemini_usage(response), history=history)

    async def _tiny_call(self, client: Any) -> None:
        await client.models.generate_content(model=self.model, contents=CHECK_PROMPT, config={"max_output_tokens": 16})


def _gemini_usage(response: Any) -> dict[str, int]:
    meta = _get(response, "usage_metadata")
    queries = 0
    for candidate in _get(response, "candidates") or []:
        queries += len(_get(_get(candidate, "grounding_metadata"), "web_search_queries") or [])
    return {
        "input": _int(_get(meta, "prompt_token_count")) + _int(_get(meta, "tool_use_prompt_token_count")),
        "output": _int(_get(meta, "candidates_token_count")) + _int(_get(meta, "thoughts_token_count")),
        "cache_read": _int(_get(meta, "cached_content_token_count")),
        "reasoning": _int(_get(meta, "thoughts_token_count")),
        "web_search": queries,
    }


_API_CLASSES: dict[str, type[_ApiProvider]] = {
    PROVIDER_ANTHROPIC: AnthropicProvider,
    PROVIDER_OPENAI: OpenAIProvider,
    PROVIDER_GEMINI: GeminiProvider,
}


# =========================================================================== selection


@dataclass(frozen=True)
class AiChoice:
    """Which provider/model the app uses and where that came from (profile | settings | default)."""

    provider: str = DEFAULT_PROVIDER
    model: str | None = None
    source: str = "default"


def _settings_of(ctx: Any) -> Settings | None:
    if isinstance(ctx, Settings):
        return ctx
    config = getattr(ctx, "config", None)
    settings = getattr(config, "settings", None) if config is not None else None
    if settings is None:
        settings = getattr(ctx, "settings", None)
    return settings if isinstance(settings, Settings) else None


def _ai_section(obj: Any) -> tuple[str | None, str | None] | None:
    ai = _get(obj, "ai")
    if ai is None:
        return None
    provider = _get(ai, "provider")
    model = _get(ai, "model")
    provider = str(getattr(provider, "value", provider)).strip().lower() if provider is not None else None
    model = str(model).strip() if model not in (None, "") else None
    return provider or None, model


def _load_profile(ctx: Any) -> Any:
    """The user's profile: ``ctx.config.profile`` if the bundle carries one, else
    ``kelepir.config.profile.load_profile(<data_dir>/profile.yaml)``; None when the module or the file
    is missing or unreadable (logged)."""
    config = getattr(ctx, "config", None)
    if config is not None and hasattr(config, "profile"):
        return config.profile  # A's ConfigBundle: Profile, or None when there is no profile.yaml
    try:
        module = importlib.import_module("kelepir.config.profile")
    except ImportError:
        return None
    loader = getattr(module, "load_profile", None)
    paths = getattr(config, "paths", None) if config is not None else None
    data_dir = getattr(paths, "data_dir", None)
    if not callable(loader) or data_dir is None:
        return None
    path = Path(data_dir) / "profile.yaml"
    if not path.is_file():
        return None
    try:
        return loader(path)
    except Exception:  # noqa: BLE001 - a broken profile must not stop the analysis path
        logger.warning("profile %s could not be read; AI provider falls back to settings/default", path,
                       exc_info=True)
        return None


def ai_choice(ctx: Any) -> AiChoice:
    """``profile.ai`` -> ``settings.ai`` (settings.yaml / DB override) -> ``claude_cli``. Unknown
    provider names fall back to the default with a warning. U34: ``settings.ai.provider: none`` is the
    off switch and wins over the profile (the owner has no profile; a DB override turns it off too)."""
    settings = _settings_of(ctx)
    section = _ai_section(settings) if settings is not None else None
    if section is not None and section[0] == PROVIDER_NONE:
        return AiChoice(provider=PROVIDER_NONE, model=None, source="settings")
    for source, obj in (("profile", _load_profile(ctx)), ("settings", settings)):
        if obj is None:
            continue
        section = _ai_section(obj)
        if section is None or section[0] is None:
            continue
        provider, model = section
        if provider not in PROVIDERS:
            logger.warning("unknown ai.provider %r in %s; using %s", provider, source, DEFAULT_PROVIDER)
            return AiChoice(source="default")
        return AiChoice(provider=provider, model=model, source=source)
    return AiChoice()


def _raw_secrets_ai_keys(ctx: Any) -> Mapping[str, Any]:
    """``ai_keys`` read straight from the secrets file (until the Secrets model has the field)."""
    paths = getattr(getattr(ctx, "config", None), "paths", None)
    path = getattr(paths, "secrets_path", None)
    if path is None or not Path(path).is_file():
        return {}
    try:
        from kelepir.config.loader import load_yaml

        data = load_yaml(Path(path), redact=True)
    except Exception:  # noqa: BLE001 - never echo secrets; the loader reports problems elsewhere
        return {}
    keys = data.get("ai_keys") if isinstance(data, Mapping) else None
    return keys if isinstance(keys, Mapping) else {}


def ai_key(ctx: Any, provider: str) -> str | None:
    """The API key of ``provider`` from ``secrets.yaml`` ``ai_keys`` (SecretStr or str); None if absent.
    Never logged."""
    secrets = getattr(getattr(ctx, "config", None), "secrets", None)
    keys = _get(secrets, "ai_keys") if secrets is not None else None
    if keys is None:
        keys = _raw_secrets_ai_keys(ctx)
    return _secret_value(_get(keys, provider))


def make_provider(
    provider: str,
    settings: Settings,
    *,
    api_key: str | None = None,
    model: str | None = None,
    binary: Any = None,
    client_factory: ClientFactory | None = None,
) -> AnalyzeProvider:
    """A provider instance by name (unknown names -> ``claude_cli``)."""
    if provider == PROVIDER_NONE:
        return NoneProvider()
    cls = _API_CLASSES.get(provider)
    if cls is not None:
        return cls(settings, api_key=api_key, model=model, client_factory=client_factory)
    return ClaudeCliProvider(settings, binary=binary, model=model)


def get_provider(ctx: Any, *, binary: Any = None, settings: Settings | None = None) -> AnalyzeProvider:
    """The provider the app should use now (reads the profile each call: an Ayarlar change applies to
    the next analysis). ``ctx`` is the AppContext (or anything with ``config.settings``/``paths``/
    ``secrets``); ``binary`` is the claude override for ``claude_cli``."""
    settings = settings or _settings_of(ctx)
    if settings is None:
        raise ValueError("get_provider needs settings (ctx.config.settings)")
    choice = ai_choice(ctx)
    key = ai_key(ctx, choice.provider) if choice.provider in API_PROVIDERS else None
    return make_provider(choice.provider, settings, api_key=key, model=choice.model, binary=binary)


async def probe_provider(ctx: Any, *, binary: Any = None) -> None:
    """The queue probe for the selected provider (``claude_cli`` = today's ``test_call``)."""
    await get_provider(ctx, binary=binary).probe()


def ai_enabled(ctx: Any) -> bool:
    """False only when ``ai.provider`` is ``none`` (profile / settings); an unreadable choice counts as
    enabled (the owner's server without a profile = ``claude_cli``)."""
    try:
        return ai_choice(ctx).provider != PROVIDER_NONE
    except Exception:  # noqa: BLE001 - a broken profile must not stop the pipeline
        logger.warning("AI provider choice unreadable; AI assumed on", exc_info=True)
        return True


def outcome_result(outcome: AnalyzeOutcome) -> ClaudeResult:
    """An API provider's outcome in the :class:`ClaudeResult` shape the EXTRACT / MODEL_RESEARCH code
    reads (``structured_output``, ``usage_summary()``, ``num_turns``, ``schema_errors``)."""
    return ClaudeResult(
        structured_output=outcome.structured_output,
        subtype="success",
        num_turns=outcome.num_turns,
        usage=dict(outcome.usage),
        total_cost_usd=outcome.total_cost_usd,
        schema_errors=list(outcome.schema_errors),
    )


async def run_api_request(
    provider: AnalyzeProvider,
    request: ClaudeRequest,
    *,
    db: Any = None,
    job_id: int | None = None,
    lane: Any = None,
) -> ClaudeResult:
    """Any :class:`ClaudeRequest` (EXTRACT, MODEL_RESEARCH, ...) through a non-CLI provider; the call is
    recorded in ``claude_run`` like a CLI run (``db``/``job_id``/``lane``, falling back to the job
    queue's run context). ``none`` raises :class:`AiDisabledError`. The ``claude_cli`` callers keep
    calling :func:`kelepir.ai.claude_cli.run_claude` themselves (unchanged behaviour)."""
    if not provider.enabled:
        raise AiDisabledError()
    current = claude_cli._RUN_CONTEXT.get()
    with claude_cli.run_context(
        db if db is not None else (current.db if current is not None else None),
        job_id=job_id if job_id is not None else (current.job_id if current is not None else None),
        lane=lane if lane is not None else (current.lane if current is not None else None),
        denials=current.denials if current is not None else None,
    ):
        outcome = await provider.analyze(request)
    return outcome_result(outcome)


# =========================================================================== key check (wizard)

CLAUDE_CLI_MISSING_TEXT = (
    "Bu bilgisayarda claude programı (Claude Code) bulunamadı, bu yüzden abonelik seçeneği kullanılamıyor. "
    "Genel Docker imajında claude yoktur: bir API anahtarı (Claude, ChatGPT, Gemini) seçin ya da Claude Code'u "
    "kurup oturum açın."
)


def claude_cli_available(settings: Settings | None = None) -> bool:
    """Whether the claude program is found (``claude.binary`` / VS Code bundle / PATH, the same lookup as
    :func:`check_key` and ``run_claude``). The wizard and Ayarlar disable the ``claude_cli`` choice
    otherwise (e.g. the generic Docker image). Filesystem lookups only; never raises."""
    try:
        return claude_cli.discover_binary(settings or Settings()) is not None
    except Exception:  # noqa: BLE001 - a broken setting means 'not found'
        logger.warning("claude binary lookup failed", exc_info=True)
        return False



async def check_key(
    provider: str,
    key: str | None,
    model: str | None = None,
    *,
    settings: Settings | None = None,
    client_factory: ClientFactory | None = None,
    timeout_s: float = CHECK_TIMEOUT_S,
) -> tuple[bool, str]:
    """One tiny call with ``key`` (wizard step 2 / Ayarlar "Anahtarı test et"); ``(ok, Turkish message)``.

    ``none`` needs nothing; ``claude_cli`` only checks that the claude program is found (it uses the
    subscription login, no key). Never raises; the key is never logged or echoed.
    """
    provider = (provider or "").strip().lower()
    if provider == PROVIDER_NONE:
        return True, "Yapay zekâ kapalı: yalnız kurallar çalışır, anahtar gerekmez."
    if provider == PROVIDER_CLAUDE_CLI:
        if not claude_cli_available(settings):
            return False, ClaudeNotFoundError.default_message
        return True, "Claude Code programı bulundu; bilgisayardaki Claude oturumu kullanılır (anahtar gerekmez)."
    cls = _API_CLASSES.get(provider)
    if cls is None:
        return False, f"Bilinmeyen yapay zekâ sağlayıcısı: {provider or '(boş)'}."
    key = (key or "").strip()
    label = PROVIDER_LABELS[provider]
    if not key:
        return False, f"{label} için API anahtarı boş: anahtarı yapıştırın."
    instance = cls(settings or Settings(), api_key=key, model=model, client_factory=client_factory)
    try:
        client = instance._client(timeout_s)
    except ClaudeError as exc:
        return False, exc.message
    try:
        async with asyncio.timeout(timeout_s):
            await instance._tiny_call(client)
    except TimeoutError:
        return False, f"{label} {int(timeout_s)} saniyede yanıt vermedi; ağ bağlantısını kontrol edip tekrar deneyin."
    except ImportError:
        return False, f"'{SDK_PACKAGES[provider]}' paketi kurulu değil: pip install -r requirements.txt"
    except Exception as exc:  # noqa: BLE001
        mapped = map_api_error(provider, exc, model=instance.model, key=key)
        logger.info("AI key check failed for %s: %s", provider, mapped.error_class)
        return False, mapped.message
    finally:
        await _aclose(client)
    return True, f"{label}: anahtar çalışıyor (model {instance.model})."
