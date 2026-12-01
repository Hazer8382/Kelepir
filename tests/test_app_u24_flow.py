"""U24 'AI karar verir' end to end (decisions.md, 2026-11-30 evening) with a FAKE claude binary (never
the real one): the provisional verdict is 📞 ARA '🤖 AI değerlendiriyor'; the AI's ALINIR becomes the
category with its short reason, details (why / ekspertiz checks / açılış · hedef · son sınır / questions)
and one loud Telegram card; an AI ALINMAZ shows only its one or two sentences; when the AI cannot run, a
rule-clear ✅ is shown and sent (outage fallback) and everything else waits as 📞, never ❌ for price."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from helpers_ai import fake_binary, sample_analyze_output, write_json
from helpers_valuation import write_inline_xlsx

from kelepir.app.main import build_context, close_context, run_jobs_now
from kelepir.app.pipeline import Pipeline
from kelepir.config.settings import Secrets
from kelepir.core.context import AppContext
from kelepir.core.enums import Category, Channel, Delivery, JobState, Stage
from kelepir.core.models import RawInput
from kelepir.db import repo
from kelepir.notify import actions, templates
from kelepir.notify import verdicts as vv
from kelepir.rules import verdict as rv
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
Plaka / Uyruk\tTürkiye (TR) Plakalı
Kimden\tSahibinden
Açıklama
Kaput orijinal, tavan orijinal. Sol ön ve sol arka kapı boyalı (2 parça boyalı), değişen yoktur.
Tramer kaydı 14.500 TL (2023). LPG yoktur.
"""
SHORT = "Temiz ve fiyatı piyasanın altında; ekspertizle alınır."


class ForbiddenHttp:
    def __getattr__(self, name: str) -> Any:
        raise AssertionError(f"unexpected HTTP use: http.{name}")

    async def aclose(self) -> None:
        return None


async def _context(tmp_path: Path, binary: Any) -> AppContext:
    ctx = await build_context(claude_binary=binary)
    await ctx.http.aclose()
    ctx.http = ForbiddenHttp()
    await tsb.import_xlsx(ctx.db, write_inline_xlsx(tmp_path / "202611R3.xlsx"))
    settings = ctx.config.settings
    actions.replace_config(ctx, secrets=Secrets.model_validate({"telegram": {"token": "1:A", "chat_id": 5}}),
                           settings=settings.model_copy(update={"telegram": settings.telegram.model_copy(
                               update={"enabled": True})}))
    return ctx


def _analyze(verdict: str) -> dict[str, Any]:
    out = sample_analyze_output()
    out["olgular"] = [o for o in out["olgular"] if o.get("alan") != "scam_signal"]
    out["karar"] = verdict
    out["kisa_gerekce"] = SHORT if verdict != "ALINMAZ" else "Bu fiyata alınmaz. Yakın masraflar fiyatı aşıyor."
    out["guclu"] = verdict == "ALINIR"
    out["detay"] = {"neden_deger": ["kaput ve tavan orijinal", "2 kapı boyalı, değişen yok"],
                    "ekspertizde_bak": ["podye ve direkler", "hibrit batarya sağlığı"],
                    "acilis_tl": 1_120_000, "hedef_tl": 1_150_000, "son_sinir_tl": 1_180_000,
                    "saticiya_sorular": ["Ekspertiz raporu var mı?", "Tramer kaydının ayrıntısı nedir?"]}
    if verdict not in ("ALINIR", "ARA"):
        out["detay"] = {"neden_deger": [], "ekspertizde_bak": [], "acilis_tl": None, "hedef_tl": None,
                        "son_sinir_tl": None, "saticiya_sorular": []}
    return out


async def _cards(ctx: AppContext, listing_id: int) -> list[dict[str, Any]]:
    import json

    rows = await ctx.db.fetchall("SELECT payload_json FROM outbox WHERE kind = 'verdict' AND listing_id = ? "
                                 "ORDER BY id", (listing_id,))
    return [json.loads(r["payload_json"]) for r in rows]


def _pipeline(ctx: AppContext) -> Pipeline:
    assert isinstance(ctx.pipeline, Pipeline)
    return ctx.pipeline


async def test_the_ai_alinir_is_the_category_with_details_and_one_loud_card(tmp_env: dict[str, str],
                                                                           tmp_path: Path) -> None:
    binary = fake_binary("success", output=write_json(tmp_path / "analyze.json", _analyze("ALINIR")))
    ctx = await _context(tmp_path, binary)
    try:
        pipeline = _pipeline(ctx)
        result = await pipeline.process_input(RawInput(text=COROLLA, channel=Channel.CLI))
        lid = result.listing_ids[0]
        quick = await repo.latest_evaluation(ctx.db, lid)
        assert quick is not None and quick.category is Category.ARA and rv.is_ai_pending(quick)  # provisional
        assert result.job_ids, result.messages
        jobs = await run_jobs_now(ctx, result.job_ids)
        assert all(j is not None and j.state is JobState.DONE for j in jobs), [j.error for j in jobs if j]
        deep = await repo.latest_evaluation(ctx.db, lid)
        assert deep is not None and deep.stage is Stage.DEEP
        assert deep.category is Category.ALINIR and deep.ai_category is Category.ALINIR
        assert deep.scores.extra["authority"] == "yz" and rv.ai_short_reason(deep) == SHORT
        details = rv.ai_details(deep)
        assert details is not None and details["opening"] == 1_120_000 and details["ceiling"] == 1_180_000
        assert deep.scores.extra["offer"]["opening"] == 1_120_000  # the AI's açılış is the offer shown
        cards = await _cards(ctx, lid)
        decided = [c for c in cards if c["category"] == "ALINIR"]
        assert len(decided) == 1 and decided[0]["delivery"] == Delivery.LOUD.value
        assert f"🤖 {SHORT}" in decided[0]["card"] and "1.120.000 TL" in decided[0]["card"]
        listing = await repo.get_listing(ctx.db, lid)
        assert listing is not None
        detail = "\n".join(templates.detail_texts(listing, deep, settings=ctx.config.settings))
        for text in ("Yapay zekâ", "✅ ALINIR", "Neden değer", "kaput ve tavan orijinal", "Ekspertizde bak",
                     "podye ve direkler", "Ekspertiz raporu var mı?"):
            assert text in detail, text
    finally:
        await close_context(ctx)


async def test_an_ai_alinmaz_shows_only_its_short_reason(tmp_env: dict[str, str], tmp_path: Path) -> None:
    binary = fake_binary("success", output=write_json(tmp_path / "analyze.json", _analyze("ALINMAZ")))
    ctx = await _context(tmp_path, binary)
    try:
        pipeline = _pipeline(ctx)
        result = await pipeline.process_input(RawInput(text=COROLLA, channel=Channel.CLI))
        lid = result.listing_ids[0]
        await run_jobs_now(ctx, result.job_ids)
        deep = await repo.latest_evaluation(ctx.db, lid)
        assert deep is not None and deep.category is Category.ALINMAZ and not vv.is_hidden(deep)
        assert [r.message for r in deep.reasons] == ["Bu fiyata alınmaz. Yakın masraflar fiyatı aşıyor."]
        assert not deep.questions and rv.ai_details(deep) is None
        listing = await repo.get_listing(ctx.db, lid)
        assert listing is not None
        detail = "\n".join(templates.detail_texts(listing, deep, settings=ctx.config.settings))
        assert "Yakın masraflar fiyatı aşıyor" in detail
        assert "Neden değer" not in detail and "Ekspertizde bak" not in detail
        # never a loud card for an ❌ (U13): the user's own listing gets at most a silent one
        assert all(c["delivery"] != Delivery.LOUD.value for c in await _cards(ctx, lid) if c["category"] == "ALINMAZ")
    finally:
        await close_context(ctx)


async def test_when_the_ai_cannot_run_nothing_is_rejected_for_its_price(tmp_env: dict[str, str],
                                                                        tmp_path: Path) -> None:
    """Outage fallback (U24 point 6) in the pipeline: an auth error pauses every lane; the car the
    rules do not call ✅ (here decision row 9, price confidence low) waits as 📞 '🤖 AI şu an
    yapılamıyor' - never ❌ for its price, no card; the batch fallback only re-decides rule-clear rows."""
    ctx = await _context(tmp_path, fake_binary("auth"))
    try:
        pipeline = _pipeline(ctx)
        result = await pipeline.process_input(RawInput(text=COROLLA, channel=Channel.CLI))
        lid = result.listing_ids[0]
        quick = await repo.latest_evaluation(ctx.db, lid)
        assert quick is not None and rv.is_ai_pending(quick) and quick.rule_row != 6
        cards_before = len(await _cards(ctx, lid))
        jobs = await run_jobs_now(ctx, result.job_ids)
        # an auth error pauses every lane; the job waits for the login to come back
        assert jobs and jobs[0] is not None and jobs[0].state is JobState.PENDING
        assert await pipeline.ai_outage(lid)
        assert lid not in await pipeline.ai_outage_fallback()  # only rule-clear (row 6) rows are re-decided
        fallback = await pipeline.ai_fallback(lid)
        assert fallback is not None and fallback.category is Category.ARA and not vv.is_hidden(fallback)
        assert rv.is_ai_pending(fallback) and not rv.is_ai_outage(fallback)  # still waits for the AI ...
        assert fallback.reasons[0].message.startswith("🤖 AI şu an yapılamıyor")  # ... and says why
        assert len(await _cards(ctx, lid)) == cards_before  # no card while the AI is away
    finally:
        await close_context(ctx)


def test_the_outage_card_policy() -> None:
    """A rule-clear ✅ during an AI outage gets the loud card; a 📞 waiting for the AI gets none."""
    from kelepir.config.loader import load_settings
    from kelepir.core.models import Evaluation, Scores
    from kelepir.notify.outbox import automatic_card

    settings = load_settings()
    clear = Evaluation(category=Category.ALINIR, rule_row=6, scores=Scores(r=-0.12, extra={
        "authority": "kural", "ai_outage": True, "ai_pending": False, "rule_category": "ALINIR"}))
    assert automatic_card(clear, settings) is Delivery.LOUD
    waiting = Evaluation(category=Category.ARA, rule_row=9, scores=Scores(r=-0.07, extra={
        "authority": "yz", "ai_outage": True, "ai_pending": True, "rule_category": "ARA"}))
    assert automatic_card(waiting, settings) is None
