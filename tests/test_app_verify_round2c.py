"""VERIFY round 2c (2026-11-30): regression tests for the integration seams the verifier fixed after
the seven round-2c owners (RULES, DATA, EXTRACT, PIPE, SOURCES, UI, DOCS).

- result-page rows (extension 'LİSTE SATIRLARI') get make/model from their own URL slug words when
  the row title leaves them out (sahibinden hides the Marka/Seri columns of a filtered search);
- corporate crawls hand their listings to the pipeline during the run (``run_source(sink=)``) and
  refresh ``last_seen`` of the cars still listed (comps window, chart);
- ``sources.<name>.first_run_max_details`` is a real setting;
- 'Mevcut stok' / digests also treat quiet ``current_stock`` evaluations as stock; 'Son 15 gün'
  leaves out first-crawl stock without a listing date;
- a report sent later is read (report EXTRACT) before the re-evaluation;
- the Renew report text for ANALYZE is the scrubbed layout text;
- the app starts the once-a-day KVKK retention pass; CLI/ui texts.

Real YAML config, temp data dir (tmp_env), fake claude, mock HTTP; no network, never data/.
"""

from __future__ import annotations

import asyncio
import json
import shutil
import socket
import sys
from datetime import date, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from helpers_ai import sample_extract_output, sample_report_extract_output, write_json
from helpers_valuation import write_inline_xlsx
from pydantic import ValidationError

from kelepir import cli
from kelepir.app import main as app_main
from kelepir.app import pipeline as pipeline_module
from kelepir.app import scheduler as sched
from kelepir.app.pipeline import Pipeline, is_current_stock
from kelepir.config.loader import load_all
from kelepir.config.settings import CorporateSourceSection, Secrets
from kelepir.core.context import AppContext
from kelepir.core.enums import Category, Channel, FactSource, ListingSource, Visibility
from kelepir.core.errors import KelepirError
from kelepir.core.models import RawInput, RawListing
from kelepir.core.timeutil import now
from kelepir.db import repo
from kelepir.ingest.capture import MARK_LIST, MARK_PAGE, capture_raw_input, list_raw_listings, parse_page_text
from kelepir.net.http import make_async_client
from kelepir.normalize.generation import identity_from_text
from kelepir.normalize.keywords import compile_keywords
from kelepir.normalize.listing import normalize_listing, slug_identity
from kelepir.notify import digests
from kelepir.notify.queries import ListFilter, listing_page, rows_for
from kelepir.ops.backup import STATE_STARTUP_CLEANUP
from kelepir.sources import base as sources_base
from kelepir.sources import blocking
from kelepir.sources.base import FIRST_RUN_BUDGET, SourceRunResult
from kelepir.sources.renew import RenewSource
from kelepir.ui.app import check_bind_host
from kelepir.valuation import tsb

GOLDEN = Path(__file__).resolve().parents[1] / "samples" / "golden" / "artifacts"
LIST_URL = "https://www.sahibinden.com/otomobil-toyota-corolla?date=15days&pagingOffset=0"
ROW_HYBRID = ("https://www.sahibinden.com/ilan/vasita-otomobil-toyota-corolla-1-8-hybrid-flame-x-pack-1310352801/detay"
              " | 1.8 Hybrid Flame X-Pack - SAHİBİNDEN HATASIZ | 1.150.000 TL | 2020 | 85.000 km | Beyaz | "
              "Konya / Selçuklu | 29 Kasım 2026 | -")
ROW_MDS = ("https://www.sahibinden.com/ilan/vasita-otomobil-toyota-corolla-1-6-vision-1310352802/detay"
           " | 1.6 Vision - Galeriden temiz Multidrive S | 985.000 TL | 2019 | 92.500 km | Gri | Konya / Meram | "
           "29 Kasım 2026 | -")
COROLLA_TEXT = """SAHİBİNDEN 2020 COROLLA 1.6 VISION MULTIDRIVE S
1.050.000 TL
Konya / Selçuklu
Marka\tToyota
Seri\tCorolla
Model\t1.6 Vision Multidrive S
Yıl\t2020
Yakıt Tipi\tBenzin
Vites\tOtomatik
KM\t70.000
Kasa Tipi\tSedan
Ağır Hasar Kayıtlı\tHayır
Kimden\tSahibinden
Açıklama
Kaput orijinal, tavan orijinal. LPG yoktur.
"""

ROUTER_FAKE = r'''
import json, sys
log, listing_out, report_out = sys.argv[1:4]
stdin = sys.stdin.buffer.read().decode("utf-8", "replace")
is_report = "GÖREV: EXTRACT (ekspertiz raporu" in stdin
with open(log, "a", encoding="utf-8") as fh:
    fh.write(json.dumps({"report": is_report}) + "\n")
base = {"type": "result", "subtype": "success", "is_error": False, "num_turns": 2, "duration_ms": 5,
        "usage": {"input_tokens": 10, "output_tokens": 5}, "total_cost_usd": 0.0, "permission_denials": []}
with open(report_out if is_report else listing_out, encoding="utf-8") as fh:
    base["structured_output"] = json.load(fh)
sys.stdout.buffer.write(json.dumps(base, ensure_ascii=False).encode("utf-8"))
'''


def _list_page(rows: list[str]) -> str:
    return "\n".join([
        f"URL: {LIST_URL}", "Başlık: Toyota Corolla - Son 15 gün", "Yakalama zamanı: 2026-11-30T03:15:00+03:00",
        "Kullanıcı notu: -", "Site: sahibinden", "İlan no: -", "Sayfa türü: liste", "",
        MARK_PAGE, "Toyota Corolla aramanızda 2 ilan bulundu.", "",
        MARK_LIST, "# url | başlık | fiyat | yıl | km | renk | il / ilçe | ilan tarihi | kimden", *rows,
    ]) + "\n"


def _pipeline(ctx: AppContext) -> Pipeline:
    assert isinstance(ctx.pipeline, Pipeline)
    return ctx.pipeline


def _renew(listing_id: str, *, extra: dict[str, Any] | None = None) -> RawListing:
    return RawListing(
        source=ListingSource.RENEW, source_listing_id=listing_id, visibility=Visibility.FULL_INVENTORY,
        channel=Channel.CORPORATE, title="Toyota Corolla 1.8 Hybrid Dream 2020", price_text="1.050.000 TL",
        description="Kaput orijinal, tavan orijinal. Ağır hasar kaydı yoktur.",
        fields={"make": "Toyota", "model": "Corolla", "version": "1.8 Hybrid Dream", "year": "2020", "km": "90000",
                "gearbox": "Otomatik", "fuel": "Hibrit", "heavy_damage": "Hayır", "city": "Konya", "body": "Sedan"},
        extra={"source_url": f"https://renewturkiye.com/ilan/{listing_id.lower()}", **(extra or {})},
    )


@pytest.fixture
async def ctx(tmp_env: dict[str, str]) -> Any:
    context = await app_main.build_context()
    try:
        yield context
    finally:
        await app_main.close_context(context)


# --------------------------------------------------------------------------- slug make/model


def test_identity_from_text_reads_make_and_model_of_slug_words(tmp_env: dict[str, str]) -> None:
    catalog = load_all().models
    assert identity_from_text("toyota corolla 1.8 hybrid flame x pack", catalog) == ("Toyota", "Corolla")
    assert identity_from_text("renault megane 1.3 tce touch temiz edc", catalog) == ("Renault", "Megane")
    make, model = identity_from_text("toyota corolla cross 1.8 hybrid flame", catalog)
    assert make == "Toyota" and model != "Corolla"  # 'Corolla Cross' is not a Corolla
    assert identity_from_text("hatasiz temiz bakimli", catalog) == (None, None)
    assert identity_from_text(None, catalog) == (None, None)


def test_result_page_rows_get_make_model_and_family_from_their_url(tmp_env: dict[str, str]) -> None:
    cfg = load_all()
    engine = compile_keywords(cfg.keywords)
    page = parse_page_text(_list_page([ROW_HYBRID, ROW_MDS]))
    assert page is not None
    rows = list_raw_listings(page)
    assert [r.extra.get("slug_words", [])[:2] for r in rows] == [["toyota", "corolla"], ["toyota", "corolla"]]
    listings = [normalize_listing(r, catalog=cfg.models, engine=engine, settings=cfg.settings,
                                  current_year=2026).listing for r in rows]
    assert [(lst.make, lst.model) for lst in listings] == [("Toyota", "Corolla"), ("Toyota", "Corolla")]
    assert all((lst.family_key or "").startswith("corolla_e210") for lst in listings), [lst.family_key for lst in listings]
    # A title naming another make wins over the slug; a listing with its own make keeps it.
    renault_title = rows[0].model_copy(update={"title": "Renault Clio 1.0 TCe X-Tronic"})
    assert slug_identity(renault_title, renault_title.title, None, None, cfg.models) == (None, None)
    assert slug_identity(rows[0], rows[0].title, "Honda", None, cfg.models) == ("Honda", None)
    plain = rows[0].model_copy(update={"extra": {}})
    assert slug_identity(plain, plain.title, None, None, cfg.models) == (None, None)


async def test_result_page_capture_rows_get_a_row_level_price_verdict(ctx: AppContext, tmp_path: Path) -> None:
    await tsb.import_xlsx(ctx.db, write_inline_xlsx(tmp_path / "202611R3.xlsx"))
    folder = tmp_path / "gelen" / "20261130-031500_sahibinden"
    folder.mkdir(parents=True)
    (folder / "sayfa.txt").write_text(_list_page([ROW_HYBRID, ROW_MDS]), encoding="utf-8")
    raw = capture_raw_input(folder, sorted(folder.iterdir()), meta=None, received_at=now())
    result = await _pipeline(ctx).process_input(raw)
    assert len(result.listing_ids) == 2 and not result.job_ids  # row level: no claude, no deep job
    for listing_id in result.listing_ids:
        listing = await repo.get_listing(ctx.db, listing_id)
        evaluation = await repo.latest_evaluation(ctx.db, listing_id)
        assert listing is not None and listing.make == "Toyota" and (listing.family_key or "").startswith("corolla")
        assert evaluation is not None and evaluation.category is not None
        assert not any(r.code == "adil_deger_yok" for r in evaluation.reasons), evaluation.reasons
    mds = await repo.find_listing(ctx.db, "sahibinden", "1310352802")
    assert mds is not None
    mds_eval = await repo.latest_evaluation(ctx.db, mds.id or 0)
    assert mds_eval is not None and mds_eval.scores.r is not None and mds_eval.scores.r < -0.10
    assert mds_eval.category is Category.ARA  # row 5: 'ilanı aç, ekran görüntüsü at'


# --------------------------------------------------------------------------- crawls: sink + last_seen


async def test_source_job_hands_listings_over_during_the_run_and_touches_listed_ones(
        ctx: AppContext, monkeypatch: pytest.MonkeyPatch) -> None:
    pipeline = _pipeline(ctx)
    pipeline.photos_enabled = False
    old_id, _norm = await pipeline._ingest(_renew("R-80").model_copy(update={"observed_at": now() - timedelta(days=40)}),
                                           user_sent=False, has_report=False)
    before = await repo.get_listing(ctx.db, old_id)
    assert before is not None and before.last_seen is not None and before.last_seen < now() - timedelta(days=30)
    seen_sink: list[Any] = []

    async def fake_run(source: Any, *, db: Any, client: Any, sink: Any = None) -> SourceRunResult:
        seen_sink.append(sink)
        assert sink is not None
        await sink([_renew("R-81", extra={"baseline": True})])  # delivered during the run
        return SourceRunResult(source=ListingSource.RENEW, discovered=2, fetched=1, baseline=True, initial=True,
                               delivered=1, listed_listing_ids=[old_id])

    monkeypatch.setattr(sched, "run_source", fake_run)
    from kelepir.notify import actions  # U27: Renew is off in settings.yaml; the adapter is exercised switched on

    sources = ctx.config.settings.sources
    actions.replace_config(ctx, settings=ctx.config.settings.model_copy(update={"sources": sources.model_copy(
        update={"renew": sources.renew.model_copy(update={"enabled": True})})}))
    summary = await sched.source_job(ctx, "renew")
    assert summary is not None and summary["listings"] == 1 and summary["baseline"] is True
    assert any("1 ilan kaydedildi" in m for m in summary["messages"])
    new = await repo.find_listing(ctx.db, "renew", "R-81")
    assert new is not None
    assert is_current_stock(await repo.latest_evaluation(ctx.db, new.id or 0))  # quiet 'Mevcut stok' verdict
    after = await repo.get_listing(ctx.db, old_id)
    assert after is not None and after.last_seen is not None and after.last_seen > now() - timedelta(minutes=5)


async def test_touch_listings_seen_moves_last_seen_forward_only(ctx: AppContext) -> None:
    listing_id, _norm = await _pipeline(ctx)._ingest(_renew("R-82"), user_sent=False, has_report=False)
    future = now() + timedelta(days=2)
    assert await repo.touch_listings_seen(ctx.db, [listing_id], at=future) == 1
    assert await repo.touch_listings_seen(ctx.db, [listing_id], at=now()) == 0  # never moved back
    stored = await repo.get_listing(ctx.db, listing_id)
    assert stored is not None and stored.last_seen is not None and stored.last_seen.date() == future.date()
    assert await repo.touch_listings_seen(ctx.db, []) == 0


async def test_kaynak_tara_uses_the_sink_and_counts_listed_urls(
        tmp_env: dict[str, str], monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    async def fake_run(source: Any, *, db: Any, client: Any, sink: Any = None) -> SourceRunResult:
        assert sink is not None
        await sink([_renew("R-90", extra={"baseline": True})])
        return SourceRunResult(source=ListingSource.RENEW, discovered=84, fetched=49, baseline=True, initial=True,
                               initial_done=False, delivered=1)

    async def factory() -> AppContext:
        context = await app_main.build_context()
        _pipeline(context).photos_enabled = False
        return context

    monkeypatch.setattr(sources_base, "run_source", fake_run)
    code = await asyncio.to_thread(cli.main, ["kaynak-tara", "renew", "--fotografsiz"], context_factory=factory)
    out = capsys.readouterr().out
    assert code == 0, out
    assert "renew: 84 ilan listelendi, 49 detay okundu (ilk tarama = mevcut stok" in out
    assert "yeni/değişen" not in out
    assert "Mevcut stok alınıyor; kalan stok sonraki taramalarda okunacak." in out
    assert "1 ilan kaydedildi, 1 mevcut stok ilanı sessizce değerlendirildi" in out  # printed by the sink


# --------------------------------------------------------------------------- settings


def test_first_run_max_details_is_a_setting(tmp_env: dict[str, str]) -> None:
    section = CorporateSourceSection(sitemap_url="https://renewturkiye.com/sitemap.xml", first_run_max_details=50)
    assert RenewSource(section).detail_budget(True) == 50 and RenewSource(section).detail_budget(False) == 20
    default = CorporateSourceSection(sitemap_url="https://renewturkiye.com/sitemap.xml")
    assert default.first_run_max_details is None and RenewSource(default).detail_budget(True) == FIRST_RUN_BUDGET
    regular_only = CorporateSourceSection(sitemap_url="https://renewturkiye.com/sitemap.xml", first_run_max_details=0)
    assert RenewSource(regular_only).detail_budget(True) == 20
    with pytest.raises(ValidationError):
        CorporateSourceSection(sitemap_url="https://renewturkiye.com/sitemap.xml", first_run_max_details=-1)
    assert load_all().settings.sources.renew.first_run_max_details is None  # the repo settings.yaml loads


# --------------------------------------------------------------------------- panel views


async def test_stock_view_and_digests_treat_quiet_stock_evaluations_as_stock(ctx: AppContext) -> None:
    pipeline = _pipeline(ctx)
    listing_id, _norm = await pipeline._ingest(_renew("R-100"), user_sent=False, has_report=False)  # not baseline
    res = await pipeline._evaluate(listing_id, quiet=True)  # e.g. stored by an older version, evaluated later
    assert res is not None and is_current_stock(res[1]) and res[1].category is not None
    stock = await listing_page(ctx.db, ListFilter(view="stok"))
    new = await listing_page(ctx.db, ListFilter(view="yeni"))
    assert listing_id in [r.listing.id for r in stock.rows]
    assert listing_id not in [r.listing.id for r in new.rows]
    [row] = await rows_for(ctx.db, [listing_id])
    assert digests._is_stock(row)


async def test_son_15_gun_leaves_out_first_crawl_stock_without_a_listing_date(ctx: AppContext) -> None:
    pipeline = _pipeline(ctx)
    today = now().date()
    stock_undated, _ = await pipeline._ingest(_renew("R-110", extra={"baseline": True}), user_sent=False,
                                              has_report=False)
    stock_dated, _ = await pipeline._ingest(
        _renew("R-111", extra={"baseline": True}).model_copy(
            update={"fields": {**_renew("R-111").fields, "listing_date": (today - timedelta(days=3)).isoformat()}}),
        user_sent=False, has_report=False)
    fresh, _ = await pipeline._ingest(_renew("R-112"), user_sent=False, has_report=False)
    old, _ = await pipeline._ingest(_renew("R-113").model_copy(update={"observed_at": now() - timedelta(days=30)}),
                                    user_sent=False, has_report=False)
    for listing_id in (stock_undated, stock_dated, fresh, old):
        await pipeline._evaluate(listing_id)
    dated = await repo.get_listing(ctx.db, stock_dated)
    assert dated is not None and dated.listing_date == today - timedelta(days=3)
    recent = {r.listing.id for r in (await listing_page(ctx.db, ListFilter(days=15))).rows}
    assert stock_dated in recent and fresh in recent
    assert stock_undated not in recent and old not in recent
    everything = {r.listing.id for r in (await listing_page(ctx.db, ListFilter())).rows}
    assert {stock_undated, stock_dated, fresh, old} <= everything


# --------------------------------------------------------------------------- reports


def _router(tmp_path: Path, report: dict[str, Any]) -> tuple[list[str], Path]:
    script = tmp_path / "router_fake.py"
    script.write_text(ROUTER_FAKE, encoding="utf-8")
    log = tmp_path / "calls.jsonl"
    listing_out = write_json(tmp_path / "listing.json", sample_extract_output())
    report_out = write_json(tmp_path / "report.json", report)
    return [sys.executable, str(script), str(log), str(listing_out), str(report_out)], log


async def test_a_report_sent_later_is_read_before_the_re_evaluation(tmp_env: dict[str, str], tmp_path: Path) -> None:
    src = GOLDEN / "030" / "ekspertiz.pdf"
    if not src.is_file():
        pytest.skip("golden artifact 030 missing")
    report_out = sample_report_extract_output()
    report_out["hasar"] = [{"parca": "hood", "durum": "painted", "mikron": 260, "kaynak": "ekspertiz", "guven": 0.95,
                            "kanit": "rapor s.1: Motor kaputu: Boyalı", "not": None}]
    binary, log = _router(tmp_path, report_out)
    context = await app_main.build_context(claude_binary=binary)
    try:
        pipeline = _pipeline(context)
        await tsb.import_xlsx(context.db, write_inline_xlsx(tmp_path / "202611R3.xlsx"))
        first = await pipeline.process_input(RawInput(text=COROLLA_TEXT, channel=Channel.CLI), deep=False)
        listing_id = first.listing_ids[0]
        report = tmp_path / "ekspertiz-1.pdf"
        shutil.copy2(src, report)
        result = await pipeline.process_input(RawInput(listing_id=listing_id, files=[report], channel=Channel.PANEL),
                                              deep=False)
        calls = [json.loads(line) for line in log.read_text(encoding="utf-8").splitlines() if line.strip()]
        assert [c["report"] for c in calls] == [True]  # one report EXTRACT at stage 1
        assert any("ekspertiz raporu okundu" in m for m in result.messages)
        facts = await repo.get_facts(context.db, listing_id)
        hood = [f for f in facts if f.field == "damage.hood" and f.source is FactSource.REPORT]
        assert hood and hood[0].value["status"] == "painted"
        evaluation = await repo.latest_evaluation(context.db, listing_id)
        assert evaluation is not None and evaluation.category is Category.ALINMAZ  # the report's painted hood
    finally:
        await app_main.close_context(context)


async def test_corporate_report_text_for_analyze_is_scrubbed_layout_text(
        ctx: AppContext, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import pymupdf  # installed; the app's PDF reader

    pdf_path = tmp_path / "rapor.pdf"
    doc = pymupdf.open()
    page = doc.new_page()
    page.insert_text((72, 72), "OTO EKSPERTIZ RAPORU\nPlaka: 42 ABC 123\nSase No: VF1RJA00012345678\n"
                               "Motor Kaputu: Orijinal\nTavan: Orijinal", fontsize=11)
    doc.save(pdf_path)
    doc.close()

    class FakeRenew:
        async def download_document(self, client: Any, url: str, raw_dir: Path) -> Path:
            raw_dir.mkdir(parents=True, exist_ok=True)
            target = raw_dir / "ekspertiz.pdf"
            shutil.copy2(pdf_path, target)
            return target

    monkeypatch.setattr(pipeline_module, "build_source", lambda name, settings: FakeRenew())
    pipeline = _pipeline(ctx)
    listing_id, _ = await pipeline._ingest(_renew("R-120", extra={"ekspertiz_url": "https://cdn.zugo.live/r.pdf"}),
                                           user_sent=False, has_report=False)
    listing = await repo.get_listing(ctx.db, listing_id)
    assert listing is not None
    material = await pipeline._material(listing)
    assert material.has_report and material.texts
    text = material.texts[-1]
    assert "Motor Kaputu" in text and "42 ABC 123" not in text and "12345678" not in text


# --------------------------------------------------------------------------- app start, CLI, ui texts


async def test_app_start_runs_the_startup_retention_pass(tmp_env: dict[str, str]) -> None:
    stop = asyncio.Event()
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        port = int(sock.getsockname()[1])
    task = asyncio.create_task(app_main.run(open_browser=False, port=port, stop=stop, install_signals=False))
    async with make_async_client(None, min_interval_s=0) as client:
        for _ in range(150):
            await asyncio.sleep(0.1)
            try:
                await client.get(f"http://127.0.0.1:{port}/saglik")
                break
            except Exception:  # noqa: BLE001 - not listening yet
                continue
    await asyncio.sleep(0.3)  # the retention task runs in the background
    stop.set()
    await asyncio.wait_for(task, timeout=30)
    context = await app_main.build_context()
    try:
        state = await repo.get_state(context.db, STATE_STARTUP_CLEANUP)
    finally:
        await app_main.close_context(context)
    assert isinstance(state, dict) and state.get("day") == date.today().isoformat()


async def test_cli_durum_prints_the_turkish_source_state(tmp_env: dict[str, str],
                                                       capsys: pytest.CaptureFixture[str]) -> None:
    context = await app_main.build_context()
    try:
        signal = blocking.BlockSignal(kind="just_a_moment", status=403)
        await blocking.record_block(context.db, "otokoc",
                                    blocking.SourceBlockedError("otokoc", "https://www.otokocikinciel.com/", signal))
    finally:
        await app_main.close_context(context)
    await asyncio.to_thread(cli.main, ["durum"])
    out = capsys.readouterr().out
    line = next(ln for ln in out.splitlines() if ln.startswith("Kaynak otokoc:"))
    assert "bot engeli" in line and "durum blocked" not in line


def test_bind_host_refusal_points_to_the_settings_page() -> None:
    ctx = SimpleNamespace(config=SimpleNamespace(settings=SimpleNamespace(ui=SimpleNamespace(allow_remote=True)),
                                                 secrets=Secrets()))
    with pytest.raises(KelepirError) as err:
        check_bind_host("0.0.0.0", ctx)  # type: ignore[arg-type]
    assert "Ayarlar → Uzaktan erişim" in str(err.value)


# --------------------------------------------------------------------------- photos (second verifier run)

RENEW_SILHOUETTE = "https://gpp.mncdn.com/mnresize/480/-/File/KasaTipleri/hatchback-5.png"
RENEW_PHOTO = "https://gpp.mncdn.com/mnresize/480/-/File/AracHavuzDosya/157/6C31CDC8-BA67-4727.jpg"


def test_body_type_silhouettes_are_never_car_photos() -> None:
    """Renew shows 'File/KasaTipleri/<kasa>.png' for a car without photos (22 of 781 listings in the
    2026-11-30 smoke crawl); 'kasatipi' alone missed the plural folder, so the panel showed a
    silhouette as the car's photo."""
    from kelepir.app.photos import photo_urls
    from kelepir.sources.photos import is_car_photo, photo_list

    assert not is_car_photo(RENEW_SILHOUETTE)
    assert not is_car_photo("https://www.otoshops.com/images/KasaTipi/11.png?id=31076")
    assert not is_car_photo("https://cdn.example/kasa-tipi/sedan.png")
    assert is_car_photo(RENEW_PHOTO)
    assert photo_list([RENEW_SILHOUETTE, RENEW_PHOTO]) == [RENEW_PHOTO]
    assert photo_list([RENEW_SILHOUETTE]) == []
    # rows stored before the fix: the download list leaves the silhouette out again
    assert photo_urls({"photos": [RENEW_SILHOUETTE, RENEW_PHOTO]}) == [RENEW_PHOTO]
    assert photo_urls({"photos": [RENEW_SILHOUETTE]}) == []


def test_renew_car_without_photos_stores_no_photo(tmp_env: dict[str, str]) -> None:
    from kelepir.sources import renew as renew_module

    car = {"photo": "/File/KasaTipleri/hatchback-5.png", "listimage": RENEW_SILHOUETTE, "photos": []}
    assert renew_module._photo_urls(car) == []
    car_with = {"photo": RENEW_PHOTO, "listimage": RENEW_SILHOUETTE, "photos": [RENEW_PHOTO]}
    assert renew_module._photo_urls(car_with) == [RENEW_PHOTO]
