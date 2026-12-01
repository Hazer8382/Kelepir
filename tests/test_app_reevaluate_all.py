"""'stok-degerlendir --hepsi' (decisions.md U15-U21 deploy, 2026-11-30): every stored listing is
re-evaluated with the current rules, silently (no Telegram card, no automatic AI, no photo download),
idempotently (an unchanged verdict gets no new evaluation row) and with progress; the Gözcü sites the
user removed are left out; one broken listing does not stop the run."""

from __future__ import annotations

from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import pytest
from helpers_valuation import write_inline_xlsx

from kelepir.app.main import build_context, close_context
from kelepir.app.pipeline import (
    CARD_KEY,
    CARD_SKIP_KEY,
    SILENT_REEVALUATION_TR,
    Pipeline,
    ReevalSummary,
    evaluation_fingerprint,
    is_current_stock,
)
from kelepir.config.settings import Secrets
from kelepir.core.context import AppContext
from kelepir.core.enums import Category, Channel, Delivery, ListingSource, Stage, Visibility
from kelepir.core.models import Evaluation, Listing, RawListing, Scores
from kelepir.core.timeutil import now
from kelepir.db import repo
from kelepir.notify import actions
from kelepir.valuation import tsb


class ForbiddenHttp:
    """ctx.http stand-in: any use is a test failure (no photo download, nothing fetched)."""

    def __getattr__(self, name: str) -> Any:
        raise AssertionError(f"unexpected HTTP use: http.{name}")

    async def aclose(self) -> None:
        return None


@pytest.fixture
async def rctx(tmp_env: dict[str, str], tmp_path: Path) -> AsyncIterator[AppContext]:
    ctx = await build_context()
    await ctx.http.aclose()
    ctx.http = ForbiddenHttp()
    await tsb.import_xlsx(ctx.db, write_inline_xlsx(tmp_path / "202611R3.xlsx"))
    settings = ctx.config.settings
    # Telegram configured: a normal evaluation of these listings could send cards
    actions.replace_config(ctx, secrets=Secrets.model_validate({"telegram": {"token": "1:A", "chat_id": 5}}),
                           settings=settings.model_copy(update={"telegram": settings.telegram.model_copy(
                               update={"enabled": True})}))
    try:
        yield ctx
    finally:
        await close_context(ctx)


def _pipeline(ctx: AppContext) -> Pipeline:
    assert isinstance(ctx.pipeline, Pipeline)
    return ctx.pipeline


def _corolla(ident: str, *, source: ListingSource = ListingSource.RENEW, baseline: bool = False) -> RawListing:
    return RawListing(
        source=source, source_listing_id=ident, visibility=Visibility.FULL_INVENTORY, channel=Channel.CORPORATE,
        title="Toyota Corolla 1.8 Hybrid Dream 2020", price_text="1.050.000 TL",
        description="Kaput orijinal, tavan orijinal. Ağır hasar kaydı yoktur.",
        fields={"make": "Toyota", "model": "Corolla", "version": "1.8 Hybrid Dream", "year": "2020", "km": "90000",
                "gearbox": "Otomatik", "fuel": "Hibrit", "heavy_damage": "Hayır", "city": "Konya", "body": "Sedan"},
        extra={"source_url": f"https://renewturkiye.com/ilan/{ident.lower()}", "baseline": baseline,
               "photos": ["https://cdn.zugo.live/renew/x/1.jpg"]},
    )


async def _count(ctx: AppContext, table: str) -> int:
    return int(await ctx.db.fetchval(f"SELECT COUNT(*) FROM {table}"))


async def test_every_listing_is_reevaluated_silently_once_with_progress(rctx: AppContext) -> None:
    pipeline = _pipeline(rctx)
    fresh, _ = await pipeline._ingest(_corolla("H-1"), user_sent=False, has_report=False)
    old, _ = await pipeline._ingest(_corolla("H-2"), user_sent=False, has_report=False)
    stock, _ = await pipeline._ingest(_corolla("H-3", baseline=True), user_sent=False, has_report=False)
    # a verdict of older rules (e.g. ❌ for a listing nobody opened): replaced by the current rules
    await repo.save_evaluation(rctx.db, old, Evaluation(listing_id=old, stage=Stage.QUICK, category=Category.ALINMAZ,
                                                        scores=Scores(extra={CARD_KEY: "none"})))
    seen: list[tuple[int, int]] = []
    summary = await pipeline.reevaluate_all(progress=lambda done, total: seen.append((done, total)))
    assert seen == [(1, 3), (2, 3), (3, 3)]
    assert (summary.total, summary.saved, summary.unchanged, summary.errors) == (3, 3, 0, 0)
    assert summary.changed >= 2 and sum(summary.groups.values()) == 3
    for lid in (fresh, old):
        latest = await repo.latest_evaluation(rctx.db, lid)
        assert latest is not None and latest.category is not None and not is_current_stock(latest)
        assert latest.scores.extra[CARD_KEY] == "none" and latest.delivery is Delivery.SILENT
        assert latest.scores.extra[CARD_SKIP_KEY] == [SILENT_REEVALUATION_TR]  # the panel says why no card
    quiet = await repo.latest_evaluation(rctx.db, stock)
    assert quiet is not None and is_current_stock(quiet)  # 'Mevcut stok' stays quiet stock
    # nothing was sent, queued or downloaded
    assert await _count(rctx, "outbox") == 0 and await _count(rctx, "job") == 0
    assert await _count(rctx, "claude_run") == 0 and not pipeline.photos_pending
    # idempotent: the same rules again -> no new evaluation row
    rows = await _count(rctx, "evaluation")
    again = await pipeline.reevaluate_all()
    assert (again.total, again.saved, again.unchanged, again.changed) == (3, 0, 3, 0)
    assert await _count(rctx, "evaluation") == rows
    assert "3 ilan; 0 ilanın kararı değişti, 3 ilan zaten günceldi" in again.message()
    assert again.message().startswith("Tüm ilanlar güncel kurallarla sessizce yeniden değerlendirildi (bildirim yok)")


async def test_scope_limit_removed_sites_and_a_broken_listing(rctx: AppContext,
                                                              monkeypatch: pytest.MonkeyPatch) -> None:
    pipeline = _pipeline(rctx)
    renew, _ = await pipeline._ingest(_corolla("S-1"), user_sent=False, has_report=False)
    otokoc, _ = await pipeline._ingest(_corolla("S-2", source=ListingSource.OTOKOC), user_sent=False,
                                       has_report=False)
    # a listing of a Gözcü site the user removed (U20), stored before the removal: the source has no
    # ListingSource value any more, so the stored row gets its raw source string with plain SQL
    removed = await repo.upsert_listing(rctx.db, Listing(
        source=ListingSource.OTHER, source_listing_id="D-1", visibility=Visibility.ALERT_ONLY, make="Toyota",
        model="Corolla", model_year=2020))
    await rctx.db.execute("UPDATE listing SET source = 'dod' WHERE id = ?", (removed,))
    assert await pipeline.all_listing_ids() == [renew, otokoc] and removed not in await pipeline.all_listing_ids()
    assert await pipeline.all_listing_ids(source="otokoc") == [otokoc]
    assert await pipeline.all_listing_ids(limit=1) == [renew]
    nothing = await pipeline.reevaluate_all(source="toyota")
    assert nothing.total == 0 and nothing.message() == "Yeniden değerlendirilecek ilan yok."
    real = pipeline._evaluate

    async def flaky(listing_id: int, **kwargs: Any) -> Any:
        if listing_id == renew:
            raise RuntimeError("bozuk kayıt")
        return await real(listing_id, **kwargs)

    monkeypatch.setattr(pipeline, "_evaluate", flaky)
    summary = await pipeline.reevaluate_all()
    assert (summary.total, summary.saved, summary.errors) == (2, 1, 1)
    assert summary.message().endswith("1 ilan işlenemedi (ayrıntılar günlük dosyasında).")
    assert await repo.latest_evaluation(rctx.db, removed) is None  # never touched


def test_the_fingerprint_ignores_ids_times_and_card_bookkeeping() -> None:
    base = Evaluation(listing_id=1, stage=Stage.QUICK, category=Category.ARA, rule_row=9,
                      scores=Scores(r=-0.05, extra={"tier": "P1", CARD_KEY: "silent"}), delivery=Delivery.SILENT)
    same = base.model_copy(update={"id": 9, "listing_id": 2, "created_at": now(), "delivery": Delivery.LOUD,
                                   "scores": base.scores.model_copy(update={"extra": {
                                       "tier": "P1", CARD_KEY: "none", CARD_SKIP_KEY: [SILENT_REEVALUATION_TR]}})})
    assert evaluation_fingerprint(same) == evaluation_fingerprint(base)
    for changed in (base.model_copy(update={"category": Category.ALINIR}),
                    base.model_copy(update={"scores": base.scores.model_copy(update={"r": -0.06})}),
                    base.model_copy(update={"scores": base.scores.model_copy(update={"extra": {"tier": "P2"}})})):
        assert evaluation_fingerprint(changed) != evaluation_fingerprint(base)


def test_the_summary_message_names_the_groups() -> None:
    summary = ReevalSummary(total=4, saved=3, unchanged=1, changed=2)
    summary.groups.update({"alinabilir": 1, "inceleniyor": 2, "elenen": 1})
    assert summary.message() == (
        "Tüm ilanlar güncel kurallarla sessizce yeniden değerlendirildi (bildirim yok): 4 ilan; 2 ilanın kararı "
        "değişti, 1 ilan zaten günceldi. Gruplar: ⭐/✅ Alınabilir 1 · 📞 Aranacaklar 0 · 🔍 İnceleme 0 · ⏳ İnceleniyor 2 · "
        "❌ Alınmaz 0 · Elenenler 1.")
    assert summary.to_dict()["groups"] == {"alinabilir": 1, "inceleniyor": 2, "elenen": 1}
