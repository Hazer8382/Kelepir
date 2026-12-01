"""Gözcü captures through the pipeline (decisions.md U12, U16, U20) and the Telegram card policy.

Result rows are row-level listings that wait as ⏳ İnceleniyor (U16: never a card, never ❌ for their
price); a listing page the Gözcü opened by itself ('Gözcü detay: evet', U20) is merged into its row
listing, fully evaluated and may then become a card. Real YAML config, temp data dir, the inline TSB
sample, Telegram 'configured' (items stay in the outbox), and an HTTP client that fails on any use: the
Gözcü sites are never requested.
"""

from __future__ import annotations

import io
import json
from collections.abc import AsyncIterator
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from helpers_valuation import write_inline_xlsx
from PIL import Image

from kelepir.app import pipeline as pipeline_module
from kelepir.app import scheduler as sched
from kelepir.app.main import build_context, close_context
from kelepir.app.photos import ATT_PHOTO, ATT_PHOTO_THUMB, ROW_PHOTO_INDEX
from kelepir.app.pipeline import (
    CARD_KEY,
    DETAIL_QUEUED_AT_KEY,
    DETAIL_QUEUED_KEY,
    Pipeline,
    card_delivery,
    detail_queue_expired,
    detail_queue_update,
    gozcu_change,
    had_card,
    is_current_stock,
)
from kelepir.config.settings import Secrets
from kelepir.core.context import AppContext
from kelepir.core.enums import (
    Category,
    Channel,
    Delivery,
    JobKind,
    JobLane,
    ListingSource,
    PriceStatus,
    Stage,
    Visibility,
)
from kelepir.core.models import Evaluation, Job, Listing, PriceInfo, RawInput, RawListing, Scores
from kelepir.core.timeutil import now, to_db, tr_tz
from kelepir.db import repo
from kelepir.ingest.gozcu import STATE_LAST_CAPTURE, STATE_SITES
from kelepir.ingest.intake import PreparedInput
from kelepir.notify import actions, queries, unevaluated
from kelepir.notify import verdicts as vv
from kelepir.valuation import tsb

URL_A = "https://www.sahibinden.com/ilan/vasita-otomobil-toyota-corolla-1-8-hybrid-dream-1310352801/detay"
URL_B = "https://www.sahibinden.com/ilan/vasita-otomobil-toyota-corolla-1-8-hybrid-dream-1310352802/detay"
URL_C = "https://www.sahibinden.com/ilan/vasita-otomobil-toyota-corolla-1-8-hybrid-dream-1310352803/detay"
URL_D = "https://www.arabam.com/ilan/galeriden-satilik-renault-megane-1-3-tce-touch/temiz/45794801"
URL_REMOVED = "https://carvak.com/tr/ikinci-el/renault-megane-1-3-tce-touch-sedan-2020?id=541498"  # U20: removed
URL_RETIRED = "https://www.spoticar.com.tr/ikinci-el-araclar/renault-megane-1-3-tce-touch-istanbul-541497"  # U22
ALL_ORIGINAL = [
    "Ön Tampon: Orijinal", "Motor Kaputu: Orijinal", "Tavan: Orijinal", "Sağ Ön Çamurluk: Orijinal",
    "Sağ Ön Kapı: Orijinal", "Sağ Arka Kapı: Orijinal", "Sağ Arka Çamurluk: Orijinal", "Sol Ön Çamurluk: Orijinal",
    "Sol Ön Kapı: Orijinal", "Sol Arka Kapı: Orijinal", "Sol Arka Çamurluk: Orijinal", "Bagaj Kapağı: Orijinal",
    "Arka Tampon: Orijinal",
]


def row(url: str, price: str, *, title: str = "Toyota Corolla 1.8 Hybrid Dream - TEMİZ") -> str:
    return f"{url} | {title} | {price} | 2020 | 85.000 km | Beyaz | Konya / Selçuklu | Bugün | Sahibinden"


ROW_A = row(URL_A, "990.000 TL")  # cheap on the row data
ROW_B = row(URL_B, "1.290.000 TL")  # expensive on the row data: still ⏳, never ❌ for its price (U16)
ROW_C = row(URL_C, "1.900.000 TL")  # F2: outside the price band (an objective row-level rejection)
ROW_D = f"{URL_D} | Renault Megane 1.3 TCe Touch EDC | 1.050.000 TL | 2020 | 90.000 km | Gri | İstanbul | - | -"
ROW_REMOVED = f"{URL_REMOVED} | Renault Megane 1.3 TCe Touch EDC | 1.050.000 TL | 2020 | 90.000 km | Gri | - | - | -"
ROW_RETIRED = f"{URL_RETIRED} | Renault Megane 1.3 TCe Touch EDC | 1.050.000 TL | 2020 | 90.000 km | Gri | - | - | -"
ROW_C_OK = row(URL_C, "1.050.000 TL")  # inside the price band (ROW_C is not)


class ForbiddenHttp:
    """ctx.http stand-in: any use is a test failure (the Gözcü sites are never requested)."""

    def __getattr__(self, name: str) -> Any:
        raise AssertionError(f"unexpected HTTP use: http.{name}")

    async def aclose(self) -> None:
        return None


def jpeg(size: tuple[int, int] = (240, 180), color: str = "navy") -> bytes:
    buffer = io.BytesIO()
    Image.new("RGB", size, color).save(buffer, format="JPEG")
    return buffer.getvalue()


def page_text(rows: list[str], *, initial: bool = False, captured: datetime) -> str:
    header = ["URL: https://www.sahibinden.com/toyota-corolla?sorting=date_desc", "Başlık: Corolla",
              f"Yakalama zamanı: {captured.isoformat(timespec='seconds')}", "Kullanıcı notu: -", "Site: sahibinden",
              "İlan no: -", "Sayfa türü: liste", "Gözcü: evet"]
    if initial:
        header.append("Gözcü ilk tarama: evet")
    return ("\n".join(header) + "\n\n--- SAYFA METNİ ---\nsonuç\n\n--- LİSTE SATIRLARI ---\n"
            "# url | başlık | fiyat | yıl | km | renk | il / ilçe | ilan tarihi | kimden\n" + "\n".join(rows) + "\n")


def detail_text(url: str, listing_no: str, *, captured: datetime, price: str = "990.000 TL",
                damage: list[str] | None = None, site: str = "sahibinden") -> str:
    """A listing page the Gözcü opened by itself (extension 1.3 writeDetailCapture: 'ilan' + 'Gözcü detay')."""
    lines = [
        f"URL: {url}",
        f"Başlık: Toyota Corolla 1.8 Hybrid Dream 2020 Model - sahibinden.com'da - {listing_no}",
        f"Yakalama zamanı: {captured.isoformat(timespec='seconds')}", "Kullanıcı notu: -", f"Site: {site}",
        f"İlan no: {listing_no}", "Sayfa türü: ilan", "Gözcü detay: evet", "",
        "--- SAYFA METNİ ---", "Toyota Corolla 1.8 Hybrid Dream", price, "Açıklama",
        "Aracım temizdir, bakımları yetkili serviste yapıldı.", "",
        "--- HASAR ŞEMASI (sayfa kodundan) ---", *(ALL_ORIGINAL if damage is None else damage), "",
        "--- ALANLAR ---", f"İlan No: {listing_no}", f"Fiyat: {price}", "Marka: Toyota", "Seri: Corolla",
        "Model: 1.8 Hybrid Dream", "Yıl: 2020", "KM: 85.000", "Vites: Otomatik", "Yakıt Tipi: Hybrid",
        "Ağır Hasar Kayıtlı: Hayır", "Kimden: Sahibinden", "İl / İlçe: Konya / Selçuklu",
    ]
    return "\n".join(lines) + "\n"


class Captures:
    """Writes Gözcü capture folders and returns the RawInput the watcher would hand over."""

    def __init__(self, base: Path) -> None:
        self.base = base
        self.at = now().replace(microsecond=0) - timedelta(hours=1)

    def make(self, rows: list[str], *, initial: bool = False, photos: dict[str, bytes] | None = None,
             rows_json: list[dict[str, Any]] | None = None, minutes: int = 10) -> RawInput:
        self.at += timedelta(minutes=minutes)
        folder = self.base / f"{self.at:%Y%m%d-%H%M%S}_sahibinden"
        folder.mkdir(parents=True)
        text = page_text(rows, initial=initial, captured=self.at)
        (folder / "sayfa.txt").write_text(text, encoding="utf-8")
        for name, data in (photos or {}).items():
            (folder / name).write_bytes(data)
        if rows_json is not None:
            (folder / "rows.json").write_text(json.dumps(rows_json), encoding="utf-8")
        return RawInput(files=sorted(folder.iterdir()), text=text, channel=Channel.WATCH_FOLDER,
                        received_at=self.at + timedelta(seconds=40))

    def detail(self, url: str, listing_no: str, *, site: str = "sahibinden", photos: int = 2,
               **kwargs: Any) -> RawInput:
        self.at += timedelta(minutes=1)
        folder = self.base / f"{self.at:%Y%m%d-%H%M%S}_{site}_{listing_no}"
        folder.mkdir(parents=True)
        text = detail_text(url, listing_no, captured=self.at, site=site, **kwargs)
        (folder / "sayfa.txt").write_text(text, encoding="utf-8")
        for index in range(1, photos + 1):
            (folder / f"foto-{index:02d}.jpg").write_bytes(jpeg((1200, 900), color=("blue", "maroon", "red")[index % 3]))
        return RawInput(files=sorted(folder.iterdir()), text=text, links=[url], channel=Channel.WATCH_FOLDER,
                        received_at=self.at + timedelta(seconds=30))


def _telegram_on(ctx: AppContext, *, minimal: bool = False) -> None:
    """Telegram configured; U13 card policy (``telegram.minimal: false``) unless asked."""
    settings = ctx.config.settings
    actions.replace_config(ctx, secrets=Secrets.model_validate({"telegram": {"token": "1:A", "chat_id": 5}}),
                           settings=settings.model_copy(update={"telegram": settings.telegram.model_copy(
                               update={"enabled": True, "minimal": minimal})}))


@pytest.fixture
async def gctx(tmp_env: dict[str, str], tmp_path: Path) -> AsyncIterator[AppContext]:
    ctx = await build_context()
    await ctx.http.aclose()
    ctx.http = ForbiddenHttp()
    await tsb.import_xlsx(ctx.db, write_inline_xlsx(tmp_path / "202611R3.xlsx"))
    _telegram_on(ctx)
    try:
        yield ctx
    finally:
        await close_context(ctx)


@pytest.fixture
def caps(tmp_path: Path) -> Captures:
    return Captures(tmp_path / "gelen")


def _pipeline(ctx: AppContext) -> Pipeline:
    assert isinstance(ctx.pipeline, Pipeline)
    return ctx.pipeline


async def _listing_id(ctx: AppContext, source: str, listing_id: str) -> int:
    listing = await repo.find_listing(ctx.db, source, listing_id)
    assert listing is not None and listing.id is not None
    return listing.id


async def _cards(ctx: AppContext) -> dict[int, list[dict[str, Any]]]:
    rows = await ctx.db.fetchall("SELECT listing_id, payload_json FROM outbox WHERE kind = 'verdict' ORDER BY id")
    out: dict[int, list[dict[str, Any]]] = {}
    for r in rows:
        out.setdefault(int(r["listing_id"]), []).append(json.loads(r["payload_json"]))
    return out


async def _evaluations(ctx: AppContext, listing_id: int) -> int:
    return int(await ctx.db.fetchval("SELECT COUNT(*) FROM evaluation WHERE listing_id = ?", (listing_id,)))


def _force(monkeypatch: pytest.MonkeyPatch, category: Category, **extra: Any) -> None:
    """Pin the rules' verdict of every listing with a detail page (the card flow is tested, not the rules)."""
    real = pipeline_module.evaluate

    def fixed(context: Any, **kwargs: Any) -> Evaluation:
        evaluation = real(context, **kwargs)
        if context.row_level or evaluation.category is None:
            return evaluation
        # U24: the pinned verdict is the AI's decision (a strong one: an AI 📞 ARA gets a silent card)
        ai = {"verdict": category.value, "short_reason": "Test kararı.", "strong": True, "details": None}
        scores = evaluation.scores.model_copy(update={"r": -0.10, "extra": {
            **evaluation.scores.extra, "hidden": False, "pending_detail": False, "hard_rule_reject": False,
            "ai_pending": False, "inceleme": None, "authority": "yz", "ai": ai, **extra}})
        return evaluation.model_copy(update={"category": category, "rule_row": 6, "scores": scores})

    monkeypatch.setattr(pipeline_module, "evaluate", fixed)


# --------------------------------------------------------------------------- card policy (pure)


@pytest.mark.parametrize(
    ("category", "user_sent", "shown_before", "expected"),
    [
        (Category.ALINIR, False, False, Delivery.LOUD),
        (Category.ARA, False, False, Delivery.SILENT),
        (Category.RISKLI_UCUZ, False, False, Delivery.SILENT),
        (Category.DOLANDIRICILIK, False, False, Delivery.SILENT),
        (Category.DOLANDIRICILIK, True, False, Delivery.SILENT),
        (Category.ALINMAZ, False, False, None),
        (Category.ALINMAZ, True, False, Delivery.SILENT),
        (Category.ALINMAZ, False, True, None),  # D17: no follow-up correcting an earlier card
        (None, True, True, None),
    ],
)
def test_card_policy(category: Category | None, user_sent: bool, shown_before: bool,
                     expected: Delivery | None) -> None:
    assert card_delivery(category, user_sent=user_sent, shown_before=shown_before) == expected


def test_card_policy_never_sends_pending_or_hidden_listings_in_either_mode(gctx: AppContext) -> None:
    from kelepir.app.pipeline import card_policy

    settings = gctx.config.settings
    for evaluation in (Evaluation(category=Category.ARA, scores=Scores(r=-0.2, row_level=True)),
                       Evaluation(category=Category.ALINMAZ, rule_row=1, scores=Scores(extra={"hard_rule_reject": True})),
                       Evaluation(category=Category.DOLANDIRICILIK)):
        assert card_policy(evaluation, user_sent=False, settings=settings) is None  # U13 mode (fixture)
        minimal = settings.model_copy(update={"telegram": settings.telegram.model_copy(update={"minimal": True})})
        assert card_policy(evaluation, user_sent=False, settings=minimal) is None
        assert card_policy(evaluation, user_sent=True, settings=minimal) is not None  # the user's own: always


def test_had_card_reads_the_marker_and_old_evaluations() -> None:
    assert had_card(Evaluation(category=Category.ARA, scores=Scores(extra={CARD_KEY: "silent"})))
    assert not had_card(Evaluation(category=Category.ALINMAZ, scores=Scores(extra={CARD_KEY: "none"})))
    assert had_card(Evaluation(category=Category.ALINMAZ, scores=Scores(extra={CARD_KEY: "silent"})))  # user-sent
    assert had_card(Evaluation(category=Category.ARA))  # before U13
    assert not had_card(Evaluation(category=Category.ALINMAZ)) and not had_card(None)
    assert not had_card(Evaluation(category=Category.ARA, scores=Scores(extra={"current_stock": True})))


def test_gozcu_change(settings: Any) -> None:
    stored = Listing(source=ListingSource.SAHIBINDEN, source_listing_id="1", visibility=Visibility.ALERT_ONLY,
                     title="Toyota Corolla 1.8 Hybrid Dream", km=85_000,
                     price=PriceInfo(raw="1.100.000 TL", status=PriceStatus.NAKIT, amount=1_100_000, cash=1_100_000))

    def raw(price: str, title: str = "Toyota Corolla 1.8 Hybrid Dream", km: str = "85.000 km") -> RawListing:
        return RawListing(source=ListingSource.SAHIBINDEN, source_listing_id="1", visibility=Visibility.ALERT_ONLY,
                          channel=Channel.USER_SCREEN, title=title, price_text=price, fields={"km": km}, row_level=True)

    assert gozcu_change(stored, raw("1.100.000 TL"), settings) == "same"
    assert gozcu_change(stored, raw("1.090.000 TL"), settings) == "drop"
    assert gozcu_change(stored, raw("1.150.000 TL"), settings) == "changed"
    assert gozcu_change(stored, raw("1.100.000 TL", title="Toyota Corolla 1.8 Hybrid Dream ACİL"), settings) == "changed"
    assert gozcu_change(stored, raw("1.100.000 TL", km="86.000 km"), settings) == "changed"
    assert gozcu_change(stored, raw("-"), settings) == "same"  # no price on the row: nothing to compare
    unknown = stored.model_copy(update={"price": None})
    assert gozcu_change(unknown, raw("1.100.000 TL"), settings) == "drop"  # the price became known


# --------------------------------------------------------------------------- Gözcü rows (U16)


async def test_gozcu_rows_wait_as_pending_and_get_no_card(gctx: AppContext, caps: Captures) -> None:
    pipeline = _pipeline(gctx)
    result = await pipeline.process_input(caps.make([ROW_A, ROW_B, ROW_C, ROW_D, ROW_REMOVED, ROW_RETIRED]))
    assert not result.errors, result.errors
    # the rows of the removed sites (U20, U22) are no listing at all
    assert result.messages == ["Gözcü (sahibinden.com): 4 satır — 4 yeni, 0 fiyatı düşen, 0 değişen, 0 aynı."]
    a, b = await _listing_id(gctx, "sahibinden", "1310352801"), await _listing_id(gctx, "sahibinden", "1310352802")
    c, d = await _listing_id(gctx, "sahibinden", "1310352803"), await _listing_id(gctx, "arabam", "45794801")
    for lid in (a, b, d):
        evaluation = await repo.latest_evaluation(gctx.db, lid)
        assert evaluation is not None and evaluation.category is not None
        assert vv.is_pending(evaluation) and vv.display_label(evaluation) == "⏳ İnceleniyor"
        assert evaluation.scores.extra[CARD_KEY] == "none" and evaluation.delivery is Delivery.SILENT
        listing = await repo.get_listing(gctx.db, lid)
        assert listing is not None and listing.extra.get("gozcu") is True
        assert listing.visibility is Visibility.ALERT_ONLY and not listing.extra.get("detail_known")
    filtered = await repo.latest_evaluation(gctx.db, c)
    assert filtered is not None and filtered.category is None  # outside the price band: Elenenler
    assert await _cards(gctx) == {}  # ⏳ İnceleniyor never gets a card (U16)
    assert await gctx.db.fetchval("SELECT COUNT(*) FROM job") == 0  # row level: no AI
    assert await repo.find_listing(gctx.db, "carvak", "541498") is None
    assert await gctx.db.fetchval("SELECT COUNT(*) FROM listing") == 4
    sites = await repo.get_state(gctx.db, STATE_SITES)
    assert sites["sahibinden"]["last_capture_rows"] == 4
    last = await repo.get_state(gctx.db, STATE_LAST_CAPTURE)
    assert last["site"] == "sahibinden" and last["new"] == 4 and last["initial"] is False


@pytest.mark.parametrize(("site", "row_text"), [("carvak", ROW_REMOVED), ("spoticar", ROW_RETIRED),
                                                ("borusannext", ROW_RETIRED)])
async def test_a_capture_of_a_removed_site_is_ignored(gctx: AppContext, caps: Captures, site: str,
                                                      row_text: str) -> None:
    raw = caps.make([row_text])
    text = raw.text.replace("Site: sahibinden", f"Site: {site}")  # type: ignore[union-attr]
    result = await _pipeline(gctx).process_input(raw.model_copy(update={"text": text}))
    assert result.messages == [f"Gözcü ({site}): bu site izlenmiyor (kullanıcı kaldırdı); yakalama yok sayıldı."]
    assert await gctx.db.fetchval("SELECT COUNT(*) FROM listing") == 0


async def test_a_detail_capture_of_a_removed_site_is_ignored(gctx: AppContext, caps: Captures) -> None:
    result = await _pipeline(gctx).process_input(caps.detail(URL_RETIRED, "541497", site="spoticar"))
    assert result.messages == ["Gözcü (spoticar): bu site izlenmiyor (kullanıcı kaldırdı); yakalama yok sayıldı."]
    assert await gctx.db.fetchval("SELECT COUNT(*) FROM listing") == 0


async def test_row_photos_become_photo_99_and_the_detail_gallery_the_main_photo(
        gctx: AppContext, caps: Captures, tmp_path: Path) -> None:
    pipeline = _pipeline(gctx)
    photos = {"foto-1310352801.jpg": jpeg(color="red"), "satir-c.jpg": jpeg(color="green")}
    rows_json = [{"url": URL_C, "foto": "satir-c.jpg"}]
    await pipeline.process_input(caps.make([ROW_A, ROW_C], photos=photos, rows_json=rows_json))
    a, c = await _listing_id(gctx, "sahibinden", "1310352801"), await _listing_id(gctx, "sahibinden", "1310352803")
    stored = {att["kind"]: att["path"] for att in await repo.list_attachments(gctx.db, a)}
    assert stored == {ATT_PHOTO: f"foto/{a}/99.jpg", ATT_PHOTO_THUMB: f"foto/{a}/99_k.jpg"}  # relative paths
    assert await repo.list_attachments(gctx.db, c) == []  # filtered at F2: no photo kept
    assert ROW_PHOTO_INDEX == 99 and (await pipeline.main_photo(a)).name == "99.jpg"
    # a later capture of the listing page adds its gallery as 01, 02 ...: 01 becomes the main photo
    gallery = tmp_path / "ilan"
    gallery.mkdir()
    (gallery / "foto-01.jpg").write_bytes(jpeg((1200, 900), color="blue"))
    prepared = PreparedInput(raw=RawInput(text="x", channel=Channel.WATCH_FOLDER), workdir=gallery,
                             photos=[gallery / "foto-01.jpg"])
    assert await pipeline._store_capture_photos(a, prepared) == 1
    assert (await pipeline.main_photo(a)).name == "01.jpg"


async def test_a_known_listing_with_the_same_price_only_gets_last_seen(gctx: AppContext, caps: Captures) -> None:
    pipeline = _pipeline(gctx)
    await pipeline.process_input(caps.make([ROW_A, ROW_B]))
    a = await _listing_id(gctx, "sahibinden", "1310352801")
    before = await repo.get_listing(gctx.db, a)
    observations = await gctx.db.fetchval("SELECT COUNT(*) FROM observation")
    outbox = await gctx.db.fetchval("SELECT COUNT(*) FROM outbox")
    second = caps.make([ROW_B, ROW_A], photos={"foto-1310352801.jpg": jpeg(color="red")})
    result = await pipeline.process_input(second)
    assert result.messages == ["Gözcü (sahibinden.com): 2 satır — 0 yeni, 0 fiyatı düşen, 0 değişen, 2 aynı."]
    assert await _evaluations(gctx, a) == 1  # not evaluated again
    assert await gctx.db.fetchval("SELECT COUNT(*) FROM observation") == observations
    assert await gctx.db.fetchval("SELECT COUNT(*) FROM outbox") == outbox  # nothing sent twice
    after = await repo.get_listing(gctx.db, a)
    assert before is not None and after is not None and after.last_seen > before.last_seen
    assert after.last_seen == caps.at  # the capture time ('Yakalama zamanı')
    # the photo missing at the first scan is taken now (the listing is shown)
    assert any(att["kind"] == ATT_PHOTO for att in await repo.list_attachments(gctx.db, a))


async def test_a_price_drop_is_a_material_change_but_a_row_still_waits(gctx: AppContext, caps: Captures) -> None:
    pipeline = _pipeline(gctx)
    await pipeline.process_input(caps.make([ROW_B]))
    b = await _listing_id(gctx, "sahibinden", "1310352802")
    first = await repo.latest_evaluation(gctx.db, b)
    assert first is not None and vv.is_pending(first) and await _cards(gctx) == {}
    result = await pipeline.process_input(caps.make([row(URL_B, "990.000 TL")]))
    assert "1 fiyatı düşen" in result.messages[0]
    latest = await repo.latest_evaluation(gctx.db, b)
    assert latest is not None and latest.id != first.id and vv.is_pending(latest)
    prices = [r["price_cash"] for r in await gctx.db.fetchall(
        "SELECT price_cash FROM observation WHERE listing_id = ? ORDER BY id", (b,))]
    assert prices == [1_290_000, 990_000]
    assert await _cards(gctx) == {}  # still only a row: the card waits for the detail page
    # a price increase is re-evaluated quietly
    await pipeline.process_input(caps.make([row(URL_B, "1.050.000 TL")]))
    assert await _cards(gctx) == {} and await _evaluations(gctx, b) == 3


async def test_first_scan_rows_are_quiet_stock_until_they_change(gctx: AppContext, caps: Captures) -> None:
    pipeline = _pipeline(gctx)
    result = await pipeline.process_input(caps.make([ROW_A, ROW_D], initial=True))
    assert "ilk tarama" in result.messages[0]
    a = await _listing_id(gctx, "sahibinden", "1310352801")
    quiet = await repo.latest_evaluation(gctx.db, a)
    assert quiet is not None and quiet.category is not None and is_current_stock(quiet)
    assert quiet.scores.extra[CARD_KEY] == "none"
    listing = await repo.get_listing(gctx.db, a)
    assert listing is not None and listing.extra["baseline"] is True and listing.extra["gozcu_ilk_tarama"] is True
    assert await _cards(gctx) == {}
    await pipeline.process_input(caps.make([ROW_A]))  # the next scan, unchanged: still stock, still quiet
    assert await _cards(gctx) == {} and await _evaluations(gctx, a) == 1
    await pipeline.process_input(caps.make([row(URL_A, "950.000 TL")]))  # cheaper: news, but still a row
    latest = await repo.latest_evaluation(gctx.db, a)
    assert latest is not None and not is_current_stock(latest) and vv.is_pending(latest)
    # a row waiting for its page: counted in '⏳ Okunuyor', never listed, never a card (round 5; U24
    # cards follow one policy in both Telegram modes)
    assert latest.scores.extra[CARD_KEY] == "none" and vv.group_key(listing, latest) is None
    assert await _cards(gctx) == {}


async def test_paused_gozcu_rows_are_stored_but_never_sent(gctx: AppContext, caps: Captures) -> None:
    await actions.set_paused(gctx.db, True)
    result = await _pipeline(gctx).process_input(caps.make([ROW_A]))
    assert "duraklatıldı" in result.messages[0]
    assert await repo.find_listing(gctx.db, "sahibinden", "1310352801") is not None
    assert await _cards(gctx) == {}


async def test_a_listing_the_user_sent_keeps_getting_its_card(gctx: AppContext, caps: Captures) -> None:
    pipeline = _pipeline(gctx)
    own = RawListing(source=ListingSource.SAHIBINDEN, source_listing_id="1310352802", url=URL_B,
                     visibility=Visibility.ALERT_ONLY, channel=Channel.USER_SCREEN, title="Toyota Corolla 1.8 Hybrid "
                     "Dream - TEMİZ", price_text="1.290.000 TL", fields={"year": "2020", "km": "85.000 km",
                                                                         "city": "Konya"}, row_level=True,
                     observed_at=caps.at)  # sent before the Gözcü's next scan
    await pipeline.process_raw_listings([own], user_sent=True)
    b = await _listing_id(gctx, "sahibinden", "1310352802")
    first = await repo.latest_evaluation(gctx.db, b)
    # U16: a row-level listing is ⏳ İnceleniyor (ARA + pending_detail), never ❌ for its row price,
    # also when the user sent it; his own listing still gets its card (card_policy, user_sent)
    assert first is not None and first.category is Category.ARA
    assert first.scores.extra["pending_detail"] is True and vv.is_pending(first)
    assert first.scores.extra[CARD_KEY] == "silent"
    assert len((await _cards(gctx))[b]) == 1  # the user's own listing: always a card
    await pipeline.process_input(caps.make([row(URL_B, "1.280.000 TL")]))  # Gözcü: cheaper
    latest = await repo.latest_evaluation(gctx.db, b)
    assert latest is not None and latest.id != first.id and vv.is_pending(latest)
    assert len((await _cards(gctx))[b]) == 2


async def test_a_gozcu_status_capture_records_the_state(gctx: AppContext, tmp_path: Path) -> None:
    folder = tmp_path / "gelen" / "20261130-213010_gozcu-durum"
    folder.mkdir(parents=True)
    (folder / "gozcu-durum.json").write_text(json.dumps(
        {"sekmeler": [{"site": "sahibinden", "durum": "izleniyor"}, {"site": "arabam", "durum": "izleniyor"}]}),
        encoding="utf-8")
    result = await _pipeline(gctx).process_input(RawInput(files=[folder / "gozcu-durum.json"],
                                                          channel=Channel.WATCH_FOLDER))
    assert result.messages == ["Gözcü durumu: sahibinden.com izleniyor, arabam.com izleniyor."]
    sites = await repo.get_state(gctx.db, STATE_SITES)
    assert {k: v["state"] for k, v in sites.items()} == {"sahibinden": "izleniyor", "arabam": "izleniyor"}
    broken = folder / "gozcu-durum-2.json"
    broken.write_text("{bozuk", encoding="utf-8")
    bad = await _pipeline(gctx).process_input(RawInput(files=[broken], channel=Channel.WATCH_FOLDER))
    assert bad.errors == ["gozcu-durum-2.json: Gözcü durum dosyası okunamadı."]


# --------------------------------------------------------------------------- Gözcü detail pages (U20)


async def test_a_gozcu_detail_page_completes_its_row_listing(gctx: AppContext, caps: Captures) -> None:
    pipeline = _pipeline(gctx)
    await pipeline.process_input(caps.make([ROW_A], photos={"foto-1310352801.jpg": jpeg(color="red")}))
    a = await _listing_id(gctx, "sahibinden", "1310352801")
    rows_before = await gctx.db.fetchval("SELECT COUNT(*) FROM listing")
    result = await pipeline.process_input(caps.detail(URL_A, "1310352801"))
    assert not result.errors, result.errors
    assert await gctx.db.fetchval("SELECT COUNT(*) FROM listing") == rows_before  # merged, no second listing
    listing = await repo.get_listing(gctx.db, a)
    assert listing is not None and listing.extra.get("detail_known") is True
    assert listing.extra.get("gozcu_detay") is True and not listing.extra.get("user_sent")
    evaluation = await repo.latest_evaluation(gctx.db, a)
    assert evaluation is not None and not evaluation.scores.row_level and not vv.is_pending(evaluation)
    assert any(m.startswith("Gözcü detay (sahibinden.com): ") and "(satırla birleşti)" in m for m in result.messages)
    # the page's diagram is read: 13 listing-sourced part statuses, no EXTRACT (no screenshots)
    facts = await repo.get_facts(gctx.db, a)
    assert sum(1 for f in facts if f.field == "damage.hood") >= 1
    assert await gctx.db.fetchval("SELECT COUNT(*) FROM claude_run") == 0
    # its photos are the listing's gallery now (01 = main photo), the row thumbnail stays 99
    names = sorted(Path(att["path"]).name for att in await repo.list_attachments(gctx.db, a)
                   if att["kind"] == ATT_PHOTO)
    assert names == ["01.jpg", "02.jpg", "99.jpg"] and (await pipeline.main_photo(a)).name == "01.jpg"
    sites = await repo.get_state(gctx.db, STATE_SITES)
    assert sites["sahibinden"]["details_today"] == 1 and sites["sahibinden"]["last_detail_listing"] == a
    # the automatic AI review is queued (lane A) unless the rules hid the listing
    jobs = await gctx.db.fetchall("SELECT lane, kind FROM job WHERE listing_id = ?", (a,))
    if evaluation.category is not None and not vv.is_hidden(evaluation):
        assert [(j["lane"], j["kind"]) for j in jobs] == [("A", "analyze")]
    else:
        assert jobs == []


async def test_a_detail_page_turns_a_waiting_row_into_a_card(gctx: AppContext, caps: Captures,
                                                             monkeypatch: pytest.MonkeyPatch) -> None:
    _telegram_on(gctx, minimal=True)  # the default mode
    _force(monkeypatch, Category.ALINIR, firsat=True, report_evidence=None,
           first_action="📄 Ekspertiz raporu iste")
    pipeline = _pipeline(gctx)
    await pipeline.process_input(caps.make([ROW_A], photos={"foto-1310352801.jpg": jpeg(color="red")}))
    a = await _listing_id(gctx, "sahibinden", "1310352801")
    assert await _cards(gctx) == {}  # the row waits (⏳)
    await pipeline.process_input(caps.detail(URL_A, "1310352801"))
    [card] = (await _cards(gctx))[a]
    assert card["category"] == "ALINIR" and card["firsat"] is True and card["delivery"] == "loud"
    lines = card["card"].splitlines()
    assert lines[0] == "⭐ <b>FIRSAT</b>" and lines[3] == "💰 <b>990.000 TL</b>"
    assert lines[4] == "🤝 Teklif: 960.000 TL"
    assert "🎨 Boya: yok" in lines and card["url"] == URL_A
    assert card["photo"] and Path(card["photo"]).name == "01.jpg"  # the first card carries the main photo
    assert card["headline"].startswith("⭐ FIRSAT · ") and card["headline"].endswith("→ 📄 Ekspertiz raporu iste")
    # the same page read again: no second card
    await pipeline.process_input(caps.detail(URL_A, "1310352801"))
    assert len((await _cards(gctx))[a]) == 1


async def test_an_upgrade_after_the_detail_is_a_second_card(gctx: AppContext, caps: Captures,
                                                            monkeypatch: pytest.MonkeyPatch) -> None:
    _telegram_on(gctx, minimal=True)
    _force(monkeypatch, Category.ARA, tier="P1")
    pipeline = _pipeline(gctx)
    await pipeline.process_input(caps.make([ROW_A]))
    await pipeline.process_input(caps.detail(URL_A, "1310352801"))
    a = await _listing_id(gctx, "sahibinden", "1310352801")
    assert [c["category"] for c in (await _cards(gctx))[a]] == ["ARA"]  # P1, r = -10 %: a silent 📞 card
    _force(monkeypatch, Category.ALINIR)  # e.g. the seller's answer cleared the open question
    await pipeline.reevaluate(a, reason="test")
    assert [c["category"] for c in (await _cards(gctx))[a]] == ["ARA", "ALINIR"]  # 📞 -> ✅: second card


async def test_a_hidden_detail_is_never_a_card_and_lands_on_elenenler(gctx: AppContext, caps: Captures) -> None:
    _telegram_on(gctx, minimal=True)
    pipeline = _pipeline(gctx)
    await pipeline.process_input(caps.make([ROW_A]))
    hood = [line.replace("Motor Kaputu: Orijinal", "Motor Kaputu: Değişmiş") for line in ALL_ORIGINAL]
    await pipeline.process_input(caps.detail(URL_A, "1310352801", damage=hood))
    a = await _listing_id(gctx, "sahibinden", "1310352801")
    evaluation = await repo.latest_evaluation(gctx.db, a)
    assert evaluation is not None and vv.is_hidden(evaluation)  # U15: a replaced hood is never shown
    assert await _cards(gctx) == {}
    assert await gctx.db.fetchval("SELECT COUNT(*) FROM job WHERE listing_id = ?", (a,)) == 0  # no AI for it
    hidden = await queries.hidden_rows(gctx.db, since=now() - timedelta(days=1))
    assert [r.listing_id for r in hidden] == [a]  # 'Elenenler' with its reason
    assert a not in {r.listing_id for r in (await queries.listing_page(gctx.db, queries.ListFilter())).rows}


async def test_a_detail_without_a_row_is_keyed_like_a_row(gctx: AppContext, caps: Captures) -> None:
    """The Gözcü may read a page whose row was never stored (e.g. page 2): it is keyed by the row rule, so
    the next scan's row merges into it."""
    pipeline = _pipeline(gctx)
    await pipeline.process_input(caps.detail(URL_D, "45794801", site="arabam"))
    listing = await repo.find_listing(gctx.db, "arabam", "45794801")
    assert listing is not None and listing.extra.get("detail_known") is True
    result = await pipeline.process_input(caps.make([ROW_D]))
    assert "0 yeni" in result.messages[0]  # the row found the detail listing
    assert await gctx.db.fetchval("SELECT COUNT(*) FROM listing") == 1


async def test_an_unreadable_detail_page_is_listed_as_unevaluated(gctx: AppContext, caps: Captures,
                                                                  tmp_path: Path) -> None:
    folder = tmp_path / "gelen" / "20261130-120000_sahibinden_1310352809"
    folder.mkdir(parents=True)
    text = ("URL: https://www.sahibinden.com/ilan/1310352809/detay\nBaşlık: -\nKullanıcı notu: -\nSite: sahibinden\n"
            "İlan no: 1310352809\nSayfa türü: ilan\nGözcü detay: evet\n\n--- SAYFA METNİ ---\n\n")
    (folder / "sayfa.txt").write_text(text, encoding="utf-8")
    result = await _pipeline(gctx).process_input(RawInput(files=[folder / "sayfa.txt"], text=text,
                                                          channel=Channel.WATCH_FOLDER))
    assert result.errors == ["Gözcü ilan sayfasını açtı ama sayfa metninden ilan bilgisi okunamadı."]
    [item] = await unevaluated.list_unevaluated(gctx.db)
    assert item.channel == "gozcu" and item.link == "https://www.sahibinden.com/ilan/1310352809/detay"


# --------------------------------------------------------------------------- rows.json detail_queued (1.3)


def test_the_detail_queue_flag_rule() -> None:
    at = datetime(2026, 11, 30, 21, 30, tzinfo=tr_tz())
    assert detail_queue_update(None, {DETAIL_QUEUED_KEY: True}, first_seen=None, at=at) == {}  # unknown: no change
    assert detail_queue_update(True, None, first_seen=None, at=at) == {DETAIL_QUEUED_KEY: True,
                                                                       DETAIL_QUEUED_AT_KEY: to_db(at)}
    assert detail_queue_update(False, None, first_seen=None, at=at) == {DETAIL_QUEUED_KEY: False}
    assert detail_queue_update(False, {DETAIL_QUEUED_KEY: False}, first_seen=None, at=at) == {}
    # a re-priced row says False while its listing still waits in the extension's queue (24 h)
    waiting = {DETAIL_QUEUED_KEY: True, DETAIL_QUEUED_AT_KEY: to_db(at - timedelta(hours=3))}
    assert detail_queue_update(False, waiting, first_seen=None, at=at) == {}
    over = {DETAIL_QUEUED_KEY: True, DETAIL_QUEUED_AT_KEY: to_db(at - timedelta(hours=25))}
    assert detail_queue_update(False, over, first_seen=None, at=at) == {DETAIL_QUEUED_KEY: False}
    # without a queue time the listing's first sighting counts
    assert detail_queue_expired({DETAIL_QUEUED_KEY: True}, first_seen=at - timedelta(hours=24), at=at)
    assert not detail_queue_expired({DETAIL_QUEUED_KEY: True}, first_seen=at - timedelta(hours=23), at=at)
    assert not detail_queue_expired({}, first_seen=None, at=at)


async def test_rows_json_says_which_rows_wait_for_their_page(gctx: AppContext, caps: Captures) -> None:
    """Extension 1.3 rows.json ``detail_queued``: a queued row (True) and a row without the field wait
    (counted in '⏳ Okunuyor'); round 5: a row the Gözcü will not open (False) is never shown - hidden
    (Elenenler: 'ilan açılıp okunmadı'), never a 📞 / ❌ from its row data."""
    pipeline = _pipeline(gctx)
    rows_json = [{"url": URL_A, "listing_id": "1310352801", "photo": None, "detail_queued": True},
                 {"url": URL_B, "listing_id": "1310352802", "photo": None, "detail_queued": False}]
    await pipeline.process_input(caps.make([ROW_A, ROW_B, ROW_C_OK], rows_json=rows_json))
    a, b = await _listing_id(gctx, "sahibinden", "1310352801"), await _listing_id(gctx, "sahibinden", "1310352802")
    c = await _listing_id(gctx, "sahibinden", "1310352803")
    stored = {lid: await repo.get_listing(gctx.db, lid) for lid in (a, b, c)}
    assert stored[a] is not None and stored[a].extra[DETAIL_QUEUED_KEY] is True
    assert stored[a].extra[DETAIL_QUEUED_AT_KEY] == to_db(caps.at)  # the capture time
    assert stored[b] is not None and stored[b].extra[DETAIL_QUEUED_KEY] is False
    assert stored[c] is not None and DETAIL_QUEUED_KEY not in stored[c].extra  # unknown
    verdicts = {lid: await repo.latest_evaluation(gctx.db, lid) for lid in (a, b, c)}
    assert vv.is_pending(verdicts[a]) and vv.is_pending(verdicts[c])
    not_coming = verdicts[b]
    assert not_coming is not None and vv.is_hidden(not_coming) and not vv.is_pending(not_coming)
    assert not_coming.rule_row == 5 and not_coming.scores.row_level  # still a row-level verdict
    assert "açılıp okunmadı" in (vv.hidden_reason(not_coming) or "")
    assert vv.group_key(stored[b], not_coming) is None
    assert await queries.pending_count(gctx.db) == 2  # a and c wait for their page


async def test_a_known_row_the_gozcu_will_not_open_leaves_pending(gctx: AppContext, caps: Captures) -> None:
    pipeline = _pipeline(gctx)
    await pipeline.process_input(caps.make([ROW_A]))  # no rows.json: unknown, ⏳
    a = await _listing_id(gctx, "sahibinden", "1310352801")
    first = await repo.latest_evaluation(gctx.db, a)
    assert first is not None and vv.is_pending(first)
    rows_json = [{"url": URL_A, "listing_id": "1310352801", "detail_queued": False}]
    result = await pipeline.process_input(caps.make([ROW_A], rows_json=rows_json))
    assert "1 aynı" in result.messages[0]  # the same row: no material change ...
    listing = await repo.get_listing(gctx.db, a)
    latest = await repo.latest_evaluation(gctx.db, a)
    assert listing is not None and listing.extra[DETAIL_QUEUED_KEY] is False
    assert latest is not None and latest.id != first.id and not vv.is_pending(latest)  # ... but it leaves ⏳


async def test_a_queued_row_whose_page_never_came_leaves_pending_after_24_hours(gctx: AppContext,
                                                                                caps: Captures) -> None:
    _telegram_on(gctx, minimal=True)
    pipeline = _pipeline(gctx)
    rows_json = [{"url": URL_A, "listing_id": "1310352801", "detail_queued": True}]
    await pipeline.process_input(caps.make([ROW_A], rows_json=rows_json))
    a = await _listing_id(gctx, "sahibinden", "1310352801")
    first = await repo.latest_evaluation(gctx.db, a)
    assert first is not None and vv.is_pending(first) and await _cards(gctx) == {}
    assert await pipeline.expire_detail_queue(at=caps.at + timedelta(hours=23)) == []  # still waiting
    assert await pipeline.expire_detail_queue(at=caps.at + timedelta(hours=24, minutes=1)) == [a]
    listing = await repo.get_listing(gctx.db, a)
    latest = await repo.latest_evaluation(gctx.db, a)
    assert listing is not None and listing.extra[DETAIL_QUEUED_KEY] is False
    assert latest is not None and latest.id != first.id and not vv.is_pending(latest)
    cards = (await _cards(gctx)).get(a, [])
    assert len(cards) == (0 if latest.scores.extra[CARD_KEY] == "none" else 1)  # the card policy decides
    assert await sched.detail_queue_job(gctx, at=caps.at + timedelta(hours=30)) == []  # once
    assert sched.build_scheduler(gctx).get_job("gozcu_detail_queue") is not None


async def test_a_detail_capture_ends_the_wait_before_the_expiry(gctx: AppContext, caps: Captures) -> None:
    pipeline = _pipeline(gctx)
    rows_json = [{"url": URL_A, "listing_id": "1310352801", "detail_queued": True}]
    await pipeline.process_input(caps.make([ROW_A], rows_json=rows_json))
    await pipeline.process_input(caps.detail(URL_A, "1310352801"))
    a = await _listing_id(gctx, "sahibinden", "1310352801")
    evaluations = await _evaluations(gctx, a)
    assert await pipeline.expire_detail_queue(at=caps.at + timedelta(hours=25)) == []  # detail known
    assert await _evaluations(gctx, a) == evaluations


# --------------------------------------------------------------------------- deep results (U13)


class _FakeClaudeResult:
    structured_output: dict[str, Any] = {}
    num_turns = 1
    total_cost_usd = 0.0
    schema_errors: list[str] = []

    def usage_summary(self) -> dict[str, Any]:
        return {}


@pytest.mark.parametrize(
    ("user_sent", "deep_category", "published"),
    [(False, Category.ARA, False), (False, Category.ALINMAZ, True), (True, Category.ARA, True)],
)
async def test_a_deep_result_is_sent_when_it_changes_the_category_or_the_user_waits(
        gctx: AppContext, monkeypatch: pytest.MonkeyPatch, user_sent: bool, deep_category: Category,
        published: bool) -> None:
    pipeline = _pipeline(gctx)
    renew = RawListing(source=ListingSource.RENEW, source_listing_id="R-9", visibility=Visibility.FULL_INVENTORY,
                       channel=Channel.CORPORATE, title="Toyota Corolla 1.8 Hybrid Dream 2020",
                       price_text="1.050.000 TL", fields={"make": "Toyota", "model": "Corolla"})
    lid, _norm = await pipeline._ingest(renew, user_sent=user_sent, has_report=False)
    quick = Evaluation(listing_id=lid, stage=Stage.QUICK, category=Category.ARA,
                       scores=Scores(extra={CARD_KEY: "silent"}))
    await repo.save_evaluation(gctx.db, lid, quick)
    listing = await repo.get_listing(gctx.db, lid)
    sent: list[Category | None] = []

    async def fake_run(*args: Any, **kwargs: Any) -> _FakeClaudeResult:
        return _FakeClaudeResult()

    async def fake_evaluate(listing_id: int, **kwargs: Any) -> tuple[Any, Evaluation]:
        return listing, Evaluation(id=999, listing_id=listing_id, stage=Stage.DEEP, category=deep_category)

    async def fake_publish(listing: Any, evaluation: Evaluation, **kwargs: Any) -> bool:
        sent.append(evaluation.category)
        return True

    monkeypatch.setattr(pipeline_module.claude_cli, "run_claude", fake_run)
    monkeypatch.setattr(pipeline, "_evaluate", fake_evaluate)
    monkeypatch.setattr(pipeline, "_publish", fake_publish)
    at = datetime(2026, 11, 30, 21, 0, tzinfo=tr_tz())
    job = Job(id=1, listing_id=lid, lane=JobLane.A, kind=JobKind.ANALYZE, idem_key="k", created_at=at, updated_at=at)
    await pipeline.handle_analyze(job)
    assert sent == ([deep_category] if published else [])
