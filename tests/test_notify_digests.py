"""Scheduled texts: 07:45 morning list, 21:30 evening report (incl. today's ❌ ALINMAZ and the
Gözcü line), hourly ARA bundles (items queued before U13)."""

from __future__ import annotations

from datetime import datetime, timedelta

from helpers_ui import seed_listing

from kelepir.config.settings import Settings
from kelepir.core.enums import CallStatus, Category, Delivery, FilterStep, OutboxState, PriceStatus, Severity, Stage
from kelepir.core.models import PriceInfo, Question, Reason
from kelepir.core.timeutil import to_db, tr_tz
from kelepir.db import repo
from kelepir.db.connection import Database
from kelepir.ingest import gozcu as gozcu_state
from kelepir.notify import actions
from kelepir.notify.digests import evening_digest, hourly_bundle, morning_digest
from kelepir.notify.outbox import dedupe_key

_NOW = datetime.now(tr_tz()).replace(second=0, microsecond=0)


async def _bundle_item(db: Database, settings: Settings, listing_id: int, headline: str) -> int:
    """A bundled 📞 ARA verdict queued before U13 (new cards are never bundled)."""
    payload = {"category": "ARA", "stage": "quick", "delivery": Delivery.BUNDLE.value, "headline": headline,
               "caption": "<b>x</b>", "texts": ["<b>x</b>"], "photo": None, "buttons": True}
    item_id, _ = await repo.outbox_add(db, dedupe_key=dedupe_key(listing_id, Category.ARA, 1_100_000, Stage.QUICK),
                                       kind="verdict", payload=payload, chat_id="1", listing_id=listing_id)
    return item_id


async def test_morning_digest_lists_overnight_candidates(db: Database, settings: Settings) -> None:
    at = _NOW.replace(hour=7, minute=45) + timedelta(days=1)
    night = at - timedelta(hours=6)
    alinir = await seed_listing(db, model="Corolla", category=Category.ALINIR, created_at=night)
    ara = await seed_listing(db, model="Clio", category=Category.ARA, created_at=night,
                             questions=[Question(code="hood", text="Kaput boyalı mı?", priority=10)])
    await seed_listing(db, model="Megane", category=Category.ALINMAZ, created_at=night)
    eliminated = await seed_listing(db, model="Egea", category=Category.ARA, created_at=night)
    await repo.set_call_status(db, eliminated, CallStatus.ELENDI)
    await seed_listing(db, model="Yaris", category=Category.ARA, created_at=at - timedelta(days=2))

    text = await morning_digest(db, settings, at=at)
    assert text is not None
    assert text.startswith("🌅 <b>Gece gelenler — ilk iş bunları ara</b>")
    lines = text.splitlines()
    assert "Corolla" in lines[2] and "ALINIR" in lines[2]  # ALINIR first
    assert any("Clio" in line for line in lines) and "❓ Kaput boyalı mı?" in text
    assert "Megane" not in text and "Egea" not in text and "Yaris" not in text
    assert alinir and ara


async def test_morning_digest_none_when_empty_and_consumes_bundles(db: Database, settings: Settings) -> None:
    at = _NOW.replace(hour=7, minute=45) + timedelta(days=1)
    assert await morning_digest(db, settings, at=at) is None
    lid = await seed_listing(db, category=Category.ARA, delivery=Delivery.BUNDLE, created_at=at - timedelta(hours=2))
    item_id = await _bundle_item(db, settings, lid, "📞 ARA · Corolla")
    assert await morning_digest(db, settings, at=at) is not None
    pending = await repo.outbox_pending(db)
    assert all(p.id != item_id for p in pending)


async def test_evening_digest_sections(db: Database, settings: Settings) -> None:
    at = _NOW.replace(hour=21, minute=30)
    morning = at.replace(hour=9)
    best = await seed_listing(db, model="Corolla", category=Category.ALINIR, r=-0.15, created_at=morning)
    await seed_listing(db, model="Clio", category=Category.ARA, r=-0.09, created_at=morning)
    tracked = await seed_listing(db, model="Megane", category=Category.ARA, price=1_250_000,
                                 created_at=at - timedelta(days=3))
    await repo.set_tracked(db, tracked, True)
    await repo.add_observation(db, tracked, price=PriceInfo(raw="1.199.000", status=PriceStatus.NAKIT,
                                                           amount=1_199_000, cash=1_199_000),
                               km=120_000, channel="imap", observed_at=at.replace(hour=12))
    await seed_listing(db, model="Passat", category=None, filter_step=FilterStep.F1, created_at=morning)
    await seed_listing(db, model="Astra", category=None, filter_step=FilterStep.F3, created_at=morning)
    await actions.set_paused(db, True)

    text = await evening_digest(db, settings, at=at, health_line="Her şey çalışıyor ✅")
    assert text.startswith("🌙 <b>Akşam raporu</b>")
    assert "⏸ Otomatik tarama duraklatıldı" in text
    order = [text.index(s) for s in ("1) Yarın aranacaklar", "2) En iyi 5 yeni aday",
                                       "3) Takiptekilerde fiyat değişimleri", "4) Sağlık:", "5) Bugün 2 ilan")]
    assert order == sorted(order)
    best_section = text.split("2) En iyi 5 yeni aday")[1].split("3)")[0]
    assert best_section.index("Corolla") < best_section.index("Clio")
    assert "Megane" in text and "1.250.000 TL → 1.199.000 TL (−%4,1)" in text
    assert "Her şey çalışıyor ✅" in text
    assert "(F1: 1 · F2: 0 · F3: 1 · F4: 0)" in text
    assert best


async def test_evening_digest_empty_day(db: Database, settings: Settings) -> None:
    text = await evening_digest(db, settings, at=_NOW.replace(hour=21, minute=30))
    assert "Aranacak ilan yok." in text and "Bugün yeni aday yok." in text and "Takipte ilan yok." in text
    assert "4) Sağlık:</b> bilgi yok" in text and "5) Bugün 0 ilan filtre 1–4'te elendi" in text
    assert "👁 Gözcü: henüz veri yok" in text
    assert "6) Bugün ❌ ALINMAZ: 0 ilan</b>" in text and "Bugün ALINMAZ olan yeni ilan yok." in text


async def test_evening_digest_lists_todays_alinmaz(db: Database, settings: Settings) -> None:
    """U13: ❌ ALINMAZ gets no card, so the 21:30 report lists today's ones (model · year · price ·
    main reason; corporate stock and other days left out)."""
    at = _NOW.replace(hour=21, minute=30)
    morning = at.replace(hour=10)
    megane = await seed_listing(db, model="Megane", engine="1.5 dCi", year=2018, price=1_050_000,
                                category=Category.ALINMAZ, delivery=Delivery.SILENT, created_at=morning, reasons=[
                                    Reason(code="tramer_orani", message="tramer %18", severity=Severity.F2),
                                    Reason(code="kaput", message="kaput boyalı", severity=Severity.R)])
    await seed_listing(db, model="Eski", category=Category.ALINMAZ, created_at=at - timedelta(days=2))
    await _as_stock(db, await seed_listing(db, model="Stok", category=Category.ALINMAZ, created_at=morning))
    await seed_listing(db, model="Clio", category=Category.ARA, created_at=morning)
    text = await evening_digest(db, settings, at=at)
    assert text.index("5) Bugün") < text.index("6) Bugün ❌ ALINMAZ: 1 ilan</b>")
    section = text.split("6) Bugün ❌ ALINMAZ")[1]
    listing = await repo.get_listing(db, megane)
    assert listing is not None and listing.url
    assert (f'• <a href="{listing.url}">Toyota Megane 1.5 dCi</a> · 2018 · 1.050.000 TL · kaput boyalı'
            in section.splitlines())
    for absent in ("Eski", "Stok", "Clio"):
        assert absent not in section, absent


async def test_evening_alinmaz_section_is_capped_with_an_exact_count(db: Database, settings: Settings) -> None:
    at = _NOW.replace(hour=21, minute=30)
    for index in range(17):
        await seed_listing(db, model=f"Model{index}", category=Category.ALINMAZ, created_at=at.replace(hour=9))
    section = (await evening_digest(db, settings, at=at)).split("6) Bugün ❌ ALINMAZ: 17 ilan</b>")[1]
    assert sum(1 for line in section.splitlines() if line.startswith("• ")) == 15
    assert "… ve 2 ilan daha (panel: ❌ ALINMAZ)" in section


async def test_evening_digest_gozcu_line(db: Database, settings: Settings) -> None:
    """The health section carries the Gözcü line from the app_state keys INTEGRATION writes."""
    at = _NOW.replace(hour=21, minute=30)
    await repo.set_state(db, gozcu_state.STATE_SITES, {
        "sahibinden": {"state": "izleniyor", "updated_at": to_db(at - timedelta(minutes=5)),
                       "last_capture_at": to_db(at - timedelta(minutes=5))},
        "arabam": {"state": "dogrulama", "since": to_db(at - timedelta(hours=1)), "detail": "Cloudflare doğrulaması"},
    })
    await repo.set_state(db, gozcu_state.STATE_HEARTBEAT, {"at": to_db(at - timedelta(minutes=3))})
    await repo.set_state(db, gozcu_state.STATE_ALERTS, {"sites": {
        "arabam": {"state": "dogrulama", "alerted_at": to_db(at - timedelta(hours=1))},
        "dod": {"state": "hata", "alerted_at": to_db(at - timedelta(days=2))},
    }})
    text = await evening_digest(db, settings, at=at, health_line="Her şey çalışıyor ✅")
    lines = text.splitlines()
    gozcu = lines[lines.index("<b>4) Sağlık:</b> Her şey çalışıyor ✅") + 1]
    assert gozcu.startswith("👁 Gözcü: 1 site izleniyor · son veri ")
    assert f"son veri {at - timedelta(minutes=3):%H:%M}" in gozcu and "bugün 1 olay" in gozcu
    assert "⚠️ arabam doğrulama bekliyor" in gozcu


async def _as_stock(db: Database, listing_id: int) -> None:
    listing = await repo.get_listing(db, listing_id)
    assert listing is not None
    await repo.upsert_listing(db, listing.model_copy(update={"extra": {**listing.extra, "baseline": True}}))


async def test_corporate_stock_is_not_reported_as_new(db: Database, settings: Settings) -> None:
    """A source's first crawl at night must not flood 'Gece gelenler' / 'En iyi 5 yeni aday'."""
    at = _NOW.replace(hour=7, minute=45) + timedelta(days=1)
    night = at - timedelta(hours=5)
    for name in ("StokA", "StokB"):
        await _as_stock(db, await seed_listing(db, model=name, category=Category.ALINIR, created_at=night))
    text = await morning_digest(db, settings, at=at)
    assert text is not None and "StokA" not in text and "Gece yeni aday gelmedi." in text
    assert "Kurumsal stokta 2 aday değerlendirildi" in text and "/stok" in text
    await seed_listing(db, model="Yeni", category=Category.ARA, created_at=night)
    text = await morning_digest(db, settings, at=at)
    assert text is not None and "Yeni" in text and "StokB" not in text

    evening = at.replace(hour=21, minute=30)
    await _as_stock(db, await seed_listing(db, model="StokC", category=Category.ARA, created_at=evening.replace(hour=10)))
    report = await evening_digest(db, settings, at=evening)
    best = report.split("2) En iyi 5 yeni aday")[1].split("3)")[0]
    assert "StokC" not in best and "Yeni" in best
    assert "Kurumsal stokta 3 aday değerlendirildi" in best  # the night's two and this morning's one


async def test_hourly_bundle(db: Database, settings: Settings) -> None:
    day = _NOW.replace(hour=15, minute=0) + timedelta(days=1)
    assert await hourly_bundle(db, settings, at=day) is None
    ids = []
    for name in ("Corolla <b>", "Clio & co"):
        lid = await seed_listing(db, model=name, category=Category.ARA, delivery=Delivery.BUNDLE)
        ids.append(await _bundle_item(db, settings, lid, f"📞 ARA · {name}"))
    night = _NOW.replace(hour=23, minute=30) + timedelta(days=1)
    assert await hourly_bundle(db, settings, at=night) is None  # quiet hours: left for 07:45
    text = await hourly_bundle(db, settings, at=day)
    assert text is not None and "Saatlik ARA paketi</b> — 2 ilan" in text
    assert "Corolla &lt;b&gt;" in text and "Clio &amp; co" in text
    for item_id in ids:
        stored = [i for i in await repo.outbox_pending(db) if i.id == item_id]
        assert stored == []
    assert await hourly_bundle(db, settings, at=day) is None
    assert await repo.get_state(db, "notify.last_bundle_at") is not None
    sent = await db.fetchall("SELECT state FROM outbox WHERE kind = 'verdict'")
    assert {r["state"] for r in sent} == {OutboxState.SENT.value}
