"""Panel lists, listing page, photos and the phone layout with the real PanelBackend on a temporary
database: tabs 'Yeni' / 'Mevcut stok' / 'Son 15 gün', origin filter, sorting, paging, thumbnails,
the gallery, the 'İlana git' link, distance, verdict reasons/questions and the inline SVG chart."""

from __future__ import annotations

import io
import re
from pathlib import Path
from typing import Any

import httpx
import pytest
from helpers_ui import make_ctx
from PIL import Image

from kelepir.config.settings import ResolvedPaths, Settings
from kelepir.core.context import AppContext
from kelepir.core.enums import Category, ListingSource, PriceStatus, SellerType, Visibility
from kelepir.core.models import Evaluation, Listing, PriceInfo, Question, Reason, Scores
from kelepir.db import repo
from kelepir.db.connection import Database
from kelepir.notify.queries import ListFilter
from kelepir.ui import backend as backend_mod
from kelepir.ui.app import STATIC_DIR, TEMPLATES_DIR, create_app
from kelepir.ui.backend import PanelBackend, make_thumbnail

BASE = "http://127.0.0.1:8765"


def _client(ctx: AppContext, backend: Any = None) -> httpx.AsyncClient:
    app = create_app(ctx, backend=backend)
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url=BASE, headers={"Origin": BASE})


async def _seed(
    db: Database,
    sid: str,
    *,
    source: ListingSource = ListingSource.RENEW,
    category: Category | None = Category.ARA,
    price: int = 1_150_000,
    km: int = 85_000,
    year: int = 2020,
    baseline: bool = False,
    extra: dict[str, Any] | None = None,
    url: str | None = None,
    city: str = "Konya",
    distance: float | None = 0.0,
    reasons: list[Reason] | None = None,
    questions: list[Question] | None = None,
    channel: str = "corporate",
    r: float = -0.12,
) -> int:
    listing = Listing(
        source=source, source_listing_id=sid, url=url or f"https://renewturkiye.com/ilan/{sid}",
        visibility=Visibility.FULL_INVENTORY, make="Renault", model="Clio", engine_text="1.0 TCe X-Tronic",
        model_year=year, km=km, city=city, seller_type=SellerType.CORPORATE_FIXED, family_key="clio5_10tce_xtronic",
        extra={"baseline": baseline, **(extra or {})},
    )
    lid = await repo.upsert_listing(db, listing)
    await repo.add_observation(db, lid, price=PriceInfo(raw=f"{price} TL", status=PriceStatus.NAKIT, amount=price,
                                                         cash=price), km=km, channel=channel)
    await repo.save_evaluation(db, lid, Evaluation(
        listing_id=lid, category=category, rule_row=7 if category is Category.ARA else 6,
        reasons=reasons or [], questions=questions or [], scores=Scores(r=r, distance_km=distance),
    ))
    return lid


def _photo(path: Path, size: tuple[int, int] = (1200, 900), color: str = "#3366aa") -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    Image.new("RGB", size, color).save(path, "JPEG", quality=80)
    return path


async def test_panel_tabs_filters_thumbnails_and_money(db: Database, settings: Settings, paths: ResolvedPaths) -> None:
    stock = await _seed(db, "s1", baseline=True, category=Category.ALINIR, price=1_150_000)
    new = await _seed(db, "n1", source=ListingSource.TOYOTA, price=1_090_000)
    mail = await _seed(db, "m1", source=ListingSource.SAHIBINDEN, channel="imap", price=1_200_000,
                       url="https://www.sahibinden.com/ilan/m1/detay")
    reserved = await _seed(db, "r1", baseline=True, extra={"reserved": True})
    photo = _photo(paths.analiz_dir / str(stock) / "a" / "foto-01.jpg")
    photo_id = await repo.add_attachment(db, stock, kind="photo", path=f"analiz/{stock}/a/foto-01.jpg", sha256="p1")
    gone_id = await repo.add_attachment(db, new, kind="photo", path=f"analiz/{new}/a/yok.jpg", sha256="p2")
    ctx = make_ctx(db, settings, paths)
    async with _client(ctx) as ac:
        page = (await ac.get("/")).text
        assert "Mevcut stok" in page and "Son 15 gün" in page and "Kaynak: <b>Tümü</b>" in page
        assert "Sırala: <b>Karara göre (gruplu)</b>" in page
        assert "1.150.000 TL" in page and "1.090.000 TL" in page and "1150000" not in page
        assert f'src="/ek/{photo_id}/kucuk"' in page and f"/ek/{gone_id}/kucuk" not in page  # missing file: no img
        assert page.count('class="thumb thumb-empty"') == 3
        assert "mevcut stok" in page and "Rezerve" in page
        assert "⭐/✅ Alınabilir (1)" in page and "📞 Aranacaklar (3)" in page  # group chips (U21)
        stock_page = (await ac.get("/?gorunum=stok")).text
        assert f'href="/ilan/{stock}"' in stock_page and f'href="/ilan/{reserved}"' in stock_page
        assert f'href="/ilan/{new}"' not in stock_page and f'href="/ilan/{mail}"' not in stock_page
        assert "Tümü (2)" in stock_page
        new_page = (await ac.get("/?gorunum=yeni&kaynak=eposta")).text
        assert f'href="/ilan/{mail}"' in new_page and f'href="/ilan/{new}"' not in new_page
        assert "Kaynak: <b>E-posta uyarıları</b>" in new_page
        assert '<a href="/?gorunum=yeni&amp;kaynak=eposta" class="active" aria-current="true">' in new_page
        sorted_page = (await ac.get("/?sirala=fiyat")).text
        assert sorted_page.index(f'href="/ilan/{new}"') < sorted_page.index(f'href="/ilan/{stock}"') \
            < sorted_page.index(f'href="/ilan/{mail}"')
        chips = re.findall(r'class="chip chip-aranacaklar[^"]*" href="([^"]+)"',
                           (await ac.get("/?gorunum=stok&gun=15")).text)
        assert chips == ["/?grup=aranacaklar&amp;gorunum=stok&amp;gun=15"]  # group chips keep the other filters
        thumb = await ac.get(f"/ek/{photo_id}/kucuk")
        assert thumb.status_code == 200 and thumb.headers["content-type"] == "image/jpeg"
        small = Image.open(io.BytesIO(thumb.content))
        assert max(small.size) <= 320 and small.size[0] / small.size[1] == pytest.approx(1200 / 900, rel=0.02)
        assert (await ac.get(f"/ek/{gone_id}/kucuk")).status_code == 404
        assert (await ac.get(f"/ek/{photo_id}")).content == photo.read_bytes()  # full image unchanged


async def test_panel_paging(db: Database, settings: Settings, paths: ResolvedPaths,
                            monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(backend_mod, "PAGE_SIZE", 2)
    ids = [await _seed(db, f"p{i}") for i in range(5)]
    ctx = make_ctx(db, settings, paths)
    backend = PanelBackend(ctx)
    page = await backend.panel_page(ListFilter(), page=3, page_size=2)
    assert page.total == 5 and page.pages == 3 and page.page == 3 and len(page.cards) == 1
    async with _client(ctx, backend) as ac:
        first = (await ac.get("/?sirala=fiyat")).text
        assert "Sayfa 1 / 3" in first and 'href="/?sirala=fiyat&amp;sayfa=2"' in first and "Önceki" not in first
        last = (await ac.get("/?sirala=fiyat&sayfa=3")).text
        assert "Sayfa 3 / 3" in last and "Sonraki" not in last
        on_first, on_last = set(re.findall(r'href="/ilan/(\d+)"', first)), set(re.findall(r'href="/ilan/(\d+)"', last))
        assert len(on_first) == 2 and len(on_last) == 1 and not on_first & on_last  # pages never overlap
        garbled = await ac.get("/?sirala=fiyat&sayfa=abc")  # a broken page number: the first page
        assert garbled.status_code == 200 and "Sayfa 1 / 3" in garbled.text
        past = (await ac.get("/?sirala=fiyat&sayfa=9")).text  # an old link past the end: the last page
        assert "Sayfa 3 / 3" in past and set(re.findall(r'href="/ilan/(\d+)"', past)) == on_last
    assert len(ids) == 5


async def test_listing_page_gallery_link_distance_verdict_and_chart(db: Database, settings: Settings,
                                                                    paths: ResolvedPaths) -> None:
    lid = await _seed(db, "d1", city="İstanbul", distance=676.0, price=1_120_000, km=80_000,
                      reasons=[Reason(code="kaput", message="kaput boyası teyit edilmeli")],
                      questions=[Question(code="q1", text="Kaput orijinal mi?", priority=1)])
    others = [await _seed(db, f"c{i}", price=1_000_000 + i * 50_000, km=60_000 + i * 20_000) for i in range(4)]
    for index in (1, 2):
        _photo(paths.analiz_dir / str(lid) / "a" / f"foto-0{index}.jpg")
        await repo.add_attachment(db, lid, kind="photo", path=f"analiz/{lid}/a/foto-0{index}.jpg", sha256=f"f{index}")
    _photo(paths.analiz_dir / str(lid) / "a" / "ekran-01.jpg", size=(800, 2000))
    screen = await repo.add_attachment(db, lid, kind="gorsel", path=f"analiz/{lid}/a/ekran-01.jpg", sha256="g1")
    ctx = make_ctx(db, settings, paths)
    async with _client(ctx) as ac:
        html = (await ac.get(f"/ilan/{lid}")).text
        lists = [(await ac.get(path)).text for path in ("/", "/aranacaklar", "/takip")]
    for page in lists:  # list pages: the city column without a distance
        assert "676 km" not in page and "Konya'ya" not in page
    assert "İstanbul" in lists[0]
    gallery = html.split("<h2>Fotoğraflar", 1)[1].split("</div>", 1)[0]
    assert gallery.count('<img src="/ek/') == 2 and "/kucuk" in gallery and f"/ek/{screen}/" not in gallery
    assert f'<img src="/ek/{screen}/kucuk"' in html.split("<h2>Dosyalar</h2>", 1)[1]  # screenshots stay apart
    link = re.search(r'<a class="button primary" href="([^"]+)" target="_blank" rel="noopener noreferrer">İlana git ↗</a>',
                     html)
    assert link and link.group(1) == "https://renewturkiye.com/ilan/d1"
    # the city, never the distance to Konya (user decision 2026-11-30)
    assert "İstanbul" in html and "676 km" not in html and "Konya'ya" not in html
    box = html.split('class="box verdict-box', 1)[1].split("</section>", 1)[0]
    assert "kaput boyası teyit edilmeli" in box and "Kaput orijinal mi?" in box and "Satıcıya sorulacaklar" in box
    svg = html.split("<svg", 1)[1].split("</svg>", 1)[0]
    assert 'role="img"' in svg and "<title" in svg and 'class="dot-me"' in svg and "bu ilan" in svg
    assert svg.count('class="dot"') == len(others)
    assert all(f'href="/ilan/{o}"' in svg for o in others) and "<script" not in html
    assert "Grafiği tablo olarak göster" in html and "1.120.000 TL" in html.split("table-view", 1)[1]


async def test_chart_note_when_there_is_too_little_data(db: Database, settings: Settings,
                                                        paths: ResolvedPaths) -> None:
    lid = await _seed(db, "solo", url="javascript:alert(1)")
    ctx = make_ctx(db, settings, paths)
    async with _client(ctx) as ac:
        html = (await ac.get(f"/ilan/{lid}")).text
    assert "<svg" not in html and "Karşılaştırma için yeterli ilan yok" in html
    assert "İlana git" not in html and "javascript:" not in html  # non-http links are never rendered


async def test_thumbnail_cache_and_unreadable_images(db: Database, settings: Settings, paths: ResolvedPaths) -> None:
    lid = await _seed(db, "t1")
    good = _photo(paths.analiz_dir / str(lid) / "foto.jpg")
    bad = paths.analiz_dir / str(lid) / "bozuk.jpg"
    bad.write_bytes(b"not an image")
    good_id = await repo.add_attachment(db, lid, kind="photo", path=str(good), sha256="g")
    bad_id = await repo.add_attachment(db, lid, kind="photo", path=str(bad), sha256="b")
    pdf = paths.analiz_dir / str(lid) / "rapor.pdf"
    pdf.write_bytes(b"%PDF-1.4")
    pdf_id = await repo.add_attachment(db, lid, kind="ekspertiz", path=str(pdf), sha256="p")
    backend = PanelBackend(make_ctx(db, settings, paths))
    first = await backend.thumbnail(good_id)
    assert first is not None and first[:2] == b"\xff\xd8"
    assert await backend.thumbnail(good_id) is first  # served from memory
    assert await backend.thumbnail(bad_id) is None and await backend.thumbnail(pdf_id) is None
    assert await backend.thumbnail(999) is None
    assert make_thumbnail(bad) is None
    cards = await backend.panel_page(ListFilter())
    assert cards.cards[0].photo_id == good_id  # the unreadable second photo is never the thumbnail


def test_templates_and_stylesheet_are_phone_friendly() -> None:
    base = (TEMPLATES_DIR / "base.html").read_text(encoding="utf-8")
    assert 'name="viewport" content="width=device-width, initial-scale=1"' in base
    css = (STATIC_DIR / "style.css").read_text(encoding="utf-8")
    phone = css.split("@media (max-width: 700px)", 1)[1]
    assert "table.cards thead { display: none; }" in phone and "grid-template-columns" in phone
    assert "min-height: var(--tap)" in phone and "--tap: 44px" in css  # big tap targets
    assert "overflow-x: visible" in phone and "overflow-wrap: anywhere" in css  # no sideways scrolling
    assert "@media (prefers-color-scheme: dark)" in css and ":root[data-theme=\"dark\"]" in css
    for name in ("_macros.html", "aranacaklar.html", "takip.html", "elenenler.html", "durum.html", "ilan.html"):
        text = (TEMPLATES_DIR / name).read_text(encoding="utf-8")
        assert "list cards" in text, name  # these tables become cards on a phone
    for path in TEMPLATES_DIR.glob("*.html"):
        assert 'style="' not in path.read_text(encoding="utf-8"), path.name  # CSP style-src 'self'
