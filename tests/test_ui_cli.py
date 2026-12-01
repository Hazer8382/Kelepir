"""CLI: commands delegate to the app layer (lazily) and work with an injected context."""

from __future__ import annotations

import asyncio
from datetime import datetime
from pathlib import Path
from typing import Any

import pytest
from helpers_ui import FakePipeline, make_config, make_ctx, seed_listing

from kelepir import cli
from kelepir.ai import claude_cli
from kelepir.config.settings import ResolvedPaths, Settings
from kelepir.core.context import AppContext
from kelepir.core.enums import Category, ListingSource, Stage
from kelepir.core.models import Evaluation, ProcessResult, RawInput, RawListing, Scores
from kelepir.core.timeutil import tr_tz
from kelepir.db import repo
from kelepir.db.connection import Database
from kelepir.sources import base as sources_base
from kelepir.valuation import tsb


def _db_path(tmp_path: Path) -> Path:
    return tmp_path / "cli.db"


def _seed(tmp_path: Path, **kwargs: Any) -> int:
    async def run() -> int:
        db = await Database.connect(_db_path(tmp_path))
        try:
            return await seed_listing(db, **kwargs)
        finally:
            await db.close()

    return asyncio.run(run())


def _factory(tmp_path: Path, settings: Settings, paths: ResolvedPaths, pipeline: Any = None):  # type: ignore[no-untyped-def]
    async def factory() -> AppContext:
        db = await Database.connect(_db_path(tmp_path))
        return make_ctx(db, settings, paths, pipeline=pipeline)

    return factory


def test_parser_panel_options() -> None:
    args = cli.build_parser().parse_args(["panel", "--host", "0.0.0.0", "--port", "9000", "--no-browser"])
    assert (args.host, args.port, args.no_browser) == ("0.0.0.0", 9000, True)
    with pytest.raises(SystemExit):
        cli.build_parser().parse_args(["kaynak-tara", "sahibinden"])


def test_analiz_prints_the_quick_verdict(tmp_path: Path, settings: Settings, paths: ResolvedPaths,
                                         capsys: pytest.CaptureFixture[str]) -> None:
    lid = _seed(tmp_path, model="Corolla", category=Category.ALINIR)
    pipeline = FakePipeline(result=ProcessResult(listing_ids=[lid], messages=["Hızlı karar hazır"]))
    shot = tmp_path / "ekran.png"
    shot.write_bytes(b"\x89PNG")
    code = cli.main(["analiz", str(shot), "--metin", "ilan metni", "--link", "https://renewturkiye.com/ilan/1"],
                    context_factory=_factory(tmp_path, settings, paths, pipeline))
    out = capsys.readouterr().out
    assert code == 0
    assert "Hızlı karar hazır" in out and "✅ ALINIR · Corolla 1.8 Hybrid 2020" in out
    raw: RawInput = pipeline.inputs[0]
    assert raw.channel == "cli" and raw.files == [shot.resolve()] and raw.text == "ilan metni"
    assert raw.links == ["https://renewturkiye.com/ilan/1"]


def test_analiz_waits_for_the_deep_verdict(tmp_path: Path, settings: Settings, paths: ResolvedPaths,
                                           capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch) -> None:
    lid = _seed(tmp_path, model="Clio", category=Category.ARA)
    monkeypatch.setattr(cli, "DEEP_POLL_S", 0.01)

    class DeepPipeline(FakePipeline):
        db: Database | None = None

        async def process_input(self, raw: RawInput) -> ProcessResult:
            assert self.db is not None
            deep = Evaluation(listing_id=lid, stage=Stage.DEEP, category=Category.ALINIR, scores=Scores(r=-0.12),
                              report={"ozet": "Derin analiz: temiz araç."})
            await repo.save_evaluation(self.db, lid, deep)
            return ProcessResult(listing_ids=[lid])

    pipeline = DeepPipeline()

    async def factory() -> AppContext:
        db = await Database.connect(_db_path(tmp_path))
        pipeline.db = db
        return make_ctx(db, settings, paths, pipeline=pipeline)

    assert cli.main(["analiz", "--metin", "Clio", "--derin"], context_factory=factory) == 0
    out = capsys.readouterr().out
    assert "Derin analiz bekleniyor" in out and "Derin analiz: temiz araç." in out


def test_analiz_input_errors(tmp_path: Path, settings: Settings, paths: ResolvedPaths,
                             capsys: pytest.CaptureFixture[str]) -> None:
    factory = _factory(tmp_path, settings, paths, FakePipeline())
    assert cli.main(["analiz", str(tmp_path / "yok.png")], context_factory=factory) == 2
    assert "Dosya bulunamadı" in capsys.readouterr().err
    assert cli.main(["analiz"], context_factory=factory) == 2
    assert "En az bir dosya" in capsys.readouterr().err
    no_pipeline = _factory(tmp_path, settings, paths, None)
    assert cli.main(["analiz", "--metin", "x"], context_factory=no_pipeline) == 2
    assert "İşlem hattı henüz hazır değil" in capsys.readouterr().err


def test_durum_prints_health(tmp_path: Path, settings: Settings, paths: ResolvedPaths,
                             capsys: pytest.CaptureFixture[str]) -> None:
    code = cli.main(["durum"], context_factory=_factory(tmp_path, settings, paths))
    out = capsys.readouterr().out
    assert code == 0
    assert "- Veritabanı: çalışıyor" in out and "Kuyruk:" in out and "Kaynak renew" in out


def test_durum_uses_local_context_before_integration(tmp_env: dict[str, str], settings: Settings,
                                                     paths: ResolvedPaths, monkeypatch: pytest.MonkeyPatch,
                                                     capsys: pytest.CaptureFixture[str]) -> None:
    from kelepir.app import main as app_main
    from kelepir.config import loader

    async def not_ready(config_dir: Path | None = None) -> AppContext:
        raise NotImplementedError

    monkeypatch.setattr(app_main, "build_context", not_ready)
    # content YAMLs belong to other workstreams: use empty ones so this test only checks wiring
    monkeypatch.setattr(loader, "load_all", lambda **kwargs: make_config(settings, paths))
    assert cli.main(["durum"]) == 0
    assert "Veritabanı" in capsys.readouterr().out
    assert Path(tmp_env["KELEPIR_DATA_DIR"], "kelepir.db").exists()
    assert Path(tmp_env["KELEPIR_DATA_DIR"], "secrets.yaml").exists()


def test_panel_falls_back_to_web_panel_only(monkeypatch: pytest.MonkeyPatch,
                                            capsys: pytest.CaptureFixture[str]) -> None:
    from kelepir.app import main as app_main

    async def not_ready(config_dir: Path | None = None, *, open_browser: bool = True) -> None:
        raise NotImplementedError

    started: list[Any] = []

    async def fake_panel_only(args: Any) -> None:
        started.append((args.host, args.port, args.no_browser))

    monkeypatch.setattr(app_main, "run", not_ready)
    monkeypatch.setattr(cli, "_panel_only", fake_panel_only)
    assert cli.main(["panel", "--port", "9999", "--no-browser"]) == 0
    assert started == [(None, 9999, True)]
    err = capsys.readouterr().err
    assert "--port bu sürümde" in err and "yalnız web paneli" in err


def test_panel_passes_host_and_port_when_supported(monkeypatch: pytest.MonkeyPatch) -> None:
    from kelepir.app import main as app_main

    seen: dict[str, Any] = {}

    async def run(config_dir: Path | None = None, *, open_browser: bool = True, host: str | None = None,
                  port: int | None = None) -> None:
        seen.update(open_browser=open_browser, host=host, port=port)

    monkeypatch.setattr(app_main, "run", run)
    assert cli.main(["panel", "--host", "127.0.0.1", "--port", "9001", "--no-browser"]) == 0
    assert seen == {"open_browser": False, "host": "127.0.0.1", "port": 9001}


def test_tsb_import_from_file(tmp_path: Path, settings: Settings, paths: ResolvedPaths,
                              monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    xlsx = tmp_path / "202611R3.xlsx"
    xlsx.write_bytes(b"PK fake")
    imported: list[Path] = []

    async def fake_import(db: Database, path: Path, *, rev: str | None = None) -> tsb.TsbImportResult:
        imported.append(path)
        return tsb.TsbImportResult(rev="202611R3", month="Kasım 2026", rows=28_200, values=200_000, sha256="x")

    monkeypatch.setattr(tsb, "import_xlsx", fake_import)
    assert cli.main(["tsb-import", "--file", str(xlsx)], context_factory=_factory(tmp_path, settings, paths)) == 0
    assert imported == [xlsx.resolve()]
    assert "TSB listesi yüklendi: Kasım 2026 (202611R3)" in capsys.readouterr().out
    assert cli.main(["tsb-import", "--file", str(tmp_path / "yok.xlsx")],
                    context_factory=_factory(tmp_path, settings, paths)) == 2


def test_tsb_import_downloads_current_month(tmp_path: Path, settings: Settings, paths: ResolvedPaths,
                                            monkeypatch: pytest.MonkeyPatch,
                                            capsys: pytest.CaptureFixture[str]) -> None:
    today = datetime.now(tr_tz())
    month_names = ["Ocak", "Şubat", "Mart", "Nisan", "Mayıs", "Haziran", "Temmuz", "Ağustos", "Eylül", "Ekim",
                   "Kasım", "Aralık"]
    current = month_names[today.month - 1]
    asked: list[tuple[int, int]] = []

    async def months(client: Any, *, base_url: str) -> list[tsb.TsbMonth]:
        return [tsb.TsbMonth(year=today.year, month_id=1, label="Ekim"),
                tsb.TsbMonth(year=today.year, month_id=today.month if today.month > 2 else 12, label=current)]

    async def archive(client: Any, *, base_url: str, year: int, month_id: int) -> str:
        asked.append((year, month_id))
        return "/content/InsuranceExcelFiles/test.xlsx"

    async def download(client: Any, *, base_url: str, path: str, dest_dir: Path) -> Path:
        dest_dir.mkdir(parents=True, exist_ok=True)
        target = dest_dir / "test.xlsx"
        target.write_bytes(b"PK")
        return target

    async def fake_import(db: Database, path: Path, *, rev: str | None = None) -> tsb.TsbImportResult:
        return tsb.TsbImportResult(rev="r", month=current, rows=1, values=1, sha256="x", already_imported=True)

    monkeypatch.setattr(tsb, "fetch_month_list", months)
    monkeypatch.setattr(tsb, "fetch_archive_path", archive)
    monkeypatch.setattr(tsb, "download_xlsx", download)
    monkeypatch.setattr(tsb, "import_xlsx", fake_import)
    assert cli.main(["tsb-import"], context_factory=_factory(tmp_path, settings, paths)) == 0
    assert asked[0][0] == today.year and asked[0][1] != 1 or current == "Ekim"
    assert "zaten yüklü" in capsys.readouterr().out


def test_pick_month_prefers_current_then_previous() -> None:
    months = [tsb.TsbMonth(year=2026, month_id=1, label="Ekim"), tsb.TsbMonth(year=2026, month_id=11, label="Kasım"),
              tsb.TsbMonth(year=2026, month_id=12, label="ARALIK")]
    picked = cli._pick_month(months, datetime(2026, 12, 5, tzinfo=tr_tz()))
    assert [m.label for m in picked] == ["ARALIK", "Kasım", "Ekim"]
    january = cli._pick_month([tsb.TsbMonth(year=2025, month_id=12, label="Aralık"),
                               tsb.TsbMonth(year=2026, month_id=2, label="Ocak")], datetime(2026, 1, 3, tzinfo=tr_tz()))
    assert [m.label for m in january] == ["Ocak", "Aralık"]


def test_kaynak_tara_runs_source_and_feeds_pipeline(tmp_path: Path, settings: Settings, paths: ResolvedPaths,
                                                    monkeypatch: pytest.MonkeyPatch,
                                                    capsys: pytest.CaptureFixture[str]) -> None:
    listing = RawListing(source=ListingSource.RENEW, source_listing_id="r1", visibility="full_inventory",
                         channel="corporate")
    seen: dict[str, Any] = {}

    async def fake_run(source: Any, *, db: Database, client: Any, sink: Any = None) -> sources_base.SourceRunResult:
        seen["source"] = source
        return sources_base.SourceRunResult(source=ListingSource.RENEW, discovered=3, fetched=1, listings=[listing])

    class Pipeline(FakePipeline):
        async def process_raw_listings(self, listings: list[RawListing]) -> ProcessResult:
            seen["listings"] = listings
            return ProcessResult(messages=["1 ilan değerlendirildi"])

    monkeypatch.setattr(sources_base, "run_source", fake_run)
    code = cli.main(["kaynak-tara", "renew"], context_factory=_factory(tmp_path, settings, paths, Pipeline()))
    out = capsys.readouterr().out
    assert code == 0 and "renew: 3 ilan listelendi, 1 detay okundu." in out
    assert "1 ilan değerlendirildi" in out
    assert seen["source"].name is ListingSource.RENEW and seen["listings"] == [listing]


def test_not_ready_modules_give_exit_code_2(tmp_path: Path, settings: Settings, paths: ResolvedPaths,
                                            monkeypatch: pytest.MonkeyPatch,
                                            capsys: pytest.CaptureFixture[str]) -> None:
    async def not_ready(source: Any, *, db: Database, client: Any, sink: Any = None) -> sources_base.SourceRunResult:
        raise NotImplementedError

    monkeypatch.setattr(sources_base, "run_source", not_ready)
    assert cli.main(["kaynak-tara", "otokoc"], context_factory=_factory(tmp_path, settings, paths)) == 2
    assert "henüz hazır değil" in capsys.readouterr().err


def test_test_claude(tmp_path: Path, settings: Settings, paths: ResolvedPaths, monkeypatch: pytest.MonkeyPatch,
                     capsys: pytest.CaptureFixture[str]) -> None:
    async def ok(settings: Settings, *, workdir: Path) -> claude_cli.ClaudeResult:
        assert workdir.is_dir()
        return claude_cli.ClaudeResult(structured_output={"ok": True}, duration_ms=6100, num_turns=1,
                                       total_cost_usd=0.0123,
                                       credential_expires_at=datetime(2026, 12, 20, 10, 0, tzinfo=tr_tz()))

    monkeypatch.setattr(claude_cli, "test_call", ok)
    assert cli.main(["test-claude"], context_factory=_factory(tmp_path, settings, paths)) == 0
    out = capsys.readouterr().out
    assert "Claude çalışıyor ✅ (6100 ms, 1 tur)" in out and "20.12.2026 10:00" in out

    async def auth_error(settings: Settings, *, workdir: Path) -> claude_cli.ClaudeResult:
        raise claude_cli.ClaudeAuthError("401 oturum yok")

    monkeypatch.setattr(claude_cli, "test_call", auth_error)
    assert cli.main(["test-claude"], context_factory=_factory(tmp_path, settings, paths)) == 1
    err = capsys.readouterr().err  # robustness 14: only the Turkish message, never the exception class
    assert "Claude testi başarısız: 401 oturum yok" in err and "ClaudeAuthError" not in err
