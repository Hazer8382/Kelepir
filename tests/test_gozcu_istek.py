"""U29: links the user pastes (Telegram / panel) become Gözcü requests (decisions.md U29).

The server never requests sahibinden/arabam (ForbiddenHttp fails on any use): it writes
``<dosyalar>/gozcu/istekler.json``; the Gözcü's detail capture (``Kelepir isteği: <token>``) and its
``request_results`` come back through the normal pipeline. Real YAML config, temp data dir, Telegram
'configured' (items stay in the outbox, no bot runs).
"""

from __future__ import annotations

import json
import re
from datetime import timedelta
from pathlib import Path
from typing import Any

import httpx
import pytest
from helpers_ui import FakeSessions, make_ctx, telegram_secrets
from test_gozcu_pipeline import (  # noqa: F401 - fixtures gctx / caps
    ALL_ORIGINAL,
    URL_A,
    Captures,
    caps,
    detail_text,
    gctx,
)

from kelepir.app import istek as istek_app
from kelepir.app import scheduler as sched
from kelepir.config.settings import ResolvedPaths, Settings
from kelepir.core.context import AppContext
from kelepir.core.enums import Channel
from kelepir.core.models import RawInput
from kelepir.core.timeutil import now
from kelepir.db import repo
from kelepir.db.connection import Database
from kelepir.ingest.capture import parse_page_text
from kelepir.ingest.gozcu import parse_status
from kelepir.notify import istek
from kelepir.notify import verdicts as vv
from kelepir.notify.telegram_bot import TelegramBot
from kelepir.ui.app import create_app

NO_A = "1310352801"
ARABAM = "https://www.arabam.com/ilan/galeriden-satilik-renault-megane-1-3-tce-touch/temiz/45794801"
BASE = "http://127.0.0.1:8765"
CSRF_RE = re.compile(r'name="csrf" value="([^"]+)"')


# --------------------------------------------------------------------------- helpers


def _bot(ctx: AppContext, sessions: FakeSessions | None = None) -> TelegramBot:
    return TelegramBot(ctx, sessions=sessions or FakeSessions())


def _file(ctx: AppContext) -> dict[str, Any]:
    return json.loads(istek.request_file_path(ctx.config.paths.watch_dir).read_text(encoding="utf-8"))


def _request_detail(caps: Captures, token: str | None, *, price: str = "990.000 TL",
                    damage: list[str] | None = None) -> RawInput:
    """A Gözcü detail capture answering a request (extension 1.4: 'Kelepir isteği: <token>')."""
    raw = caps.detail(URL_A, NO_A, price=price, damage=damage)
    if token is None:
        return raw
    text = raw.text or ""
    text = text.replace("Gözcü detay: evet\n", f"Gözcü detay: evet\nKelepir isteği: {token}\n", 1)
    sayfa = next(p for p in raw.files if Path(p).name == "sayfa.txt")
    Path(sayfa).write_text(text, encoding="utf-8")
    return raw.model_copy(update={"text": text})


def _status(caps: Captures, results: list[dict[str, Any]]) -> RawInput:
    caps.at += timedelta(minutes=1)
    folder = caps.base / f"{caps.at:%Y%m%d-%H%M%S}_durum"
    folder.mkdir(parents=True)
    path = folder / "gozcu-durum.json"
    path.write_text(json.dumps({"format": "kelepir-gozcu/1", "captured_at": caps.at.isoformat(),
                                "tabs": [{"site": "sahibinden", "state": "izleniyor"}],
                                "request_results": results}), encoding="utf-8")
    return RawInput(files=[path], channel=Channel.WATCH_FOLDER, received_at=caps.at)


async def _outbox(ctx: AppContext, prefix: str = "istek:") -> list[dict[str, Any]]:
    rows = await ctx.db.fetchall("SELECT dedupe_key, kind, payload_json, listing_id FROM outbox "
                                 "WHERE dedupe_key LIKE ? ORDER BY id", (f"{prefix}%",))
    return [{**r, "payload": json.loads(r["payload_json"])} for r in rows]


async def _ask(ctx: AppContext, url: str = URL_A, message_id: int = 900) -> istek.GozcuRequest:
    replies = await _bot(ctx).handle_text(f"şuna bak {url}", message_id=message_id)
    assert [r.text for r in replies] == [istek.ACK_TEXT]
    requests = await istek.list_requests(ctx.db)
    return requests[0]


# --------------------------------------------------------------------------- links and the request file


def test_request_links_are_parsed_from_the_string_only() -> None:
    assert istek.request_link(URL_A) is not None and istek.request_link(URL_A).listing_id == NO_A  # type: ignore[union-attr]
    assert istek.request_link(ARABAM).listing_id == "45794801"  # type: ignore[union-attr]
    assert istek.request_link("https://www.renewturkiye.com/ilan/toyota-corolla-123") is None  # corporate
    assert istek.request_link("https://image5.shbdn.com/x/1.jpg") is None  # photo CDN
    assert istek.request_link("https://www.sahibinden.com/toyota-corolla-hybrid?sorting=date_desc") is None
    assert istek.request_link("https://www.sahibinden.com/") is None
    plain = istek.request_link("http://sahibinden.com/ilan/vasita-otomobil-x-1234567890/detay")
    assert plain is not None and plain.url.startswith("https://sahibinden.com/")  # the extension opens https only
    assert istek.request_link("https://www.borusannext.com/ilan/123456") is None
    assert [i.listing_id for i in istek.request_links(f"a {URL_A} b {URL_A}. c {ARABAM}")] == [NO_A, "45794801"]
    assert istek.parse_token("r12-3") == (12, 3) and istek.parse_token("x12-3") is None


async def test_telegram_link_creates_a_request_and_writes_the_file(gctx: AppContext) -> None:
    sessions = FakeSessions()
    bot = _bot(gctx, sessions)
    replies = await bot.handle_text(f"bu araba nasıl? sahibi 0532 123 45 67 {URL_A}", message_id=900)
    assert [(r.text, r.reply_to, r.keyboard) for r in replies] == [(istek.ACK_TEXT, 900, None)]
    assert "0532" not in replies[0].text  # KVKK: nothing of the message is echoed
    assert sessions.added == []  # no intake session
    [request] = await istek.list_requests(gctx.db)
    assert (request.site, request.listing_no, request.source, request.chat_id, request.message_id) == (
        "sahibinden", NO_A, "telegram", "5", 900)
    data = _file(gctx)
    assert data["format"] == "kelepir-istek/1" and data["generated_at"]
    assert data["requests"] == [{"token": f"r{request.id}-0", "site": "sahibinden", "listing_id": NO_A,
                                 "url": URL_A, "kind": "ilk"}]
    folder = istek.request_file_path(gctx.config.paths.watch_dir).parent
    assert folder == gctx.config.paths.watch_dir.parent / "gozcu"
    assert [p.name for p in folder.iterdir()] == ["istekler.json"]  # atomic: no temp file left
    # the same link again: the same request, a new 'ilk' token, replies go to the new message
    await bot.handle_text(URL_A, message_id=901)
    again = await istek.get_request(gctx.db, request.id)
    assert again is not None and again.rev == 1 and again.message_id == 901
    assert [r["token"] for r in _file(gctx)["requests"]] == [f"r{request.id}-1"]


async def test_link_only_message_gets_exactly_one_line(gctx: AppContext) -> None:
    """User requirement: no question, no checklist, no session prompt, no error - one line."""
    sessions = FakeSessions()
    replies = await _bot(gctx, sessions).handle_text(ARABAM, message_id=5)
    assert len(replies) == 1 and replies[0].text == "👁 Gözcü'ye gönderildi, inceleyince buraya yazacağım."
    assert replies[0].keyboard is None and sessions.added == []
    # a marketplace page that is no listing: one short note, still no session and no request
    other = await _bot(gctx, sessions).handle_text("https://www.sahibinden.com/toyota-corolla?a=1", message_id=6)
    assert len(other) == 1 and "ilan sayfası değil" in other[0].text and sessions.added == []
    assert len(await istek.list_requests(gctx.db)) == 1


async def test_write_is_atomic_and_lists_only_waiting_tokens(gctx: AppContext) -> None:
    request = await _ask(gctx)
    await istek.stop_request(gctx.db, request.id)
    await istek.write_request_file(gctx.db, gctx.config.paths.watch_dir)
    assert _file(gctx)["requests"] == []


# --------------------------------------------------------------------------- the Gözcü's answer


async def test_token_capture_is_matched_tracked_and_answered(gctx: AppContext, caps: Captures) -> None:
    request = await _ask(gctx)
    result = await gctx.pipeline.process_input(_request_detail(caps, request.token))  # type: ignore[union-attr]
    assert not result.errors
    listing = await repo.find_listing(gctx.db, "sahibinden", NO_A)
    assert listing is not None and listing.id is not None and listing.extra.get("user_sent")
    assert await repo.is_tracked(gctx.db, listing.id)
    done = await istek.get_request(gctx.db, request.id)
    assert done is not None and done.listing_id == listing.id and done.status == "degerlendirildi"
    assert not done.waiting and done.last_result == "ok" and done.next_followup_at is not None
    assert done.snapshot["price"] == 990_000
    # 2026-12-01: followed listings are re-opened every hour (gozcu.request_followup_h 1)
    assert timedelta(minutes=59) < done.next_followup_at - now() <= timedelta(hours=1, minutes=1)
    # 2026-12-01: the AI runs, so the answer waits for the AI card (one message per link) ...
    assert istek.pending_card_of(done) is not None and await _outbox(gctx) == []
    # ... and goes out as the rules' card when the AI has not answered in time
    assert await istek_app.send_late_cards(gctx, at=now() + timedelta(minutes=16)) == 1
    [item] = await _outbox(gctx)
    assert istek_app.AI_LATE_TR in item["payload"]["card"]
    assert item["dedupe_key"] == f"istek:{request.id}:0:karar" and item["kind"] == "verdict"
    payload = item["payload"]
    assert payload["reply_to_message_id"] == 900 and payload["buttons"] and item["listing_id"] == listing.id
    assert "Gözcü ilanı açıp inceledi" in payload["card"] and "Takipte" in payload["card"]
    assert _file(gctx)["requests"] == []  # answered: nothing to open
    # the evaluation's own card policy sent nothing besides the reply
    other = await gctx.db.fetchval("SELECT COUNT(*) FROM outbox WHERE dedupe_key LIKE 'verdict:%'")
    assert other == 0


async def test_capture_without_token_matches_by_site_and_number(gctx: AppContext, caps: Captures) -> None:
    request = await _ask(gctx)
    await gctx.pipeline.process_input(_request_detail(caps, None))  # type: ignore[union-attr]
    done = await istek.get_request(gctx.db, request.id)
    assert done is not None and done.listing_id is not None and done.status == "degerlendirildi"
    assert istek.pending_card_of(done) is not None  # the answer waits for the AI card


async def test_the_ai_card_is_the_one_answer_to_the_link(gctx: AppContext, caps: Captures) -> None:
    """2026-12-01: no rules card + AI card with the same facts: the AI card replies to the link."""
    from kelepir.core.enums import Stage
    from kelepir.notify import outbox as ob
    from kelepir.notify.templates import build_verdict

    request = await _ask(gctx)
    await gctx.pipeline.process_input(_request_detail(caps, request.token))  # type: ignore[union-attr]
    listing = await repo.find_listing(gctx.db, "sahibinden", NO_A)
    assert listing is not None and listing.id is not None
    evaluation = await repo.latest_evaluation(gctx.db, listing.id)
    assert evaluation is not None and evaluation.category is not None
    deep = evaluation.model_copy(update={"stage": Stage.DEEP})
    verdict = build_verdict(listing, deep, settings=gctx.config.settings)
    _id, created = await ob.enqueue_verdict(gctx.db, verdict, chat_id="5", settings=gctx.config.settings,
                                            listing=listing, evaluation=deep)
    assert created
    row = await gctx.db.fetchone("SELECT payload_json FROM outbox WHERE dedupe_key LIKE 'verdict:%:deep'")
    payload = json.loads(row["payload_json"])
    assert payload["reply_to_message_id"] == 900
    assert payload["card"].startswith("👁 <b>Gözcü ilanı açıp inceledi</b>") and "⭐ Takipte" in payload["card"]
    done = await istek.get_request(gctx.db, request.id)
    assert done is not None and istek.pending_card_of(done) is None
    assert await istek_app.send_late_cards(gctx, at=now() + timedelta(minutes=30)) == 0  # nothing left
    assert await _outbox(gctx) == []


async def test_hidden_car_still_gets_its_verdict_reply(gctx: AppContext, caps: Captures) -> None:
    request = await _ask(gctx)
    hood = [line.replace("Motor Kaputu: Orijinal", "Motor Kaputu: Değişmiş") for line in ALL_ORIGINAL]
    await gctx.pipeline.process_input(_request_detail(caps, request.token, damage=hood))  # type: ignore[union-attr]
    listing = await repo.find_listing(gctx.db, "sahibinden", NO_A)
    assert listing is not None and listing.id is not None
    evaluation = await repo.latest_evaluation(gctx.db, listing.id)
    assert evaluation is not None and (evaluation.category is None or vv.is_hidden(evaluation))
    assert vv.group_key(listing, evaluation) is None  # still never in the normal lists
    [item] = await _outbox(gctx)
    card = item["payload"]["card"]
    assert "ALINMAZ" in card and "Neden" in card and istek_app.AI_SKIPPED_TR in card
    assert item["payload"]["reply_to_message_id"] == 900
    jobs = await gctx.db.fetchval("SELECT COUNT(*) FROM job WHERE listing_id = ?", (listing.id,))
    assert jobs == 0  # the AI never sees a hidden car


async def test_ai_line_names_the_hourly_cap(gctx: AppContext, monkeypatch: pytest.MonkeyPatch) -> None:
    from kelepir.core.enums import Category
    from kelepir.core.models import Evaluation

    shown = Evaluation(category=Category.ARA)

    async def many(*_a: Any, **_k: Any) -> int:
        return 999

    assert await istek_app.ai_line(gctx, shown, None) is None
    assert await istek_app.ai_line(gctx, shown, 7) == istek_app.AI_RUNNING_TR
    monkeypatch.setattr(istek_app.repo, "count_jobs", many)
    cap = gctx.config.settings.claude.caps.user_hourly
    assert await istek_app.ai_line(gctx, shown, 7) == istek_app.AI_CAP_TR.format(cap=cap)
    assert await istek_app.ai_line(gctx, Evaluation(category=None), 7) == istek_app.AI_SKIPPED_TR


def test_page_token_and_status_results_parse() -> None:
    page = parse_page_text("URL: https://x.example/\nKelepir isteği: r4-2\n\n--- SAYFA METNİ ---\nx\n")
    assert page is not None and page.request_token == "r4-2"
    status = parse_status({"tabs": [], "request_results": [
        {"token": "r4-2", "result": "gone", "at": "2026-11-30T21:40:00+03:00", "landed_listing_id": 123},
        {"token": "bad", "result": "ok"}, {"token": "r5-0", "result": "weird"}]}, received_at=now())
    assert status is not None and [(r.token, r.result, r.landed_listing_id) for r in status.request_results] == [
        ("r4-2", "gone", "123")]


# --------------------------------------------------------------------------- request_results


async def test_request_results_gone_failed_no_tab(gctx: AppContext, caps: Captures) -> None:
    pipeline = gctx.pipeline
    gone = await _ask(gctx, URL_A, 901)
    failed = await _ask(gctx, ARABAM, 902)
    await pipeline.process_input(_status(caps, [  # type: ignore[union-attr]
        {"token": gone.token, "result": "gone", "at": caps.at.isoformat(), "landed_listing_id": None},
        {"token": failed.token, "result": "no_tab", "at": caps.at.isoformat(), "landed_listing_id": None}]))
    g = await istek.get_request(gctx.db, gone.id)
    f = await istek.get_request(gctx.db, failed.id)
    assert g is not None and g.status == "kaldirildi" and not g.follow and not g.waiting
    assert f is not None and f.status == "acilamadi" and not f.waiting and f.next_followup_at is not None
    notes = {r["dedupe_key"]: r["payload"] for r in await _outbox(gctx)}
    assert notes[f"istek:{gone.id}:0:gone"]["texts"] == [istek.GONE_TEXT]
    assert notes[f"istek:{gone.id}:0:gone"]["reply_to_message_id"] == 901
    assert "arabam sekmesi izlenmiyor" in notes[f"istek:{failed.id}:0:no_tab"]["texts"][0]
    # the same status file again changes nothing and sends nothing
    await pipeline.process_input(_status(caps, [{"token": gone.token, "result": "gone"}]))  # type: ignore[union-attr]
    assert len(await _outbox(gctx)) == 2
    assert _file(gctx)["requests"] == []
    # 'failed' of a stale token is ignored
    again = await _ask(gctx, ARABAM, 903)
    await pipeline.process_input(_status(caps, [{"token": failed.token, "result": "failed"}]))  # type: ignore[union-attr]
    current = await istek.get_request(gctx.db, again.id)
    assert current is not None and current.waiting


# --------------------------------------------------------------------------- follow-ups


async def test_followups_bump_the_token_and_report_only_changes(gctx: AppContext, caps: Captures) -> None:
    pipeline = gctx.pipeline
    request = await _ask(gctx)
    await pipeline.process_input(_request_detail(caps, request.token, price="1.050.000 TL"))  # type: ignore[union-attr]
    first = await istek.get_request(gctx.db, request.id)
    assert first is not None and first.next_followup_at is not None
    # not due yet: nothing happens
    assert (await istek_app.periodic(gctx, at=first.next_followup_at - timedelta(minutes=5)))["followups"] == 0
    assert _file(gctx)["requests"] == []
    due = first.next_followup_at + timedelta(minutes=1)
    assert (await sched.istek_job(gctx, at=due))["followups"] == 1
    bumped = await istek.get_request(gctx.db, request.id)
    assert bumped is not None and bumped.rev == 1 and bumped.kind_state == "takip"
    assert [(r["token"], r["kind"]) for r in _file(gctx)["requests"]] == [(f"r{request.id}-1", "takip")]
    listing_id = first.listing_id
    jobs_before = await gctx.db.fetchval("SELECT COUNT(*) FROM job WHERE listing_id = ?", (listing_id,))

    # unchanged follow-up: no note, no AI
    await pipeline.process_input(_request_detail(caps, bumped.token, price="1.050.000 TL"))  # type: ignore[union-attr]
    assert [r["dedupe_key"] for r in await _outbox(gctx)] == [f"istek:{request.id}:0:karar"]
    assert await gctx.db.fetchval("SELECT COUNT(*) FROM job WHERE listing_id = ?", (listing_id,)) == jobs_before

    # 1 % cheaper: a note, but no new AI run (< 2 %)
    await istek.update_request(gctx.db, request.id, next_followup_at=due)
    await istek_app.periodic(gctx, at=due + timedelta(minutes=1))
    second = await istek.get_request(gctx.db, request.id)
    assert second is not None and second.rev == 2
    await pipeline.process_input(_request_detail(caps, second.token, price="1.039.500 TL"))  # type: ignore[union-attr]
    notes = await _outbox(gctx)
    assert notes[-1]["dedupe_key"] == f"istek:{request.id}:2:degisim"
    assert "Fiyat düştü" in notes[-1]["payload"]["texts"][0] and notes[-1]["payload"]["reply_to_message_id"] == 900
    assert await gctx.db.fetchval("SELECT COUNT(*) FROM job WHERE listing_id = ?", (listing_id,)) == jobs_before

    # 5 % cheaper: a note and the AI again (lane U)
    await istek.update_request(gctx.db, request.id, next_followup_at=due)
    await istek_app.periodic(gctx, at=due + timedelta(minutes=2))
    third = await istek.get_request(gctx.db, request.id)
    assert third is not None
    await pipeline.process_input(_request_detail(caps, third.token, price="997.500 TL"))  # type: ignore[union-attr]
    assert (await _outbox(gctx))[-1]["dedupe_key"] == f"istek:{request.id}:3:degisim"
    evaluation = await repo.latest_evaluation(gctx.db, listing_id)  # type: ignore[arg-type]
    assert evaluation is not None and evaluation.category is not None and not vv.is_hidden(evaluation)
    assert await gctx.db.fetchval("SELECT COUNT(*) FROM job WHERE listing_id = ? AND lane = 'U'",
                                  (listing_id,)) > jobs_before


def test_change_detection_rules() -> None:
    old = {"price": 1_000_000, "verdict": "📞 ARA", "damage": "🎨 Boya: yok"}
    same = istek.compare(old, dict(old))
    assert not same.notify and not istek.needs_ai_again(same, price_pct=2.0)
    small = istek.compare(old, {**old, "price": 990_000})
    assert small.notify and not istek.needs_ai_again(small, price_pct=2.0)
    big = istek.compare(old, {**old, "price": 975_000})
    assert big.notify and istek.needs_ai_again(big, price_pct=2.0)
    damage = istek.compare(old, {**old, "damage": "🎨 Boya: sol ön kapı"})
    assert not damage.notify and istek.needs_ai_again(damage, price_pct=2.0)  # AI yes, note no
    verdict = istek.compare(old, {**old, "verdict": "ALINMAZ"})
    assert verdict.notify and "Karar değişti" in (istek.change_text(_listing(), verdict) or "")


def _listing() -> Any:
    from helpers_ui import make_listing

    return make_listing()


async def test_not_opened_note_is_sent_once(gctx: AppContext) -> None:
    request = await _ask(gctx)
    assert request.last_sent_at is not None
    assert (await istek_app.periodic(gctx, at=request.last_sent_at + timedelta(minutes=20)))["notes"] == 0
    assert (await istek_app.periodic(gctx, at=request.last_sent_at + timedelta(minutes=31)))["notes"] == 1
    assert (await istek_app.periodic(gctx, at=request.last_sent_at + timedelta(minutes=90)))["notes"] == 0
    [note] = await _outbox(gctx)
    assert note["payload"]["texts"] == [istek.NOT_OPENED_TEXT] and note["payload"]["reply_to_message_id"] == 900
    assert sched.build_scheduler(gctx).get_job("gozcu_requests") is not None


# --------------------------------------------------------------------------- Telegram commands


async def test_takip_and_birak_commands(gctx: AppContext, caps: Captures) -> None:
    request = await _ask(gctx)
    await gctx.pipeline.process_input(_request_detail(caps, request.token))  # type: ignore[union-attr]
    bot = _bot(gctx)
    [listing_reply] = await bot.handle_command("takip", [])
    assert f"No {request.id}" in listing_reply.text and "değerlendirildi" in listing_reply.text
    assert "/birak" in listing_reply.text
    [usage] = await bot.handle_command("birak", [])
    assert "Kullanım" in usage.text
    [unknown] = await bot.handle_command("birak", ["999"])
    assert "bulunamadı" in unknown.text
    [stopped] = await bot.handle_command("birak", [str(request.id)])
    assert "Takip bırakıldı" in stopped.text
    current = await istek.get_request(gctx.db, request.id)
    assert current is not None and not current.follow and not current.waiting
    assert current.listing_id is not None and not await repo.is_tracked(gctx.db, current.listing_id)
    # no follow-up any more
    assert (await istek_app.periodic(gctx, at=now() + timedelta(hours=10)))["followups"] == 0


# --------------------------------------------------------------------------- panel


async def test_panel_paste_box_with_csrf(db: Database, settings: Settings, paths: ResolvedPaths) -> None:
    ctx = make_ctx(db, settings, paths, secrets=telegram_secrets())
    transport = httpx.ASGITransport(app=create_app(ctx))
    async with httpx.AsyncClient(transport=transport, base_url=BASE, headers={"Origin": BASE}) as ac:
        page = (await ac.get("/takip")).text
        assert "Gözcü&#39;ye gönder" in page or "Gözcü'ye gönder" in page
        token = CSRF_RE.search(page).group(1)  # type: ignore[union-attr]
        assert (await ac.post("/takip/istek", data={"link": URL_A})).status_code == 403  # no CSRF
        bad = await ac.post("/takip/istek", data={"csrf": token, "link": "https://example.com/x"})
        assert bad.status_code == 303 and await istek.list_requests(db) == []
        ok = await ac.post("/takip/istek", data={"csrf": token, "link": URL_A})
        assert ok.status_code == 303
        [request] = await istek.list_requests(db)
        assert request.source == "panel" and request.listing_no == NO_A and request.message_id is None
        assert _file(ctx)["requests"][0]["token"] == request.token
        listed = (await ac.get("/takip")).text
        assert "Takibi bırak" in listed and NO_A in listed and "sırada" in listed
        stop = await ac.post(f"/takip/istek/{request.id}/birak", data={"csrf": token})
        assert stop.status_code == 303
        current = await istek.get_request(db, request.id)
        assert current is not None and not current.follow


# --------------------------------------------------------------------------- 2026-12-01: '⭐ Takibe al' on a card


async def test_card_follow_button_hands_the_listing_to_the_gozcu(gctx: AppContext, caps: Captures) -> None:
    await gctx.pipeline.process_input(caps.detail(URL_A, NO_A))  # type: ignore[union-attr]
    listing = await repo.find_listing(gctx.db, "sahibinden", NO_A)
    assert listing is not None and listing.id is not None
    bot = _bot(gctx)
    out = await bot.handle_callback(f"tk:{listing.id}", message_id=777)
    assert out.toast == "⭐ Takibe alındı" and out.keyboard is not None
    assert out.keyboard[-1] == [("✅ Takipte", f"tk:{listing.id}")]
    assert [r.reply_to for r in out.replies] == [777] and "Gözcü şimdi açıp bakacak" in out.replies[0].text
    assert await repo.is_tracked(gctx.db, listing.id)
    [request] = await istek.list_requests(gctx.db)
    assert (request.listing_id, request.message_id, request.follow) == (listing.id, 777, True)
    assert [(r["listing_id"], r["kind"]) for r in _file(gctx)["requests"]] == [(NO_A, "ilk")]
    # pressed again: no longer followed, nothing for the Gözcü to open
    off = await bot.handle_callback(f"tk:{listing.id}", message_id=777)
    assert off.toast == "Takipten çıkarıldı" and off.keyboard is not None
    assert off.keyboard[-1] == [("⭐ Takibe al", f"tk:{listing.id}")]
    assert not await repo.is_tracked(gctx.db, listing.id) and _file(gctx)["requests"] == []


def test_follow_reply_texts() -> None:
    from kelepir.notify.telegram_bot import is_follow_reply

    for text in ("takip et", "Takip et takip", "takibe al", "bunu takip et", "TAKİP", "izle", "takip edelim"):
        assert is_follow_reply(text), text
    for text in ("kaput orijinal, takip ederim", "tramer yok", "takip mesafesi kısa", "takip et ama önce ara"):
        assert not is_follow_reply(text), text


async def test_takip_et_reply_to_a_card_follows_instead_of_a_note(
    gctx: AppContext, caps: Captures, monkeypatch: pytest.MonkeyPatch,
) -> None:
    from kelepir.notify import telegram_bot as tb

    await gctx.pipeline.process_input(caps.detail(URL_A, NO_A))  # type: ignore[union-attr]
    listing = await repo.find_listing(gctx.db, "sahibinden", NO_A)
    assert listing is not None and listing.id is not None

    async def card_listing(_db: Any, message_id: int, chat_id: Any = None) -> int | None:
        return listing.id if message_id == 555 else None

    monkeypatch.setattr(tb.queries, "listing_for_message", card_listing)
    replies = await _bot(gctx).handle_text("takip et takip", message_id=556, reply_to_message_id=555)
    assert len(replies) == 1 and replies[0].text.startswith("⭐ Takibe alındı") and replies[0].reply_to == 555
    assert await repo.is_tracked(gctx.db, listing.id)
    notes = await gctx.db.fetchval("SELECT COUNT(*) FROM fact WHERE listing_id = ? AND source = 'user'", (listing.id,))
    assert notes == 0


# --------------------------------------------------------------------------- 2026-12-01: share links and www. links


async def test_share_and_www_links_go_to_the_gozcu(gctx: AppContext) -> None:
    from kelepir.net.http import is_forbidden_host

    assert is_forbidden_host("shbd.io") and is_forbidden_host("www.shbd.io")  # the server never follows them
    share = istek.request_link("https://shbd.io/s/AbC123")
    assert share is not None and share.listing_id is None and share.url == "https://shbd.io/s/AbC123"
    assert istek.request_link("https://shbd.io/") is None
    assert istek.request_link("https://shbd.io.evil.com/s/AbC123") is None
    bot = _bot(gctx)
    for n, text in enumerate(("bak shbd.io/s/AbC123", "www.sahibinden.com/ilan/vasita-otomobil-x-1300000999/detay",
                              "arabam.com/ilan/galeriden-satilik-x/y/45794801")):
        replies = await bot.handle_text(text, message_id=1000 + n)
        assert [r.text for r in replies] == [istek.ACK_TEXT], text
    got = sorted(((r.site, r.listing_no or "", r.url) for r in await istek.list_requests(gctx.db)))
    assert got == [
        ("arabam", "45794801", "https://arabam.com/ilan/galeriden-satilik-x/y/45794801"),
        ("sahibinden", "", "https://shbd.io/s/AbC123"),
        ("sahibinden", "1300000999", "https://www.sahibinden.com/ilan/vasita-otomobil-x-1300000999/detay"),
    ]
    assert {r["listing_id"] for r in _file(gctx)["requests"]} == {None, "1300000999", "45794801"}
