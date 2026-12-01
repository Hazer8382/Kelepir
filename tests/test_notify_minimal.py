"""Telegram minimal mode in the outbox (decisions.md U14, D17, and the Telegram policy of 2026-11-30
afternoon after U15-U21): which verdicts of automatic listings get a card (⭐/✅ loud, ⚠️ silent, 📞 only
for P1/P2 at r <= -3 % or a favourite with olur 🟢, never ⏳ İnceleniyor or a hidden listing), one
automatic card per listing with the upgrade and 3 % repeat rules, the listing's last card in the outbox."""

from __future__ import annotations

from typing import Any

import pytest
from helpers_ui import FakeSender, seed_listing

from kelepir.config.settings import Settings
from kelepir.core.enums import Category, Confidence, Delivery, OutboxState, Stage, Tier
from kelepir.core.models import Evaluation, FairValue, Negotiation, Reason, Scores, Verdict
from kelepir.db import repo
from kelepir.db.connection import Database
from kelepir.notify import queries
from kelepir.notify.outbox import (
    REPEAT_CARD_DROP_PCT,
    automatic_card,
    card_rank,
    dedupe_key,
    enqueue_verdict,
    firsat_issues,
    flush,
    repeat_card_due,
    upgrade_due,
)

FAVOURITE = {"key": "corolla_hybrid", "label": "Toyota 1.8 Hybrid", "budget_ceiling": 1_200_000,
             "km_no_penalty_max": 220_000}


def opportunity(category: Category = Category.ARA, *, tier: Tier | None = Tier.P1,
                confidence: Confidence | None = Confidence.MEDIUM, r: float | None = -0.12,
                p: float | None = 0.8, rule_row: int = 7, row_level: bool = False, **scores_extra: Any) -> Evaluation:
    extra: dict[str, Any] = {"tier": tier.value if tier else None, "p_final_le_budget": p, **scores_extra}
    return Evaluation(listing_id=1, category=category, tier=tier, rule_row=rule_row,
                      scores=Scores(r=r, price_confidence=confidence, row_level=row_level, extra=extra))


def verdict(listing_id: int, *, category: Category = Category.ARA, price: int | None = 1_100_000,
            stage: Stage = Stage.QUICK) -> Verdict:
    return Verdict(listing_id=listing_id, stage=stage, category=category, delivery=Delivery.SILENT,
                   headline=f"{category.label_tr} · Corolla", car_label="Corolla", price_cash=price)


def _legacy(settings: Settings) -> Settings:
    return settings.model_copy(update={"telegram": settings.telegram.model_copy(update={"minimal": False})})


async def _cards(db: Database, listing_id: int) -> list[str]:
    return [r["dedupe_key"] for r in await db.fetchall(
        "SELECT dedupe_key FROM outbox WHERE kind = 'verdict' AND listing_id = ? ORDER BY id", (listing_id,))]


# --------------------------------------------------------------------------- which verdicts qualify


def test_the_repo_settings_carry_the_afternoon_policy(settings: Settings) -> None:
    firsat = settings.telegram.firsat
    assert settings.telegram.minimal and [t.value for t in firsat.tiers] == ["P1", "P2"]
    assert firsat.min_discount_pct == 3 and firsat.max_r == -0.03
    assert firsat.min_confidence is Confidence.LOW and firsat.min_budget_p == 0  # no extra conditions


def test_firsat_alinir_and_riskli_always_qualify(settings: Settings) -> None:
    for evaluation in (opportunity(Category.ALINIR, tier=Tier.P4, confidence=Confidence.LOW, r=0.1),
                       opportunity(Category.ALINIR, firsat=True, price_band="firsat")):
        assert firsat_issues(evaluation, settings) == [] and automatic_card(evaluation, settings) is Delivery.LOUD
    riskli = opportunity(Category.RISKLI_UCUZ, tier=Tier.P4, confidence=Confidence.LOW, r=-0.3, p=0.1)
    assert firsat_issues(riskli, settings) == [] and automatic_card(riskli, settings) is Delivery.SILENT


def test_a_p1_p2_ara_at_three_percent_below_the_market_qualifies(settings: Settings) -> None:
    assert automatic_card(opportunity(), settings) is Delivery.SILENT
    edge = opportunity(tier=Tier.P2, r=-0.03, confidence=Confidence.LOW, p=0.1)  # exactly at the limit
    assert firsat_issues(edge, settings) == [] and automatic_card(edge, settings) is Delivery.SILENT


@pytest.mark.parametrize(("evaluation", "issue"), [
    (opportunity(tier=Tier.P3), "model önceliği P3"),
    (opportunity(tier=Tier.P4), "model önceliği P4"),
    (opportunity(tier=None), "model önceliği P4"),  # unknown tier = 'not listed'
    (opportunity(r=-0.029), "piyasanın %3 altı"),
    (opportunity(r=0.02), "piyasanın %2 üstü"),
    (opportunity(r=None), "piyasa değeri bilinmiyor"),
])
def test_every_condition_is_needed(settings: Settings, evaluation: Evaluation, issue: str) -> None:
    issues = firsat_issues(evaluation, settings)
    assert len(issues) == 1 and issues[0].startswith(issue), issues
    assert automatic_card(evaluation, settings) is None


def test_a_favourite_with_olur_green_gets_its_ara_card(settings: Settings) -> None:
    """U19: 'Corolla 1.8 Hybrid Dream 2019 ... asking 1,220,000 -> 📞 ARA, favourite, olur 🟢' is a card
    even above the market price."""
    green = opportunity(r=0.04, favourite=FAVOURITE, olur={"score": 78, "level": "yuksek"})
    assert firsat_issues(green, settings) == [] and automatic_card(green, settings) is Delivery.SILENT
    yellow = opportunity(r=0.04, favourite=FAVOURITE, olur={"score": 55, "level": "orta"})
    issues = firsat_issues(yellow, settings)
    assert automatic_card(yellow, settings) is None and issues[-1].startswith("favori ama olur ihtimali 🟡 orta")


@pytest.mark.parametrize("evaluation", [
    opportunity(row_level=True),  # ⏳ İnceleniyor (U16): known only from a result row
    opportunity(pending_detail=True),
    opportunity(Category.ALINIR, row_level=True),
    opportunity(hidden=True, hidden_reason="kesin kural: kaput değişen"),  # U15
    opportunity(Category.ALINMAZ, hard_rule_reject=True, rule_row=1),
    opportunity(Category.DOLANDIRICILIK),
])
def test_pending_and_hidden_listings_never_get_a_card(settings: Settings, evaluation: Evaluation) -> None:
    assert automatic_card(evaluation, settings) is None and firsat_issues(evaluation, settings)


@pytest.mark.parametrize("category", [Category.ALINMAZ, Category.DOLANDIRICILIK, None])
def test_alinmaz_scam_and_filtered_verdicts_never_get_an_automatic_card(settings: Settings,
                                                                        category: Category | None) -> None:
    evaluation = opportunity(Category.ARA).model_copy(update={"category": category})
    assert automatic_card(evaluation, settings) is None and firsat_issues(evaluation, settings)


def test_fallbacks_read_the_fair_value_and_the_negotiation(settings: Settings) -> None:
    strict = settings.model_copy(update={"telegram": settings.telegram.model_copy(update={
        "firsat": settings.telegram.firsat.model_copy(update={"min_confidence": Confidence.MEDIUM,
                                                              "min_budget_p": 0.5})})})
    evaluation = Evaluation(listing_id=1, category=Category.ARA, tier=Tier.P2, scores=Scores(r=-0.2),
                            fair_value=FairValue(p25=1_000_000, p50=1_200_000, p75=1_300_000, n=9,
                                                 confidence=Confidence.MEDIUM),
                            negotiation=Negotiation(prior_pct=5, p_final_le_budget=0.9))
    assert firsat_issues(evaluation, strict) == []


def test_the_thresholds_come_from_the_settings(settings: Settings) -> None:
    strict = settings.model_copy(update={"telegram": settings.telegram.model_copy(update={
        "firsat": settings.telegram.firsat.model_copy(update={"tiers": [Tier.P1], "min_discount_pct": 15.0,
                                                              "min_confidence": Confidence.HIGH,
                                                              "min_budget_p": 0.9})})})
    issues = firsat_issues(opportunity(tier=Tier.P2, r=-0.12, p=0.8), strict)
    assert [i.split(" (")[0] for i in issues] == ["model önceliği P2", "piyasanın %12 altı", "fiyat güveni orta",
                                                  "bütçeye girme olasılığı %80"]


# The 8 📞 ARA cards of 2026-11-30 on the server: P4 cars, decision row 9 'fiyat teyidi gerekli:
# fiyat güveni düşük, piyasanın %20-40 altında görünüyor' (U14 regression).
SERVER_ARA_2026_11_30 = [
    ("2014 Passat 1.6 TDI, 254.000 km", -0.33),
    ("2014 Fiat Freemont 2.0 Multijet", -0.37),
    ("2017 Fiat 500L 1.6 Multijet", -0.37),
    ("2013 Opel Insignia 1.6 CDTi", -0.24),
    ("2015 Peugeot 508 1.6 BlueHDi", -0.21),
    ("2016 Citroen C5 1.6 HDi", -0.29),
    ("2014 Volvo S60 1.6 D", -0.40),
    ("2015 Kia Optima 1.7 CRDi", -0.20),
]


@pytest.mark.parametrize(("car", "r"), SERVER_ARA_2026_11_30)
def test_the_low_confidence_p4_ara_verdicts_of_the_server_get_no_card(settings: Settings, car: str, r: float) -> None:
    evaluation = opportunity(tier=Tier.P4, confidence=Confidence.LOW, r=r, p=1.0, rule_row=9).model_copy(
        update={"reasons": [Reason(code="ara_fiyat_teyidi", message=f"fiyat teyidi gerekli: fiyat güveni düşük, "
                                                                     f"piyasanın %{round(-r * 100)} altında görünüyor")]})
    assert automatic_card(evaluation, settings) is None, car
    issues = firsat_issues(evaluation, settings)
    assert issues == [issues[0]] and issues[0].startswith("model önceliği P4")
    # the same verdict of a priority model would be one (📞 'fiyatı teyit et' calls are worth it)
    assert automatic_card(evaluation.model_copy(update={
        "tier": Tier.P1, "scores": evaluation.scores.model_copy(update={
            "extra": {**evaluation.scores.extra, "tier": "P1"}})}), settings) is Delivery.SILENT


# --------------------------------------------------------------------------- one card per listing


def test_repeat_card_needs_a_real_price_drop() -> None:
    assert REPEAT_CARD_DROP_PCT == 3.0
    assert repeat_card_due(1_000_000, 970_000) and repeat_card_due(1_000_000, 900_000)
    assert not repeat_card_due(1_000_000, 970_001) and not repeat_card_due(1_000_000, 1_000_000)
    assert not repeat_card_due(1_000_000, 1_050_000)
    assert not repeat_card_due(None, 900_000) and not repeat_card_due(1_000_000, None)
    assert repeat_card_due(1_000_000, 950_000, drop_pct=5) and not repeat_card_due(1_000_000, 951_000, drop_pct=5)


def test_upgrade_rule() -> None:
    assert [card_rank(c) for c in (Category.ARA, Category.RISKLI_UCUZ, Category.ALINIR, Category.ALINMAZ)] == [
        1, 1, 2, 0]
    assert card_rank(Category.ALINIR, firsat=True) == 3 and card_rank("YOK") == 0 and card_rank(None) == 0
    ara = queries.CardRecord(id=1, category="ARA", price_cash=1_100_000, state="sent")
    alinir = queries.CardRecord(id=2, category="ALINIR", price_cash=1_100_000, state="sent")
    firsat = queries.CardRecord(id=3, category="ALINIR", price_cash=1_100_000, state="sent", firsat=True)
    assert upgrade_due(ara, Category.ALINIR) and upgrade_due(ara, Category.ALINIR, firsat=True)
    assert upgrade_due(alinir, Category.ALINIR, firsat=True)
    assert not upgrade_due(alinir, Category.ALINIR) and not upgrade_due(firsat, Category.ALINIR)
    assert not upgrade_due(alinir, Category.ARA) and not upgrade_due(None, Category.ALINIR)


async def test_an_automatic_listing_gets_one_card_until_an_upgrade_or_a_three_percent_drop(
        db: Database, settings: Settings) -> None:
    assert settings.telegram.minimal
    lid = await seed_listing(db, category=Category.ARA)
    first = await enqueue_verdict(db, verdict(lid, price=1_100_000), chat_id="1", settings=settings)
    assert first[1] is True
    assert await enqueue_verdict(db, verdict(lid, price=1_100_000), chat_id="1", settings=settings) == (first[0], False)
    # a deep result of the same verdict, a 2 % cheaper price: no second card
    assert await enqueue_verdict(db, verdict(lid, stage=Stage.DEEP), chat_id="1", settings=settings) == (0, False)
    assert await enqueue_verdict(db, verdict(lid, price=1_078_000), chat_id="1", settings=settings) == (0, False)
    sender = FakeSender()
    assert await flush(db, sender, settings=settings) == 1
    # an upgrade 📞 -> ✅ is a second card (policy of 2026-11-30 afternoon), ✅ -> ⭐ one more
    assert (await enqueue_verdict(db, verdict(lid, category=Category.ALINIR, price=1_100_000), chat_id="1",
                                  settings=settings))[1]
    firsat = Evaluation(listing_id=lid, category=Category.ALINIR, scores=Scores(r=-0.1, extra={"firsat": True}))
    assert (await enqueue_verdict(db, verdict(lid, category=Category.ALINIR, price=1_100_000), chat_id="1",
                                  settings=settings, evaluation=firsat))[1]
    # back down to 📞 at a slightly lower price: nothing
    assert await enqueue_verdict(db, verdict(lid, price=1_090_000), chat_id="1", settings=settings) == (0, False)
    # >= 3 % below the price on the last card: one more card; then that price is the reference
    second = await enqueue_verdict(db, verdict(lid, price=1_067_000), chat_id="1", settings=settings)
    assert second[1] is True
    assert await enqueue_verdict(db, verdict(lid, price=1_050_000), chat_id="1", settings=settings) == (0, False)
    assert await _cards(db, lid) == [dedupe_key(lid, Category.ARA, 1_100_000, Stage.QUICK),
                                     dedupe_key(lid, Category.ALINIR, 1_100_000, Stage.QUICK),
                                     dedupe_key(lid, Category.ALINIR, 1_100_000, Stage.QUICK) + ":firsat",
                                     dedupe_key(lid, Category.ARA, 1_067_000, Stage.QUICK)]
    record = await queries.last_verdict_card(db, lid)
    assert record is not None and record.category == "ARA" and not record.firsat


async def test_the_rule_spares_the_users_own_listings_failed_cards_and_the_u13_mode(
        db: Database, settings: Settings) -> None:
    own = await seed_listing(db, category=Category.ARA)
    listing = await repo.get_listing(db, own)
    assert listing is not None
    await repo.upsert_listing(db, listing.model_copy(update={"extra": {**listing.extra, "user_sent": True}}))
    await enqueue_verdict(db, verdict(own), chat_id="1", settings=settings)
    assert (await enqueue_verdict(db, verdict(own, category=Category.ALINMAZ), chat_id="1", settings=settings))[1]
    # a card that never reached the user (failed / expired) does not count
    lost = await seed_listing(db, category=Category.ARA)
    item_id, _ = await enqueue_verdict(db, verdict(lost), chat_id="1", settings=settings)
    await repo.outbox_mark_failed(db, item_id, "süresi doldu (gönderilmedi)", final=True)
    assert await queries.last_verdict_card(db, lost) is None
    assert (await enqueue_verdict(db, verdict(lost, price=1_090_000), chat_id="1", settings=settings))[1]
    # telegram.minimal: false keeps the U13 dedupe (a new category is a new card)
    old = await seed_listing(db, category=Category.ALINIR)
    await enqueue_verdict(db, verdict(old, category=Category.ALINIR), chat_id="1", settings=_legacy(settings))
    assert (await enqueue_verdict(db, verdict(old), chat_id="1", settings=_legacy(settings)))[1]


async def test_last_verdict_card_reads_the_price_of_new_and_older_items(db: Database, settings: Settings) -> None:
    lid = await seed_listing(db, category=Category.ARA)
    assert await queries.last_verdict_card(db, lid) is None
    await enqueue_verdict(db, verdict(lid, price=1_200_000), chat_id="1", settings=settings)
    record = await queries.last_verdict_card(db, lid)
    assert record is not None and (record.price_cash, record.category, record.state) == (1_200_000, "ARA", "pending")
    # an item queued before U14 has no 'price_cash' in its payload: the dedupe key carries it
    older = await seed_listing(db, category=Category.ARA)
    await repo.outbox_add(db, dedupe_key=dedupe_key(older, Category.ARA, 1_150_000, Stage.QUICK), kind="verdict",
                          payload={"category": "ARA", "texts": ["<b>eski</b>"]}, chat_id="1", listing_id=older)
    legacy = await queries.last_verdict_card(db, older)
    assert legacy is not None and legacy.price_cash == 1_150_000
    unknown = await seed_listing(db, category=Category.ARA, price=None)
    await repo.outbox_add(db, dedupe_key=dedupe_key(unknown, Category.ARA, None, Stage.QUICK), kind="verdict",
                          payload={}, chat_id="1", listing_id=unknown)
    nameless = await queries.last_verdict_card(db, unknown)
    assert nameless is not None and nameless.price_cash is None and nameless.state == OutboxState.PENDING.value
    # a card without a known price never allows a 'price drop' card (an upgrade still can)
    assert await enqueue_verdict(db, verdict(unknown, price=900_000), chat_id="1", settings=settings) == (0, False)
