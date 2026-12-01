"""Outbox: dedupe key, pending -> sent with message ids, quiet hours, loud budget, bundles,
ALINMAZ grouping, expiry and error handling; the simple card of U13 / U14 (silent 📞/⚠️/🚨, no ❌ card
unless user-sent, no follow-up reply since D17, card photo candidates, the link button URL, 📋 Detay
records). The minimal-mode rules (one automatic card per listing, 3 % repeat) are in
test_notify_minimal.py."""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any

from helpers_ui import FakeSender, seed_listing

from kelepir.config.settings import Settings
from kelepir.core.enums import Category, Delivery, FactSource, OutboxState, Part, PartStatus, Stage
from kelepir.core.models import Evaluation, Fact, Scores, Verdict
from kelepir.core.timeutil import tr_tz
from kelepir.db import repo
from kelepir.db.connection import Database
from kelepir.notify import actions, queries
from kelepir.notify.outbox import (
    ALINMAZ_FOLLOW_UP,
    DETAIL_KIND,
    DeliveryError,
    card_delivery,
    dedupe_key,
    enqueue_text,
    enqueue_verdict,
    flush,
    loud_used_today,
    record_sent,
)

# Relative to today: items are created "now" and expire after 24 h, so flush times stay within
# a day of creation while still being day/quiet-hour times.
_TODAY = datetime.now(tr_tz()).replace(second=0, microsecond=0)
DAY = _TODAY.replace(hour=14, minute=0)
NIGHT = _TODAY.replace(hour=23, minute=30)


def verdict(listing_id: int, *, category: Category = Category.ARA, delivery: Delivery = Delivery.LOUD,
            price: int | None = 1_100_000, stage: Stage = Stage.QUICK, headline: str | None = None) -> Verdict:
    return Verdict(
        listing_id=listing_id,
        stage=stage,
        category=category,
        delivery=delivery,
        headline=headline or f"{category.label_tr} · Corolla · {price} TL",
        car_label="Corolla",
        price_cash=price,
        sections={"Fiyat": "adil değer"},
    )


async def _pending(db: Database) -> list:
    return await repo.outbox_pending(db, limit=500)


async def _legacy_item(db: Database, listing_id: int, *, category: Category, delivery: Delivery,
                       headline: str | None = None, price: int = 1_100_000) -> int:
    """A verdict queued by a version before U13 (full texts, no card) that is still pending."""
    payload: dict[str, Any] = {"category": category.value, "stage": "quick", "delivery": delivery.value,
                               "headline": headline or f"{category.label_tr} · Corolla", "caption": "<b>eski</b>",
                               "texts": ["<b>eski</b>"], "photo": None, "buttons": True}
    item_id, _ = await repo.outbox_add(db, dedupe_key=dedupe_key(listing_id, category, price, Stage.QUICK),
                                       kind="verdict", payload=payload, chat_id="1", listing_id=listing_id)
    return item_id


async def _user_sent(db: Database, listing_id: int) -> None:
    listing = await repo.get_listing(db, listing_id)
    assert listing is not None
    await repo.upsert_listing(db, listing.model_copy(update={"extra": {**listing.extra, "user_sent": True}}))


def test_dedupe_key_is_stable_and_material() -> None:
    a = dedupe_key(7, Category.ARA, 1_100_000, Stage.QUICK)
    assert a == "verdict:7:ARA:1100000:quick"
    assert a == dedupe_key(7, Category("ARA"), 1_100_000, Stage("quick"))
    assert a != dedupe_key(7, Category.ALINIR, 1_100_000, Stage.QUICK)
    assert a != dedupe_key(7, Category.ARA, 1_090_000, Stage.QUICK)
    assert a != dedupe_key(7, Category.ARA, 1_100_000, Stage.DEEP)
    assert dedupe_key(7, Category.ARA, None, Stage.QUICK).endswith(":na:quick")


async def test_enqueue_dedupes_and_realerts_only_on_material_change(db: Database, settings: Settings) -> None:
    lid = await seed_listing(db)
    first = await enqueue_verdict(db, verdict(lid), chat_id="1", settings=settings)
    again = await enqueue_verdict(db, verdict(lid), chat_id="1", settings=settings)
    assert first[1] is True and again == (first[0], False)
    cheaper = await enqueue_verdict(db, verdict(lid, price=1_050_000), chat_id="1", settings=settings)
    assert cheaper[1] is True and cheaper[0] != first[0]
    item = (await _pending(db))[0]
    assert item.kind == "verdict" and item.listing_id == lid
    # U13: one simple card (caption = the only text) and a 📞 ARA card is silent even when ruled loud
    assert item.payload["delivery"] == "silent" and item.payload["texts"] == [item.payload["card"]]
    assert item.payload["card"].startswith("📞 <b>ARA</b>\n<b>Toyota Corolla 1.8 Hybrid</b>\n2020 · 120.000 km")
    assert item.payload["caption"] == item.payload["card"]
    assert len(item.payload["caption"]) <= settings.telegram.caption_max
    # U14: the link is the '🔗 İlana git' button; the card's price is kept for the repeat rule
    stored = await repo.get_listing(db, lid)
    assert stored is not None and item.payload["url"] == stored.url
    assert item.payload["price_cash"] == 1_100_000 and "href" not in item.payload["card"]


async def test_flush_marks_sent_and_stores_message_ids(db: Database, settings: Settings) -> None:
    lid = await seed_listing(db)
    item_id, _ = await enqueue_verdict(db, verdict(lid, category=Category.ALINIR), chat_id="1", settings=settings)
    sender = FakeSender()
    assert await flush(db, sender, settings=settings, at=DAY) == 1
    stored = await repo.outbox_get(db, dedupe_key(lid, Category.ALINIR, 1_100_000, Stage.QUICK))
    assert stored is not None and stored.id == item_id
    assert stored.state is OutboxState.SENT and stored.message_ids == [100]
    assert sender.items[0].payload["silent"] is False
    assert await flush(db, sender, settings=settings, at=DAY) == 0  # nothing pending any more
    assert await loud_used_today(db, at=DAY) == 1


async def test_quiet_hours_mute_everything_but_alinir(db: Database, settings: Settings) -> None:
    ara = await seed_listing(db)
    alinir = await seed_listing(db)
    await enqueue_verdict(db, verdict(ara, category=Category.ARA), chat_id="1", settings=settings)
    await enqueue_verdict(db, verdict(alinir, category=Category.ALINIR), chat_id="1", settings=settings)
    sender = FakeSender()
    assert await flush(db, sender, settings=settings, at=NIGHT) == 2
    silent = {i.listing_id: i.payload["silent"] for i in sender.items}
    assert silent == {ara: True, alinir: False}


async def test_loud_budget_demotes_extra_loud_items(db: Database, settings: Settings) -> None:
    """Loud items queued before U13 (a loud 📞 ARA) still respect the daily budget."""
    limit = settings.notifications.loud_budget
    ids = [await seed_listing(db) for _ in range(limit + 2)]
    for lid in ids:
        await _legacy_item(db, lid, category=Category.ARA, delivery=Delivery.LOUD)
    sender = FakeSender()
    assert await flush(db, sender, settings=settings, at=DAY, limit=50) == limit + 2
    flags = [i.payload["silent"] for i in sender.items]
    assert flags.count(False) == limit and flags[-2:] == [True, True]
    assert await loud_used_today(db, at=DAY) == limit
    # a budget recorded for another day does not count today
    yesterday = (DAY - timedelta(days=1)).date().isoformat()
    await repo.set_state(db, "notify.loud_budget", {"day": yesterday, "used": 99})
    nxt = await seed_listing(db)
    await _legacy_item(db, nxt, category=Category.ARA, delivery=Delivery.LOUD)
    await flush(db, sender, settings=settings, at=DAY)
    assert sender.items[-1].payload["silent"] is False
    assert await loud_used_today(db, at=DAY) == 1


async def test_u13_only_alinir_cards_ring(db: Database, settings: Settings) -> None:
    """✅ ALINIR = loud card; 📞 ARA, ⚠️ RİSKLİ AMA UCUZ and 🚨 DOLANDIRICILIK = silent cards, even
    when the rules asked for a loud (or bundled) delivery; nothing waits for a bundle."""
    cases = [(Category.ALINIR, Delivery.LOUD, False), (Category.ARA, Delivery.LOUD, True),
             (Category.ARA, Delivery.BUNDLE, True), (Category.RISKLI_UCUZ, Delivery.LOUD, True),
             (Category.DOLANDIRICILIK, Delivery.LOUD, True)]
    expected: dict[int, bool] = {}
    for category, delivery, silent in cases:
        lid = await seed_listing(db)
        expected[lid] = silent
        assert card_delivery(verdict(lid, category=category, delivery=delivery)) is (
            Delivery.SILENT if silent else Delivery.LOUD)
        await enqueue_verdict(db, verdict(lid, category=category, delivery=delivery), chat_id="1", settings=settings)
    sender = FakeSender()
    assert await flush(db, sender, settings=settings, at=DAY) == len(cases)
    assert {i.listing_id: i.payload["silent"] for i in sender.items} == expected
    assert await _pending(db) == []
    assert card_delivery(verdict(1, category=Category.ALINIR, delivery=Delivery.SILENT)) is Delivery.SILENT


async def test_silent_mode_mutes_alinir_too(db: Database, settings: Settings) -> None:
    lid = await seed_listing(db)
    await enqueue_verdict(db, verdict(lid, category=Category.ALINIR), chat_id="1", settings=settings)
    await actions.set_silent(db, DAY + timedelta(hours=2))
    sender = FakeSender()
    await flush(db, sender, settings=settings, at=DAY)
    assert sender.items[0].payload["silent"] is True


async def test_bundle_items_are_left_for_the_hourly_bundle(db: Database, settings: Settings) -> None:
    """A bundle item queued before U13 waits for the hourly bundle; a new ARA card never does."""
    lid = await seed_listing(db)
    await _legacy_item(db, lid, category=Category.ARA, delivery=Delivery.BUNDLE)
    sender = FakeSender()
    assert await flush(db, sender, settings=settings, at=DAY) == 0
    assert len(await _pending(db)) == 1 and not sender.items
    fresh = await seed_listing(db)
    await enqueue_verdict(db, verdict(fresh, delivery=Delivery.BUNDLE), chat_id="1", settings=settings)
    assert await flush(db, sender, settings=settings, at=DAY) == 1
    assert sender.items[0].listing_id == fresh and sender.items[0].payload["silent"] is True


async def test_alinmaz_gets_no_card_unless_user_sent(db: Database, settings: Settings) -> None:
    """U13: ❌ ALINMAZ is only in the 21:30 summary, except for listings the user sent himself;
    those always get their own card (never held for a grouped message)."""
    auto = await seed_listing(db, category=Category.ALINMAZ, delivery=Delivery.SILENT)
    assert await enqueue_verdict(db, verdict(auto, category=Category.ALINMAZ, delivery=Delivery.SILENT),
                                 chat_id="1", settings=settings) == (0, False)
    assert await _pending(db) == []
    limit = settings.notifications.alinmaz_group_per_hour
    mine = [await seed_listing(db, category=Category.ALINMAZ) for _ in range(limit + 2)]
    for lid in mine:
        await _user_sent(db, lid)
        item_id, created = await enqueue_verdict(db, verdict(lid, category=Category.ALINMAZ, delivery=Delivery.SILENT),
                                                 chat_id="1", settings=settings)
        assert created and item_id > 0
    sender = FakeSender()
    assert await flush(db, sender, settings=settings, at=DAY) == limit + 2  # every card on its own
    assert all(i.kind == "verdict" and i.payload["user_sent"] for i in sender.items)
    assert all(i.payload["card"].startswith("❌ <b>ALINMAZ</b>\n") and i.payload["silent"] for i in sender.items)


async def test_alinmaz_after_an_earlier_card_gets_no_follow_up(db: Database, settings: Settings) -> None:
    """D17 (2026-11-30, supersedes the U13 exception): a listing that already got a card (📞 ARA)
    and turns ❌ ALINMAZ (deep analysis) gets no further message; the user's own listing still does."""
    assert ALINMAZ_FOLLOW_UP is False
    for minimal in (True, False):
        mode = settings.model_copy(update={"telegram": settings.telegram.model_copy(update={"minimal": minimal})})
        lid = await seed_listing(db, category=Category.ARA)
        sender = FakeSender()
        await enqueue_verdict(db, verdict(lid, category=Category.ARA), chat_id="1", settings=mode)
        await flush(db, sender, settings=mode, at=DAY)
        assert await enqueue_verdict(
            db, verdict(lid, category=Category.ALINMAZ, delivery=Delivery.SILENT, stage=Stage.DEEP), chat_id="1",
            settings=mode) == (0, False)
        assert await flush(db, sender, settings=mode, at=DAY) == 0 and len(sender.items) == 1
    own = await seed_listing(db, category=Category.ARA)
    await _user_sent(db, own)
    sender = FakeSender()
    await enqueue_verdict(db, verdict(own, category=Category.ARA), chat_id="1", settings=settings)
    await flush(db, sender, settings=settings, at=DAY)
    item_id, created = await enqueue_verdict(
        db, verdict(own, category=Category.ALINMAZ, delivery=Delivery.SILENT, stage=Stage.DEEP), chat_id="1",
        settings=settings)
    assert created and item_id > 0  # the user's own listing: the deep ❌ card replies to his card
    await flush(db, sender, settings=settings, at=DAY)
    deep = sender.items[-1]
    assert deep.payload["reply_to_message_id"] == 100 and deep.payload["silent"] is True
    assert deep.payload["card"].startswith("❌ <b>ALINMAZ</b> (derin analiz)")
    assert deep.payload["photo_refs"] == []  # a deep card carries no photo


async def test_card_reads_the_stored_facts_and_photo_candidates(db: Database, settings: Settings) -> None:
    lid = await seed_listing(db, category=Category.ARA)
    await repo.add_facts(db, lid, [
        Fact.damage(Part.HOOD, PartStatus.LOCAL_PAINTED, source=FactSource.LISTING),
        Fact.damage(Part.FRONT_LEFT_DOOR, PartStatus.REPLACED, source=FactSource.LISTING),
        Fact(field="tramer", value={"records": [{"amount_tl": 12_000, "year": 2023}]}, source=FactSource.LISTING),
    ])
    await repo.add_attachment(db, lid, kind="photo_thumb", path=f"foto/{lid}/01_k.jpg", sha256="t1")
    await repo.add_attachment(db, lid, kind="photo", path=f"foto/{lid}/02.jpg", sha256="p2")
    await repo.add_attachment(db, lid, kind="photo", path=f"foto/{lid}/01.jpg", sha256="p1")
    await repo.add_attachment(db, lid, kind="photo", path=f"foto/{lid}/03.heic", sha256="p3")  # not for sendPhoto
    await repo.add_attachment(db, lid, kind="gorsel", path=f"analiz/{lid}/a/ekran-01.jpg", sha256="g1")
    await enqueue_verdict(db, verdict(lid), chat_id="1", settings=settings)
    item = (await _pending(db))[0]
    card = item.payload["card"]
    assert "🎨 Boya: kaput (lokal)\n🔧 Değişen: sol ön kapı\n🧾 Tramer: 12.000 TL" in card
    assert item.payload["url"].startswith("https://www.sahibinden.com/ilan/") and "<a " not in card
    assert item.payload["photo_refs"] == [f"foto/{lid}/01.jpg", f"foto/{lid}/02.jpg", f"foto/{lid}/01_k.jpg"]
    # screenshots are a card photo only for listings the user sent
    other = await seed_listing(db, category=Category.ARA)
    await repo.add_attachment(db, other, kind="gorsel", path=f"analiz/{other}/a/ekran-01.png", sha256="g2")
    assert await queries.card_photo_refs(db, other) == []
    assert await queries.card_photo_refs(db, other, screenshots=True) == [f"analiz/{other}/a/ekran-01.png"]
    # an explicit photo (the pipeline's main photo) wins and the deep card has none
    deep_id, _ = await enqueue_verdict(db, verdict(other, category=Category.ALINIR, stage=Stage.DEEP), chat_id="1",
                                       settings=settings)
    deep = [i for i in await _pending(db) if i.id == deep_id][0]
    assert deep.payload["photo_refs"] == [] and deep.payload["photo"] is None


async def test_scam_card_names_the_signal_of_the_stored_evaluation(db: Database, settings: Settings) -> None:
    lid = await seed_listing(db, category=Category.DOLANDIRICILIK)
    await repo.save_evaluation(db, lid, Evaluation(listing_id=lid, category=Category.DOLANDIRICILIK,
                                                   scores=Scores(extra={"scam_signals": [
                                                       "kapora / ön ödeme isteniyor"]})))
    await enqueue_verdict(db, verdict(lid, category=Category.DOLANDIRICILIK), chat_id="1", settings=settings)
    card = (await _pending(db))[0].payload["card"]
    assert card.startswith("🚨 <b>DOLANDIRICILIK ŞÜPHESİ</b>\n")
    assert "⚠️ kapora / ön ödeme isteniyor — para göndermeyin" in card.splitlines()


async def test_detail_messages_are_recorded_for_reply_notes(db: Database, settings: Settings) -> None:
    lid = await seed_listing(db)
    sender = FakeSender()
    await enqueue_verdict(db, verdict(lid, category=Category.ALINIR), chat_id="1", settings=settings)
    await flush(db, sender, settings=settings, at=DAY)
    await record_sent(db, key=f"detail:{lid}:900", listing_id=lid, chat_id="1", message_ids=[900, 901])
    await record_sent(db, key="detail:none", listing_id=lid, chat_id="1", message_ids=[])  # nothing to record
    assert await queries.listing_for_message(db, 901, chat_id="1") == lid
    assert await queries.last_message_id(db, lid, chat_id="1") == 100  # still the card, not the Detay answer
    stored = await repo.outbox_get(db, f"detail:{lid}:900")
    assert stored is not None and stored.kind == DETAIL_KIND and stored.state is OutboxState.SENT
    assert await repo.outbox_get(db, "detail:none") is None
    # a detail row that is somehow still pending is never delivered
    await repo.outbox_add(db, dedupe_key="detail:stuck", kind=DETAIL_KIND, payload={}, chat_id="1", listing_id=lid)
    assert await flush(db, sender, settings=settings, at=DAY) == 0
    assert all(i.kind != DETAIL_KIND for i in sender.items)


async def test_alinmaz_beyond_hourly_limit_are_grouped(db: Database, settings: Settings) -> None:
    """❌ ALINMAZ items queued before U13 (not user-sent) keep the hourly grouping."""
    limit = settings.notifications.alinmaz_group_per_hour
    ids = [await seed_listing(db) for _ in range(limit + 3)]
    for lid in ids:
        await _legacy_item(db, lid, category=Category.ALINMAZ, delivery=Delivery.SILENT, headline=f"❌ #{lid}")
    sender = FakeSender()
    assert await flush(db, sender, settings=settings, at=DAY) == limit
    assert len(await _pending(db)) == 3  # held, not yet an hour old
    assert await flush(db, sender, settings=settings, at=DAY + timedelta(minutes=30)) == 0
    # after the hour window the held items are grouped, never sent one by one
    later = DAY + timedelta(hours=1, minutes=1)
    assert await flush(db, sender, settings=settings, at=later) == 1
    group = sender.items[-1]
    assert group.kind == "group" and "3 ilan ALINMAZ" in group.payload["texts"][0]
    assert all(f"#{lid}" in group.payload["texts"][0] for lid in ids[limit:])
    assert await _pending(db) == []
    assert len(sender.items) == limit + 1


async def test_expired_items_are_failed_not_sent(db: Database, settings: Settings) -> None:
    lid = await seed_listing(db)
    await enqueue_verdict(db, verdict(lid), chat_id="1", settings=settings)
    sender = FakeSender()
    assert await flush(db, sender, settings=settings, at=datetime.now(tr_tz()) + timedelta(hours=25)) == 0
    stored = await repo.outbox_get(db, dedupe_key(lid, Category.ARA, 1_100_000, Stage.QUICK))
    assert stored is not None and stored.state is OutboxState.FAILED and "süresi" in (stored.error or "")


async def test_transient_error_keeps_item_pending_and_stops(db: Database, settings: Settings) -> None:
    for _ in range(2):
        lid = await seed_listing(db)
        await enqueue_verdict(db, verdict(lid), chat_id="1", settings=settings)
    sender = FakeSender(fail_with=DeliveryError("network down", permanent=False))
    assert await flush(db, sender, settings=settings, at=DAY) == 0
    pending = await _pending(db)
    assert len(pending) == 2
    assert [p.attempts for p in pending] == [1, 0]  # stopped after the first failure


async def test_permanent_error_fails_the_item(db: Database, settings: Settings) -> None:
    lid = await seed_listing(db)
    await enqueue_verdict(db, verdict(lid), chat_id="1", settings=settings)
    sender = FakeSender(fail_with=DeliveryError("chat not found", permanent=True))
    await flush(db, sender, settings=settings, at=DAY)
    stored = await repo.outbox_get(db, dedupe_key(lid, Category.ARA, 1_100_000, Stage.QUICK))
    assert stored is not None and stored.state is OutboxState.FAILED and stored.error == "chat not found"


async def test_deep_verdict_replies_to_the_quick_message(db: Database, settings: Settings) -> None:
    """A deep result card (the user's own listing: minimal mode never sends an automatic listing
    a second card at the same price) replies to the quick card."""
    lid = await seed_listing(db)
    await _user_sent(db, lid)
    sender = FakeSender()
    await enqueue_verdict(db, verdict(lid, category=Category.ARA), chat_id="1", settings=settings)
    await flush(db, sender, settings=settings, at=DAY)
    await enqueue_verdict(db, verdict(lid, category=Category.ALINIR, stage=Stage.DEEP), chat_id="1", settings=settings)
    await flush(db, sender, settings=settings, at=DAY)
    assert sender.items[-1].payload["reply_to_message_id"] == 100


async def test_quiet_hours_silence_alerts_but_not_the_morning_digest(db: Database, settings: Settings) -> None:
    """D5: 23:00-08:00 only ✅ ALINIR rings; an operational alert at night arrives without sound,
    the 07:45 'Gece gelenler' digest (the message that starts the day) still rings."""
    sender = FakeSender()
    await enqueue_text(db, "⚠️ Claude kullanım sınırı", key="alert:queue_usage_limit:x", silent=False, settings=settings)
    await flush(db, sender, settings=settings, at=NIGHT)
    assert sender.items[-1].payload["silent"] is True
    await enqueue_text(db, "🌅 Gece gelenler", key="digest:morning:x", silent=False, settings=settings)
    await flush(db, sender, settings=settings, at=_TODAY.replace(hour=7, minute=45))
    assert sender.items[-1].payload["silent"] is False
    await enqueue_text(db, "⚠️ gündüz uyarısı", key="alert:tsb_stale:x", silent=False, settings=settings)
    await flush(db, sender, settings=settings, at=DAY)
    assert sender.items[-1].payload["silent"] is False


async def test_unexpected_sender_error_is_stored_in_turkish(db: Database, settings: Settings) -> None:
    lid = await seed_listing(db)
    await enqueue_verdict(db, verdict(lid), chat_id="1", settings=settings)
    await flush(db, FakeSender(fail_with=RuntimeError("boom C:\\gizli")), settings=settings, at=DAY)
    stored = await repo.outbox_get(db, dedupe_key(lid, Category.ARA, 1_100_000, Stage.QUICK))
    assert stored is not None and "beklenmeyen gönderim hatası" in (stored.error or "")
    assert "RuntimeError" not in (stored.error or "") and "gizli" not in (stored.error or "")


async def test_enqueue_text_splits_and_dedupes(db: Database, settings: Settings) -> None:
    text = "\n".join(f"<b>{i}</b> satır" for i in range(1500))
    item_id, created = await enqueue_text(db, text, kind="digest", key="digest:evening:2026-12-03", settings=settings)
    assert created
    again = await enqueue_text(db, text, kind="digest", key="digest:evening:2026-12-03", settings=settings)
    assert again == (item_id, False)
    sender = FakeSender()
    await flush(db, sender, settings=settings, at=DAY)
    sent = sender.items[0]
    assert len(sent.payload["texts"]) > 1 and sent.payload["silent"] is True
