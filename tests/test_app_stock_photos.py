"""INTEGRATION (round 2c, 2026-11-30): current stock, photos, last-15-days dates, blocked links,
scheduler wiring and the claude status line.

User requests: evaluate the CURRENT stock of every corporate source quietly ('Mevcut stok', never
sent to Telegram), capture and show photos, keep the listing dates for 'son 15 gün'. Real YAML
config, temp data dir, mock HTTP transport (no network), never sahibinden/arabam.
"""

from __future__ import annotations

import io
import json
from collections.abc import AsyncIterator
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any

import httpx
import pytest
from helpers_ai import fake_binary, sample_extract_output, write_json
from helpers_valuation import write_inline_xlsx
from PIL import Image
from pydantic import Field

from kelepir.ai import claude_cli
from kelepir.app import pipeline as pipeline_module
from kelepir.app import scheduler as sched
from kelepir.app.main import build_context, close_context
from kelepir.app.photos import (
    ATT_PHOTO,
    ATT_PHOTO_THUMB,
    download_photo,
    encode_photo,
    is_capture_photo,
    photo_host_allowed,
    photo_index,
    photo_urls,
    thumbnail_path,
)
from kelepir.app.pipeline import (
    CURRENT_STOCK_KEY,
    AiVerdict,
    Pipeline,
    StockSummary,
    is_current_stock,
    resolve_listing_date,
)
from kelepir.app.report import report_html
from kelepir.config.settings import Secrets
from kelepir.core.context import AppContext
from kelepir.core.enums import Category, Channel, ListingSource, Stage, Visibility
from kelepir.core.models import Evaluation, Listing, PriceInfo, RawInput, RawListing, Scores
from kelepir.core.timeutil import now, to_db, tr_tz
from kelepir.db import repo
from kelepir.ingest.intake import PreparedInput
from kelepir.net.http import ForbiddenDomainError, make_async_client
from kelepir.notify import actions
from kelepir.notify import verdicts as vv
from kelepir.sources import blocking
from kelepir.sources import registry as source_registry
from kelepir.sources.base import SourceRunResult
from kelepir.valuation import tsb

AT = datetime(2026, 11, 30, 1, 30, tzinfo=tr_tz())
RENEW_PHOTO_1 = "https://cdn.zugo.live/renew/r-1/1.jpg"  # zugo.live: Renew's document/CDN host
RENEW_PHOTO_2 = "https://renewturkiye.com/uploads/r-1/2.jpg"
FOREIGN_PHOTO = "https://img.example.net/r-1/3.jpg"


def _jpeg(size: tuple[int, int] = (1600, 1200), color: str = "navy", *, exif: bool = True) -> bytes:
    image = Image.new("RGB", size, color)
    buffer = io.BytesIO()
    if exif:
        data = Image.Exif()
        data[0x010F] = "GizliKamera"  # Make
        data[0x0110] = "Model X"  # Model
        image.save(buffer, format="JPEG", exif=data)
    else:
        image.save(buffer, format="JPEG")
    return buffer.getvalue()


class PhotoServer:
    """Mock transport for the guarded client: serves registered URLs, records every request."""

    def __init__(self) -> None:
        self.responses: dict[str, tuple[int, dict[str, str], bytes]] = {}
        self.seen: list[str] = []

    def add(self, url: str, body: bytes, *, status: int = 200, ctype: str = "image/jpeg",
            headers: dict[str, str] | None = None) -> None:
        self.responses[url] = (status, {"content-type": ctype, **(headers or {})}, body)

    def handler(self, request: httpx.Request) -> httpx.Response:
        self.seen.append(str(request.url))
        status, headers, body = self.responses.get(str(request.url), (404, {"content-type": "text/plain"}, b"yok"))
        return httpx.Response(status, headers=headers, content=body)

    def client(self) -> httpx.AsyncClient:
        return make_async_client(None, transport_inner=httpx.MockTransport(self.handler), min_interval_s=0)


async def _server_context(tmp_path: Path, binary: Any = None) -> tuple[AppContext, PhotoServer]:
    ctx = await build_context(claude_binary=binary)
    await ctx.http.aclose()
    server = PhotoServer()
    ctx.http = server.client()
    await tsb.import_xlsx(ctx.db, write_inline_xlsx(tmp_path / "202611R3.xlsx"))
    return ctx, server


@pytest.fixture
async def server_ctx(tmp_env: dict[str, str], tmp_path: Path) -> AsyncIterator[tuple[AppContext, PhotoServer]]:
    ctx, server = await _server_context(tmp_path)
    try:
        yield ctx, server
    finally:
        await close_context(ctx)


def _pipeline(ctx: AppContext) -> Pipeline:
    assert isinstance(ctx.pipeline, Pipeline)
    return ctx.pipeline


def _telegram_on(ctx: AppContext) -> None:
    """Telegram configured with the U13 card policy (every shown verdict is a card,
    ``telegram.minimal: false``): these tests are about stock quietness and the card photo."""
    settings = ctx.config.settings
    actions.replace_config(ctx, secrets=Secrets.model_validate({"telegram": {"token": "1:A", "chat_id": 5}}),
                           settings=settings.model_copy(update={"telegram": settings.telegram.model_copy(
                               update={"enabled": True, "minimal": False})}))


def _renew(listing_id: str = "R-1", *, price: str = "1.050.000 TL", extra: dict[str, Any] | None = None,
           source: ListingSource = ListingSource.RENEW) -> RawListing:
    return RawListing(
        source=source, source_listing_id=listing_id, visibility=Visibility.FULL_INVENTORY,
        channel=Channel.CORPORATE, title="Toyota Corolla 1.8 Hybrid Dream 2020", price_text=price,
        description="Kaput orijinal, tavan orijinal. Ağır hasar kaydı yoktur.",
        fields={"make": "Toyota", "model": "Corolla", "version": "1.8 Hybrid Dream", "year": "2020", "km": "90000",
                "gearbox": "Otomatik", "fuel": "Hibrit", "heavy_damage": "Hayır", "city": "Konya", "body": "Sedan"},
        extra={"source_url": f"https://renewturkiye.com/ilan/{listing_id.lower()}", **(extra or {})},
    )


async def _store_only(ctx: AppContext, rl: RawListing) -> int:
    """A listing stored the way older versions stored a baseline crawl: no evaluation at all."""
    listing_id, _norm = await _pipeline(ctx)._ingest(rl, user_sent=False, has_report=False)
    return listing_id


async def _photo_rows(ctx: AppContext, listing_id: int) -> list[dict[str, Any]]:
    return [a for a in await repo.list_attachments(ctx.db, listing_id) if a["kind"] in (ATT_PHOTO, ATT_PHOTO_THUMB)]


# --------------------------------------------------------------------------- pure helpers


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("Bugün", date(2026, 11, 30)),
        ("Bugün 14:32", date(2026, 11, 30)),
        ("Dün", date(2026, 11, 29)),
        ("Dün 18:20", date(2026, 11, 29)),
        ("3 gün önce", date(2026, 11, 27)),
        ("5 saat önce", date(2026, 11, 29)),  # 01:30 - 5 h = yesterday
        ("45 dakika önce", date(2026, 11, 30)),
        ("2 hafta önce", date(2026, 11, 16)),
        ("28 Kasım", date(2026, 11, 28)),
        ("28.11", date(2026, 11, 28)),
        ("1 Aralık", date(2025, 12, 1)),  # a date without a year never lies in the future
        ("29 Kasım 2026", None),  # full dates are the normaliser's job
        ("abc", None),
        ("", None),
        (None, None),
    ],
)
def test_resolve_listing_date_reads_relative_and_yearless_dates(text: str | None, expected: date | None) -> None:
    assert resolve_listing_date(text, AT) == expected


def test_photo_urls_prefer_photos_and_clean_the_list() -> None:
    extra = {"photos": ["//cdn.zugo.live/a.jpg", {"url": "https://renewturkiye.com/b.jpg"}, "javascript:x",
                        "https://renewturkiye.com/b.jpg", {"src": "https://renewturkiye.com/c.jpg"}, 7],
             "photo_urls": ["https://renewturkiye.com/old.jpg"]}
    assert photo_urls(extra) == ["https://cdn.zugo.live/a.jpg", "https://renewturkiye.com/b.jpg",
                                 "https://renewturkiye.com/c.jpg"]
    assert photo_urls(extra, limit=1) == ["https://cdn.zugo.live/a.jpg"]
    assert photo_urls({"photo_urls": ["https://renewturkiye.com/old.jpg"]}) == ["https://renewturkiye.com/old.jpg"]
    assert photo_urls({}) == [] and photo_urls({"photos": "tek"}) == []


def test_capture_photo_names_and_thumbnail_convention() -> None:
    assert is_capture_photo("foto-01.jpg") and is_capture_photo("03_foto-01.jpg") and is_capture_photo("05_foto-12-1.png")
    assert not is_capture_photo("ekran-01.jpg") and not is_capture_photo("foto_123.jpg")
    assert not is_capture_photo("01_fotograf.jpg")
    assert thumbnail_path(Path("foto/12/01.jpg")) == Path("foto/12/01_k.jpg")
    assert photo_index("01.jpg") == 1 and photo_index("12.jpg") == 12
    assert photo_index("01_k.jpg") is None and photo_index("a.jpg") is None


def test_encode_photo_drops_metadata_and_resizes() -> None:
    full, thumb = encode_photo(_jpeg((2400, 1800)))
    with Image.open(io.BytesIO(full)) as big, Image.open(io.BytesIO(thumb)) as small:
        assert max(big.size) == 1280 and max(small.size) == 480
        assert big.format == "JPEG" and not big.getexif() and not small.getexif()  # no camera/GPS data kept
    rgba = Image.new("RGBA", (400, 300), (255, 0, 0, 128))
    buffer = io.BytesIO()
    rgba.save(buffer, format="PNG")
    full, _thumb = encode_photo(buffer.getvalue())
    with Image.open(io.BytesIO(full)) as converted:
        assert converted.mode == "RGB"
    with pytest.raises(ValueError):
        encode_photo(b"<html>not an image</html>")
    with pytest.raises(ValueError):
        encode_photo(_jpeg((64, 64)))  # icons / logos are no car photos


def test_photo_hosts_follow_the_sources_allowlist_and_robots(settings: Any) -> None:
    renew = source_registry.build_source(ListingSource.RENEW, settings)
    assert photo_host_allowed(RENEW_PHOTO_1, renew) and photo_host_allowed(RENEW_PHOTO_2, renew)
    assert not photo_host_allowed(FOREIGN_PHOTO, renew)
    assert not photo_host_allowed("https://renewturkiye.com/login/x.jpg", renew)  # robots.txt Disallow
    assert not photo_host_allowed("https://img.sahibinden.com/photos/1.jpg", renew)
    assert not photo_host_allowed("ftp://renewturkiye.com/a.jpg", renew)

    class WithCdn:
        photo_hosts = ("gpp.mncdn.com",)

        def is_allowed_url(self, url: str, *, documents: bool = False) -> bool:
            return False

    assert photo_host_allowed("https://gpp.mncdn.com/File/1.jpeg", WithCdn())
    assert not photo_host_allowed("https://evil.example/File/1.jpeg", WithCdn())


async def test_download_photo_handles_images_blocks_and_junk() -> None:
    server = PhotoServer()
    server.add("https://renewturkiye.com/a.jpg", _jpeg())
    server.add("https://renewturkiye.com/page.jpg", b"<html><title>Just a moment...</title></html>", ctype="text/html")
    server.add("https://renewturkiye.com/text.jpg", b"merhaba", ctype="text/plain")
    server.add("https://renewturkiye.com/big.jpg", b"x" * 3000)
    async with server.client() as client:
        assert (await download_photo(client, "https://renewturkiye.com/a.jpg", source_name="renew"))[:2] == b"\xff\xd8"
        assert await download_photo(client, "https://renewturkiye.com/missing.jpg", source_name="renew") is None
        assert await download_photo(client, "https://renewturkiye.com/text.jpg", source_name="renew") is None
        assert await download_photo(client, "https://renewturkiye.com/big.jpg", source_name="renew",
                                    max_bytes=1000) is None
        with pytest.raises(blocking.SourceBlockedError):
            await download_photo(client, "https://renewturkiye.com/page.jpg", source_name="renew")
        with pytest.raises(ForbiddenDomainError):
            await download_photo(client, "https://img.sahibinden.com/x.jpg", source_name="renew")
    assert not any("sahibinden" in url for url in server.seen)  # refused before anything was sent


def test_stock_summary_message_is_turkish() -> None:
    summary = StockSummary(total=3)
    summary.add(Evaluation(category=Category.ARA))
    summary.add(Evaluation(category=Category.ALINMAZ))
    summary.add(Evaluation(category=None, filter_result={"passed": False, "failed_step": "F1"}))
    text = summary.message()
    assert text.startswith("Mevcut stok: 3 ilan sessizce değerlendirildi (bildirim yok)")
    assert "1 📞 ARA" in text and "1 ❌ ALINMAZ" in text and "1 ilan F1–F4'te elendi" in text
    assert StockSummary().message() == "Mevcut stok: değerlendirilmemiş kurumsal ilan yok."
    assert summary.to_dict()["categories"] == {"ARA": 1, "ALINMAZ": 1}


# --------------------------------------------------------------------------- current stock


async def _decide(pipeline: Pipeline, listing_id: int, verdict: str) -> Evaluation:
    """A fake AI decision (U24) evaluated and published like the deep job does (no claude call)."""
    previous = await repo.latest_evaluation(pipeline.db, listing_id)
    decision = {"verdict": verdict, "short_reason": "Temiz ve fiyatı iyi.", "strong": False, "details": None}
    res = await pipeline._evaluate(listing_id, stage=Stage.DEEP, ai=AiVerdict(Category(verdict), [], None, decision))
    assert res is not None
    listing, evaluation = res
    await pipeline._publish(listing, evaluation, previous=previous)
    return evaluation


async def test_evaluate_stock_gives_quiet_verdicts_once(server_ctx: tuple[AppContext, PhotoServer]) -> None:
    ctx, _server = server_ctx
    _telegram_on(ctx)
    pipeline = _pipeline(ctx)
    pipeline.photos_enabled = False
    first = await _store_only(ctx, _renew("R-10", extra={"baseline": True}))
    second = await _store_only(ctx, _renew("O-11", source=ListingSource.OTOKOC, extra={"baseline": True}))
    removed = await _store_only(ctx, _renew("R-12", extra={"baseline": True}))
    listing = await repo.get_listing(ctx.db, removed)
    assert listing is not None
    await pipeline._set_extra(listing, {"removed_at": to_db(now())})
    user = await _store_only(ctx, RawListing(source=ListingSource.USER, visibility=Visibility.USER_SUBMITTED,
                                             channel=Channel.CLI, title="Corolla", price_text="1.000.000 TL"))
    assert await pipeline.stock_listing_ids() == [first, second]  # corporate, online, never evaluated
    assert await pipeline.stock_listing_ids(source="otokoc") == [second]
    calls: list[tuple[int, int]] = []
    summary = await pipeline.evaluate_stock(progress=lambda done, total: calls.append((done, total)))
    assert summary.total == 2 and summary.evaluated == 2 and calls == [(1, 2), (2, 2)]
    for listing_id in (first, second):
        evaluation = await repo.latest_evaluation(ctx.db, listing_id)
        assert evaluation is not None and is_current_stock(evaluation)
        assert evaluation.scores.extra[CURRENT_STOCK_KEY] is True and evaluation.delivery.value == "silent"
    assert await repo.latest_evaluation(ctx.db, removed) is None and await repo.latest_evaluation(ctx.db, user) is None
    assert await ctx.db.fetchval("SELECT COUNT(*) FROM outbox") == 0  # never sent
    # U24: the stock gets its AI decision too, quietly in lane A after the new listings of its group
    jobs = await ctx.db.fetchall("SELECT lane, kind FROM job")
    assert [(j["lane"], j["kind"]) for j in jobs] == [("A", "analyze"), ("A", "analyze")]
    again = await pipeline.evaluate_stock()
    assert again.total == 0 and again.message() == "Mevcut stok: değerlendirilmemiş kurumsal ilan yok."


async def test_user_sent_stock_listing_still_gets_f6(server_ctx: tuple[AppContext, PhotoServer]) -> None:
    ctx, _server = server_ctx
    pipeline = _pipeline(ctx)
    listing_id, _norm = await pipeline._ingest(_renew("R-20"), user_sent=True, has_report=False)
    summary = await pipeline.evaluate_stock(photos=False)
    assert summary.evaluated == 1 and summary.deep_jobs == 1
    jobs = await ctx.db.fetchall("SELECT kind, lane, listing_id FROM job")
    assert [(j["kind"], j["lane"], j["listing_id"]) for j in jobs] == [("analyze", "U", listing_id)]


async def test_a_quiet_stock_verdict_is_never_published_but_a_later_change_is(
        server_ctx: tuple[AppContext, PhotoServer]) -> None:
    ctx, _server = server_ctx
    _telegram_on(ctx)
    pipeline = _pipeline(ctx)
    pipeline.photos_enabled = False
    first = await pipeline.process_raw_listings([_renew("R-30", extra={"baseline": True})])
    lid = first.listing_ids[0]
    quiet = await repo.latest_evaluation(ctx.db, lid)
    assert quiet is not None and is_current_stock(quiet)
    assert await pipeline.reevaluate(lid, reason="test") is not None  # still baseline: still quiet
    assert await ctx.db.fetchval("SELECT COUNT(*) FROM outbox") == 0
    # the stock car gets cheaper on a later crawl: news, so it is evaluated and sent normally
    await pipeline.process_raw_listings([_renew("R-30", price="990.000 TL")])
    latest = await repo.latest_evaluation(ctx.db, lid)
    assert latest is not None and not is_current_stock(latest)
    if latest.category is not None:
        # U24: '📞 ARA · 🤖 AI değerlendiriyor' first; the card comes with the AI's decision
        assert vv.is_ai_pending(latest)
        assert await ctx.db.fetchval("SELECT COUNT(*) FROM outbox WHERE kind = 'verdict'") == 0
        decided = await _decide(pipeline, lid, "ALINIR")
        assert decided.category is Category.ALINIR and not is_current_stock(decided)
        assert await ctx.db.fetchval("SELECT COUNT(*) FROM outbox WHERE kind = 'verdict'") == 1


# --------------------------------------------------------------------------- photos


async def test_stock_listing_photos_are_downloaded_once(server_ctx: tuple[AppContext, PhotoServer]) -> None:
    ctx, server = server_ctx
    server.add(RENEW_PHOTO_1, _jpeg(color="red"))
    server.add(RENEW_PHOTO_2, _jpeg(color="green"))
    pipeline = _pipeline(ctx)
    extra = {"baseline": True, "photos": [RENEW_PHOTO_1, RENEW_PHOTO_2, FOREIGN_PHOTO,
                                          "https://renewturkiye.com/uploads/r-1/4.jpg",
                                          "https://renewturkiye.com/uploads/r-1/5.jpg"]}
    result = await pipeline.process_raw_listings([_renew("R-1", extra=extra)])
    lid = result.listing_ids[0]
    evaluation = result.evaluations[0]
    assert evaluation.category is not None  # passed F1-F4
    assert await pipeline.drain_photos(timeout=20)
    rows = await _photo_rows(ctx, lid)
    by_kind = {kind: sorted(r["path"] for r in rows if r["kind"] == kind) for kind in (ATT_PHOTO, ATT_PHOTO_THUMB)}
    assert by_kind[ATT_PHOTO] == [f"foto/{lid}/01.jpg", f"foto/{lid}/02.jpg"]  # relative to the data folder
    assert by_kind[ATT_PHOTO_THUMB] == [f"foto/{lid}/01_k.jpg", f"foto/{lid}/02_k.jpg"]
    data_dir = ctx.config.paths.data_dir
    assert all((data_dir / p).is_file() for p in by_kind[ATT_PHOTO] + by_kind[ATT_PHOTO_THUMB])
    # main photo + up to 3 more: the 5th URL is never requested, the foreign CDN neither
    assert FOREIGN_PHOTO not in server.seen and not any(u.endswith("/5.jpg") for u in server.seen)
    assert any(u.endswith("/4.jpg") for u in server.seen)  # tried (404 here)
    assert await pipeline.main_photo(lid) == data_dir / "foto" / str(lid) / "01.jpg"
    listing = await repo.get_listing(ctx.db, lid)
    assert listing is not None and listing.extra.get("photos_checked_at")
    requests = len(server.seen)
    assert await pipeline.fetch_photos(lid) == 0  # idempotent: stored photos are not fetched again
    assert len(server.seen) == requests + 1 and server.seen[-1].endswith("/4.jpg")  # only the missing one
    assert await pipeline.queue_missing_photos() == []  # checked: not queued again


async def test_filtered_or_marketplace_listings_get_no_photo_requests(
        server_ctx: tuple[AppContext, PhotoServer]) -> None:
    ctx, server = server_ctx
    pipeline = _pipeline(ctx)
    expensive = _renew("R-2", price="1.900.000 TL", extra={"photos": [RENEW_PHOTO_1]})
    result = await pipeline.process_raw_listings([expensive])
    assert result.evaluations[0].category is None  # F2: outside the price band
    marketplace = _renew("1300000001", source=ListingSource.SAHIBINDEN,
                         extra={"photos": ["https://renewturkiye.com/x.jpg"]})
    lid = (await pipeline.process_raw_listings([marketplace])).listing_ids[0]
    assert await pipeline.fetch_photos(lid) == 0
    await pipeline.drain_photos(timeout=5)
    assert server.seen == []


async def test_photo_downloads_respect_the_block_backoff(server_ctx: tuple[AppContext, PhotoServer]) -> None:
    ctx, server = server_ctx
    challenge = b"<html><head><title>Just a moment...</title></head></html>"
    server.add(RENEW_PHOTO_1, challenge, status=403, ctype="text/html", headers={"cf-mitigated": "challenge"})
    server.add(RENEW_PHOTO_2, _jpeg())
    pipeline = _pipeline(ctx)
    lid = await _store_only(ctx, _renew("R-3", extra={"photos": [RENEW_PHOTO_1, RENEW_PHOTO_2]}))
    assert await pipeline.fetch_photos(lid) == 0
    assert server.seen == [RENEW_PHOTO_1]  # stopped at the challenge
    assert await blocking.blocked_until(ctx.db, "renew") is not None  # 24 h back-off for the source
    health = await repo.get_source_health(ctx.db, "renew")
    assert health is not None and health["state"] == "blocked"
    assert await pipeline.fetch_photos(lid) == 0 and server.seen == [RENEW_PHOTO_1]  # no request at all now
    listing = await repo.get_listing(ctx.db, lid)
    assert listing is not None and not listing.extra.get("photos_checked_at")  # retried after the back-off


async def test_telegram_verdict_of_a_new_corporate_listing_carries_its_photo(
        server_ctx: tuple[AppContext, PhotoServer]) -> None:
    ctx, server = server_ctx
    _telegram_on(ctx)
    server.add(RENEW_PHOTO_1, _jpeg(color="purple"))
    pipeline = _pipeline(ctx)
    result = await pipeline.process_raw_listings([_renew("R-4", extra={"photos": [RENEW_PHOTO_1]})])
    lid = result.listing_ids[0]
    if result.evaluations[0].category is None:
        pytest.skip("the fixture listing did not pass F1-F4 with the current rules")
    # U24: the first automatic card comes with the AI's decision (a deep evaluation) and carries the photo
    assert await ctx.db.fetchval("SELECT COUNT(*) FROM outbox WHERE kind = 'verdict'") == 0
    await pipeline.drain_photos(timeout=10)  # the AI takes minutes: the background download is done by then
    await _decide(pipeline, lid, "ALINIR")
    rows = await ctx.db.fetchall("SELECT payload_json FROM outbox WHERE kind = 'verdict' AND listing_id = ?", (lid,))
    assert len(rows) == 1
    payload = json.loads(rows[0]["payload_json"])
    assert payload["photo"] and Path(payload["photo"]).name == "01.jpg" and Path(payload["photo"]).is_file()
    await pipeline.drain_photos(timeout=10)


async def test_verdict_photo_only_for_the_first_published_verdict(server_ctx: tuple[AppContext, PhotoServer]) -> None:
    ctx, server = server_ctx
    server.add(RENEW_PHOTO_1, _jpeg())
    pipeline = _pipeline(ctx)
    lid = await _store_only(ctx, _renew("R-5", extra={"photos": [RENEW_PHOTO_1]}))
    assert await pipeline.fetch_photos(lid) == 1
    listing = await repo.get_listing(ctx.db, lid)
    assert listing is not None
    quick = Evaluation(id=2, listing_id=lid, stage=Stage.QUICK, category=Category.ARA)
    shown = Evaluation(id=1, listing_id=lid, stage=Stage.QUICK, category=Category.ARA)
    stock = Evaluation(id=1, listing_id=lid, stage=Stage.QUICK, category=Category.ARA,
                       scores=Scores(extra={CURRENT_STOCK_KEY: True}))
    deep = Evaluation(id=3, listing_id=lid, stage=Stage.DEEP, category=Category.ARA)
    assert await pipeline._verdict_photo(listing, quick, None) is not None
    assert await pipeline._verdict_photo(listing, quick, stock) is not None  # the stock verdict was never sent
    assert await pipeline._verdict_photo(listing, quick, shown) is None
    # U24: the first card usually comes with the AI's (deep) decision: it carries the photo too
    assert await pipeline._verdict_photo(listing, deep, None) is not None
    assert await pipeline._verdict_photo(listing, deep, shown) is None


async def test_extension_capture_photos_become_photo_attachments(tmp_env: dict[str, str], tmp_path: Path) -> None:
    # EXTRACT runs through a fake claude (the sample output is a sahibinden Corolla, 1312345678)
    binary = fake_binary("success", output=write_json(tmp_path / "extract.json", sample_extract_output()))
    ctx, server = await _server_context(tmp_path, binary)
    try:
        pipeline = _pipeline(ctx)
        folder = tmp_path / "20261130-013000_sahibinden_1312345678"
        folder.mkdir()
        (folder / "ekran-01.jpg").write_bytes(_jpeg((900, 1200), color="white", exif=False))
        (folder / "foto-01.jpg").write_bytes(_jpeg(color="orange"))
        (folder / "foto-02.jpg").write_bytes(_jpeg(color="teal"))
        files = sorted(folder.iterdir())
        result = await pipeline.process_input(RawInput(files=files, channel=Channel.WATCH_FOLDER), deep=False)
        assert result.listing_ids, (result.messages, result.errors)
        lid = result.listing_ids[0]
        photos = sorted(r["path"] for r in await _photo_rows(ctx, lid) if r["kind"] == ATT_PHOTO)
        assert photos == [f"foto/{lid}/01.jpg", f"foto/{lid}/02.jpg"]  # foto-NN only, never the screenshot
        assert await pipeline.main_photo(lid) == ctx.config.paths.data_dir / "foto" / str(lid) / "01.jpg"
        # the first capture photos are ANALYZE material too (inside the listing's analysis folder)
        gorsel = [a["path"] for a in await repo.list_attachments(ctx.db, lid) if a["kind"] == "gorsel"]
        assert sum("foto-0" in p for p in gorsel) == 2
        listing = await repo.get_listing(ctx.db, lid)
        assert listing is not None
        material = await pipeline._material(listing)
        assert sum("foto-0" in p.name for p in material.files) == 2
        again = await pipeline.process_input(RawInput(files=files, channel=Channel.WATCH_FOLDER), deep=False)
        assert again.listing_ids == [lid]
        assert len([r for r in await _photo_rows(ctx, lid) if r["kind"] == ATT_PHOTO]) == 2  # no duplicates
        assert server.seen == []  # marketplace photos only ever come as files
    finally:
        await close_context(ctx)


def test_relocation_rewrites_photo_and_report_page_paths(tmp_path: Path) -> None:
    from kelepir.ingest.pdf import PdfText

    old = tmp_path / "analiz" / "_gelen_x"
    old.mkdir(parents=True)
    photo = old / "02_foto-01.jpg"
    photo.write_bytes(_jpeg((400, 300)))
    page = old / "rapor_s1.png"
    Image.new("RGB", (300, 400), "white").save(page)
    pdf = PdfText(role="ekspertiz", has_text_layer=True, page_images=[page])
    prepared = PreparedInput(raw=RawInput(text="x", channel=Channel.CLI), workdir=old, images=[page], pdfs=[pdf],
                             photos=[photo])
    target = tmp_path / "analiz" / "7" / "x"
    moved = pipeline_module._relocate_sync(prepared, target, tmp_path / "raw" / "ilan" / "7" / "x")
    assert moved.photos == [target / "02_foto-01.jpg"] and moved.pdfs[0].page_images == [target / "rapor_s1.png"]
    assert all(p.is_file() for p in [*moved.photos, *moved.pdfs[0].page_images, *moved.images])


async def test_extract_runs_whenever_intake_asks_for_it(server_ctx: tuple[AppContext, PhotoServer],
                                                        monkeypatch: pytest.MonkeyPatch) -> None:
    ctx, _server = server_ctx
    pipeline = _pipeline(ctx)
    calls: list[Any] = []

    async def fake_prepare(raw: RawInput, *, workdir: Path, settings: Any) -> PreparedInput:
        workdir.mkdir(parents=True, exist_ok=True)  # e.g. listing text + a text-layer ekspertiz report
        return PreparedInput(raw=raw, workdir=workdir, texts=["ilan metni"], needs_extract=True)

    async def fake_extract(prepared: Any, raw: Any, result: Any) -> tuple[RawListing | None, list[RawListing]]:
        calls.append(prepared)
        return None, []

    monkeypatch.setattr(pipeline_module, "prepare_input", fake_prepare)
    monkeypatch.setattr(pipeline, "_extract", fake_extract)
    await pipeline.process_input(RawInput(text="ilan metni", channel=Channel.PANEL))
    assert len(calls) == 1  # needs_extract decides, not only screenshots


# --------------------------------------------------------------------------- dates, list captures, removals


async def test_row_dates_are_stored_for_the_last_15_days_view(server_ctx: tuple[AppContext, PhotoServer]) -> None:
    ctx, _server = server_ctx
    pipeline = _pipeline(ctx)
    seen_at = now()
    rows = [
        RawListing(source=ListingSource.SAHIBINDEN, source_listing_id="1300000101", visibility=Visibility.ALERT_ONLY,
                   channel=Channel.USER_SCREEN, observed_at=seen_at, title="Toyota Corolla 1.8 Hybrid Dream",
                   price_text="1.050.000 TL", fields={"year": "2020", "km": "95.000", "listing_date": "3 gün önce"},
                   row_level=True),
        RawListing(source=ListingSource.ARABAM, source_listing_id="45794801", visibility=Visibility.ALERT_ONLY,
                   channel=Channel.USER_SCREEN, observed_at=seen_at, title="Renault Megane 1.3 TCe EDC",
                   price_text="1.095.000 TL", fields={"year": "2020", "listing_date": "29 Kasım 2026"}, row_level=True),
    ]
    result = await pipeline.process_raw_listings(rows)
    first = await repo.get_listing(ctx.db, result.listing_ids[0])
    second = await repo.get_listing(ctx.db, result.listing_ids[1])
    assert first is not None and first.listing_date == (seen_at - timedelta(days=3)).date()
    assert second is not None and second.listing_date == date(2026, 11, 29)
    assert first.first_seen is not None and first.first_seen.date() == seen_at.date()


class RowsPrepared(PreparedInput):
    """What intake hands over for an extension results page (``Sayfa türü: liste``)."""

    list_rows: list[RawListing] = Field(default_factory=list)


async def test_list_capture_rows_are_row_level_listings_without_extract(
        server_ctx: tuple[AppContext, PhotoServer], monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    ctx, _server = server_ctx
    pipeline = _pipeline(ctx)
    shot = tmp_path / "ekran-01.jpg"
    shot.write_bytes(_jpeg((800, 1400)))
    rows = [
        RawListing(source=ListingSource.SAHIBINDEN, source_listing_id="1310352801", visibility=Visibility.ALERT_ONLY,
                   channel=Channel.WATCH_FOLDER, title="1.8 Hybrid Flame X-Pack - HATASIZ COROLLA HYBRID",
                   price_text="1.150.000 TL", url="https://www.sahibinden.com/ilan/x-1310352801/detay",
                   fields={"year": "2020", "km": "85.000", "city": "Konya", "listing_date": "Bugün"}, row_level=True),
        RawListing(source=ListingSource.ARABAM, source_listing_id="45794801", visibility=Visibility.ALERT_ONLY,
                   channel=Channel.WATCH_FOLDER, title="Renault Megane 1.3 TCe Touch EDC", price_text="1.095.000 TL",
                   fields={"year": "2020", "km": "92.400", "listing_date": "Dün"}, row_level=True),
    ]

    async def fake_prepare(raw: RawInput, *, workdir: Path, settings: Any) -> RowsPrepared:
        workdir.mkdir(parents=True, exist_ok=True)
        image = workdir / "01_ekran-01.jpg"
        image.write_bytes(shot.read_bytes())
        return RowsPrepared(raw=raw, workdir=workdir, images=[image], needs_extract=True, list_rows=rows)

    async def no_extract(*args: Any, **kwargs: Any) -> Any:
        raise AssertionError("a results page needs no EXTRACT")

    monkeypatch.setattr(pipeline_module, "prepare_input", fake_prepare)
    monkeypatch.setattr(pipeline, "_extract", no_extract)
    result = await pipeline.process_input(RawInput(files=[shot], channel=Channel.WATCH_FOLDER))
    assert len(result.listing_ids) == 2 and result.job_ids == []
    assert any(m.startswith("Bu ekrandaki 2 ilandan") for m in result.messages)
    today = now().date()
    for lid, expected in zip(result.listing_ids, (today, today - timedelta(days=1)), strict=True):
        listing = await repo.get_listing(ctx.db, lid)
        assert listing is not None and listing.visibility is Visibility.ALERT_ONLY
        assert not listing.extra.get("detail_known") and listing.listing_date == expected


async def test_listings_that_left_the_inventory_are_marked_and_come_back(
        server_ctx: tuple[AppContext, PhotoServer]) -> None:
    ctx, _server = server_ctx
    pipeline = _pipeline(ctx)
    url = "https://renewturkiye.com/ilan/r-40"
    ts = to_db(now())
    await ctx.db.execute("INSERT INTO source_url (source, url, lastmod, first_seen, last_seen) VALUES (?, ?, ?, ?, ?)",
                         ("renew", url, None, ts, ts))
    lid = await _store_only(ctx, _renew("R-40", extra={"baseline": True}))
    assert await pipeline.mark_removed_urls("renew", [url, "https://renewturkiye.com/ilan/yok"]) == [lid]
    listing = await repo.get_listing(ctx.db, lid)
    assert listing is not None and listing.extra.get("removed_at")
    assert await pipeline.stock_listing_ids() == []  # not part of the current stock
    assert await pipeline.mark_removed_urls("renew", [url]) == []  # already marked
    await pipeline.process_raw_listings([_renew("R-40")])  # seen online again
    listing = await repo.get_listing(ctx.db, lid)
    assert listing is not None and "removed_at" not in listing.extra


# --------------------------------------------------------------------------- user-sent corporate links


async def test_blocked_corporate_link_is_answered_in_turkish_without_a_request(
        server_ctx: tuple[AppContext, PhotoServer], monkeypatch: pytest.MonkeyPatch) -> None:
    ctx, _server = server_ctx
    pipeline = _pipeline(ctx)
    fetched: list[str] = []
    signal = blocking.BlockSignal(kind="just_a_moment", status=403)

    class ChallengedOtokoc:
        async def fetch_detail(self, client: Any, url: str) -> RawListing | None:
            fetched.append(url)
            raise blocking.SourceBlockedError("otokoc", url, signal)

    monkeypatch.setattr(pipeline_module, "build_source", lambda name, settings: ChallengedOtokoc())
    link = "https://www.otokocikinciel.com/ilan/toyota-corolla-1-8-hybrid-75261"
    first = await pipeline.process_input(RawInput(links=[link], channel=Channel.PANEL))
    assert fetched == [link] and first.listing_ids == []
    assert any("bot doğrulaması" in e and "sonrasına kadar istek gönderilmiyor" in e for e in first.errors)
    assert not any("SourceBlockedError" in e for e in first.errors)
    assert await blocking.blocked_until(ctx.db, "otokoc") is not None
    second = await pipeline.process_input(RawInput(links=[link], channel=Channel.PANEL))
    assert fetched == [link]  # back-off: not requested again
    assert any("bot doğrulaması" in e for e in second.errors)


# --------------------------------------------------------------------------- scheduler wiring


async def test_scheduler_polls_every_registered_source_and_schedules_stock_and_claude_jobs(
        server_ctx: tuple[AppContext, PhotoServer]) -> None:
    ctx, _server = server_ctx
    assert sched.SOURCE_NAMES == source_registry.SOURCE_NAMES
    scheduler = sched.build_scheduler(ctx)
    ids = {job.id for job in scheduler.get_jobs()}
    wanted = {f"source_{n}" for n in source_registry.SOURCE_NAMES if getattr(ctx.config.settings.sources, n, None)}
    assert wanted <= ids and {"stock", "claude_status"} <= ids


async def test_source_job_after_a_baseline_crawl_evaluates_the_old_stock_and_marks_removals(
        server_ctx: tuple[AppContext, PhotoServer], monkeypatch: pytest.MonkeyPatch) -> None:
    ctx, _server = server_ctx
    pipeline = _pipeline(ctx)
    pipeline.photos_enabled = False
    old = await _store_only(ctx, _renew("R-50", extra={"baseline": True}))  # stored by an older version
    gone_url = "https://renewturkiye.com/ilan/r-51"
    ts = to_db(now())
    await ctx.db.execute("INSERT INTO source_url (source, url, lastmod, first_seen, last_seen) VALUES (?, ?, ?, ?, ?)",
                         ("renew", gone_url, None, ts, ts))
    gone = await _store_only(ctx, _renew("R-51"))
    await pipeline.reevaluate(gone)

    async def fake_run(source: Any, *, db: Any, client: Any, sink: Any = None) -> SourceRunResult:
        return SourceRunResult(source=ListingSource.RENEW, discovered=1, fetched=1, baseline=True,
                               listings=[_renew("R-52", extra={"baseline": True})], removed=[gone_url])

    monkeypatch.setattr(sched, "run_source", fake_run)
    # U27: Renew is switched off in settings.yaml (only sahibinden + arabam); the adapter code stays
    # and still works when the source is switched on
    sources = ctx.config.settings.sources
    actions.replace_config(ctx, settings=ctx.config.settings.model_copy(update={"sources": sources.model_copy(
        update={"renew": sources.renew.model_copy(update={"enabled": True})})}))
    assert await sched.source_job(ctx, "otoshops") is None  # a switched-off source never runs
    summary = await sched.source_job(ctx, "renew")
    assert summary is not None and summary["baseline"] is True and summary["removed"] == 1
    assert summary["stock"]["evaluated"] == 1  # the older listing got its quiet verdict
    old_eval = await repo.latest_evaluation(ctx.db, old)
    assert old_eval is not None and is_current_stock(old_eval)
    gone_listing = await repo.get_listing(ctx.db, gone)
    assert gone_listing is not None and gone_listing.extra.get("removed_at")


async def test_stock_job_is_quiet_and_skips_photos_while_paused(server_ctx: tuple[AppContext, PhotoServer]) -> None:
    ctx, server = server_ctx
    server.add(RENEW_PHOTO_1, _jpeg())
    lid = await _store_only(ctx, _renew("R-60", extra={"baseline": True, "photos": [RENEW_PHOTO_1]}))
    await actions.set_paused(ctx.db, True)
    result = await sched.stock_job(ctx)
    assert result is not None and result["evaluated"] == 1 and result["photos_queued"] == 0
    await _pipeline(ctx).drain_photos(timeout=5)
    assert server.seen == []  # '/duraklat': no photo requests
    await actions.set_paused(ctx.db, False)
    again = await sched.stock_job(ctx)  # nothing left to evaluate; the missing photos are queued now
    assert again is not None and again["evaluated"] == 0 and again["photos_queued"] == 1
    assert await _pipeline(ctx).drain_photos(timeout=10)
    assert [r["path"] for r in await _photo_rows(ctx, lid) if r["kind"] == ATT_PHOTO] == [f"foto/{lid}/01.jpg"]


async def test_claude_status_is_logged_once_per_change(server_ctx: tuple[AppContext, PhotoServer],
                                                       monkeypatch: pytest.MonkeyPatch, tmp_path: Path,
                                                       caplog: pytest.LogCaptureFixture) -> None:
    ctx, _server = server_ctx
    caplog.set_level("INFO", logger="kelepir.app.scheduler")
    monkeypatch.setattr(claude_cli, "discover_binary", lambda settings, **kw: None)
    assert await sched.claude_status_job(ctx) == "missing"
    assert await sched.claude_status_job(ctx) == "missing"
    missing = [r for r in caplog.records if "claude binary not found" in r.getMessage()]
    assert len(missing) == 1 and missing[0].levelname == "WARNING"  # logged once, not every 10 minutes
    exe = tmp_path / ".vscode" / "extensions" / "anthropic.claude-code-2.1.340-win32-x64" / "resources" / "claude.exe"
    monkeypatch.setattr(claude_cli, "discover_binary", lambda settings, **kw: exe)
    assert await sched.claude_status_job(ctx) == "ok"
    assert any("works with VS Code closed" in r.getMessage() for r in caplog.records)
    await repo.set_state(ctx.db, claude_cli.STATE_CREDENTIAL_EXPIRES, to_db(now() - timedelta(hours=1)))
    assert await sched.claude_status_job(ctx) == "expired"
    assert any("claude login expired" in r.getMessage() and r.levelname == "WARNING" for r in caplog.records)
    _pipeline(ctx).claude_binary = ["python", "fake_claude.py"]
    assert await sched.claude_status_job(ctx) == "override"


# --------------------------------------------------------------------------- report


def test_rapor_html_links_the_listing_page(settings: Any) -> None:
    listing = Listing(id=3, source=ListingSource.SAHIBINDEN, source_listing_id="1287654321",
                      url="https://www.sahibinden.com/ilan/1287654321", visibility=Visibility.USER_SUBMITTED,
                      make="Toyota", model="Corolla", model_year=2020,
                      price=PriceInfo(raw="1.199.000 TL", status="nakit", amount=1_199_000, cash=1_199_000))
    html = report_html(listing, None, settings=settings)
    assert ("<a href='https://www.sahibinden.com/ilan/1287654321' rel='noopener noreferrer'>" in html)
    odd = listing.model_copy(update={"url": "javascript:alert(1)"})
    assert "<a href='javascript" not in report_html(odd, None, settings=settings)


def test_no_photo_placeholder_is_never_stored() -> None:
    """2026-12-01: sahibinden/arabam 'fotoğraf yok' placeholders stood in as the photo of several listings."""
    import io

    from PIL import Image, ImageDraw

    from kelepir.app.photos import encode_photo

    placeholder = Image.new("RGB", (400, 300), (255, 255, 255))
    draw = ImageDraw.Draw(placeholder)
    draw.rounded_rectangle((150, 110, 250, 190), radius=10, fill=(222, 222, 222))
    draw.ellipse((178, 128, 222, 172), outline=(255, 255, 255), width=8)
    buffer = io.BytesIO()
    placeholder.save(buffer, format="JPEG")
    with pytest.raises(ValueError, match="fotoğraf yok"):
        encode_photo(buffer.getvalue())
    # a real-looking photo (colour, detail) still passes
    photo = Image.new("RGB", (400, 300), (40, 90, 160))
    ImageDraw.Draw(photo).rectangle((60, 150, 340, 260), fill=(200, 200, 205))
    for x in range(0, 400, 16):
        ImageDraw.Draw(photo).line((x, 0, 400 - x, 300), fill=(x % 255, 120, 60), width=3)
    buffer = io.BytesIO()
    photo.save(buffer, format="JPEG")
    full, thumb = encode_photo(buffer.getvalue())
    assert full and thumb
