"""Shared user actions: outcomes, Geç reasons, runtime overrides, silent/pause switches,
and the read-only queries behind the lists."""

from __future__ import annotations

from datetime import timedelta

import pytest
from helpers_ui import make_ctx, seed_listing

from kelepir.config.settings import ResolvedPaths, Settings
from kelepir.core.enums import CallStatus, Category, FilterStep, OutcomeKind
from kelepir.core.timeutil import now
from kelepir.db import repo
from kelepir.db.connection import Database
from kelepir.notify import actions, queries


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("1.100.000", 1_100_000),
        ("1100000 TL", 1_100_000),
        ("1,1 milyon", 1_100_000),
        ("1.15 milyon", 1_150_000),
        ("1100 bin", 1_100_000),
        ("1.100 bin", 1_100_000),
        ("950k", 950_000),
        ("satıcı 1.080.000'e iner", 1_080_000),
        ("yok", None),
        ("", None),
    ],
)
def test_parse_amount(text: str, expected: int | None) -> None:
    assert actions.parse_amount(text) == expected


async def test_outcomes_move_call_status(db: Database) -> None:
    lid = await seed_listing(db, category=Category.ARA)
    await actions.record_outcome(db, lid, OutcomeKind.CEVAP_YOK)
    rows = await repo.list_call_list(db)
    assert rows[0]["status"] == CallStatus.CEVAP_BEKLENIYOR.value
    label = await actions.skip_listing(db, lid, "pahali", "  1.3M istiyor ")
    assert label == "pahalı"
    rows = await repo.list_call_list(db)
    assert rows[0]["status"] == CallStatus.ELENDI.value and rows[0]["note"] == "geç: pahalı: 1.3M istiyor"
    outcomes = await repo.list_user_outcomes(db, lid)
    assert [o["outcome"] for o in outcomes] == ["cevap_yok", "gec"]
    assert await actions.skip_listing(db, lid, "bilinmeyen") == "diğer"


async def test_toggle_tracked(db: Database) -> None:
    lid = await seed_listing(db)
    assert await actions.toggle_tracked(db, lid) is True
    assert await repo.is_tracked(db, lid)
    assert await actions.toggle_tracked(db, lid) is False


async def test_setting_overrides_apply_live_and_reset(db: Database, settings: Settings, paths: ResolvedPaths) -> None:
    ctx = make_ctx(db, settings, paths)
    assert await actions.set_loud_preset(ctx, "az") == []
    assert ctx.config.settings.notifications.loud_budget == 4
    assert await repo.get_settings_overrides(db) == {"notifications.loud_budget_preset": "az"}
    assert await actions.set_loud_preset(ctx, "hepsi") == ["hepsi: bilinmeyen ön ayar"]
    assert await actions.set_source_enabled(ctx, "renew", False) == []
    assert ctx.config.settings.sources.renew.enabled is False
    assert await actions.set_source_enabled(ctx, "sahibinden", True) == ["sahibinden: bilinmeyen kaynak"]
    errors = await actions.apply_setting(ctx, "notifications.alinmaz_group_per_hour", "çok")
    assert errors and "geçersiz" in errors[0]
    assert await actions.reset_setting(ctx, "notifications.loud_budget_preset") == []
    assert ctx.config.settings.notifications.loud_budget_preset == "normal"
    assert ctx.config.settings.sources.renew.enabled is False  # the other override survives


async def test_silent_and_paused_switches(db: Database) -> None:
    assert await actions.silent_until(db) is None
    until = now() + timedelta(hours=2)
    await actions.set_silent(db, until)
    assert await actions.silent_until(db) == until.replace(microsecond=until.microsecond)
    assert await actions.silent_until(db, at=until + timedelta(minutes=1)) is None
    await actions.set_silent(db, None)
    assert await actions.silent_until(db) is None
    assert await actions.is_paused(db) is False
    await actions.set_paused(db, True)
    assert await actions.is_paused(db) is True
    await actions.set_paused(db, False)
    assert await actions.is_paused(db) is False


async def test_queries_latest_rows_and_counts(db: Database) -> None:
    a = await seed_listing(db, category=Category.ALINIR)
    b = await seed_listing(db, category=Category.ARA)
    c = await seed_listing(db, category=None, filter_step=FilterStep.F2)
    await repo.set_tracked(db, b, True)
    shown = await queries.latest_rows(db, shown_only=True)
    assert [r.listing_id for r in shown] == [b, a]
    assert shown[0].tracked and shown[0].evaluation is not None
    assert [r.listing_id for r in await queries.latest_rows(db, filtered_only=True)] == [c]
    assert await queries.category_counts(db) == {Category.ALINIR: 1, Category.ARA: 1}
    assert await queries.filter_counts(db, since=now() - timedelta(hours=1)) == {FilterStep.F2: 1}
    calls = await queries.call_list_rows(db)
    assert [r.listing_id for r in calls] == [a, b]  # ALINIR before ARA
    await repo.set_call_status(db, a, CallStatus.ELENDI)
    assert [r.listing_id for r in await queries.call_list_rows(db)] == [b]
    assert [r.listing_id for r in await queries.call_list_rows(db, include_eliminated=True)] == [a, b]


async def test_queries_message_lookup(db: Database) -> None:
    lid = await seed_listing(db)
    item_id, _ = await repo.outbox_add(db, dedupe_key="k1", kind="verdict", payload={}, chat_id="42", listing_id=lid)
    await repo.outbox_mark_sent(db, item_id, [101, 102])
    assert await queries.listing_for_message(db, 102, chat_id="42") == lid
    assert await queries.listing_for_message(db, 10, chat_id="42") is None
    assert await queries.listing_for_message(db, 102, chat_id="99") is None
    assert await queries.last_message_id(db, lid) == 101


async def test_market_summary(db: Database) -> None:
    await seed_listing(db, model="Corolla", price=1_000_000)
    await seed_listing(db, model="Corolla", price=1_200_000)
    await seed_listing(db, model="Clio", price=900_000)
    rows = await queries.market_summary(db)
    assert rows[0].label == "Toyota Corolla" and rows[0].n == 2 and rows[0].median_price == 1_100_000
    assert rows[1].low == 900_000


def test_source_switches_follow_the_settings_model(settings: Settings) -> None:
    from pydantic import BaseModel

    names = actions.source_switch_names(settings)
    assert names == ["renew", "toyota", "otokoc", "ford2el", "otoshops", "intercity", "nissan_nic",
                     "imap", "watch_folder", "tsb"]
    assert not {"plan2", "suvmarket", "ayvens"} & set(names)  # no crawler yet: a switch would do nothing

    class _Section(BaseModel):
        enabled: bool = True

    class _Sources(BaseModel):
        renew: _Section = _Section()
        imap: _Section = _Section()
        nissan_nic: _Section = _Section(enabled=False)  # a registered crawler: gets a switch
        yeni_kaynak: _Section = _Section(enabled=False)  # a section without a crawler: no switch
        notlar: str = "switch değil"

    class _Settings(BaseModel):
        sources: _Sources = _Sources()

    assert actions.source_switch_names(_Settings()) == ["renew", "nissan_nic", "imap"]
    assert actions.source_switch_names(object()) == list(actions.SOURCE_SWITCHES)
    assert {"ford2el", "otoshops", "intercity", "nissan_nic"} <= set(actions.SOURCE_SWITCHES)


async def test_every_settings_source_can_be_switched(db: Database, settings: Settings, paths: ResolvedPaths) -> None:
    ctx = make_ctx(db, settings, paths)
    for name in actions.source_switch_names(settings):
        assert await actions.set_source_enabled(ctx, name, False) == [], name
        assert getattr(ctx.config.settings.sources, name).enabled is False
    assert await actions.set_source_enabled(ctx, "sahibinden", True) == ["sahibinden: bilinmeyen kaynak"]
