"""CLI (round 2c, 2026-11-30): 'stok-degerlendir', 'kaynak-tara' with a baseline crawl, source
choices from the registry. Real config + temp data dir (tmp_env), mock HTTP (no network)."""

from __future__ import annotations

import io
from pathlib import Path
from typing import Any

import httpx
import pytest
from helpers_ui import FakePipeline
from helpers_valuation import write_inline_xlsx
from PIL import Image

from kelepir import cli
from kelepir.app import main as app_main
from kelepir.app.pipeline import Pipeline, is_current_stock
from kelepir.core.context import AppContext
from kelepir.core.enums import Channel, ListingSource, Visibility
from kelepir.core.models import RawListing
from kelepir.db import repo
from kelepir.net.http import make_async_client
from kelepir.sources import base as sources_base
from kelepir.sources import registry as source_registry
from kelepir.valuation import tsb

PHOTO = "https://cdn.zugo.live/renew/c-1/1.jpg"


def _jpeg() -> bytes:
    buffer = io.BytesIO()
    Image.new("RGB", (1024, 768), "olive").save(buffer, format="JPEG")
    return buffer.getvalue()


def _renew(listing_id: str, *, extra: dict[str, Any] | None = None) -> RawListing:
    return RawListing(
        source=ListingSource.RENEW, source_listing_id=listing_id, visibility=Visibility.FULL_INVENTORY,
        channel=Channel.CORPORATE, title="Toyota Corolla 1.8 Hybrid Dream 2020", price_text="1.050.000 TL",
        description="Kaput orijinal, tavan orijinal. Ağır hasar kaydı yoktur.",
        fields={"make": "Toyota", "model": "Corolla", "version": "1.8 Hybrid Dream", "year": "2020", "km": "90000",
                "gearbox": "Otomatik", "fuel": "Hibrit", "heavy_damage": "Hayır", "city": "Konya", "body": "Sedan"},
        extra={"source_url": f"https://renewturkiye.com/ilan/{listing_id.lower()}", **(extra or {})},
    )


class Harness:
    """Context factory over the temp data dir with a mock photo server; seeds once."""

    def __init__(self, tmp_path: Path, seed: list[RawListing]) -> None:
        self.tmp_path = tmp_path
        self.seed = list(seed)
        self.seen: list[str] = []
        self.listing_ids: list[int] = []

    def handler(self, request: httpx.Request) -> httpx.Response:
        self.seen.append(str(request.url))
        if str(request.url) == PHOTO:
            return httpx.Response(200, headers={"content-type": "image/jpeg"}, content=_jpeg())
        return httpx.Response(404, headers={"content-type": "text/plain"}, content=b"yok")

    async def factory(self) -> AppContext:
        ctx = await app_main.build_context()
        await ctx.http.aclose()
        ctx.http = make_async_client(None, transport_inner=httpx.MockTransport(self.handler), min_interval_s=0)
        if self.seed:
            await tsb.import_xlsx(ctx.db, write_inline_xlsx(self.tmp_path / "202611R3.xlsx"))
            pipeline = ctx.pipeline
            assert isinstance(pipeline, Pipeline)
            for rl in self.seed:  # stored the way older versions stored a baseline crawl
                listing_id, _norm = await pipeline._ingest(rl, user_sent=False, has_report=False)
                self.listing_ids.append(listing_id)
            self.seed = []
        return ctx


async def _evaluations(listing_ids: list[int]) -> list[Any]:
    ctx = await app_main.build_context()
    try:
        return [await repo.latest_evaluation(ctx.db, lid) for lid in listing_ids]
    finally:
        await app_main.close_context(ctx)


async def _photo_paths(listing_id: int) -> list[str]:
    ctx = await app_main.build_context()
    try:
        return [a["path"] for a in await repo.list_attachments(ctx.db, listing_id) if a["kind"] == "photo"]
    finally:
        await app_main.close_context(ctx)


def test_parser_takes_sources_from_the_registry() -> None:
    parser = cli.build_parser()
    assert cli.corporate_sources() == source_registry.SOURCE_NAMES
    args = parser.parse_args(["stok-degerlendir", "--kaynak", "otokoc", "--limit", "5", "--fotografsiz"])
    assert (args.kaynak, args.limit, args.fotografsiz) == ("otokoc", 5, True)
    assert parser.parse_args(["kaynak-tara", "renew", "--fotografsiz"]).fotografsiz is True
    for bad in (["stok-degerlendir", "--kaynak", "sahibinden"], ["kaynak-tara", "arabam"]):
        with pytest.raises(SystemExit):
            parser.parse_args(bad)


async def test_stok_degerlendir_evaluates_quietly_once_with_progress(
        tmp_env: dict[str, str], tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    harness = Harness(tmp_path, [_renew("C-1", extra={"baseline": True, "photos": [PHOTO]}),
                                 _renew("C-2", extra={"baseline": True})])
    code = await _run_cli(["stok-degerlendir"], harness)
    out = capsys.readouterr().out
    assert code == 0, out
    assert "Değerlendirilen: 1/2 ilan…" in out and "Değerlendirilen: 2/2 ilan…" in out
    assert "Mevcut stok: 2 ilan sessizce değerlendirildi (bildirim yok)" in out
    assert "Fotoğraflar indiriliyor (1 ilan" in out and harness.seen == [PHOTO]
    evaluations = await _evaluations(harness.listing_ids)
    assert all(e is not None and is_current_stock(e) for e in evaluations)
    assert await _photo_paths(harness.listing_ids[0]) == [f"foto/{harness.listing_ids[0]}/01.jpg"]
    code = await _run_cli(["stok-degerlendir"], harness)  # idempotent
    out = capsys.readouterr().out
    assert code == 0 and "değerlendirilmemiş kurumsal ilan yok" in out and harness.seen == [PHOTO]


async def test_stok_degerlendir_without_photos_and_per_source(
        tmp_env: dict[str, str], tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    harness = Harness(tmp_path, [_renew("C-3", extra={"baseline": True, "photos": [PHOTO]})])
    assert await _run_cli(["stok-degerlendir", "--kaynak", "toyota", "--fotografsiz"], harness) == 0
    assert "değerlendirilmemiş kurumsal ilan yok" in capsys.readouterr().out  # the Renew row is not Toyota
    assert await _run_cli(["stok-degerlendir", "--kaynak", "renew", "--fotografsiz"], harness) == 0
    out = capsys.readouterr().out
    assert "Mevcut stok (renew)" in out and "1 ilan sessizce değerlendirildi" in out
    assert harness.seen == [] and "Fotoğraflar" not in out


async def test_stok_degerlendir_hepsi_reevaluates_every_listing_quietly_and_idempotently(
        tmp_env: dict[str, str], tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert cli.build_parser().parse_args(["stok-degerlendir", "--hepsi"]).hepsi is True
    harness = Harness(tmp_path, [_renew("C-6", extra={"baseline": True, "photos": [PHOTO]}), _renew("C-7")])
    code = await _run_cli(["stok-degerlendir", "--hepsi"], harness)
    out = capsys.readouterr().out
    assert code == 0, out
    # U24: the AI decision of every shown, detail-known listing without one is queued (lane A, throttled)
    assert ("Tüm ilanlar güncel kurallarla yeniden değerlendiriliyor (Telegram yok; AI kararı olmayanlar AI "
            "kuyruğuna alınıyor)…") in out
    assert "Yeniden değerlendirilen: 1/2 ilan…" in out and "Yeniden değerlendirilen: 2/2 ilan…" in out
    assert ("sessizce yeniden değerlendirildi (bildirim yok): 2 ilan; 2 ilanın kararı değişti, "
            "0 ilan zaten günceldi") in out
    assert "2 ilanın AI kararı kuyruğa alındı" in out
    ctx = await app_main.build_context()
    try:
        jobs = await ctx.db.fetchall("SELECT lane, kind FROM job ORDER BY id")
    finally:
        await app_main.close_context(ctx)
    assert [(j["lane"], j["kind"]) for j in jobs] == [("A", "analyze"), ("A", "analyze")]
    assert harness.seen == [] and "Fotoğraflar" not in out  # no photo download
    stock, other = await _evaluations(harness.listing_ids)
    assert stock is not None and is_current_stock(stock) and other is not None and not is_current_stock(other)
    code = await _run_cli(["stok-degerlendir", "--hepsi", "--kaynak", "renew"], harness)  # idempotent
    out = capsys.readouterr().out
    assert code == 0 and "Tüm ilanlar (renew)" in out and "0 ilanın kararı değişti, 2 ilan zaten günceldi" in out
    assert [e.id for e in await _evaluations(harness.listing_ids) if e is not None] == [stock.id, other.id]


def test_stok_degerlendir_needs_the_pipeline(tmp_env: dict[str, str], capsys: pytest.CaptureFixture[str]) -> None:
    async def factory() -> AppContext:
        ctx = await app_main.build_context()
        ctx.pipeline = FakePipeline()  # type: ignore[assignment]
        return ctx

    assert cli.main(["stok-degerlendir"], context_factory=factory) == 2
    assert "İşlem hattı henüz hazır değil" in capsys.readouterr().err
    assert cli.main(["stok-degerlendir", "--hepsi"], context_factory=factory) == 2
    assert "İşlem hattı henüz hazır değil" in capsys.readouterr().err


async def test_kaynak_tara_baseline_crawl_gives_quiet_stock_verdicts(
        tmp_env: dict[str, str], tmp_path: Path, capsys: pytest.CaptureFixture[str],
        monkeypatch: pytest.MonkeyPatch) -> None:
    harness = Harness(tmp_path, [_renew("C-4", extra={"baseline": True})])  # stored by an older version

    async def fake_run(source: Any, *, db: Any, client: Any, sink: Any = None) -> sources_base.SourceRunResult:
        return sources_base.SourceRunResult(source=ListingSource.RENEW, discovered=1, fetched=1, baseline=True,
                                            listings=[_renew("C-5", extra={"baseline": True, "photos": [PHOTO]})])

    monkeypatch.setattr(sources_base, "run_source", fake_run)
    assert await _run_cli(["kaynak-tara", "renew", "--fotografsiz"], harness) == 0
    out = capsys.readouterr().out
    assert "ilk tarama = mevcut stok" in out and "mevcut stok ilanı sessizce değerlendirildi" in out
    assert "Mevcut stok: 1 ilan sessizce değerlendirildi" in out  # the older stored listing
    assert harness.seen == []  # --fotografsiz
    [old] = await _evaluations(harness.listing_ids)
    assert old is not None and is_current_stock(old)


def test_durum_prints_when_each_input_last_delivered(tmp_env: dict[str, str],
                                                    capsys: pytest.CaptureFixture[str]) -> None:
    cli.main(["durum"])
    out = capsys.readouterr().out
    assert "Girdiler (en son ne zaman bir şey geldi):" in out
    assert "İzlenen klasör" in out and "Kaynak renew" in out


async def _run_cli(argv: list[str], harness: Harness) -> int:
    """cli.main runs asyncio.run itself: call it in a worker thread from this async test."""
    import asyncio

    return await asyncio.to_thread(cli.main, argv, context_factory=harness.factory)
