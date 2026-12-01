"""Release 1.1 integration fixes (workstream D): ai_keys in Secrets, the queue probe follows the
provider, 'ai.provider: none' never queues ANALYZE (rules-only verdicts, 'yapay zekâ kapalı'), server
mode binds 0.0.0.0 with the panel password required, and the ANALYZE system prompt follows the profile."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
import yaml
from helpers_ai import fake_binary
from helpers_valuation import write_inline_xlsx
from test_app_u24_flow import COROLLA, ForbiddenHttp

from kelepir.ai import claude_cli, providers
from kelepir.ai.prompt_profile import profiled_prompt_file, profiled_uzman_text
from kelepir.app import main as app_main
from kelepir.app.main import build_context, close_context
from kelepir.app.pipeline import Pipeline
from kelepir.config import profile as P
from kelepir.config.loader import load_all, load_secrets
from kelepir.config.settings import Secrets
from kelepir.core.context import AppContext
from kelepir.core.enums import Channel, JobKind
from kelepir.core.errors import KelepirError
from kelepir.core.models import RawInput
from kelepir.db import repo
from kelepir.rules import verdict as rv
from kelepir.ui.app import check_bind_host
from kelepir.valuation import tsb

CONFIG_DIR = Path(__file__).resolve().parents[1] / "tests" / "fixtures" / "config_ref"
UZMAN = Path(claude_cli.default_prompt_file(JobKind.ANALYZE))


def _write_profile(data_dir: Path, profile: P.Profile) -> None:
    P.save_profile(data_dir / "profile.yaml", profile)


# --------------------------------------------------------------------------- secrets


def test_secrets_ai_keys_blank_is_unset_and_commented_section_loads(tmp_path: Path) -> None:
    secrets = Secrets.model_validate({"ai_keys": {"anthropic": "sk-a", "openai": "", "gemini": "  "}})
    assert secrets.ai_keys.anthropic is not None and secrets.ai_keys.anthropic.get_secret_value() == "sk-a"
    assert secrets.ai_keys.openai is None and secrets.ai_keys.gemini is None
    assert Secrets.model_validate({"ai_keys": None}).ai_keys.anthropic is None  # 'ai_keys:' with no children
    assert "sk-a" not in repr(secrets)
    example = load_secrets(CONFIG_DIR / "secrets.example.yaml")
    assert example.ai_keys.anthropic is None and example.panel_password is None
    text = (CONFIG_DIR / "secrets.example.yaml").read_text(encoding="utf-8")
    assert "# ai_keys:" in text and "#   anthropic" in text and "#   gemini" in text


def test_provider_reads_the_key_from_secrets() -> None:
    class Ctx:
        class config:  # noqa: N801 - a stand-in for the ConfigBundle
            secrets = Secrets.model_validate({"ai_keys": {"gemini": "g-key"}})
            paths = None

    assert providers.ai_key(Ctx(), "gemini") == "g-key"
    assert providers.ai_key(Ctx(), "openai") is None


# --------------------------------------------------------------------------- probe


async def test_queue_probe_follows_the_provider(tmp_env: dict[str, str], monkeypatch: pytest.MonkeyPatch) -> None:
    ctx = await build_context()
    calls: list[str] = []

    async def fake_test_call(*args: Any, **kwargs: Any) -> str:
        calls.append("claude_cli")
        return "ok"

    async def fake_probe(ctx_: Any, *, binary: Any = None) -> None:
        calls.append(providers.ai_choice(ctx_).provider)

    monkeypatch.setattr(claude_cli, "test_call", fake_test_call)
    monkeypatch.setattr(providers, "probe_provider", fake_probe)
    try:
        runner = app_main.build_job_runner(ctx)
        await runner._probe()  # no profile: today's claude test call
        profile = P.Profile(ai=P.AiProfile(provider="openai"))
        ctx.config = P.rebuild_bundle(ctx.config, profile)
        await runner._probe()
        assert calls == ["claude_cli", "openai"]
    finally:
        await close_context(ctx)


# --------------------------------------------------------------------------- AI off


async def _ctx_with_profile(tmp_env: dict[str, str], tmp_path: Path, profile: P.Profile, binary: Any) -> AppContext:
    _write_profile(Path(tmp_env["KELEPIR_DATA_DIR"]), profile)
    ctx = await build_context(claude_binary=binary)
    await ctx.http.aclose()
    ctx.http = ForbiddenHttp()
    await tsb.import_xlsx(ctx.db, write_inline_xlsx(tmp_path / "202611R3.xlsx"))
    return ctx


async def test_ai_none_never_queues_analyze_and_says_yapay_zeka_kapali(tmp_env: dict[str, str],
                                                                      tmp_path: Path) -> None:
    profile = P.Profile(ai=P.AiProfile(provider="none"), filters=P.FiltersProfile(price_min=900_000, price_max=1_300_000,
                                                                                  budget=1_250_000))
    ctx = await _ctx_with_profile(tmp_env, tmp_path, profile, fake_binary("auth"))
    try:
        pipeline = ctx.pipeline
        assert isinstance(pipeline, Pipeline) and not pipeline.ai_enabled()
        result = await pipeline.process_input(RawInput(text=COROLLA, channel=Channel.CLI))
        assert result.listing_ids and not result.job_ids
        lid = result.listing_ids[0]
        assert await ctx.db.fetchval("SELECT COUNT(*) FROM job WHERE kind = ?", (JobKind.ANALYZE.value,)) == 0
        assert await pipeline.request_deep(lid) is None  # 'Yeniden analiz' queues nothing either
        evaluation = await repo.latest_evaluation(ctx.db, lid)
        assert evaluation is not None and not rv.is_ai_pending(evaluation)
        assert rv.authority(evaluation) == rv.AUTHORITY_RULES
        assert any("yapay zekâ kapalı" in r.message for r in evaluation.reasons)
    finally:
        await close_context(ctx)


async def test_backend_says_ai_is_off_on_reanalyse(tmp_env: dict[str, str], tmp_path: Path) -> None:
    from kelepir.ui.backend import PanelBackend

    ctx = await _ctx_with_profile(tmp_env, tmp_path, P.Profile(ai=P.AiProfile(provider="none")), fake_binary("auth"))
    try:
        text = await PanelBackend(ctx).request_deep(1)
        assert "Yapay zekâ kapalı" in text
    finally:
        await close_context(ctx)


# --------------------------------------------------------------------------- server mode


def test_server_mode_binds_all_interfaces_and_needs_the_password(tmp_env: dict[str, str]) -> None:
    profile = P.Profile(mode="server")
    overrides = P.profile_overrides(profile)
    assert overrides["ui.host"] == "0.0.0.0" and overrides["ui.allow_remote"] is True
    assert "ui.host" not in P.profile_overrides(P.Profile(mode="local"))
    bundle = load_all(CONFIG_DIR, profile=profile)
    assert bundle.settings.ui.host == "0.0.0.0" and bundle.settings.ui.allow_remote

    class Ctx:
        def __init__(self, config: Any) -> None:
            self.config = config

    with pytest.raises(KelepirError, match="parola"):
        check_bind_host("0.0.0.0", Ctx(bundle))  # type: ignore[arg-type]
    secured = Ctx(bundle)
    import dataclasses

    secured.config = dataclasses.replace(bundle, secrets=Secrets.model_validate({"panel_password": "x" * 16}))
    check_bind_host("0.0.0.0", secured)  # type: ignore[arg-type]


def test_kelepir_mode_env_without_profile(tmp_env: dict[str, str], monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("KELEPIR_MODE", "server")
    bundle = load_all(CONFIG_DIR, profile="auto")
    assert bundle.profile is None and bundle.settings.ui.host == "0.0.0.0" and bundle.settings.ui.allow_remote
    monkeypatch.delenv("KELEPIR_MODE")
    assert load_all(CONFIG_DIR, profile="auto").settings.ui.host == "127.0.0.1"


# --------------------------------------------------------------------------- prompt


def test_prompt_unchanged_without_profile_and_follows_the_profile() -> None:
    base = UZMAN.read_text(encoding="utf-8")
    assert "Konya" not in base and "1.150.000" not in base  # the generic prompt (no profile)
    profile = P.Profile(filters=P.FiltersProfile(
        price_min=500_000, price_max=800_000, budget=700_000, km_max=None, automatic_only=False,
        paint=P.PaintProfile(hide_hood_roof=False, hide_heavy_paint=False)))
    settings = load_all(CONFIG_DIR, profile=profile).settings
    text = profiled_uzman_text(base, profile, settings)
    assert "500.000 – 800.000 TL" in text and "700.000 TL" in text
    assert "1.150.000" not in text and "950.000" not in text and "Konya" not in text
    assert "Corolla 1.8 Hybrid'de sınır 220.000" not in text and "Megane 4 1.3 TCe 2020 95 bin" not in text
    assert "manuel vitese de açık" in text and "ret sebebi DEĞİLDİR" in text
    assert "motor kaputu** ve **tavanda** boya" in text
    assert "çok sayıda boyalı/değişen parça" in text
    assert "km sınırı koymadı" in text and "200.000 km üstü" not in text
    assert "Direk, podye, şasi" in text  # structural rules always stay
    assert "## 13. Çıktı" in text and "## 4. Hasar tablosu" in text  # the rest is the same text

    strict = P.Profile(filters=P.FiltersProfile(base_city="Ankara", favourites=["corolla_e210_sedan_hybrid"]))
    strict_settings = load_all(CONFIG_DIR, profile=strict).settings
    strict_text = profiled_uzman_text(base, strict, strict_settings, load_all(CONFIG_DIR, profile=strict).models)
    assert "(Ankara, Aralık 2026)" in strict_text
    assert "Gerçek otomatik şanzıman" in strict_text and "200.000 km üstü gösterilmez" in strict_text
    assert "Favoriler: Toyota Corolla" in strict_text


def test_profiled_prompt_file_is_written_once(tmp_path: Path) -> None:
    profile = P.Profile()
    settings = load_all(CONFIG_DIR, profile=profile).settings
    first = profiled_prompt_file(UZMAN, profile, settings, None, out_dir=tmp_path)
    second = profiled_prompt_file(UZMAN, profile, settings, None, out_dir=tmp_path)
    assert first == second and first.is_file() and first.name.startswith("uzman-profil-")


async def test_pipeline_uses_the_profiled_prompt(tmp_env: dict[str, str], tmp_path: Path) -> None:
    profile = P.Profile(ai=P.AiProfile(provider="claude_cli"), filters=P.FiltersProfile(automatic_only=False))
    ctx = await _ctx_with_profile(tmp_env, tmp_path, profile, fake_binary("auth"))
    try:
        request = claude_cli.ClaudeRequest(kind=JobKind.ANALYZE, prompt="x", output_schema={}, cwd=tmp_path)
        out = await ctx.pipeline._profiled_request(request)  # type: ignore[union-attr]
        assert out.system_prompt_file is not None
        assert "manuel vitese de açık" in Path(out.system_prompt_file).read_text(encoding="utf-8")
        ctx.config = P.rebuild_bundle(ctx.config, None)  # no profile: the owner's uzman.md stays
        same = await ctx.pipeline._profiled_request(request)  # type: ignore[union-attr]
        assert same.system_prompt_file is None
    finally:
        await close_context(ctx)


def test_profile_yaml_roundtrip_of_server_mode(tmp_path: Path) -> None:
    P.save_profile(tmp_path / "profile.yaml", P.Profile(mode="server"))
    data = yaml.safe_load((tmp_path / "profile.yaml").read_text(encoding="utf-8"))
    assert data["mode"] == "server"
