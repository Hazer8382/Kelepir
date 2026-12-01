"""What the panel and Telegram show (notify.verdicts, decisions.md U15-U21): hidden listings (U15),
⏳ İnceleniyor (U16), ⭐ FIRSAT and the 🤝 offer (U17), favourites / olur / reserve (U19), the user's
own mark and the AI review state (U21) - and the SQL mirror in notify.queries agrees with Python."""

from __future__ import annotations

import itertools
from datetime import datetime, timedelta
from typing import Any

import pytest
from helpers_ui import make_listing, reason

from kelepir.core.enums import Category, FilterStep, ListingSource, PriceStatus, Severity, Stage, Visibility
from kelepir.core.models import Evaluation, FilterResult, Listing, Negotiation, PriceInfo, Scores
from kelepir.core.timeutil import now, tr_tz
from kelepir.db import repo
from kelepir.db.connection import Database
from kelepir.notify import queries
from kelepir.notify import verdicts as vv

_ids = itertools.count(1)


def ev(category: Category | None = Category.ARA, *, row_level: bool = False, rule_row: int | None = 7,
       r: float | None = -0.05, negotiation: Negotiation | None = None, reasons: list[Any] | None = None,
       **extra: Any) -> Evaluation:
    if category is None:
        return Evaluation(listing_id=1, filter_result=FilterResult.fail(FilterStep.F1, [reason("liste dışı")]))
    return Evaluation(listing_id=1, category=category, rule_row=rule_row, negotiation=negotiation,
                      reasons=reasons or [], scores=Scores(r=r, row_level=row_level, extra=dict(extra)))


# --------------------------------------------------------------------------- U17 offer


@pytest.mark.parametrize(("price", "opening"), [
    (1_100_000, 1_065_000),  # U17 example: 'at 1,100,000 -> 📞 ARA (teklif ~1,070,000)'
    (1_220_000, 1_180_000),  # U19 example: 'asking 1,220,000 -> teklif ~1,170,000'
    (800_000, 775_000),  # below 833,333 TL the 25,000 TL floor is bigger than 3 %
    (1_000_000, 970_000),
    (1_234_567, 1_195_000),
])
def test_opening_offer_formula(price: int, opening: int) -> None:
    assert vv.opening_offer(price) == opening
    assert opening % 5_000 == 0 and opening <= price - max(25_000, price * 0.03)


def test_offer_for_uses_the_rules_value_else_the_formula_and_a_sensible_target() -> None:
    listing = make_listing(price=PriceInfo(raw="1.100.000 TL", status=PriceStatus.NAKIT, amount=1_100_000,
                                           cash=1_100_000))
    computed = vv.offer_for(ev(negotiation=Negotiation(prior_pct=2, expected_final=1_082_400)), listing)
    assert computed == vv.Offer(opening=1_065_000, target=1_080_000, computed=True)
    ruled = vv.offer_for(ev(offer={"opening": 1_070_000, "target": 1_085_000, "line": "🤝 Teklif: 1.070.000 TL"}),
                         listing)
    assert ruled == vv.Offer(opening=1_070_000, target=1_085_000, computed=False)
    # an expected final below the opening offer is no target
    assert vv.offer_for(ev(negotiation=Negotiation(prior_pct=8, expected_final=1_010_000)), listing).target is None
    for category in (Category.ALINIR, Category.RISKLI_UCUZ):
        assert vv.offer_for(ev(category), listing) is not None
    for evaluation in (ev(Category.ALINMAZ), ev(Category.DOLANDIRICILIK), ev(None), ev(row_level=True),
                       ev(hidden=True, hidden_reason="kaput değişen")):
        assert vv.offer_for(evaluation, listing) is None
    assert vv.offer_for(ev(), make_listing(price=None)) is None
    assert vv.offer_for(ev(), None, price=1_000_000).opening == 970_000


# --------------------------------------------------------------------------- U15 / U16 / U17 flags


def test_hidden_reasons() -> None:
    assert vv.hidden_reason(ev(hidden=True, hidden_reason="kesin kural: kaput değişen")) == "kesin kural: kaput değişen"
    assert vv.hidden_reason(ev(Category.ALINMAZ, rule_row=1, hard_rule_reject=True,
                               reasons=[reason("2 boyalı parça", severity=Severity.F1),
                                        reason("kaput boyalı", severity=Severity.R)])) == "kaput boyalı"
    scam = vv.hidden_reason(ev(Category.DOLANDIRICILIK, scam_signals=["kapora istiyor"]))
    assert scam == "🚨 Dolandırıcılık şüphesi: kapora istiyor"
    assert vv.hidden_reason(ev(Category.ALINMAZ, rule_row=1)) == vv.HIDDEN_DEFAULT_REASON
    for visible in (ev(), ev(Category.ALINMAZ, rule_row=10), ev(Category.RISKLI_UCUZ, rule_row=4), ev(None)):
        assert not vv.is_hidden(visible)


def test_pending_firsat_and_labels() -> None:
    pending = ev(row_level=True)
    assert vv.is_pending(pending) and vv.is_pending(ev(pending_detail=True))
    assert vv.display_label(pending) == "⏳ İnceleniyor" and vv.display_css(pending) == "inceleniyor"
    assert vv.display_label(ev(Category.ALINMAZ, row_level=True)) == "⏳ İnceleniyor"  # never ❌ for a row (U16)
    assert not vv.is_pending(ev(row_level=True, hidden=True))  # hidden wins
    firsat = ev(Category.ALINIR, firsat=True)
    assert vv.is_firsat(firsat) and vv.is_firsat(ev(Category.ALINIR, price_band="firsat"))
    assert not vv.is_firsat(ev(Category.ARA, firsat=True))
    assert (vv.display_label(firsat), vv.display_name(firsat), vv.display_emoji(firsat)) == ("⭐ FIRSAT", "FIRSAT", "⭐")
    assert vv.display_label(ev(Category.ALINIR)) == "✅ ALINIR" and vv.display_label(ev(None)) == "Elendi"
    assert vv.first_action(ev(Category.ALINIR, first_action="📄 Ekspertiz raporu iste")) == "📄 Ekspertiz raporu iste"


# --------------------------------------------------------------------------- U19


def test_favourite_olur_and_reserve() -> None:
    evaluation = ev(favourite={"key": "corolla_hybrid", "label": "Toyota 1.8 Hybrid", "budget_ceiling": 1_200_000,
                               "km_no_penalty_max": 220_000},
                    olur={"score": 78, "level": "yuksek", "emoji": "🟢", "label": "🟢 yüksek"},
                    maintenance_reserve={"family": "corolla", "km": 180_000,
                                         "items": ["motor + invertör antifrizi", "e-CVT yağı", "12V akü",
                                                   "fren hidroliği"],
                                         "cost_tl": [30_000, 50_000],
                                         "note": "Hibrit batarya 10 yaşına kadar Toyota Hibrit Sağlık Kontrolü ile "
                                                 "güvencede.", "line": "Yakın bakım rezervi ..."})
    assert vv.favourite_of(evaluation) == vv.Favourite(label="Toyota 1.8 Hybrid", ceiling=1_200_000, km_free=220_000)
    olur = vv.olur_of(evaluation)
    assert olur is not None and (olur.score, olur.band, olur.text) == (78, "yuksek", "🟢 yüksek")
    assert vv.favourite_line(evaluation) == "⭐ Favori · Olur: 🟢 yüksek"
    lines, total, note = vv.reserve_of(evaluation)
    assert lines == ["motor + invertör antifrizi", "e-CVT yağı", "12V akü", "fren hidroliği"]
    assert total == (30_000, 50_000) and note.startswith("Hibrit batarya 10 yaşına")
    assert [vv.Olur(score=s).text for s in (70, 69, 40, 39)] == ["🟢 yüksek", "🟡 orta", "🟡 orta", "🔴 düşük"]
    assert vv.olur_of(ev(olur=55)).band == "orta" and vv.favourite_of(ev(favourite=True)) == vv.Favourite()
    assert vv.favourite_of(ev(favourite=None)) is None and vv.favourite_line(ev()) is None
    assert vv.favourite_line(ev(favourite=True)) == "⭐ Favori"


# --------------------------------------------------------------------------- U21 user mark and groups


def test_user_mark_wins_the_grouping() -> None:
    plain = make_listing()
    marked = make_listing(extra={vv.USER_VERDICT_KEY: "alinir"})
    assert vv.group_key(plain, ev()) == "aranacaklar" and vv.group_key(marked, ev()) == "alinabilir"
    # round 5: a listing not opened and read is never listed (only counted in '⏳ Okunuyor: N')
    assert vv.group_key(plain, ev(row_level=True)) is None
    assert vv.group_key(plain, ev(Category.ALINIR)) == "alinabilir"
    assert vv.group_key(plain, ev(Category.RISKLI_UCUZ)) == "aranacaklar"
    assert vv.group_key(plain, ev(Category.ALINMAZ, rule_row=10)) == "alinmaz"
    assert vv.group_key(plain, ev(Category.ALINMAZ, rule_row=1)) is None  # hidden: Elenenler
    assert vv.group_key(plain, ev(None)) is None
    back = make_listing(extra={vv.USER_VERDICT_KEY: "ara"})
    assert vv.group_key(back, ev(Category.ALINMAZ, rule_row=1)) == "aranacaklar"  # the user takes it back
    rejected = make_listing(extra={vv.USER_VERDICT_KEY: "alinmaz"})  # U25: his ❌ goes to Elenenler
    assert vv.group_key(rejected, ev(Category.ALINIR)) is None
    assert vv.user_hidden_reason(rejected) == "Senin kararın: ❌ Alınmaz"
    inc = ev(inceleme={"reason": "sol ön çamurluk değişen", "source": "kural"})
    assert vv.group_key(plain, inc) == "inceleme" and vv.display_label(inc) == "🔍 İnceleme"
    assert vv.group_key(marked, inc) == "alinabilir"  # one click moves it at once
    assert vv.user_verdict_label(marked) == "✅ Alınır" and vv.user_verdict(make_listing(extra={
        vv.USER_VERDICT_KEY: "belki"})) is None
    assert vv.is_call_candidate(plain, ev()) and not vv.is_call_candidate(plain, ev(row_level=True))


# --------------------------------------------------------------------------- AI review


def test_ai_review_states() -> None:
    at = datetime(2026, 11, 30, 14, 5, tzinfo=tr_tz())
    listing = make_listing()
    assert vv.ai_review(listing, ev(), job_state="pending").word == "bekliyor"
    assert vv.ai_review(listing, ev(), job_state="running").detail == "şu an çalışıyor"
    parked = vv.ai_review(listing, ev(), job_state="parked", job_error="usage_limit: limit")
    assert parked.state == "bekliyor" and parked.detail == "Claude kullanım sınırı"
    done = vv.ai_review(listing, ev(), job_state="done", deep_at=at, job_at=at)
    assert done.text == "🤖 AI incelemesi: yapıldı (30.11 14:05)" and done.css == "ok"
    failed = vv.ai_review(listing, ev(), job_state="failed", job_error="auth: Claude oturumu", job_at=at)
    assert failed.text == "🤖 AI incelemesi: yapılamadı (Claude oturumu geçersiz)"
    assert vv.ai_review(listing, ev(row_level=True)).detail == "önce ilan detayı okunmalı"
    assert vv.ai_review(listing, ev(Category.ALINMAZ, rule_row=1)).state == "yok"
    # U24: the current stock gets its AI decision too (queued after the new listings of its group)
    stock = vv.ai_review(make_listing(extra={"baseline": True}), ev(ai_pending=True, authority="yz"))
    assert stock.state == "bekliyor" and "sırada" in (stock.detail or "")
    final = vv.ai_review(listing, ev(Category.ALINMAZ, rule_row=10, authority="kural"))
    assert final.state == "yok" and "kuralın kararı kesin" in (final.detail or "")


# --------------------------------------------------------------------------- text hygiene


def test_distance_and_no_negotiation_texts_are_cleaned() -> None:
    assert vv.clean_reason("pahalı: piyasanın %2 altı (eşik %10; P1 kademe; uzaklık +2 puan)") == (
        "pahalı: piyasanın %2 altı (eşik %10; P1 kademe)")
    assert vv.clean_reason("(uzaklık +4 puan) eşik") == "eşik"
    assert "uzaklık" not in vv.clean_reason("eşik %12 (uzaklık +6 puan)")
    assert vv.fix_negotiation_text("Fiyat iyi, pazarlığa gerek yok.\nAçılış: x") == (
        "Fiyat iyi, pazarlık yine de yapılır (açılış teklifiyle başla).\nAçılış: x")
    assert "gerek" not in vv.fix_negotiation_text("Pazarlık yapmaya gerek yok")


# --------------------------------------------------------------------------- SQL mirror (notify.queries)


CASES: list[tuple[str, Evaluation, dict[str, Any]]] = [
    ("ara", ev(), {}),
    ("alinir", ev(Category.ALINIR), {}),
    ("firsat", ev(Category.ALINIR, firsat=True), {}),
    ("riskli", ev(Category.RISKLI_UCUZ, rule_row=4), {}),
    ("alinmaz", ev(Category.ALINMAZ, rule_row=10, r=0.2), {}),
    ("pending", ev(row_level=True, rule_row=5), {}),
    ("pending_flag", ev(pending_detail=True, rule_row=5), {}),
    ("pending_alinmaz", ev(Category.ALINMAZ, row_level=True, rule_row=10), {}),
    ("hidden_flag", ev(Category.ALINMAZ, hidden=True, hidden_reason="kaput değişen"), {}),
    ("hard_rule", ev(Category.ALINMAZ, rule_row=1, hard_rule_reject=True), {}),
    ("scam", ev(Category.DOLANDIRICILIK, rule_row=3), {}),
    ("filtered", ev(None), {}),
    ("marked_hidden", ev(Category.ALINMAZ, rule_row=1, hard_rule_reject=True), {vv.USER_VERDICT_KEY: "alinir"}),
    ("marked_alinmaz", ev(Category.ALINIR), {vv.USER_VERDICT_KEY: "alinmaz", vv.USER_VERDICT_AT_KEY: "2026-11-30T20:00:00+03:00"}),
    ("inceleme", ev(inceleme={"reason": "sol ön çamurluk değişen", "source": "kural"}, authority="inceleme"), {}),
    ("ai_pending", ev(ai_pending=True, authority="yz"), {}),
    ("marked_filtered", ev(None), {vv.USER_VERDICT_KEY: "ara"}),
]


async def _seed(db: Database, evaluation: Evaluation, extra: dict[str, Any], *, source: ListingSource =
                ListingSource.SAHIBINDEN, minutes: int = 0) -> int:
    listing = Listing(source=source, source_listing_id=f"vv{next(_ids)}", visibility=Visibility.ALERT_ONLY,
                      make="Renault", model="Clio", model_year=2020, km=90_000, extra=extra)
    lid = await repo.upsert_listing(db, listing)
    await repo.add_observation(db, lid, price=PriceInfo(raw="1.100.000 TL", status=PriceStatus.NAKIT,
                                                         amount=1_100_000, cash=1_100_000), km=90_000, channel="panel")
    await repo.save_evaluation(db, lid, evaluation.model_copy(update={"listing_id": lid,
                                                                      "created_at": now() - timedelta(minutes=minutes)}))
    return lid


async def test_the_sql_groups_agree_with_python(db: Database) -> None:
    ids = {name: await _seed(db, evaluation, extra) for name, evaluation, extra in CASES}
    # U20: a listing of a removed Gözcü site stored before the removal is never listed; the source has
    # no ListingSource value any more, so the stored row gets its raw source string with plain SQL
    removed = await _seed(db, ev(Category.ALINIR), {}, source=ListingSource.OTHER)
    await db.execute("UPDATE listing SET source = 'carvak' WHERE id = ?", (removed,))
    rows = await db.fetchall(f"SELECT l.id AS id, {queries.GROUP_SQL} AS g FROM listing l "
                             f"{queries._LATEST_EVAL_JOIN}")
    sql = {int(r["id"]): r["g"] for r in rows}
    for name, lid in ids.items():
        listing = await repo.get_listing(db, lid)
        evaluation = await repo.latest_evaluation(db, lid)
        assert sql[lid] == vv.group_key(listing, evaluation), name
    page = await queries.listing_page(db, queries.ListFilter(), limit=100)
    shown = {r.listing_id for r in page.rows}
    assert shown == {lid for lid in ids.values() if sql[lid] is not None} and removed not in shown
    # U25: the user's own ❌ is on 'Elenenler' ('Senin kararın'); İnceleme is its own group
    assert page.chip_counts == {"alinabilir": 3, "aranacaklar": 4, "inceleme": 1, "alinmaz": 1}
    assert page.group_counts == page.chip_counts
    # round 5: rows whose page was not read are never listed, only counted ('⏳ Okunuyor: N')
    assert not shown & {ids["pending"], ids["pending_flag"], ids["pending_alinmaz"]}
    hidden = {r.listing_id for r in await queries.hidden_rows(db, since=now() - timedelta(days=1))}
    assert hidden == {ids["hidden_flag"], ids["hard_rule"], ids["scam"], ids["marked_alinmaz"]}  # ✅/📞 marks are in the lists
    assert await queries.inceleme_count(db) == 1
    assert [r.listing_id for r in await queries.inceleme_rows(db)] == [ids["inceleme"]]
    assert await queries.hidden_count(db, since=now() - timedelta(days=1)) == 3
    assert await queries.pending_count(db) == 3
    only = await queries.listing_page(db, queries.ListFilter.parse(grup="inceleme"), limit=100)
    assert {r.listing_id for r in only.rows} == {ids["inceleme"]}
    assert only.chip_counts == page.chip_counts and only.group_counts["inceleme"] == 1
    assert only.group_counts["alinabilir"] == 0
    calls = {r.listing_id for r in await queries.call_list_rows(db, limit=50)}
    assert calls == {ids[n] for n in ("ara", "alinir", "firsat", "riskli", "marked_hidden", "marked_filtered",
                                    "ai_pending")}  # U24: 📞 ARA · 🤖 AI değerlendiriyor is called too


async def test_ai_reviews_of_listing_rows(db: Database) -> None:
    lid = await _seed(db, ev(), {})
    other = await _seed(db, ev(), {})
    await db.execute("INSERT INTO job (listing_id, lane, kind, priority, state, idem_key, attempts, created_at, "
                     "updated_at) VALUES (?, 'A', 'analyze', 50, 'pending', 'k1', 0, ?, ?)",
                     (lid, "2026-11-30T10:00:00.000000+03:00", "2026-11-30T10:00:00.000000+03:00"))
    rows = await queries.rows_for(db, [lid, other])
    reviews = await queries.ai_reviews(db, rows)
    assert reviews[lid].state == "bekliyor" and reviews[other].state == "yok"
    await repo.save_evaluation(db, other, ev().model_copy(update={"listing_id": other, "stage": Stage.DEEP}))
    reviews = await queries.ai_reviews(db, await queries.rows_for(db, [other]))
    assert reviews[other].state == "yapildi"
    assert await queries.ai_reviews(db, []) == {}
