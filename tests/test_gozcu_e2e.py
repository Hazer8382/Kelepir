"""End-to-end Gözcü simulation (verify round 2026-11-30, decisions.md U12 + U13; U16 + U20).

Capture folders exactly as the extension writes them are dropped into the watched folder; the real
FolderWatcher hands them to the real pipeline (real YAML config, temp data dir, inline TSB sample);
the outbox is delivered through the real TelegramBot to a fake PTB bot (``helpers_ui``). The HTTP
client fails on any use: no Gözcü site (and nothing else) is ever requested.

Steps: (a) first scan of a watched sahibinden search (20 rows, rows.json, 3 thumbnails) -> stored
quietly, no message; (b) the next refresh with 3 new rows (a cheap automatic Corolla Hybrid, an
LPG car, a manual car) -> the cheap row waits as ⏳ İnceleniyor (U16: no card), the others are
rejected; (b') the Gözcü opens the cheap listing ('Gözcü detay: evet', U20) -> merged into the row,
evaluated with its page, exactly one simple card (photo + caption + '📋 Detay'); (b2) a first-scan
row sent again with a lower price -> re-evaluated, still only a row: no card; (c) a status capture
with the sahibinden tab waiting for a verification -> one alert, the same state again -> nothing,
'izleniyor' -> one recovery note; (d) silence -> one 'Gözcü sessiz' alert, not repeated 10 minutes
later. The verdict of a listing with a read page is pinned to 📞 ARA (the rules are tested elsewhere).

Set ``KELEPIR_E2E_TRANSCRIPT=<file>`` to write the rendered Telegram texts to a file.
"""

from __future__ import annotations

import io
import json
import os
from collections.abc import AsyncIterator
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from helpers_ui import FakeTelegramBot
from helpers_valuation import write_inline_xlsx
from PIL import Image

from kelepir.app import gozcu as gozcu_app
from kelepir.app import pipeline as pipeline_module
from kelepir.app.main import GOZCU_SUBDIR, build_context, close_context
from kelepir.app.pipeline import CARD_KEY, Pipeline, is_current_stock
from kelepir.config.settings import Secrets
from kelepir.core.context import AppContext
from kelepir.core.enums import Category, FilterStep
from kelepir.core.models import Evaluation
from kelepir.core.timeutil import now, tr_tz
from kelepir.db import repo
from kelepir.ingest.gozcu import STATE_ALERTS, STATE_SITES
from kelepir.ingest.watch_folder import FolderWatcher
from kelepir.notify import actions
from kelepir.notify import verdicts as vv
from kelepir.notify.telegram_bot import TelegramBot
from kelepir.valuation import tsb

SEARCH_URL = ("https://www.sahibinden.com/otomobil?a4_max=1300000&a4_min=950000&a131=1&sorting=date_desc"
              "&date=15days")
ARABAM_URL = "https://www.arabam.com/ikinci-el/otomobil?minPrice=950000&maxPrice=1300000&sort=startedAt.desc"
COLUMNS = "# url | başlık | fiyat | yıl | km | renk | il / ilçe | ilan tarihi | kimden"


def _url(slug: str, ident: str) -> str:
    return f"https://www.sahibinden.com/ilan/vasita-otomobil-{slug}-{ident}/detay"


# (slug, title, price, year, km, color, place) - a sahibinden search filtered by price band and
# gearbox, newest first; make/model come from the URL slug (the table leaves them out).
BASELINE: list[tuple[str, str, str, str, str, str, str]] = [
    ("toyota-corolla-1-8-hybrid-flame-x-pack", "1.8 Hybrid Flame X-Pack - SERVİS BAKIMLI", "1.195.000 TL", "2020",
     "98.000 km", "Beyaz", "Konya / Selçuklu"),
    ("toyota-corolla-1-6-vision-multidrive-s", "1.6 Vision Multidrive S - İLK SAHİBİNDEN", "1.085.000 TL", "2020",
     "72.500 km", "Gri", "Ankara / Çankaya"),
    ("renault-clio-1-0-tce-touch-x-tronic", "1.0 TCe Touch X-Tronic - TEMİZ", "1.020.000 TL", "2022", "41.000 km",
     "Kırmızı", "İstanbul / Kadıköy"),
    ("renault-megane-1-3-tce-touch-edc", "1.3 TCe Touch EDC - DEĞİŞENSİZ", "1.140.000 TL", "2020", "88.000 km",
     "Beyaz", "İzmir / Bornova"),
    ("fiat-egea-1-6-multijet-urban-dct", "1.6 Multijet Urban DCT", "1.090.000 TL", "2021", "95.000 km", "Gri",
     "Konya / Meram"),
    ("toyota-c-hr-1-8-hybrid-flame", "1.8 Hybrid Flame", "1.290.000 TL", "2019", "110.000 km", "Siyah",
     "Bursa / Nilüfer"),
    ("honda-civic-1-6-i-vtec-eco-elegance", "1.6 i-VTEC Eco Elegance CVT", "1.250.000 TL", "2019", "99.000 km",
     "Beyaz", "Kayseri / Melikgazi"),
    ("toyota-auris-1-8-hybrid-advance", "1.8 Hybrid Advance", "890.000 TL", "2017", "160.000 km", "Gri",
     "Antalya / Muratpaşa"),
    ("fiat-egea-1-4-fire-easy", "1.4 Fire Easy - HATASIZ", "735.000 TL", "2021", "60.000 km", "Beyaz",
     "Konya / Karatay"),
    ("volkswagen-polo-1-0-tsi-comfortline-dsg", "1.0 TSI Comfortline DSG", "1.150.000 TL", "2020", "70.000 km",
     "Mavi", "İstanbul / Ümraniye"),
    ("volkswagen-golf-1-0-tsi-comfortline-dsg", "1.0 TSI Comfortline DSG", "1.285.000 TL", "2019", "90.000 km",
     "Beyaz", "Ankara / Yenimahalle"),
    ("skoda-octavia-1-0-tsi-premium-dsg", "1.0 TSI Premium DSG", "1.240.000 TL", "2019", "115.000 km", "Gri",
     "Eskişehir / Tepebaşı"),
    ("hyundai-i20-1-4-mpi-elite", "1.4 MPI Elite Otomatik", "1.010.000 TL", "2021", "52.000 km", "Beyaz",
     "Konya / Selçuklu"),
    ("hyundai-bayon-1-4-mpi-elite", "1.4 MPI Elite", "1.150.000 TL", "2022", "38.000 km", "Gri",
     "Gaziantep / Şahinbey"),
    ("toyota-corolla-1-5-dream-multidrive-s", "1.5 Dream Multidrive S", "1.299.000 TL", "2022", "45.000 km",
     "Beyaz", "İstanbul / Pendik"),
    ("renault-captur-1-3-tce-touch-edc", "1.3 TCe Touch EDC", "1.260.000 TL", "2021", "66.000 km", "Turuncu",
     "Adana / Çukurova"),
    ("peugeot-2008-1-5-bluehdi-allure-eat8", "1.5 BlueHDi Allure EAT8", "1.300.000 TL", "2021", "85.000 km",
     "Gri", "Mersin / Yenişehir"),
    ("dacia-duster-1-3-tce-prestige-edc", "1.3 TCe Prestige EDC", "1.200.000 TL", "2021", "74.000 km", "Kahverengi",
     "Konya / Selçuklu"),
    ("renault-taliant-1-0-tce-touch-x-tronic", "1.0 TCe Touch X-Tronic", "990.000 TL", "2022", "35.000 km",
     "Beyaz", "Ankara / Keçiören"),
    ("toyota-corolla-1-8-hybrid-dream", "1.8 Hybrid Dream - BOYASIZ", "1.230.000 TL", "2020", "120.000 km", "Gri",
     "Samsun / Atakum"),
]
BASELINE_IDS = [str(1310353001 + i) for i in range(len(BASELINE))]
BASELINE_THUMBS = BASELINE_IDS[:3]

CHEAP_ID, LPG_ID, MANUAL_ID = "1310353101", "1310353102", "1310353103"
NEW_ROWS: list[tuple[str, str, str, str, str, str, str, str]] = [
    (CHEAP_ID, "toyota-corolla-1-8-hybrid-dream", "1.8 Hybrid Dream - HATASIZ, ACİL", "985.000 TL", "2020",
     "79.000 km", "Beyaz", "Konya / Selçuklu"),
    (LPG_ID, "hyundai-i20-1-4-mpi-elite", "1.4 MPI Elite Otomatik - LPG'li, muayeneli", "1.040.000 TL", "2021",
     "61.000 km", "Gri", "Konya / Meram"),
    (MANUAL_ID, "toyota-corolla-1-6-vision", "1.6 Vision - Manuel vites, boyasız", "1.020.000 TL", "2019",
     "68.000 km", "Beyaz", "Konya / Karatay"),
]


def jpeg(color: str, size: tuple[int, int] = (240, 180)) -> bytes:
    buffer = io.BytesIO()
    Image.new("RGB", size, color).save(buffer, format="JPEG")
    return buffer.getvalue()


def _row_line(url: str, title: str, price: str, year: str, km: str, color: str, place: str) -> str:
    return " | ".join([url, title, price, year, km, color, place, "Bugün", "-"])


class Gozcu:
    """Writes the folders extension 1.2 writes (FORMAT.md 'Gözcü (1.2)'): files first, meta.json last."""

    def __init__(self, watch_dir: Path) -> None:
        self.watch_dir = watch_dir

    @staticmethod
    def _meta(folder: Path, *, url: str, site: str, title: str, at: datetime, files: list[dict[str, Any]]) -> None:
        meta = {"schema": "kelepir-capture/1", "capture_id": folder.name, "url": url, "site": site,
                "listing_id": None, "title": title, "captured_at": at.isoformat(timespec="seconds"), "note": "",
                "files": files, "report_links": [], "json_ld": [], "og": {}, "errors": [],
                "extension_version": "1.2.0"}
        (folder / "meta.json").write_text(json.dumps(meta, ensure_ascii=False, indent=1), encoding="utf-8")

    def list_capture(self, at: datetime, rows: list[tuple[str, str, str]], *, initial: bool,
                     thumbs: dict[str, str]) -> Path:
        """``rows``: (listing id, url, row line); ``thumbs``: listing id -> colour of its thumbnail."""
        folder = self.watch_dir / f"{at:%Y%m%d-%H%M%S}_sahibinden"
        folder.mkdir(parents=True)
        header = [f"URL: {SEARCH_URL}", "Başlık: Otomobil İlanları ve Fiyatları sahibinden.com'da",
                  f"Yakalama zamanı: {at.isoformat(timespec='seconds')}", "Kullanıcı notu: -", "Site: sahibinden",
                  "İlan no: -", "Sayfa türü: liste", "Gözcü: evet"]
        if initial:
            header.append("Gözcü ilk tarama: evet")
        text = ("\n".join(header) + "\n\n--- SAYFA METNİ ---\n\n\n--- LİSTE SATIRLARI ---\n" + COLUMNS + "\n"
                + "\n".join(line for _, _, line in rows) + "\n")
        (folder / "sayfa.txt").write_bytes(text.encode("utf-8"))
        files: list[dict[str, Any]] = [{"name": "sayfa.txt", "kind": "text", "bytes": len(text.encode("utf-8"))}]
        entries = []
        for ident, url, _ in rows:
            name = None
            if ident in thumbs:
                name = f"foto-{ident}.jpg"
                data = jpeg(thumbs[ident])
                (folder / name).write_bytes(data)
                # the thumbnail URL is provenance only (shbdn.com: never requested by the app)
                files.append({"name": name, "kind": "photo", "bytes": len(data),
                              "url": f"https://i0.shbdn.com/photos/00/11/22/thmb_{ident}.jpg"})
            entries.append({"url": url, "listing_id": ident, "photo": name})
        rows_json = json.dumps(entries, ensure_ascii=False)
        (folder / "rows.json").write_text(rows_json, encoding="utf-8")
        files.append({"name": "rows.json", "kind": "data", "bytes": len(rows_json.encode("utf-8"))})
        self._meta(folder, url=SEARCH_URL, site="sahibinden", title="Otomobil İlanları", at=at, files=files)
        return folder

    def detail_capture(self, at: datetime, ident: str, url: str, *, price: str) -> Path:
        """A listing page the Gözcü opened by itself (extension 1.3 writeDetailCapture): an 'ilan' capture
        with 'Gözcü detay: evet', page text, damage diagram, fields, two photos, meta.json last."""
        folder = self.watch_dir / f"{at:%Y%m%d-%H%M%S}_sahibinden_{ident}"
        folder.mkdir(parents=True)
        diagram = ["Ön Tampon", "Motor Kaputu", "Tavan", "Sağ Ön Çamurluk", "Sağ Ön Kapı", "Sağ Arka Kapı",
                   "Sağ Arka Çamurluk", "Sol Ön Çamurluk", "Sol Ön Kapı", "Sol Arka Kapı", "Sol Arka Çamurluk",
                   "Bagaj Kapağı", "Arka Tampon"]
        lines = [f"URL: {url}", f"Başlık: Toyota Corolla 1.8 Hybrid Dream - sahibinden.com'da - {ident}",
                 f"Yakalama zamanı: {at.isoformat(timespec='seconds')}", "Kullanıcı notu: -", "Site: sahibinden",
                 f"İlan no: {ident}", "Sayfa türü: ilan", "Gözcü detay: evet", "", "--- SAYFA METNİ ---",
                 "Toyota Corolla 1.8 Hybrid Dream", price, "Açıklama", "Hatasız, boyasız. Bakımlar yetkili serviste.",
                 "", "--- HASAR ŞEMASI (sayfa kodundan) ---", *(f"{part}: Orijinal" for part in diagram), "",
                 "--- ALANLAR ---", f"İlan No: {ident}", f"Fiyat: {price}", "Marka: Toyota", "Seri: Corolla",
                 "Model: 1.8 Hybrid Dream", "Yıl: 2020", "KM: 79.000", "Vites: Otomatik", "Yakıt Tipi: Hybrid",
                 "Ağır Hasar Kayıtlı: Hayır", "Kimden: Sahibinden", "İl / İlçe: Konya / Selçuklu"]
        text = "\n".join(lines) + "\n"
        (folder / "sayfa.txt").write_bytes(text.encode("utf-8"))
        files: list[dict[str, Any]] = [{"name": "sayfa.txt", "kind": "text", "bytes": len(text.encode("utf-8"))}]
        for index, color in ((1, "blue"), (2, "maroon")):
            data = jpeg(color, (1200, 900))
            (folder / f"foto-{index:02d}.jpg").write_bytes(data)
            files.append({"name": f"foto-{index:02d}.jpg", "kind": "photo", "bytes": len(data),
                          "url": f"https://i0.shbdn.com/photos/00/11/22/x16_{ident}_{index}.jpg"})
        meta = {"schema": "kelepir-capture/1", "capture_id": folder.name, "url": url, "site": "sahibinden",
                "listing_id": ident, "title": "Toyota Corolla 1.8 Hybrid Dream", "captured_at":
                at.isoformat(timespec="seconds"), "note": "", "files": files, "report_links": [], "json_ld": [],
                "og": {}, "errors": [], "extension_version": "1.3.0"}
        (folder / "meta.json").write_text(json.dumps(meta, ensure_ascii=False, indent=1), encoding="utf-8")
        return folder

    def status(self, at: datetime, *, reason: str, sahibinden: str, error: str | None = None,
               since: datetime | None = None) -> Path:
        folder = self.watch_dir / f"{at:%Y%m%d-%H%M%S}_gozcu-durum"
        folder.mkdir(parents=True)
        stamp = at.isoformat(timespec="seconds")
        tabs = [
            {"site": "sahibinden", "url": SEARCH_URL, "state": sahibinden, "last_refresh": stamp, "new_rows_24h": 3,
             "error": error, "rows": 0 if error else 20, "state_since": (since or at).isoformat(timespec="seconds")},
            {"site": "arabam", "url": ARABAM_URL, "state": "izleniyor", "last_refresh": stamp, "new_rows_24h": 0,
             "error": None, "rows": 20, "state_since": stamp},
        ]
        status = {"schema": "kelepir-gozcu/1", "captured_at": stamp, "reason": reason, "active": True,
                  "in_active_hours": True, "interval_min": 30, "active_hours": {"start": "07:00", "end": "24:00"},
                  "heartbeat_min": 30, "tabs": tabs, "extension_version": "1.2.0"}
        data = json.dumps(status, ensure_ascii=False, indent=1)
        (folder / "gozcu-durum.json").write_text(data, encoding="utf-8")
        self._meta(folder, url="", site="gozcu-durum", title="Gözcü durumu", at=at,
                   files=[{"name": "gozcu-durum.json", "kind": "data", "bytes": len(data.encode("utf-8"))}])
        return folder


class ForbiddenHttp:
    """ctx.http stand-in: any use fails the test (the Gözcü sites are never requested)."""

    def __getattr__(self, name: str) -> Any:
        raise AssertionError(f"unexpected HTTP use: http.{name}")

    async def aclose(self) -> None:
        return None


class Clock:
    """The watcher's clock (file arrival = received_at): a fixed morning, so the silence check
    falls inside the default active hours whenever the test runs."""

    def __init__(self, start: datetime) -> None:
        self.at = start

    def __call__(self) -> float:
        return self.at.timestamp()


class Transcript:
    def __init__(self) -> None:
        self.lines: list[str] = []

    def add(self, title: str, body: str) -> None:
        self.lines += [f"===== {title}", body, ""]

    def save(self) -> None:
        target = os.environ.get("KELEPIR_E2E_TRANSCRIPT")
        if target:
            Path(target).write_text("\n".join(self.lines), encoding="utf-8")


@pytest.fixture
async def ectx(tmp_env: dict[str, str], tmp_path: Path) -> AsyncIterator[AppContext]:
    ctx = await build_context()
    await ctx.http.aclose()
    ctx.http = ForbiddenHttp()
    await tsb.import_xlsx(ctx.db, write_inline_xlsx(tmp_path / "202611R3.xlsx"))
    settings = ctx.config.settings
    # U13 policy (telegram.minimal: false): every 📞 card and the recovery notes; the minimal mode of
    # U14 runs the same capture flow in test_app_telegram_minimal.py.
    actions.replace_config(ctx, secrets=Secrets.model_validate({"telegram": {"token": "1:A", "chat_id": 5}}),
                           settings=settings.model_copy(update={"telegram": settings.telegram.model_copy(
                               update={"enabled": True, "minimal": False})}))
    try:
        yield ctx
    finally:
        await close_context(ctx)


async def _drop(watcher: FolderWatcher, clock: Clock) -> list[Any]:
    """Two polls (a file counts once it is unchanged between polls), then process what is ready."""
    assert watcher.scan_once() == []
    clock.at += timedelta(seconds=5)
    raws = watcher.scan_once()
    results = []
    for raw in raws:
        dest = await watcher.process(raw)
        results.append(dest)
    return results


def _markup(kwargs: dict[str, Any]) -> list[list[tuple[str, str]]]:
    markup = kwargs.get("reply_markup")
    if markup is None:
        return []
    return [[(b.text, b.callback_data) for b in row] for row in markup.inline_keyboard]


async def _verdict_items(ctx: AppContext) -> list[dict[str, Any]]:
    rows = await ctx.db.fetchall("SELECT listing_id, payload_json FROM outbox WHERE kind = 'verdict' ORDER BY id")
    return [{"listing_id": r["listing_id"], **json.loads(r["payload_json"])} for r in rows]


def _pin_verdict(monkeypatch: pytest.MonkeyPatch, category: Category) -> None:
    """Pin the rules' verdict of every listing whose page was read (rows keep the real rules): the
    capture -> card flow is tested here, the verdict rules elsewhere."""
    real = pipeline_module.evaluate

    def pinned(context: Any, **kwargs: Any) -> Evaluation:
        evaluation = real(context, **kwargs)
        if context.row_level or evaluation.category is None:
            return evaluation
        # U24: the pinned verdict is the AI's decision (a strong one: an AI 📞 ARA gets a silent card)
        ai = {"verdict": category.value, "short_reason": "Test kararı.", "strong": True, "details": None}
        scores = evaluation.scores.model_copy(update={"r": -0.10, "extra": {
            **evaluation.scores.extra, "hidden": False, "pending_detail": False, "hard_rule_reject": False,
            "ai_pending": False, "inceleme": None, "authority": "yz", "ai": ai}})
        return evaluation.model_copy(update={"category": category, "rule_row": 6, "scores": scores})

    monkeypatch.setattr(pipeline_module, "evaluate", pinned)


async def test_gozcu_end_to_end(ectx: AppContext, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    ctx = ectx
    pipeline = ctx.pipeline
    assert isinstance(pipeline, Pipeline)
    paths = ctx.config.paths
    morning = (now() - timedelta(days=1)).replace(hour=9, minute=0, second=5, microsecond=0)
    clock = Clock(morning)
    watcher = FolderWatcher(paths.watch_dir, paths.processed_dir, pipeline.process_input, clock=clock,
                            gozcu_dir=paths.raw_dir / GOZCU_SUBDIR)
    gozcu = Gozcu(paths.watch_dir)
    paths.watch_dir.mkdir(parents=True, exist_ok=True)
    fake = FakeTelegramBot()
    bot = TelegramBot(ctx, bot=fake)  # not registered in ctx.extras: delivery happens only on flush below
    log = Transcript()

    # (a) first scan of a newly watched search: 20 rows, rows.json, 3 thumbnails, plus the start status
    rows = [(ident, _url(slug, ident), _row_line(_url(slug, ident), title, price, year, km, color, place))
            for ident, (slug, title, price, year, km, color, place) in zip(BASELINE_IDS, BASELINE, strict=True)]
    gozcu.list_capture(clock.at, rows, initial=True,
                       thumbs=dict(zip(BASELINE_THUMBS, ("navy", "maroon", "olive"), strict=True)))
    gozcu.status(clock.at + timedelta(seconds=1), reason="start", sahibinden="izleniyor")
    assert len(await _drop(watcher, clock)) == 2
    stored = [await repo.find_listing(ctx.db, "sahibinden", ident) for ident in BASELINE_IDS]
    assert all(listing is not None and listing.extra.get("gozcu_ilk_tarama") for listing in stored)
    shown = 0
    for listing in stored:
        assert listing is not None and listing.id is not None
        evaluation = await repo.latest_evaluation(ctx.db, listing.id)
        assert evaluation is not None
        if evaluation.category is not None:
            shown += 1
            assert is_current_stock(evaluation) and evaluation.scores.extra[CARD_KEY] == "none"
    assert shown >= 1
    assert await _verdict_items(ctx) == []
    assert await bot.flush_outbox() == 0 and fake.calls == []  # nothing reached Telegram
    log.add("(a) baseline", f"20 listings stored, {shown} with a quiet 'Mevcut stok' verdict, 0 Telegram messages")

    # (b) the next refresh: 3 new rows (cheap automatic Corolla Hybrid, LPG, manual)
    clock.at = morning + timedelta(minutes=30)
    new_rows = [(ident, _url(slug, ident), _row_line(_url(slug, ident), title, price, year, km, color, place))
                for ident, slug, title, price, year, km, color, place in NEW_ROWS]
    gozcu.list_capture(clock.at, new_rows, initial=False, thumbs={CHEAP_ID: "red", LPG_ID: "green"})
    assert len(await _drop(watcher, clock)) == 1
    cheap = await repo.find_listing(ctx.db, "sahibinden", CHEAP_ID)
    lpg = await repo.find_listing(ctx.db, "sahibinden", LPG_ID)
    manual = await repo.find_listing(ctx.db, "sahibinden", MANUAL_ID)
    assert cheap is not None and lpg is not None and manual is not None
    assert cheap.id is not None and lpg.id is not None and manual.id is not None
    cheap_eval = await repo.latest_evaluation(ctx.db, cheap.id)
    assert cheap_eval is not None and cheap_eval.category is not None
    # U16 + round 5: ⏳ waits for its page - counted ('⏳ Okunuyor'), never listed
    assert vv.is_pending(cheap_eval) and vv.group_key(cheap, cheap_eval) is None
    assert not is_current_stock(cheap_eval) and cheap_eval.scores.extra[CARD_KEY] == "none"
    lpg_eval = await repo.latest_evaluation(ctx.db, lpg.id)
    manual_eval = await repo.latest_evaluation(ctx.db, manual.id)
    assert lpg_eval is not None and lpg_eval.category is None
    assert lpg_eval.filter_result.failed_step is FilterStep.F4
    assert manual_eval is not None and manual_eval.category is None
    assert manual_eval.filter_result.failed_step is FilterStep.F3
    assert await repo.list_attachments(ctx.db, lpg.id) == []  # a rejected row keeps no photo
    assert await _verdict_items(ctx) == []
    assert await bot.flush_outbox() == 0 and fake.calls == []  # ⏳ İnceleniyor is never a card
    log.add("(b) new rows", "cheap Corolla row: ⏳ İnceleniyor (no card); LPG: F4, manual: F3; 0 Telegram messages")

    # (b') the Gözcü opens the cheap listing by itself (U20): merged into its row, evaluated with the
    # page (the verdict of a read page is pinned to 📞 ARA), one simple card with its first photo
    _pin_verdict(monkeypatch, Category.ARA)
    clock.at = morning + timedelta(minutes=31)
    cheap_url = _url("toyota-corolla-1-8-hybrid-dream", CHEAP_ID)
    gozcu.detail_capture(clock.at, CHEAP_ID, cheap_url, price="985.000 TL")
    assert len(await _drop(watcher, clock)) == 1
    assert await ctx.db.fetchval("SELECT COUNT(*) FROM listing") == len(BASELINE) + len(NEW_ROWS)  # merged
    detailed = await repo.get_listing(ctx.db, cheap.id)
    assert detailed is not None and detailed.extra.get("gozcu_detay") is True
    assert detailed.extra.get("detail_known") is True and not detailed.extra.get("user_sent")
    cheap_eval = await repo.latest_evaluation(ctx.db, cheap.id)
    assert cheap_eval is not None and cheap_eval.category is Category.ARA and not vv.is_pending(cheap_eval)
    assert cheap_eval.scores.extra[CARD_KEY] == "silent"
    items = await _verdict_items(ctx)
    assert [i["listing_id"] for i in items] == [cheap.id]
    assert await bot.flush_outbox() == 1
    assert len(fake.calls) == 1
    method, kwargs = fake.calls[0]
    assert method == "send_photo" and kwargs["parse_mode"] == "HTML"
    assert kwargs["disable_notification"] is True  # 📞 ARA = silent card
    assert _markup(kwargs) == [[("🔗 İlana git", None), ("📋 Detay", f"d:{cheap.id}")],
                               [("⭐ Takibe al", f"tk:{cheap.id}")]]
    assert kwargs["reply_markup"].inline_keyboard[0][0].url == cheap_url
    card = kwargs["caption"]
    card_lines = card.split("\n")
    assert card_lines[0] == "📞 <b>ARA</b>"
    assert card_lines[1].startswith("<b>Toyota Corolla") and card_lines[1].endswith("</b>")
    # U17: opening offer = 985,000 - max(25,000, 3 %) = 955,450 -> rounded down to 5,000
    assert card_lines[2:5] == ["2020 · 79.000 km", "💰 <b>985.000 TL</b>", "🤝 Teklif: 955.000 TL"]
    assert "🎨 Boya: yok" in card_lines  # the page's damage diagram was read
    assert "Konya" not in card and "uzak" not in card  # no city, no distance to Konya
    log.add("(b') card after the Gözcü read the page: send_photo (silent, 🔗 İlana git + 📋 Detay)", card)
    detail = await bot.handle_callback(f"d:{cheap.id}", message_id=501)
    assert detail.replies and detail.replies[0].reply_to == 501
    assert detail.replies[-1].keyboard is not None  # the action buttons sit under the Detay answer
    detail_text = "\n".join(r.text for r in detail.replies)
    # U24: the pinned verdict stands for the AI's decision, so no further AI job is queued for it
    assert "ARA" in detail_text and "AI incelemesi" in detail_text and "Test kararı." in detail_text
    log.add("(b') '📋 Detay' answer (first 25 lines)", "\n".join(detail_text.split("\n")[:25]))

    # (b2) a first-scan listing whose price fell is sent again by the extension (id|price seen
    # entry): no longer 'Mevcut stok', re-evaluated, but still only a row: ⏳, no card
    clock.at = morning + timedelta(minutes=32)
    drop_id = BASELINE_IDS[19]
    slug, title, _price, year, km, color, place = BASELINE[19]
    gozcu.list_capture(clock.at, [(drop_id, _url(slug, drop_id),
                                   _row_line(_url(slug, drop_id), title, "975.000 TL", year, km, color, place))],
                       initial=False, thumbs={})
    assert len(await _drop(watcher, clock)) == 1
    dropped = await repo.find_listing(ctx.db, "sahibinden", drop_id)
    assert dropped is not None and dropped.id is not None and dropped.price is not None
    assert dropped.price.cash == 975_000
    drop_eval = await repo.latest_evaluation(ctx.db, dropped.id)
    assert drop_eval is not None and not is_current_stock(drop_eval) and vv.is_pending(drop_eval)
    assert await bot.flush_outbox() == 0 and len(fake.calls) == 1
    log.add("(b2) price drop of a first-scan row", "re-evaluated: ⏳ İnceleniyor until its page is read, no card")

    # (c) the sahibinden tab hits a verification wall -> one alert; same state again -> nothing;
    # watched again -> one recovery note
    wall_at = morning + timedelta(minutes=35)
    clock.at = wall_at
    gozcu.status(wall_at, reason="state_change", sahibinden="dogrulama_bekliyor",
                 error='Cloudflare doğrulama sayfası ("Bir dakika lütfen")')
    assert len(await _drop(watcher, clock)) == 1
    assert await bot.flush_outbox() == 1 and len(fake.calls) == 2
    method, kwargs = fake.calls[1]
    assert method == "send_message"
    alert = kwargs["text"]
    assert alert.startswith("🧩 <b>Gözcü: sahibinden.com doğrulama bekliyor</b>")
    assert "Cloudflare doğrulama sayfası" in alert and "Yeniden başlat" in alert
    log.add(f"(c) alert: send_message (disable_notification={kwargs['disable_notification']})", alert)
    sites = await repo.get_state(ctx.db, STATE_SITES)
    assert sites["sahibinden"]["state"] == "dogrulama" and sites["arabam"]["state"] == "izleniyor"
    assert sites["sahibinden"]["details_today"] == 1 and sites["sahibinden"]["last_detail_listing"] == cheap.id
    clock.at = wall_at + timedelta(minutes=30)
    gozcu.status(clock.at, reason="heartbeat", sahibinden="dogrulama_bekliyor",
                 error='Cloudflare doğrulama sayfası ("Bir dakika lütfen")', since=wall_at)
    assert len(await _drop(watcher, clock)) == 1
    assert await bot.flush_outbox() == 0 and len(fake.calls) == 2  # one alert per incident
    clock.at = wall_at + timedelta(minutes=40)
    gozcu.status(clock.at, reason="restart", sahibinden="izleniyor")
    assert len(await _drop(watcher, clock)) == 1
    assert await bot.flush_outbox() == 1 and len(fake.calls) == 3
    method, kwargs = fake.calls[2]
    assert method == "send_message" and kwargs["disable_notification"] is True
    assert kwargs["text"] == "✅ Gözcü: sahibinden.com yeniden izleniyor."
    log.add("(c) recovery: send_message (silent)", kwargs["text"])
    alerts = await repo.get_state(ctx.db, STATE_ALERTS)
    assert alerts["sites"] == {}

    # (d) nothing arrives any more: 'Gözcü sessiz' once after the limit, not repeated 10 minutes later
    last = clock.at
    assert await gozcu_app.periodic_check(ctx, at=last + timedelta(minutes=40)) == []  # below the limit
    sent = await gozcu_app.periodic_check(ctx, at=last + timedelta(minutes=55))
    assert len(sent) == 1
    assert await bot.flush_outbox() == 1 and len(fake.calls) == 4
    method, kwargs = fake.calls[3]
    assert method == "send_message" and kwargs["text"].startswith("🔕 <b>Gözcü sessiz</b>: 55 dakikadır")
    log.add(f"(d) silence: send_message (disable_notification={kwargs['disable_notification']})", kwargs["text"])
    assert await gozcu_app.periodic_check(ctx, at=last + timedelta(minutes=65)) == []
    assert await bot.flush_outbox() == 0 and len(fake.calls) == 4

    # Gözcü files (3 result pages, 1 listing page, 4 status files) went to data/raw/gozcu/<date>/,
    # never to the user's islenen folder
    day_dir = paths.raw_dir / GOZCU_SUBDIR / f"{morning.astimezone(tr_tz()):%Y-%m-%d}"
    folders = sorted(p.name for p in day_dir.iterdir() if p.is_dir())
    assert len(folders) == 8 and sum("gozcu-detay-sahibinden" in name for name in folders) == 1
    assert not paths.processed_dir.exists() or not any(p.is_dir() for p in paths.processed_dir.iterdir())
    assert not any(paths.watch_dir.iterdir())
    log.save()
