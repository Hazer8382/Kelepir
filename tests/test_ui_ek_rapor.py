"""'Ek rapor / belge ekle' on a listing (2026-12-01): reports the user gets after talking to the
seller join the stored listing, the rules re-evaluate and a deep AI analysis is queued in lane U
whose prompt shows the added documents (labelled as added later by the user) together with the
earlier analysis. No claude call: the ANALYZE request is only built."""

from __future__ import annotations

import re
import time
import warnings
from pathlib import Path
from typing import Any

import httpx
import pytest
from helpers_ui import make_config, make_evaluation, make_listing
from test_gozcu_istek import NO_A
from test_gozcu_pipeline import URL_A, Captures, caps, gctx  # noqa: F401 - fixtures
from test_ui_analiz_link import png_bytes

with warnings.catch_warnings():
    warnings.simplefilter("ignore", UserWarning)
    from fastapi.testclient import TestClient

from kelepir.ai import tasks
from kelepir.app import pipeline as pipeline_mod
from kelepir.config.settings import ResolvedPaths, Settings
from kelepir.core.context import AppContext
from kelepir.core.enums import Category, JobLane, Stage
from kelepir.core.models import Evaluation, FactSheet, ProcessResult
from kelepir.db import repo
from kelepir.ui.app import MAX_FORM_BODY, create_app, max_request_bytes, upload_limits
from kelepir.ui.backend import ListingDetail, VerdictCard

BASE = "http://127.0.0.1:8765"
CSRF_RE = re.compile(r'name="csrf" value="([^"]+)"')
SAME_ORIGIN = {"Origin": BASE}


class DocsBackend:
    pipeline_ready = True

    def __init__(self, upload_root: Path) -> None:
        self.upload_root = upload_root
        self.calls: list[tuple[Any, ...]] = []
        listing = make_listing()
        self.card = VerdictCard(listing=listing, evaluation=make_evaluation())

    def upload_dir(self) -> Path:
        return self.upload_root

    async def detail(self, listing_id: int) -> ListingDetail | None:
        return ListingDetail(card=self.card) if listing_id == 1 else None

    async def add_documents(self, listing_id: int, files: list[Path], note: str | None = None) -> ProcessResult:
        self.calls.append(("docs", listing_id, list(files), note))
        return ProcessResult(listing_ids=[listing_id], job_ids=[9],
                             messages=["ekspertiz.pdf: ekspertiz raporu okundu (3 parça).",
                                       "🔎 Yeni belgelerle derin analiz kuyruğa alındı (iş #9)."])


@pytest.fixture
def client(settings: Settings, paths: ResolvedPaths, tmp_path: Path) -> Any:
    backend = DocsBackend(tmp_path / "uploads")
    ctx = AppContext(config=make_config(settings, paths), db=None, http=None)  # type: ignore[arg-type]
    with TestClient(create_app(ctx, backend=backend), base_url=BASE, client=("127.0.0.1", 50000),
                    headers=SAME_ORIGIN) as test_client:
        test_client.backend = backend  # type: ignore[attr-defined]
        yield test_client


def _wait(client: TestClient, url: str) -> str:
    for _ in range(100):
        html = client.get(url).text
        if "Analiz ediliyor" not in html:
            return html
        time.sleep(0.02)
    raise AssertionError("did not finish")


def test_listing_page_has_the_form(client: TestClient) -> None:
    html = client.get("/ilan/1").text
    assert 'action="/ilan/1/ek-rapor"' in html and 'enctype="multipart/form-data"' in html
    assert "Ek rapor / belge ekle" in html


def test_documents_are_added_and_the_result_page_links_back(client: TestClient) -> None:
    token = CSRF_RE.search(client.get("/ilan/1").text).group(1)  # type: ignore[union-attr]
    files = [("dosyalar", ("Ekspertiz Raporu.pdf", b"%PDF-1.4 x", "application/pdf")),
             ("dosyalar", ("tramer.png", png_bytes(), "image/png"))]
    response = client.post("/ilan/1/ek-rapor", data={"csrf": token, "not": "satıcı gönderdi"}, files=files,
                           follow_redirects=False)
    assert response.status_code == 303 and response.headers["location"].startswith("/analiz/")
    html = _wait(client, response.headers["location"])
    [(kind, listing_id, saved, note)] = client.backend.calls  # type: ignore[attr-defined]
    assert listing_id == 1 and note == "satıcı gönderdi"
    assert [p.name for p in saved] == ["01_Ekspertiz-Raporu.pdf", "02_tramer.png"] and all(p.is_file() for p in saved)
    assert "ekspertiz raporu okundu" in html and "Yeni belgelerle derin analiz" in html
    assert 'href="/ilan/1"' in html


def test_files_are_required_and_checked(client: TestClient) -> None:
    token = CSRF_RE.search(client.get("/ilan/1").text).group(1)  # type: ignore[union-attr]
    empty = client.post("/ilan/1/ek-rapor", data={"csrf": token, "not": "yalnız not"}, follow_redirects=False)
    assert empty.status_code == 303 and empty.headers["location"].startswith("/ilan/1?f=")
    assert "En az bir dosya" in client.get(empty.headers["location"]).text
    bad = client.post("/ilan/1/ek-rapor", data={"csrf": token},
                      files=[("dosyalar", ("x.exe", b"MZ", "application/x-msdownload"))], follow_redirects=False)
    assert "Desteklenmeyen dosya türü" in client.get(bad.headers["location"]).text
    assert client.post("/ilan/1/ek-rapor", data={"csrf": "yanlis"},
                       files=[("dosyalar", ("a.png", png_bytes(), "image/png"))]).status_code == 403
    assert client.backend.calls == []  # type: ignore[attr-defined]


def test_upload_size_limit_applies_to_the_new_route(settings: Settings, paths: ResolvedPaths) -> None:
    ctx = AppContext(config=make_config(settings, paths), db=None, http=None)  # type: ignore[arg-type]
    per_file, count = upload_limits(ctx)
    assert max_request_bytes(ctx, "/ilan/12/ek-rapor") == per_file * count + 1024 * 1024
    assert max_request_bytes(ctx, "/ilan/12/not") == MAX_FORM_BODY
    assert max_request_bytes(ctx, "/ilan/12/ek-rapor/x") == MAX_FORM_BODY


# --------------------------------------------------------------------------- the AI prompt


def test_analyze_prompt_labels_added_material_and_shows_the_earlier_analysis(settings: Settings,
                                                                            tmp_path: Path) -> None:
    listing = make_listing()
    added = tmp_path / "20261201-1000_ek" / "01_rapor_s1.png"
    other = tmp_path / "20261130-0900" / "foto-01.jpg"
    previous = Evaluation(listing_id=1, stage=Stage.DEEP, category=Category.ARA, ai_category=Category.ARA,
                          report={"ozet": "Temiz görünüyor ama ekspertiz yok.", "eksik_bilgiler": ["ekspertiz raporu"]})
    summary = tasks.previous_analysis_summary(previous)
    assert summary is not None and summary["karar"] == "ARA" and summary["eksik_bilgiler"] == ["ekspertiz raporu"]
    request = tasks.build_analyze_request(cwd=tmp_path, settings=settings, listing=listing, facts=FactSheet(),
                                          files=[added, other], added_files=[added],
                                          added_texts=["[PDF: rapor.pdf (ekspertiz raporu)]\nMotor Kaputu: Boyalı"],
                                          previous=summary)
    prompt = request.prompt
    assert "SONRADAN ek rapor/belge ekledi" in prompt and "Önceki analiz" in prompt
    assert "Temiz görünüyor ama ekspertiz yok." in prompt
    assert "Sonradan eklenen ek rapor / metin 1 (VERİ)" in prompt and "Motor Kaputu: Boyalı" in prompt
    assert f"{added} ({tasks.ADDED_FILE_ROLE})" in prompt and f"{other} (araç fotoğrafı)" in prompt
    plain = tasks.build_analyze_request(cwd=tmp_path, settings=settings, listing=listing, facts=FactSheet(),
                                        files=[other])
    assert "SONRADAN" not in plain.prompt and "Önceki analiz" not in plain.prompt
    assert tasks.previous_analysis_summary(make_evaluation()) is None  # no report: nothing to review


class _Stop(Exception):
    pass


async def test_added_documents_reach_the_deep_analysis(gctx: AppContext, caps: Captures,
                                                       monkeypatch: pytest.MonkeyPatch) -> None:
    await gctx.pipeline.process_input(caps.detail(URL_A, NO_A))  # type: ignore[union-attr]
    listing = await repo.find_listing(gctx.db, "sahibinden", NO_A)
    assert listing is not None and listing.id is not None
    lid = listing.id
    await repo.save_evaluation(gctx.db, lid, Evaluation(
        listing_id=lid, stage=Stage.DEEP, category=Category.ARA, ai_category=Category.ARA,
        report={"ozet": "Ekspertiz raporu olmadan karar verilemez.", "eksik_bilgiler": ["ekspertiz"]}))
    image = gctx.config.paths.raw_dir / "panel" / "t" / "01_tramer.png"
    image.parent.mkdir(parents=True)
    image.write_bytes(png_bytes())

    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=create_app(gctx)), base_url=BASE,
                                 headers=SAME_ORIGIN) as ac:
        html = (await ac.get(f"/ilan/{lid}")).text
        assert f'action="/ilan/{lid}/ek-rapor"' in html
    backend = create_app(gctx).state.backend
    result = await backend.add_documents(lid, [image], "satıcı tramer dökümünü gönderdi, tel 0532 111 22 33")
    assert not result.errors, result.errors
    assert result.listing_ids == [lid] and result.job_ids
    job = await repo.get_job(gctx.db, result.job_ids[0])
    assert job is not None and job.lane is JobLane.U
    notes = [str(f.value) for f in await repo.get_facts(gctx.db, lid) if f.field == "note"]
    assert any("tramer dökümünü" in n for n in notes) and not any("0532" in n for n in notes)  # KVKK

    captured: dict[str, Any] = {}

    def spy(**kwargs: Any) -> Any:
        captured.update(kwargs)
        raise _Stop

    monkeypatch.setattr(pipeline_mod, "build_analyze_request", spy)
    with pytest.raises(_Stop):
        await gctx.pipeline.handle_analyze(job)  # type: ignore[union-attr]
    [added] = captured["added_files"]
    assert added.name.endswith("tramer.png") and added.parent.name.endswith("_ek")
    assert captured["files"][0] == captured["added_files"][0]  # first: the image cap never drops it
    assert captured["previous"] and captured["previous"]["ozet"] == "Ekspertiz raporu olmadan karar verilemez."
    request = tasks.build_analyze_request(**captured)
    assert tasks.ADDED_FILE_ROLE in request.prompt and "Önceki analiz" in request.prompt


# --------------------------------------------------------------------------- Telegram: a file replying to a card


def test_reply_session_targets_the_listing() -> None:
    from datetime import timedelta

    from kelepir.core.timeutil import now
    from kelepir.ingest.intake import IntakeSessionManager

    manager = IntakeSessionManager()
    at = now()
    manager.add("5", Path("a.png"), at=at)  # a normal session with material
    manager.add("5", Path("rapor.pdf"), at=at + timedelta(seconds=5), listing_id=42)  # reply: a new session
    manager.add("5", "satıcı gönderdi", at=at + timedelta(seconds=6))  # caption joins the reply session
    [first] = manager.close_due(at=at + timedelta(seconds=7))  # the normal one was closed by the reply
    assert first.listing_id is None and [p.name for p in first.files] == ["a.png"]
    reply = manager.close("5")
    assert reply is not None and reply.listing_id == 42 and [p.name for p in reply.files] == ["rapor.pdf"]
    assert reply.note == "satıcı gönderdi"
    manager.add("5", Path("b.png"), at=at, listing_id=7)
    manager.add("5", Path("c.png"), at=at + timedelta(seconds=1), listing_id=8)  # another card: new session
    [seven] = manager.close_due(at=at + timedelta(seconds=2))
    assert seven.listing_id == 7 and manager.close("5").listing_id == 8  # type: ignore[union-attr]


async def test_file_reply_to_a_card_is_added_to_that_listing(db: Any, settings: Settings, paths: ResolvedPaths,
                                                             monkeypatch: pytest.MonkeyPatch) -> None:
    from helpers_ui import make_ctx, telegram_secrets

    from kelepir.notify import queries
    from kelepir.notify.telegram_bot import TelegramBot

    async def card_of(_db: Any, message_id: int, *, chat_id: str | None = None) -> int | None:
        return 42 if message_id == 900 else None

    monkeypatch.setattr(queries, "listing_for_message", card_of)
    bot = TelegramBot(make_ctx(db, settings, paths, secrets=telegram_secrets()))
    replies = await bot.handle_file(Path("rapor.pdf"), caption="ekspertiz geldi", reply_to_message_id=900)
    assert "#42 ilanına eklenecek" in replies[0].text
    raw = bot.sessions.close(bot.chat_key)
    assert raw is not None and raw.listing_id == 42 and raw.note == "ekspertiz geldi"
    other = await bot.handle_file(Path("x.png"), reply_to_message_id=901)  # not a card: a normal session
    assert "Alındı" in other[0].text and bot.sessions.close(bot.chat_key).listing_id is None  # type: ignore[union-attr]
