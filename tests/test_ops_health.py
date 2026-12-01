"""Health: component items, critical/ok logic, one-line summary, snapshot details and the
healthchecks.io ping (only when healthy; disabled without a URL)."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import timedelta

import httpx
import pytest
from helpers_ui import make_ctx, seed_listing, telegram_secrets

from kelepir.config.settings import ResolvedPaths, Secrets, Settings
from kelepir.core.enums import JobKind, JobLane, JobState
from kelepir.core.timeutil import now, to_db
from kelepir.db import repo
from kelepir.db.connection import Database
from kelepir.net.http import make_async_client
from kelepir.ops.health import (
    CORPORATE_SOURCES,
    HealthItem,
    HealthReport,
    claude_login_hint,
    collect_health,
    corporate_source_names,
    get_registry,
    healthchecks_tick,
    ping_healthchecks,
)


@dataclass
class _Scheduler:
    running: bool = True


@dataclass
class _Bot:
    running: bool = True
    conflict: bool = False
    last_error: str | None = None


def _enabled(settings: Settings) -> Settings:
    return settings.model_copy(update={"telegram": settings.telegram.model_copy(update={"enabled": True})})


def _item(report: HealthReport, name: str) -> HealthItem:
    return next(i for i in report.items if i.name == name)


def test_one_line() -> None:
    ok = HealthReport(ok=True, items=[HealthItem(name="DB", status="ok"), HealthItem(name="X", status="off")])
    assert ok.one_line() == "Her şey çalışıyor ✅"
    bad = HealthReport(ok=False, items=[
        HealthItem(name="Kaynak renew", status="warn", detail="zaman aşımı"),
        HealthItem(name="Telegram", status="error", detail="409 Conflict", action="diğer programı kapatın",
                   critical=True),
    ])
    assert bad.one_line() == "⚠️ Telegram: 409 Conflict → diğer programı kapatın (+1 uyarı, /durum)"


async def test_collect_health_minimal_process(db: Database, settings: Settings, paths: ResolvedPaths) -> None:
    report = await collect_health(make_ctx(db, settings, paths))
    assert report.ok
    assert _item(report, "Veritabanı").status == "ok"
    assert _item(report, "Zamanlayıcı").status == "off"
    assert _item(report, "Telegram").status == "off"
    assert _item(report, "TSB").status == "warn"  # no TSB list imported yet
    assert report.snapshot is not None and report.snapshot.claude.auto_cap == settings.claude.caps.auto_daily_cap
    assert await repo.get_state(db, "health.db_probe") is not None


async def test_critical_components_decide_ok(db: Database, settings: Settings, paths: ResolvedPaths) -> None:
    ctx = make_ctx(db, _enabled(settings), paths, secrets=telegram_secrets())
    ctx.extras["scheduler"] = _Scheduler(running=True)
    ctx.extras["telegram_bot"] = _Bot(running=True)
    report = await collect_health(ctx)
    assert report.ok and _item(report, "Telegram").status == "ok" and _item(report, "Zamanlayıcı").critical
    ctx.extras["telegram_bot"] = _Bot(running=True, conflict=True)
    report = await collect_health(ctx)
    assert not report.ok and "409" in report.one_line()
    ctx.extras["telegram_bot"] = _Bot(running=True)
    ctx.extras["scheduler"] = _Scheduler(running=False)
    assert not (await collect_health(ctx)).ok


async def test_registry_items_and_warnings_do_not_block(db: Database, settings: Settings,
                                                        paths: ResolvedPaths) -> None:
    ctx = make_ctx(db, settings, paths)
    get_registry(ctx).set("IMAP", "warn", "bağlantı koptu", action="uygulama yeniden bağlanacak")
    assert get_registry(ctx) is get_registry(ctx)
    report = await collect_health(ctx)
    assert report.ok and _item(report, "IMAP").detail == "bağlantı koptu"
    get_registry(ctx).set("Klasör", "error", "okunamıyor", critical=True)
    assert not (await collect_health(ctx)).ok
    get_registry(ctx).clear("Klasör")
    assert (await collect_health(ctx)).ok


async def test_snapshot_counts_jobs_claude_and_sources(db: Database, settings: Settings,
                                                       paths: ResolvedPaths) -> None:
    settings.sources.renew.enabled = True  # U27: off in settings.yaml; a switched-on crawler gets its Durum row
    ctx = make_ctx(db, settings, paths)
    job_id, _ = await repo.enqueue_job(db, kind=JobKind.ANALYZE, lane=JobLane.A, idem_key="a1")
    await repo.enqueue_job(db, kind=JobKind.EXTRACT, lane=JobLane.U, idem_key="u1")
    await repo.claim_job(db, JobLane.A)
    await repo.finish_job(db, job_id, state=JobState.FAILED, error="schema hatası")
    await repo.add_claude_run(db, kind=JobKind.ANALYZE, started_at=now(), lane=JobLane.A,
                              usage={"input_tokens": 1200, "output_tokens": 300}, cost_usd=0.25,
                              credential_expires_at=now() + timedelta(days=1))
    await repo.update_source_health(db, "renew", state="ok", ok=True)
    await repo.update_source_health(db, "renew", state="error", error="HTTP 503")
    report = await collect_health(ctx)
    snap = report.snapshot
    assert snap is not None
    assert snap.queue == {"A": {"failed": 1}, "U": {"pending": 1}}
    assert snap.failed_jobs_24h == 1 and snap.claude.runs_today == 1 and snap.claude.tokens_today == 1500
    assert snap.claude.auto_jobs_today == 1 and snap.claude.cost_today_usd == 0.25
    renew = next(s for s in snap.sources if s.name == "renew")
    assert renew.last_error == "HTTP 503"
    assert {e.where for e in snap.last_errors} >= {"iş: analyze", "kaynak: renew"}
    assert _item(report, "Kuyruk").status == "warn"
    assert _item(report, "Claude").status == "warn"  # credential expires within 3 days
    assert _item(report, "Kaynak renew").status == "warn"
    assert report.ok  # warnings never block the dead-man's switch


async def test_expired_claude_credential_is_an_error_but_not_critical(db: Database, settings: Settings,
                                                                     paths: ResolvedPaths,
                                                                     monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("CLAUDE_CODE_OAUTH_TOKEN", raising=False)  # PC mode (server mode has the token env)
    monkeypatch.delenv("CLAUDE_CODE_OAUTH_TOKEN_FILE", raising=False)
    await repo.add_claude_run(db, kind=JobKind.TEST, started_at=now(), credential_expires_at=now() - timedelta(hours=1))
    report = await collect_health(make_ctx(db, settings, paths))
    claude = _item(report, "Claude")
    assert claude.status == "error" and not claude.critical and report.ok
    assert "yeniden giriş" in (claude.action or "")


def test_claude_login_hint_fits_pc_and_server() -> None:
    local = claude_login_hint({})
    assert "VS Code" in local and "yeniden giriş" in local and "setup-token" in local
    server = claude_login_hint({"CLAUDE_CODE_OAUTH_TOKEN_FILE": "/run/secrets/claude_oauth_token"})
    assert "claude setup-token" in server and "set-token.sh" in server and "VS Code" not in server
    assert claude_login_hint({"CLAUDE_CODE_OAUTH_TOKEN": "sk-ant-oat-x"}) == server


async def test_auth_error_action_uses_the_hint(db: Database, settings: Settings, paths: ResolvedPaths,
                                               monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("CLAUDE_CODE_OAUTH_TOKEN_FILE", "/run/secrets/claude_oauth_token")
    await repo.add_claude_run(db, kind=JobKind.TEST, started_at=now(), error_class="auth")
    claude = _item(await collect_health(make_ctx(db, settings, paths)), "Claude")
    assert claude.status == "error" and "set-token.sh" in (claude.action or "")


def test_corporate_source_names_follow_the_settings(settings: Settings) -> None:
    every = ["renew", "toyota", "otokoc", "ford2el", "otoshops", "intercity", "nissan_nic"]
    names = corporate_source_names(settings)
    assert names == every  # all seven crawlers, in the settings order
    assert not {"imap", "watch_folder", "tsb"} & set(names)
    assert not {"plan2", "suvmarket", "ayvens"} & set(names)  # sections without a crawler: no Durum row
    assert corporate_source_names(settings, extra=["yeni", "imap", "renew"])[-1] == "yeni"
    assert corporate_source_names(object()) == every
    assert list(CORPORATE_SOURCES) == every


async def test_snapshot_lists_last_received_per_input(db: Database, settings: Settings, paths: ResolvedPaths) -> None:
    await repo.mark_email_processed(db, 7, 1, message_id="<s1>", received_at=now(), kind="sahibinden_alert")
    await repo.mark_email_processed(db, 7, 2, message_id="<a1>", received_at=now(), kind="error:arabam_alert")
    await repo.mark_email_processed(db, 7, 3, message_id="<p1>", received_at=now(), kind="push")
    await repo.mark_email_processed(db, 7, 4, message_id="<d1>", received_at=now(), kind="duplicate")
    await repo.set_state(db, "imap.last_check_at", to_db(now()))
    (paths.processed_dir / "2026-11-29_corolla_12").mkdir(parents=True)
    await seed_listing(db)  # a sahibinden listing: no corporate source activity
    report = await collect_health(make_ctx(db, settings, paths))
    assert report.snapshot is not None
    inputs = {i.name: i for i in report.snapshot.inputs}
    assert inputs["sahibinden uyarı e-postası"].last_at is not None
    assert inputs["sahibinden uyarı e-postası"].detail == "son 7 günde 1 e-posta"
    assert inputs["arabam uyarı e-postası"].last_at is not None  # received, even if handling failed
    assert inputs["Push e-postası (MacroDroid)"].last_at is not None
    assert inputs["Favori bildirimi e-postası"].last_at is None
    assert inputs["E-posta kutusu (IMAP) kontrolü"].last_at is not None
    assert not inputs["sahibinden uyarı e-postası"].enabled  # sources.imap.enabled is false by default
    folder = next(i for name, i in inputs.items() if name.startswith("İzlenen klasör"))
    assert folder.last_at is not None and folder.enabled
    renew = inputs["Kaynak renew"]
    assert renew.last_at is None and "0 yeni ilan" in renew.detail and "son başarılı tarama —" in renew.detail


async def test_missing_claude_program_is_reported(db: Database, settings: Settings, paths: ResolvedPaths,
                                                  monkeypatch: pytest.MonkeyPatch) -> None:
    from kelepir.ai import claude_cli

    monkeypatch.setattr(claude_cli, "discover_binary", lambda s, **kw: None)
    report = await collect_health(make_ctx(db, settings, paths))
    item = _item(report, "Claude programı")
    assert item.status == "error" and "bulunamadı" in item.detail and "claude.binary" in (item.action or "")
    assert report.ok  # informative: never blocks the dead-man's switch
    assert report.snapshot is not None and report.snapshot.claude.binary_found is False

    monkeypatch.setattr(claude_cli, "discover_binary", lambda s, **kw: paths.repo_root / "claude.exe")
    report = await collect_health(make_ctx(db, settings, paths))
    assert not [i for i in report.items if i.name == "Claude programı"]
    assert report.snapshot is not None and report.snapshot.claude.binary_name == "claude.exe"

    class _Pipeline:
        claude_binary = ["python", "fake_claude.py"]  # tests / fake claude: counts as found

    monkeypatch.setattr(claude_cli, "discover_binary", lambda s, **kw: None)
    ctx = make_ctx(db, settings, paths, pipeline=_Pipeline())
    assert (await collect_health(ctx)).snapshot.claude.binary_found is True  # type: ignore[union-attr]


async def test_last_claude_run_details_and_login_expiry(db: Database, settings: Settings, paths: ResolvedPaths,
                                                        monkeypatch: pytest.MonkeyPatch) -> None:
    from kelepir.ai import claude_cli

    monkeypatch.setattr(claude_cli, "discover_binary", lambda s, **kw: paths.repo_root / "claude.exe")
    await repo.set_state(db, claude_cli.STATE_LAST_RUN, {
        "at": to_db(now()), "kind": "analyze", "ok": False, "error_class": "usage_limit",
        "message": "Claude kullanım sınırına ulaşıldı.", "duration_ms": 1200, "denials": 2,
        "cli_version": "2.1.332", "cli_tested": False})
    await repo.add_claude_run(db, kind=JobKind.TEST, started_at=now(), credential_expires_at=now() + timedelta(days=2))
    report = await collect_health(make_ctx(db, settings, paths))
    claude = report.snapshot.claude  # type: ignore[union-attr]
    assert claude.cli_version == "2.1.332" and claude.cli_tested is False and claude.last_run_ok is False
    assert claude.last_message == "Claude kullanım sınırına ulaşıldı." and claude.last_denials == 2
    expiring = _item(report, "Claude")
    assert expiring.status == "warn" and "bitiyor" in expiring.detail  # login expiry shown with its date


async def test_blocked_source_is_shown_as_bot_block(db: Database, settings: Settings, paths: ResolvedPaths) -> None:
    from kelepir.sources.blocking import BLOCKED_STATE, backoff_key

    settings.sources.otoshops.enabled = True  # U27: off in settings.yaml
    until = now() + timedelta(hours=20)
    await repo.update_source_health(db, "otoshops", state=BLOCKED_STATE, error="otoshops: site bot engeli gösterdi")
    await repo.set_state(db, backoff_key("otoshops"), to_db(until))
    report = await collect_health(make_ctx(db, settings, paths))
    source = next(s for s in report.snapshot.sources if s.name == "otoshops")  # type: ignore[union-attr]
    assert source.blocked_until is not None
    assert source.state_tr.startswith("bot engeli — 24 saat istek yok (") and f"{until:%d.%m %H:%M}" in source.state_tr
    item = _item(report, "Kaynak otoshops")
    assert item.status == "warn" and item.detail == source.state_tr and "aşılmaya çalışılmaz" in (item.action or "")
    renew = next(s for s in report.snapshot.sources if s.name == "renew")  # type: ignore[union-attr]
    assert renew.state_tr == "henüz taranmadı"


async def test_inputs_include_what_the_user_sends(db: Database, settings: Settings, paths: ResolvedPaths) -> None:
    from kelepir.core.enums import PriceStatus
    from kelepir.core.models import PriceInfo

    lid = await seed_listing(db)
    await repo.add_observation(db, lid, price=PriceInfo(raw="1 TL", status=PriceStatus.NAKIT, amount=1_000_000,
                                                         cash=1_000_000), km=1, channel="telegram")
    report = await collect_health(make_ctx(db, settings, paths, secrets=telegram_secrets()))
    inputs = {i.name: i for i in report.snapshot.inputs}  # type: ignore[union-attr]
    telegram = inputs["Telegram (gönderdiğin ilanlar)"]
    assert telegram.last_at is not None and telegram.detail == "son 7 günde 1 ilan" and not telegram.enabled
    panel = inputs["Panel → Yeni analiz"]  # seed_listing observes through the panel channel
    assert panel.last_at is not None and panel.enabled
    assert inputs["Chrome eklentisi / izlenen klasör (ilan)"].detail == "henüz ilan gelmedi"
    for name in ("Kaynak ford2el", "Kaynak otoshops", "Kaynak intercity", "Kaynak nissan_nic"):
        assert name in inputs, name


def _client(handler: object) -> httpx.AsyncClient:
    return make_async_client(None, transport_inner=httpx.MockTransport(handler), min_interval_s=0)  # type: ignore[arg-type]


async def test_ping_healthchecks() -> None:
    calls: list[str] = []

    def ok(request: httpx.Request) -> httpx.Response:
        calls.append(str(request.url))
        return httpx.Response(200, text="OK")

    async with _client(ok) as client:
        assert await ping_healthchecks(client, "https://hc-ping.com/uuid-1") is True
    assert calls == ["https://hc-ping.com/uuid-1"]
    async with _client(lambda r: httpx.Response(500)) as client:
        assert await ping_healthchecks(client, "https://hc-ping.com/uuid-1") is False

    def boom(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("no route")

    async with _client(boom) as client:
        assert await ping_healthchecks(client, "https://hc-ping.com/uuid-1") is False


async def test_healthchecks_tick_pings_only_when_healthy(db: Database, settings: Settings,
                                                         paths: ResolvedPaths) -> None:
    calls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(str(request.url))
        return httpx.Response(200)

    async with _client(handler) as client:
        disabled = make_ctx(db, settings, paths, http=client)
        assert await healthchecks_tick(disabled) is None
        secrets = Secrets.model_validate({"healthchecks": {"ping_url": "https://hc-ping.com/secret-uuid"}})
        ctx = make_ctx(db, settings, paths, http=client, secrets=secrets)
        ctx.extras["scheduler"] = _Scheduler(running=True)
        assert await healthchecks_tick(ctx) is True
        ctx.extras["scheduler"] = _Scheduler(running=False)
        assert await healthchecks_tick(ctx) is False
    assert calls == ["https://hc-ping.com/secret-uuid"]
