"""Panel default list grouped by verdict (decisions.md U21): ⭐/✅ 'Alınabilir', 📞 'Aranacaklar' (ARA,
RİSKLİ AMA UCUZ), 🔍 'İnceleme' (U25), ❌ 'Alınmaz', each under a heading; hidden verdicts (U15: hard-rule
failures, 🚨) are not in any group but on Elenenler; round 5: a listing not opened and read (row level)
is never listed - only counted in the '⏳ Okunuyor: N' line; the user's own mark ('Benim kararım')
decides the group when set; biggest discount first inside the first two groups (unknown fair value
after), newest first otherwise; tabs and filters on top of the grouping, the heading again on every page
('(devamı)' when a group continues) and the bot lists / evening ALINMAZ section."""

from __future__ import annotations

import itertools
import re
from datetime import date, datetime, timedelta

import httpx
import pytest
from helpers_ui import make_ctx, make_evaluation, make_listing, seed_listing

from kelepir.config.settings import ResolvedPaths, Settings
from kelepir.core.context import AppContext
from kelepir.core.enums import Category, ListingSource, PriceStatus, SellerType, Stage, Visibility
from kelepir.core.models import Evaluation, Listing, PriceInfo, Scores
from kelepir.core.timeutil import now, tr_tz
from kelepir.db import repo
from kelepir.db.connection import Database
from kelepir.notify import queries
from kelepir.notify.digests import evening_digest
from kelepir.notify.queries import (
    GROUP_SORT,
    SORT_LABELS_TR,
    VERDICT_GROUPS,
    ListFilter,
    group_counts,
    verdict_group,
)
from kelepir.ui import backend as backend_mod
from kelepir.ui.app import STATIC_DIR, create_app
from kelepir.ui.backend import PanelBackend, VerdictCard, group_cards

BASE = "http://127.0.0.1:8765"
_sids = itertools.count(1)
_TOKEN_RE = re.compile(r'<h2 class="group-head[^"]*" id="grup-(\w+)"|href="/ilan/(\d+)"')
_HEAD_RE = re.compile(r'<h2 class="group-head[^"]*" id="grup-\w+">(.*?)</h2>', re.S)
CSRF_RE = re.compile(r'name="csrf" value="([^"]+)"')

# _mixed() in the expected default order: groups, then biggest discount / unknown r, newest; the 🚨
# scam suspect and the hard-rule failure are hidden (U15); the two rows waiting for their page are
# only counted (round 5: '⏳ Okunuyor: 2').
EXPECTED = ["alinir_big", "alinir_small", "alinir_unknown",
            "riskli", "ara_big", "ara_small", "ara_unknown_new", "ara_unknown_old",
            "no_new", "no_mid", "no_old"]


def _client(ctx: AppContext) -> httpx.AsyncClient:
    app = create_app(ctx)
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url=BASE, headers={"Origin": BASE})


async def _seed(
    db: Database,
    category: Category | None = Category.ARA,
    *,
    r: float | None = -0.10,
    hours_ago: float = 1.0,
    source: ListingSource = ListingSource.RENEW,
    channel: str = "corporate",
    baseline: bool = False,
    listing_date: date | None = None,
    row_level: bool = False,
    rule_row: int | None = None,
    extra: dict[str, object] | None = None,
) -> int:
    """One listing with a price observation and one evaluation ``hours_ago`` hours old."""
    sid = f"grp{next(_sids)}"
    marketplace = source in (ListingSource.SAHIBINDEN, ListingSource.ARABAM)
    listing = Listing(
        source=source, source_listing_id=sid, url=f"https://example.invalid/ilan/{sid}",
        visibility=Visibility.ALERT_ONLY if marketplace else Visibility.FULL_INVENTORY, make="Renault",
        model="Clio", engine_text="1.0 TCe X-Tronic", model_year=2020, km=85_000, city="Konya",
        seller_type=SellerType.CORPORATE_FIXED, listing_date=listing_date, extra={"baseline": baseline},
    )
    lid = await repo.upsert_listing(db, listing)
    price = PriceInfo(raw="1.100.000 TL", status=PriceStatus.NAKIT, amount=1_100_000, cash=1_100_000)
    await repo.add_observation(db, lid, price=price, km=85_000, channel=channel)
    await repo.save_evaluation(db, lid, Evaluation(
        listing_id=lid, stage=Stage.QUICK, category=category, rule_row=rule_row,
        scores=Scores(r=r, distance_km=0.0, row_level=row_level, extra=dict(extra or {})),
        created_at=now() - timedelta(hours=hours_ago),
    ))
    return lid


async def _mixed(db: Database) -> dict[str, int]:
    """Every verdict, known and unknown r, different ages; name -> listing id."""
    return {
        "alinir_small": await _seed(db, Category.ALINIR, r=-0.08, hours_ago=1),
        "alinir_big": await _seed(db, Category.ALINIR, r=-0.20, hours_ago=5),
        "alinir_unknown": await _seed(db, Category.ALINIR, r=None, hours_ago=0.5),
        "ara_small": await _seed(db, Category.ARA, r=-0.05, hours_ago=0.7),
        "riskli": await _seed(db, Category.RISKLI_UCUZ, r=-0.30, hours_ago=6),
        "ara_big": await _seed(db, Category.ARA, r=-0.12, hours_ago=3),
        "ara_unknown_old": await _seed(db, Category.ARA, r=None, hours_ago=7),
        "ara_unknown_new": await _seed(db, Category.ARA, r=None, hours_ago=2),
        "scam": await _seed(db, Category.DOLANDIRICILIK, r=-0.45, hours_ago=0.2),
        "hood": await _seed(db, Category.ALINMAZ, r=-0.35, hours_ago=0.3, rule_row=1,
                            extra={"hard_rule_reject": True, "hidden": True, "hidden_reason": "kaput değişen"}),
        "pending_old": await _seed(db, Category.ARA, r=-0.40, hours_ago=8, row_level=True, rule_row=5),
        "pending_new": await _seed(db, Category.ARA, r=0.10, hours_ago=0.4, row_level=True, rule_row=5),
        "no_old": await _seed(db, Category.ALINMAZ, r=-0.50, hours_ago=9),
        "no_new": await _seed(db, Category.ALINMAZ, r=0.10, hours_ago=0.1),
        "no_mid": await _seed(db, Category.ALINMAZ, r=None, hours_ago=4),
    }


def _sequence(html: str) -> list[str]:
    """Group headings ('#key') and listing ids in page order (a card links its listing twice)."""
    tokens: list[str] = []
    for heading, listing_id in _TOKEN_RE.findall(html):
        token = f"#{heading}" if heading else listing_id
        if not tokens or tokens[-1] != token:
            tokens.append(token)
    return tokens


def _headings(html: str) -> list[str]:
    return [re.sub(r"<[^>]+>", "", text).strip() for text in _HEAD_RE.findall(html)]


def _grouped(*parts: str | int) -> list[str]:
    return [p if isinstance(p, str) else str(p) for p in parts]


def _card(listing_id: int, category: Category | None, **scores: object) -> VerdictCard:
    return VerdictCard(listing=make_listing(id=listing_id),
                       evaluation=make_evaluation(listing_id=listing_id, category=category,
                                                  scores=Scores(r=-0.1, **scores)))


# --------------------------------------------------------------------------- queries


def test_the_grouped_sort_is_the_default() -> None:
    assert GROUP_SORT == "grup" and ListFilter().sort == "grup" and ListFilter().grouped
    assert ListFilter.parse().sort == "grup" and ListFilter.parse(sirala="yok").sort == "grup"
    assert ListFilter.parse(sirala="grup") == ListFilter()
    assert ListFilter().query() == {}  # the default sort is left out of links
    assert ListFilter.parse(sirala="son").query() == {"sirala": "son"} and not ListFilter(sort="son").grouped
    assert list(SORT_LABELS_TR) == ["grup", "olur", "son", "karar", "fiyat", "km", "tarih"]  # first in the menu
    assert ListFilter.parse(grup="inceleme").groups == ("inceleme",)
    assert ListFilter.parse(grup="inceleme").query() == {"grup": "inceleme"}
    assert ListFilter.parse(grup="yok").groups == ()
    assert ListFilter.parse(grup="inceleniyor").groups == ()  # round 5: no ⏳ group any more


def test_verdict_groups_and_group_counts() -> None:
    assert [(g.key, g.title, g.heading) for g in VERDICT_GROUPS] == [
        ("alinabilir", "Alınabilir", "⭐/✅ Alınabilir"), ("aranacaklar", "Aranacaklar", "📞 Aranacaklar"),
        ("inceleme", "İnceleme", "🔍 İnceleme"), ("alinmaz", "Alınmaz", "❌ Alınmaz")]  # U25; round 5: no ⏳ group
    for category in (Category.ALINIR, Category.ARA, Category.RISKLI_UCUZ, Category.ALINMAZ):
        assert sum(category in g.categories for g in VERDICT_GROUPS) == 1, category
    middle = VERDICT_GROUPS[1]
    assert verdict_group(Category.ARA) is verdict_group("RISKLI_UCUZ") is middle
    assert verdict_group(Category.DOLANDIRICILIK) is None  # hidden (U15)
    assert verdict_group(Category.ALINIR) is VERDICT_GROUPS[0]
    assert verdict_group("ALINMAZ") is VERDICT_GROUPS[3]
    assert verdict_group(None) is None and verdict_group("YOK") is None
    counts = {Category.ALINIR: 2, Category.ARA: 3, Category.RISKLI_UCUZ: 1, Category.DOLANDIRICILIK: 1,
              Category.ALINMAZ: 4}
    assert group_counts(counts) == {"alinabilir": 2, "aranacaklar": 4, "inceleme": 0, "alinmaz": 4}
    assert group_counts(counts, (Category.RISKLI_UCUZ,)) == {"alinabilir": 0, "aranacaklar": 1, "inceleme": 0,
                                                            "alinmaz": 0}


async def test_default_order_groups_then_discount_then_newest(db: Database) -> None:
    ids = await _mixed(db)
    page = await queries.listing_page(db, ListFilter())
    assert [r.listing_id for r in page.rows] == [ids[k] for k in EXPECTED]
    assert page.total == 11
    assert page.group_counts == {"alinabilir": 3, "aranacaklar": 5, "inceleme": 0, "alinmaz": 3}
    only_ara = await queries.listing_page(db, ListFilter(categories=(Category.ARA,)))
    ara_order = ("ara_big", "ara_small", "ara_unknown_new", "ara_unknown_old")
    assert [r.listing_id for r in only_ara.rows] == [ids[k] for k in ara_order]
    # the heading counts follow the category filter, the chips do not
    assert only_ara.group_counts == {"alinabilir": 0, "aranacaklar": 4, "inceleme": 0, "alinmaz": 0}
    assert only_ara.chip_counts == page.group_counts
    assert (await queries.listing_page(db, ListFilter(), with_counts=False)).group_counts == {}
    assert await queries.pending_count(db) == 2  # round 5: '⏳ Okunuyor: 2', never listed
    # the other orders know no groups; hidden and unread listings are never in the lists
    son = [r.listing_id for r in (await queries.listing_page(db, ListFilter(sort="son"))).rows]
    assert son == [ids[k] for k in ("no_new", "alinir_unknown", "ara_small", "alinir_small",
                                    "ara_unknown_new", "ara_big", "no_mid", "alinir_big", "riskli",
                                    "ara_unknown_old", "no_old")]
    assert ids["scam"] not in son and ids["hood"] not in son
    assert ids["pending_new"] not in son and ids["pending_old"] not in son


def test_group_cards_splits_a_page_and_marks_a_continued_group() -> None:
    inceleme = {"inceleme": {"reason": "sol ön çamurluk değişen", "source": "kural"}, "authority": "inceleme"}
    cards = [_card(1, Category.ALINIR), _card(2, Category.ARA), _card(3, Category.ARA, extra=inceleme),
             _card(4, Category.ALINMAZ)]
    totals = {"alinabilir": 1, "aranacaklar": 5, "inceleme": 2, "alinmaz": 9}
    first = group_cards(cards, totals=totals)
    assert [(g.key, g.heading, [c.listing_id for c in g.cards], g.total, g.continued) for g in first] == [
        ("alinabilir", "⭐/✅ Alınabilir", [1], 1, False), ("aranacaklar", "📞 Aranacaklar", [2], 5, False),
        ("inceleme", "🔍 İnceleme", [3], 2, False), ("alinmaz", "❌ Alınmaz", [4], 9, False)]
    assert group_cards(cards[1:3], offset=2, totals=totals)[0].continued  # 1 ALINIR + 1 ARA row on page 1
    assert not group_cards(cards[1:3], offset=1, totals=totals)[0].continued  # page starts with the group
    assert not group_cards([cards[3]], offset=8, totals=totals)[0].continued  # 1 + 5 + 2 rows before 'Alınmaz'
    assert group_cards([cards[3]], offset=9, totals=totals)[0].continued
    bare = group_cards(cards[1:], offset=30)  # no totals (e.g. a backend without counts)
    assert [g.total for g in bare] == [None, None, None] and not any(g.continued for g in bare)
    unsorted = group_cards([_card(5, Category.ALINMAZ), _card(6, None), _card(7, Category.ALINIR),
                            _card(8, Category.ALINMAZ)])
    assert [(g.key, g.heading, [c.listing_id for c in g.cards]) for g in unsorted] == [
        ("alinabilir", "⭐/✅ Alınabilir", [7]), ("alinmaz", "❌ Alınmaz", [5, 8]), ("diger", "Diğer", [6])]
    mine = VerdictCard(listing=make_listing(id=9, extra={"benim_kararim": "alinir"}),
                       evaluation=make_evaluation(listing_id=9, category=Category.ALINMAZ))
    assert [g.key for g in group_cards([mine])] == ["alinabilir"]  # the user's mark wins (U21)
    assert group_cards([]) == []


# --------------------------------------------------------------------------- panel pages


async def test_panel_shows_the_groups_under_headings_in_order(db: Database, settings: Settings,
                                                              paths: ResolvedPaths) -> None:
    ids = await _mixed(db)
    async with _client(make_ctx(db, settings, paths)) as ac:
        html = (await ac.get("/")).text
        flat = (await ac.get("/?sirala=son")).text
        explicit = (await ac.get("/?sirala=grup")).text
    assert _sequence(html) == _grouped("#alinabilir", *(ids[k] for k in EXPECTED[:3]),
                                       "#aranacaklar", *(ids[k] for k in EXPECTED[3:8]),
                                       "#alinmaz", *(ids[k] for k in EXPECTED[8:]))
    assert _headings(html) == ["⭐/✅ Alınabilir · 3 ilan", "📞 Aranacaklar · 5 ilan", "❌ Alınmaz · 3 ilan"]
    assert "Oluru iyi olan önce; aynı olurda en yeni karar." in html
    # round 5: the two rows waiting for their page are only counted
    assert "⏳ Okunuyor: 2 ilan" in html and "Gözcü ilan sayfasını açıp okuyunca" in html
    for key in ("pending_new", "pending_old", "scam", "hood"):  # unread rows; Elenenler
        assert f'href="/ilan/{ids[key]}"' not in html, key
    middle = html.split('id="grup-aranacaklar"', 1)[1].split('id="grup-alinmaz"', 1)[0]
    assert all(f"badge-{css}" in middle for css in ("ara", "riskli")) and "badge-dolandiricilik" not in middle
    assert "Sırala: <b>Karara göre (gruplu)</b>" in html
    assert "🔍 İnceleme (0)" in html and "⭐/✅ Alınabilir (3)" in html and "Tümü (11)" in html  # group chips
    assert "İnceleniyor (" not in html
    assert _sequence(explicit) == _sequence(html)
    # any other sort: one plain table, no headings
    assert 'class="group-head' not in flat and "Sırala: <b>Son karar</b>" in flat
    assert _sequence(flat)[0] == str(ids["no_new"]) and len(_sequence(flat)) == 11


async def test_a_group_chip_shows_one_group(db: Database, settings: Settings, paths: ResolvedPaths) -> None:
    ids = await _mixed(db)
    async with _client(make_ctx(db, settings, paths)) as ac:
        html = (await ac.get("/?grup=aranacaklar")).text
    assert _sequence(html) == _grouped("#aranacaklar", *(ids[k] for k in EXPECTED[3:8]))
    assert 'class="chip chip-aranacaklar active"' in html and "Tümü (11)" in html


async def test_benim_kararim_regroups_a_listing_and_shows_next_to_the_verdict(
        db: Database, settings: Settings, paths: ResolvedPaths) -> None:
    ids = await _mixed(db)
    async with _client(make_ctx(db, settings, paths)) as ac:
        token = CSRF_RE.search((await ac.get("/")).text)
        assert token
        moved = await ac.post(f"/ilan/{ids['no_new']}/kararim",
                              data={"csrf": token.group(1), "karar": "alinir", "geri": "/?f=eski"})
        assert moved.status_code == 303 and moved.headers["location"].startswith("/?f=")
        html = (await ac.get(moved.headers["location"])).text
        assert "Benim kararım: ✅ Alınır (panelde bu gruba alındı)." in html  # the flash of this action
        assert _sequence(html)[:5] == _grouped("#alinabilir", ids["alinir_big"], ids["alinir_small"],
                                               ids["no_new"], ids["alinir_unknown"])  # known r first
        assert "Benim kararım: ✅ Alınır" in html and "badge-mine" in html
        # the user takes a hidden listing back; then removes the mark again
        await ac.post(f"/ilan/{ids['hood']}/kararim", data={"csrf": token.group(1), "karar": "ara"})
        assert f'href="/ilan/{ids["hood"]}"' in (await ac.get("/?grup=aranacaklar")).text
        await ac.post(f"/ilan/{ids['hood']}/kararim", data={"csrf": token.group(1), "karar": "sil"})
        assert f'href="/ilan/{ids["hood"]}"' not in (await ac.get("/")).text
        listing = await repo.get_listing(db, ids["hood"])
        assert listing is not None and "benim_kararim" not in listing.extra
        bad = await ac.post(f"/ilan/{ids['hood']}/kararim", data={"csrf": token.group(1), "karar": "belki"})
        assert "Geçersiz karar." in (await ac.get(bad.headers["location"])).text


async def test_tabs_and_filters_work_on_top_of_the_grouping(db: Database, settings: Settings,
                                                            paths: ResolvedPaths) -> None:
    today = now().date()
    recent, old = today - timedelta(days=2), today - timedelta(days=40)
    s_alinir = await _seed(db, Category.ALINIR, r=-0.10, baseline=True, listing_date=old)
    s_ara = await _seed(db, Category.ARA, r=-0.15, baseline=True, listing_date=recent)
    t_ara = await _seed(db, Category.ARA, r=-0.20, source=ListingSource.TOYOTA, listing_date=recent)
    t_no = await _seed(db, Category.ALINMAZ, r=0.05, hours_ago=3, source=ListingSource.TOYOTA,
                       listing_date=old)
    m_alinir = await _seed(db, Category.ALINIR, r=-0.25, source=ListingSource.SAHIBINDEN, channel="imap",
                           listing_date=recent)
    m_no = await _seed(db, Category.ALINMAZ, r=None, hours_ago=1, source=ListingSource.SAHIBINDEN,
                       channel="imap", listing_date=recent)
    async with _client(make_ctx(db, settings, paths)) as ac:
        async def seq(url: str) -> list[str]:
            return _sequence((await ac.get(url)).text)

        assert await seq("/?gorunum=stok") == _grouped("#alinabilir", s_alinir, "#aranacaklar", s_ara)
        assert await seq("/?gorunum=yeni") == _grouped("#alinabilir", m_alinir, "#aranacaklar", t_ara,
                                                       "#alinmaz", m_no, t_no)
        assert await seq("/?gun=15") == _grouped("#alinabilir", m_alinir, "#aranacaklar", t_ara, s_ara,
                                                 "#alinmaz", m_no)
        assert await seq("/?kaynak=eposta") == _grouped("#alinabilir", m_alinir, "#alinmaz", m_no)
        assert await seq("/?kaynak=toyota") == _grouped("#aranacaklar", t_ara, "#alinmaz", t_no)
        assert await seq("/?gorunum=yeni&gun=15&kaynak=eposta") == _grouped("#alinabilir", m_alinir,
                                                                            "#alinmaz", m_no)
        only_ara = (await ac.get("/?kategori=ARA")).text
        assert _sequence(only_ara) == _grouped("#aranacaklar", t_ara, s_ara)
        assert _headings(only_ara) == ["📞 Aranacaklar · 2 ilan"]  # the chip's category only
        stock = (await ac.get("/?gorunum=stok")).text
        assert _headings(stock) == ["⭐/✅ Alınabilir · 1 ilan", "📞 Aranacaklar · 1 ilan"]
        # links keep the filters and leave the default sort out
        assert 'href="/?gorunum=stok&amp;gun=15"' in stock and "sirala=grup" not in stock
        assert 'href="/?gorunum=stok"' in stock  # the sort menu's default entry
        assert "Tümü (2)" in stock and "📞 Aranacaklar (1)" in stock
        empty = (await ac.get("/?gorunum=stok&kaynak=eposta")).text
        assert "Bu süzgeçle karar yok." in empty and 'class="group-head' not in empty


async def test_paging_keeps_the_order_and_repeats_the_heading(db: Database, settings: Settings,
                                                              paths: ResolvedPaths,
                                                              monkeypatch: pytest.MonkeyPatch) -> None:
    a = [await _seed(db, Category.ALINIR, r=r, hours_ago=1) for r in (-0.30, -0.25, -0.20)]
    risk = await _seed(db, Category.RISKLI_UCUZ, r=-0.40)
    ara = await _seed(db, Category.ARA, r=-0.10)
    n_new = await _seed(db, Category.ALINMAZ, hours_ago=1)
    n_old = await _seed(db, Category.ALINMAZ, hours_ago=2)
    everything = [r.listing_id for r in (await queries.listing_page(db, ListFilter(), limit=200)).rows]
    assert everything == [*a, risk, ara, n_new, n_old]
    ctx = make_ctx(db, settings, paths)
    monkeypatch.setattr(backend_mod, "PAGE_SIZE", 4)
    async with _client(ctx) as ac:
        first, second = (await ac.get("/")).text, (await ac.get("/?sayfa=2")).text
        past_the_end = (await ac.get("/?sayfa=9")).text
    assert _sequence(first) == _grouped("#alinabilir", *a, "#aranacaklar", risk)
    assert _headings(first) == ["⭐/✅ Alınabilir · 3 ilan", "📞 Aranacaklar · 2 ilan"]
    assert 'href="/?sayfa=2"' in first and "(devamı)" not in first
    assert _sequence(second) == _grouped("#aranacaklar", ara, "#alinmaz", n_new, n_old)
    assert _headings(second) == ["📞 Aranacaklar (devamı) · 2 ilan", "❌ Alınmaz · 2 ilan"]
    assert "Sayfa 2 / 2" in second and _headings(past_the_end) == _headings(second)
    pages = [t for html in (first, second) for t in _sequence(html) if not t.startswith("#")]
    assert pages == [str(i) for i in everything]  # the pages follow the global order
    backend = PanelBackend(ctx)  # a page that starts exactly where a group starts is not a continuation
    two = await backend.panel_page(ListFilter(), page=2, page_size=3)
    assert [(g.key, [c.listing_id for c in g.cards], g.continued) for g in two.groups] == [
        ("aranacaklar", [risk, ara], False), ("alinmaz", [n_new], False)]
    three = await backend.panel_page(ListFilter(), page=3, page_size=3)
    assert [(g.key, [c.listing_id for c in g.cards], g.continued) for g in three.groups] == [
        ("alinmaz", [n_old], True)]
    assert three.offset == 6 and three.group_counts == {"alinabilir": 3, "aranacaklar": 2, "inceleme": 0,
                                                        "alinmaz": 2}


def test_group_headings_are_styled_for_phones_too() -> None:
    css = (STATIC_DIR / "style.css").read_text(encoding="utf-8")
    head = css.split(".group-head {", 1)[1].split("}", 1)[0]
    assert "flex-wrap: wrap" in head and "font-size" in head  # a long heading wraps, never scrolls sideways
    for group in VERDICT_GROUPS:
        assert f".group-{group.key} {{" in css, group.key
        assert f".chip-{group.key} {{" in css, group.key


def test_the_panel_is_laid_out_for_full_hd_and_2k_screens() -> None:
    """U21: fluid font size, a wider page on 1920x1080 and on 2560x1440 (not only phones)."""
    css = (STATIC_DIR / "style.css").read_text(encoding="utf-8")
    assert "font: clamp(" in css and "max-width: var(--page-max)" in css
    assert "@media (min-width: 1600px)" in css and "@media (min-width: 2200px)" in css
    wide = css.split("@media (min-width: 2200px)", 1)[1].split("\n}\n", 1)[0]
    assert "--page-max: 2100px" in wide and ".thumb, .thumb img" in wide
    full_hd = css.split("@media (min-width: 1600px)", 1)[1].split("\n}\n", 1)[0]
    assert "--page-max: 1560px" in full_hd


# --------------------------------------------------------------------------- bot lists and digest


async def test_bot_lists_keep_the_flat_verdict_order(db: Database) -> None:
    """/stok and /bugun keep sort 'karar' (verdict rank first, not the panel groups); ⏳ İnceleniyor and
    hidden listings are never in them (U15/U16)."""
    s_alinir = await _seed(db, Category.ALINIR, r=-0.05, baseline=True)
    s_ara = await _seed(db, Category.ARA, r=-0.20, baseline=True)
    s_risk = await _seed(db, Category.RISKLI_UCUZ, r=-0.40, baseline=True)
    await _seed(db, Category.DOLANDIRICILIK, r=-0.50, baseline=True)  # not a call candidate
    await _seed(db, Category.ARA, r=-0.60, baseline=True, row_level=True, rule_row=5)  # ⏳ waits for the detail
    assert [r.listing_id for r in await queries.stock_rows(db)] == [s_alinir, s_ara, s_risk]
    t_ara = await _seed(db, Category.ARA, r=-0.10, hours_ago=0)
    t_risk = await _seed(db, Category.RISKLI_UCUZ, r=-0.30, hours_ago=0)
    await _seed(db, Category.ARA, r=-0.30, hours_ago=0, row_level=True, rule_row=5)
    assert [r.listing_id for r in await queries.today_rows(db)] == [t_ara, t_risk]


async def test_evening_alinmaz_section_stays_newest_first(db: Database, settings: Settings) -> None:
    at = datetime.now(tr_tz()).replace(hour=21, minute=30, second=0, microsecond=0)
    for model, hour, r in (("Auris", 9, -0.40), ("Avensis", 12, 0.20), ("Camry", 15, None)):
        await seed_listing(db, model=model, category=Category.ALINMAZ, r=r, created_at=at.replace(hour=hour))
    await seed_listing(db, model="Yaris", category=Category.ALINMAZ, r=-0.3, created_at=at.replace(hour=16),
                       rule_row=1)  # a hard-rule failure: Elenenler (U15), counted in section 5
    report = await evening_digest(db, settings, at=at)
    section = report.split("6) Bugün ❌ ALINMAZ: 3 ilan</b>", 1)[1]
    assert section.index("Camry") < section.index("Avensis") < section.index("Auris") and "Yaris" not in section
    assert "Kesin kurala takılan (kaput, tavan, direk, ağır hasar, şüpheli …) 1 ilan: panel → Elenenler" in report
