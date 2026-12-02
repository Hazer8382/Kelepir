"""'Yeni analiz' rework (2026-12-01): one link field + an optional documents area.

A sahibinden/arabam link goes to the Gözcü like in Telegram (U29; the server never opens it) and
the documents sent with it join the same listing (attached when the Gözcü's capture arrives, or at
once when the listing is already stored); corporate links and documents without a link keep the
old path; without the Gözcü request feature the old behaviour and hint stay."""

from __future__ import annotations

import asyncio
import io
import re
import time
import warnings
from pathlib import Path
from typing import Any

import httpx
import pytest
from helpers_ui import make_config, make_listing
from PIL import Image
from test_gozcu_istek import NO_A, _request_detail
from test_gozcu_pipeline import URL_A, Captures, caps, gctx  # noqa: F401 - fixtures

with warnings.catch_warnings():
    warnings.simplefilter("ignore", UserWarning)
    from fastapi.testclient import TestClient

from kelepir.config.settings import ResolvedPaths, Settings
from kelepir.core.context import AppContext
from kelepir.core.enums import FactField, JobLane
from kelepir.core.models import ProcessResult, RawInput
from kelepir.db import repo
from kelepir.notify import istek, istek_belgeler
from kelepir.ui.app import create_app
from kelepir.ui.backend import IstekStatus, LinkAnalysis, ListingDetail, VerdictCard

BASE = "http://127.0.0.1:8765"
CSRF_RE = re.compile(r'name="csrf" value="([^"]+)"')
LOCAL_CLIENT = ("127.0.0.1", 50000)
SAME_ORIGIN = {"Origin": BASE}
RENEW = "https://www.renewturkiye.com/ilan/toyota-corolla-1-8-hybrid-123"


def png_bytes(size: tuple[int, int] = (640, 480)) -> bytes:
    out = io.BytesIO()
    Image.new("RGB", size, "gray").save(out, format="PNG")
    return out.getvalue()


# --------------------------------------------------------------------------- fake backend


class LinkBackend:
    """Panel backend stand-in with the Gözcü request feature (``with_istek=False``: without it)."""

    pipeline_ready = True

    def __init__(self, upload_root: Path, *, with_istek: bool = True) -> None:
        self.upload_root = upload_root
        self.calls: list[tuple[Any, ...]] = []
        self.status = IstekStatus(request=istek.GozcuRequest(id=7, site="sahibinden", listing_no=NO_A, url=URL_A,
                                                             source="panel"), waiting_files=1, waiting_text=True)
        if not with_istek:
            self.link_analysis = None  # type: ignore[assignment]

    def upload_dir(self) -> Path:
        return self.upload_root

    async def link_analysis(self, url: str, *, files: Any = (), text: str | None = None) -> LinkAnalysis:
        self.calls.append(("link", url, list(files), text))
        return LinkAnalysis(request_id=7, created=True, waiting_files=len(files),
                            result=ProcessResult(messages=["👁 Gözcü'ye gönderildi (No 7)"]))

    async def istek_status(self, request_id: int) -> IstekStatus | None:
        self.calls.append(("status", request_id))
        return self.status if request_id == 7 else None

    async def process_input(self, raw: RawInput) -> ProcessResult:
        self.calls.append(("process", raw))
        return ProcessResult(messages=["Hızlı karar hazır"])

    async def detail(self, listing_id: int) -> ListingDetail | None:
        return ListingDetail(card=VerdictCard(listing=make_listing(id=listing_id), evaluation=None))


@pytest.fixture
def backend(tmp_path: Path) -> LinkBackend:
    return LinkBackend(tmp_path / "uploads")


def _client(settings: Settings, paths: ResolvedPaths, backend: Any) -> TestClient:
    ctx = AppContext(config=make_config(settings, paths), db=None, http=None)  # type: ignore[arg-type]
    return TestClient(create_app(ctx, backend=backend), base_url=BASE, client=LOCAL_CLIENT, headers=SAME_ORIGIN)


def _token(client: TestClient) -> str:
    match = CSRF_RE.search(client.get("/analiz").text)
    assert match
    return match.group(1)


def _wait(client: TestClient, url: str) -> str:
    for _ in range(100):
        html = client.get(url).text
        if "Analiz ediliyor" not in html:
            return html
        time.sleep(0.02)
    raise AssertionError("analysis did not finish")


def _flash(client: TestClient, response: httpx.Response) -> str:
    assert response.status_code == 303, response.text[:300]
    page = client.get(response.headers["location"]).text
    match = re.search(r'<div class="flash flash-(\w+)" role="status">(.*?)</div>', page, re.S)
    assert match, "no flash"
    return f"{match.group(1)}:{match.group(2)}"


def test_form_has_one_link_field_and_an_optional_documents_area(settings: Settings, paths: ResolvedPaths,
                                                                backend: LinkBackend) -> None:
    with _client(settings, paths, backend) as client:
        html = client.get("/analiz").text
    assert 'name="link"' in html and 'name="linkler"' not in html
    assert "İsteğe bağlı" in html and 'name="dosyalar"' in html and 'name="metin"' in html
    assert html.index('name="link"') < html.index('name="dosyalar"') < html.index('name="metin"')
    assert "Gözcü" in html and "yalnız ilan numarası okunur" not in html


def test_link_only_goes_to_the_gozcu_and_the_result_page_follows_the_request(
        settings: Settings, paths: ResolvedPaths, backend: LinkBackend) -> None:
    with _client(settings, paths, backend) as client:
        response = client.post("/analiz", data={"csrf": _token(client), "link": f"  {URL_A} "}, follow_redirects=False)
        assert response.status_code == 303 and response.headers["location"].startswith("/analiz/")
        html = _wait(client, response.headers["location"])
    assert backend.calls[0] == ("link", URL_A, [], None)
    assert not [c for c in backend.calls if c[0] == "process"]
    assert "Gözcü&#39;ye gönderildi (No 7)" in html or "Gözcü'ye gönderildi (No 7)" in html
    assert "Gözcü isteği No 7" in html and "sırada" in html
    assert "1 belge + not" in html  # documents waiting for the capture
    assert 'http-equiv="refresh" content="10"' in html  # keeps refreshing while the Gözcü has not answered
    backend.status.request.waiting = False
    backend.status.request.status = "degerlendirildi"
    backend.status.listing_id, backend.status.verdict = 42, "✅ ALINIR"
    backend.status.waiting_files, backend.status.waiting_text = 0, False
    with _client(settings, paths, backend) as client:  # a new app: the task registry is per app
        response = client.post("/analiz", data={"csrf": _token(client), "link": URL_A}, follow_redirects=False)
        done = _wait(client, response.headers["location"])
    assert 'http-equiv="refresh"' not in done and "/ilan/42" in done and "✅ ALINIR" in done


def test_link_with_documents_and_text_is_one_query(settings: Settings, paths: ResolvedPaths,
                                                   backend: LinkBackend) -> None:
    files = [("dosyalar", ("ekspertiz raporu.pdf", b"%PDF-1.4 test", "application/pdf")),
             ("dosyalar", ("foto.png", png_bytes(), "image/png"))]
    with _client(settings, paths, backend) as client:
        response = client.post("/analiz", data={"csrf": _token(client), "link": URL_A, "metin": "kaput orijinal"},
                               files=files, follow_redirects=False)
        _wait(client, response.headers["location"])
    [(kind, url, saved, text)] = [c for c in backend.calls if c[0] == "link"]
    assert url == URL_A and text == "kaput orijinal"
    assert [p.name for p in saved] == ["01_ekspertiz-raporu.pdf", "02_foto.png"]
    assert all(p.is_file() and p.is_relative_to(backend.upload_root) for p in saved)


def test_corporate_link_and_documents_without_a_link_keep_the_old_path(settings: Settings, paths: ResolvedPaths,
                                                                      backend: LinkBackend) -> None:
    with _client(settings, paths, backend) as client:
        token = _token(client)
        first = client.post("/analiz", data={"csrf": token, "link": RENEW}, follow_redirects=False)
        _wait(client, first.headers["location"])
        second = client.post("/analiz", data={"csrf": token, "metin": "Corolla 2020 temiz"},
                             files=[("dosyalar", ("ekran.png", png_bytes(), "image/png"))], follow_redirects=False)
        _wait(client, second.headers["location"])
    raws = [c[1] for c in backend.calls if c[0] == "process"]
    assert raws[0].links == [RENEW] and not raws[0].files
    assert raws[1].links == [] and raws[1].text == "Corolla 2020 temiz" and len(raws[1].files) == 1
    assert not [c for c in backend.calls if c[0] == "link"]


def test_bad_links_are_refused(settings: Settings, paths: ResolvedPaths, backend: LinkBackend) -> None:
    with _client(settings, paths, backend) as client:
        token = _token(client)

        def post(**data: str) -> httpx.Response:
            return client.post("/analiz", data={"csrf": token, **data}, follow_redirects=False)

        assert "ilan sayfası değil" in _flash(client, post(link="https://www.sahibinden.com/toyota-corolla?a=1"))
        assert "Tek bir ilan linki" in _flash(client, post(link=f"{URL_A} {RENEW}"))
        assert "Link anlaşılamadı" in _flash(client, post(link="bir araba"))
        assert "tek başına" in _flash(client, post(link=URL_A, linkler=RENEW))
        assert _flash(client, post(link="  ")) == "error:Dosya, metin veya link ekleyin."
    assert not [c for c in backend.calls if c[0] in ("link", "process")]


def test_without_the_gozcu_feature_the_link_is_number_parsed_as_before(
        settings: Settings, paths: ResolvedPaths, tmp_path: Path) -> None:
    backend = LinkBackend(tmp_path / "uploads", with_istek=False)
    with _client(settings, paths, backend) as client:
        html = client.get("/analiz").text
        assert "yalnız ilan numarası okunur" in html
        response = client.post("/analiz", data={"csrf": _token(client), "link": URL_A}, follow_redirects=False)
        _wait(client, response.headers["location"])
    [raw] = [c[1] for c in backend.calls if c[0] == "process"]
    assert raw.links == [URL_A]


# --------------------------------------------------------------------------- real backend + pipeline


async def _result(ac: httpx.AsyncClient, location: str) -> str:
    for _ in range(200):
        html = (await ac.get(location)).text
        if "Analiz ediliyor" not in html:
            return html
        await asyncio.sleep(0.05)
    raise AssertionError("analysis did not finish")


async def test_documents_wait_for_the_capture_and_join_the_same_evaluation(gctx: AppContext,
                                                                           caps: Captures) -> None:
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=create_app(gctx)), base_url=BASE,
                                 headers=SAME_ORIGIN) as ac:
        token = CSRF_RE.search((await ac.get("/analiz")).text).group(1)  # type: ignore[union-attr]
        response = await ac.post("/analiz", data={"csrf": token, "link": URL_A,
                                                  "metin": "Satıcı: kaput orijinal, tel 0532 123 45 67"},
                                 files=[("dosyalar", ("ekran.png", png_bytes(), "image/png"))])
        assert response.status_code == 303
        html = await _result(ac, response.headers["location"])
        assert "Gözcü isteği No" in html and "1 belge + not" in html
    [request] = await istek.list_requests(gctx.db)
    assert request.source == "panel" and request.listing_no == NO_A and request.waiting
    assert await repo.find_listing(gctx.db, "sahibinden", NO_A) is None  # nothing fetched, nothing made up
    pending = await istek_belgeler.get(gctx.db, request.id)
    assert pending is not None and len(pending.files) == 1 and "0532" not in (pending.text or "")  # KVKK

    result = await gctx.pipeline.process_input(_request_detail(caps, request.token))  # type: ignore[union-attr]
    assert not result.errors, result.errors
    assert any("İstekle gönderilen" in m for m in result.messages)
    listing = await repo.find_listing(gctx.db, "sahibinden", NO_A)
    assert listing is not None and listing.id is not None
    attachments = await repo.list_attachments(gctx.db, listing.id)
    added = [a for a in attachments if "_ek/" in str(a["path"]).replace("\\", "/")]
    assert added and any(str(a["path"]).endswith(".png") for a in added)
    notes = [f for f in await repo.get_facts(gctx.db, listing.id) if f.field == FactField.NOTE.value]
    assert notes and all("0532" not in str(f.value) for f in notes)
    jobs = await gctx.db.fetchall("SELECT lane FROM job WHERE listing_id = ? AND kind = 'analyze'", (listing.id,))
    assert [j["lane"] for j in jobs] == [JobLane.U.value]  # one AI run, after the documents joined
    assert await istek_belgeler.get(gctx.db, request.id) is None
    done = await istek.get_request(gctx.db, request.id)
    assert done is not None and done.listing_id == listing.id and istek.pending_card_of(done) is not None
    material = await gctx.pipeline._material(listing)  # type: ignore[union-attr]
    assert material.added_files and material.files[0] == material.added_files[0]


async def test_documents_for_a_stored_listing_are_attached_at_once(gctx: AppContext, caps: Captures) -> None:
    await gctx.pipeline.process_input(caps.detail(URL_A, NO_A))  # type: ignore[union-attr]
    listing = await repo.find_listing(gctx.db, "sahibinden", NO_A)
    assert listing is not None and listing.id is not None
    before = await gctx.db.fetchval("SELECT COUNT(*) FROM job WHERE listing_id = ?", (listing.id,))
    image = gctx.config.paths.raw_dir / "panel" / "t" / "01_foto.png"
    image.parent.mkdir(parents=True)
    image.write_bytes(png_bytes())
    backend = create_app(gctx).state.backend
    out = await backend.link_analysis(URL_A, files=[image], text="tramer yok")
    assert out.listing_id == listing.id and out.waiting_files == 0
    assert any("kayıtlı ilana" in m for m in out.result.messages)
    assert await istek_belgeler.get(gctx.db, out.request_id) is None
    paths = [str(a["path"]).replace("\\", "/") for a in await repo.list_attachments(gctx.db, listing.id)]
    assert any("_ek/" in p for p in paths)
    after = await gctx.db.fetchval("SELECT COUNT(*) FROM job WHERE listing_id = ?", (listing.id,))
    assert after == before  # the AI waits for the Gözcü's fresh read (one run for everything)
    status = await backend.istek_status(out.request_id)
    assert status is not None and status.listing_id == listing.id
