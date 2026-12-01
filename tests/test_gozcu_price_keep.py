"""Round 5 live price bug (listing 1152, Megane 1.3 TCe): a Gözcü result row read 1.300.000 TL
confidently, then the Gözcü's own detail capture read the page's price box only as a weak free-text
amount ('belirsiz', no cash) and replaced it, so F2 said 'fiyat nakit değil'.

(a) the price box of a listing-page capture is read confidently (tests/fixtures/ingest/
gozcu_detail_price_box.txt, modelled on extension/tests/fixtures/listing-gozcu-detail.html with the
buttons/gallery lines and 'Kredi Teklifleri' of a real page around the price, no 'Fiyat' field);
(b) a weaker reading never replaces a confident earlier price of the same listing; a confident new
amount does. Real YAML config, temp data dir, an HTTP client that fails on any use.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest
from helpers_valuation import write_inline_xlsx

from kelepir.app.main import build_context, close_context
from kelepir.app.pipeline import Pipeline
from kelepir.core.context import AppContext
from kelepir.core.enums import Channel, ListingSource, PriceStatus, Visibility
from kelepir.core.models import RawInput, RawListing
from kelepir.core.timeutil import now
from kelepir.db import repo
from kelepir.valuation import tsb

FIXTURE = Path(__file__).parent / "fixtures" / "ingest" / "gozcu_detail_price_box.txt"
LISTING_NO = "1310355152"
URL = f"https://www.sahibinden.com/ilan/vasita-otomobil-renault-megane-1-3-tce-touch-{LISTING_NO}/detay"


class ForbiddenHttp:
    """ctx.http stand-in: any use is a test failure (the marketplaces are never requested)."""

    def __getattr__(self, name: str) -> Any:
        raise AssertionError(f"unexpected HTTP use: http.{name}")

    async def aclose(self) -> None:
        return None


@pytest.fixture
async def pctx(tmp_env: dict[str, str], tmp_path: Path) -> AsyncIterator[AppContext]:
    ctx = await build_context()
    await ctx.http.aclose()
    ctx.http = ForbiddenHttp()
    await tsb.import_xlsx(ctx.db, write_inline_xlsx(tmp_path / "202611R3.xlsx"))
    try:
        yield ctx
    finally:
        await close_context(ctx)


def _pipeline(ctx: AppContext) -> Pipeline:
    assert isinstance(ctx.pipeline, Pipeline)
    return ctx.pipeline


def _list_capture(base: Path, price: str, *, at: Any) -> RawInput:
    folder = base / f"{at:%Y%m%d-%H%M%S}_sahibinden"
    folder.mkdir(parents=True)
    text = ("URL: https://www.sahibinden.com/renault-megane?sorting=date_desc\nBaşlık: Megane\n"
            f"Yakalama zamanı: {at.isoformat(timespec='seconds')}\nKullanıcı notu: -\nSite: sahibinden\n"
            "İlan no: -\nSayfa türü: liste\nGözcü: evet\n\n--- SAYFA METNİ ---\nsonuç\n\n--- LİSTE SATIRLARI ---\n"
            "# url | başlık | fiyat | yıl | km | renk | il / ilçe | ilan tarihi | kimden\n"
            f"{URL} | Renault Megane 1.3 TCe Touch - TEMİZ | {price} | 2021 | 64.000 km | Beyaz | İstanbul / Kadıköy"
            " | Bugün | Sahibinden\n")
    (folder / "sayfa.txt").write_text(text, encoding="utf-8")
    return RawInput(files=sorted(folder.iterdir()), text=text, channel=Channel.WATCH_FOLDER,
                    received_at=at + timedelta(seconds=30))


def _detail_capture(base: Path, *, at: Any, text: str | None = None) -> RawInput:
    folder = base / f"{at:%Y%m%d-%H%M%S}_sahibinden_{LISTING_NO}"
    folder.mkdir(parents=True)
    body = text if text is not None else FIXTURE.read_text(encoding="utf-8")
    (folder / "sayfa.txt").write_text(body, encoding="utf-8")
    return RawInput(files=sorted(folder.iterdir()), text=body, links=[URL], channel=Channel.WATCH_FOLDER,
                    received_at=at + timedelta(seconds=30))


def _pasted(price_text: str, source: str) -> RawListing:
    """The same listing sent again with a price reading of the given provenance."""
    return RawListing(source=ListingSource.SAHIBINDEN, source_listing_id=LISTING_NO, url=URL,
                      visibility=Visibility.USER_SUBMITTED, channel=Channel.PANEL, observed_at=now(),
                      title="Renault Megane 1.3 TCe Touch 2021", price_text=price_text,
                      fields={"make": "Renault", "model": "Megane", "year": "2021", "km": "64.000"},
                      extra={"price_source": source})


async def _row_then(ctx: AppContext, tmp_path: Path) -> int:
    at = now().replace(microsecond=0) - timedelta(hours=1)
    await _pipeline(ctx).process_input(_list_capture(tmp_path / "gelen", "1.300.000 TL", at=at))
    listing = await repo.find_listing(ctx.db, "sahibinden", LISTING_NO)
    assert listing is not None and listing.id is not None
    assert listing.price is not None and listing.price.cash == 1_300_000
    assert listing.extra.get("price_source") == "row"
    return listing.id


async def _reasons(ctx: AppContext, listing_id: int) -> set[str]:
    evaluation = await repo.latest_evaluation(ctx.db, listing_id)
    assert evaluation is not None
    return {r.code for r in evaluation.reasons}


async def test_the_detail_capture_reads_the_price_box_and_keeps_the_cash_price(pctx: AppContext,
                                                                              tmp_path: Path) -> None:
    listing_id = await _row_then(pctx, tmp_path)
    at = now().replace(microsecond=0) - timedelta(minutes=30)
    result = await _pipeline(pctx).process_input(_detail_capture(tmp_path / "gelen", at=at))
    assert not result.errors, result.errors
    listing = await repo.get_listing(pctx.db, listing_id)
    assert listing is not None and listing.extra.get("detail_known") is True
    assert listing.price is not None and listing.price.status is PriceStatus.NAKIT
    assert listing.price.cash == 1_300_000 and listing.extra.get("price_source") == "page"
    assert "fiyat_nakit_degil" not in await _reasons(pctx, listing_id)


async def test_a_detail_capture_without_a_readable_price_keeps_the_rows_price(pctx: AppContext,
                                                                             tmp_path: Path) -> None:
    listing_id = await _row_then(pctx, tmp_path)
    # the price box missing from the captured text (only the description's amounts are left)
    text = FIXTURE.read_text(encoding="utf-8").replace("1.300.000 TL\nKredi Teklifleri\n", "")
    at = now().replace(microsecond=0) - timedelta(minutes=30)
    await _pipeline(pctx).process_input(_detail_capture(tmp_path / "gelen", at=at, text=text))
    listing = await repo.get_listing(pctx.db, listing_id)
    assert listing is not None and listing.price is not None and listing.extra.get("detail_known") is True
    assert listing.price.status is PriceStatus.NAKIT and listing.price.cash == 1_300_000
    assert listing.extra.get("price_source") == "row"  # the row's provenance stays with its price
    assert "fiyat_nakit_degil" not in await _reasons(pctx, listing_id)


@pytest.mark.parametrize("amount", ["1.300.000 TL", "1.250.000 TL"])
async def test_a_weak_text_reading_keeps_the_confident_price(pctx: AppContext, tmp_path: Path, amount: str) -> None:
    listing_id = await _row_then(pctx, tmp_path)
    await _pipeline(pctx).process_raw_listings([_pasted(amount, "text")], user_sent=True)
    listing = await repo.get_listing(pctx.db, listing_id)
    assert listing is not None and listing.price is not None
    assert listing.price.status is PriceStatus.NAKIT and listing.price.cash == 1_300_000
    assert listing.extra.get("price_source") == "row"
    notes = [n.get("message", "") for n in listing.extra.get("price_notes") or []]
    assert not any("kesin değil" in n for n in notes), notes
    assert "fiyat_nakit_degil" not in await _reasons(pctx, listing_id)


async def test_a_confident_new_amount_replaces_the_price(pctx: AppContext, tmp_path: Path) -> None:
    listing_id = await _row_then(pctx, tmp_path)
    await _pipeline(pctx).process_raw_listings([_pasted("1.250.000 TL", "label")], user_sent=True)
    listing = await repo.get_listing(pctx.db, listing_id)
    assert listing is not None and listing.price is not None
    assert listing.price.status is PriceStatus.NAKIT and listing.price.cash == 1_250_000
    assert listing.extra.get("price_source") == "label"
