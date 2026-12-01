"""Telegram minimal mode end to end (decisions.md U14, D17 and the Telegram policy after U15-U21), real
YAML config, temp data dir, inline TSB sample, an HTTP client that fails on any use:

- the 📞 ARA verdicts of 2026-11-30 on the server (P4 cars, 'fiyat güveni düşük, piyasanın %20-40
  altında görünüyor') get no card (model priority P4); a cheap new Gözcü row waits as ⏳ İnceleniyor
  without a card, and once the Gözcü has read its page (U20) the real opportunity gets one card in the
  U14 layout (+ 🤝 Teklif, U17) with the [🔗 İlana git] [📋 Detay] buttons, again only after a 3 %
  price drop;
- the card policy of the pipeline (user-sent listings always get their card, no ❌ follow-up, never
  a card for ⏳ İnceleniyor or a hidden listing);
- only the critical alerts: Gözcü verification wall (reminders >= 6 h apart), Gözcü silent (>= 6 h
  apart), Claude login; no recovery notes, no tab errors, no routine alerts.
"""

from __future__ import annotations

import io
import json
from collections.abc import AsyncIterator
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from helpers_ui import FakeTelegramBot
from helpers_valuation import SAMPLE_ROWS, write_inline_xlsx
from PIL import Image

from kelepir.app import gozcu as monitor
from kelepir.app import pipeline as pipeline_module
from kelepir.app.main import build_context, close_context
from kelepir.app.pipeline import CARD_KEY, CARD_SKIP_KEY, AiVerdict, Pipeline, _ai_basis_of, card_policy
from kelepir.app.runtime import CRITICAL_ALERT_KINDS, send_alert
from kelepir.config.settings import Secrets
from kelepir.core.context import AppContext
from kelepir.core.enums import Category, Channel, Confidence, Delivery, JobKind, JobLane, ListingSource, Stage, Tier
from kelepir.core.enums import Visibility
from kelepir.core.models import Evaluation, Job, RawInput, RawListing, Scores
from kelepir.core.timeutil import now, tr_tz
from kelepir.db import repo
from kelepir.ingest.gozcu import STATE_ALERTS, GozcuStatus, parse_status
from kelepir.notify import actions
from kelepir.notify import verdicts as vv
from kelepir.notify.telegram_bot import TelegramBot
from kelepir.valuation import tsb

# TSB values for the P4 cars of the server case (the inline sample has none): with a K and no
# comparable listings their fair value is a low-confidence prior.
P4_TSB_ROWS = [
    (157, 4101, "VOLKSWAGEN", "PASSAT 1.6 TDI BMT COMFORTLINE DSG", {2014: 1_420_000}),
    (100, 4102, "FIAT", "FREEMONT 2.0 MULTIJET URBAN AWD AT", {2014: 1_380_000}),
    (100, 4103, "FIAT", "500L 1.6 MULTIJET CROSS PLUS DCT", {2017: 1_390_000}),
]
P4_CARS = [
    # U26 (2026-11-30): above 200,000 km a car is hidden, so the server's 254,000 km Passat became 196,000 km.
    ("Volkswagen", "Passat", "1.6 TDI BlueMotion Comfortline", "2014", "196000", "975.000 TL", "Ankara"),
    ("Fiat", "Freemont", "2.0 Multijet Urban AWD", "2014", "180000", "960.000 TL", "İzmir"),
    ("Fiat", "500L", "1.6 Multijet Cross Plus", "2017", "120000", "955.000 TL", "Konya"),
]
COROLLA_PRICES = [1_180_000, 1_195_000, 1_210_000, 1_225_000, 1_199_000, 1_240_000, 1_185_000, 1_230_000,
                  1_215_000, 1_205_000, 1_250_000, 1_190_000]
CHEAP_ID = "1310355001"
T0 = datetime(2026, 12, 1, 10, 0, tzinfo=tr_tz())


class ForbiddenHttp:
    """ctx.http stand-in: any use is a test failure."""

    def __getattr__(self, name: str) -> Any:
        raise AssertionError(f"unexpected HTTP use: http.{name}")

    async def aclose(self) -> None:
        return None


def _telegram_on(ctx: AppContext, *, minimal: bool | None = None) -> None:
    settings = ctx.config.settings
    changes: dict[str, Any] = {"enabled": True}
    if minimal is not None:
        changes["minimal"] = minimal
    actions.replace_config(ctx, secrets=Secrets.model_validate({"telegram": {"token": "1:A", "chat_id": 5}}),
                           settings=settings.model_copy(update={"telegram": settings.telegram.model_copy(
                               update=changes)}))


@pytest.fixture
async def mctx(tmp_env: dict[str, str], tmp_path: Path) -> AsyncIterator[AppContext]:
    ctx = await build_context()
    await ctx.http.aclose()
    ctx.http = ForbiddenHttp()
    await tsb.import_xlsx(ctx.db, write_inline_xlsx(tmp_path / "202611R3.xlsx", [*SAMPLE_ROWS, *P4_TSB_ROWS]))
    _telegram_on(ctx)  # config/settings.yaml: telegram.minimal is on by default
    assert ctx.config.settings.telegram.minimal
    try:
        yield ctx
    finally:
        await close_context(ctx)


def _pipeline(ctx: AppContext) -> Pipeline:
    assert isinstance(ctx.pipeline, Pipeline)
    return ctx.pipeline


async def _cards(ctx: AppContext) -> list[dict[str, Any]]:
    rows = await ctx.db.fetchall("SELECT listing_id, payload_json FROM outbox WHERE kind = 'verdict' ORDER BY id")
    return [{"listing_id": r["listing_id"], **json.loads(r["payload_json"])} for r in rows]


async def _texts(ctx: AppContext) -> list[str]:
    rows = await ctx.db.fetchall("SELECT dedupe_key FROM outbox WHERE kind = 'text' ORDER BY id")
    return [str(r["dedupe_key"]) for r in rows]


def _corporate(index: int, make: str, model: str, version: str, year: str, km: str, price: str,
               city: str) -> RawListing:
    ident = f"OT-{index}"
    return RawListing(
        source=ListingSource.OTOKOC, source_listing_id=ident, visibility=Visibility.FULL_INVENTORY,
        channel=Channel.CORPORATE, title=f"{make} {model} {version} {year}", price_text=price,
        description="Kaput orijinal, tavan orijinal. Ağır hasar kaydı yoktur.",
        fields={"make": make, "model": model, "version": version, "year": year, "km": km, "gearbox": "Otomatik",
                "fuel": "Dizel", "heavy_damage": "Hayır", "city": city, "body": "Sedan"},
        extra={"source_url": f"https://www.otokocikinciel.com/ilan/{ident.lower()}"},
    )


# --------------------------------------------------------------------------- the server case (regression)


@pytest.mark.parametrize("minimal", [True, False])
async def test_the_low_confidence_p4_ara_cars_of_the_server_get_no_card(mctx: AppContext, minimal: bool) -> None:
    _telegram_on(mctx, minimal=minimal)
    result = await _pipeline(mctx).process_raw_listings([_corporate(i, *car) for i, car in enumerate(P4_CARS)])
    assert not result.errors
    for evaluation in result.evaluations:
        # exactly the server's verdicts: 📞 ARA, decision row 9, P4, low price confidence, 20-40 % 'cheap'
        assert evaluation.category is Category.ARA and evaluation.rule_row == 9 and evaluation.tier is Tier.P4
        assert evaluation.scores.price_confidence is Confidence.LOW and -0.40 <= (evaluation.scores.r or 0) <= -0.20
        # U24: '📞 ARA · 🤖 AI değerlendiriyor' (very cheap P3/P4 cars go to the AI, round 5), the rules' row-9
        # reason stays as information; no card in either mode until the AI decides
        assert evaluation.reasons[0].code == "yz_bekleniyor" and evaluation.scores.extra["ai_pending"] is True
        assert evaluation.reasons[1].message.startswith("fiyat teyidi gerekli: fiyat güveni düşük, piyasanın %")
        assert evaluation.scores.extra[CARD_KEY] == "none" and evaluation.delivery is Delivery.SILENT
        skip = evaluation.scores.extra[CARD_SKIP_KEY]
        assert len(skip) == 1 and skip[0].startswith("🤖 AI kararı bekleniyor")
    assert len(await _cards(mctx)) == 0


# --------------------------------------------------------------------------- Gözcü rows: a real opportunity


class Captures:
    """Gözcü result-page captures as the watcher hands them over (extension 1.2 format)."""

    def __init__(self, base: Path) -> None:
        self.base = base
        self.at = now().replace(microsecond=0) - timedelta(hours=3)

    def make(self, rows: list[str], *, initial: bool = False, photos: dict[str, bytes] | None = None) -> RawInput:
        self.at += timedelta(minutes=10)
        folder = self.base / f"{self.at:%Y%m%d-%H%M%S}_sahibinden"
        folder.mkdir(parents=True)
        head = ["URL: https://www.sahibinden.com/otomobil?sorting=date_desc", "Başlık: Otomobil",
                f"Yakalama zamanı: {self.at.isoformat(timespec='seconds')}", "Kullanıcı notu: -", "Site: sahibinden",
                "İlan no: -", "Sayfa türü: liste", "Gözcü: evet", *(["Gözcü ilk tarama: evet"] if initial else [])]
        text = ("\n".join(head) + "\n\n--- SAYFA METNİ ---\nsonuç\n\n--- LİSTE SATIRLARI ---\n"
                "# url | başlık | fiyat | yıl | km | renk | il / ilçe | ilan tarihi | kimden\n" + "\n".join(rows) + "\n")
        (folder / "sayfa.txt").write_text(text, encoding="utf-8")
        for name, data in (photos or {}).items():
            (folder / name).write_bytes(data)
        return RawInput(files=sorted(folder.iterdir()), text=text, channel=Channel.WATCH_FOLDER,
                        received_at=self.at + timedelta(seconds=40))

    def detail(self, ident: str, price: int) -> RawInput:
        """The listing page the Gözcü opened by itself (U20, 'Gözcü detay: evet'): clean damage diagram."""
        self.at += timedelta(minutes=1)
        folder = self.base / f"{self.at:%Y%m%d-%H%M%S}_sahibinden_{ident}"
        folder.mkdir(parents=True)
        amount = f"{price:,} TL".replace(",", ".")
        parts = ["Ön Tampon", "Motor Kaputu", "Tavan", "Sağ Ön Çamurluk", "Sağ Ön Kapı", "Sağ Arka Kapı",
                 "Sağ Arka Çamurluk", "Sol Ön Çamurluk", "Sol Ön Kapı", "Sol Arka Kapı", "Sol Arka Çamurluk",
                 "Bagaj Kapağı", "Arka Tampon"]
        lines = [f"URL: {_url(ident)}", f"Başlık: Toyota Corolla 1.8 Hybrid Dream - sahibinden.com'da - {ident}",
                 f"Yakalama zamanı: {self.at.isoformat(timespec='seconds')}", "Kullanıcı notu: -", "Site: sahibinden",
                 f"İlan no: {ident}", "Sayfa türü: ilan", "Gözcü detay: evet", "", "--- SAYFA METNİ ---",
                 "Toyota Corolla 1.8 Hybrid Dream", amount, "Açıklama", "Bakımları yetkili serviste yapıldı.", "",
                 "--- HASAR ŞEMASI (sayfa kodundan) ---", *(f"{part}: Orijinal" for part in parts), "",
                 "--- ALANLAR ---", f"İlan No: {ident}", f"Fiyat: {amount}", "Marka: Toyota", "Seri: Corolla",
                 "Model: 1.8 Hybrid Dream", "Yıl: 2020", "KM: 85.000", "Vites: Otomatik", "Yakıt Tipi: Hybrid",
                 "Ağır Hasar Kayıtlı: Hayır", "Kimden: Sahibinden", "İl / İlçe: Konya / Selçuklu"]
        text = "\n".join(lines) + "\n"
        (folder / "sayfa.txt").write_text(text, encoding="utf-8")
        (folder / "foto-01.jpg").write_bytes(_jpeg())
        return RawInput(files=sorted(folder.iterdir()), text=text, links=[_url(ident)], channel=Channel.WATCH_FOLDER,
                        received_at=self.at + timedelta(seconds=30))


def _url(ident: str) -> str:
    return f"https://www.sahibinden.com/ilan/vasita-otomobil-toyota-corolla-1-8-hybrid-dream-{ident}/detay"


def _row(ident: str, price: int, *, year: int = 2020, km: int = 85_000, title: str = "1.8 Hybrid Dream") -> str:
    amount = f"{price:,} TL".replace(",", ".")
    return " | ".join([_url(ident), title, amount, str(year), f"{km:,} km".replace(",", "."), "Beyaz",
                       "Konya / Selçuklu", "Bugün", "-"])


def _jpeg() -> bytes:
    buffer = io.BytesIO()
    Image.new("RGB", (240, 180), "red").save(buffer, format="JPEG")
    return buffer.getvalue()


async def _decide(pipeline: Pipeline, listing_id: int, verdict: str) -> Evaluation:
    """A fake AI decision (U24), evaluated and published like the deep job does (no claude call)."""
    previous = await repo.latest_evaluation(pipeline.db, listing_id)
    listing = await repo.get_listing(pipeline.db, listing_id)
    assert listing is not None
    basis = _ai_basis_of(listing, await repo.get_facts(pipeline.db, listing_id))
    decision = {"verdict": verdict, "short_reason": "Temiz Corolla Hybrid, değerinin altında.", "strong": False,
                "details": {"why": ["temiz"], "checks": [], "opening": None, "target": None, "ceiling": None,
                            "questions": []}}
    res = await pipeline._evaluate(listing_id, stage=Stage.DEEP, ai=AiVerdict(Category(verdict), [], None, decision),
                                   ai_basis=basis)
    assert res is not None
    await pipeline._publish(res[0], res[1], previous=previous)
    return res[1]


_VERDICT_LINES = {("ALINIR", True): "⭐ <b>FIRSAT</b>", ("ALINIR", False): "✅ <b>ALINIR</b>",
                  ("ARA", False): "📞 <b>ARA</b>", ("RISKLI_UCUZ", False): "⚠️ <b>RİSKLİ AMA UCUZ</b>"}


async def test_a_real_opportunity_gets_one_card_with_two_buttons_and_again_after_a_three_percent_drop(
        mctx: AppContext, tmp_path: Path) -> None:
    pipeline = _pipeline(mctx)
    caps = Captures(tmp_path / "gelen")
    # the first scan of the search: twelve comparable Corolla Hybrids (medium price confidence), quietly
    stock = [_row(str(1310354000 + i), price, year=2019 + i % 3, km=70_000 + 7_000 * i)
             for i, price in enumerate(COROLLA_PRICES)]
    await pipeline.process_input(caps.make(stock, initial=True))
    assert await _cards(mctx) == []
    # a new, cheap row with its thumbnail: P1, ~15 % below the market, but only a row: ⏳ İnceleniyor (U16)
    await pipeline.process_input(caps.make([_row(CHEAP_ID, 1_040_000)], photos={f"foto-{CHEAP_ID}.jpg": _jpeg()}))
    listing = await repo.find_listing(mctx.db, "sahibinden", CHEAP_ID)
    assert listing is not None and listing.id is not None
    row_eval = await repo.latest_evaluation(mctx.db, listing.id)
    assert row_eval is not None and row_eval.tier is Tier.P1 and vv.is_pending(row_eval)
    assert row_eval.scores.extra[CARD_KEY] == "none" and await _cards(mctx) == []
    # the Gözcü opens the listing (U20): its page is read with the real rules -> one card
    result = await pipeline.process_input(caps.detail(CHEAP_ID, 1_040_000))
    assert not result.errors, result.errors
    evaluation = await repo.latest_evaluation(mctx.db, listing.id)
    assert evaluation is not None and not vv.is_pending(evaluation) and not vv.is_hidden(evaluation)
    # U24: the read page waits for the AI ('📞 ARA · 🤖 AI değerlendiriyor', no card); its decision is the card
    assert vv.is_ai_pending(evaluation) and await _cards(mctx) == []
    evaluation = await _decide(pipeline, listing.id, "ALINIR")
    assert evaluation.category is Category.ALINIR and vv.ai_short_reason(evaluation)
    assert CARD_SKIP_KEY not in evaluation.scores.extra
    [card] = await _cards(mctx)
    loud = evaluation.category is Category.ALINIR
    assert card["listing_id"] == listing.id and card["url"] == _url(CHEAP_ID)
    assert card["delivery"] == ("loud" if loud else "silent") == evaluation.scores.extra[CARD_KEY]
    lines = card["card"].split("\n")
    assert lines[0] == _VERDICT_LINES[(card["category"], vv.is_firsat(evaluation))]
    assert lines[1].startswith("<b>Toyota Corolla 1.8 Hybrid") and lines[1].endswith("</b>")
    # U17: one line after the price, 1,040,000 - max(25,000, 3 %) = 1,008,800 -> 1,005,000
    assert lines[2:5] == ["2020 · 85.000 km", "💰 <b>1.040.000 TL</b>", "🤝 Teklif: 1.005.000 TL"]
    assert "🎨 Boya: yok" in lines and "Konya" not in card["card"]
    # delivered through the real bot: the photo on top, one row of buttons [🔗 İlana git] [📋 Detay]
    fake = FakeTelegramBot()
    assert await TelegramBot(mctx, bot=fake).flush_outbox() == 1
    method, kwargs = fake.calls[0]
    assert method == "send_photo" and kwargs["caption"] == card["card"]
    assert kwargs["disable_notification"] is not loud
    [[link, detail], [follow]] = kwargs["reply_markup"].inline_keyboard
    assert (follow.text, follow.callback_data) == ("⭐ Takibe al", f"tk:{listing.id}")
    assert (link.text, link.url) == ("🔗 İlana git", _url(CHEAP_ID))
    assert (detail.text, detail.callback_data) == ("📋 Detay", f"d:{listing.id}")
    # the Gözcü sees it 1 % cheaper: re-evaluated with the page facts (D16), but no second card
    result = await pipeline.process_input(caps.make([_row(CHEAP_ID, 1_030_000)]))
    assert "1 fiyatı düşen" in result.messages[0]
    latest = await repo.latest_evaluation(mctx.db, listing.id)
    assert latest is not None and latest.id != evaluation.id and not vv.is_pending(latest)
    assert latest.scores.extra[CARD_KEY] == card["delivery"]
    assert len(await _cards(mctx)) == 1
    # 4 % below the price on the card: the AI judges the cheaper car again (U24) -> one more card (D16 + U14)
    await pipeline.process_input(caps.make([_row(CHEAP_ID, 998_000)]))
    assert vv.is_ai_pending(await repo.latest_evaluation(mctx.db, listing.id))  # the old AI verdict is stale
    await _decide(pipeline, listing.id, "ALINIR")
    cards = await _cards(mctx)
    assert len(cards) == 2 and "💰 <b>998.000 TL</b>" in cards[1]["card"]
    # nothing else reached the chat: no digest, bundle or notice
    assert await _texts(mctx) == []


async def test_card_policy_of_the_pipeline(mctx: AppContext) -> None:
    settings = mctx.config.settings
    good = Evaluation(category=Category.ARA, tier=Tier.P2, scores=Scores(
        r=-0.12, price_confidence=Confidence.MEDIUM, extra={"tier": "P2", "p_final_le_budget": 0.8}))
    weak = good.model_copy(update={"tier": Tier.P4, "scores": good.scores.model_copy(update={
        "price_confidence": Confidence.LOW, "extra": {"tier": "P4", "p_final_le_budget": 1.0}})})
    for category in Category:
        mine = card_policy(weak.model_copy(update={"category": category}), user_sent=True, settings=settings)
        assert mine is (Delivery.LOUD if category is Category.ALINIR else Delivery.SILENT)  # the user's own: always
    assert card_policy(good, user_sent=False, settings=settings) is Delivery.SILENT
    assert card_policy(weak, user_sent=False, settings=settings) is None
    assert card_policy(weak.model_copy(update={"category": Category.ALINIR}), user_sent=False,
                       settings=settings) is Delivery.LOUD
    for category in (Category.ALINMAZ, Category.DOLANDIRICILIK):
        assert card_policy(good.model_copy(update={"category": category}), user_sent=False, settings=settings) is None
    # D17: no follow-up for an earlier card, in either mode
    legacy = settings.model_copy(update={"telegram": settings.telegram.model_copy(update={"minimal": False})})
    alinmaz = good.model_copy(update={"category": Category.ALINMAZ})
    assert card_policy(alinmaz, user_sent=False, settings=legacy, shown_before=True) is None
    assert card_policy(weak, user_sent=False, settings=legacy) is Delivery.SILENT  # U13 sent every 📞
    # U16 / U15: ⏳ İnceleniyor and hidden listings never get an automatic card, in either mode
    pending = good.model_copy(update={"scores": good.scores.model_copy(update={"row_level": True})})
    hidden = good.model_copy(update={"category": Category.ALINIR, "scores": good.scores.model_copy(update={
        "extra": {**good.scores.extra, "hidden": True, "hidden_reason": "kesin kural: kaput değişen"}})})
    for mode in (settings, legacy):
        assert card_policy(pending, user_sent=False, settings=mode) is None
        assert card_policy(hidden, user_sent=False, settings=mode) is None
    assert card_policy(pending, user_sent=True, settings=settings) is Delivery.SILENT  # the user's own: always


class _FakeClaudeResult:
    structured_output: dict[str, Any] = {}
    num_turns = 1
    total_cost_usd = 0.0
    schema_errors: list[str] = []

    def usage_summary(self) -> dict[str, Any]:
        return {}


@pytest.mark.parametrize("user_sent", [False, True])
async def test_a_card_is_not_corrected_after_a_deep_rejection_unless_the_user_sent_the_listing(
        mctx: AppContext, monkeypatch: pytest.MonkeyPatch, user_sent: bool) -> None:
    """D17: an automatic listing that got a card and is filtered out by the deep analysis gets no
    'Derin analiz: Elendi' message any more; the user's own listing still does."""
    pipeline = _pipeline(mctx)
    renew = RawListing(source=ListingSource.RENEW, source_listing_id="R-77", visibility=Visibility.FULL_INVENTORY,
                       channel=Channel.CORPORATE, title="Toyota Corolla 1.8 Hybrid Dream 2020",
                       price_text="1.050.000 TL", fields={"make": "Toyota", "model": "Corolla"})
    lid, _norm = await pipeline._ingest(renew, user_sent=user_sent, has_report=False)
    await repo.save_evaluation(mctx.db, lid, Evaluation(listing_id=lid, stage=Stage.QUICK, category=Category.ARA,
                                                        scores=Scores(extra={CARD_KEY: "silent"})))
    listing = await repo.get_listing(mctx.db, lid)
    filtered = await repo.latest_evaluation(mctx.db, lid)
    assert filtered is not None

    async def fake_run(*args: Any, **kwargs: Any) -> _FakeClaudeResult:
        return _FakeClaudeResult()

    async def fake_evaluate(listing_id: int, **kwargs: Any) -> tuple[Any, Evaluation]:
        from kelepir.core.enums import FilterStep
        from kelepir.core.models import FilterResult, Reason

        fr = FilterResult.fail(FilterStep.F4, [Reason(code="lpg", message="LPG izi var")])
        return listing, Evaluation(id=999, listing_id=listing_id, stage=Stage.DEEP, category=None, filter_result=fr)

    monkeypatch.setattr(pipeline_module.claude_cli, "run_claude", fake_run)
    monkeypatch.setattr(pipeline, "_evaluate", fake_evaluate)
    job = Job(id=1, listing_id=lid, lane=JobLane.A, kind=JobKind.ANALYZE, idem_key="k", created_at=T0, updated_at=T0)
    await pipeline.handle_analyze(job)
    notices = [k for k in await _texts(mctx) if k.startswith("deep_filtered:")]
    assert len(notices) == (1 if user_sent else 0)


# --------------------------------------------------------------------------- critical alerts only


def _status(*tabs: tuple[str, str], received: datetime) -> GozcuStatus:
    parsed = parse_status({"sekmeler": [{"site": site, "durum": state} for site, state in tabs]}, received_at=received)
    assert parsed is not None
    return parsed


async def test_gozcu_sends_only_the_verification_wall_and_the_silence_at_most_every_six_hours(
        mctx: AppContext) -> None:
    def at(minutes: float) -> datetime:
        return T0 + timedelta(minutes=minutes)

    async def beat(minutes: float) -> list[str]:  # the Gözcü keeps reporting: no silence meanwhile
        return await monitor.record_status(mctx, _status(("sahibinden", "doğrulama bekliyor"), ("arabam", "hata"),
                                                         received=at(minutes)), at=at(minutes))

    [wall] = await beat(0)
    assert "sahibinden.com doğrulama bekliyor" in wall  # the tab error of arabam is no Telegram alert
    for minutes in range(30, 361, 30):
        assert await beat(minutes) == []  # one alert per incident
        if minutes == 120:
            assert await monitor.periodic_check(mctx, at=at(125)) == []  # U12 reminded after 2 h; now 6 h
    [reminder] = await monitor.periodic_check(mctx, at=at(365))
    assert "Hatırlatma" in reminder and "sahibinden.com" in reminder and "arabam" not in reminder
    # solved: the incident ends without a 'yeniden izleniyor' note
    assert await monitor.record_status(mctx, _status(("sahibinden", "izleniyor"), ("arabam", "izleniyor"),
                                                     received=at(370)), at=at(370)) == []
    assert (await repo.get_state(mctx.db, STATE_ALERTS))["sites"] == {}
    # silence: alerted, not repeated after 2 h, repeated after 6 h, its end is not announced
    [silent] = await monitor.periodic_check(mctx, at=at(420))
    assert "Gözcü sessiz" in silent
    assert await monitor.periodic_check(mctx, at=at(420 + 125)) == []
    [again] = await monitor.periodic_check(mctx, at=at(420 + 365))
    assert "Gözcü sessiz" in again
    assert await monitor.record_capture(mctx, site="sahibinden", received_at=at(800), rows=20, at=at(800)) == []
    keys = await _texts(mctx)
    assert [k.split(":")[1] for k in keys] == ["olay", "hatirlatma", "sessiz", "sessiz"]


async def test_only_the_claude_login_is_a_critical_operational_alert(mctx: AppContext) -> None:
    assert CRITICAL_ALERT_KINDS == {"queue_auth", "claude_auth"}
    for kind in ("queue_usage_limit", "queue_resumed", "queue_not_found", "queue_exhausted", "tsb_stale",
                 "imap_silence", "mail_truncated", "claude_test"):
        await send_alert(mctx, kind, "rutin uyarı")
    assert await _texts(mctx) == []
    await send_alert(mctx, "queue_auth", "Claude oturumu geçersiz veya süresi dolmuş.")
    await send_alert(mctx, "queue_auth", "Claude oturumu geçersiz veya süresi dolmuş.")  # once a day
    await send_alert(mctx, "claude_auth", "Claude günlük test çağrısı başarısız: oturum")
    assert [k.split(":")[1] for k in await _texts(mctx)] == ["queue_auth", "claude_auth"]
    _telegram_on(mctx, minimal=False)  # U13: every operational alert as before
    await send_alert(mctx, "tsb_stale", "TSB listesi eski")
    assert (await _texts(mctx))[-1].startswith("alert:tsb_stale:")
