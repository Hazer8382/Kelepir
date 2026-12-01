"""INTEGRATION: ``kelepir analiz --derin`` with the instance lock (robustness review 2 and 6)."""

from __future__ import annotations

import asyncio
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest
from helpers_ai import fake_binary, sample_analyze_output, write_json
from helpers_valuation import write_inline_xlsx

from kelepir import cli
from kelepir.app import main as app_main
from kelepir.app.runtime import InstanceLock, data_dir_in_use
from kelepir.core.context import AppContext
from kelepir.core.enums import Channel, JobKind, JobLane, JobState
from kelepir.core.models import RawInput
from kelepir.core.timeutil import now
from kelepir.db import repo
from kelepir.valuation import tsb

COROLLA = (
    "SAHİBİNDEN 2020 COROLLA 1.8 HYBRID DREAM\n1.120.000 TL\nKonya / Selçuklu\nMarka\tToyota\nSeri\tCorolla\n"
    "Model\t1.8 Hybrid Dream\nYıl\t2020\nYakıt Tipi\tHibrit\nVites\tOtomatik\nKM\t98.000\n"
    "Ağır Hasar Kayıtlı\tHayır\nKimden\tSahibinden\nAçıklama\nKaput orijinal, tavan orijinal. LPG yoktur.\n"
)
PEUGEOT = (
    "SAHİBİNDEN 2017 PEUGEOT 308 1.6 THP ALLURE OTOMATİK\n1.020.000 TL\nİzmir / Bornova\n"
    "Marka\tPeugeot\nSeri\t308\nModel\t1.6 THP Allure\nYıl\t2017\nYakıt Tipi\tBenzin\nVites\tOtomatik\n"
    "KM\t112.000\nAğır Hasar Kayıtlı\tHayır\nKimden\tSahibinden\nAçıklama\nHatasız boyasız, tramer yok.\n"
)


def _raw(text: str) -> RawInput:
    return RawInput(text=text, channel=Channel.CLI)


def _factory(binary: Any) -> Any:
    async def factory() -> AppContext:
        ctx = await app_main.build_context(claude_binary=binary)
        await tsb.import_xlsx(ctx.db, write_inline_xlsx(Path(ctx.config.paths.data_dir) / "202611R3.xlsx"))
        return ctx

    return factory


def _summary_binary(tmp_path: Path) -> list[str]:
    analyze = sample_analyze_output()
    analyze["rapor"]["ozet"] = "Derin analiz özeti: test."
    return fake_binary("success", output=write_json(tmp_path / "analyze.json", analyze))


def test_cli_derin_returns_at_once_when_no_deep_job_was_queued(tmp_env: dict[str, str],
                                                               capsys: pytest.CaptureFixture[str]) -> None:
    code = cli.main(["analiz", "--metin", PEUGEOT, "--derin"])  # F1 reject: no deep analysis, no waiting
    out = capsys.readouterr().out
    assert code == 0 and "Derin analiz kuyruğa alınmadı" in out and "bekleniyor" not in out


def test_cli_derin_runs_an_already_pending_job_here(tmp_env: dict[str, str], tmp_path: Path,
                                                    capsys: pytest.CaptureFixture[str]) -> None:
    factory = _factory(_summary_binary(tmp_path))
    assert cli.main(["analiz", "--metin", COROLLA], context_factory=factory) == 0
    assert "panel' açıkken çalışır" in capsys.readouterr().out  # no panel: the job waits in the queue
    assert cli.main(["analiz", "--metin", COROLLA, "--derin"], context_factory=factory) == 0
    out = capsys.readouterr().out
    assert "zaten kuyrukta" in out and "bu pencerede çalışıyor" in out and "Derin analiz özeti: test." in out


def test_cli_leaves_the_job_to_a_running_panel(tmp_env: dict[str, str], capsys: pytest.CaptureFixture[str]) -> None:
    panel = InstanceLock.for_data_dir(Path(tmp_env["KELEPIR_DATA_DIR"]))
    assert panel.acquire()
    try:
        assert cli.main(["analiz", "--metin", COROLLA]) == 0
    finally:
        panel.release()
    out = capsys.readouterr().out
    assert "Derin analiz (Claude) kuyruğa alındı" in out and "panel' açıkken çalışır" not in out


async def test_wait_jobs_follows_the_panel_until_done_or_parked(tmp_env: dict[str, str],
                                                                capsys: pytest.CaptureFixture[str],
                                                                monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(cli, "DEEP_POLL_S", 0.02)
    ctx = await app_main.build_context()
    panel = InstanceLock.for_data_dir(ctx.config.paths.data_dir)
    assert panel.acquire()
    try:
        lid = (await ctx.pipeline.process_input(_raw(COROLLA), deep=False)).listing_ids[0]  # type: ignore[union-attr]
        done_id, _ = await repo.enqueue_job(ctx.db, kind=JobKind.ANALYZE, lane=JobLane.U, listing_id=lid,
                                            idem_key="analyze:t:1")
        parked_id, _ = await repo.enqueue_job(ctx.db, kind=JobKind.ANALYZE, lane=JobLane.U, listing_id=lid,
                                              idem_key="analyze:t:2")
        await repo.finish_job(ctx.db, parked_id, state=JobState.PARKED, park_until=now() + timedelta(hours=1),
                              error="usage_limit: Claude kullanım limiti doldu.")

        async def the_panel() -> None:
            await asyncio.sleep(0.1)
            assert await repo.claim_job_by_id(ctx.db, done_id) is not None
            await repo.finish_job(ctx.db, done_id, state=JobState.DONE, result={})

        worker = asyncio.create_task(the_panel())
        ok = await asyncio.wait_for(cli._wait_jobs(ctx, [done_id, parked_id]), timeout=20)
        await worker
    finally:
        panel.release()
        await app_main.close_context(ctx)
    captured = capsys.readouterr()
    assert ok is False  # one job could not run (usage limit)
    assert "Derin analiz bekleniyor (panel çalışıyor" in captured.out and "Corolla" in captured.out
    assert "kullanım limiti" in captured.err and "bu pencerede" not in captured.out


async def test_wait_jobs_runs_the_rest_here_when_the_panel_stops(tmp_env: dict[str, str], tmp_path: Path,
                                                                 capsys: pytest.CaptureFixture[str],
                                                                 monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(cli, "DEEP_POLL_S", 0.02)
    ctx = await _factory(_summary_binary(tmp_path))()
    try:
        result = await ctx.pipeline.process_input(_raw(COROLLA))  # type: ignore[union-attr]
        assert result.job_ids
        ok = await asyncio.wait_for(cli._wait_jobs(ctx, result.job_ids), timeout=60)  # no lock holder
        job = await repo.get_job(ctx.db, result.job_ids[0])
    finally:
        await app_main.close_context(ctx)
    out = capsys.readouterr().out
    assert ok is True and job is not None and job.state is JobState.DONE
    assert "bu pencerede çalışıyor" in out and "Derin analiz özeti: test." in out
    assert not data_dir_in_use(Path(tmp_env["KELEPIR_DATA_DIR"]))  # the lock was released again
