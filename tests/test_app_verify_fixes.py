"""VERIFY (2026-11-30 fix swarm): regression tests for the integrator items applied after the 8 fix
agents (pipeline seams, bind-host wiring, watcher status, Turkish bot errors, secrets, model match).

Real YAML config, fake claude (patched run_claude), temp data dir, no network.
"""

from __future__ import annotations

import asyncio
import socket
from datetime import datetime
from pathlib import Path
from typing import Any

import pytest
from helpers_ai import sample_analyze_output, sample_extract_output
from helpers_valuation import write_inline_xlsx
from PIL import Image

from kelepir import cli
from kelepir.ai import claude_cli
from kelepir.ai.facts import merge_facts, report_from_analyze
from kelepir.app import main as app_main
from kelepir.app import pipeline as pipeline_module
from kelepir.app.main import build_context, close_context, run_jobs_now
from kelepir.app.pipeline import RESERVED_QUESTION, Pipeline, availability_notes
from kelepir.app.runtime import write_heartbeat
from kelepir.config.loader import load_all
from kelepir.config.settings import Secrets
from kelepir.core.context import AppContext
from kelepir.core.enums import (
    Category,
    Channel,
    Confidence,
    FactSource,
    FilterStep,
    GearboxClass,
    JobKind,
    JobLane,
    JobState,
    ListingSource,
    Severity,
    Tier,
    Visibility,
)
from kelepir.core.errors import KelepirError
from kelepir.core.models import EvaluationContext, FairValue, RawInput, RawListing
from kelepir.core.timeutil import tr_tz
from kelepir.db import repo
from kelepir.ingest.capture import MARK_DAMAGE, MARK_FIELDS, MARK_PAGE
from kelepir.normalize.generation import match_model
from kelepir.normalize.keywords import compile_keywords
from kelepir.normalize.listing import normalize_listing, raw_from_text
from kelepir.notify import actions
from kelepir.notify.telegram_bot import TelegramBot, failure_text
from kelepir.ops.health import get_registry
from kelepir.rules.decision import evaluate
from kelepir.rules.filters import run_filters
from kelepir.ui.app import check_bind_host
from kelepir.ui.backend import PanelBackend
from kelepir.valuation import tsb
from kelepir.valuation.distance import distance_km
from kelepir.valuation.negotiation import estimate_negotiation

COROLLA = """SAHİBİNDEN 2020 COROLLA 1.8 HYBRID DREAM
1.120.000 TL
Konya / Selçuklu
İlan No\t1287654399
Marka\tToyota
Seri\tCorolla
Model\t1.8 Hybrid Dream
Yıl\t2020
Yakıt Tipi\tHibrit
Vites\tOtomatik
KM\t98.000
Kasa Tipi\tSedan
Ağır Hasar Kayıtlı\tHayır
Kimden\tSahibinden
Açıklama
Kaput orijinal, tavan orijinal. LPG yoktur.
"""

MEGANE = """SAHİBİNDEN 2021 RENAULT MEGANE 1.3 TCE EDC TOUCH
1.010.000 TL
Konya / Selçuklu
Marka\tRenault
Seri\tMegane
Model\t1.3 TCe Touch
Yıl\t2021
Yakıt Tipi\tBenzin
Vites\tOtomatik
KM\t80.000
Kasa Tipi\tSedan
Ağır Hasar Kayıtlı\tHayır
Kimden\tSahibinden
Açıklama
Kaput orijinal, tavan orijinal. Tramer yok. LPG yok.
"""

AS_OF = datetime(2026, 12, 3, 10, 0, tzinfo=tr_tz())


class ForbiddenHttp:
    """ctx.http stand-in: any use is a test failure."""

    def __getattr__(self, name: str) -> Any:
        raise AssertionError(f"unexpected HTTP use: http.{name}")

    async def aclose(self) -> None:
        return None


async def _context(tmp_path: Path) -> AppContext:
    ctx = await build_context()
    await ctx.http.aclose()
    ctx.http = ForbiddenHttp()
    await tsb.import_xlsx(ctx.db, write_inline_xlsx(tmp_path / "202611R3.xlsx"))
    return ctx


def _pipeline(ctx: AppContext) -> Pipeline:
    assert isinstance(ctx.pipeline, Pipeline)
    return ctx.pipeline


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


# --------------------------------------------------------------------------- pipeline seams


async def test_analyze_prompt_carries_the_model_knowledge_block(tmp_env: dict[str, str], tmp_path: Path,
                                                               monkeypatch: pytest.MonkeyPatch) -> None:
    ctx = await _context(tmp_path)
    prompts: list[str] = []

    async def fake_run(request: claude_cli.ClaudeRequest, settings: Any, **kwargs: Any) -> claude_cli.ClaudeResult:
        prompts.append(request.prompt)
        return claude_cli.ClaudeResult(structured_output=sample_analyze_output())

    monkeypatch.setattr(claude_cli, "run_claude", fake_run)
    try:
        result = await _pipeline(ctx).process_input(RawInput(text=COROLLA, channel=Channel.CLI))
        assert result.job_ids, result.messages
        await run_jobs_now(ctx, result.job_ids)
        assert len(prompts) == 1
        assert "## Model bilgisi (sistem notları)" in prompts[0]
        assert "corolla_e210_sedan_hybrid" in prompts[0]
    finally:
        await close_context(ctx)


async def test_notes_use_the_pipelines_keyword_engine(tmp_env: dict[str, str], tmp_path: Path,
                                                     monkeypatch: pytest.MonkeyPatch) -> None:
    ctx = await _context(tmp_path)
    engines: list[Any] = []
    original = pipeline_module.facts_from_note

    def spy(text: str, **kwargs: Any) -> Any:
        engines.append(kwargs.get("engine"))
        return original(text, **kwargs)

    monkeypatch.setattr(pipeline_module, "facts_from_note", spy)
    try:
        pipeline = _pipeline(ctx)
        result = await pipeline.process_input(RawInput(text=COROLLA, note="LPG'siz, ağır hasar kaydı yoktur",
                                                       channel=Channel.CLI), deep=False)
        lid = result.listing_ids[0]
        await pipeline.add_user_note(lid, "kaput orijinal, tramer yok")
        assert len(engines) == 2 and all(e is pipeline.keyword_engine() for e in engines)
    finally:
        await close_context(ctx)


async def test_fair_value_gets_the_models_catalog(tmp_env: dict[str, str], tmp_path: Path,
                                                 monkeypatch: pytest.MonkeyPatch) -> None:
    ctx = await _context(tmp_path)
    seen: list[Any] = []
    original = pipeline_module.fair_value_for_listing

    async def spy(*args: Any, **kwargs: Any) -> Any:
        seen.append(kwargs.get("catalog"))
        return await original(*args, **kwargs)

    monkeypatch.setattr(pipeline_module, "fair_value_for_listing", spy)
    try:
        await _pipeline(ctx).process_input(RawInput(text=COROLLA, channel=Channel.CLI), deep=False)
        assert seen and seen[0] is ctx.config.models
    finally:
        await close_context(ctx)


def _capture_page(hood: str) -> str:
    return "\n".join([
        "URL: https://www.sahibinden.com/ilan/vasita-otomobil-toyota-corolla-1-8-hybrid-dream-1310352887/detay",
        "Başlık: Toyota Corolla 1.8 Hybrid Dream 2020",
        "Site: sahibinden",
        "İlan no: 1310352887",
        "",
        MARK_PAGE,
        "Toyota Corolla 1.8 Hybrid Dream",
        "1.199.000 TL",
        "",
        MARK_DAMAGE,
        f"Motor Kaputu: {hood}",
        "Tavan: Orijinal",
        "Bagaj Kapağı: Değişmiş",
        "",
        MARK_FIELDS,
        "Marka: Toyota",
        "Seri: Corolla",
        "Model: 1.8 Hybrid Dream",
        "Yıl: 2020",
        "",
    ])


async def test_extract_listing_takes_the_extension_pages_paint_diagram(tmp_env: dict[str, str], tmp_path: Path,
                                                                     monkeypatch: pytest.MonkeyPatch) -> None:
    """EXTRACT reads 'hood original' from the screenshot; the page's HASAR ŞEMASI says painted and
    wins for the listing-sourced reading (INGEST integrator item 1)."""
    ctx = await _context(tmp_path)

    async def fake_run(request: claude_cli.ClaudeRequest, settings: Any, **kwargs: Any) -> claude_cli.ClaudeResult:
        return claude_cli.ClaudeResult(structured_output=sample_extract_output())

    monkeypatch.setattr(claude_cli, "run_claude", fake_run)
    try:
        shot = tmp_path / "ekran-01.png"
        Image.new("RGB", (800, 600), "white").save(shot)
        raw = RawInput(files=[shot], text=_capture_page("Boyalı"), channel=Channel.PANEL)
        result = await _pipeline(ctx).process_input(raw, deep=False)
        assert result.listing_ids, (result.messages, result.errors)
        facts = await repo.get_facts(ctx.db, result.listing_ids[0])
        hood = [f for f in facts if f.field == "damage.hood" and f.source is FactSource.LISTING]
        statuses = {str(f.value.get("status") if isinstance(f.value, dict) else f.value) for f in hood}
        assert statuses == {"painted"}, hood
        assert any(f.field == "damage.trunk_lid" for f in facts)
    finally:
        await close_context(ctx)


# --------------------------------------------------------------------------- reservation badge


def _listing_with(extra: dict[str, Any]) -> Any:
    from kelepir.core.models import Listing

    return Listing(source=ListingSource.OTOKOC, source_listing_id="O-1", visibility=Visibility.FULL_INVENTORY,
                   extra=extra)


def test_availability_notes_block_alinir_for_reserved_or_sold_cars() -> None:
    reasons, questions = availability_notes(_listing_with({"reserved": True}))
    assert [(r.code, r.severity) for r in reasons] == [("rezerve", Severity.F2)]
    assert questions == [RESERVED_QUESTION] and questions[0].priority == 1
    sold_reasons, _ = availability_notes(_listing_with({"sold": True}))
    assert "Satıldı" in sold_reasons[0].message
    assert availability_notes(_listing_with({"reserved": False})) == ([], [])
    assert availability_notes(_listing_with({})) == ([], [])


def test_reserved_flag_turns_an_alinir_into_ara_with_the_question() -> None:
    cfg = load_all()
    engine = compile_keywords(cfg.keywords)
    raw = raw_from_text(MEGANE, channel=Channel.CLI)
    norm = normalize_listing(raw, catalog=cfg.models, engine=engine, settings=cfg.settings, current_year=2026)
    # K12 (adopted 2026-11-30): ALINIR needs an ekspertiz document behind the damage picture
    listing = norm.listing.model_copy(update={"extra": {**norm.listing.extra, "has_report": True}})
    sheet = merge_facts(list(norm.facts))
    fr = run_filters(listing, sheet, norm.model_match, norm.keyword_hits, settings=cfg.settings, rules=cfg.rules,
                     catalog=cfg.models, current_year=2026)
    assert fr.passed
    fv = FairValue(p25=1_140_000, p50=1_200_000, p75=1_260_000, n=14, confidence=Confidence.MEDIUM,
                   method="fixture")
    neg = estimate_negotiation(listing, fv, sheet, keyword_hits=norm.keyword_hits, history=[],
                               settings=cfg.settings, as_of=AS_OF)

    def run(extra: dict[str, Any]) -> Any:
        current = listing.model_copy(update={"extra": {**listing.extra, **extra}})
        badge_flags, questions = availability_notes(current)
        ctx = EvaluationContext(listing=current, facts=sheet, keyword_hits=norm.keyword_hits,
                                model_match=norm.model_match, filter_result=fr, fair_value=fv, negotiation=neg,
                                distance_km=distance_km(listing.city, cfg.cities), row_level=False, user_sent=True,
                                flags=[*norm.flags, *badge_flags], questions=questions, as_of=AS_OF)
        # the decision list's own verdict: since U24 the shown category of these cars is the AI's
        return evaluate(ctx, settings=cfg.settings, rules=cfg.rules, materials=cfg.panel_material,
                        catalog=cfg.models, rules_only=True)

    free = run({})
    assert free.category is Category.ALINIR, [r.message for r in free.reasons]
    reserved = run({"reserved": True})
    assert reserved.category is Category.ARA
    assert any(r.code == "rezerve" for r in reserved.reasons)
    assert reserved.questions and reserved.questions[0].code == "soru_rezerve"


async def test_pipeline_adds_the_reservation_question(tmp_env: dict[str, str], tmp_path: Path) -> None:
    ctx = await _context(tmp_path)
    try:
        rl = RawListing(
            source=ListingSource.OTOKOC, source_listing_id="O-77", visibility=Visibility.FULL_INVENTORY,
            channel=Channel.CORPORATE, title="Toyota Corolla 1.8 Hybrid Dream 2020", price_text="1.050.000 TL",
            fields={"make": "Toyota", "model": "Corolla", "version": "1.8 Hybrid Dream", "year": "2020",
                    "km": "90000", "gearbox": "Otomatik", "fuel": "Hibrit", "heavy_damage": "Hayır", "city": "Konya"},
            extra={"reserved": True},
        )
        result = await _pipeline(ctx).process_raw_listings([rl], user_sent=True)
        evaluation = result.evaluations[0]
        assert evaluation.category is not None and evaluation.category is not Category.ALINIR
        assert any(q.code == "soru_rezerve" for q in evaluation.questions)
    finally:
        await close_context(ctx)


# --------------------------------------------------------------------------- bind host (safety 6)


async def test_non_loopback_bind_is_refused_before_any_component_starts(tmp_env: dict[str, str]) -> None:
    ctx = await build_context()
    try:
        job_id, _ = await repo.enqueue_job(ctx.db, kind=JobKind.ANALYZE, lane=JobLane.U, idem_key="analyze:-:x")
        claimed = await repo.claim_job(ctx.db, JobLane.U)
        assert claimed is not None
        await write_heartbeat(ctx)
    finally:
        await close_context(ctx)
    with pytest.raises(KelepirError, match="reddedildi"):
        await asyncio.wait_for(app_main.run(open_browser=False, host="0.0.0.0", port=_free_port(),
                                            install_signals=False), timeout=30)
    ctx = await build_context()
    try:
        job = await repo.get_job(ctx.db, job_id)
        assert job is not None and job.state is JobState.RUNNING  # the runner never started
    finally:
        await close_context(ctx)


def test_make_server_passes_the_real_bind_host(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: dict[str, Any] = {}

    def fake_create_app(ctx: Any, **kwargs: Any) -> Any:
        seen.update(kwargs)

        async def app(scope: Any, receive: Any, send: Any) -> None:  # pragma: no cover - never served
            return None

        return app

    monkeypatch.setattr(app_main, "create_app", fake_create_app)
    app_main._make_server(object(), "127.0.0.1", 8799)  # type: ignore[arg-type]
    assert seen == {"bind_host": "127.0.0.1"}


async def test_panel_only_refuses_a_lan_bind_and_closes_the_context(tmp_env: dict[str, str],
                                                                   monkeypatch: pytest.MonkeyPatch) -> None:
    closed: list[Any] = []
    original_close = cli._close_context

    async def spy_close(ctx: AppContext) -> None:
        closed.append(ctx)
        await original_close(ctx)

    monkeypatch.setattr(cli, "_close_context", spy_close)
    args = type("Args", (), {"host": "0.0.0.0", "port": _free_port(), "no_browser": True, "context_factory": None})()
    with pytest.raises(KelepirError, match="reddedildi"):
        await cli._panel_only(args)  # type: ignore[arg-type]
    assert len(closed) == 1


async def test_remote_bind_needs_allow_remote_and_a_panel_token(tmp_env: dict[str, str]) -> None:
    ctx = await build_context()
    try:
        with pytest.raises(KelepirError):
            check_bind_host("0.0.0.0", ctx)
        settings = ctx.config.settings
        remote = settings.model_copy(update={"ui": settings.ui.model_copy(update={"allow_remote": True})})
        actions.replace_config(ctx, settings=remote, secrets=Secrets.model_validate({"panel": {"token": "kısa"}}))
        with pytest.raises(KelepirError, match="panel.token"):
            check_bind_host("0.0.0.0", ctx)
        actions.replace_config(ctx, secrets=Secrets.model_validate({"panel": {"token": "x" * 24}}))
        check_bind_host("0.0.0.0", ctx)  # remote mode with a token: allowed
        check_bind_host("127.0.0.1", ctx)
    finally:
        await close_context(ctx)


def test_secrets_model_has_a_panel_section_and_the_example_lists_it() -> None:
    secrets = Secrets.model_validate({"panel": {"token": ""}})
    assert secrets.panel.token is None
    assert Secrets().panel.token is None
    example = (Path(__file__).resolve().parents[1] / "tests" / "fixtures" / "config_ref" / "secrets.example.yaml").read_text(encoding="utf-8")
    assert "panel:" in example and "token:" in example


# --------------------------------------------------------------------------- watched folder status


async def test_watcher_pending_moves_show_as_a_warning_on_durum(tmp_env: dict[str, str],
                                                               monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(app_main, "WATCH_STATUS_S", 0.05)
    ctx = await build_context()
    try:
        app = app_main.Application(ctx)
        registry = get_registry(ctx)

        class StuckWatcher:
            pending = True

            async def run(self, stop: asyncio.Event) -> None:
                await stop.wait()

            def status(self) -> tuple[str, str]:
                if self.pending:
                    return "warn", "1 işlenmiş grup 'islenen' klasörüne taşınamadı (ilan.pdf)"
                return "ok", "gelen"

        watcher = StuckWatcher()
        task = asyncio.create_task(app._supervise_watcher(watcher, Path("gelen")))  # type: ignore[arg-type]
        await asyncio.sleep(0.3)
        item = next(i for i in registry.items() if i.name == app_main.WATCH_NAME)
        assert item.status == "warn" and "taşınamadı" in item.detail and item.action
        watcher.pending = False
        await asyncio.sleep(0.3)
        item = next(i for i in registry.items() if i.name == app_main.WATCH_NAME)
        assert item.status == "ok"
        app.stop.set()
        await asyncio.wait_for(task, timeout=5)
    finally:
        await close_context(ctx)


# --------------------------------------------------------------------------- Turkish bot errors (robustness 14)


def test_failure_text_never_shows_the_exception() -> None:
    text = failure_text("Analiz başarısız", RuntimeError(r"boom C:\Users\x\secret.txt"))
    assert text.startswith("Analiz başarısız: ") and "RuntimeError" not in text and "secret" not in text
    assert "dosyaya erişilemedi" in failure_text("x", PermissionError(13, "denied"))
    auth = claude_cli.ClaudeAuthError()
    assert auth.message in failure_text("Analiz başarısız", auth)


async def test_bot_replies_are_turkish_without_exception_text(tmp_env: dict[str, str]) -> None:
    ctx = await build_context()

    async def broken_intake(raw: RawInput) -> Any:
        raise ValueError("internal detail 12345")

    async def broken_note(listing_id: int, text: str) -> Any:
        raise RuntimeError("note internals")

    try:
        bot = TelegramBot(ctx, intake=broken_intake, note=broken_note)
        [reply] = await bot.process_raw(RawInput(text="x", channel=Channel.TELEGRAM))
        assert "Analiz başarısız" in reply.text and "12345" not in reply.text and "ValueError" not in reply.text
        [note_reply] = await bot.add_note(1, "kaput orijinal")
        assert "Not işlenemedi" in note_reply.text and "RuntimeError" not in note_reply.text
    finally:
        await close_context(ctx)


# --------------------------------------------------------------------------- report wording


def test_budget_cap_notes_use_turkish_labels() -> None:
    analyze = sample_analyze_output()
    analyze["rapor"]["pazarlik"].update({"acilis": 1_300_000, "hedef": 1_250_000, "tavan": 1_400_000})
    notes = report_from_analyze(analyze, budget=1_150_000)["pazarlik"]["notlar"]
    assert any(n.startswith("Açılış teklifi bütçe sınırına") for n in notes)
    assert any(n.startswith("Tavan fiyat") for n in notes)
    assert not any(n.startswith(("acilis", "hedef", "tavan")) for n in notes)


# --------------------------------------------------------------------------- external secrets file


async def test_panel_never_writes_an_external_secrets_file(tmp_env: dict[str, str], tmp_path: Path,
                                                         monkeypatch: pytest.MonkeyPatch) -> None:
    external = tmp_path / "run_secrets" / "kelepir_secrets.yaml"
    external.parent.mkdir(parents=True)
    external.write_text("telegram:\n  token: \"\"\n  chat_id: \"\"\n", encoding="utf-8")
    monkeypatch.setenv("KELEPIR_SECRETS_FILE", str(external))
    ctx = await build_context()
    try:
        backend = PanelBackend(ctx)
        errors = backend._write_secrets("telegram", {"chat_id": 5}, invalid="geçersiz")
        assert errors and "KELEPIR_SECRETS_FILE" in errors[0]
        assert "chat_id: \"\"" in external.read_text(encoding="utf-8")
    finally:
        await close_context(ctx)


# --------------------------------------------------------------------------- Renew price ceiling (INGEST item 4)


def test_renew_list_follows_the_configured_price_band() -> None:
    from kelepir.sources.registry import build_source

    settings = _cfg().settings
    custom = settings.model_copy(update={"price": settings.price.model_copy(update={"band_max": 1_250_000})})
    assert build_source("renew", custom).price_ceiling == 1_250_000  # type: ignore[attr-defined]
    assert build_source("renew", custom, price_ceiling=None).price_ceiling is None  # type: ignore[attr-defined]


# --------------------------------------------------------------------------- damage summary wording


def test_damage_summary_names_declared_originals_next_to_damage() -> None:
    """CLI check 'kaput tavan orijinal, sol ön kapı boyalı' printed 'sol ön kapı boyalı; 1 boyalı parça;
    diğer parçalar belirtilmemiş' as if hood/roof were unknown."""
    from kelepir.core.enums import Part, PartStatus
    from kelepir.core.models import DamagePart, FactSheet
    from kelepir.rules.damage import assess_damage

    cfg = _cfg()

    def summary(parts: dict[Any, Any]) -> str:
        damage = {p: DamagePart(part=p, status=s, source=FactSource.LISTING, confidence=0.9) for p, s in parts.items()}
        return assess_damage(FactSheet(damage=damage), make="Renault", model="Clio", generation=None, model_year=2022,
                             rules=cfg.rules, materials=cfg.panel_material).summary_tr

    text = summary({Part.HOOD: PartStatus.ORIGINAL, Part.ROOF: PartStatus.ORIGINAL,
                    Part.FRONT_LEFT_DOOR: PartStatus.PAINTED})
    assert text.startswith("sol ön kapı boyalı")
    assert "kaput, tavan orijinal (beyan)" in text and text.endswith("diğer parçalar belirtilmemiş")
    assert summary({Part.HOOD: PartStatus.ORIGINAL, Part.ROOF: PartStatus.ORIGINAL}) == \
        "kaput, tavan orijinal (beyan); diğer parçalar belirtilmemiş"


# --------------------------------------------------------------------------- model match (MODELS integrator items)

_CFG = None


def _cfg() -> Any:
    global _CFG
    if _CFG is None:
        _CFG = load_all()
    return _CFG


def _normalize(text: str, availability: Any = None) -> Any:
    cfg = _cfg()
    engine = compile_keywords(cfg.keywords)
    raw = raw_from_text(text, channel=Channel.CLI)
    return normalize_listing(raw, catalog=cfg.models, engine=engine, settings=cfg.settings,
                             availability=availability, current_year=2026)


TEMPLATE = ("SAHİBİNDEN {year} {make} {model} {version}\n1.150.000 TL\nKonya / Selçuklu\nMarka\t{make}\n"
            "Seri\t{model}\nModel\t{version}\nYıl\t{year}\nYakıt Tipi\tBenzin\nVites\tOtomatik\nKM\t50.000\n"
            "Ağır Hasar Kayıtlı\tHayır\nKimden\tSahibinden\nAçıklama\nTemiz.\n")


def test_an_engine_no_listed_variant_has_is_unlisted_and_ignores_the_family_gearbox_table() -> None:
    """i20 '1.0 T-GDI DCT' (dry DCT, 'listede yok (P4)') used to become the 1.4 MPI family at P2
    with a torque converter. U23 (2026-11-30) makes every 1.0 engine X, so the unlisted engine of
    this check is a '1.2 MPI DCT' now (no listed i20 variant has it either)."""
    norm = _normalize(TEMPLATE.format(year=2021, make="Hyundai", model="i20", version="1.2 MPI DCT Style"))
    match = match_model(norm.listing, _cfg().models, current_year=2026)
    assert match.variant_key is None and match.tier is Tier.P4
    assert any(f.code == "variant_not_listed" and f.step is FilterStep.F1 for f in match.flags)
    assert norm.listing.gearbox_class is not GearboxClass.TORQUE_CONVERTER
    assert match.gearbox_options == []
    one_litre = _normalize(TEMPLATE.format(year=2021, make="Hyundai", model="i20", version="1.0 T-GDI DCT Style"))
    assert match_model(one_litre.listing, _cfg().models, current_year=2026).tier is Tier.X  # U23


def test_tsb_availability_only_counts_for_an_engine_matched_variant() -> None:
    """A 2021 '1.3 TCe EDC' Clio flipped to the single-variant 1.0 TCe X-Tronic family (CVT)
    because that family's variant got a free 'TSB' signal without any engine match."""
    years = {("clio5_10tce_xtronic", "tce10_xtronic"): {2020, 2021, 2022, 2023},
             ("clio5_13tce", "tce13_edc"): {2019, 2020}}

    def available(family_key: str, variant_key: str | None, year: int) -> bool | None:
        if not variant_key:
            return None
        known = years.get((family_key, variant_key))
        return None if known is None else year in known

    text = TEMPLATE.format(year=2021, make="Renault", model="Clio", version="1.3 TCe EDC Touch")
    norm = _normalize(text, availability=available)
    match = match_model(norm.listing, _cfg().models, availability=available, current_year=2026)
    assert match.family_key == "clio5_13tce"
    assert norm.listing.gearbox_class is not GearboxClass.CVT
    assert any(e.code == "tsb_unavailable" for e in match.data_errors)  # the stated year is doubtful
    # A real X-Tronic listing still gets its family (engine matched, TSB year known).
    xtronic = _normalize(TEMPLATE.format(year=2021, make="Renault", model="Clio", version="1.0 TCe X-Tronic Touch"),
                         availability=available)
    assert match_model(xtronic.listing, _cfg().models, availability=available,
                       current_year=2026).family_key == "clio5_10tce_xtronic"
