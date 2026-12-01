"""INTEGRATION: scheduler jobs (digests, catch-up, TSB, sources, backup) without network."""

from __future__ import annotations

import os
from collections.abc import AsyncIterator, Sequence
from dataclasses import dataclass, field
from datetime import datetime, time, timedelta
from pathlib import Path
from typing import Any

import pytest
from apscheduler.schedulers.asyncio import AsyncIOScheduler

from kelepir.app import scheduler as sched
from kelepir.app.main import build_context, close_context
from kelepir.config.settings import Secrets
from kelepir.core.context import AppContext
from kelepir.core.enums import ListingSource
from kelepir.core.models import OutboxItem, ProcessResult, RawListing
from kelepir.core.timeutil import tr_tz
from kelepir.db import repo
from kelepir.notify import actions
from kelepir.sources import base as sources_base
from kelepir.valuation import tsb


@dataclass
class FakeBot:
    """Running Telegram bot stand-in (outbox Sender)."""

    running: bool = True
    items: list[OutboxItem] = field(default_factory=list)
    documents: list[Path] = field(default_factory=list)

    async def send(self, item: OutboxItem) -> Sequence[int]:
        self.items.append(item)
        return [len(self.items)]

    async def send_document(self, path: Path, *, filename: str | None = None, caption: str | None = None) -> int:
        self.documents.append(path)
        return 1


def _enable_telegram(ctx: AppContext, *, minimal: bool = False) -> FakeBot:
    """Telegram on; ``minimal=False`` (default here) = the scheduled messages of U13, ``True`` = the
    minimal mode of U14 (digests, bundles, backup files and non-critical alerts off)."""
    settings = ctx.config.settings
    actions.replace_config(
        ctx,
        secrets=Secrets.model_validate({"telegram": {"token": "123:ABC", "chat_id": 77}}),
        settings=settings.model_copy(update={"telegram": settings.telegram.model_copy(
            update={"enabled": True, "minimal": minimal})}),
    )
    bot = FakeBot()
    ctx.extras["telegram_bot"] = bot
    return bot


@pytest.fixture
async def ctx(tmp_env: dict[str, str]) -> AsyncIterator[AppContext]:
    context = await build_context()
    try:
        yield context
    finally:
        await close_context(context)


def _at(hour: int, minute: int = 0, day: int = 1) -> datetime:
    return datetime(2026, 12, day, hour, minute, tzinfo=tr_tz())


async def test_build_scheduler_registers_all_jobs(ctx: AppContext) -> None:
    scheduler = sched.build_scheduler(ctx)
    assert isinstance(scheduler, AsyncIOScheduler)
    ids = {job.id for job in scheduler.get_jobs()}
    assert {"digest_morning", "digest_evening", "bundle_hourly", "outbox_flush", "tsb_check", "backup_nightly",
            "claude_test_daily", "healthchecks", "imap_silence", "app_heartbeat", "source_renew", "source_toyota",
            "source_otokoc"} <= ids
    assert str(scheduler.timezone) == "Europe/Istanbul"
    assert scheduler._job_defaults["coalesce"] is True and scheduler._job_defaults["misfire_grace_time"] == 3600
    morning = next(j for j in scheduler.get_jobs() if j.id == "digest_morning")
    assert "hour='7'" in str(morning.trigger) and "minute='45'" in str(morning.trigger)


async def test_digests_need_telegram_and_are_sent_once_per_day(ctx: AppContext) -> None:
    assert await sched.evening_job(ctx, at=_at(21, 30)) is False  # Telegram off: nothing queued
    bot = _enable_telegram(ctx)
    assert await sched.evening_job(ctx, at=_at(21, 30)) is True
    assert await sched.evening_job(ctx, at=_at(21, 45)) is False  # once per day
    assert len(bot.items) == 1 and "Akşam raporu" in bot.items[0].payload["texts"][0]
    assert await sched.morning_job(ctx, at=_at(7, 45, day=2)) is True  # nothing to say -> no message
    assert len(bot.items) == 1


async def test_startup_catch_up_sends_the_missed_evening_report(ctx: AppContext) -> None:
    bot = _enable_telegram(ctx)
    done = await sched.startup_catch_up(ctx, at=_at(22, 10))
    assert "evening" in done and len(bot.items) == 1
    assert await sched.startup_catch_up(ctx, at=_at(22, 20)) == []  # already sent; no scheduler -> no backup job
    assert "morning" not in await sched.startup_catch_up(ctx, at=_at(13, 0, day=2))  # too late for the morning


async def test_startup_catch_up_schedules_a_backup_when_old(ctx: AppContext) -> None:
    scheduler = sched.build_scheduler(ctx)
    scheduler.start(paused=True)
    ctx.extras["scheduler"] = scheduler
    try:
        done = await sched.startup_catch_up(ctx, at=_at(10, 0))
        assert "backup_scheduled" in done and scheduler.get_job("backup_catch_up") is not None
    finally:
        scheduler.shutdown(wait=False)


async def test_backup_survives_sleep_and_the_morning_digest_may_run_late(ctx: AppContext) -> None:
    scheduler = sched.build_scheduler(ctx)
    jobs = {job.id: job for job in scheduler.get_jobs()}
    assert jobs["backup_nightly"].misfire_grace_time is None  # runs once after wake-up, however late
    morning = ctx.config.settings.notifications.morning_digest_time
    grace = jobs["digest_morning"].misfire_grace_time
    assert grace == sched.morning_grace_s(morning)
    if (morning.hour, morning.minute) == (7, 45):
        assert grace == 4 * 3600 + 15 * 60  # until 12:00
    assert "stale_jobs" in jobs


def test_backup_catch_up_rule_gives_one_backup_per_day() -> None:
    slot = time(3, 30)
    # app started every morning: yesterday's 08:40 catch-up does not cover today's 03:30 slot
    assert sched.backup_due(_at(8, 40, day=1), _at(8, 30, day=2), slot)
    assert not sched.backup_due(_at(3, 31, day=2), _at(10, 0, day=2), slot)  # tonight's backup ran
    assert not sched.backup_due(_at(8, 40, day=1), _at(1, 0, day=2), slot)  # 03:30 is still ahead
    assert sched.backup_due(None, _at(1, 0, day=2), slot)
    assert sched.last_backup_slot(_at(1, 0, day=2), slot) == _at(3, 30, day=1)


async def test_startup_catch_up_skips_the_backup_after_tonights_run(ctx: AppContext) -> None:
    scheduler = sched.build_scheduler(ctx)
    scheduler.start(paused=True)
    ctx.extras["scheduler"] = scheduler
    try:
        backups = ctx.config.paths.backups_dir
        backups.mkdir(parents=True, exist_ok=True)
        made = backups / "kelepir_nightly_20261202-033100.db.gz"
        made.write_bytes(b"x")
        stamp = _at(3, 31, day=2).timestamp()
        os.utime(made, (stamp, stamp))
        assert "backup_scheduled" not in await sched.startup_catch_up(ctx, at=_at(10, 0, day=2))
        assert "backup_scheduled" in await sched.startup_catch_up(ctx, at=_at(9, 0, day=3))
        job = scheduler.get_job("backup_catch_up")
        assert job is not None and job.misfire_grace_time is None
    finally:
        scheduler.shutdown(wait=False)


async def test_stale_jobs_job_never_raises(ctx: AppContext) -> None:
    assert await sched.stale_jobs_job(ctx) == 0


async def test_tsb_job_runs_weekly_and_alerts_when_stale(ctx: AppContext, monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[Path] = []

    async def fake_update(db: Any, *, settings: Any, dest_dir: Path, client: Any = None, at: Any = None) -> list[Any]:
        calls.append(dest_dir)
        return []

    monkeypatch.setattr(tsb, "update_from_tsb", fake_update)
    bot = _enable_telegram(ctx)
    await sched.tsb_job(ctx, at=_at(10))
    await sched.tsb_job(ctx, at=_at(16))  # inside the weekly interval: no second download
    assert calls == [ctx.config.paths.tsb_dir]
    await sched.tsb_job(ctx, at=_at(10) + timedelta(days=8))
    assert len(calls) == 2
    assert any("TSB" in item.payload["texts"][0] for item in bot.items)  # no list imported -> stale alert


async def test_source_job_feeds_the_pipeline_and_respects_pause(ctx: AppContext,
                                                                monkeypatch: pytest.MonkeyPatch) -> None:
    listing = RawListing(source=ListingSource.RENEW, source_listing_id="r1", visibility="full_inventory",
                         channel="corporate", extra={"baseline": True})
    runs: list[str] = []

    async def fake_run(source: Any, *, db: Any, client: Any, sink: Any = None) -> sources_base.SourceRunResult:
        runs.append(source.name.value)
        return sources_base.SourceRunResult(source=ListingSource.RENEW, discovered=1, fetched=1, listings=[listing],
                                            baseline=True)

    monkeypatch.setattr(sched, "run_source", fake_run)
    assert await sched.source_job(ctx, "renew") is None and runs == []  # U27: switched off in settings.yaml
    sources = ctx.config.settings.sources
    actions.replace_config(ctx, settings=ctx.config.settings.model_copy(update={"sources": sources.model_copy(
        update={"renew": sources.renew.model_copy(update={"enabled": True})})}))
    summary = await sched.source_job(ctx, "renew")
    assert runs == ["renew"] and summary is not None and summary["baseline"] is True
    assert await repo.find_listing(ctx.db, "renew", "r1") is not None
    await actions.set_paused(ctx.db, True)
    assert await sched.source_job(ctx, "renew") is None and runs == ["renew"]


async def test_backup_job_writes_and_sends_a_backup(ctx: AppContext) -> None:
    bot = _enable_telegram(ctx)
    name = await sched.backup_job(ctx)
    assert (ctx.config.paths.backups_dir / name).is_file() and name.endswith(".db.gz")
    assert bot.documents and bot.documents[0].name == name


async def test_claude_test_job_alerts_on_failure(ctx: AppContext, tmp_path: Path) -> None:
    from helpers_ai import fake_binary

    bot = _enable_telegram(ctx)
    ctx.pipeline.claude_binary = fake_binary("auth")  # type: ignore[union-attr]
    assert await sched.claude_test_job(ctx) is False
    assert any("Claude" in item.payload["texts"][0] for item in bot.items)
    ctx.pipeline.claude_binary = fake_binary("success")  # type: ignore[union-attr]
    assert await sched.claude_test_job(ctx) is True
    assert await sched.claude_test_job(ctx) is True  # once per day: no second call


async def test_concurrent_flushes_never_send_an_item_twice(ctx: AppContext) -> None:
    import asyncio

    from kelepir.notify.outbox import enqueue_text, flush

    class SlowBot(FakeBot):
        async def send(self, item: OutboxItem) -> Sequence[int]:
            await asyncio.sleep(0.05)
            return await super().send(item)

    bot = SlowBot()
    await enqueue_text(ctx.db, "deneme", key="t:1", chat_id="77", settings=ctx.config.settings)
    sent = await asyncio.gather(*(flush(ctx.db, bot, settings=ctx.config.settings) for _ in range(3)))
    assert sum(sent) == 1 and len(bot.items) == 1


async def test_minimal_mode_sends_no_digest_bundle_backup_or_routine_alert(
        ctx: AppContext, monkeypatch: pytest.MonkeyPatch) -> None:
    """U14: telegram.minimal (the default) keeps Telegram for opportunities and critical alerts."""
    assert ctx.config.settings.telegram.minimal  # config/settings.yaml default
    bot = _enable_telegram(ctx, minimal=True)
    assert await sched.morning_job(ctx, at=_at(7, 45)) is False
    assert await sched.evening_job(ctx, at=_at(21, 30)) is False
    assert await sched.bundle_job(ctx, at=_at(14, 0)) is False
    assert await sched.startup_catch_up(ctx, at=_at(22, 10)) == []  # no missed report either
    assert await repo.get_state(ctx.db, sched.STATE_EVENING) is None  # not marked: switching back works today
    name = await sched.backup_job(ctx)
    assert (ctx.config.paths.backups_dir / name).is_file() and bot.documents == []  # kept locally, not sent

    async def fake_update(db: Any, *, settings: Any, dest_dir: Path, client: Any = None, at: Any = None) -> list[Any]:
        return []

    monkeypatch.setattr(tsb, "update_from_tsb", fake_update)
    await sched.tsb_job(ctx, at=_at(10))  # stale TSB list: logged, not sent
    await sched.imap_silence_job(ctx)
    assert bot.items == [] and await ctx.db.fetchval("SELECT COUNT(*) FROM outbox") == 0


async def test_minimal_mode_keeps_the_claude_login_alert(ctx: AppContext) -> None:
    from helpers_ai import fake_binary

    bot = _enable_telegram(ctx, minimal=True)
    ctx.pipeline.claude_binary = fake_binary("usage_limit")  # type: ignore[union-attr]
    assert await sched.claude_test_job(ctx) is False
    assert bot.items == []  # a usage limit is no critical alert
    ctx.pipeline.claude_binary = fake_binary("auth")  # type: ignore[union-attr]
    assert await sched.claude_test_job(ctx) is False
    assert len(bot.items) == 1 and "Claude" in bot.items[0].payload["texts"][0]
    assert bot.items[0].dedupe_key.startswith("alert:claude_auth:")
    assert await sched.claude_test_job(ctx) is False and len(bot.items) == 1  # once a day per incident kind


async def test_jobs_never_raise(ctx: AppContext, monkeypatch: pytest.MonkeyPatch) -> None:
    async def boom(*args: Any, **kwargs: Any) -> ProcessResult:
        raise RuntimeError("kaboom")

    monkeypatch.setattr(sched, "run_source", boom)
    job = sched._wrap("source_renew", sched.source_job, ctx, "renew")
    assert await job() is None
