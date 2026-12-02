"""Web panel: pages, CSRF/Host protection, escaping, uploads and background analyses (fake
backend through FastAPI's TestClient), plus the real PanelBackend on a temporary database."""

from __future__ import annotations

import re
import time
import warnings
from pathlib import Path
from typing import Any

import httpx
import pytest
from helpers_ui import FakePipeline, make_config, make_ctx, make_evaluation, make_listing, seed_listing

with warnings.catch_warnings():
    # Starlette 1.x warns (UserWarning) that its TestClient prefers the 'httpx2' package; plain
    # httpx works and adding a dependency only for this is not worth it.
    warnings.simplefilter("ignore", UserWarning)
    from fastapi.testclient import TestClient

from kelepir.config.settings import ResolvedPaths, Settings
from kelepir.core.context import AppContext
from kelepir.core.enums import (
    CallStatus,
    Category,
    FactSource,
    FilterStep,
    OutcomeKind,
    Part,
    PartStatus,
)
from kelepir.core.errors import NotReadyError
from kelepir.core.models import Fact, FilterResult, ProcessResult, Question, RawInput, Reason
from kelepir.core.timeutil import now
from kelepir.db import repo
from kelepir.db.connection import Database
from kelepir.notify.queries import ListFilter
from kelepir.notify.templates import build_verdict
from kelepir.ops.health import HealthItem, HealthReport, StatusSnapshot
from kelepir.ui.app import create_app
from kelepir.ui.backend import ListingDetail, PanelPage, SettingsView, VerdictCard, set_yaml_section_values

BASE = "http://127.0.0.1:8765"
CSRF_RE = re.compile(r'name="csrf" value="([^"]+)"')
LOCAL_CLIENT = ("127.0.0.1", 50000)  # the panel only answers this PC (TestClient default is 'testclient')
SAME_ORIGIN = {"Origin": BASE}  # browsers send it on the panel's own form posts


# --------------------------------------------------------------------------- fake backend


class FakeBackend:
    pipeline_ready = True

    def __init__(self, settings: Settings, upload_root: Path) -> None:
        self.calls: list[tuple[Any, ...]] = []
        listing = make_listing(model="<script>alert(1)</script>", engine_text="Hybrid", url="javascript:alert(2)")
        evaluation = make_evaluation(questions=[Question(code="tramer", text="Tramer kaydı ne kadar?")])
        self.card = VerdictCard(listing=listing, evaluation=evaluation,
                                verdict=build_verdict(listing, evaluation, settings=settings))
        filtered = make_evaluation(category=None, filter_result=FilterResult.fail(
            FilterStep.F2, [Reason(code="band", message="nakit fiyat bant dışında")]))
        self.filtered_card = VerdictCard(listing=make_listing(id=2, model="Passat"), evaluation=filtered)
        self.upload_root = upload_root
        self.process_result = ProcessResult(listing_ids=[1], messages=["Hızlı karar hazır"])
        self.process_error: Exception | None = None
        self.attachment: Path | None = None
        self.health_ok = True

    async def panel_page(self, flt: ListFilter, *, page: int = 1) -> PanelPage:
        self.calls.append(("cards", flt.categories[0] if flt.categories else None))
        self.calls.append(("panel", flt, page))
        return PanelPage(cards=[self.card], counts={Category.ALINIR: 1}, total=1, page=1, pages=1)

    async def call_cards(self, *, include_eliminated: bool = False) -> list[VerdictCard]:
        self.calls.append(("call_cards", include_eliminated))
        return [self.card]

    async def tracked_cards(self) -> list[VerdictCard]:
        return [self.card]

    async def rejected_cards(self, *, days: int = 7) -> tuple[list[VerdictCard], dict[FilterStep, int]]:
        self.calls.append(("rejected", days))
        return [self.filtered_card], {FilterStep.F2: 1}

    async def detail(self, listing_id: int) -> ListingDetail | None:
        if listing_id != 1:
            return None
        return ListingDetail(card=self.card, evaluations=[self.card.evaluation], facts=[
            Fact.damage(Part.HOOD, PartStatus.ORIGINAL, source=FactSource.SELLER_PHONE, evidence="telefon")])

    async def health(self) -> HealthReport:
        return HealthReport(ok=self.health_ok, items=[HealthItem(name="Veritabanı", status="ok", critical=True)],
                            snapshot=StatusSnapshot(generated_at=now()))

    async def settings_view(self) -> SettingsView:
        return SettingsView(preset="normal", presets={"az": 4, "normal": 8, "cok": 15},
                            sources=[("renew", True), ("toyota", False)], overrides={"x.y": 1},
                            telegram_enabled=False, telegram_configured=False, telegram_chat_id=None,
                            telegram_running=False, secrets_path="data/secrets.yaml")

    async def attachment_file(self, attachment_id: int) -> Path | None:
        return self.attachment if attachment_id == 5 else None

    def upload_dir(self) -> Path:
        return self.upload_root

    async def process_input(self, raw: RawInput) -> ProcessResult:
        self.calls.append(("process", raw))
        if self.process_error is not None:
            raise self.process_error
        return self.process_result

    async def set_tracked(self, listing_id: int, tracked: bool) -> None:
        self.calls.append(("track", listing_id, tracked))

    async def skip(self, listing_id: int, reason: str, note: str | None = None) -> str:
        self.calls.append(("skip", listing_id, reason, note))
        return "pahalı"

    async def outcome(self, listing_id: int, outcome: OutcomeKind, note: str | None = None) -> None:
        self.calls.append(("outcome", listing_id, outcome, note))

    async def set_call_status(self, listing_id: int, status: CallStatus, note: str | None = None) -> None:
        self.calls.append(("call", listing_id, status, note))

    async def request_deep(self, listing_id: int) -> str:
        self.calls.append(("deep", listing_id))
        return "Derin analiz kuyruğa alındı (iş #7)."

    async def add_note(self, listing_id: int, text: str) -> str:
        self.calls.append(("note", listing_id, text))
        return "Not kaydedildi. ARA → ✅ ALINIR"

    async def set_preset(self, preset: str) -> list[str]:
        self.calls.append(("preset", preset))
        return [] if preset in ("az", "normal", "cok") else [f"{preset}: bilinmeyen ön ayar"]

    async def set_source(self, name: str, enabled: bool) -> list[str]:
        self.calls.append(("source", name, enabled))
        return []

    async def reset_override(self, key: str) -> list[str]:
        self.calls.append(("reset", key))
        return []

    async def save_telegram(self, *, token: str | None, chat_id: int | None, enabled: bool) -> list[str]:
        self.calls.append(("telegram", token, chat_id, enabled))
        return []

    async def telegram_test(self) -> tuple[bool, str]:
        return False, "Test mesajı gönderilemedi: token yok"


@pytest.fixture
def fake(settings: Settings, tmp_path: Path) -> FakeBackend:
    return FakeBackend(settings, tmp_path / "uploads")


@pytest.fixture
def client(settings: Settings, paths: ResolvedPaths, fake: FakeBackend) -> TestClient:
    ctx = AppContext(config=make_config(settings, paths), db=None, http=None)  # type: ignore[arg-type]
    with TestClient(create_app(ctx, backend=fake), base_url=BASE, client=LOCAL_CLIENT,
                    headers=SAME_ORIGIN) as test_client:
        yield test_client


def csrf_of(client: TestClient, url: str = "/") -> str:
    match = CSRF_RE.search(client.get(url).text)
    assert match, "no csrf token on page"
    return match.group(1)


def flash_after(client: TestClient, response: httpx.Response) -> str:
    assert response.status_code == 303, response.text[:300]
    page = client.get(response.headers["location"])
    match = re.search(r'<div class="flash flash-(\w+)" role="status">(.*?)</div>', page.text, re.S)
    assert match, "no flash message"
    return f"{match.group(1)}:{match.group(2)}"


# --------------------------------------------------------------------------- pages


@pytest.mark.parametrize(
    ("url", "needle"),
    [("/", "Son kararlar"), ("/ilan/1", "Not ekle"), ("/analiz", "Yeni analiz"), ("/aranacaklar", "Aranacaklar"),
     ("/takip", "Takip"), ("/elenenler", "nakit fiyat bant dışında"), ("/durum", "Her şey çalışıyor"),
     ("/ayarlar", "Bildirim ön ayarı")],
)
def test_pages_render(client: TestClient, url: str, needle: str) -> None:
    response = client.get(url)
    assert response.status_code == 200
    assert needle in response.text
    assert 'lang="tr"' in response.text


def test_panel_shows_badges_and_escapes_external_text(client: TestClient) -> None:
    html = client.get("/").text
    assert 'class="badge badge-alinir">✅ ALINIR</span>' in html
    assert "<script>alert(1)</script>" not in html and "&lt;script&gt;alert(1)&lt;/script&gt;" in html
    assert "HEMEN ARA" in html


def test_detail_page_content_and_no_javascript_links(client: TestClient) -> None:
    html = client.get("/ilan/1").text
    assert "motor kaputu orijinal" in html and "satıcı, telefon" in html
    assert "Tramer kaydı ne kadar?" in html
    assert "javascript:alert(2)" not in html  # non-http URLs are never rendered as links
    assert "<script" not in html.replace("&lt;script", "")


def test_category_filter_is_passed_to_backend(client: TestClient, fake: FakeBackend) -> None:
    client.get("/?kategori=ARA")
    client.get("/?kategori=bilinmiyor")
    assert ("cards", Category.ARA) in fake.calls and ("cards", None) in fake.calls


def test_missing_listing_renders_turkish_404(client: TestClient) -> None:
    response = client.get("/ilan/999")
    assert response.status_code == 404 and "İlan bulunamadı." in response.text
    assert client.get("/yok-boyle-sayfa").status_code == 404


def test_security_headers(client: TestClient) -> None:
    response = client.get("/")
    csp = response.headers["content-security-policy"]
    assert "script-src 'none'" in csp and "frame-ancestors 'none'" in csp
    assert response.headers["x-content-type-options"] == "nosniff"
    assert response.headers["referrer-policy"] == "same-origin"  # real Origin on own posts, nothing to others
    assert client.get("/static/style.css").status_code == 200


def test_untrusted_host_is_rejected(settings: Settings, paths: ResolvedPaths, fake: FakeBackend) -> None:
    ctx = AppContext(config=make_config(settings, paths), db=None, http=None)  # type: ignore[arg-type]
    with TestClient(create_app(ctx, backend=fake), base_url="http://evil.example", client=LOCAL_CLIENT) as evil:
        response = evil.get("/")
        assert response.status_code == 400 and "Geçersiz adres" in response.text
    with TestClient(create_app(ctx, backend=fake), base_url="http://localhost:8765", client=LOCAL_CLIENT) as local:
        assert local.get("/").status_code == 200


def test_post_without_or_with_wrong_csrf_is_refused(client: TestClient, fake: FakeBackend) -> None:
    assert client.post("/ilan/1/takip", data={"takip": "1"}).status_code == 403
    assert client.post("/ilan/1/takip", data={"takip": "1", "csrf": "yanlis"}).status_code == 403
    assert not [c for c in fake.calls if c[0] == "track"]
    token = csrf_of(client, "/ilan/1")
    response = client.post("/ilan/1/takip", data={"takip": "1", "csrf": token}, follow_redirects=False)
    assert flash_after(client, response) == "ok:⭐ Takibe alındı."
    assert ("track", 1, True) in fake.calls


def test_listing_actions(client: TestClient, fake: FakeBackend) -> None:
    token = csrf_of(client, "/ilan/1")
    post = lambda url, **data: client.post(url, data={"csrf": token, **data}, follow_redirects=False)  # noqa: E731
    assert flash_after(client, post("/ilan/1/gec", neden="pahali", **{"not": "1.3M"})) == "ok:🙈 Geçildi: pahalı"
    assert flash_after(client, post("/ilan/1/sonuc", sonuc="fiyat_iner", **{"not": "1.1M"})) == (
        "ok:📞 Sonuç kaydedildi: fiyat iner")
    assert flash_after(client, post("/ilan/1/sonuc", sonuc="yanlis")).startswith("error:Geçersiz değer")
    response = post("/ilan/1/arama", durum="mesaj_atildi", geri="/aranacaklar")
    assert response.headers["location"].startswith("/aranacaklar?f=")
    for evil in ("https://evil.example/x", "//evil.example/x", "/\\evil.example"):
        assert post("/ilan/1/takip", takip="1", geri=evil).headers["location"].startswith("/ilan/1?f=")
    assert client.post("/ilan/1/takip", data={"takip": "1", "csrf": "çğ"}).status_code == 403
    assert flash_after(client, post("/ilan/1/yeniden")) == "ok:Derin analiz kuyruğa alındı (iş #7)."
    assert flash_after(client, post("/ilan/1/not", metin="kaput orijinal")) == "ok:Not kaydedildi. ARA → ✅ ALINIR"
    assert flash_after(client, post("/ilan/1/not", metin="  ")) == "error:Not boş olamaz."
    assert ("skip", 1, "pahali", "1.3M") in fake.calls
    assert ("outcome", 1, OutcomeKind.FIYAT_INER, "1.1M") in fake.calls
    assert ("call", 1, CallStatus.MESAJ_ATILDI, None) in fake.calls
    assert ("note", 1, "kaput orijinal") in fake.calls


def test_settings_actions(client: TestClient, fake: FakeBackend) -> None:
    token = csrf_of(client, "/ayarlar")
    post = lambda url, **data: client.post(url, data={"csrf": token, **data}, follow_redirects=False)  # noqa: E731
    assert flash_after(client, post("/ayarlar/bildirim", preset="az")) == "ok:Bildirim ön ayarı: az"
    assert flash_after(client, post("/ayarlar/bildirim", preset="hepsi")).startswith("error:")
    assert flash_after(client, post("/ayarlar/kaynak", kaynak="renew", acik="0")) == "ok:Kaynak renew: kapalı"
    assert flash_after(client, post("/ayarlar/sifirla", anahtar="x.y")) == "ok:x.y varsayılana döndü."
    assert flash_after(client, post("/ayarlar/telegram", chat_id="abc")) == "error:chat_id bir sayı olmalı."
    assert flash_after(client, post("/ayarlar/telegram", token="1:AA", chat_id="-100123", etkin="1")).startswith(
        "ok:Telegram ayarları kaydedildi")
    assert ("telegram", "1:AA", -100123, True) in fake.calls
    assert flash_after(client, post("/ayarlar/telegram/test")) == "error:Test mesajı gönderilemedi: token yok"


def test_health_json(client: TestClient, fake: FakeBackend) -> None:
    response = client.get("/saglik")
    assert response.status_code == 200 and response.json()["ok"] is True
    fake.health_ok = False
    assert client.get("/saglik").status_code == 503


def test_attachment_serving(client: TestClient, fake: FakeBackend, tmp_path: Path) -> None:
    image = tmp_path / "foto.png"
    image.write_bytes(b"\x89PNG fake")
    fake.attachment = image
    response = client.get("/ek/5")
    assert response.status_code == 200 and response.headers["content-disposition"].startswith("inline")
    page = tmp_path / "ilan.html"
    page.write_text("<script>alert(1)</script>", encoding="utf-8")
    fake.attachment = page
    assert client.get("/ek/5").headers["content-disposition"].startswith("attachment")
    assert client.get("/ek/6").status_code == 404


# --------------------------------------------------------------------------- analyses


def _wait_done(client: TestClient, url: str) -> str:
    for _ in range(100):
        html = client.get(url).text
        if "Analiz ediliyor" not in html:
            return html
        time.sleep(0.02)
    raise AssertionError("analysis did not finish")


def test_analysis_upload_runs_in_background(client: TestClient, fake: FakeBackend) -> None:
    token = csrf_of(client, "/analiz")
    files = [("dosyalar", ("../../etc/Ekran Görüntüsü (1).PNG", b"\x89PNG data", "image/png")),
             ("dosyalar", ("ekspertiz.pdf", b"%PDF-1.4", "application/pdf"))]
    response = client.post("/analiz", data={"csrf": token, "metin": "Corolla 2020 temiz",
                                            "linkler": "https://renewturkiye.com/ilan/1\n\n https://x.example/2 "},
                           files=files, follow_redirects=False)
    assert response.status_code == 303 and response.headers["location"].startswith("/analiz/")
    html = _wait_done(client, response.headers["location"])
    assert "Hızlı karar hazır" in html and "badge-alinir" in html
    raw: RawInput = next(c[1] for c in fake.calls if c[0] == "process")
    assert raw.channel == "panel" and raw.text == "Corolla 2020 temiz"
    assert raw.links == ["https://renewturkiye.com/ilan/1", "https://x.example/2"]
    names = [p.name for p in raw.files]
    assert names == ["01_Ekran-Goruntusu-1.png", "02_ekspertiz.pdf"]
    assert all(p.is_relative_to(fake.upload_root) and p.is_file() for p in raw.files)
    assert "Bu oturumdaki analizler" in client.get("/analiz").text


def test_analysis_validation(client: TestClient, fake: FakeBackend) -> None:
    token = csrf_of(client, "/analiz")
    empty = client.post("/analiz", data={"csrf": token, "metin": "  "}, follow_redirects=False)
    assert flash_after(client, empty) == "error:Dosya, metin veya link ekleyin."
    bad = client.post("/analiz", data={"csrf": token}, files=[("dosyalar", ("x.exe", b"MZ", "application/x-msdownload"))],
                      follow_redirects=False)
    assert flash_after(client, bad).startswith("error:Desteklenmeyen dosya türü")
    assert not [c for c in fake.calls if c[0] == "process"]


def test_analysis_error_is_shown(client: TestClient, fake: FakeBackend) -> None:
    fake.process_error = NotReadyError("İşlem hattı henüz hazır değil.")
    token = csrf_of(client, "/analiz")
    response = client.post("/analiz", data={"csrf": token, "metin": "ilan"}, follow_redirects=False)
    html = _wait_done(client, response.headers["location"])
    assert "İşlem hattı henüz hazır değil." in html
    assert client.get("/analiz/bilinmeyen").status_code == 404


# --------------------------------------------------------------------------- real backend


async def _get_csrf(ac: httpx.AsyncClient, url: str) -> str:
    match = CSRF_RE.search((await ac.get(url)).text)
    assert match
    return match.group(1)


async def _flash(ac: httpx.AsyncClient, response: httpx.Response) -> str:
    assert response.status_code == 303, response.text[:300]
    page = await ac.get(response.headers["location"])
    match = re.search(r'<div class="flash flash-(\w+)" role="status">(.*?)</div>', page.text, re.S)
    assert match
    return f"{match.group(1)}:{match.group(2)}"


def _async_client(ctx: AppContext) -> httpx.AsyncClient:
    # httpx's ASGITransport reports client 127.0.0.1 (a local browser).
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=create_app(ctx)), base_url=BASE, headers=SAME_ORIGIN)


async def test_real_backend_pages(db: Database, settings: Settings, paths: ResolvedPaths) -> None:
    alinir = await seed_listing(db, model="Corolla", category=Category.ALINIR)
    ara = await seed_listing(db, model="Clio", category=Category.ARA,
                             questions=[Question(code="hood", text="Kaput boyalı mı?")])
    await seed_listing(db, model="Passat", category=None, filter_step=FilterStep.F1,
                       reasons=[Reason(code="f1", message="model listede yok")])
    await repo.add_facts(db, alinir, [Fact.damage(Part.HOOD, PartStatus.ORIGINAL, source=FactSource.REPORT)])
    image = paths.analiz_dir / str(alinir) / "foto.png"
    image.parent.mkdir(parents=True)
    image.write_bytes(b"\x89PNG fake")
    attachment_id = await repo.add_attachment(db, alinir, kind="arac_foto", path=str(image), sha256="s1")
    outside = paths.repo_root / "README.md"
    outside_id = await repo.add_attachment(db, alinir, kind="other", path=str(outside), sha256="s2")
    await repo.set_tracked(db, ara, True)
    ctx = make_ctx(db, settings, paths)
    async with _async_client(ctx) as ac:
        panel = (await ac.get("/")).text
        assert "Corolla 1.8 Hybrid 2020" in panel and "Clio 1.8 Hybrid 2020" in panel and "Passat" not in panel
        assert "⭐/✅ Alınabilir (1)" in panel and "📞 Aranacaklar (1)" in panel  # group chips (U21)
        detail = (await ac.get(f"/ilan/{alinir}")).text
        assert "motor kaputu orijinal" in detail and f'/ek/{attachment_id}' in detail
        assert (await ac.get(f"/ek/{attachment_id}")).status_code == 200
        assert (await ac.get(f"/ek/{outside_id}")).status_code == 404  # outside data/processed folders
        calls = (await ac.get("/aranacaklar")).text
        assert calls.index("Corolla") < calls.index("Clio") and "Kaput boyalı mı?" in calls
        assert "Clio" in (await ac.get("/takip")).text
        rejected = (await ac.get("/elenenler")).text
        assert "Passat" in rejected and "model listede yok" in rejected and "F1 · model listesi: <b>1</b>" in rejected
        status = (await ac.get("/durum")).text
        assert "Veritabanı" in status and "Kaynaklar" in status
        assert (await ac.get("/ayarlar")).status_code == 200


async def test_real_backend_actions(db: Database, settings: Settings, paths: ResolvedPaths) -> None:
    lid = await seed_listing(db, category=Category.ARA)
    new = make_evaluation(listing_id=lid, category=Category.ALINIR,
                          facts=[Fact.damage(Part.HOOD, PartStatus.ORIGINAL, source=FactSource.USER)])
    pipeline = FakePipeline(note_result=new)
    ctx = make_ctx(db, settings, paths, pipeline=pipeline)
    async with _async_client(ctx) as ac:
        token = await _get_csrf(ac, f"/ilan/{lid}")

        async def post(url: str, **data: str) -> httpx.Response:
            return await ac.post(url, data={"csrf": token, **data})

        # 2026-12-01: + the Gözcü follow (a sahibinden listing) and where the news will come
        assert (await _flash(ac, await post(f"/ilan/{lid}/takip", takip="1"))).startswith("ok:⭐ Takibe alındı.")
        assert await repo.is_tracked(db, lid)
        assert await _flash(ac, await post(f"/ilan/{lid}/arama", durum="cevap_bekleniyor")) == (
            "ok:Arama durumu: Cevap bekleniyor")
        assert await _flash(ac, await post(f"/ilan/{lid}/sonuc", sonuc="ekspertiz_gonderecek")) == (
            "ok:📞 Sonuç kaydedildi: ekspertiz gönderecek")
        assert await _flash(ac, await post(f"/ilan/{lid}/gec", neden="uzak")) == "ok:🙈 Geçildi: uzak"
        assert (await repo.list_call_list(db))[0]["status"] == "elendi"
        assert "kuyruğa alındı (iş #77)" in await _flash(ac, await post(f"/ilan/{lid}/yeniden"))
        note = await _flash(ac, await post(f"/ilan/{lid}/not", metin="kaput orijinal"))
        assert note == "ok:Not kaydedildi. ARA → ✅ ALINIR: motor kaputu orijinal (kullanıcı notu)"
        assert pipeline.notes == [(lid, "kaput orijinal")] and pipeline.deep_requests[0][0] == lid
        assert await _flash(ac, await post("/ayarlar/bildirim", preset="cok")) == "ok:Bildirim ön ayarı: cok"
        assert ctx.config.settings.notifications.loud_budget == 15
    outcomes = [o["outcome"] for o in await repo.list_user_outcomes(db, lid)]
    assert outcomes == ["ekspertiz_gonderecek", "gec"]


async def test_real_backend_without_pipeline(db: Database, settings: Settings, paths: ResolvedPaths) -> None:
    lid = await seed_listing(db)
    async with _async_client(make_ctx(db, settings, paths)) as ac:
        token = await _get_csrf(ac, "/analiz")
        assert "İşlem hattı henüz hazır değil" in (await ac.get("/analiz")).text
        flash = await _flash(ac, await ac.post(f"/ilan/{lid}/yeniden", data={"csrf": token}))
        assert flash.startswith("error:İşlem hattı henüz hazır değil")


async def test_telegram_settings_write_secrets_and_keep_comments(db: Database, settings: Settings,
                                                                 paths: ResolvedPaths) -> None:
    ctx = make_ctx(db, settings, paths)
    async with _async_client(ctx) as ac:
        token = await _get_csrf(ac, "/ayarlar")
        response = await ac.post("/ayarlar/telegram",
                                 data={"csrf": token, "token": "123456:ABC-def_ghi", "chat_id": "4242", "etkin": "1"})
        assert (await _flash(ac, response)).startswith("ok:Telegram ayarları kaydedildi")
        page = (await ac.get("/ayarlar")).text
        assert "123456:ABC-def_ghi" not in page and "token ve chat_id kayıtlı" in page
    text = paths.secrets_path.read_text(encoding="utf-8")
    assert 'token: "123456:ABC-def_ghi"          # BotFather' in text
    assert "chat_id: 4242" in text and "# yalnız bu sohbete cevap verilir" in text
    assert ctx.config.secrets.telegram_configured and ctx.config.settings.telegram.enabled
    assert await repo.get_settings_overrides(db) == {"telegram.enabled": True}


def test_set_yaml_section_values_inserts_missing_keys() -> None:
    text = "telegram:\n  token: \"\"   # yorum\nimap:\n  user: \"\"\n"
    out = set_yaml_section_values(text, "telegram", {"token": "a\"b", "chat_id": -5})
    assert out.splitlines()[:3] == ["telegram:", "  chat_id: -5", '  token: "a\\"b"   # yorum']
    assert set_yaml_section_values("", "telegram", {"chat_id": 1}) == "telegram:\n  chat_id: 1\n"
