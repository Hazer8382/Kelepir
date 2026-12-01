"""U25 '🔍 İnceleme' (decisions.md, 2026-11-30 evening): the panel page lists the cars the user decides
with one click (✅ Alınır / 📞 Ara / ❌ Alınmaz), each with its reason in one line; the nav shows the
count; a click is a CSRF-protected same-origin POST that comes back to the page; the decision is stored
(listing.extra benim_kararim + a user_outcome row) and wins over any later evaluation and the AI."""

from __future__ import annotations

import re
from datetime import timedelta

import httpx
from helpers_ui import make_ctx, seed_listing

from kelepir.config.settings import ResolvedPaths, Settings
from kelepir.core.context import AppContext
from kelepir.core.enums import Category, Stage
from kelepir.core.models import Evaluation, Reason, Scores
from kelepir.core.timeutil import now
from kelepir.db import repo
from kelepir.db.connection import Database
from kelepir.notify import queries
from kelepir.notify import verdicts as vv
from kelepir.ui.app import create_app

BASE = "http://127.0.0.1:8765"
CSRF_RE = re.compile(r'name="csrf" value="([^"]+)"')
REASON = "sol ön çamurluk değişen: kararı sen ver (kalibrasyon #4'te böyle bir Megane alındı)"


def _client(ctx: AppContext, *, origin: str = BASE) -> httpx.AsyncClient:
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=create_app(ctx)), base_url=BASE,
                             headers={"Origin": origin})


async def _inceleme(db: Database, **extra: object) -> int:
    """A listing whose latest evaluation is U25 İnceleme (category ARA, scores.extra.inceleme)."""
    lid = await seed_listing(db, model="Megane", engine="1.3 TCe", category=Category.ARA)
    scores = Scores(r=-0.12, distance_km=0.0, extra={
        "authority": "inceleme", "inceleme": {"reason": REASON, "reasons": [REASON], "source": "kural"},
        "ai": {"verdict": "ALINIR", "short_reason": "Fiyatı iyi; çamurluk değişimi podye sorulmalı.",
               "strong": False, "details": None}, **extra})
    await repo.save_evaluation(db, lid, Evaluation(listing_id=lid, stage=Stage.DEEP, category=Category.ARA,
                                                   rule_row=6, scores=scores,
                                                   reasons=[Reason(code="inceleme", message=REASON)]))
    return lid


async def test_the_inceleme_page_has_one_click_buttons(db: Database, settings: Settings,
                                                       paths: ResolvedPaths) -> None:
    lid = await _inceleme(db)
    other = await seed_listing(db, category=Category.ARA)  # an ordinary 📞: not on this page
    async with _client(make_ctx(db, settings, paths)) as ac:
        html = (await ac.get("/inceleme")).text
        panel = (await ac.get("/")).text
    assert f'action="/ilan/{lid}/kararim"' in html and f'href="/ilan/{other}"' not in html
    for value, label in (("alinir", "Alınır"), ("ara", "Ara"), ("alinmaz", "Alınmaz")):
        assert f'name="karar" value="{value}"' in html and label in html, value
    assert '<input type="hidden" name="geri" value="/inceleme">' in html and CSRF_RE.search(html)
    assert "🔍 sol ön çamurluk değişen" in html  # the reason in one line
    assert "🤖 Yapay zekânın görüşü" in html  # the AI's opinion is advisory only
    assert 'href="/inceleme"' in panel and 'class="nav-count"' in panel  # nav entry with its count
    assert "🔍 İnceleme (1)" in panel  # the panel chip


async def test_one_click_needs_csrf_and_same_origin_and_comes_back(db: Database, settings: Settings,
                                                                   paths: ResolvedPaths) -> None:
    lid = await _inceleme(db)
    ctx = make_ctx(db, settings, paths)
    async with _client(ctx) as ac:
        token = CSRF_RE.search((await ac.get("/inceleme")).text)
        assert token
        refused = await ac.post(f"/ilan/{lid}/kararim", data={"csrf": "yanlis", "karar": "alinir", "geri": "/inceleme"})
        assert refused.status_code == 403
        async with _client(ctx, origin="https://evil.example") as foreign:
            cross = await foreign.post(f"/ilan/{lid}/kararim",
                                       data={"csrf": token.group(1), "karar": "alinir", "geri": "/inceleme"})
            assert cross.status_code == 403
        listing = await repo.get_listing(db, lid)
        assert listing is not None and vv.USER_VERDICT_KEY not in listing.extra  # nothing changed
        done = await ac.post(f"/ilan/{lid}/kararim",
                             data={"csrf": token.group(1), "karar": "alinir", "geri": "/inceleme"})
        assert done.status_code == 303 and done.headers["location"].startswith("/inceleme")
        back = (await ac.get(done.headers["location"])).text
    assert "Benim kararım: ✅ Alınır" in back
    assert f'action="/ilan/{lid}/kararim"' not in back  # decided: it left the İnceleme list
    listing = await repo.get_listing(db, lid)
    assert listing is not None and listing.extra[vv.USER_VERDICT_KEY] == "alinir"
    outcomes = await db.fetchall("SELECT outcome, note FROM user_outcome WHERE listing_id = ?", (lid,))
    assert [o["outcome"] for o in outcomes] == ["benim_kararim:alinir"]
    assert "sistem:" in (outcomes[0]["note"] or "")  # what the system said when the user decided
    assert await queries.inceleme_count(db) == 0


async def test_the_users_decision_wins_over_a_later_evaluation_and_the_ai(db: Database, settings: Settings,
                                                                          paths: ResolvedPaths) -> None:
    keep = await _inceleme(db)
    drop = await _inceleme(db)
    ctx = make_ctx(db, settings, paths)
    async with _client(ctx) as ac:
        token = CSRF_RE.search((await ac.get("/inceleme")).text)
        assert token
        for lid, value in ((keep, "alinir"), (drop, "alinmaz")):
            reply = await ac.post(f"/ilan/{lid}/kararim", data={"csrf": token.group(1), "karar": value,
                                                                "geri": "/inceleme"})
            assert reply.status_code == 303
    # later: a re-evaluation where the AI says the opposite
    for lid, ai in ((keep, "ALINMAZ"), (drop, "ALINIR")):
        category = Category.ALINMAZ if ai == "ALINMAZ" else Category.ALINIR
        await repo.save_evaluation(db, lid, Evaluation(
            listing_id=lid, stage=Stage.DEEP, category=category, rule_row=6, created_at=now() + timedelta(minutes=5),
            scores=Scores(r=-0.12, extra={"authority": "yz", "ai": {"verdict": ai, "short_reason": "x",
                                                                       "strong": True, "details": None}})))
    kept, dropped = await repo.get_listing(db, keep), await repo.get_listing(db, drop)
    assert vv.group_key(kept, await repo.latest_evaluation(db, keep)) == vv.GROUP_ALINABILIR
    assert vv.group_key(dropped, await repo.latest_evaluation(db, drop)) is None  # Elenenler: 'Senin kararın'
    page = await queries.listing_page(db, queries.ListFilter(), limit=50)
    assert keep in {r.listing_id for r in page.rows} and drop not in {r.listing_id for r in page.rows}
    hidden = {r.listing_id for r in await queries.hidden_rows(db, since=now() - timedelta(days=1))}
    assert drop in hidden
