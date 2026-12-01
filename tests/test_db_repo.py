"""Database connection + repo functions (async, single writer)."""

from __future__ import annotations

import asyncio
from datetime import timedelta

import pytest

from kelepir.core.enums import (
    CallStatus,
    Category,
    Channel,
    Delivery,
    FactSource,
    FilterStep,
    GearboxClass,
    JobKind,
    JobLane,
    JobState,
    ListingSource,
    OutboxState,
    Part,
    PartStatus,
    PriceStatus,
    SellerType,
    Stage,
    Tier,
    Visibility,
)
from kelepir.core.models import (
    Evaluation,
    Fact,
    FairValue,
    FilterResult,
    Listing,
    PriceInfo,
    Question,
    Reason,
    Scores,
)
from kelepir.core.timeutil import now
from kelepir.db import repo
from kelepir.db.connection import Database


def _listing(**kwargs: object) -> Listing:
    base: dict[str, object] = {
        "source": ListingSource.SAHIBINDEN,
        "source_listing_id": "1234567890",
        "visibility": Visibility.ALERT_ONLY,
    }
    base.update(kwargs)
    return Listing(**base)  # type: ignore[arg-type]


async def test_pragmas_and_reader_is_read_only(db: Database) -> None:
    assert await db.fetchval("PRAGMA journal_mode") == "wal"
    assert await db.fetchval("PRAGMA busy_timeout") == 5000
    assert await db.fetchval("PRAGMA synchronous") == 1  # NORMAL
    assert await db.fetchval("PRAGMA foreign_keys") == 1
    with pytest.raises(Exception, match="readonly"):
        await db.fetchall("INSERT INTO app_state (key, value_json, updated_at) VALUES ('x', '1', 't')")


async def test_write_transaction_rolls_back(db: Database) -> None:
    def _fn(conn):  # type: ignore[no-untyped-def]
        conn.execute("INSERT INTO app_state (key, value_json, updated_at) VALUES ('k', '1', 't')")
        raise RuntimeError("boom")

    with pytest.raises(RuntimeError):
        await db.write(_fn)
    assert await repo.get_state(db, "k") is None
    res = await db.execute("INSERT INTO app_state (key, value_json, updated_at) VALUES ('k', '2', 't')")
    assert res.rowcount == 1
    assert await repo.get_state(db, "k") == 2


async def test_concurrent_writes_are_serialised(db: Database) -> None:
    await asyncio.gather(*(repo.set_state(db, f"key{i}", i) for i in range(50)))
    assert await db.fetchval("SELECT COUNT(*) FROM app_state") == 50


async def test_upsert_listing_insert_and_merge(db: Database) -> None:
    t0 = now() - timedelta(hours=2)
    first = _listing(make="Toyota", model="Corolla", km=150000, gearbox_class=GearboxClass.E_CVT,
                     seller_type=SellerType.PRIVATE, provenance={"km": FactSource.ALERT_MAIL},
                     extra={"a": 1}, title="Corolla 1.8 Hybrid", plate_norm="42ABC123")
    lid = await repo.upsert_listing(db, first, seen_at=t0)
    update = _listing(visibility=Visibility.USER_SUBMITTED, km=151000, city="Konya",
                      gearbox_class=GearboxClass.UNKNOWN, seller_type=SellerType.UNKNOWN,
                      provenance={"city": FactSource.LISTING}, extra={"b": 2})
    lid2 = await repo.upsert_listing(db, update)
    assert lid2 == lid
    stored = await repo.get_listing(db, lid)
    assert stored is not None
    assert stored.make == "Toyota" and stored.title == "Corolla 1.8 Hybrid"  # nulls keep old values
    assert stored.km == 151000 and stored.city == "Konya"                    # new values overwrite
    assert stored.gearbox_class is GearboxClass.E_CVT                         # unknown never overwrites
    assert stored.seller_type is SellerType.PRIVATE
    assert stored.visibility is Visibility.ALERT_ONLY                          # alert_only beats user_submitted
    assert stored.provenance == {"km": FactSource.ALERT_MAIL, "city": FactSource.LISTING}
    assert stored.extra == {"a": 1, "b": 2}
    assert stored.plate_norm == "42ABC123" and stored.vehicle_id is not None
    assert stored.first_seen is not None and stored.last_seen is not None
    assert stored.first_seen < stored.last_seen
    assert (await repo.find_listing(db, "sahibinden", "1234567890")).id == lid  # type: ignore[union-attr]
    assert await repo.find_listing(db, "arabam", "1234567890") is None
    other = await repo.upsert_listing(db, _listing(source_listing_id="999", plate_norm="42ABC123"))
    assert (await repo.get_listing(db, other)).vehicle_id == stored.vehicle_id  # type: ignore[union-attr]


async def test_a_listing_of_a_retired_source_still_loads(db: Database) -> None:
    """A row stored with a source the enum no longer has (the removed Gözcü sites, decisions.md U20/U22)
    loads as ``other`` instead of failing every read that touches it."""
    lid = await repo.upsert_listing(db, _listing(source_listing_id="541499", make="Renault", extra={"gozcu": True}))
    for retired in ("spoticar", "borusannext", "dod", "carvak"):
        await db.execute("UPDATE listing SET source = ? WHERE id = ?", (retired, lid))
        stored = await repo.get_listing(db, lid)
        assert stored is not None and stored.source is ListingSource.OTHER, retired
        assert stored.source_listing_id == "541499" and stored.make == "Renault" and stored.extra == {"gozcu": True}
    found = await repo.find_listing(db, "carvak", "541499")  # looked up by its stored raw source
    assert found is not None and found.id == lid and found.source is ListingSource.OTHER


async def test_observations_append_only_on_change(db: Database) -> None:
    lid = await repo.upsert_listing(db, _listing())
    price = PriceInfo(raw="1.199.000 TL", status=PriceStatus.NAKIT, amount=1_199_000, cash=1_199_000)
    t = now()
    assert await repo.add_observation(db, lid, price=price, km=148000, channel=Channel.IMAP, observed_at=t)
    assert await repo.add_observation(db, lid, price=price, km=148000, channel="panel",
                                      observed_at=t + timedelta(minutes=1)) is None
    cut = PriceInfo(raw="1.150.000 TL", status=PriceStatus.NAKIT, amount=1_150_000, cash=1_150_000)
    assert await repo.add_observation(db, lid, price=cut, km=148000, channel=Channel.IMAP,
                                      observed_at=t + timedelta(minutes=2))
    assert await repo.add_observation(db, lid, price=None, km=None, channel=Channel.IMAP) is None
    history = await repo.get_observations(db, lid)
    assert [o.price_cash for o in history] == [1_199_000, 1_150_000]
    assert history[0].channel == "imap"
    listing = await repo.get_listing(db, lid)
    assert listing is not None and listing.price is not None
    assert listing.price.cash == 1_150_000 and listing.price.status is PriceStatus.NAKIT


async def test_facts_dedupe_and_round_trip(db: Database) -> None:
    lid = await repo.upsert_listing(db, _listing())
    facts = [
        Fact.damage(Part.HOOD, PartStatus.ORIGINAL, source=FactSource.LISTING, evidence="şema"),
        Fact(field="heavy_damage", value=False, source=FactSource.LISTING, evidence="Ağır Hasar Kayıtlı: Hayır"),
        Fact(field="tramer", value={"records": [{"amount_tl": 12000, "year": 2023}]}, source=FactSource.SELLER_PHONE,
             confidence=0.8),
    ]
    assert await repo.add_facts(db, lid, facts) == 3
    assert await repo.add_facts(db, lid, facts) == 0  # exact duplicates skipped
    assert await repo.add_facts(db, lid, []) == 0
    stored = await repo.get_facts(db, lid)
    assert [f.field for f in stored] == ["damage.hood", "heavy_damage", "tramer"]
    assert stored[0].as_damage_part().status is PartStatus.ORIGINAL  # type: ignore[union-attr]
    assert stored[1].value is False and stored[2].confidence == pytest.approx(0.8)
    assert stored[2].created_at is not None and stored[2].id is not None
    only = await repo.get_facts(db, lid, fields=["tramer"])
    assert len(only) == 1


async def test_save_and_load_evaluation(db: Database) -> None:
    lid = await repo.upsert_listing(db, _listing())
    quick = Evaluation(
        stage=Stage.QUICK, category=Category.ARA, tier=Tier.P1, delivery=Delivery.BUNDLE, rule_row=7,
        reasons=[Reason(code="hood_unknown", message="kaput belirtilmemiş", part=Part.HOOD)],
        filter_result=FilterResult.ok(tier=Tier.P1),
        fair_value=FairValue(p25=1_100_000, p50=1_200_000, p75=1_280_000, n=5),
        scores=Scores(r=-0.10, r_threshold=-0.08),
        questions=[Question(code="hood", text="Kaput orijinal mi?", priority=1)],
        facts=[Fact(field="lpg", value="none", source=FactSource.LISTING)],
        created_at=now() - timedelta(minutes=5),
    )
    eid = await repo.save_evaluation(db, lid, quick)
    deep = Evaluation(stage=Stage.DEEP, category=Category.ALINMAZ, ai_category=Category.ALINMAZ,
                      filter_result=FilterResult.ok(tier=Tier.P1), report={"ozet": "Kaput boyalı çıktı"})
    await repo.save_evaluation(db, lid, deep)
    latest_quick = await repo.latest_evaluation(db, lid, stage=Stage.QUICK)
    assert latest_quick is not None and latest_quick.id == eid
    expected = quick.model_copy(update={"id": eid, "listing_id": lid, "facts": []})
    assert latest_quick == expected
    latest = await repo.latest_evaluation(db, lid)
    assert latest is not None and latest.stage is Stage.DEEP and latest.report == {"ozet": "Kaput boyalı çıktı"}
    assert [f.field for f in await repo.get_facts(db, lid)] == ["lpg"]  # evaluation facts stored


async def test_list_evaluations_and_filtered(db: Database) -> None:
    lid = await repo.upsert_listing(db, _listing())
    rejected = Evaluation(filter_result=FilterResult.fail(FilterStep.F2, [Reason(code="price", message="bant dışı")]))
    await repo.save_evaluation(db, lid, rejected)
    await repo.save_evaluation(db, lid, Evaluation(category=Category.ALINIR, filter_result=FilterResult.ok()))
    assert len(await repo.list_evaluations(db)) == 2
    filtered = await repo.list_evaluations(db, filtered_only=True)
    assert len(filtered) == 1 and filtered[0].filter_result.failed_step is FilterStep.F2
    assert filtered[0].category is None
    assert len(await repo.list_evaluations(db, category=Category.ALINIR)) == 1
    assert await repo.list_evaluations(db, since=now() + timedelta(hours=1)) == []


async def test_job_queue_lanes_priority_and_idempotency(db: Database) -> None:
    lid = await repo.upsert_listing(db, _listing())
    a_low, created = await repo.enqueue_job(db, kind=JobKind.ANALYZE, lane=JobLane.A, idem_key="a1", listing_id=lid,
                                            priority=50, payload={"images": 3})
    assert created
    assert await repo.enqueue_job(db, kind=JobKind.ANALYZE, lane=JobLane.A, idem_key="a1") == (a_low, False)
    a_high, _ = await repo.enqueue_job(db, kind=JobKind.ANALYZE, lane=JobLane.A, idem_key="a2", priority=10)
    u_job, _ = await repo.enqueue_job(db, kind=JobKind.EXTRACT, lane=JobLane.U, idem_key="u1", priority=10)

    claimed = await repo.claim_job(db, JobLane.A)
    assert claimed is not None and claimed.id == a_high  # lower priority value first
    assert claimed.state is JobState.RUNNING and claimed.attempts == 1 and claimed.started_at is not None
    assert (await repo.claim_job(db, JobLane.U, kinds=[JobKind.ANALYZE])) is None
    assert (await repo.claim_job(db, JobLane.U)).id == u_job  # type: ignore[union-attr]
    second = await repo.claim_job(db, JobLane.A)
    assert second is not None and second.id == a_low and second.payload == {"images": 3}
    assert await repo.claim_job(db, JobLane.A) is None

    await repo.finish_job(db, a_high, state=JobState.DONE, result={"usage": {"input_tokens": 10}})
    done = await repo.get_job(db, a_high)
    assert done is not None and done.state is JobState.DONE and done.finished_at is not None
    assert done.result == {"usage": {"input_tokens": 10}}

    # parked jobs come back after park_until
    await repo.finish_job(db, a_low, state=JobState.PARKED, error="usage limit", park_until=now() + timedelta(minutes=30))
    assert await repo.claim_job(db, JobLane.A) is None
    resumed = await repo.claim_job(db, JobLane.A, at=now() + timedelta(minutes=31))
    assert resumed is not None and resumed.id == a_low and resumed.attempts == 2

    # restart recovery
    assert await repo.reset_running_jobs(db) == 2  # u_job and a_low were running
    assert (await repo.get_job(db, u_job)).state is JobState.PENDING  # type: ignore[union-attr]

    # requeue a finished job
    assert await repo.enqueue_job(db, kind=JobKind.ANALYZE, lane=JobLane.A, idem_key="a2", requeue=True) == (a_high, True)
    assert (await repo.get_job(db, a_high)).state is JobState.PENDING  # type: ignore[union-attr]

    started_today = await repo.count_jobs(db, lane=JobLane.A, started_since=now() - timedelta(hours=1))
    assert started_today == 2
    assert await repo.count_jobs(db, states=[JobState.PENDING]) == 3

    with pytest.raises(ValueError):
        await repo.finish_job(db, a_low, state=JobState.PARKED)
    with pytest.raises(ValueError):
        await repo.finish_job(db, a_low, state=JobState.RUNNING)


async def test_claude_run_record(db: Database) -> None:
    rid = await repo.add_claude_run(db, kind=JobKind.TEST, started_at=now(), lane=JobLane.U, model="opus",
                                    duration_ms=6000, subtype="success", num_turns=2,
                                    usage={"input_tokens": 100}, cost_usd=0.01)
    row = await db.fetchone("SELECT * FROM claude_run WHERE id = ?", (rid,))
    assert row is not None and row["subtype"] == "success" and row["kind"] == "test"


async def test_outbox(db: Database) -> None:
    oid, created = await repo.outbox_add(db, dedupe_key="l1:ALINIR:1199000", kind="verdict",
                                         payload={"headline": "✅ ALINIR"}, chat_id="42")
    assert created
    assert await repo.outbox_add(db, dedupe_key="l1:ALINIR:1199000", kind="verdict", payload={}) == (oid, False)
    pending = await repo.outbox_pending(db)
    assert [p.id for p in pending] == [oid] and pending[0].payload == {"headline": "✅ ALINIR"}
    await repo.outbox_mark_failed(db, oid, "timeout")
    item = await repo.outbox_get(db, "l1:ALINIR:1199000")
    assert item is not None and item.state is OutboxState.PENDING and item.attempts == 1
    await repo.outbox_mark_sent(db, oid, [101, 102])
    item = await repo.outbox_get(db, "l1:ALINIR:1199000")
    assert item is not None and item.state is OutboxState.SENT and item.message_ids == [101, 102]
    assert item.sent_at is not None
    assert await repo.outbox_pending(db) == []
    oid2, _ = await repo.outbox_add(db, dedupe_key="x", kind="digest", payload={})
    await repo.outbox_mark_failed(db, oid2, "400 bad", final=True)
    assert (await repo.outbox_get(db, "x")).state is OutboxState.FAILED  # type: ignore[union-attr]


async def test_processed_email(db: Database) -> None:
    assert await repo.last_processed_uid(db, 7) is None
    assert await repo.mark_email_processed(db, 7, 100, message_id="<a@x>", kind="arabam_alert")
    assert not await repo.mark_email_processed(db, 7, 100, message_id="<a@x>")
    assert await repo.mark_email_processed(db, 7, 105)
    assert await repo.is_email_processed(db, 7, 100)
    assert not await repo.is_email_processed(db, 8, 100)
    assert await repo.is_message_id_processed(db, "<a@x>")
    assert await repo.last_processed_uid(db, 7) == 105


async def test_settings_overrides_and_state(db: Database) -> None:
    await repo.set_settings_override(db, "notifications.loud_budget_preset", "az")
    await repo.set_settings_override(db, "sources.renew.enabled", False)
    await repo.set_settings_override(db, "notifications.loud_budget_preset", "cok")
    assert await repo.get_settings_overrides(db) == {
        "notifications.loud_budget_preset": "cok",
        "sources.renew.enabled": False,
    }
    assert await repo.delete_settings_override(db, "sources.renew.enabled")
    assert not await repo.delete_settings_override(db, "sources.renew.enabled")
    await repo.set_state(db, "lane_a_parked_until", {"until": "2026-12-01T10:00:00+03:00"})
    assert await repo.get_state(db, "lane_a_parked_until") == {"until": "2026-12-01T10:00:00+03:00"}
    assert await repo.get_state(db, "missing", default=5) == 5
    assert await repo.delete_state(db, "lane_a_parked_until")


async def test_research_cache_ttl(db: Database) -> None:
    await repo.research_cache_put(db, "corolla|1.8 hybrid|e_cvt|e210", {"ozet": "kronik sorun yok"})
    assert await repo.research_cache_get(db, "corolla|1.8 hybrid|e_cvt|e210") == {"ozet": "kronik sorun yok"}
    assert await repo.research_cache_get(db, "corolla|1.8 hybrid|e_cvt|e210", at=now() + timedelta(days=8)) is None
    await repo.research_cache_put(db, "old", {"x": 1}, created_at=now() - timedelta(days=10))
    assert await repo.research_cache_get(db, "old") is None
    assert await repo.research_cache_get(db, "old", ttl_days=30) == {"x": 1}
    assert await repo.research_cache_get(db, "missing") is None


async def test_attachments_outcomes_tracking_calls_health(db: Database) -> None:
    lid = await repo.upsert_listing(db, _listing())
    a1 = await repo.add_attachment(db, lid, kind="screenshot", path="analiz/1/a.png", sha256="abc")
    assert await repo.add_attachment(db, lid, kind="screenshot", path="analiz/1/a-copy.png", sha256="abc") == a1
    assert len(await repo.list_attachments(db, lid)) == 1

    await repo.add_user_outcome(db, lid, "gec", "pahalı")
    assert (await repo.list_user_outcomes(db, lid))[0]["note"] == "pahalı"

    await repo.set_tracked(db, lid, True, note="favori")
    assert await repo.is_tracked(db, lid) and await repo.list_tracked_ids(db) == [lid]
    await repo.set_tracked(db, lid, False)
    assert not await repo.is_tracked(db, lid)

    await repo.set_call_status(db, lid, CallStatus.ARANMADI)
    await repo.set_call_status(db, lid, CallStatus.MESAJ_ATILDI, note="WhatsApp")
    rows = await repo.list_call_list(db, statuses=[CallStatus.MESAJ_ATILDI])
    assert len(rows) == 1 and rows[0]["note"] == "WhatsApp"

    await repo.update_source_health(db, "renew", state="baseline", ok=True, baseline_done=True)
    await repo.update_source_health(db, "renew", state="degraded", error="HTTP 500")
    health = await repo.get_source_health(db, "renew")
    assert health is not None and health["state"] == "degraded"
    assert health["last_ok_at"] is not None and health["last_error"] == "HTTP 500"
    assert health["baseline_done"] == 1
    assert [h["source"] for h in await repo.list_source_health(db)] == ["renew"]


async def test_database_lifecycle(tmp_path) -> None:  # type: ignore[no-untyped-def]
    database = Database(tmp_path / "plain.db")
    with pytest.raises(RuntimeError):
        await database.fetchall("SELECT 1")
    db2 = await Database.connect(tmp_path / "x.db")
    assert db2.is_open and db2.migration is not None and db2.migration.applied
    await db2.close()
    await db2.close()  # idempotent
    assert not db2.is_open
    with pytest.raises(RuntimeError):
        await db2.execute("SELECT 1")
    async with await Database.connect(tmp_path / "x.db") as db3:
        assert db3.migration is not None and db3.migration.applied == []
        assert await db3.fetchval("SELECT COUNT(*) FROM listing") == 0
