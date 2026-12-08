"""Command line interface: ``python -m kelepir <komut>`` (spec 0.5). Owner: G (interface).

Commands (no command = ``panel``):
- ``kurulum``: the first-run wizard in the terminal (release 1.1; same questions as ``/kurulum``)
- ``panel``: start everything (web panel + scheduler + watchers + optional Telegram)
- ``analiz <dosyalar…> [--metin "…"] [--link URL] [--derin | --hizli]``: analyse one listing
  from files/text/link; ``--derin`` waits for the Claude deep analysis (runs it in this process
  when no panel holds the data folder's instance lock, holding the lock itself meanwhile),
  ``--hizli`` skips it (no Claude usage)
- ``tsb-import [--file X.xlsx]``: import the TSB kasko list (download or local file)
- ``durum``: print health/queue/source status
- ``test-claude``: one-field-schema claude test call
- ``kaynak-tara <kaynak> [--fotografsiz]``: run one corporate source now (sources from
  ``kelepir.sources.registry``); a baseline crawl also gets its quiet 'Mevcut stok' verdicts
- ``stok-degerlendir [--kaynak K] [--limit N] [--fotografsiz]``: quiet quick verdicts (no
  alert, no AI) for stored corporate listings that never got an evaluation; idempotent, with
  progress output; downloads the photos of the listings that pass F1-F4
- ``stok-degerlendir --hepsi [--kaynak K] [--limit N]``: EVERY stored listing re-evaluated with the
  current rules, silently (no Telegram, no AI, no photos); idempotent (an unchanged verdict gets no
  new row), with progress output (run after a deploy to clean the database, decisions.md U15-U21)

Commands delegate to the app layer, imported lazily: ``panel`` -> ``kelepir.app.main.run``; the
others get their runtime context from ``kelepir.app.main.build_context`` (closed with
``close_context``). If the app layer is unavailable (``NotImplementedError``), ``panel`` starts
the web panel alone and the other commands use a minimal local context (config + database +
guarded HTTP client, no pipeline). Output is Turkish.
"""

from __future__ import annotations

import argparse
import asyncio
import inspect
import logging
import sys
import time
import webbrowser
from collections.abc import Awaitable, Callable, Sequence
from datetime import datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from kelepir.core.context import AppContext

ContextFactory = Callable[[], Awaitable["AppContext"]]
DEEP_POLL_S = 5.0
PHOTO_WAIT_S = 1800.0  # the CLI waits at most this long for queued photo downloads
_TR_MONTHS = ("ocak", "subat", "mart", "nisan", "mayis", "haziran", "temmuz", "agustos", "eylul", "ekim",
              "kasim", "aralik")
_TR_FOLD = str.maketrans("çğıöşüÇĞİÖŞÜ", "cgiosuCGIOSU")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="kelepir", description="Kelepir Radar — ikinci el araç fırsat radarı")
    sub = parser.add_subparsers(dest="command", metavar="<komut>")
    sub.required = True

    p_panel = sub.add_parser("panel", help="Web paneli, zamanlayıcı ve izleyicileri başlat")
    p_panel.add_argument("--host", default=None, help="Panel adresi (varsayılan: ayarlar)")
    p_panel.add_argument("--port", type=int, default=None, help="Panel portu (varsayılan: ayarlar)")
    p_panel.add_argument("--no-browser", action="store_true", help="Tarayıcıyı açma")

    p_analiz = sub.add_parser("analiz", help="Bir ilanı dosya/metin/link ile analiz et")
    p_analiz.add_argument("files", nargs="*", type=Path, help="Ekran görüntüleri / PDF dosyaları")
    p_analiz.add_argument("--metin", default=None, help="İlan metni (yapıştırılmış)")
    p_analiz.add_argument("--link", action="append", default=[], help="İlan linki (birden çok olabilir)")
    deep = p_analiz.add_mutually_exclusive_group()
    deep.add_argument("--derin", action="store_true", help="Claude derin analizini bekle (panel kapalıysa burada çalışır)")
    deep.add_argument("--hizli", action="store_true",
                      help="Yalnız hızlı karar; Claude derin analizini kuyruğa alma (kullanım tasarrufu)")

    p_tsb = sub.add_parser("tsb-import", help="TSB kasko değer listesini içe aktar")
    p_tsb.add_argument("--file", type=Path, default=None, help="Yerel XLSX dosyası")

    sub.add_parser("kurulum", help="Kurulum sihirbazı (terminalde; tarayıcıdaki /kurulum ile aynı sorular)")
    sub.add_parser("durum", help="Sistem durumunu göster")
    sub.add_parser("test-claude", help="Claude bağlantısını test et")

    sources = corporate_sources()
    p_src = sub.add_parser("kaynak-tara", help="Bir kurumsal kaynağı şimdi tara")
    p_src.add_argument("source", choices=sources)
    p_src.add_argument("--fotografsiz", action="store_true", help="İlan fotoğraflarını indirme")

    p_stock = sub.add_parser("stok-degerlendir",
                             help="Kayıtlı kurumsal ilanları sessizce değerlendir (mevcut stok; bildirim ve AI yok)")
    p_stock.add_argument("--kaynak", choices=sources, default=None, help="Yalnız bu kaynak")
    p_stock.add_argument("--limit", type=int, default=None, help="En fazla bu kadar ilan")
    p_stock.add_argument("--fotografsiz", action="store_true", help="İlan fotoğraflarını indirme")
    p_stock.add_argument("--hepsi", action="store_true",
                         help="Kayıtlı TÜM ilanları güncel kurallarla sessizce yeniden değerlendir (Telegram yok; U24: "
                              "AI kararı olmayanlar sırayla AI kuyruğuna alınır)")
    p_stock.add_argument("--ai-yok", action="store_true", help="--hepsi ile: AI kuyruğuna ilan ekleme")
    return parser


def corporate_sources() -> tuple[str, ...]:
    """Corporate source names from the adapter registry (marketplaces are never among them)."""
    from kelepir.sources.registry import SOURCE_NAMES

    return tuple(SOURCE_NAMES)


# --------------------------------------------------------------------------- output helpers


def _out(text: str = "") -> None:
    print(text)


def _err(text: str) -> None:
    print(text, file=sys.stderr)


def _configure_streams() -> None:
    """Never crash on characters the console code page cannot show (emoji on cp1254)."""
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if reconfigure is None:
            continue
        try:
            reconfigure(errors="replace")
        except (ValueError, OSError):
            pass


def _configure_logging() -> None:
    root = logging.getLogger()
    if not root.handlers:
        logging.basicConfig(level=logging.WARNING, format="%(levelname)s %(name)s: %(message)s")


# --------------------------------------------------------------------------- context handling


async def _local_context() -> AppContext:
    """Minimal context without a pipeline (used until INTEGRATION's build_context exists)."""
    from kelepir.config.loader import ensure_dirs, ensure_secrets_file, load_all, load_settings, resolve_paths
    from kelepir.core.context import AppContext
    from kelepir.db import repo
    from kelepir.db.connection import Database
    from kelepir.net.http import make_async_client

    base = load_settings()
    paths = resolve_paths(base)
    ensure_dirs(paths)
    ensure_secrets_file(paths)
    db = await Database.connect(paths.db_path, backups_dir=paths.backups_dir)
    try:
        config = load_all(overrides=await repo.get_settings_overrides(db))
    except BaseException:
        await db.close()
        raise
    return AppContext(config=config, db=db, http=make_async_client(config.settings), pipeline=None)


async def _build_context(factory: ContextFactory | None) -> AppContext:
    if factory is not None:
        return await factory()
    from kelepir.app import main as app_main

    try:
        return await app_main.build_context()
    except NotImplementedError:
        return await _local_context()


async def _close_context(ctx: AppContext) -> None:
    from kelepir.app import main as app_main

    closer = getattr(app_main, "close_context", None)
    if closer is not None:
        try:
            await closer(ctx)
            return
        except NotImplementedError:
            pass
    for close in (getattr(ctx.http, "aclose", None), getattr(ctx.db, "close", None)):
        if close is None:
            continue
        try:
            await close()
        except Exception:
            logging.getLogger(__name__).debug("close failed", exc_info=True)


async def _with_context(args: argparse.Namespace, fn: Callable[[AppContext, argparse.Namespace], Awaitable[int]]) -> int:
    ctx = await _build_context(getattr(args, "context_factory", None))
    try:
        return await fn(ctx, args)
    finally:
        await _close_context(ctx)


# --------------------------------------------------------------------------- panel


async def _panel_only(args: argparse.Namespace) -> None:
    """Fallback while the full app is not ready: only the web panel (no scheduler/watchers/bot)."""
    import uvicorn

    from kelepir.ui.app import create_app

    ctx = await _build_context(getattr(args, "context_factory", None))
    try:
        host = args.host or ctx.config.settings.ui.host
        port = args.port or ctx.config.settings.ui.port
        # bind_host: a non-loopback address is refused unless remote access is configured, and the
        # allowed Host names follow the real bind address (safety review 6).
        app = create_app(ctx, bind_host=host)
        server = uvicorn.Server(uvicorn.Config(app, host=host, port=port, log_level="info", access_log=False))
        url = f"http://{host}:{port}/"
        _out(f"Panel: {url}  (durdurmak için Ctrl+C)")
        if not args.no_browser:
            asyncio.get_running_loop().call_later(1.5, webbrowser.open, url)
        await server.serve()
    finally:
        await _close_context(ctx)


def cmd_panel(args: argparse.Namespace) -> int:
    """Start the full app (integration: kelepir.app.main)."""
    from kelepir.app import main as app_main

    kwargs: dict[str, Any] = {"open_browser": not args.no_browser}
    params = inspect.signature(app_main.run).parameters
    for name in ("host", "port"):
        value = getattr(args, name)
        if value is None:
            continue
        if name in params:
            kwargs[name] = value
        else:
            _err(f"Uyarı: --{name} bu sürümde tam uygulamada desteklenmiyor; ayarlardaki değer kullanılacak.")
    try:
        asyncio.run(app_main.run(**kwargs))
    except NotImplementedError:
        _err("Tam uygulama henüz hazır değil; yalnız web paneli başlatılıyor (zamanlayıcı/izleyiciler/bot kapalı).")
        asyncio.run(_panel_only(args))
    return 0


# --------------------------------------------------------------------------- analiz


async def _print_listing(ctx: AppContext, listing_id: int) -> None:
    from kelepir.db import repo
    from kelepir.notify.templates import build_verdict, filtered_text, plain_text

    listing = await repo.get_listing(ctx.db, listing_id)
    if listing is None:
        return
    evaluation = await repo.latest_evaluation(ctx.db, listing_id)
    _out("─" * 60)
    if evaluation is None:
        _out(f"{listing.car_label}: henüz karar yok.")
    elif evaluation.category is None:
        _out(filtered_text(listing, evaluation))
    else:
        _out(plain_text(build_verdict(listing, evaluation, settings=ctx.config.settings)))
    _out(f"(ilan #{listing_id} · panel: http://{ctx.config.settings.ui.host}:{ctx.config.settings.ui.port}/ilan/{listing_id})")


async def _run_deep_here(ctx: AppContext, job_ids: Sequence[int], listing_ids: Sequence[int]) -> bool:
    """No panel process is running (this process holds the instance lock): run the queued deep
    jobs here and print them."""
    from kelepir.app import main as app_main
    from kelepir.core.enums import JobState
    from kelepir.db import repo

    _out("🔎 Derin analiz (Claude) bu pencerede çalışıyor; birkaç dakika sürebilir…")
    for job_id in job_ids:  # holding the lock: a 'running' job here was left by a killed process
        job = await repo.get_job(ctx.db, job_id)
        if job is not None and job.state is JobState.RUNNING:
            await repo.finish_job(ctx.db, job_id, state=JobState.PENDING, error="other: önceki çalıştırma yarıda kaldı")
    jobs = await app_main.run_jobs_now(ctx, job_ids)
    ok = True
    for job_id, job in zip(job_ids, jobs, strict=True):
        if job is None:
            _err(f"İş #{job_id} çalıştırılamadı (bitmiş ya da silinmiş olabilir).")
            ok = False
        elif job.state is not JobState.DONE:
            _err(f"Derin analiz tamamlanamadı (iş #{job_id}, durum {job.state.value}): {job.error or 'bilinmeyen hata'}")
            ok = False
    for listing_id in dict.fromkeys(listing_ids):
        await _print_listing(ctx, listing_id)
    return ok


def _instance_lock(ctx: AppContext) -> Any:
    from kelepir.app.runtime import InstanceLock

    return InstanceLock.for_data_dir(ctx.config.paths.data_dir)


async def _deep_here_or_wait(ctx: AppContext, job_ids: Sequence[int], listing_ids: Sequence[int]) -> bool:
    """Run the deep jobs in this process when no panel holds the data folder (taking the instance
    lock, so a panel started meanwhile cannot run them too); otherwise wait for the panel."""
    lock = _instance_lock(ctx)
    if await asyncio.to_thread(lock.acquire):
        try:
            return await _run_deep_here(ctx, job_ids, listing_ids)
        finally:
            lock.release()
    return await _wait_jobs(ctx, job_ids)


async def _wait_jobs(ctx: AppContext, job_ids: Sequence[int]) -> bool:
    """Wait until each deep job is done or failed (or parked by the usage limit); print results.
    When the panel stops meanwhile, the remaining jobs run here."""
    from kelepir.core.enums import JobState
    from kelepir.core.timeutil import now
    from kelepir.db import repo

    timeout = ctx.config.settings.claude.timeouts_s.analyze + 180
    deadline = time.monotonic() + timeout
    pending = list(dict.fromkeys(job_ids))
    ok = True
    _out("🔎 Derin analiz bekleniyor (panel çalışıyor; iş kuyruğunda)…")
    while pending and time.monotonic() < deadline:
        for job_id in list(pending):
            job = await repo.get_job(ctx.db, job_id)
            if job is None:
                pending.remove(job_id)
                continue
            if job.state is JobState.DONE:
                pending.remove(job_id)
                if job.listing_id is not None:
                    await _print_listing(ctx, job.listing_id)
            elif job.state is JobState.FAILED:
                pending.remove(job_id)
                ok = False
                _err(f"Derin analiz tamamlanamadı (iş #{job_id}): {job.error or 'bilinmeyen hata'}")
            elif job.state is JobState.PARKED and (job.error or "").startswith("usage_limit"):
                pending.remove(job_id)
                ok = False
                _err(f"Derin analiz şu an yapılamıyor (iş #{job_id}): Claude kullanım limiti doldu; "
                     "limit açılınca çalışır, sonuç panelde görünür.")
        if not pending:
            break
        lock = _instance_lock(ctx)
        if await asyncio.to_thread(lock.acquire):  # the panel stopped: run what is left here
            try:
                listing_ids = []
                for job_id in pending:
                    job = await repo.get_job(ctx.db, job_id)
                    if job is not None and job.listing_id is not None:
                        listing_ids.append(job.listing_id)
                return await _run_deep_here(ctx, pending, listing_ids) and ok
            finally:
                lock.release()
        await asyncio.sleep(DEEP_POLL_S)
    if pending:
        _err(f"Derin analiz {timeout // 60} dk içinde bitmedi ({now():%H:%M}); sonuç gelince panelde görünür.")
        return False
    return ok


async def _wait_deep(ctx: AppContext, listing_ids: Sequence[int], *, since: datetime) -> bool:
    """Print deep evaluations of the listings created since ``since`` (a pipeline that does
    not report job ids); waits only while one is still missing."""
    from kelepir.core.enums import Stage
    from kelepir.core.timeutil import now
    from kelepir.db import repo

    timeout = ctx.config.settings.claude.timeouts_s.analyze + 180
    deadline = time.monotonic() + timeout
    pending = list(dict.fromkeys(listing_ids))
    _out("🔎 Derin analiz bekleniyor (panel/iş kuyruğu çalışıyor olmalı)…")
    while pending and time.monotonic() < deadline:
        for listing_id in list(pending):
            ev = await repo.latest_evaluation(ctx.db, listing_id, stage=Stage.DEEP)
            if ev is not None and ev.created_at >= since:
                pending.remove(listing_id)
                await _print_listing(ctx, listing_id)
        if pending:
            await asyncio.sleep(DEEP_POLL_S)
    if pending:
        _err(f"Derin analiz {timeout // 60} dk içinde bitmedi ({now():%H:%M}); sonuç gelince panelde görünür.")
        return False
    return True


async def _active_deep_jobs(ctx: AppContext, listing_ids: Sequence[int]) -> list[int]:
    """ANALYZE jobs of these listings that are still pending, parked or running."""
    if not listing_ids:
        return []
    marks = ", ".join("?" for _ in listing_ids)
    rows = await ctx.db.fetchall(
        f"SELECT id FROM job WHERE kind = 'analyze' AND state IN ('pending', 'parked', 'running') "
        f"AND listing_id IN ({marks}) ORDER BY id",
        list(dict.fromkeys(listing_ids)),
    )
    return [int(r["id"]) for r in rows]


async def _fresh_deep(ctx: AppContext, listing_ids: Sequence[int], *, since: datetime) -> bool:
    from kelepir.core.enums import Stage
    from kelepir.db import repo

    for listing_id in dict.fromkeys(listing_ids):
        ev = await repo.latest_evaluation(ctx.db, listing_id, stage=Stage.DEEP)
        if ev is not None and ev.created_at >= since:
            return True
    return False


async def _analiz(ctx: AppContext, args: argparse.Namespace) -> int:
    from kelepir.core.enums import Channel
    from kelepir.core.models import RawInput
    from kelepir.core.timeutil import now

    files = [Path(p).expanduser().resolve() for p in args.files]
    missing = [str(p) for p in files if not p.is_file()]
    if missing:
        _err("Dosya bulunamadı: " + ", ".join(missing))
        return 2
    text = (args.metin or "").strip() or None
    links = [link.strip() for link in args.link if link.strip()]
    if not (files or text or links):
        _err("En az bir dosya, --metin veya --link verin.")
        return 2
    if ctx.pipeline is None:
        _err("İşlem hattı henüz hazır değil (entegrasyon adımı bekleniyor).")
        return 2
    started = now()
    raw = RawInput(files=files, text=text, links=links, channel=Channel.CLI, received_at=started)
    if getattr(args, "hizli", False):
        result = await ctx.pipeline.process_input(raw, deep=False)  # type: ignore[call-arg]
    else:
        result = await ctx.pipeline.process_input(raw)
    for message in result.messages:
        _out(message)
    for error in result.errors:
        _err(f"⚠️ {error}")
    for listing_id in dict.fromkeys(result.listing_ids):
        await _print_listing(ctx, listing_id)
    job_ids = list(getattr(result, "job_ids", []) or [])
    if args.derin and result.listing_ids:
        if not job_ids:
            job_ids = await _active_deep_jobs(ctx, result.listing_ids)
        if job_ids:
            await _deep_here_or_wait(ctx, job_ids, result.listing_ids)
        elif await _fresh_deep(ctx, result.listing_ids, since=started):
            await _wait_deep(ctx, result.listing_ids, since=started)
        else:
            _out("Derin analiz kuyruğa alınmadı (ilan elendi ya da aynı içerikle zaten analiz edildi).")
    elif job_ids and not args.derin and not await _panel_running(ctx):
        _out("ℹ️ Derin analiz kuyrukta: 'python -m kelepir panel' açıkken çalışır (beklemek için --derin).")
    return 1 if result.errors and not result.listing_ids else 0


async def _panel_running(ctx: AppContext) -> bool:
    """Another process (``kelepir panel``) holds the data folder's instance lock."""
    try:
        from kelepir.app.runtime import data_dir_in_use

        return await asyncio.to_thread(data_dir_in_use, ctx.config.paths.data_dir)
    except Exception:  # noqa: BLE001 - e.g. a test context without a data folder
        return False


def cmd_analiz(args: argparse.Namespace) -> int:
    """Build a RawInput (channel cli) and run it through the pipeline; print the verdict."""
    return asyncio.run(_with_context(args, _analiz))


# --------------------------------------------------------------------------- tsb-import


def _pick_month(months: Sequence[Any], today: datetime) -> list[Any]:
    """Candidate TSB months, current calendar month first, then the previous one."""
    def folded(label: str) -> str:
        return label.translate(_TR_FOLD).casefold()

    wanted: list[Any] = []
    for offset in (0, 1):
        month_index = (today.month - 1 - offset) % 12
        year = today.year - (1 if today.month - offset <= 0 else 0)
        name = _TR_MONTHS[month_index]
        wanted.extend(m for m in months if name in folded(str(m.label)) and m.year in (year, 0, None))
    rest = sorted((m for m in months if m not in wanted), key=lambda m: (m.year or 0, m.month_id), reverse=True)
    unique: list[Any] = []
    seen: set[int] = set()
    for month in [*wanted, *rest]:
        if id(month) not in seen:
            seen.add(id(month))
            unique.append(month)
    return unique


async def _tsb_import(ctx: AppContext, args: argparse.Namespace) -> int:
    from kelepir.core.timeutil import now
    from kelepir.valuation import tsb

    if args.file is not None:
        path = Path(args.file).expanduser().resolve()
        if not path.is_file():
            _err(f"Dosya bulunamadı: {path}")
            return 2
    else:
        base_url = ctx.config.settings.sources.tsb.base_url
        months = await tsb.fetch_month_list(ctx.http, base_url=base_url)
        candidates = _pick_month(months, now())
        if not candidates:
            _err("TSB ay listesi alınamadı.")
            return 1
        path = None
        for month in candidates[:2]:
            year = month.year or now().year
            try:
                remote = await tsb.fetch_archive_path(ctx.http, base_url=base_url, year=year, month_id=month.month_id)
            except NotImplementedError:
                raise
            except Exception as exc:
                from kelepir.app.runtime import describe_error

                logging.getLogger(__name__).warning("TSB archive lookup failed", exc_info=True)
                _err(f"{month.label}: arşiv dosyası bulunamadı ({describe_error(exc)})")
                continue
            _out(f"İndiriliyor: {month.label} {year} → {remote}")
            path = await tsb.download_xlsx(ctx.http, base_url=base_url, path=remote, dest_dir=ctx.config.paths.tsb_dir)
            break
        if path is None:
            _err("TSB dosyası indirilemedi.")
            return 1
    result = await tsb.import_xlsx(ctx.db, path)
    if result.already_imported:
        _out(f"Bu liste zaten yüklü: {result.month} ({result.rev}).")
    else:
        _out(f"TSB listesi yüklendi: {result.month} ({result.rev}) · {result.rows} tip, {result.values} değer.")
    return 0


def cmd_tsb_import(args: argparse.Namespace) -> int:
    """Download (or read --file) and import the TSB kasko list."""
    return asyncio.run(_with_context(args, _tsb_import))


# --------------------------------------------------------------------------- durum


async def _durum(ctx: AppContext, args: argparse.Namespace) -> int:
    from kelepir.ops.health import STATUS_LABELS_TR, collect_health

    report = await collect_health(ctx)
    _out(report.one_line())
    _out()
    for item in report.items:
        line = f"- {item.name}: {STATUS_LABELS_TR.get(item.status, item.status)}"
        if item.detail:
            line += f" · {item.detail}"
        if item.action:
            line += f" → {item.action}"
        _out(line)
    snap = report.snapshot
    if snap is not None:
        _out()
        queue = "; ".join(
            f"{lane}: " + ", ".join(f"{state} {n}" for state, n in states.items()) for lane, states in snap.queue.items()
        )
        _out(f"Kuyruk: {queue or 'boş'} · bekleyen bildirim: {snap.outbox_pending}")
        claude = snap.claude
        expiry = f"{claude.credential_expires_at:%d.%m.%Y %H:%M}" if claude.credential_expires_at else "bilinmiyor"
        _out(f"Claude: bugün {claude.runs_today} çağrı, otomatik {claude.auto_jobs_today}/{claude.auto_cap}, "
             f"oturum bitişi {expiry}")
        for src in snap.sources:
            state = "açık" if src.enabled else "kapalı"
            last_ok = f"{src.last_ok_at:%d.%m %H:%M}" if src.last_ok_at else "—"
            label = getattr(src, "state_tr", None) or src.state  # Turkish ('bot engeli — 24 saat istek yok')
            _out(f"Kaynak {src.name}: {state}, durum {label}, son başarılı {last_ok}")
        inputs = list(getattr(snap, "inputs", None) or [])
        if inputs:
            _out("Girdiler (en son ne zaman bir şey geldi):")
            for entry in inputs:
                last = f"{entry.last_at:%d.%m %H:%M}" if entry.last_at else "—"
                state = "" if entry.enabled else " (kapalı)"
                _out(f"  {entry.name}{state}: {last}" + (f" · {entry.detail}" if entry.detail else ""))
        if snap.last_errors:
            _out("Son hatalar:")
            for entry in snap.last_errors[:5]:
                when = f"{entry.at:%d.%m %H:%M}" if entry.at else "—"
                _out(f"  {when} · {entry.where}: {entry.message}")
    return 0 if report.ok else 1


def cmd_durum(args: argparse.Namespace) -> int:
    """Print the health report."""
    return asyncio.run(_with_context(args, _durum))


# --------------------------------------------------------------------------- test-claude


async def _test_claude(ctx: AppContext, args: argparse.Namespace) -> int:
    from kelepir.ai.claude_cli import ClaudeError, test_call

    workdir = ctx.config.paths.analiz_dir / "_test"
    workdir.mkdir(parents=True, exist_ok=True)
    started = time.monotonic()
    try:
        result = await test_call(ctx.config.settings, workdir=workdir)
    except ClaudeError as exc:
        logging.getLogger(__name__).warning("claude test failed: %s", exc.summary())
        _err(f"Claude testi başarısız: {exc.message}")  # Turkish only, never the exception class
        return 1
    elapsed = result.duration_ms or int((time.monotonic() - started) * 1000)
    _out(f"Claude çalışıyor ✅ ({elapsed} ms, {result.num_turns or '?'} tur)")
    if result.credential_expires_at is not None:
        _out(f"Oturum bitişi: {result.credential_expires_at:%d.%m.%Y %H:%M}")
    if result.total_cost_usd is not None:
        _out(f"İstemci maliyet tahmini: ${result.total_cost_usd:.4f}")
    return 0


def cmd_test_claude(args: argparse.Namespace) -> int:
    """Run the claude test call and print the result."""
    return asyncio.run(_with_context(args, _test_claude))


# --------------------------------------------------------------------------- kaynak-tara


def _make_source(name: str, settings: Any) -> Any:
    from kelepir.sources.registry import build_source

    return build_source(name, settings)


async def _kaynak_tara(ctx: AppContext, args: argparse.Namespace) -> int:
    from kelepir.sources.base import run_source

    section = getattr(ctx.config.settings.sources, args.source, None)
    if section is not None and not section.enabled:
        _err(f"Uyarı: {args.source} ayarlarda kapalı; yine de bir kez taranıyor.")
    pipeline = ctx.pipeline
    if getattr(args, "fotografsiz", False) and pipeline is not None and hasattr(pipeline, "photos_enabled"):
        pipeline.photos_enabled = False  # type: ignore[attr-defined]
    source = _make_source(args.source, ctx.config.settings)
    process = getattr(pipeline, "process_raw_listings", None) if pipeline is not None else None
    baseline_seen = False

    async def sink(listings: list[Any]) -> Any:
        # Batches during the run: a long first crawl (up to 400 detail pages) is stored as it goes
        # and a URL counts as processed only after its listing was stored (sources/base.py).
        nonlocal baseline_seen
        baseline_seen = baseline_seen or any(rl.extra.get("baseline") for rl in listings)
        processed = await process(listings)  # type: ignore[misc]
        for message in getattr(processed, "messages", []) or []:
            _out(message)
        return processed

    result = await run_source(source, db=ctx.db, client=ctx.http, sink=sink if process is not None else None)
    note = " (ilk tarama = mevcut stok: sessiz karar, bildirim ve AI yok)" if result.baseline else ""
    rechecked = int(getattr(result, "rechecked", 0) or 0)
    _out(f"{args.source}: {result.discovered} ilan listelendi, {result.fetched} detay okundu"
         + (f", {rechecked} yeniden kontrol" if rechecked else "") + f"{note}.")
    if getattr(result, "initial", False) and not getattr(result, "initial_done", True):
        _out("Mevcut stok alınıyor; kalan stok sonraki taramalarda okunacak.")
    for error in result.errors:
        _err(f"⚠️ {error}")
    if result.listings:  # a run that returned its listings instead of using the sink
        if process is None:
            _out(f"{len(result.listings)} ilan bulundu; değerlendirme için işlem hattı henüz hazır değil.")
        else:
            await sink(list(result.listings))
    evaluate_stock = getattr(pipeline, "evaluate_stock", None) if pipeline is not None else None
    if evaluate_stock is not None and (result.baseline or getattr(result, "initial", False) or baseline_seen):
        summary = await evaluate_stock(source=args.source, progress=_progress_printer("Mevcut stok"))
        if summary.total:
            _out(summary.message())
    mark_removed = getattr(pipeline, "mark_removed_urls", None) if pipeline is not None else None
    gone = [*result.removed, *result.gone]
    if mark_removed is not None and gone:
        removed = await mark_removed(args.source, gone)
        if removed:
            _out(f"{len(removed)} ilan artık yayında değil (mevcut stoktan çıkarıldı).")
    listed = list(getattr(result, "listed_listing_ids", None) or [])
    if listed:  # still on sale: stays in the comps window and the stock
        from kelepir.db import repo

        await repo.touch_listings_seen(ctx.db, listed)
    apply_scope = getattr(pipeline, "apply_source_scope", None) if pipeline is not None else None
    if apply_scope is not None:  # U33: stored listings follow sources.<name>.makes / show_all
        scope = await apply_scope(source=args.source)
        if scope.get("changed"):
            _out(f"{scope['changed']} kayıtlı ilanın kapsamı ayara göre güncellendi.")
    await _wait_photos(pipeline)
    return 1 if result.errors and not result.fetched else 0


def _progress_printer(label: str) -> Callable[[int, int], None]:
    """Progress lines every ~5 % (at least every 25 listings) and at the end."""

    def report(done: int, total: int) -> None:
        step = max(1, min(25, total // 20 or 1))
        if done == total or done % step == 0:
            _out(f"{label}: {done}/{total} ilan…")

    return report


async def _wait_photos(pipeline: Any, *, scheduled: int = 0) -> None:
    """The CLI exits after the command: wait for the queued photo downloads (polite, one by one).
    ``scheduled``: listings whose photos this command queued (the message does not depend on how many
    downloads already finished in the background)."""
    drain = getattr(pipeline, "drain_photos", None) if pipeline is not None else None
    pending = int(getattr(pipeline, "photos_pending", 0) or 0) if pipeline is not None else 0
    pending = max(pending, scheduled)
    if drain is None or not pending:
        return
    _out(f"Fotoğraflar indiriliyor ({pending} ilan; site başına istekler arasında birkaç saniye beklenir)…")
    if not await drain(timeout=PHOTO_WAIT_S):
        _err("Fotoğrafların bir kısmı indirilemedi; panel açıkken eksikler sonradan tamamlanır.")


# --------------------------------------------------------------------------- stok-degerlendir


async def _hepsi(ctx: AppContext, args: argparse.Namespace) -> int:
    """``stok-degerlendir --hepsi``: every stored listing re-evaluated with the current rules, silently
    (no Telegram card, no automatic AI, no photo download); idempotent (unchanged verdicts get no new
    row); progress lines while it runs."""
    pipeline = ctx.pipeline
    reevaluate_all = getattr(pipeline, "reevaluate_all", None) if pipeline is not None else None
    if reevaluate_all is None:
        _err("İşlem hattı henüz hazır değil (entegrasyon adımı bekleniyor).")
        return 2
    if await _panel_running(ctx):
        _out("ℹ️ Panel çalışıyor; yeniden değerlendirme yine de bu pencerede yapılıyor (bildirim gönderilmez).")
    limit = args.limit if args.limit is None or args.limit > 0 else None
    scope = f" ({args.kaynak})" if args.kaynak else ""
    queue_ai = not getattr(args, "ai_yok", False)
    _out(f"Tüm ilanlar{scope} güncel kurallarla yeniden değerlendiriliyor (Telegram yok"
         + ("; AI kararı olmayanlar AI kuyruğuna alınıyor)…" if queue_ai else ", AI yok)…"))
    summary = await reevaluate_all(source=args.kaynak, limit=limit, progress=_progress_printer("Yeniden değerlendirilen"),
                                   queue_ai=queue_ai)
    _out(summary.message())
    return 1 if summary.errors and not (summary.saved + summary.unchanged) else 0


async def _stok_degerlendir(ctx: AppContext, args: argparse.Namespace) -> int:
    if getattr(args, "hepsi", False):
        return await _hepsi(ctx, args)
    pipeline = ctx.pipeline
    evaluate_stock = getattr(pipeline, "evaluate_stock", None) if pipeline is not None else None
    if evaluate_stock is None:
        _err("İşlem hattı henüz hazır değil (entegrasyon adımı bekleniyor).")
        return 2
    photos = not getattr(args, "fotografsiz", False)
    if not photos and hasattr(pipeline, "photos_enabled"):
        pipeline.photos_enabled = False  # type: ignore[union-attr]
    if await _panel_running(ctx):
        _out("ℹ️ Panel çalışıyor; değerlendirme yine de bu pencerede yapılıyor (bildirim gönderilmez).")
    limit = args.limit if args.limit is None or args.limit > 0 else None
    scope = f" ({args.kaynak})" if args.kaynak else ""
    _out(f"Mevcut stok{scope}: değerlendirilmemiş kurumsal ilanlar aranıyor…")
    summary = await evaluate_stock(source=args.kaynak, limit=limit, photos=photos,
                                   progress=_progress_printer("Değerlendirilen"))
    _out(summary.message())
    if summary.deep_jobs:
        # U24: the stock gets its AI decision too (lane A, after the new listings; at most the daily cap)
        _out(f"🤖 {summary.deep_jobs} ilan için yapay zekâ kararı kuyruğa alındı (sırayla; günde en çok "
             f"{ctx.config.settings.claude.caps.auto_daily_cap}).")
    if photos:
        missing = getattr(pipeline, "queue_missing_photos", None)
        if missing is not None:
            await missing()
        await _wait_photos(pipeline, scheduled=len(getattr(summary, "photo_listing_ids", []) or []))
    return 1 if summary.errors and not summary.evaluated else 0


def cmd_stok_degerlendir(args: argparse.Namespace) -> int:
    """Quiet quick verdicts for stored corporate listings without an evaluation ('Mevcut stok')."""
    return asyncio.run(_with_context(args, _stok_degerlendir))


def cmd_kaynak_tara(args: argparse.Namespace) -> int:
    """Run one corporate source now."""
    return asyncio.run(_with_context(args, _kaynak_tara))


def _apply_launcher_config() -> None:
    """Release 1.1: the data folder from ``kelepir-launcher.json`` in the app root when the
    environment has no ``KELEPIR_DATA_DIR`` (kelepir.ops.launcher; written by the installers and the
    wizard). Nothing happens when the file is missing (the owner's installs)."""
    from kelepir.config.loader import repo_root
    from kelepir.ops.launcher import apply_launcher_env

    try:
        apply_launcher_env(repo_root())
    except Exception:  # noqa: BLE001 - a broken launcher file must not stop the app
        logging.getLogger(__name__).warning("launcher file ignored", exc_info=True)


async def _kurulum(ctx: AppContext, args: argparse.Namespace) -> int:
    from kelepir.ui.wizard_cli import run_cli_wizard

    return await run_cli_wizard(ctx)


def cmd_kurulum(args: argparse.Namespace) -> int:
    """Terminal version of the first-run wizard (same questions as /kurulum)."""
    return asyncio.run(_with_context(args, _kurulum))


COMMANDS: dict[str, Callable[[argparse.Namespace], int]] = {
    "kurulum": cmd_kurulum,
    "panel": cmd_panel,
    "analiz": cmd_analiz,
    "tsb-import": cmd_tsb_import,
    "durum": cmd_durum,
    "test-claude": cmd_test_claude,
    "kaynak-tara": cmd_kaynak_tara,
    "stok-degerlendir": cmd_stok_degerlendir,
}


def main(argv: Sequence[str] | None = None, *, context_factory: ContextFactory | None = None) -> int:
    """Parse arguments and run the command; returns the process exit code.

    ``context_factory`` replaces ``kelepir.app.main.build_context`` (tests).
    """
    _configure_streams()
    arguments = list(argv) if argv is not None else sys.argv[1:]
    if not arguments:  # release 1.1: plain `python -m kelepir` starts the app (and the wizard on a new install)
        arguments = ["panel"]
    _apply_launcher_config()
    args = build_parser().parse_args(arguments)
    args.context_factory = context_factory
    handler = COMMANDS[args.command]
    _configure_logging()
    try:
        return handler(args)
    except NotImplementedError:
        print(f"'{args.command}' komutu henüz hazır değil (geliştirme sürüyor).", file=sys.stderr)
        return 2
    except KeyboardInterrupt:
        return 130
    except Exception as exc:
        from kelepir.core.errors import KelepirError

        if isinstance(exc, KelepirError):
            print(f"Hata: {exc}", file=sys.stderr)
            return 1
        raise
