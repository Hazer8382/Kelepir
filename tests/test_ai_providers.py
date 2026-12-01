"""kelepir.ai.providers: request building, images, blocked domains, JSON validation/retry, error
mapping, check_key messages and provider selection. Fake SDK clients only (no network); live key checks
run only with KELEPIR_LIVE_AI=1 and the provider keys in the environment."""

from __future__ import annotations

import asyncio
import base64
import io
import json
import os
import sys
import types
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from PIL import Image

from kelepir.ai import claude_cli, providers
from kelepir.ai.claude_cli import (
    ClaudeAuthError,
    ClaudeError,
    ClaudeRequest,
    ClaudeResult,
    ClaudeSchemaError,
    ClaudeTimeoutError,
    ClaudeTransientError,
    ClaudeUsageLimitError,
)
from kelepir.ai.schemas import SCHEMA_ANALYZE, SCHEMA_RESEARCH, load_schema, validate
from kelepir.config.settings import Secrets, Settings
from kelepir.core.enums import JobKind

FAKE_KEY = "sk-test-SECRET-1234567890"
MARKETPLACE = ("sahibinden.com", "arabam.com", "shbdn.com", "shbd.io", "borusannext.com", "spoticar.com.tr")


# =========================================================================== helpers


def minimal_instance(schema: dict[str, Any]) -> Any:
    """Smallest instance that validates against the schema subset used by kelepir."""
    declared = schema.get("type")
    types_ = declared if isinstance(declared, list) else [declared]
    if "enum" in schema:
        values = [v for v in schema["enum"] if v is not None]
        return values[0] if values else None
    if "null" in types_:
        return None
    kind = types_[0]
    if kind == "object":
        return {k: minimal_instance(v) for k, v in (schema.get("properties") or {}).items()}
    if kind == "array":
        return []
    if kind == "string":
        return ""
    if kind in ("integer", "number"):
        return 0
    if kind == "boolean":
        return False
    return None


def valid_json(name: str = SCHEMA_ANALYZE) -> str:
    data = minimal_instance(load_schema(name))
    assert validate(data, load_schema(name)) == []
    return json.dumps(data, ensure_ascii=False)


def _jpeg(path: Path, size: tuple[int, int]) -> Path:
    Image.new("RGB", size, (120, 30, 200)).save(path, format="JPEG", quality=90)
    return path


@pytest.fixture
def material(tmp_path: Path) -> tuple[Path, list[Path]]:
    cwd = tmp_path / "analiz" / "42"
    cwd.mkdir(parents=True)
    shot = _jpeg(cwd / "foto-91.jpg", (2600, 1400))
    photo = _jpeg(cwd / "foto-01.jpg", (4000, 3000))
    text = cwd / "not.txt"
    text.write_text("metin", encoding="utf-8")
    return cwd, [shot, photo, text]


def analyze_request(material: tuple[Path, list[Path]], *, schema: str = SCHEMA_ANALYZE) -> ClaudeRequest:
    cwd, files = material
    listing = "\n".join(f"{i}. {p}" for i, p in enumerate(files, start=1))
    return ClaudeRequest(
        kind=JobKind.ANALYZE,
        prompt=f"GÖREV: ANALYZE.\n\n## Okunacak dosyalar (yalnız bunları Read ile aç)\n{listing}",
        output_schema=load_schema(schema),
        cwd=cwd,
        files=files,
        label="analyze",
    )


def _usage(**extra: Any) -> SimpleNamespace:
    base = {"input_tokens": 1000, "output_tokens": 200, "cache_read_input_tokens": 0,
            "cache_creation_input_tokens": 0, "server_tool_use": SimpleNamespace(web_search_requests=2)}
    base.update(extra)
    return SimpleNamespace(**base)


def a_message(text: str | None, *, stop: str = "end_turn", content: list[Any] | None = None) -> SimpleNamespace:
    blocks = content if content is not None else [SimpleNamespace(type="text", text=text)]
    return SimpleNamespace(content=blocks, stop_reason=stop, usage=_usage())


class _Stream:
    def __init__(self, message: Any) -> None:
        self.message = message

    async def __aenter__(self) -> _Stream:
        return self

    async def __aexit__(self, *exc: object) -> None:
        return None

    async def get_final_message(self) -> Any:
        return self.message


class FakeAnthropic:
    def __init__(self, replies: list[Any]) -> None:
        self.replies = list(replies)
        self.calls: list[dict[str, Any]] = []
        self.closed = False
        self.beta = SimpleNamespace(messages=SimpleNamespace(stream=self._stream))
        self.messages = SimpleNamespace(create=self._create)

    def _next(self, kwargs: dict[str, Any]) -> Any:
        self.calls.append(kwargs)
        reply = self.replies.pop(0)
        if isinstance(reply, BaseException):
            raise reply
        return reply

    def _stream(self, **kwargs: Any) -> _Stream:
        return _Stream(self._next(kwargs))

    async def _create(self, **kwargs: Any) -> Any:
        return self._next(kwargs)

    async def close(self) -> None:
        self.closed = True


class FakeOpenAI:
    def __init__(self, replies: list[Any]) -> None:
        self.replies = list(replies)
        self.calls: list[dict[str, Any]] = []
        self.responses = SimpleNamespace(create=self._create)

    async def _create(self, **kwargs: Any) -> Any:
        self.calls.append(kwargs)
        reply = self.replies.pop(0)
        if isinstance(reply, BaseException):
            raise reply
        return reply


def o_response(text: str, *, status: str = "completed", reason: str | None = None) -> SimpleNamespace:
    return SimpleNamespace(
        status=status,
        incomplete_details=SimpleNamespace(reason=reason) if reason else None,
        output_text=text,
        output=[SimpleNamespace(type="web_search_call"), SimpleNamespace(type="message",
                                                                         content=[SimpleNamespace(type="output_text")])],
        usage=SimpleNamespace(input_tokens=900, output_tokens=300,
                              input_tokens_details=SimpleNamespace(cached_tokens=100),
                              output_tokens_details=SimpleNamespace(reasoning_tokens=120)),
    )


class FakeGemini:
    def __init__(self, replies: list[Any]) -> None:
        self.replies = list(replies)
        self.calls: list[dict[str, Any]] = []
        self.models = SimpleNamespace(generate_content=self._generate)

    async def _generate(self, **kwargs: Any) -> Any:
        self.calls.append(kwargs)
        reply = self.replies.pop(0)
        if isinstance(reply, BaseException):
            raise reply
        return reply


def g_response(text: str, *, finish: str = "STOP") -> SimpleNamespace:
    return SimpleNamespace(
        text=text,
        candidates=[SimpleNamespace(finish_reason=finish, content={"role": "model", "parts": [{"text": text}]},
                                    grounding_metadata=SimpleNamespace(web_search_queries=["corolla kronik"]))],
        usage_metadata=SimpleNamespace(prompt_token_count=800, tool_use_prompt_token_count=50,
                                       candidates_token_count=200, thoughts_token_count=100,
                                       cached_content_token_count=0),
    )


class StatusError(Exception):
    """Looks like an SDK status error (status_code + message)."""

    def __init__(self, status: int, message: str = "error") -> None:
        super().__init__(message)
        self.status_code = status


class GenaiLikeError(Exception):
    def __init__(self, code: int, message: str) -> None:
        super().__init__(f"{code} {message}")
        self.code = code
        self.status = "RESOURCE_EXHAUSTED"


class APIConnectionError(Exception):
    pass


def _decode_image(b64: str) -> Image.Image:
    return Image.open(io.BytesIO(base64.standard_b64decode(b64)))


def _all_tool_types(params: dict[str, Any]) -> list[str]:
    return [str(t.get("type")) for t in params.get("tools") or []]


# =========================================================================== Anthropic


async def test_anthropic_request_building(settings: Settings, material: tuple[Path, list[Path]]) -> None:
    fake = FakeAnthropic([a_message(valid_json())])
    provider = providers.AnthropicProvider(settings, api_key=FAKE_KEY, client_factory=lambda key: fake)
    outcome = await provider.analyze(analyze_request(material))

    assert outcome.provider == "anthropic" and outcome.model == "claude-opus-5-5"
    assert outcome.structured_output is not None and outcome.schema_errors == []
    assert outcome.usage_summary()["web_search"] == 2 and outcome.usage_summary()["input"] == 1000
    assert fake.closed
    params = fake.calls[0]
    assert params["model"] == "claude-opus-5-5"
    assert params["thinking"] == {"type": "adaptive"}
    assert params["output_config"]["effort"] == "high"
    # ANALYZE has 23 nullable fields > 16: no grammar format, the schema is in the system prompt.
    assert "format" not in params["output_config"]
    assert "Yanıt şeması" in params["system"] and "Uzman Talimatı" in params["system"]
    assert params["betas"] == [providers.ANTHROPIC_FALLBACK_BETA] and params["fallbacks"] == "default"
    assert "temperature" not in params
    # web search only, with the marketplace denylist; never a fetch tool
    assert _all_tool_types(params) == ["web_search_20260209"]
    blocked = params["tools"][0]["blocked_domains"]
    assert all(domain in blocked for domain in MARKETPLACE)
    assert not any("fetch" in t for t in _all_tool_types(params))
    # images: labels + base64 JPEGs, resized; the text file is skipped with a note
    content = params["messages"][0]["content"]
    images = [c for c in content if c["type"] == "image"]
    labels = [c["text"] for c in content if c["type"] == "text" and c["text"].startswith("Dosya ")]
    assert len(images) == 2
    assert labels[0].startswith("Dosya 1: foto-91.jpg (sayfa görüntüsü") and labels[1].startswith("Dosya 2: foto-01.jpg")
    shot, photo = (_decode_image(i["source"]["data"]) for i in images)
    assert max(shot.size) <= providers.PAGE_SHOT_MAX_SIDE and max(photo.size) <= providers.PHOTO_MAX_SIDE
    assert images[0]["source"]["media_type"] == "image/jpeg"
    task = content[-1]["text"]
    assert "not.txt" in task and "görsel değil" in task
    # local folders never leave the machine
    assert str(material[0]) not in task and str(material[0]) not in params["system"]
    assert FAKE_KEY not in repr(provider)


async def test_anthropic_uses_output_format_when_schema_fits(settings: Settings,
                                                             material: tuple[Path, list[Path]]) -> None:
    fake = FakeAnthropic([a_message(valid_json(SCHEMA_RESEARCH))])
    provider = providers.AnthropicProvider(settings, api_key=FAKE_KEY, client_factory=lambda key: fake)
    await provider.analyze(analyze_request(material, schema=SCHEMA_RESEARCH))
    params = fake.calls[0]
    fmt = params["output_config"]["format"]
    assert fmt["type"] == "json_schema" and "$schema" not in fmt["schema"] and "title" not in fmt["schema"]
    assert "Yanıt şeması" not in params["system"]


async def test_anthropic_retry_once_on_invalid_json(settings: Settings, material: tuple[Path, list[Path]]) -> None:
    fake = FakeAnthropic([a_message("Bu bir JSON değil"), a_message("```json\n" + valid_json() + "\n```")])
    provider = providers.AnthropicProvider(settings, api_key=FAKE_KEY, client_factory=lambda key: fake)
    outcome = await provider.analyze(analyze_request(material))
    assert outcome.attempts == 2 and outcome.num_turns == 2 and outcome.structured_output is not None
    second = fake.calls[1]
    roles = [m["role"] for m in second["messages"]]
    assert roles == ["user", "assistant", "user"]
    assert "şemaya uygun" in second["messages"][-1]["content"]
    # history holds server-tool blocks, so the tool stays defined; the fix-up text forbids new searches
    assert _all_tool_types(second) == ["web_search_20260209"]
    assert "Web araması yapmadan" in second["messages"][-1]["content"]
    assert outcome.usage_summary()["input"] == 2000  # both calls counted


async def test_invalid_json_twice_raises_schema_error(settings: Settings, material: tuple[Path, list[Path]]) -> None:
    fake = FakeAnthropic([a_message("hayır"), a_message("yine hayır")])
    provider = providers.AnthropicProvider(settings, api_key=FAKE_KEY, client_factory=lambda key: fake)
    with pytest.raises(ClaudeSchemaError):
        await provider.analyze(analyze_request(material))


async def test_schema_invalid_retry_then_lenient(settings: Settings, material: tuple[Path, list[Path]]) -> None:
    bad = json.dumps({"karar": "ALINIR"})
    fake = FakeAnthropic([a_message(bad), a_message(bad)])
    provider = providers.AnthropicProvider(settings, api_key=FAKE_KEY, client_factory=lambda key: fake)
    outcome = await provider.analyze(analyze_request(material))
    assert len(fake.calls) == 2 and outcome.schema_errors  # kept like the CLI path (converters tolerate gaps)


async def test_anthropic_pause_turn_and_text_after_tools(settings: Settings,
                                                         material: tuple[Path, list[Path]]) -> None:
    paused = a_message(None, stop="pause_turn", content=[SimpleNamespace(type="server_tool_use", text=None)])
    final = a_message(None, content=[
        SimpleNamespace(type="text", text="Araştırıyorum."),
        SimpleNamespace(type="server_tool_use", text=None),
        SimpleNamespace(type="web_search_tool_result", text=None),
        SimpleNamespace(type="text", text=valid_json()),
    ])
    fake = FakeAnthropic([paused, final])
    provider = providers.AnthropicProvider(settings, api_key=FAKE_KEY, client_factory=lambda key: fake)
    outcome = await provider.analyze(analyze_request(material))
    assert outcome.structured_output is not None and outcome.attempts == 1
    assert [m["role"] for m in fake.calls[1]["messages"]] == ["user", "assistant"]


async def test_anthropic_older_model_gets_basic_search_and_no_thinking(settings: Settings,
                                                                       material: tuple[Path, list[Path]]) -> None:
    fake = FakeAnthropic([a_message(valid_json())])
    provider = providers.AnthropicProvider(settings, api_key=FAKE_KEY, model="claude-haiku-4-5",
                                           client_factory=lambda key: fake)
    await provider.analyze(analyze_request(material))
    params = fake.calls[0]
    assert "thinking" not in params and "betas" not in params
    assert params["tools"][0]["type"] == "web_search_20250305"


async def test_anthropic_max_tokens_is_schema_error(settings: Settings, material: tuple[Path, list[Path]]) -> None:
    fake = FakeAnthropic([a_message("{", stop="max_tokens")])
    provider = providers.AnthropicProvider(settings, api_key=FAKE_KEY, client_factory=lambda key: fake)
    with pytest.raises(ClaudeSchemaError):
        await provider.analyze(analyze_request(material))


async def test_api_run_is_recorded(settings: Settings, material: tuple[Path, list[Path]], db: Any) -> None:
    fake = FakeAnthropic([a_message(valid_json())])
    provider = providers.AnthropicProvider(settings, api_key=FAKE_KEY, client_factory=lambda key: fake)
    with claude_cli.run_context(db):
        await provider.analyze(analyze_request(material))
    rows = await db.fetchall("SELECT model, subtype, usage_json, error_class FROM claude_run")
    assert len(rows) == 1
    assert rows[0]["model"] == "anthropic:claude-opus-5-5" and rows[0]["error_class"] is None
    assert json.loads(rows[0]["usage_json"])["server_tool_use"]["web_search_requests"] == 2
    assert FAKE_KEY not in rows[0]["usage_json"]


# =========================================================================== OpenAI


async def test_openai_request_building(settings: Settings, material: tuple[Path, list[Path]]) -> None:
    fake = FakeOpenAI([o_response(valid_json())])
    provider = providers.OpenAIProvider(settings, api_key=FAKE_KEY, client_factory=lambda key: fake)
    outcome = await provider.analyze(analyze_request(material))
    assert outcome.provider == "openai" and outcome.model == "gpt-6.2-astra"
    summary = outcome.usage_summary()
    assert summary["web_search"] == 1 and summary["cache_read"] == 100
    params = fake.calls[0]
    fmt = params["text"]["format"]
    assert fmt["type"] == "json_schema" and fmt["strict"] is True and fmt["name"] == "kelepir_analyze"
    assert "$schema" not in fmt["schema"] and fmt["schema"]["additionalProperties"] is False
    assert params["store"] is False and params["reasoning"] == {"effort": "high"}
    assert params["tools"] == [{"type": "web_search", "filters": {"blocked_domains": params["tools"][0]["filters"]
                                                                   ["blocked_domains"]},
                                "external_web_access": False}]
    assert all(d in params["tools"][0]["filters"]["blocked_domains"] for d in MARKETPLACE)
    content = params["input"][0]["content"]
    images = [c for c in content if c["type"] == "input_image"]
    assert len(images) == 2 and images[0]["image_url"].startswith("data:image/jpeg;base64,")
    assert "sistemce engelli" in params["instructions"]


async def test_openai_retry_and_incomplete(settings: Settings, material: tuple[Path, list[Path]]) -> None:
    fake = FakeOpenAI([o_response("not json"), o_response(valid_json())])
    provider = providers.OpenAIProvider(settings, api_key=FAKE_KEY, client_factory=lambda key: fake)
    outcome = await provider.analyze(analyze_request(material))
    assert outcome.attempts == 2
    second = fake.calls[1]
    assert "tools" not in second and [i["role"] for i in second["input"]] == ["user", "assistant", "user"]

    fake = FakeOpenAI([o_response("{", status="incomplete", reason="max_output_tokens")])
    provider = providers.OpenAIProvider(settings, api_key=FAKE_KEY, client_factory=lambda key: fake)
    with pytest.raises(ClaudeSchemaError):
        await provider.analyze(analyze_request(material))


# =========================================================================== Gemini


async def test_gemini_request_building(settings: Settings, material: tuple[Path, list[Path]]) -> None:
    fake = FakeGemini([g_response(valid_json())])
    provider = providers.GeminiProvider(settings, api_key=FAKE_KEY, client_factory=lambda key: fake)
    outcome = await provider.analyze(analyze_request(material))
    assert outcome.provider == "gemini" and outcome.model == "gemini-4-carbon"
    assert outcome.usage_summary()["web_search"] == 1
    call = fake.calls[0]
    config = call["config"]
    assert config["response_mime_type"] == "application/json"
    assert config["tools"] == [{"google_search": {}}]  # search only: no url_context fetch tool

    def enums(node: Any) -> list[list[Any]]:
        if isinstance(node, dict):
            found = [node["enum"]] if "enum" in node else []
            return found + [e for v in node.values() for e in enums(v)]
        if isinstance(node, list):
            return [e for v in node for e in enums(v)]
        return []

    assert enums(config["response_json_schema"]) and all(None not in e for e in enums(config["response_json_schema"]))
    # no domain blocking in the Gemini API: the rule is stated in the prompt
    assert "alan adı engeli yok" in config["system_instruction"] and "sahibinden.com" in config["system_instruction"]
    parts = call["contents"][0]["parts"]
    inline = [p for p in parts if "inline_data" in p]
    assert len(inline) == 2 and isinstance(inline[0]["inline_data"]["data"], bytes)


async def test_gemini_retry_keeps_model_turn(settings: Settings, material: tuple[Path, list[Path]]) -> None:
    fake = FakeGemini([g_response("{bozuk"), g_response(valid_json())])
    provider = providers.GeminiProvider(settings, api_key=FAKE_KEY, client_factory=lambda key: fake)
    outcome = await provider.analyze(analyze_request(material))
    assert outcome.attempts == 2
    second = fake.calls[1]
    assert [c["role"] for c in second["contents"]] == ["user", "model", "user"]
    assert "tools" not in second["config"]


# =========================================================================== errors


def test_map_api_error_classes() -> None:
    p = providers.PROVIDER_ANTHROPIC
    assert isinstance(providers.map_api_error(p, StatusError(401)), ClaudeAuthError)
    assert isinstance(providers.map_api_error(p, StatusError(403)), ClaudeAuthError)
    assert isinstance(providers.map_api_error(p, StatusError(402)), ClaudeUsageLimitError)
    assert isinstance(providers.map_api_error(p, StatusError(400, "Your credit balance is too low")),
                      ClaudeUsageLimitError)
    assert isinstance(providers.map_api_error("openai", StatusError(429, "insufficient_quota")), ClaudeUsageLimitError)
    assert isinstance(providers.map_api_error(p, StatusError(429, "rate limited")), ClaudeTransientError)
    assert isinstance(providers.map_api_error(p, StatusError(529, "overloaded")), ClaudeTransientError)
    assert isinstance(providers.map_api_error("gemini", GenaiLikeError(429, "Quota exceeded")), ClaudeUsageLimitError)
    assert isinstance(providers.map_api_error(p, APIConnectionError("boom")), ClaudeTransientError)
    not_found = providers.map_api_error(p, StatusError(404), model="claude-x")
    assert type(not_found) is ClaudeError and "model bulunamadı" in not_found.message
    redacted = providers.map_api_error(p, StatusError(401, f"bad key {FAKE_KEY}"), key=FAKE_KEY)
    assert FAKE_KEY not in (redacted.detail or "") and FAKE_KEY not in redacted.summary()


async def test_analyze_maps_sdk_errors_and_missing_key(settings: Settings, material: tuple[Path, list[Path]]) -> None:
    fake = FakeAnthropic([StatusError(401, f"invalid x-api-key {FAKE_KEY}")])
    provider = providers.AnthropicProvider(settings, api_key=FAKE_KEY, client_factory=lambda key: fake)
    with pytest.raises(ClaudeAuthError) as info:
        await provider.analyze(analyze_request(material))
    assert FAKE_KEY not in info.value.summary()

    missing = providers.AnthropicProvider(settings, api_key=None, client_factory=lambda key: fake)
    with pytest.raises(ClaudeAuthError) as info:
        await missing.analyze(analyze_request(material))
    assert "ai_keys.anthropic" in info.value.message


async def test_analyze_timeout(settings: Settings, material: tuple[Path, list[Path]]) -> None:
    class Slow(FakeGemini):
        async def _generate(self, **kwargs: Any) -> Any:
            await asyncio.sleep(5)
            return g_response(valid_json())

    slow = Slow([])
    slow.models = SimpleNamespace(generate_content=slow._generate)
    provider = providers.GeminiProvider(settings, api_key=FAKE_KEY, client_factory=lambda key: slow)
    request = analyze_request(material).model_copy(update={"timeout_s": 0.05})
    with pytest.raises(ClaudeTimeoutError):
        await provider.analyze(request)


# =========================================================================== check_key


async def test_check_key_messages() -> None:
    ok, msg = await providers.check_key("anthropic", FAKE_KEY, None,
                                        client_factory=lambda key: FakeAnthropic([SimpleNamespace()]))
    assert ok and "çalışıyor" in msg and "claude-opus-5-5" in msg

    fake = FakeOpenAI([SimpleNamespace()])
    ok, msg = await providers.check_key("openai", FAKE_KEY, "gpt-6.2-sol", client_factory=lambda key: fake)
    assert ok and fake.calls[0]["model"] == "gpt-6.2-sol" and fake.calls[0]["max_output_tokens"] == 16

    ok, msg = await providers.check_key("gemini", FAKE_KEY, None,
                                        client_factory=lambda key: FakeGemini([GenaiLikeError(401, "API key not valid")]))
    assert not ok and "geçersiz" in msg and FAKE_KEY not in msg

    ok, msg = await providers.check_key("anthropic", FAKE_KEY, None,
                                        client_factory=lambda key: FakeAnthropic([StatusError(402, "payment")]))
    assert not ok and "kredi" in msg

    ok, msg = await providers.check_key("openai", FAKE_KEY, "nope",
                                        client_factory=lambda key: FakeOpenAI([StatusError(404, "model")]))
    assert not ok and "model bulunamadı" in msg and "nope" in msg

    ok, msg = await providers.check_key("anthropic", "  ", None)
    assert not ok and "boş" in msg
    ok, msg = await providers.check_key("foo", FAKE_KEY, None)
    assert not ok and "Bilinmeyen" in msg
    ok, msg = await providers.check_key("none", None, None)
    assert ok and "kapalı" in msg


async def test_check_key_timeout() -> None:
    class Slow(FakeOpenAI):
        async def _create(self, **kwargs: Any) -> Any:
            await asyncio.sleep(5)

    slow = Slow([])
    slow.responses = SimpleNamespace(create=slow._create)
    ok, msg = await providers.check_key("openai", FAKE_KEY, None, client_factory=lambda key: slow, timeout_s=0.05)
    assert not ok and "yanıt vermedi" in msg


async def test_check_key_claude_cli(settings: Settings, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setattr(claude_cli, "discover_binary", lambda s, **kw: None)
    ok, msg = await providers.check_key("claude_cli", None, None, settings=settings)
    assert not ok and "Claude programı bulunamadı" in msg
    monkeypatch.setattr(claude_cli, "discover_binary", lambda s, **kw: tmp_path / "claude.exe")
    ok, msg = await providers.check_key("claude_cli", None, None, settings=settings)
    assert ok and "bulundu" in msg


async def test_probe_maps_errors(settings: Settings) -> None:
    provider = providers.OpenAIProvider(settings, api_key=FAKE_KEY,
                                        client_factory=lambda key: FakeOpenAI([StatusError(429, "insufficient_quota")]))
    with pytest.raises(ClaudeUsageLimitError):
        await provider.probe()


# =========================================================================== selection


_NO_ATTR = object()


def _ctx(settings: Settings, paths: Any, *, secrets: Any = None, profile: Any = _NO_ATTR) -> SimpleNamespace:
    config = SimpleNamespace(settings=settings, paths=paths, secrets=secrets if secrets is not None else Secrets())
    if profile is not _NO_ATTR:
        config.profile = profile
    return SimpleNamespace(config=config)


def test_selection_bundle_profile_none_means_default(settings: Settings, paths: Any) -> None:
    paths.data_dir.mkdir(parents=True, exist_ok=True)
    (paths.data_dir / "profile.yaml").write_text("ai: {provider: openai}\n", encoding="utf-8")
    provider = providers.get_provider(_ctx(settings, paths, profile=None))  # the bundle decided: no profile
    assert isinstance(provider, providers.ClaudeCliProvider)


def test_selection_defaults_to_claude_cli_without_profile(settings: Settings, paths: Any) -> None:
    provider = providers.get_provider(_ctx(settings, paths), binary="fake-binary")
    assert isinstance(provider, providers.ClaudeCliProvider) and provider.binary == "fake-binary"
    assert providers.ai_choice(_ctx(settings, paths)).source == "default"


def test_selection_from_profile(settings: Settings, paths: Any) -> None:
    secrets = SimpleNamespace(ai_keys=SimpleNamespace(openai=SimpleNamespace(get_secret_value=lambda: FAKE_KEY)))
    profile = SimpleNamespace(ai=SimpleNamespace(provider="openai", model=None))
    provider = providers.get_provider(_ctx(settings, paths, secrets=secrets, profile=profile))
    assert isinstance(provider, providers.OpenAIProvider) and provider.model == "gpt-6.2-astra"
    assert provider._key == FAKE_KEY and FAKE_KEY not in repr(provider)

    profile = {"ai": {"provider": "gemini", "model": "gemini-4-argon"}}
    provider = providers.get_provider(_ctx(settings, paths, profile=profile))
    assert isinstance(provider, providers.GeminiProvider) and provider.model == "gemini-4-argon"
    assert provider._key is None  # missing key -> ClaudeAuthError at analyze time

    provider = providers.get_provider(_ctx(settings, paths, profile={"ai": {"provider": "none"}}))
    assert isinstance(provider, providers.NoneProvider) and not provider.enabled

    provider = providers.get_provider(_ctx(settings, paths, profile={"ai": {"provider": "skynet"}}))
    assert isinstance(provider, providers.ClaudeCliProvider)

    provider = providers.get_provider(_ctx(settings, paths, profile={"ai": {"provider": "claude_cli", "model": "sonnet"}}))
    assert isinstance(provider, providers.ClaudeCliProvider) and provider.model == "sonnet"


def test_selection_uses_profile_module(settings: Settings, paths: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    module = types.ModuleType("kelepir.config.profile")
    module.load_profile = lambda path: SimpleNamespace(ai=SimpleNamespace(provider="anthropic", model=None))  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "kelepir.config.profile", module)
    ctx = _ctx(settings, paths)
    assert isinstance(providers.get_provider(ctx), providers.ClaudeCliProvider)  # no profile.yaml yet
    paths.data_dir.mkdir(parents=True, exist_ok=True)
    (paths.data_dir / "profile.yaml").write_text("version: 1\n", encoding="utf-8")
    assert isinstance(providers.get_provider(ctx), providers.AnthropicProvider)

    def broken(path: Path) -> Any:
        raise ValueError("bozuk profil")

    module.load_profile = broken  # type: ignore[attr-defined]
    assert isinstance(providers.get_provider(ctx), providers.ClaudeCliProvider)


def test_selection_without_profile_module(settings: Settings, paths: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setitem(sys.modules, "kelepir.config.profile", None)  # import raises ImportError
    assert isinstance(providers.get_provider(_ctx(settings, paths)), providers.ClaudeCliProvider)


def test_ai_key_from_raw_secrets_file(settings: Settings, paths: Any) -> None:
    paths.secrets_path.parent.mkdir(parents=True, exist_ok=True)
    paths.secrets_path.write_text(f"ai_keys:\n  anthropic: \"{FAKE_KEY}\"\n  openai: \"\"\n", encoding="utf-8")
    ctx = _ctx(settings, paths, secrets=SimpleNamespace())  # a Secrets model without ai_keys yet
    assert providers.ai_key(ctx, "anthropic") == FAKE_KEY
    assert providers.ai_key(ctx, "openai") is None and providers.ai_key(ctx, "gemini") is None


async def test_none_provider_and_cli_provider(settings: Settings, material: tuple[Path, list[Path]],
                                              monkeypatch: pytest.MonkeyPatch) -> None:
    with pytest.raises(providers.AiDisabledError):
        await providers.NoneProvider().analyze(analyze_request(material))

    seen: dict[str, Any] = {}

    async def fake_run(request: ClaudeRequest, settings_: Settings, **kwargs: Any) -> ClaudeResult:
        seen["model"] = request.model
        seen["binary"] = kwargs.get("binary")
        return ClaudeResult(structured_output={"karar": "ARA"}, num_turns=3, total_cost_usd=0.1,
                            usage={"input_tokens": 5, "output_tokens": 6})

    monkeypatch.setattr(claude_cli, "run_claude", fake_run)
    outcome = await providers.ClaudeCliProvider(settings, binary="bin").analyze(analyze_request(material))
    assert outcome.provider == "claude_cli" and outcome.model == settings.claude.model
    assert outcome.num_turns == 3 and outcome.usage_summary() == {"input": 5, "output": 6}
    assert seen == {"model": None, "binary": "bin"}  # today's path, unchanged
    await providers.ClaudeCliProvider(settings, model="sonnet").analyze(analyze_request(material))
    assert seen["model"] == "sonnet"


def test_wizard_choices() -> None:
    keys = [c.key for c in providers.PROVIDER_CHOICES]
    assert keys == ["none", "claude_cli", "anthropic", "openai", "gemini"]
    assert [c.needs_key for c in providers.PROVIDER_CHOICES] == [False, False, True, True, True]
    assert providers.default_model("anthropic") == "claude-opus-5-5"
    assert providers.default_model("claude_cli") is None


# =========================================================================== images / parsing


def test_encode_image_limits(tmp_path: Path) -> None:
    buf = io.BytesIO()
    Image.new("RGB", (5000, 1000), (1, 2, 3)).save(buf, format="PNG")
    data = providers.encode_image(buf.getvalue(), max_side=1568)
    assert max(Image.open(io.BytesIO(data)).size) == 1568
    with pytest.raises(ValueError):
        providers.encode_image(b"not an image", max_side=100)


def test_parse_json_object() -> None:
    assert providers.parse_json_object('{"a": 1}') == {"a": 1}
    assert providers.parse_json_object('```json\n{"a": 1}\n```') == {"a": 1}
    assert providers.parse_json_object('Sonuç: {"a": {"b": 2}} bitti') == {"a": {"b": 2}}
    assert providers.parse_json_object("[1, 2]") is None and providers.parse_json_object("") is None


def test_import_does_not_load_sdks() -> None:
    code = ("import sys, kelepir.ai.providers, kelepir.app.pipeline; "
            "print(any(m in sys.modules for m in ('anthropic', 'openai', 'google.genai')))")
    import subprocess

    out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, check=True, timeout=120,
                         env={**os.environ, "PYTHONPATH": str(Path(__file__).resolve().parents[1] / "src")})
    assert out.stdout.strip() == "False"


# =========================================================================== live (opt-in)

LIVE = pytest.mark.skipif(os.environ.get("KELEPIR_LIVE_AI") != "1", reason="live AI test: set KELEPIR_LIVE_AI=1")
_LIVE_KEYS = {"anthropic": "ANTHROPIC_API_KEY", "openai": "OPENAI_API_KEY", "gemini": "GEMINI_API_KEY"}


@LIVE
@pytest.mark.parametrize("provider", sorted(_LIVE_KEYS))
async def test_live_check_key(provider: str) -> None:
    key = os.environ.get(_LIVE_KEYS[provider])
    if not key:
        pytest.skip(f"{_LIVE_KEYS[provider]} not set")
    ok, msg = await providers.check_key(provider, key, None)
    assert ok, msg
