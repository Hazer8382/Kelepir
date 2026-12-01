"""Release 1.1: EXTRACT (screenshots / scans) and MODEL_RESEARCH go through the selected AI provider;
with ``ai.provider: none`` no EXTRACT call is made and no MODEL_RESEARCH job is queued (screenshots get
a Turkish note, text still works). Fake SDK clients and fake claude binaries only."""

from __future__ import annotations

import dataclasses
import json
from pathlib import Path
from typing import Any

import pytest
from helpers_ai import fake_binary, sample_extract_output
from PIL import Image
from test_ai_providers import FakeAnthropic, FakeOpenAI, _decode_image, a_message, o_response, valid_json
from test_app_pipeline import COROLLA, _context

from kelepir.ai import claude_cli, providers
from kelepir.ai.claude_cli import ClaudeResult
from kelepir.ai.research_cache import enqueue_research, get_research, make_research_handler, research_key
from kelepir.ai.schemas import SCHEMA_RESEARCH
from kelepir.app.main import close_context
from kelepir.app.pipeline import SCREENSHOTS_NEED_AI_TEXT, Pipeline
from kelepir.config import profile as P
from kelepir.config.settings import Secrets
from kelepir.core.context import AppContext
from kelepir.core.enums import Channel, JobKind
from kelepir.core.models import RawInput
from kelepir.db import repo
from kelepir.notify import unevaluated

FAKE_KEY = "sk-test-SECRET-1234567890"
RESEARCH_ARGS = {"family_key": "corolla_e210_sedan", "engine": "1.8 Hybrid", "gearbox": "e_cvt", "generation": "e210"}


async def _ctx(tmp_env: dict[str, str], tmp_path: Path, provider: str | None, *, binary: Any = None) -> AppContext:
    """App context with a profile selecting ``provider`` (None = no profile) and API keys in secrets.
    The default binary fails at once, so a claude CLI call would show up as an error."""
    if provider is not None:
        P.save_profile(Path(tmp_env["KELEPIR_DATA_DIR"]) / "profile.yaml", P.Profile(ai=P.AiProfile(provider=provider)))
    ctx = await _context(tmp_path, binary if binary is not None else fake_binary("auth"))
    ctx.config = dataclasses.replace(ctx.config, secrets=Secrets.model_validate(
        {"ai_keys": {"anthropic": FAKE_KEY, "openai": FAKE_KEY}}))
    return ctx


def _pipeline(ctx: AppContext) -> Pipeline:
    assert isinstance(ctx.pipeline, Pipeline)
    return ctx.pipeline


def _shot(path: Path, size: tuple[int, int] = (800, 600)) -> Path:
    Image.new("RGB", size, "white").save(path)
    return path


# --------------------------------------------------------------------------- EXTRACT via an API provider


async def test_screenshot_extract_goes_through_the_selected_api_provider(
        tmp_env: dict[str, str], tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    reply = json.dumps(sample_extract_output(), ensure_ascii=False)
    fake = FakeAnthropic([a_message(reply), a_message(reply)])
    monkeypatch.setattr(providers.AnthropicProvider, "_default_client", lambda self, key, timeout_s: fake)
    ctx = await _ctx(tmp_env, tmp_path, "anthropic")
    try:
        shot = _shot(tmp_path / "ilan.png", (2600, 1200))  # wide: one tile
        result = await _pipeline(ctx).process_input(RawInput(files=[shot], channel=Channel.TELEGRAM))
        assert not result.errors, result.errors
        listing = await repo.get_listing(ctx.db, result.listing_ids[0])
        assert listing is not None and listing.make == "Toyota" and listing.source_listing_id == "1312345678"
        params = fake.calls[0]
        content = params["messages"][0]["content"]
        images = [b for b in content if b["type"] == "image"]
        assert len(images) == 1
        # EXTRACT reads text: a screenshot keeps the page-shot resolution (not the photo cap)
        assert max(_decode_image(images[0]["source"]["data"]).size) == providers.PAGE_SHOT_MAX_SIDE
        assert "EXTRACT" in content[-1]["text"] and str(tmp_path) not in content[-1]["text"]
        assert "tools" not in params  # EXTRACT has no web research
        runs = await ctx.db.fetchall("SELECT kind, lane, model, error_class FROM claude_run ORDER BY id")
        assert [(r["kind"], r["lane"], r["model"], r["error_class"]) for r in runs][0] == \
            ("extract", "U", "anthropic:claude-opus-5-5", None)
    finally:
        await close_context(ctx)


async def test_extract_image_sizes_per_kind(tmp_path: Path) -> None:
    shot = _shot(tmp_path / "01_ilan.png", (1000, 3000))
    photo = _shot(tmp_path / "foto-03.jpg", (4000, 3000))
    extract, _ = await providers.prepare_images([shot, photo], kind=JobKind.EXTRACT)
    analyze, _ = await providers.prepare_images([shot, photo], kind=JobKind.ANALYZE)
    sizes = [max(_decode_image(img.b64()).size) for img in extract]
    assert sizes == [providers.PAGE_SHOT_MAX_SIDE, providers.PHOTO_MAX_SIDE]
    assert [max(_decode_image(img.b64()).size) for img in analyze] == [providers.PHOTO_MAX_SIDE] * 2


# --------------------------------------------------------------------------- MODEL_RESEARCH via an API provider


async def test_model_research_job_goes_through_the_selected_api_provider(
        tmp_env: dict[str, str], tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    fake = FakeOpenAI([o_response(valid_json(SCHEMA_RESEARCH))])
    monkeypatch.setattr(providers.OpenAIProvider, "_default_client", lambda self, key, timeout_s: fake)
    ctx = await _ctx(tmp_env, tmp_path, "openai")
    try:
        settings = ctx.config.settings
        queued = await enqueue_research(ctx.db, settings, make="Toyota", model="Corolla", ctx=ctx, **RESEARCH_ARGS)
        assert queued is not None
        job = await repo.get_job(ctx.db, queued[0])
        assert job is not None
        handler = make_research_handler(ctx.db, settings, workdir_root=tmp_path / "arastirma", ctx=ctx)
        out = await handler(job)
        assert out["cached"] is False
        params = fake.calls[0]
        assert params["tools"][0]["type"] == "web_search"  # provider-native search, never a fetch tool
        assert "sahibinden.com" in params["tools"][0]["filters"]["blocked_domains"]
        assert params["text"]["format"]["type"] == "json_schema"
        run = await ctx.db.fetchone("SELECT kind, job_id, model FROM claude_run")
        assert run is not None and run["kind"] == "model_research" and run["job_id"] == job.id
        assert str(run["model"]).startswith("openai:")
        assert await get_research(ctx.db, research_key(**RESEARCH_ARGS)) is not None
    finally:
        await close_context(ctx)


async def test_research_handler_keeps_run_claude_without_a_profile(
        tmp_env: dict[str, str], tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[dict[str, Any]] = []

    async def fake_run(request: Any, settings: Any, **kwargs: Any) -> ClaudeResult:
        calls.append(kwargs)
        return ClaudeResult(structured_output=json.loads(valid_json(SCHEMA_RESEARCH)), subtype="success")

    monkeypatch.setattr(claude_cli, "run_claude", fake_run)
    ctx = await _ctx(tmp_env, tmp_path, None)
    try:
        queued = await enqueue_research(ctx.db, ctx.config.settings, ctx=ctx, **RESEARCH_ARGS)
        assert queued is not None
        job = await repo.get_job(ctx.db, queued[0])
        assert job is not None
        handler = make_research_handler(ctx.db, ctx.config.settings, workdir_root=tmp_path / "a", binary="b", ctx=ctx)
        await handler(job)
        assert calls == [{"binary": "b", "db": ctx.db, "job_id": job.id, "lane": job.lane}]  # today's call
    finally:
        await close_context(ctx)


# --------------------------------------------------------------------------- ai.provider: none


async def test_ai_none_never_queues_model_research_and_skips_old_jobs(tmp_env: dict[str, str], tmp_path: Path) -> None:
    ctx = await _ctx(tmp_env, tmp_path, "none")
    try:
        settings = ctx.config.settings
        assert await enqueue_research(ctx.db, settings, ctx=ctx, **RESEARCH_ARGS) is None
        assert await ctx.db.fetchval("SELECT COUNT(*) FROM job WHERE kind = ?", (JobKind.MODEL_RESEARCH.value,)) == 0
        # a job queued before the AI was switched off finishes as skipped (no call, nothing stuck)
        queued = await enqueue_research(ctx.db, settings, **RESEARCH_ARGS)  # settings only: no profile view
        assert queued is not None
        job = await repo.get_job(ctx.db, queued[0])
        assert job is not None
        out = await make_research_handler(ctx.db, settings, workdir_root=tmp_path / "a", ctx=ctx)(job)
        assert out["skipped"] == providers.AI_DISABLED_TEXT
        assert await ctx.db.fetchval("SELECT COUNT(*) FROM claude_run") == 0
    finally:
        await close_context(ctx)


async def test_ai_none_screenshots_answer_in_turkish_without_any_call(tmp_env: dict[str, str], tmp_path: Path) -> None:
    ctx = await _ctx(tmp_env, tmp_path, "none")
    try:
        pipeline = _pipeline(ctx)
        shot = _shot(tmp_path / "ilan.png")
        result = await pipeline.process_input(RawInput(files=[shot], channel=Channel.TELEGRAM))
        assert result.listing_ids == [] and result.job_ids == []
        assert result.errors == [SCREENSHOTS_NEED_AI_TEXT]
        assert "yapay zekâ olmadan okunamıyor" in SCREENSHOTS_NEED_AI_TEXT
        [item] = await unevaluated.list_unevaluated(ctx.db)  # kept in 'Değerlendirilemeyenler'
        assert SCREENSHOTS_NEED_AI_TEXT in item.reason
        assert await ctx.db.fetchval("SELECT COUNT(*) FROM claude_run") == 0
        assert await ctx.db.fetchval("SELECT COUNT(*) FROM job") == 0

        # screenshots + pasted text: the text listing is evaluated, the note says why the pictures were skipped
        shot2 = _shot(tmp_path / "ilan2.png", (640, 480))
        both = await pipeline.process_input(RawInput(files=[shot2], text=COROLLA, channel=Channel.PANEL))
        assert not both.errors and len(both.listing_ids) == 1 and both.job_ids == []
        assert any(SCREENSHOTS_NEED_AI_TEXT in m for m in both.messages)
        assert await ctx.db.fetchval("SELECT COUNT(*) FROM claude_run") == 0
        assert await ctx.db.fetchval("SELECT COUNT(*) FROM job") == 0
    finally:
        await close_context(ctx)


async def test_ai_none_text_input_still_works(tmp_env: dict[str, str], tmp_path: Path) -> None:
    ctx = await _ctx(tmp_env, tmp_path, "none")
    try:
        result = await _pipeline(ctx).process_input(RawInput(text=COROLLA, channel=Channel.TELEGRAM))
        assert result.listing_ids and not result.errors and result.job_ids == []
    finally:
        await close_context(ctx)


async def test_run_api_request_refuses_when_ai_is_off(tmp_path: Path) -> None:
    from kelepir.ai.claude_cli import ClaudeRequest

    request = ClaudeRequest(kind=JobKind.EXTRACT, prompt="x", output_schema={}, cwd=tmp_path)
    with pytest.raises(providers.AiDisabledError):
        await providers.run_api_request(providers.NoneProvider(), request)
