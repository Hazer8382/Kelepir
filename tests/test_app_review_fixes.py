"""INTEGRATION: regression tests for the 2026-11-29 review findings (pipeline, report, runtime).

rules-spec M1/M3/M4/M6, robustness 3/4/7/10/11/14, safety 2 (D7) and 3/4, deep report rendering.
Real YAML config, fake claude (or a patched run_claude), no network.
"""

from __future__ import annotations

import json
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import pymupdf
import pytest
from helpers_ai import fake_binary, sample_analyze_output, sample_extract_output, write_json
from helpers_valuation import write_inline_xlsx
from PIL import Image

from kelepir.ai import claude_cli, queue
from kelepir.ai.facts import report_from_analyze
from kelepir.ai.research_cache import put_research
from kelepir.app import pipeline as pipeline_module
from kelepir.app.main import build_context, close_context, run_jobs_now
from kelepir.app.pipeline import (
    AI_EVIDENCE_PREFIX,
    Pipeline,
    _relocate_sync,
    ai_basis_changed,
    clears_hard_rule,
    neutralize_clearing,
    research_family,
)
from kelepir.app.report import deep_report_html, report_html
from kelepir.app.runtime import describe_error, resolve_stored_path, stored_path, user_error
from kelepir.config.settings import Secrets
from kelepir.core.context import AppContext
from kelepir.core.enums import (
    Category,
    Channel,
    FactField,
    FactSource,
    FilterStep,
    JobLane,
    ListingSource,
    Part,
    PartStatus,
    Stage,
    Visibility,
)
from kelepir.core.models import Evaluation, Fact, Listing, PriceInfo, RawInput, RawListing
from kelepir.db import repo
from kelepir.ingest.intake import PreparedInput
from kelepir.notify import actions
from kelepir.valuation import tsb

COROLLA = """SAHİBİNDEN TEMİZ 2020 COROLLA 1.8 HYBRID DREAM
1.199.000 TL
Konya / Selçuklu / Yazır Mh.
İlan No\t1287654321
Marka\tToyota
Seri\tCorolla
Model\t1.8 Hybrid Dream
Yıl\t2020
Yakıt Tipi\tHibrit
Vites\tOtomatik
KM\t148.000
Kasa Tipi\tSedan
Renk\tBeyaz
Ağır Hasar Kayıtlı\tHayır
Kimden\tSahibinden
Açıklama
Kaput orijinal, tavan orijinal. Sol ön ve sol arka kapı boyalı (2 parça boyalı), değişen yoktur.
Tramer kaydı 14.500 TL (2023). LPG yoktur. Satıcıya ulaşmak için 0532 111 22 33.
"""

# Nothing about hood, roof, heavy damage, LPG or tramer is declared.
BARE_COROLLA = """SAHİBİNDEN 2020 COROLLA 1.8 HYBRID DREAM
990.000 TL
Konya / Selçuklu
İlan No\t1287650001
Marka\tToyota
Seri\tCorolla
Model\t1.8 Hybrid Dream
Yıl\t2020
Yakıt Tipi\tHibrit
Vites\tOtomatik
KM\t120.000
Kimden\tSahibinden
Açıklama
Temiz araç.
"""

PEUGEOT_3008 = """SAHİBİNDEN 2021 PEUGEOT 3008 1.5 BLUEHDI EAT8
1.150.000 TL
Ankara / Çankaya
İlan No\t1290000301
Marka\tPeugeot
Seri\t3008
Model\t1.5 BlueHDi Allure
Yıl\t2021
Yakıt Tipi\tDizel
Vites\tOtomatik
KM\t80.000
Ağır Hasar Kayıtlı\tHayır
Kimden\tSahibinden
Açıklama
Temiz.
"""


class ForbiddenHttp:
    """ctx.http stand-in: any use is a test failure."""

    def __getattr__(self, name: str) -> Any:
        raise AssertionError(f"unexpected HTTP use: http.{name}")

    async def aclose(self) -> None:
        return None


async def _context(tmp_path: Path, binary: Any = None) -> AppContext:
    ctx = await build_context(claude_binary=binary)
    await ctx.http.aclose()
    ctx.http = ForbiddenHttp()
    await tsb.import_xlsx(ctx.db, write_inline_xlsx(tmp_path / "202611R3.xlsx"))
    return ctx


@pytest.fixture
async def app_ctx(tmp_env: dict[str, str], tmp_path: Path) -> AsyncIterator[AppContext]:
    ctx = await _context(tmp_path)
    try:
        yield ctx
    finally:
        await close_context(ctx)


def _pipeline(ctx: AppContext) -> Pipeline:
    assert isinstance(ctx.pipeline, Pipeline)
    return ctx.pipeline


def _cli(text: str) -> RawInput:
    return RawInput(text=text, channel=Channel.CLI)


def _telegram_on(ctx: AppContext, *, minimal: bool | None = None) -> None:
    """Telegram configured; ``minimal`` None keeps config/settings.yaml (minimal mode, U14)."""
    settings = ctx.config.settings
    changes: dict[str, Any] = {"enabled": True}
    if minimal is not None:
        changes["minimal"] = minimal
    actions.replace_config(ctx, secrets=Secrets.model_validate({"telegram": {"token": "1:A", "chat_id": 5}}),
                           settings=settings.model_copy(update={"telegram": settings.telegram.model_copy(
                               update=changes)}))


def _renew_corolla(price: str, *, extra: dict[str, Any] | None = None, listing_id: str = "R-900",
                   description: str = "Kaput orijinal, tavan orijinal. Ağır hasar kaydı yoktur.") -> RawListing:
    return RawListing(
        source=ListingSource.RENEW, source_listing_id=listing_id, visibility=Visibility.FULL_INVENTORY,
        channel=Channel.CORPORATE, title="Toyota Corolla 1.8 Hybrid Dream 2020", price_text=price,
        description=description,
        fields={"make": "Toyota", "model": "Corolla", "version": "1.8 Hybrid Dream", "year": "2020", "km": "90000",
                "gearbox": "Otomatik", "fuel": "Hibrit", "heavy_damage": "Hayır", "city": "Konya", "body": "Sedan"},
        extra={"source_url": f"https://renewturkiye.com/ilan/{listing_id.lower()}", **(extra or {})},
    )


def _item(**kw: Any) -> dict[str, Any]:
    base = {"alan": "note", "parca": None, "durum": None, "mikron": None, "evet_hayir": None, "lpg": None,
            "km_geri": None, "tramer_tl": None, "tramer_yil": None, "sadece_sokulur_takilir": None, "sayi": None,
            "metin": None, "kaynak": "ilan", "kanit": "ilan", "guven": 0.9}
    base.update(kw)
    return base


def _ai_says_alinmaz(tmp_path: Path) -> list[str]:
    analyze = sample_analyze_output()
    analyze["karar"] = "ALINMAZ"
    analyze["olgular"] = [o for o in analyze["olgular"] if o.get("alan") != "scam_signal"]
    analyze["karar_gerekceleri"] = [{"kod": "pahali", "mesaj": "ilan fiyatı piyasanın üstünde", "parca": None}]
    return fake_binary("success", output=write_json(tmp_path / "analyze_alinmaz.json", analyze))


async def _jobs(ctx: AppContext) -> list[dict[str, Any]]:
    return await ctx.db.fetchall("SELECT * FROM job ORDER BY id")


def _text_pdf(path: Path, text: str) -> Path:
    doc = pymupdf.open()
    doc.new_page().insert_textbox(pymupdf.Rect(40, 40, 560, 800), text, fontname="helv", fontsize=11)
    doc.save(path)
    doc.close()
    return path


# --------------------------------------------------------------------------- M1: the AI never upgrades


def test_clears_hard_rule_recognises_every_clearing_fact() -> None:
    def fact(field: str, value: Any) -> Fact:
        return Fact(field=field, value=value, source=FactSource.LISTING)

    clearing = [
        Fact.damage(Part.HOOD, PartStatus.ORIGINAL, source=FactSource.LISTING),
        Fact.damage(Part.ROOF, PartStatus.PDR, source=FactSource.LISTING),
        Fact.damage(Part.B_PILLAR_LEFT, PartStatus.ORIGINAL, source=FactSource.PHOTO),
        fact("heavy_damage", False), fact("proxy_sale", False), fact("taxi_commercial", False),
        fact("lpg", "none"), fact("km_rollback", False), fact("fuel", "Benzin"),
        fact("tramer", {"declared_none": True, "records": [], "total_tl": None}),
        fact("tramer", {"declared_none": False, "records": [{"amount_tl": 9000}], "bolt_on_only": True}),
    ]
    assert all(clears_hard_rule(f) for f in clearing)
    not_clearing = [
        Fact.damage(Part.HOOD, PartStatus.PAINTED, source=FactSource.LISTING),
        Fact.damage(Part.FRONT_LEFT_DOOR, PartStatus.ORIGINAL, source=FactSource.LISTING),  # not a hard-rule part
        fact("heavy_damage", True), fact("lpg", "present"), fact("km_rollback", "documented"),
        fact("fuel", "Benzin & LPG"), fact("mechanical", "Ön balatalar %20"), fact("fleet_rental", False),
        fact("tramer", {"declared_none": False, "records": [{"amount_tl": 9000}], "bolt_on_only": None}),
    ]
    assert not any(clears_hard_rule(f) for f in not_clearing)


def test_neutralize_keeps_downgrades_and_tramer_amounts() -> None:
    hood = Fact.damage(Part.HOOD, PartStatus.ORIGINAL, source=FactSource.LISTING)
    assert neutralize_clearing(hood) is None
    painted = Fact.damage(Part.HOOD, PartStatus.PAINTED, source=FactSource.LISTING)
    assert neutralize_clearing(painted) is painted
    tramer = Fact(field="tramer", value={"declared_none": False, "records": [{"amount_tl": 9000, "year": 2023}],
                                         "total_tl": None, "bolt_on_only": True}, source=FactSource.LISTING)
    kept = neutralize_clearing(tramer)
    assert kept is not None and kept.value["records"] == [{"amount_tl": 9000, "year": 2023}]
    assert kept.value["bolt_on_only"] is None and not clears_hard_rule(kept)
    report = Fact.damage(Part.HOOD, PartStatus.ORIGINAL, source=FactSource.REPORT)
    assert Pipeline._admissible_ai_fact(report) is report  # a real report may clear (allowed only with one)
    assert Pipeline._admissible_ai_fact(hood) is None


async def test_ai_listing_facts_cannot_clear_hard_rule_items(tmp_env: dict[str, str], tmp_path: Path) -> None:
    analyze = sample_analyze_output()
    analyze["karar"] = "ALINIR"
    analyze["olgular"] = [
        _item(alan="damage", parca="hood", durum="original"),
        _item(alan="damage", parca="roof", durum="original"),
        _item(alan="heavy_damage", evet_hayir=False),
        _item(alan="lpg", lpg="none"),
        _item(alan="tramer", evet_hayir=False),
        _item(alan="km_rollback", evet_hayir=False),
        _item(alan="fuel", metin="Benzin"),
        _item(alan="mechanical", metin="Ön balatalar %20"),
        _item(alan="damage", parca="front_left_door", durum="painted"),
    ]
    binary = fake_binary("success", output=write_json(tmp_path / "analyze.json", analyze))
    ctx = await _context(tmp_path, binary)
    try:
        result = await _pipeline(ctx).process_input(_cli(BARE_COROLLA))
        lid, job_id = result.listing_ids[0], result.job_ids[0]
        quick = await repo.latest_evaluation(ctx.db, lid)
        [job] = await run_jobs_now(ctx, [job_id])
        assert job is not None and job.result is not None and job.result["facts_neutralized"] == 7
        ai_facts = [f for f in await repo.get_facts(ctx.db, lid) if (f.evidence or "").startswith(AI_EVIDENCE_PREFIX)]
        assert {f.field for f in ai_facts} == {"mechanical", "damage.front_left_door"}
        assert not any(clears_hard_rule(f) for f in ai_facts)
        deep = await repo.latest_evaluation(ctx.db, lid, stage=Stage.DEEP)
        assert quick is not None and quick.category is not None
        assert deep is not None and deep.ai_category is Category.ALINIR
        # U24: the AI decides a car outside the hard rules, but its listing facts never clear a hard-rule
        # item: the hood stays unknown for the rules (the AI's ALINIR rests on its own judgement)
        assert deep.category is Category.ALINIR and deep.scores.extra["authority"] == "yz"
        assert any(code.startswith("hasar_hood") for code in deep.scores.extra["gate_open"])
    finally:
        await close_context(ctx)


async def test_followup_photo_is_not_report_evidence_but_an_ekspertiz_pdf_is(app_ctx: AppContext,
                                                                             tmp_path: Path) -> None:
    pipeline = _pipeline(app_ctx)
    lid = (await pipeline.process_input(_cli(COROLLA), deep=False)).listing_ids[0]
    shot = tmp_path / "arac.png"
    Image.new("RGB", (640, 480), "gray").save(shot)
    await pipeline.process_input(RawInput(listing_id=lid, files=[shot], channel=Channel.PANEL), deep=False)
    listing = await repo.get_listing(app_ctx.db, lid)
    assert listing is not None and not listing.extra.get("has_report")
    pdf = _text_pdf(tmp_path / "ekspertiz.pdf",
                    "EKSPERTIZ RAPORU\nRapor No: 4711\nParca adi / Tespit\nMotor kaputu: orijinal (mikron 110)\n"
                    "Kaporta: degisen parca yok\nBoya kalinligi olcumu yapildi.\nKontrol edilemedi: yok\n")
    await pipeline.process_input(RawInput(listing_id=lid, files=[pdf], channel=Channel.PANEL), deep=False)
    listing = await repo.get_listing(app_ctx.db, lid)
    assert listing is not None and listing.extra.get("has_report") is True
    reports = [a for a in await repo.list_attachments(app_ctx.db, lid) if a["kind"] == "ekspertiz"]
    assert reports  # the original PDF lives under data/raw (14-day retention), not in data/analiz
    assert resolve_stored_path(reports[0]["path"], app_ctx.config.paths.data_dir).is_relative_to(
        app_ctx.config.paths.raw_dir)


# --------------------------------------------------------------------------- M3: baseline flag


async def test_user_sent_listing_from_the_baseline_crawl_gets_a_verdict_and_f6(app_ctx: AppContext) -> None:
    _telegram_on(app_ctx)
    pipeline = _pipeline(app_ctx)
    first = await pipeline.process_raw_listings([_renew_corolla("1.050.000 TL", extra={"baseline": True},
                                                                listing_id="R-500")])
    # current stock: a quiet verdict for the panel, nothing for Telegram; U24: its AI decision is queued
    # quietly in lane A
    assert [e.scores.extra.get("current_stock") for e in first.evaluations] == [True]
    assert [(j["kind"], j["lane"]) for j in await _jobs(app_ctx)] == [("analyze", "A")]
    assert await app_ctx.db.fetchval("SELECT COUNT(*) FROM outbox") == 0
    result = await pipeline.process_raw_listings([_renew_corolla("1.050.000 TL", listing_id="R-500")], user_sent=True)
    listing = await repo.get_listing(app_ctx.db, result.listing_ids[0])
    assert listing is not None and listing.extra["baseline"] is False and listing.extra["user_sent"] is True
    assert result.evaluations and result.evaluations[0].category is not None
    assert [(j["kind"], j["lane"]) for j in await _jobs(app_ctx)][-1] == ("analyze", "U")
    kinds = [r["kind"] for r in await app_ctx.db.fetchall("SELECT kind FROM outbox")]
    assert "verdict" in kinds


async def test_a_later_crawl_clears_a_stale_baseline_flag(app_ctx: AppContext) -> None:
    pipeline = _pipeline(app_ctx)
    await pipeline.process_raw_listings([_renew_corolla("1.050.000 TL", extra={"baseline": True}, listing_id="R-7")])
    changed = _renew_corolla("1.040.000 TL", listing_id="R-7")  # fetch_detail never sets 'baseline'
    result = await pipeline.process_raw_listings([changed])
    listing = await repo.get_listing(app_ctx.db, result.listing_ids[0])
    assert listing is not None and listing.extra["baseline"] is False
    assert await repo.latest_evaluation(app_ctx.db, result.listing_ids[0]) is not None


# --------------------------------------------------------------------------- M4: stale AI verdicts


def test_ai_basis_changed_rules() -> None:
    basis = {"price_cash": 1_290_000, "facts": "abc"}
    assert not ai_basis_changed(basis, {"price_cash": 1_290_000, "facts": "abc"})
    assert not ai_basis_changed(basis, {"price_cash": 1_285_000, "facts": "abc"})  # < 1 % is noise
    assert ai_basis_changed(basis, {"price_cash": 1_270_000, "facts": "abc"})
    assert not ai_basis_changed(basis, {"price_cash": 1_350_000, "facts": "abc"})  # a higher price keeps it
    assert not ai_basis_changed(basis, {"price_cash": None, "facts": "abc"})
    assert ai_basis_changed({"price_cash": None, "facts": "abc"}, {"price_cash": 1_000_000, "facts": "abc"})
    assert ai_basis_changed(basis, {"price_cash": 1_290_000, "facts": "xyz"})


async def test_price_drop_drops_the_stale_ai_verdict_and_requeues_lane_a(tmp_env: dict[str, str],
                                                                         tmp_path: Path) -> None:
    ctx = await _context(tmp_path, _ai_says_alinmaz(tmp_path))
    try:
        pipeline = _pipeline(ctx)
        first = await pipeline.process_raw_listings([_renew_corolla("1.290.000 TL")])
        lid = first.listing_ids[0]
        assert [j["lane"] for j in await _jobs(ctx)] == ["A"]
        await run_jobs_now(ctx, first.job_ids)
        deep = await repo.latest_evaluation(ctx.db, lid, stage=Stage.DEEP)
        assert deep is not None and deep.ai_category is Category.ALINMAZ and deep.category is Category.ALINMAZ
        assert deep.scores.extra["ai_basis"]["price_cash"] == 1_290_000
        same = await pipeline.reevaluate(lid)  # nothing changed: the AI verdict stays in force
        assert same is not None and same.ai_category is Category.ALINMAZ
        second = await pipeline.process_raw_listings([_renew_corolla("960.000 TL")])
        ev = second.evaluations[0]
        assert ev.ai_category is None and not any(r.step is FilterStep.F6 for r in ev.reasons)
        assert ev.category is not None and ev.category is not Category.ALINMAZ
        jobs = await _jobs(ctx)
        assert len(jobs) == 2 and jobs[1]["lane"] == "A" and jobs[1]["state"] == "pending"
        assert second.job_ids == [jobs[1]["id"]]
    finally:
        await close_context(ctx)


async def test_user_note_after_a_deep_verdict_queues_a_new_user_analysis(tmp_env: dict[str, str],
                                                                         tmp_path: Path) -> None:
    ctx = await _context(tmp_path, _ai_says_alinmaz(tmp_path))
    try:
        pipeline = _pipeline(ctx)
        first = await pipeline.process_raw_listings([_renew_corolla("960.000 TL", listing_id="R-61")], user_sent=True)
        lid = first.listing_ids[0]
        await run_jobs_now(ctx, first.job_ids)
        deep = await repo.latest_evaluation(ctx.db, lid, stage=Stage.DEEP)
        assert deep is not None and deep.category is Category.ALINMAZ
        evaluation = await pipeline.add_user_note(lid, "satıcı dedi: kaput orijinal, tavan orijinal, boya yok")
        assert evaluation is not None and evaluation.ai_category is None
        jobs = await _jobs(ctx)
        assert len(jobs) == 2 and (jobs[1]["lane"], jobs[1]["state"]) == ("U", "pending")
    finally:
        await close_context(ctx)


# --------------------------------------------------------------------------- M6 / robustness 10


async def test_observation_without_price_keeps_the_known_cash_price(app_ctx: AppContext) -> None:
    pipeline = _pipeline(app_ctx)
    lid = (await pipeline.process_input(_cli(COROLLA), deep=False)).listing_ids[0]
    no_price = COROLLA.replace("1.199.000 TL\n", "").replace("KM\t148.000", "KM\t148.500")
    again = await pipeline.process_input(_cli(no_price), deep=False)
    assert again.listing_ids == [lid]
    listing = await repo.get_listing(app_ctx.db, lid)
    assert listing is not None and listing.price is not None and listing.price.cash == 1_199_000
    assert again.evaluations[0].filter_result.failed_step is not FilterStep.F2


async def test_lane_a_never_queues_a_second_analyze_while_one_is_active(app_ctx: AppContext) -> None:
    pipeline = _pipeline(app_ctx)
    await pipeline.process_raw_listings([_renew_corolla("1.050.000 TL", listing_id="R-10")])
    assert len(await _jobs(app_ctx)) == 1
    more = _renew_corolla("1.050.000 TL", listing_id="R-10",
                          description="Kaput orijinal, tavan orijinal. Ağır hasar kaydı yoktur. Tramer 5.000 TL.")
    result = await pipeline.process_raw_listings([more])
    assert result.job_ids == [] and len(await _jobs(app_ctx)) == 1


# --------------------------------------------------------------------------- robustness 3: EXTRACT errors


@pytest.mark.parametrize("minimal", [False, True])
async def test_extract_usage_limit_parks_lane_a_and_alerts(tmp_env: dict[str, str], tmp_path: Path,
                                                           minimal: bool) -> None:
    """The usage limit parks lane A; the Telegram notice only outside minimal mode (U14: no critical alert)."""
    ctx = await _context(tmp_path, fake_binary("usage_limit"))
    try:
        _telegram_on(ctx, minimal=minimal)
        shot = tmp_path / "ilan.png"
        Image.new("RGB", (800, 600), "white").save(shot)
        result = await _pipeline(ctx).process_input(RawInput(files=[shot], channel=Channel.PANEL))
        assert result.errors and "Görseller okunamadı" in result.errors[0]
        assert await queue.lane_a_parked(ctx.db) is not None
        assert await queue.paused_state(ctx.db) is None
        keys = [r["dedupe_key"] for r in await ctx.db.fetchall("SELECT dedupe_key FROM outbox")]
        assert any(k.startswith("alert:queue_usage_limit:") for k in keys) is not minimal
    finally:
        await close_context(ctx)


async def test_extract_auth_error_pauses_every_lane(tmp_env: dict[str, str], tmp_path: Path) -> None:
    ctx = await _context(tmp_path, fake_binary("auth"))
    try:
        _telegram_on(ctx)  # minimal mode (the default): the Claude login alert is critical, it is sent
        shot = tmp_path / "ilan.png"
        Image.new("RGB", (800, 600), "white").save(shot)
        result = await _pipeline(ctx).process_input(RawInput(files=[shot], channel=Channel.PANEL))
        assert result.errors and "Görseller okunamadı" in result.errors[0]
        assert await queue.paused_state(ctx.db) is not None
        keys = [r["dedupe_key"] for r in await ctx.db.fetchall("SELECT dedupe_key FROM outbox")]
        assert any(k.startswith("alert:queue_auth:") for k in keys)
    finally:
        await close_context(ctx)


async def test_extract_retries_once_with_half_the_images(tmp_env: dict[str, str], tmp_path: Path,
                                                         monkeypatch: pytest.MonkeyPatch) -> None:
    ctx = await _context(tmp_path)
    calls: list[list[Path]] = []

    async def flaky(request: claude_cli.ClaudeRequest, settings: Any, **kwargs: Any) -> claude_cli.ClaudeResult:
        calls.append(list(request.files))
        assert kwargs.get("lane") is JobLane.U
        if len(calls) == 1:
            raise claude_cli.ClaudeMaxTurnsError()
        return claude_cli.ClaudeResult(structured_output=sample_extract_output())

    monkeypatch.setattr(claude_cli, "run_claude", flaky)
    try:
        shots = []
        for index in range(4):
            shot = tmp_path / f"ekran{index}.png"
            Image.new("RGB", (800, 600), (index * 40, 10, 10)).save(shot)
            shots.append(shot)
        result = await _pipeline(ctx).process_input(RawInput(files=shots, channel=Channel.PANEL), deep=False)
        assert [len(c) for c in calls] == [4, 2]
        assert not result.errors and len(result.listing_ids) == 1
    finally:
        await close_context(ctx)


# --------------------------------------------------------------------------- safety 3/4: KVKK scrubbing


async def test_extract_inputs_and_notes_are_pii_scrubbed(tmp_env: dict[str, str], tmp_path: Path) -> None:
    record = tmp_path / "extract_call.json"
    binary = fake_binary("success", output=write_json(tmp_path / "extract.json", sample_extract_output()),
                         record=record)
    ctx = await _context(tmp_path, binary)
    try:
        shot = tmp_path / "ilan.png"
        Image.new("RGB", (800, 600), "white").save(shot)
        raw = RawInput(files=[shot], text="İlan sahibine ulaşın: 0532 111 22 33", note="satıcı 0544 999 88 77 dedi",
                       channel=Channel.PANEL)
        result = await _pipeline(ctx).process_input(raw, deep=False)
        stdin = json.loads(record.read_text(encoding="utf-8"))["stdin"]
        assert "0532 111 22 33" not in stdin and "0544 999 88 77" not in stdin
        notes = [f.value for f in await repo.get_facts(ctx.db, result.listing_ids[0]) if f.field == "note"]
        assert notes and not any("0544" in str(n) for n in notes)
    finally:
        await close_context(ctx)


async def test_user_note_is_scrubbed_before_it_is_stored(app_ctx: AppContext) -> None:
    pipeline = _pipeline(app_ctx)
    lid = (await pipeline.process_input(_cli(COROLLA), deep=False)).listing_ids[0]
    evaluation = await pipeline.add_user_note(lid, "satıcı Mehmet Bey 0532 123 45 67 aradım, kaput orijinal dedi")
    assert evaluation is not None
    facts = await repo.get_facts(app_ctx.db, lid)
    notes = [str(f.value) for f in facts if f.field == FactField.NOTE.value]
    assert notes and not any("0532" in n for n in notes)
    assert any(f.field == "damage.hood" and f.source is FactSource.SELLER_PHONE for f in facts)


# --------------------------------------------------------------------------- robustness 4: research cache


def test_research_family_identifies_the_model() -> None:
    base = {"source": ListingSource.USER, "source_listing_id": "x", "visibility": Visibility.USER_SUBMITTED}
    assert research_family(Listing(**base, family_key="corolla_e210_sedan", make="Toyota",
                                   model="Corolla")) == "corolla_e210_sedan"
    assert research_family(Listing(**base, make="Citroen", model="C4")) == "Citroen/C4"
    assert research_family(Listing(**base, make="Citroen")) is None


async def test_research_of_one_unlisted_car_is_not_served_to_another(tmp_env: dict[str, str], tmp_path: Path) -> None:
    record = tmp_path / "analyze_call.json"
    binary = fake_binary("success", output=write_json(tmp_path / "analyze.json", sample_analyze_output()),
                         record=record)
    ctx = await _context(tmp_path, binary)
    try:
        pipeline = _pipeline(ctx)
        c4 = PEUGEOT_3008.replace("PEUGEOT 3008", "CITROEN C4").replace("Peugeot", "Citroen").replace(
            "Seri\t3008", "Seri\tC4").replace("1290000301", "1290000302")
        # round 5: an off-list (P4) car that is not very cheap is hidden and gets no automatic AI, so the
        # analyses are asked by hand ('Yeniden analiz'); the research cache path is the same
        first = await pipeline.process_input(_cli(c4))
        first_job = first.job_ids[0] if first.job_ids else await pipeline.request_deep(first.listing_ids[0])
        assert first_job is not None, first.messages
        await run_jobs_now(ctx, [first_job])
        second = await pipeline.process_input(_cli(PEUGEOT_3008))
        second_job = second.job_ids[0] if second.job_ids else await pipeline.request_deep(second.listing_ids[0])
        assert second_job is not None, second.messages
        await run_jobs_now(ctx, [second_job])
        stdin = json.loads(record.read_text(encoding="utf-8"))["stdin"]
        assert "önbellekte var" not in stdin  # the C4's research was not reused for the 3008
        keys = [r["key"] for r in await ctx.db.fetchall("SELECT key FROM model_research_cache")]
        assert len(keys) == 2 and not any(k.startswith("-|") for k in keys)
    finally:
        await close_context(ctx)


async def test_startup_cleanup_removes_research_rows_without_a_model(app_ctx: AppContext) -> None:
    await put_research(app_ctx.db, "-|1.5 bluehdi|torque_converter|-", {"ozet": "yanlış araç"})
    await put_research(app_ctx.db, "citroen/c4|1.5 bluehdi|torque_converter|-", {"ozet": "doğru"})
    assert await _pipeline(app_ctx).startup_cleanup() == 1
    keys = [r["key"] for r in await app_ctx.db.fetchall("SELECT key FROM model_research_cache")]
    assert keys == ["citroen/c4|1.5 bluehdi|torque_converter|-"]


# --------------------------------------------------------------------------- robustness 7/11, safety 2 (D7)


def test_relocate_survives_an_open_file_and_keeps_originals_out_of_analiz(tmp_path: Path) -> None:
    old = tmp_path / "analiz" / "_gelen_20261129-230000_abc123"
    (old / "kaynak").mkdir(parents=True)
    image = old / "01_ilan.png"
    image.write_bytes(b"png")
    original = old / "kaynak" / "01_ilan.png"
    original.write_bytes(b"png-original")
    prepared = PreparedInput(raw=RawInput(text="x", channel=Channel.CLI), workdir=old, images=[image],
                             other_files=[original])
    target = tmp_path / "analiz" / "7" / "20261129-230000_abc123"
    raw_target = tmp_path / "raw" / "ilan" / "7" / "20261129-230000_abc123"
    with image.open("rb"):  # e.g. an antivirus scan or a thumbnailer holding the file (Windows)
        moved = _relocate_sync(prepared, target, raw_target)
    assert Path(moved.workdir) == target and moved.images[0] == target / "01_ilan.png"
    assert moved.images[0].read_bytes() == b"png"
    assert moved.other_files == [raw_target / "01_ilan.png"] and moved.other_files[0].is_file()
    assert not (target / "kaynak").exists()


async def test_originals_and_saved_pages_go_to_raw_not_analiz(app_ctx: AppContext, tmp_path: Path) -> None:
    page = tmp_path / "ilan_sayfasi.html"
    page.write_text("<html><body><h1>Corolla</h1><p>Satıcı: Ahmet 0533 000 11 22</p></body></html>",
                    encoding="utf-8")
    result = await _pipeline(app_ctx).process_input(
        RawInput(text=COROLLA, files=[page], channel=Channel.PANEL), deep=False)
    lid = result.listing_ids[0]
    paths = app_ctx.config.paths
    analiz_files = [p for p in (paths.analiz_dir / str(lid)).rglob("*") if p.is_file()]
    assert analiz_files and not any(p.suffix == ".html" or "kaynak" in p.parts for p in analiz_files)
    assert list(paths.raw_dir.rglob("*.html"))  # the saved page lives under data/raw (14-day retention)
    kinds = {a["kind"] for a in await repo.list_attachments(app_ctx.db, lid)}
    assert kinds <= {"gorsel", "metin", "ekspertiz"} and "metin" in kinds
    text = next(p for p in analiz_files if p.name == "metin.txt").read_text(encoding="utf-8")
    assert "0533 000 11 22" not in text and "0532 111 22 33" not in text


async def test_corporate_ekspertiz_pdf_is_kept_raw_and_its_text_is_derived(app_ctx: AppContext, tmp_path: Path,
                                                                           monkeypatch: pytest.MonkeyPatch) -> None:
    pdf_bytes = _text_pdf(tmp_path / "kaynak.pdf",
                          "EKSPERTIZ RAPORU\nRapor No: 99\nParca adi / Tespit\nMotor kaputu: orijinal (mikron 105)\n"
                          "Kaporta: degisen yok\nBoya kalinligi olcumu yapildi.\n").read_bytes()
    downloads: list[Path] = []

    class FakeRenew:
        async def download_document(self, client: Any, url: str, dest_dir: Path) -> Path:
            dest_dir.mkdir(parents=True, exist_ok=True)
            target = dest_dir / "renew_rapor.pdf"
            target.write_bytes(pdf_bytes)
            downloads.append(target)
            return target

    monkeypatch.setattr(pipeline_module, "build_source", lambda name, settings: FakeRenew())
    pipeline = _pipeline(app_ctx)
    raw = _renew_corolla("1.050.000 TL", listing_id="R-88",
                         extra={"ekspertiz_url": "https://renewturkiye.com/ekspertiz/r-88.pdf"})
    lid = (await pipeline.process_raw_listings([raw], user_sent=True)).listing_ids[0]
    listing = await repo.get_listing(app_ctx.db, lid)
    assert listing is not None
    material = await pipeline._material(listing)
    assert material.has_report and any("EKSPERTIZ" in t.upper() for t in material.texts)
    paths = app_ctx.config.paths
    by_kind = {a["kind"]: resolve_stored_path(a["path"], paths.data_dir)
               for a in await repo.list_attachments(app_ctx.db, lid)}
    assert by_kind["ekspertiz"].is_relative_to(paths.raw_dir)  # the original: 14-day retention
    assert by_kind["metin"].is_relative_to(paths.analiz_dir / str(lid))  # scrubbed text for later runs
    again = await pipeline._material(listing)  # no second download; the stored text is used
    assert len(downloads) == 1 and again.has_report and again.texts


async def test_attachment_paths_are_relative_and_legacy_absolute_paths_still_work(app_ctx: AppContext) -> None:
    pipeline = _pipeline(app_ctx)
    lid = (await pipeline.process_input(_cli(COROLLA), deep=False)).listing_ids[0]
    data_dir = app_ctx.config.paths.data_dir
    stored = [a["path"] for a in await repo.list_attachments(app_ctx.db, lid)]
    assert stored and all(not Path(p).is_absolute() and "\\" not in p for p in stored)
    legacy = pipeline.listing_dir(lid) / "eski" / "foto.png"
    legacy.parent.mkdir(parents=True, exist_ok=True)
    Image.new("RGB", (32, 32), "red").save(legacy)
    await repo.add_attachment(app_ctx.db, lid, kind="gorsel", path=str(legacy), sha256="legacy-absolute")
    listing = await repo.get_listing(app_ctx.db, lid)
    assert listing is not None
    material = await pipeline._material(listing)
    assert legacy in material.files and material.texts
    assert stored_path(legacy, data_dir) == f"analiz/{lid}/eski/foto.png"
    assert resolve_stored_path(f"analiz/{lid}/eski/foto.png", data_dir) == data_dir / "analiz" / str(lid) / "eski" / "foto.png"


# --------------------------------------------------------------------------- robustness 14: user-facing errors


def test_describe_error_is_turkish_per_class() -> None:
    assert "erişilemedi" in describe_error(PermissionError(32, "in use", "C:\\gizli\\yol.png"))
    assert describe_error(FileExistsError(183, "exists")).startswith("dosya taşınamadı")
    assert describe_error(claude_cli.ClaudeTimeoutError()) == claude_cli.ClaudeTimeoutError.default_message
    assert describe_error(RuntimeError("boom")) == "beklenmeyen bir hata oluştu"
    text = user_error("İlan işlenemedi", PermissionError(32, "in use", "C:\\gizli\\yol.png"))
    assert text.startswith("İlan işlenemedi: ") and "gizli" not in text and "WinError" not in text


async def test_errors_shown_to_users_never_carry_the_exception_text(app_ctx: AppContext,
                                                                    monkeypatch: pytest.MonkeyPatch) -> None:
    pipeline = _pipeline(app_ctx)

    async def broken(*args: Any, **kwargs: Any) -> Any:
        raise PermissionError(32, "The process cannot access the file", "C:\\Users\\x\\gizli.png")

    monkeypatch.setattr(pipeline, "_ingest", broken)
    result = await pipeline.process_input(_cli(COROLLA), deep=False)
    assert result.errors == ["İlan işlenemedi: dosyaya erişilemedi (başka bir program kullanıyor olabilir) "
                             "(ayrıntılar günlük dosyasında)."]


# --------------------------------------------------------------------------- deep report rendering


def test_deep_report_uses_turkish_titles_and_money_format() -> None:
    html = deep_report_html(report_from_analyze(sample_analyze_output(), budget=1_150_000))
    for expected in ("Açılış", "1.100.000 TL", "1.150.000 TL", "Satıcı “Son fiyat” derse", "Fiyat gözlemleri",
                     "Balata: 3.000 TL – 5.000 TL", "Yapay zekâ kararı", "📞 ARA", "Satış kolaylığı"):
        assert expected in html, expected
    for raw in ("1100000", "Acilis", "Satici derse", "Tutar alt tl", "Fiyat gozlemleri", "Ai karar"):
        assert raw not in html, raw
    assert "<a " not in html  # sources are shown as text, never as links


def test_rapor_html_renders_the_deep_report_once(settings: Any) -> None:
    listing = Listing(id=3, source=ListingSource.SAHIBINDEN, source_listing_id="1287654321",
                      visibility=Visibility.USER_SUBMITTED, make="Toyota", model="Corolla", model_year=2020,
                      km=148_000, city="Konya", price=PriceInfo(raw="1.199.000 TL", status="nakit", amount=1_199_000,
                                                                cash=1_199_000))
    report = report_from_analyze(sample_analyze_output(), budget=1_150_000)
    evaluation = Evaluation(listing_id=3, stage=Stage.DEEP, category=Category.ARA, rule_row=7, report=report,
                            ai_category=Category.ARA)
    html = report_html(listing, evaluation, settings=settings, panel_url="http://127.0.0.1:8765/ilan/3")
    assert html.count("<h2>Pazarlık</h2>") == 1 and html.count("<h2>Özet</h2>") == 1
    assert "1.100.000 TL" in html and "Acilis" not in html and "<script" not in html
    assert html.index("<h2>Özet</h2>") < html.index("<h2>Pazarlık</h2>")
