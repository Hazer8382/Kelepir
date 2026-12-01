"""The pipeline's EXTRACT call path (Pipeline._extract / _run_extract / _run_report_extract), round 2c:

- every ekspertiz report with a text layer gets its own EXTRACT (layout text + visual pages, lane U),
  concurrent with the listing EXTRACT, merged into the listing as report evidence;
- the listing EXTRACT reads the screenshots and at most 4 of the car's own photos;
- the extension page's HASAR ŞEMASI replaces EXTRACT's listing-sourced reading of the same parts
  (fix-swarm INGEST item: also when the capture has screenshots);
- a failed report call never loses the listing; a report alone spends no claude call;
- result-page captures give row listings without any claude call.

Fake claude only (a small router script chooses the output by the task text); no network.
"""

from __future__ import annotations

import json
import shutil
import sys
from collections.abc import AsyncIterator
from datetime import datetime
from pathlib import Path
from typing import Any

import pytest
from helpers_ai import sample_extract_output, sample_report_extract_output, write_json
from PIL import Image

from kelepir.ai.queue import lane_a_parked
from kelepir.app.main import build_context, close_context
from kelepir.app.pipeline import Pipeline
from kelepir.core.context import AppContext
from kelepir.core.enums import Channel, FactField, FactSource, ListingSource, Part, PartStatus, Visibility
from kelepir.core.models import ProcessResult, RawInput
from kelepir.core.timeutil import tr_tz
from kelepir.db import repo
from kelepir.ingest.capture import MARK_DAMAGE, MARK_FIELDS, MARK_LIST, MARK_PAGE, capture_raw_input
from kelepir.ingest.intake import prepare_input

GOLDEN = Path(__file__).resolve().parents[1] / "samples" / "golden" / "artifacts"
T0 = datetime(2026, 11, 29, 21, 30, 5, tzinfo=tr_tz())
URL = "https://www.sahibinden.com/ilan/vasita-otomobil-toyota-corolla-1-8-hybrid-dream-1310352887/detay"

ROUTER_FAKE = r'''
import json, os, sys, time
args = sys.argv[1:]
log_dir, listing_out, report_out, mode = args[:4]
stdin = sys.stdin.buffer.read().decode("utf-8", "replace")
is_report = "GÖREV: EXTRACT (ekspertiz raporu" in stdin
# One file per call: the listing and report EXTRACT run concurrently, and two processes appending to
# one file can overwrite each other's line on Windows (append = seek to the end, then write).
with open(os.path.join(log_dir, f"{time.time_ns():020d}-{os.getpid()}.json"), "w", encoding="utf-8") as fh:
    fh.write(json.dumps({"report": is_report, "stdin": stdin, "cwd": os.getcwd()}, ensure_ascii=False))
base = {"type": "result", "subtype": "success", "is_error": False, "num_turns": 2, "duration_ms": 5,
        "usage": {"input_tokens": 10, "output_tokens": 5}, "total_cost_usd": 0.0, "permission_denials": []}
if is_report and mode == "report_usage_limit":
    base.update(is_error=True, result="Claude AI usage limit reached|1764417600")
    sys.stdout.buffer.write(json.dumps(base).encode("utf-8"))
    sys.exit(1)
with open(report_out if is_report else listing_out, encoding="utf-8") as fh:
    base["structured_output"] = json.load(fh)
sys.stdout.buffer.write(json.dumps(base, ensure_ascii=False).encode("utf-8"))
'''

DAMAGE_LINES = ["Ön Tampon: Orijinal", "Motor Kaputu: Orijinal", "Tavan: Orijinal", "Sağ Ön Çamurluk: Orijinal",
                "Sağ Ön Kapı: Orijinal", "Sağ Arka Kapı: Orijinal", "Sağ Arka Çamurluk: Orijinal",
                "Sol Ön Çamurluk: Orijinal", "Sol Ön Kapı: Boyalı", "Sol Arka Kapı: Orijinal",
                "Sol Arka Çamurluk: Orijinal", "Bagaj Kapağı: Orijinal", "Arka Tampon: Orijinal"]


def _page_text() -> str:
    return "\n".join([
        f"URL: {URL}", "Başlık: Toyota Corolla 1.8 Hybrid Dream 2022", "Yakalama zamanı: 2026-11-29T21:30:05+03:00",
        "Kullanıcı notu: -", "Site: sahibinden", "İlan no: 1310352887", "Sayfa türü: ilan", "",
        MARK_PAGE, "Toyota Corolla 1.8 Hybrid Dream", "1.190.000 TL", "Aracım temizdir.", "",
        MARK_DAMAGE, *DAMAGE_LINES, "",
        MARK_FIELDS, "Marka: Toyota", "Seri: Corolla", "Model: 1.8 Hybrid Dream", "Yıl: 2022", "KM: 110.000",
        "Kimden: Sahibinden",
    ]) + "\n"


class Calls:
    """The fake's calls, one JSON file each (in call order)."""

    def __init__(self, folder: Path) -> None:
        self.folder = folder

    def all(self) -> list[dict[str, Any]]:
        return [json.loads(p.read_text(encoding="utf-8")) for p in sorted(self.folder.glob("*.json"))]

    def kind(self, report: bool) -> list[dict[str, Any]]:
        return [c for c in self.all() if c["report"] is report]


def _router(tmp_path: Path, *, mode: str = "ok", listing: dict[str, Any] | None = None) -> tuple[list[str], Calls]:
    script = tmp_path / "router_fake.py"
    script.write_text(ROUTER_FAKE, encoding="utf-8")
    log = tmp_path / "calls"
    log.mkdir()
    listing_out = write_json(tmp_path / "listing.json", listing or sample_extract_output())
    report_out = write_json(tmp_path / "report.json", sample_report_extract_output())
    return [sys.executable, str(script), str(log), str(listing_out), str(report_out), mode], Calls(log)


@pytest.fixture
async def ctx_factory(tmp_env: dict[str, str]) -> AsyncIterator[Any]:
    made: list[AppContext] = []

    async def make(binary: list[str]) -> AppContext:
        ctx = await build_context(claude_binary=binary)
        made.append(ctx)
        return ctx

    try:
        yield make
    finally:
        for ctx in made:
            await close_context(ctx)


def _pipeline(ctx: AppContext) -> Pipeline:
    assert isinstance(ctx.pipeline, Pipeline)
    return ctx.pipeline


def _capture(root: Path, *, report: bool = True, photos: int = 0) -> list[Path]:
    folder = root / "20261129-213005_sahibinden_1310352887"
    folder.mkdir(parents=True)
    (folder / "sayfa.txt").write_text(_page_text(), encoding="utf-8")
    Image.new("RGB", (1200, 900), (40, 40, 40)).save(folder / "ekran-01.jpg", format="JPEG")
    if report:
        src = GOLDEN / "030" / "ekspertiz.pdf"
        if not src.is_file():
            pytest.skip("golden artifact 030 missing")
        shutil.copy2(src, folder / "ekspertiz-1.pdf")
    for i in range(1, photos + 1):
        Image.new("RGB", (1024, 768), (20 * i, 60, 60)).save(folder / f"foto-{i:02d}.jpg", format="JPEG")
    return sorted(folder.iterdir())


async def _prepared(ctx: AppContext, raw: RawInput) -> Any:
    pipeline = _pipeline(ctx)
    return await prepare_input(raw, workdir=pipeline._intake_dir(), settings=pipeline.settings)


# --------------------------------------------------------------------------- report EXTRACT


async def test_capture_with_report_runs_listing_and_report_extract(tmp_path: Path, ctx_factory: Any) -> None:
    listing_out = sample_extract_output()
    listing_out["hasar"][0] = {"parca": "hood", "durum": "painted", "mikron": None, "kaynak": "ilan", "guven": 0.55,
                               "kanit": "ekran görüntüsü", "not": None}
    binary, calls = _router(tmp_path, listing=listing_out)
    ctx = await ctx_factory(binary)
    files = _capture(tmp_path / "gelen", photos=6)
    raw = capture_raw_input(files[0].parent, files, meta=None, received_at=T0)
    prepared = await _prepared(ctx, raw)
    assert prepared.needs_extract and len(prepared.photos) == 6 and len(prepared.report_pdfs) == 1
    result = ProcessResult()
    listing, rows = await _pipeline(ctx)._extract(prepared, raw, result)

    assert rows == [] and listing is not None
    assert len(calls.kind(report=False)) == 1 and len(calls.kind(report=True)) == 1  # one EXTRACT per report
    runs = await ctx.db.fetchall("SELECT kind, lane FROM claude_run ORDER BY id")
    assert [(r["kind"], r["lane"]) for r in runs] == [("extract", "U"), ("extract", "U")]
    listing_call, report_call = calls.kind(report=False)[0]["stdin"], calls.kind(report=True)[0]["stdin"]
    assert "## Araç fotoğrafları" in listing_call and listing_call.count("_foto-0") == 4  # at most 4 photos
    assert "Bagaj kapağı: Değişen" not in listing_call  # the report is not in the listing call
    assert "## Ekspertiz raporu metni (VERİ)" in report_call and "Bagaj kapağı: Değişen" in report_call
    assert "XXXXXXXXXXXXX0030" not in report_call and "42 XXX 000" not in report_call  # KVKK
    assert "_foto-" not in report_call

    by_part: dict[Part, list[Any]] = {}
    for dp in listing.damage:
        by_part.setdefault(dp.part, []).append(dp)
    hood_listing = [d for d in by_part[Part.HOOD] if d.source is FactSource.LISTING]
    assert [(d.status, d.confidence) for d in hood_listing] == [(PartStatus.ORIGINAL, 1.0)]  # page diagram wins
    assert any(d.status is PartStatus.REPLACED and d.source is FactSource.REPORT for d in by_part[Part.TRUNK_LID])
    assert any(d.status is PartStatus.PAINTED and d.source is FactSource.LISTING for d in by_part[Part.FRONT_LEFT_DOOR])
    report_facts = [f for f in listing.facts if f.source is FactSource.REPORT]
    assert {FactField.EKSPERTIZ.value, FactField.TRAMER.value, FactField.HEAVY_DAMAGE.value} <= {
        f.field for f in report_facts}
    # The noted 'gorunmuyor' trunk floor ('HAVUZ İÇİNDE HASAR MEVCUTTUR') stays an UNKNOWN report
    # reading (facts.py reads 'not'), so the rules ask instead of treating the floor as clean.
    floor = [d for d in by_part.get(Part.TRUNK_FLOOR, []) if d.source is FactSource.REPORT]
    assert [d.status for d in floor] == [PartStatus.UNKNOWN] and "HASAR" in (floor[0].evidence or "")
    report_parts = [d for d in listing.damage if d.source is FactSource.REPORT]
    assert listing.extra["rapor_okuma"] == [{"dosya": "ekspertiz-1.pdf", "durum": "okundu",
                                             "parca": len(report_parts)}]
    assert (listing.source, listing.source_listing_id) == (ListingSource.SAHIBINDEN, "1312345678")


async def test_text_listing_with_report_reads_the_report_only(tmp_path: Path, ctx_factory: Any) -> None:
    binary, calls = _router(tmp_path)
    ctx = await ctx_factory(binary)
    report = tmp_path / "in" / "rapor.pdf"
    report.parent.mkdir()
    src = GOLDEN / "030" / "ekspertiz.pdf"
    if not src.is_file():
        pytest.skip("golden artifact 030 missing")
    shutil.copy2(src, report)
    raw = RawInput(files=[report], text=_page_text(), channel=Channel.PANEL)
    prepared = await _prepared(ctx, raw)
    assert prepared.needs_extract and prepared.listing_images == []
    listing, rows = await _pipeline(ctx)._extract(prepared, raw, ProcessResult())
    assert rows == [] and listing is not None
    assert [c["report"] for c in calls.all()] == [True]  # no listing EXTRACT: the page text is the listing
    assert listing.fields["make"] == "Toyota" and listing.price_text == "1.190.000 TL"
    assert any(d.part is Part.TRUNK_LID and d.source is FactSource.REPORT for d in listing.damage)
    assert any(d.part is Part.FRONT_LEFT_DOOR and d.status is PartStatus.PAINTED and d.source is FactSource.LISTING
               for d in listing.damage)  # the page diagram stays


async def test_failed_report_call_keeps_the_listing(tmp_path: Path, ctx_factory: Any) -> None:
    binary, calls = _router(tmp_path, mode="report_usage_limit")
    ctx = await ctx_factory(binary)
    files = _capture(tmp_path / "gelen")
    raw = capture_raw_input(files[0].parent, files, meta=None, received_at=T0)
    prepared = await _prepared(ctx, raw)
    result = ProcessResult()
    listing, _rows = await _pipeline(ctx)._extract(prepared, raw, result)
    assert listing is not None and not result.errors
    assert not any(d.source is FactSource.REPORT for d in listing.damage)
    assert any("ekspertiz raporu ilk aşamada okunamadı" in m and "derin analizde okunacak" in m
               for m in result.messages)
    assert await lane_a_parked(ctx.db) is not None  # usage limit recorded like any inline claude failure


async def test_report_alone_spends_no_claude_call(tmp_path: Path, ctx_factory: Any) -> None:
    binary, calls = _router(tmp_path)
    ctx = await ctx_factory(binary)
    src = GOLDEN / "034" / "ekspertiz.pdf"
    if not src.is_file():
        pytest.skip("golden artifact 034 missing")
    report = tmp_path / "rapor.pdf"
    shutil.copy2(src, report)
    raw = RawInput(files=[report], channel=Channel.TELEGRAM)
    prepared = await _prepared(ctx, raw)
    assert await _pipeline(ctx)._extract(prepared, raw, ProcessResult()) == (None, [])
    assert calls.all() == []
    result = await _pipeline(ctx).process_input(raw)
    assert result.listing_ids == [] and any("ilan bilgisi yok" in m for m in result.messages)
    assert calls.all() == []


async def test_followup_report_becomes_report_facts(tmp_path: Path, ctx_factory: Any) -> None:
    """A report sent later for a known listing (reply / 'Ekspertiz ekle'): the helper the follow-up
    path calls returns report-sourced facts (one EXTRACT per report)."""
    binary, calls = _router(tmp_path)
    ctx = await ctx_factory(binary)
    src = GOLDEN / "030" / "ekspertiz.pdf"
    if not src.is_file():
        pytest.skip("golden artifact 030 missing")
    report = tmp_path / "ekspertiz-1.pdf"
    shutil.copy2(src, report)
    raw = RawInput(files=[report], channel=Channel.TELEGRAM, listing_id=7)
    pipeline = _pipeline(ctx)
    prepared = await prepare_input(raw.model_copy(update={"listing_id": None}), workdir=pipeline.listing_dir(7) / "x_ek",
                                   settings=pipeline.settings)
    result = ProcessResult()
    facts = await pipeline._followup_report_facts(prepared, result)
    assert [c["report"] for c in calls.all()] == [True]
    assert all(f.source is FactSource.REPORT for f in facts)
    fields = {f.field for f in facts}
    assert "damage.trunk_lid" in fields and FactField.EKSPERTIZ.value in fields
    assert any("ekspertiz raporu okundu" in m for m in result.messages)
    assert await pipeline._followup_report_facts(prepared.model_copy(update={"pdfs": []}), result) == []


# --------------------------------------------------------------------------- page diagram / list captures


async def test_page_diagram_replaces_extract_reading_in_screenshot_captures(tmp_path: Path,
                                                                           ctx_factory: Any) -> None:
    listing_out = sample_extract_output()
    listing_out["hasar"].append({"parca": "trunk_lid", "durum": "replaced", "mikron": None, "kaynak": "ilan",
                                 "guven": 0.6, "kanit": "ekran görüntüsü", "not": None})
    binary, calls = _router(tmp_path, listing=listing_out)
    ctx = await ctx_factory(binary)
    files = _capture(tmp_path / "gelen", report=False)
    raw = capture_raw_input(files[0].parent, files, meta=None, received_at=T0)
    prepared = await _prepared(ctx, raw)
    listing, _rows = await _pipeline(ctx)._extract(prepared, raw, ProcessResult())
    assert listing is not None and [c["report"] for c in calls.all()] == [False]
    trunk = [(d.status, d.source) for d in listing.damage if d.part is Part.TRUNK_LID]
    assert trunk == [(PartStatus.ORIGINAL, FactSource.LISTING)]  # 'Bagaj Kapağı: Orijinal' from the page code


async def test_result_page_capture_needs_no_claude(tmp_path: Path, ctx_factory: Any) -> None:
    binary, calls = _router(tmp_path)
    ctx = await ctx_factory(binary)
    folder = tmp_path / "gelen" / "20261129-213005_sahibinden"
    folder.mkdir(parents=True)
    rows = [
        "https://www.sahibinden.com/ilan/vasita-otomobil-toyota-corolla-1-8-hybrid-1310352801/detay | "
        "Toyota Corolla 1.8 Hybrid Flame | 1.150.000 TL | 2020 | 85.000 km | Beyaz | Konya / Selçuklu | Bugün | -",
        "https://www.arabam.com/ilan/galeriden-satilik-renault-megane-1-3-tce-touch/temiz/45794801 | "
        "Renault Megane 1.3 TCe Touch EDC | 1.095.000 TL | 2020 | 92.400 km | Beyaz | Ankara, Çankaya | Dün | Galeriden",
    ]
    text = "\n".join([
        "URL: https://www.sahibinden.com/otomobil?date=15days", "Başlık: Arama", "Yakalama zamanı: "
        "2026-11-29T21:30:05+03:00", "Kullanıcı notu: -", "Site: sahibinden", "İlan no: -", "Sayfa türü: liste", "",
        MARK_PAGE, "sonuçlar", "", MARK_LIST, "# url | başlık | fiyat | yıl | km | renk | il / ilçe | ilan tarihi | "
        "kimden", *rows]) + "\n"
    (folder / "sayfa.txt").write_text(text, encoding="utf-8")
    Image.new("RGB", (1200, 900), (40, 40, 40)).save(folder / "ekran-01.jpg", format="JPEG")
    raw = capture_raw_input(folder, sorted(folder.iterdir()), meta=None, received_at=T0)
    prepared = await _prepared(ctx, raw)
    assert await _pipeline(ctx)._extract(prepared, raw, ProcessResult()) == (None, prepared.list_rows)
    result = await _pipeline(ctx).process_input(raw)
    assert calls.all() == [] and len(result.listing_ids) == 2
    for lid in result.listing_ids:
        listing = await repo.get_listing(ctx.db, lid)
        assert listing is not None and listing.visibility is Visibility.ALERT_ONLY
        assert listing.url is not None and "/ilan/" in listing.url
