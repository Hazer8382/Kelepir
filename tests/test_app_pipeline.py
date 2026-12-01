"""INTEGRATION: the pipeline end to end with the real config files (no network, fake claude)."""

from __future__ import annotations

from collections.abc import AsyncIterator
from email import policy
from email.parser import BytesParser
from pathlib import Path
from typing import Any

import pytest
from helpers_ai import fake_binary, sample_analyze_output, sample_extract_output, write_json
from helpers_valuation import write_inline_xlsx
from PIL import Image

from kelepir.app.main import build_context, close_context, run_jobs_now
from kelepir.app.pipeline import AI_EVIDENCE_PREFIX, Pipeline, note_source
from kelepir.app.runtime import resolve_stored_path
from kelepir.config.settings import Secrets
from kelepir.core.context import AppContext
from kelepir.core.enums import (
    Category,
    Channel,
    FactSource,
    FilterStep,
    JobKind,
    JobLane,
    JobState,
    ListingSource,
    Stage,
    Visibility,
)
from kelepir.core.models import RawInput, RawListing
from kelepir.db import repo
from kelepir.notify import actions, unevaluated
from kelepir.valuation import tsb

FIXTURES =Path(__file__).resolve().parent / "fixtures"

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
Plaka / Uyruk\tTürkiye (TR) Plakalı
Kimden\tSahibinden
Açıklama
Kaput orijinal, tavan orijinal. Sol ön ve sol arka kapı boyalı (2 parça boyalı), değişen yoktur.
Tramer kaydı 14.500 TL (2023). LPG yoktur. Satıcıya ulaşmak için 0532 111 22 33.
"""

MEGANE = """GALERİDEN 2019 RENAULT MEGANE 1.3 TCE EDC TOUCH
1.085.000 TL
Ankara / Çankaya
İlan No\t1288811122
Marka\tRenault
Seri\tMegane
Model\t1.3 TCe Touch
Yıl\t2019
Yakıt Tipi\tBenzin
Vites\tOtomatik
KM\t96.000
Kasa Tipi\tSedan
Ağır Hasar Kayıtlı\tHayır
Kimden\tGaleriden
Açıklama
Kaput boyalı, sağ ön çamurluk boyalı, başka işlem yoktur. Tramer 9.800 TL. LPG yoktur.
"""

PEUGEOT = """SAHİBİNDEN 2017 PEUGEOT 308 1.6 THP ALLURE OTOMATİK
1.020.000 TL
İzmir / Bornova
İlan No\t1289900011
Marka\tPeugeot
Seri\t308
Model\t1.6 THP Allure
Yıl\t2017
Yakıt Tipi\tBenzin
Vites\tOtomatik
KM\t112.000
Ağır Hasar Kayıtlı\tHayır
Kimden\tSahibinden
Açıklama
Hatasız boyasız, tramer yok.
"""


class ForbiddenHttp:
    """ctx.http stand-in: any use is a test failure (marketplace links must never be fetched)."""

    def __getattr__(self, name: str) -> Any:
        raise AssertionError(f"unexpected HTTP use: http.{name}")

    async def aclose(self) -> None:
        return None


async def _context(tmp_path: Path, binary: Any = None, *, tsb_rows: bool = True) -> AppContext:
    ctx = await build_context(claude_binary=binary)
    await ctx.http.aclose()
    ctx.http = ForbiddenHttp()
    if tsb_rows:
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


async def _jobs(ctx: AppContext) -> list[dict[str, Any]]:
    return await ctx.db.fetchall("SELECT * FROM job ORDER BY id")


# --------------------------------------------------------------------------- quick verdicts (F1-F5)


async def test_text_listing_gets_quick_verdict_valuation_and_deep_job(app_ctx: AppContext) -> None:
    result = await _pipeline(app_ctx).process_input(_cli(COROLLA))
    assert not result.errors and len(result.listing_ids) == 1
    lid = result.listing_ids[0]
    listing = await repo.get_listing(app_ctx.db, lid)
    assert listing is not None
    assert (listing.source, listing.source_listing_id) == (ListingSource.SAHIBINDEN, "1287654321")
    assert listing.family_key and listing.tsb_key == "144-1282"  # COROLLA 1.8 HYBRID DREAM E-CVT
    assert listing.extra["user_sent"] and listing.extra["detail_known"]
    evaluation = await repo.latest_evaluation(app_ctx.db, lid)
    assert evaluation is not None and evaluation.stage is Stage.QUICK and evaluation.category is not None
    assert evaluation.fair_value is not None and evaluation.fair_value.k == 1_499_955
    assert evaluation.negotiation is not None and evaluation.scores.distance_km == 0.0
    assert evaluation.scores.extra["tsb"]["key"] == "144-1282"
    # F6 is always queued for user-sent listings (lane U)
    jobs = await _jobs(app_ctx)
    assert [(j["kind"], j["lane"], j["state"]) for j in jobs] == [("analyze", "U", "pending")]
    assert result.job_ids == [jobs[0]["id"]] and any("Derin analiz" in m for m in result.messages)
    # the material (text bundle) lives in the listing folder, PII scrubbed; stored relative (portable)
    attachments = await repo.list_attachments(app_ctx.db, lid)
    text_att = next(a for a in attachments if a["kind"] == "metin")
    assert not Path(text_att["path"]).is_absolute() and "\\" not in text_att["path"]
    path = resolve_stored_path(text_att["path"], app_ctx.config.paths.data_dir)
    assert path.is_relative_to(app_ctx.config.paths.analiz_dir / str(lid))
    content = path.read_text(encoding="utf-8")
    assert "Corolla" in content and "0532 111 22 33" not in content


async def test_painted_hood_is_hidden_and_never_reaches_the_ai(app_ctx: AppContext) -> None:
    """U24 (decisions.md, 2026-11-30 evening): hidden cars never reach the AI, not even the user's own
    (was: 'user-sent listings always get F6')."""
    result = await _pipeline(app_ctx).process_input(_cli(MEGANE))
    evaluation = result.evaluations[0]
    assert evaluation.category is Category.ALINMAZ and evaluation.rule_row == 1
    assert evaluation.scores.extra["hard_rule_reject"] is True
    assert any("kaput boyalı" in r.message for r in evaluation.reasons)
    assert result.job_ids == [] and await _jobs(app_ctx) == []


async def test_hard_rule_reject_from_an_automatic_source_skips_f6(app_ctx: AppContext) -> None:
    pipeline = _pipeline(app_ctx)
    raw = RawInput(text=MEGANE, channel=Channel.CLI)
    prepared_listing = (await pipeline.process_input(raw, deep=False)).listing_ids[0]
    listing = await repo.get_listing(app_ctx.db, prepared_listing)
    assert listing is not None
    corporate = RawListing(
        source=ListingSource.RENEW, source_listing_id="R-77", visibility=Visibility.FULL_INVENTORY,
        channel=Channel.CORPORATE, title=MEGANE.splitlines()[0], description="Kaput boyalı.",
        price_text="1.085.000 TL", fields={"make": "Renault", "model": "Megane", "version": "1.3 TCe Touch",
                                          "year": "2019", "km": "96000", "gearbox": "Otomatik", "fuel": "Benzin",
                                          "body": "Sedan", "city": "Ankara", "heavy_damage": "Hayır"},
    )
    result = await pipeline.process_raw_listings([corporate])
    evaluation = result.evaluations[0]
    assert evaluation.category is Category.ALINMAZ and evaluation.scores.extra["hard_rule_reject"]
    assert result.job_ids == [] and await _jobs(app_ctx) == []


async def test_x_engine_is_filtered_at_f1_and_never_analysed(app_ctx: AppContext) -> None:
    result = await _pipeline(app_ctx).process_input(_cli(PEUGEOT))
    evaluation = result.evaluations[0]
    assert evaluation.category is None and evaluation.filter_result.failed_step is FilterStep.F1
    assert result.job_ids == [] and await _jobs(app_ctx) == []
    rejected = await repo.list_evaluations(app_ctx.db, filtered_only=True)
    assert [e.listing_id for e in rejected] == result.listing_ids  # 'Elenenler' page data
    # hidden (U15) with its first filter reason, like a rules.decision.evaluate reject
    stored = await repo.latest_evaluation(app_ctx.db, result.listing_ids[0])
    assert stored is not None and stored.scores.extra["hidden"] is True
    assert stored.scores.extra["hidden_reason"] == evaluation.filter_result.reasons[0].message


async def test_deep_false_skips_f6(app_ctx: AppContext) -> None:
    result = await _pipeline(app_ctx).process_input(_cli(COROLLA), deep=False)
    assert result.job_ids == [] and await _jobs(app_ctx) == []


async def test_same_text_twice_is_one_listing_and_one_job(app_ctx: AppContext) -> None:
    pipeline = _pipeline(app_ctx)
    first = await pipeline.process_input(_cli(COROLLA))
    second = await pipeline.process_input(_cli(COROLLA))
    assert first.listing_ids == second.listing_ids
    # the pending job is reported again (so 'analiz --derin' can run or wait for it), not duplicated
    assert len(await _jobs(app_ctx)) == 1 and second.job_ids == first.job_ids
    assert any("zaten kuyrukta" in m for m in second.messages)


async def test_marketplace_link_only_gives_a_checklist_without_network(app_ctx: AppContext) -> None:
    link = "https://www.sahibinden.com/ilan/vasita-otomobil-toyota-corolla-1287654321/detay"
    result = await _pipeline(app_ctx).process_input(RawInput(links=[link], channel=Channel.PANEL))
    assert result.listing_ids == [] and not result.errors
    assert any("1287654321" in m for m in result.messages)
    assert any("ekran görüntüsü" in m.lower() or "şema" in m.lower() for m in result.messages)


async def test_no_listing_material_says_what_to_send(app_ctx: AppContext) -> None:
    result = await _pipeline(app_ctx).process_input(RawInput(text="merhaba", channel=Channel.TELEGRAM))
    assert result.listing_ids == [] and not result.errors
    assert any("İlan bilgisi bulunamadı" in m for m in result.messages)
    assert await app_ctx.db.fetchval("SELECT COUNT(*) FROM listing") == 0  # no junk listing


# --------------------------------------------------------------------------- automatic inputs


async def test_corporate_baseline_gets_a_quiet_stock_verdict_without_alert(app_ctx: AppContext) -> None:
    # user request 2026-11-30: the current stock of a corporate source is evaluated and shown in the
    # panel ('Mevcut stok'), but never sent to Telegram; U24: its AI decision is queued quietly in lane A
    # after the new listings of its group (no job message per row)
    settings = app_ctx.config.settings
    actions.replace_config(app_ctx, secrets=Secrets.model_validate({"telegram": {"token": "123:ABC", "chat_id": 7}}),
                           settings=settings.model_copy(update={"telegram": settings.telegram.model_copy(
                               update={"enabled": True})}))
    baseline = RawListing(
        source=ListingSource.RENEW, source_listing_id="B-1", visibility=Visibility.FULL_INVENTORY,
        channel=Channel.CORPORATE, title="Toyota Corolla 1.8 Hybrid Dream", price_text="1.150.000 TL",
        fields={"make": "Toyota", "model": "Corolla", "version": "1.8 Hybrid Dream", "year": "2020",
                "km": "120000", "gearbox": "Otomatik", "fuel": "Hibrit"},
        extra={"baseline": True, "source_url": "https://renewturkiye.com/ilan/b-1"},
    )
    result = await _pipeline(app_ctx).process_raw_listings([baseline])
    lid = result.listing_ids[0]
    assert await repo.get_listing(app_ctx.db, lid) is not None
    evaluation = await repo.latest_evaluation(app_ctx.db, lid)
    assert evaluation is not None and evaluation.stage is Stage.QUICK
    assert evaluation.scores.extra["current_stock"] is True and evaluation.delivery.value == "silent"
    assert result.evaluations and result.evaluations[0].id == evaluation.id
    assert evaluation.scores.extra["ai_pending"] is True and evaluation.category is Category.ARA
    jobs = await _jobs(app_ctx)
    assert result.job_ids == [] and [(j["kind"], j["lane"]) for j in jobs] == [("analyze", "A")]
    assert jobs[0]["priority"] == 20 + 4  # favourite Corolla 1.8 Hybrid, current stock after new listings
    assert await app_ctx.db.fetchval("SELECT COUNT(*) FROM outbox") == 0
    assert "mevcut stok" in result.messages[0] and "temel kayıt" in result.messages[0]


async def test_alert_mail_rows_are_row_level_without_f6(app_ctx: AppContext) -> None:
    raw = (FIXTURES / "inbox" / "sahibinden_alert.eml").read_bytes()
    msg = BytesParser(policy=policy.default).parsebytes(raw)
    result = await _pipeline(app_ctx).process_mail(msg)  # type: ignore[arg-type]
    assert result.listing_ids, result.messages
    for lid in result.listing_ids:
        listing = await repo.get_listing(app_ctx.db, lid)
        assert listing is not None and listing.visibility is Visibility.ALERT_ONLY
        assert not listing.extra.get("detail_known")
    shown = [e for e in result.evaluations if e.category is not None]
    assert all(e.scores.row_level for e in shown)
    assert await _jobs(app_ctx) == []


async def test_paused_app_stores_but_does_not_notify_or_analyse(app_ctx: AppContext) -> None:
    await actions.set_paused(app_ctx.db, True)
    row = RawListing(source=ListingSource.RENEW, source_listing_id="P-1", visibility=Visibility.FULL_INVENTORY,
                     channel=Channel.CORPORATE, title="Toyota Corolla 1.8 Hybrid Dream 2020",
                     price_text="1.050.000 TL",
                     fields={"make": "Toyota", "model": "Corolla", "version": "1.8 Hybrid Dream", "year": "2020",
                             "km": "90000", "gearbox": "Otomatik", "fuel": "Hibrit", "heavy_damage": "Hayır"})
    result = await _pipeline(app_ctx).process_raw_listings([row])
    assert result.evaluations and result.job_ids == []


# --------------------------------------------------------------------------- notes / re-evaluation


async def test_user_note_adds_facts_and_reevaluates(app_ctx: AppContext) -> None:
    pipeline = _pipeline(app_ctx)
    lid = (await pipeline.process_input(_cli(COROLLA), deep=False)).listing_ids[0]
    evaluation = await pipeline.add_user_note(lid, "satıcı dedi: kaput orijinal, tramer 2023 12 bin, LPG yok")
    assert evaluation is not None and evaluation.facts
    assert {f.source for f in evaluation.facts} == {FactSource.SELLER_PHONE}
    assert any(f.field == "note" for f in await repo.get_facts(app_ctx.db, lid))
    assert note_source("kaput orijinal") is FactSource.USER
    assert await pipeline.add_user_note(999_999, "kaput orijinal") is None


async def test_followup_material_is_attached_and_queues_a_new_deep_job(app_ctx: AppContext, tmp_path: Path) -> None:
    pipeline = _pipeline(app_ctx)
    lid = (await pipeline.process_input(_cli(COROLLA))).listing_ids[0]
    report = tmp_path / "ekspertiz_notu.txt"
    report.write_text("Ekspertiz: motor kaputu orijinal, tavan orijinal, şasi temiz.", encoding="utf-8")
    result = await pipeline.process_input(RawInput(listing_id=lid, files=[report], channel=Channel.PANEL))
    assert result.listing_ids == [lid] and len(result.job_ids) == 1
    assert len(await _jobs(app_ctx)) == 2
    texts = [a for a in await repo.list_attachments(app_ctx.db, lid) if a["kind"] == "metin"]
    assert len(texts) == 2


async def test_reevaluate_returns_a_fresh_evaluation(app_ctx: AppContext) -> None:
    pipeline = _pipeline(app_ctx)
    lid = (await pipeline.process_input(_cli(COROLLA), deep=False)).listing_ids[0]
    first = await repo.latest_evaluation(app_ctx.db, lid)
    again = await pipeline.reevaluate(lid, reason="test")
    assert first is not None and again is not None and again.id != first.id
    assert again.category == first.category
    assert await pipeline.reevaluate(424242) is None


# --------------------------------------------------------------------------- deep analysis (fake claude)


async def test_deep_job_merges_ai_facts_and_the_ai_cannot_unhide(tmp_env: dict[str, str], tmp_path: Path) -> None:
    """U24: the AI never un-hides a hard-rule car - even a 'Yeniden analiz' the user asks for."""
    analyze = sample_analyze_output()
    analyze["karar"] = "ALINIR"  # the AI says ALINIR for a painted-hood car
    binary = fake_binary("success", output=write_json(tmp_path / "analyze.json", analyze))
    ctx = await _context(tmp_path, binary)
    try:
        pipeline = _pipeline(ctx)
        result = await pipeline.process_input(_cli(MEGANE))
        lid = result.listing_ids[0]
        assert result.job_ids == []  # hidden: no automatic AI
        job_id = await pipeline.request_deep(lid)
        assert job_id is not None
        [job] = await run_jobs_now(ctx, [job_id])
        assert job is not None and job.state is JobState.DONE, job.error if job else None
        deep = await repo.latest_evaluation(ctx.db, lid, stage=Stage.DEEP)
        assert deep is not None
        assert deep.ai_category is Category.ALINIR and deep.category is Category.ALINMAZ  # stays hidden
        assert deep.scores.extra["hidden"] is True and deep.scores.extra["authority"] == "kural"
        assert deep.report is not None and deep.report["ozet"]
        ai_facts = [f for f in await repo.get_facts(ctx.db, lid) if (f.evidence or "").startswith(AI_EVIDENCE_PREFIX)]
        assert ai_facts and all(f.source is not FactSource.REPORT for f in ai_facts)  # no report was given
        assert job.result is not None and job.result["usage"]["input"] == 1200
        runs = await ctx.db.fetchall("SELECT kind, job_id FROM claude_run")
        assert [(r["kind"], r["job_id"]) for r in runs] == [("analyze", job_id)]
        # the ANALYZE research section is cached for the next listing of the same model
        assert await ctx.db.fetchval("SELECT COUNT(*) FROM model_research_cache") == 1
    finally:
        await close_context(ctx)


async def test_deep_ara_downgrades_a_rule_verdict_and_stays_in_force(tmp_env: dict[str, str], tmp_path: Path) -> None:
    analyze = sample_analyze_output()
    analyze["karar"] = "ALINMAZ"
    # no scam signal: a rule 'DOLANDIRICILIK' label is kept over an AI ALINMAZ (rules-spec minor 4)
    analyze["olgular"] = [o for o in analyze["olgular"] if o.get("alan") != "scam_signal"]
    binary = fake_binary("success", output=write_json(tmp_path / "analyze.json", analyze))
    ctx = await _context(tmp_path, binary)
    try:
        pipeline = _pipeline(ctx)
        result = await pipeline.process_input(_cli(COROLLA))
        lid = result.listing_ids[0]
        await run_jobs_now(ctx, result.job_ids)
        deep = await repo.latest_evaluation(ctx.db, lid, stage=Stage.DEEP)
        assert deep is not None and deep.category is Category.ALINMAZ
        later = await pipeline.reevaluate(lid)
        assert later is not None and later.stage is Stage.QUICK and later.category is Category.ALINMAZ
        assert later.ai_category is Category.ALINMAZ
    finally:
        await close_context(ctx)


async def test_deep_result_that_filters_a_shown_listing_is_reported(tmp_env: dict[str, str], tmp_path: Path) -> None:
    analyze = sample_analyze_output()
    analyze["olgular"].append({
        "alan": "lpg", "parca": None, "durum": None, "mikron": None, "evet_hayir": None, "lpg": "present",
        "km_geri": None, "tramer_tl": None, "tramer_yil": None, "sadece_sokulur_takilir": None, "sayi": None,
        "metin": None, "kaynak": "ilan", "kanit": "açıklama: LPG'li, ruhsata işli", "guven": 0.95,
    })
    binary = fake_binary("success", output=write_json(tmp_path / "analyze.json", analyze))
    ctx = await _context(tmp_path, binary)
    try:
        settings = ctx.config.settings
        actions.replace_config(ctx, secrets=Secrets.model_validate({"telegram": {"token": "1:A", "chat_id": 5}}),
                               settings=settings.model_copy(update={"telegram": settings.telegram.model_copy(
                                   update={"enabled": True})}))
        result = await _pipeline(ctx).process_input(_cli(COROLLA))
        await run_jobs_now(ctx, result.job_ids)
        deep = await repo.latest_evaluation(ctx.db, result.listing_ids[0], stage=Stage.DEEP)
        assert deep is not None and deep.category is None and deep.filter_result.failed_step is FilterStep.F4
        keys = [r["dedupe_key"] for r in await ctx.db.fetchall("SELECT dedupe_key FROM outbox")]
        assert any(k.startswith("deep_filtered:") for k in keys)
    finally:
        await close_context(ctx)


async def test_screenshots_go_through_extract(tmp_env: dict[str, str], tmp_path: Path) -> None:
    binary = fake_binary("success", output=write_json(tmp_path / "extract.json", sample_extract_output()))
    ctx = await _context(tmp_path, binary)
    try:
        shot = tmp_path / "ilan.png"
        Image.new("RGB", (800, 600), "white").save(shot)
        result = await _pipeline(ctx).process_input(RawInput(files=[shot], channel=Channel.PANEL))
        assert not result.errors, result.errors
        lid = result.listing_ids[0]
        listing = await repo.get_listing(ctx.db, lid)
        assert listing is not None and listing.source_listing_id == "1312345678"
        assert listing.make == "Toyota" and listing.model == "Corolla"
        images = [a for a in await repo.list_attachments(ctx.db, lid) if a["kind"] == "gorsel"]
        image_path = resolve_stored_path(images[0]["path"], ctx.config.paths.data_dir) if images else None
        assert image_path is not None and image_path.is_relative_to(ctx.config.paths.analiz_dir / str(lid))
        runs = await ctx.db.fetchall("SELECT kind, lane FROM claude_run")
        assert [(r["kind"], r["lane"]) for r in runs] == [("extract", "U")]
        assert len(result.job_ids) == 1
    finally:
        await close_context(ctx)


async def test_result_list_screenshot_gives_row_level_triage(tmp_env: dict[str, str], tmp_path: Path) -> None:
    extract = sample_extract_output()
    extract["gorseller"] = [{"dosya": "liste.png", "sinif": "sonuc_listesi", "guven": 0.95}]
    extract["sonuc_satirlari"] = [
        {"ilan_no": "1300000001", "baslik": "Toyota Corolla 1.8 Hybrid Dream", "seri_model": "Corolla 1.8 Hybrid",
         "yil": "2020", "km": "95.000", "renk": "Beyaz", "fiyat_metni": "1.050.000 TL", "sehir": "Konya",
         "ilce": "Selçuklu", "tarih": "28 Kasım", "guven": 0.9},
        {"ilan_no": "1300000002", "baslik": "Toyota Corolla 1.8 Hybrid Flame", "seri_model": "Corolla 1.8 Hybrid",
         "yil": "2021", "km": "60.000", "renk": "Gri", "fiyat_metni": "1.390.000 TL", "sehir": "Ankara",
         "ilce": "Çankaya", "tarih": "27 Kasım", "guven": 0.9},
    ]
    binary = fake_binary("success", output=write_json(tmp_path / "extract.json", extract))
    ctx = await _context(tmp_path, binary)
    try:
        shot = tmp_path / "liste.png"
        Image.new("RGB", (800, 600), "white").save(shot)
        result = await _pipeline(ctx).process_input(RawInput(files=[shot], channel=Channel.TELEGRAM))
        assert len(result.listing_ids) == 2 and result.job_ids == []
        assert any(m.startswith("Bu ekrandaki 2 ilandan") for m in result.messages)
        for lid in result.listing_ids:
            listing = await repo.get_listing(ctx.db, lid)
            assert listing is not None and listing.visibility is Visibility.ALERT_ONLY
    finally:
        await close_context(ctx)


async def test_extract_failure_is_reported_in_turkish(tmp_env: dict[str, str], tmp_path: Path) -> None:
    ctx = await _context(tmp_path, fake_binary("usage_limit"))
    try:
        shot = tmp_path / "ilan.png"
        Image.new("RGB", (800, 600), "white").save(shot)
        link = "https://www.sahibinden.com/ilan/vasita-otomobil-toyota-corolla-1-8-hybrid-1310355999/detay"
        result = await _pipeline(ctx).process_input(RawInput(files=[shot], links=[link], channel=Channel.PANEL))
        assert result.listing_ids == [] and result.errors and "Görseller okunamadı" in result.errors[0]
        # U21 'Değerlendirilemeyenler': the input is kept with its link and its picture
        [item] = await unevaluated.list_unevaluated(ctx.db)
        assert item.channel == "panel" and "Görseller okunamadı" in item.reason and item.link == link
        assert len(item.files) == 1 and resolve_stored_path(item.files[0], ctx.config.paths.data_dir).is_file()
        # the same listing sent again and evaluated: no longer 'Değerlendirilemeyenler'
        await _pipeline(ctx).process_input(RawInput(text=COROLLA, links=[link], channel=Channel.PANEL), deep=False)
        assert await unevaluated.list_unevaluated(ctx.db) == []
    finally:
        await close_context(ctx)


# --------------------------------------------------------------------------- notifications / reports


async def test_verdicts_go_to_the_outbox_only_when_telegram_is_configured(app_ctx: AppContext) -> None:
    pipeline = _pipeline(app_ctx)
    await pipeline.process_input(_cli(COROLLA), deep=False)
    assert await app_ctx.db.fetchval("SELECT COUNT(*) FROM outbox") == 0
    secrets = Secrets.model_validate({"telegram": {"token": "123:ABC", "chat_id": 4242}})
    settings = app_ctx.config.settings
    actions.replace_config(app_ctx, secrets=secrets,
                           settings=settings.model_copy(update={"telegram": settings.telegram.model_copy(
                               update={"enabled": True})}))
    await pipeline.process_input(_cli(MEGANE), deep=False)
    await pipeline.process_input(_cli(PEUGEOT), deep=False)  # filtered: not shown, not sent
    rows = await app_ctx.db.fetchall("SELECT kind, chat_id, payload_json FROM outbox")
    assert len(rows) == 1 and rows[0]["kind"] == "verdict" and rows[0]["chat_id"] == "4242"
    assert "kaput boyalı" in rows[0]["payload_json"]


async def test_watch_folder_report_names_the_folder_and_writes_html(app_ctx: AppContext) -> None:
    pipeline = _pipeline(app_ctx)
    raw = RawInput(text=COROLLA, channel=Channel.WATCH_FOLDER)
    result = await pipeline.process_input(raw, deep=False)
    info = await pipeline.watch_report(raw, result)
    assert info is not None and info.listing_id == "1287654321"
    assert info.label is not None and "Corolla" in info.label
    assert info.report_html is not None and info.report_html.startswith("<!doctype html>")
    assert "Corolla" in info.report_html and "<script" not in info.report_html
    assert any("Corolla" in m for m in result.messages)  # sonuc.txt gets the verdict line


async def test_watched_folder_end_to_end(app_ctx: AppContext, tmp_path: Path) -> None:
    from kelepir.ingest.watch_folder import FolderWatcher

    watch, processed = tmp_path / "gelen", tmp_path / "islenen"
    (watch / "ilan1").mkdir(parents=True)
    (watch / "ilan1" / "ilan.txt").write_text(COROLLA, encoding="utf-8")
    clock = [1_900_000_000.0]
    pipeline = _pipeline(app_ctx)
    watcher = FolderWatcher(watch, processed, pipeline.process_input, settle_s=0,
                            report_provider=pipeline.watch_report, clock=lambda: clock[0])
    assert watcher.scan_once() == []  # first sighting: not stable yet
    clock[0] += 30
    [raw] = watcher.scan_once()
    assert raw.channel is Channel.WATCH_FOLDER
    dest = await watcher.process(raw)
    assert dest is not None and dest.name.endswith("_1287654321") and "corolla" in dest.name
    assert (dest / "ilan.txt").is_file() and (dest / "rapor.html").is_file() and (dest / "sonuc.txt").is_file()
    assert "Corolla" in (dest / "rapor.html").read_text(encoding="utf-8")
    assert not (watch / "ilan1").exists()
    assert await app_ctx.db.fetchval("SELECT COUNT(*) FROM job WHERE lane = 'U'") == 1  # user material -> F6


async def test_request_deep_requeues_a_finished_job(app_ctx: AppContext) -> None:
    pipeline = _pipeline(app_ctx)
    result = await pipeline.process_input(_cli(COROLLA))
    lid, job_id = result.listing_ids[0], result.job_ids[0]
    await repo.finish_job(app_ctx.db, job_id, state=JobState.DONE, result={})
    again = await pipeline.request_deep(lid, lane=JobLane.U)
    assert again == job_id
    job = await repo.get_job(app_ctx.db, job_id)
    assert job is not None and job.state is JobState.PENDING and job.kind is JobKind.ANALYZE
    assert await pipeline.request_deep(31337) is None
