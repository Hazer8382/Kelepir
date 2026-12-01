"""INTEGRATION: app composition (context, start/stop of all components, CLI wiring)."""

from __future__ import annotations

import asyncio
import logging
import socket
from pathlib import Path
from typing import Any

import pytest
from helpers_ai import fake_binary, sample_analyze_output, write_json
from helpers_valuation import write_inline_xlsx

from kelepir import cli
from kelepir.app import main as app_main
from kelepir.app import runtime
from kelepir.app.pipeline import Pipeline
from kelepir.app.runtime import (
    STATE_APP_HEARTBEAT,
    InstanceLock,
    app_running_elsewhere,
    data_dir_in_use,
    leased,
    reset_stale_jobs,
    write_heartbeat,
)
from kelepir.core.context import AppContext
from kelepir.core.enums import JobKind, JobLane, JobState, Stage
from kelepir.core.errors import KelepirError
from kelepir.db import repo
from kelepir.net.http import make_async_client
from kelepir.ops.health import get_registry
from kelepir.valuation import tsb

COROLLA = (
    "SAHİBİNDEN 2020 COROLLA 1.8 HYBRID DREAM\n1.120.000 TL\nKonya / Selçuklu\nMarka\tToyota\nSeri\tCorolla\n"
    "Model\t1.8 Hybrid Dream\nYıl\t2020\nYakıt Tipi\tHibrit\nVites\tOtomatik\nKM\t98.000\n"
    "Ağır Hasar Kayıtlı\tHayır\nKimden\tSahibinden\nAçıklama\nKaput orijinal, tavan orijinal. LPG yoktur.\n"
)


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


async def test_build_context_creates_folders_secrets_and_pipeline(tmp_env: dict[str, str]) -> None:
    ctx = await app_main.build_context()
    try:
        paths = ctx.config.paths
        assert isinstance(ctx.pipeline, Pipeline)
        assert paths.db_path.is_file() and paths.secrets_path.is_file()
        assert paths.watch_dir.is_dir() and str(paths.watch_dir).startswith(tmp_env["USERPROFILE"])
        assert paths.tsb_dir == paths.data_dir / "tsb"
        assert ctx.config.models.families and ctx.config.rules.parts
    finally:
        await app_main.close_context(ctx)


async def test_run_starts_every_component_and_shuts_down_cleanly(tmp_env: dict[str, str]) -> None:
    stop = asyncio.Event()
    port = _free_port()
    seen: dict[str, Any] = {}
    original_start = app_main.Application.start

    async def spy_start(self: app_main.Application, **kwargs: Any) -> None:
        await original_start(self, **kwargs)
        seen["app"] = self
        seen["extras"] = dict(self.ctx.extras)

    app_main.Application.start = spy_start  # type: ignore[method-assign]
    try:
        task = asyncio.create_task(app_main.run(open_browser=False, port=port, stop=stop, install_signals=False))
        async with make_async_client(None, min_interval_s=0) as client:
            for _ in range(100):
                await asyncio.sleep(0.1)
                try:
                    response = await client.get(f"http://127.0.0.1:{port}/saglik")
                except Exception:  # noqa: BLE001 - server not up yet
                    continue
                seen["health"] = response.json()
                pages = {path: (await client.get(f"http://127.0.0.1:{port}{path}")).status_code
                         for path in ("/", "/analiz", "/aranacaklar", "/takip", "/elenenler", "/durum", "/ayarlar")}
                seen["pages"] = pages
                break
        stop.set()
        await asyncio.wait_for(task, timeout=30)
    finally:
        app_main.Application.start = original_start  # type: ignore[method-assign]
    assert seen.get("pages") == {p: 200 for p in ("/", "/analiz", "/aranacaklar", "/takip", "/elenenler", "/durum",
                                                  "/ayarlar")}
    names = {item["name"] for item in seen["health"]["items"]}
    assert {"Veritabanı", "Zamanlayıcı", "Telegram", "Klasör izleme"} <= names
    extras = seen["extras"]
    assert {"scheduler", "telegram_bot", "job_runner", "watchdog", "folder_watcher"} <= set(extras)
    app: app_main.Application = seen["app"]
    assert all(t.done() for t in app.tasks.values())
    assert not app.watchdog.running and not app.runner.running  # type: ignore[union-attr]
    assert not any(isinstance(h, logging.handlers.RotatingFileHandler) for h in logging.getLogger().handlers)
    assert app.ctx.extras.get("scheduler") is None
    assert (Path(tmp_env["KELEPIR_DATA_DIR"]) / "logs" / "kelepir.log").is_file()
    after = await app_main.build_context()
    try:
        assert await app_running_elsewhere(after) is False  # heartbeat removed on shutdown
    finally:
        await app_main.close_context(after)


async def _running_job_and_heartbeat() -> tuple[int, str]:
    """Simulate instance A: it has claimed job #1 and wrote a fresh heartbeat."""
    ctx = await app_main.build_context()
    try:
        job_id, _ = await repo.enqueue_job(ctx.db, kind=JobKind.ANALYZE, lane=JobLane.U, idem_key="analyze:-:demo")
        claimed = await repo.claim_job(ctx.db, JobLane.U)
        assert claimed is not None and claimed.state is JobState.RUNNING
        await write_heartbeat(ctx)
        beat = await repo.get_state(ctx.db, STATE_APP_HEARTBEAT)
        return job_id, beat
    finally:
        await app_main.close_context(ctx)


async def _job_and_heartbeat(job_id: int) -> tuple[JobState, Any]:
    ctx = await app_main.build_context()
    try:
        job = await repo.get_job(ctx.db, job_id)
        assert job is not None
        return job.state, await repo.get_state(ctx.db, STATE_APP_HEARTBEAT)
    finally:
        await app_main.close_context(ctx)


async def test_run_reports_a_busy_port_before_any_component_starts(tmp_env: dict[str, str]) -> None:
    job_id, beat = await _running_job_and_heartbeat()
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as busy:
        busy.bind(("127.0.0.1", 0))
        busy.listen(1)
        port = int(busy.getsockname()[1])
        with pytest.raises(KelepirError, match="başlatılamadı"):
            await asyncio.wait_for(app_main.run(open_browser=False, port=port, install_signals=False), timeout=30)
    state, heartbeat = await _job_and_heartbeat(job_id)
    assert state is JobState.RUNNING  # the job runner never started, so nothing was reset
    assert heartbeat == beat  # and a heartbeat it did not write is left alone


async def test_second_instance_stops_before_touching_jobs_or_the_heartbeat(tmp_env: dict[str, str]) -> None:
    job_id, beat = await _running_job_and_heartbeat()
    instance_a = InstanceLock.for_data_dir(Path(tmp_env["KELEPIR_DATA_DIR"]))
    assert instance_a.acquire()
    try:
        assert data_dir_in_use(Path(tmp_env["KELEPIR_DATA_DIR"]))
        with pytest.raises(KelepirError, match="zaten çalışıyor"):
            await asyncio.wait_for(app_main.run(open_browser=False, port=_free_port(), install_signals=False),
                                   timeout=30)
        state, heartbeat = await _job_and_heartbeat(job_id)
        assert state is JobState.RUNNING and heartbeat == beat  # A's job and heartbeat are untouched
    finally:
        instance_a.release()
    assert not data_dir_in_use(Path(tmp_env["KELEPIR_DATA_DIR"]))


def test_instance_lock_is_exclusive_until_released(tmp_path: Path) -> None:
    first, second = InstanceLock.for_data_dir(tmp_path), InstanceLock.for_data_dir(tmp_path)
    assert first.acquire() and first.held and first.acquire()  # re-acquiring the own lock is a no-op
    assert not second.acquire() and not second.held
    first.release()
    with second:
        assert second.acquire()
        assert data_dir_in_use(tmp_path)
    assert not data_dir_in_use(tmp_path) and (tmp_path / "kelepir.lock").is_file()


async def test_watch_folder_failure_is_shown_and_the_watcher_restarts(tmp_env: dict[str, str],
                                                                      monkeypatch: pytest.MonkeyPatch) -> None:
    ctx = await app_main.build_context()
    try:
        app = app_main.Application(ctx)
        app.watch_restart_delays_s = (0.01,)
        registry = get_registry(ctx)
        statuses: list[tuple[str, str]] = []
        original_set = registry.set

        def record(name: str, status: Any, detail: str = "", **kwargs: Any) -> None:
            if name == "Klasör izleme":
                statuses.append((status, detail))
            original_set(name, status, detail, **kwargs)

        monkeypatch.setattr(registry, "set", record)

        class FlakyWatcher:
            calls = 0

            async def run(self, stop: asyncio.Event) -> None:
                self.calls += 1
                if self.calls == 1:
                    raise PermissionError(32, "The process cannot access the file")
                stop.set()

        watcher = FlakyWatcher()
        await asyncio.wait_for(app._supervise_watcher(watcher, Path("gelen")), timeout=10)  # type: ignore[arg-type]
        assert watcher.calls == 2
        assert [s for s, _ in statuses] == ["ok", "error", "ok"]
        assert "durdu" in statuses[1][1] and "erişilemedi" in statuses[1][1]
    finally:
        await app_main.close_context(ctx)


async def test_job_lease_refreshes_updated_at_while_the_handler_runs(tmp_env: dict[str, str]) -> None:
    ctx = await app_main.build_context()
    try:
        job_id, _ = await repo.enqueue_job(ctx.db, kind=JobKind.ANALYZE, lane=JobLane.U, idem_key="analyze:-:lease")
        job = await repo.claim_job(ctx.db, JobLane.U)
        assert job is not None
        before = job.updated_at

        async def slow(job: Any) -> dict[str, Any]:
            await asyncio.sleep(0.4)
            return {"ok": True}

        assert await leased(ctx.db, slow, interval_s=0.05)(job) == {"ok": True}
        # A touch_job write already handed to the single DB writer when the lease task was cancelled
        # can still land a few dozen ms later under load; let it settle before taking the reference
        # (verifier round 2c: this test failed once in a loaded full-suite run).
        await asyncio.sleep(0.25)
        after = await repo.get_job(ctx.db, job_id)
        assert after is not None and after.updated_at > before
        refreshed = after.updated_at
        await asyncio.sleep(0.15)  # the lease task stopped with the handler
        again = await repo.get_job(ctx.db, job_id)
        assert again is not None and again.updated_at == refreshed
        assert await reset_stale_jobs(ctx.db) == 0  # a freshly leased job is never reset
        assert await reset_stale_jobs(ctx.db, older_than_s=0) == 1  # an orphaned one is (sweep)
        swept = await repo.get_job(ctx.db, job_id)
        assert swept is not None and swept.state is JobState.PENDING
    finally:
        await app_main.close_context(ctx)


async def test_every_runner_handler_holds_a_lease(tmp_env: dict[str, str], monkeypatch: pytest.MonkeyPatch) -> None:
    ctx = await app_main.build_context()
    try:
        touched: list[int] = []

        async def fake_touch(db: Any, job_id: int, **kwargs: Any) -> bool:
            touched.append(job_id)
            return True

        async def slow(job: Any) -> dict[str, Any]:
            await asyncio.sleep(0.25)
            return {"ok": True}

        monkeypatch.setattr(repo, "touch_job", fake_touch)
        monkeypatch.setattr(runtime, "LEASE_REFRESH_S", 0.02)
        monkeypatch.setattr(ctx.pipeline, "job_handlers", lambda: {JobKind.ANALYZE: slow})
        runner = app_main.build_job_runner(ctx)
        assert set(runner.handlers) == {JobKind.ANALYZE, JobKind.MODEL_RESEARCH}
        job_id, _ = await repo.enqueue_job(ctx.db, kind=JobKind.ANALYZE, lane=JobLane.U, idem_key="analyze:-:x")
        job = await repo.claim_job(ctx.db, JobLane.U)
        assert job is not None
        assert await runner.handlers[JobKind.ANALYZE](job) == {"ok": True}
        assert touched and set(touched) == {job_id}
    finally:
        await app_main.close_context(ctx)


async def test_run_jobs_now_runs_one_specific_deep_job(tmp_env: dict[str, str], tmp_path: Path) -> None:
    binary = fake_binary("success", output=write_json(tmp_path / "analyze.json", sample_analyze_output()))
    ctx = await app_main.build_context(claude_binary=binary)
    try:
        await tsb.import_xlsx(ctx.db, write_inline_xlsx(tmp_path / "202611R3.xlsx"))
        result = await ctx.pipeline.process_input(cli_raw(COROLLA))  # type: ignore[union-attr]
        [job] = await app_main.run_jobs_now(ctx, result.job_ids)
        assert job is not None and job.state.value == "done"
        assert await app_main.run_jobs_now(ctx, result.job_ids) == [None]  # finished: not claimed again
        deep = await repo.latest_evaluation(ctx.db, result.listing_ids[0], stage=Stage.DEEP)
        assert deep is not None and deep.ai_category is not None
    finally:
        await app_main.close_context(ctx)


async def test_heartbeat_marks_the_running_app(tmp_env: dict[str, str]) -> None:
    ctx = await app_main.build_context()
    try:
        assert await app_running_elsewhere(ctx) is False
        await write_heartbeat(ctx)
        assert await app_running_elsewhere(ctx) is True
    finally:
        await app_main.close_context(ctx)


def test_signal_handler_sets_stop_then_forces_exit() -> None:
    async def scenario() -> None:
        stop = asyncio.Event()
        signals = app_main._Signals(stop)
        signals._handle(2, None)
        await asyncio.sleep(0)
        assert stop.is_set()
        with pytest.raises(KeyboardInterrupt):
            signals._handle(2, None)

    asyncio.run(scenario())


def cli_raw(text: str) -> Any:
    from kelepir.core.enums import Channel
    from kelepir.core.models import RawInput

    return RawInput(text=text, channel=Channel.CLI)


# --------------------------------------------------------------------------- CLI wiring


def test_cli_analiz_hizli_skips_deep(tmp_env: dict[str, str], tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    code = cli.main(["analiz", "--metin", COROLLA, "--hizli"])
    out = capsys.readouterr().out
    assert code == 0 and "Corolla 1.8 Hybrid 2020" in out and "Derin analiz" not in out


def test_cli_analiz_derin_runs_the_job_here_without_a_panel(tmp_env: dict[str, str], tmp_path: Path,
                                                           capsys: pytest.CaptureFixture[str]) -> None:
    analyze = sample_analyze_output()
    analyze["rapor"]["ozet"] = "Derin analiz özeti: test."
    binary = fake_binary("success", output=write_json(tmp_path / "analyze.json", analyze))

    async def factory() -> AppContext:
        return await app_main.build_context(claude_binary=binary)

    code = cli.main(["analiz", "--metin", COROLLA, "--derin"], context_factory=factory)
    out = capsys.readouterr().out
    assert code == 0, out
    assert "bu pencerede çalışıyor" in out and "Derin analiz özeti: test." in out


def test_cli_analiz_without_flags_tells_where_the_deep_job_runs(tmp_env: dict[str, str],
                                                                capsys: pytest.CaptureFixture[str]) -> None:
    assert cli.main(["analiz", "--metin", COROLLA]) == 0
    assert "panel' açıkken çalışır" in capsys.readouterr().out
