"""Panel list: olur ihtimali order and filter chips (U19: 🟢 / 🟡 / 🔴), the remembered panel list
(cookie 'panel_filtre': a bare '/' reopens it, explicit parameters win, 'Süzgeci temizle' resets it),
filter menus made of plain links (applied at once; the panel runs no scripts) and the listing page's
way back to the exact list."""

from __future__ import annotations

import itertools
import re
from datetime import timedelta
from typing import Any

import httpx
from helpers_ui import make_ctx

from kelepir.config.settings import ResolvedPaths, Settings
from kelepir.core.context import AppContext
from kelepir.core.enums import Category, ListingSource, PriceStatus, SellerType, Stage, Visibility
from kelepir.core.models import Evaluation, Listing, PriceInfo, Scores
from kelepir.core.timeutil import now
from kelepir.db import repo
from kelepir.db.connection import Database
from kelepir.notify import queries
from kelepir.notify import verdicts as vv
from kelepir.notify.queries import ListFilter
from kelepir.ui.app import PANEL_FILTER_COOKIE, create_app, panel_back_url, panel_query, panel_url

BASE = "http://127.0.0.1:8765"
_sids = itertools.count(1)
_IDS_RE = re.compile(r'<a class="car" href="/ilan/(\d+)"')


def _client(ctx: AppContext) -> httpx.AsyncClient:
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=create_app(ctx)), base_url=BASE,
                             headers={"Origin": BASE})


def _olur(score: Any, level: str | None = None) -> dict[str, Any]:
    value: dict[str, Any] = {"score": score, "emoji": "", "label": "", "parts": []}
    if level is not None:
        value["level"] = level
    return {"olur": value}


async def _seed(db: Database, category: Category = Category.ARA, *, r: float | None = -0.10,
                hours_ago: float = 1.0, extra: dict[str, Any] | None = None) -> int:
    sid = f"olur{next(_sids)}"
    listing = Listing(
        source=ListingSource.RENEW, source_listing_id=sid, url=f"https://example.invalid/ilan/{sid}",
        visibility=Visibility.FULL_INVENTORY, make="Renault", model="Clio", engine_text="1.0 TCe X-Tronic",
        model_year=2020, km=85_000, city="Konya", seller_type=SellerType.CORPORATE_FIXED, extra={},
    )
    lid = await repo.upsert_listing(db, listing)
    price = PriceInfo(raw="1.100.000 TL", status=PriceStatus.NAKIT, amount=1_100_000, cash=1_100_000)
    await repo.add_observation(db, lid, price=price, km=85_000, channel="corporate")
    await repo.save_evaluation(db, lid, Evaluation(
        listing_id=lid, stage=Stage.QUICK, category=category,
        scores=Scores(r=r, distance_km=0.0, extra=dict(extra or {})),
        created_at=now() - timedelta(hours=hours_ago),
    ))
    return lid


async def _ids(db: Database, flt: ListFilter) -> list[int]:
    return [r.listing_id for r in (await queries.listing_page(db, flt, limit=200)).rows]


# --------------------------------------------------------------------------- SQL mirror


OLUR_CASES: dict[str, dict[str, Any]] = {
    "rules_green": _olur(81, "yuksek"),
    "rules_yellow": _olur(55, "orta"),
    "rules_red": _olur(20, "dusuk"),
    "level_wins": _olur(72, "orta"),  # the rules' level wins over the 70/40 thresholds
    "no_level_green": _olur(75),
    "no_level_yellow": _olur(40),
    "no_level_red": _olur(39),
    "folded_level": _olur(30, "Yüksek"),
    "upper_level": _olur(90, "DÜŞÜK"),
    "unknown_level": _olur(66, "belki"),
    "real": _olur(69.6),
    "text_digits": _olur("64"),
    "clamped_high": _olur(150),
    "clamped_low": _olur(-5),
    "bool": _olur(True),
    "null_score": _olur(None, "yuksek"),
    "level_only": {"olur": {"level": "yuksek"}},
    "bare_number": {"olur": 77},
    "null": {"olur": None},
    "none": {},
}


async def test_the_sql_olur_agrees_with_python(db: Database) -> None:
    ids = {name: await _seed(db, extra=extra) for name, extra in OLUR_CASES.items()}
    rows = await db.fetchall(f"SELECT l.id AS id, {queries.OLUR_SQL} AS band, {queries.OLUR_SCORE_SQL} AS score "
                             f"FROM listing l {queries._LATEST_EVAL_JOIN}")
    sql = {int(r["id"]): (r["band"], r["score"]) for r in rows}
    for name, lid in ids.items():
        olur = vv.olur_of(await repo.latest_evaluation(db, lid))
        expected = (olur.band, olur.score) if olur is not None else (None, None)
        assert sql[lid] == expected, name
    assert sql[ids["level_wins"]][0] == "orta" and sql[ids["clamped_high"]] == ("yuksek", 100)
    assert sql[ids["none"]] == (None, None)


# --------------------------------------------------------------------------- order


async def test_olur_orders_every_group_then_discount_and_newest(db: Database) -> None:
    green_small = await _seed(db, Category.ALINIR, r=-0.02, extra=_olur(80, "yuksek"))
    green_big = await _seed(db, Category.ALINIR, r=-0.20, extra=_olur(75, "yuksek"))
    green_best = await _seed(db, Category.ALINIR, r=-0.01, extra=_olur(95, "yuksek"))
    yellow_big = await _seed(db, Category.ALINIR, r=-0.40, extra=_olur(60, "orta"))
    red = await _seed(db, Category.ALINIR, r=-0.50, extra=_olur(10, "dusuk"))
    unknown = await _seed(db, Category.ALINIR, r=-0.60)
    ara_red = await _seed(db, Category.ARA, r=-0.30, extra=_olur(30, "dusuk"))
    ara_green = await _seed(db, Category.ARA, r=-0.01, extra=_olur(70, "yuksek"))
    no_new = await _seed(db, Category.ALINMAZ, hours_ago=1, extra=_olur(20, "dusuk"))
    no_old_green = await _seed(db, Category.ALINMAZ, hours_ago=5, extra=_olur(85, "yuksek"))
    # default: the groups stay in their order; inside each 🟢 (higher score first) > 🟡 > 🔴 > unknown
    assert await _ids(db, ListFilter()) == [green_best, green_small, green_big, yellow_big, red, unknown,
                                            ara_green, ara_red, no_old_green, no_new]
    assert await _ids(db, ListFilter(sort="karar")) == [green_best, green_small, green_big, yellow_big, red,
                                                        unknown, ara_green, ara_red, no_old_green, no_new]
    by_olur = await _ids(db, ListFilter(sort="olur"))
    assert by_olur[:5] == [green_best, no_old_green, green_small, green_big, ara_green]
    assert by_olur[5:] == [yellow_big, ara_red, no_new, red, unknown]  # same score: newest first
    assert ListFilter.parse(sirala="olur").sort == "olur" and queries.SORT_LABELS_TR["olur"] == "Olur ihtimali"


async def test_equal_olur_keeps_the_discount_order(db: Database) -> None:
    small = await _seed(db, Category.ALINIR, r=-0.05, extra=_olur(80, "yuksek"))
    big = await _seed(db, Category.ALINIR, r=-0.25, extra=_olur(80, "yuksek"))
    none = await _seed(db, Category.ALINIR, r=None, extra=_olur(80, "yuksek"))
    assert await _ids(db, ListFilter()) == [big, small, none]


# --------------------------------------------------------------------------- filter


async def test_olur_filter_counts_and_combinations(db: Database) -> None:
    green = await _seed(db, Category.ALINIR, extra=_olur(80, "yuksek"))
    green_ara = await _seed(db, Category.ARA, extra=_olur(71, "yuksek"))
    yellow = await _seed(db, Category.ARA, extra=_olur(50, "orta"))
    red = await _seed(db, Category.ALINMAZ, extra=_olur(5, "dusuk"))
    await _seed(db, Category.ARA)  # no olur: in no olur chip
    assert ListFilter.parse(olur="yuksek").olur == "yuksek" and ListFilter.parse(olur="cok").olur == ""
    assert ListFilter.parse(olur="orta").query() == {"olur": "orta"}
    assert set(await _ids(db, ListFilter(olur="yuksek"))) == {green, green_ara}
    assert await _ids(db, ListFilter(olur="orta")) == [yellow]
    assert await _ids(db, ListFilter(olur="dusuk")) == [red]
    assert await _ids(db, ListFilter(olur="yuksek", groups=("aranacaklar",))) == [green_ara]
    page = await queries.listing_page(db, ListFilter(groups=("aranacaklar",)))
    assert page.olur_counts == {"yuksek": 1, "orta": 1, "dusuk": 0}  # every filter but the olur one
    only = await queries.listing_page(db, ListFilter(olur="yuksek"))
    assert only.olur_counts == {"yuksek": 2, "orta": 1, "dusuk": 1}
    assert only.chip_counts == {"alinabilir": 1, "aranacaklar": 1, "inceleme": 0, "alinmaz": 0}
    assert only.total == 2


async def test_the_panel_shows_olur_chips_that_toggle_and_keep_the_other_filters(
        db: Database, settings: Settings, paths: ResolvedPaths) -> None:
    await _seed(db, Category.ALINIR, extra=_olur(80, "yuksek"))
    await _seed(db, Category.ARA, extra=_olur(50, "orta"))
    async with _client(make_ctx(db, settings, paths)) as ac:
        html = (await ac.get("/?sirala=son&kaynak=renew")).text
        assert "🟢 Oluru iyi (1)" in html and "🟡 Oluru orta (1)" in html and "🔴 Oluru kötü (0)" in html
        assert 'href="/?kaynak=renew&amp;sirala=son&amp;olur=yuksek"' in html
        active = (await ac.get("/?sirala=son&kaynak=renew&olur=yuksek")).text
        chip = re.search(r'<a class="chip chip-olur chip-olur-yuksek active" href="([^"]+)"', active)
        assert chip and chip.group(1) == "/?kaynak=renew&amp;sirala=son"  # a second click clears it
        assert len(_IDS_RE.findall(active)) == 1
        assert "Süzgeci temizle" in active and 'href="/?sayfa=1"' in active
        # the menus are links that keep every other filter (no 'Uygula' button needed)
        assert 'href="/?kaynak=renew&amp;sirala=olur&amp;olur=yuksek"' in active
        assert 'href="/?kaynak=toyota&amp;sirala=son&amp;olur=yuksek"' in active
        assert 'href="/?kaynak=renew&amp;gun=7&amp;sirala=son&amp;olur=yuksek"' in active
        assert "Uygula" not in active and "<select" not in active


# --------------------------------------------------------------------------- remembered list


async def test_a_bare_panel_url_reopens_the_last_list(db: Database, settings: Settings, paths: ResolvedPaths) -> None:
    await _seed(db, Category.ALINIR, extra=_olur(80, "yuksek"))
    async with _client(make_ctx(db, settings, paths)) as ac:
        assert (await ac.get("/")).status_code == 200  # nothing remembered yet
        first = await ac.get("/?sirala=tarih&gun=30&olur=yuksek&f=eski")
        assert first.status_code == 200 and PANEL_FILTER_COOKIE in first.headers.get("set-cookie", "")
        back = await ac.get("/")  # the 'Panel' link, the listing page's way back
        assert back.status_code == 303 and back.headers["location"] == "/?gun=30&sirala=tarih&olur=yuksek"
        flash = await ac.get("/?f=abc")  # a redirect after an action keeps its message
        assert flash.headers["location"] == "/?gun=30&sirala=tarih&olur=yuksek&f=abc"
        reopened = (await ac.get(back.headers["location"])).text
        assert "Sırala: <b>İlan tarihi</b>" in reopened and "Dönem: <b>Son 30 gün</b>" in reopened
        # explicit parameters always win and become the remembered list
        assert "Sırala: <b>Fiyat</b>" in (await ac.get("/?sirala=fiyat")).text
        assert (await ac.get("/")).headers["location"] == "/?sirala=fiyat"
        # 'Süzgeci temizle' (and every link to the unfiltered list) forgets it
        cleared = await ac.get("/?sayfa=1")
        assert cleared.status_code == 200 and "Sırala: <b>Karara göre (gruplu)</b>" in cleared.text
        assert (await ac.get("/")).status_code == 200
        # a forged cookie only ever gives known parameters
        ac.cookies.set(PANEL_FILTER_COOKIE, "sirala%3Dxyz%26kaynak%3Dhttp%3A%2F%2Fevil%26gun%3D7")
        assert (await ac.get("/")).headers["location"] == "/?gun=7"


async def test_the_card_marks_and_the_listing_page_lead_back_to_the_exact_list(
        db: Database, settings: Settings, paths: ResolvedPaths) -> None:
    lid = await _seed(db, Category.ALINIR, extra=_olur(80, "yuksek"))
    async with _client(make_ctx(db, settings, paths)) as ac:
        html = (await ac.get("/?sirala=son&olur=yuksek&f=x")).text
        assert 'name="geri" value="/?sirala=son&amp;olur=yuksek"' in html  # the list, without the flash id
        detail = (await ac.get(f"/ilan/{lid}", headers={"Referer": f"{BASE}/?sirala=son&olur=yuksek&f=x"})).text
        assert '<a href="/?sirala=son&amp;olur=yuksek">‹ Listeye dön</a>' in detail
        plain = (await ac.get(f"/ilan/{lid}")).text
        assert '<a href="/">‹ Listeye dön</a>' in plain  # '/' reopens the remembered list


def test_panel_back_url_and_query_are_safe() -> None:
    assert panel_back_url(None) == "/" and panel_back_url("") == "/"
    assert panel_back_url(f"{BASE}/?sirala=son&sayfa=2&f=abc") == "/?sirala=son&sayfa=2"
    assert panel_back_url(f"{BASE}/?kaynak=evil&x=1") == "/"
    assert panel_back_url(f"{BASE}/elenenler?gun=7&f=abc") == "/elenenler?gun=7"
    assert panel_back_url(f"{BASE}/ilan/5?f=abc") == "/"  # after an action on the listing page itself
    assert panel_back_url("https://evil.example//x") == "/" and panel_back_url("javascript:alert(1)") == "/"
    assert panel_query({"sayfa": "3", "olur": "orta", "grup": "x"}) == {"olur": "orta", "sayfa": "3"}
    assert panel_query({"sayfa": "abc"}) == {}
    assert panel_url(ListFilter()) == "/?sayfa=1"  # never a bare '/': that one reopens the remembered list
    assert panel_url(ListFilter(olur="dusuk"), sayfa=2) == "/?olur=dusuk&sayfa=2"
