"""decisions.md U33 end to end: Intercity shows ALL its Toyotas, at once.

Real YAML config (``sources.intercity.makes: [Toyota]``, ``show_all: true``), temp data dir, an HTTP
client that fails on any use. Listings come from the synthetic search fixture
tests/fixtures/sources/new/intercity_search_toyota.json through the source's own mapper.
"""

from __future__ import annotations

import json
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import pytest
from helpers_valuation import SAMPLE_ROWS, write_inline_xlsx

from kelepir.app.main import build_context, close_context
from kelepir.app.pipeline import SHOW_ALL_CARD_KEY, Pipeline, scope_flags
from kelepir.config.settings import Secrets
from kelepir.core.context import AppContext
from kelepir.core.enums import Category, Delivery, ListingSource
from kelepir.core.models import RawListing
from kelepir.core.timeutil import now, to_db
from kelepir.db import repo
from kelepir.notify import actions, notice, queries, takip
from kelepir.notify import verdicts as vv
from kelepir.rules.filters import SHOW_ALL_NOTE_PREFIX
from kelepir.sources.intercity import to_raw_listing
from kelepir.valuation import tsb

NEW = Path(__file__).resolve().parent / "fixtures" / "sources" / "new"


class ForbiddenHttp:
    """ctx.http stand-in: any use is a test failure."""

    def __getattr__(self, name: str) -> Any:
        raise AssertionError(f"unexpected HTTP use: http.{name}")

    async def aclose(self) -> None:
        return None


def _set_intercity(ctx: AppContext, *, makes: list[str], show_all: bool) -> None:
    settings = ctx.config.settings
    section = settings.sources.intercity.model_copy(update={"makes": makes, "show_all": show_all})
    sources = settings.sources.model_copy(update={"intercity": section})
    actions.replace_config(ctx, settings=settings.model_copy(update={"sources": sources}))


@pytest.fixture
async def ictx(tmp_env: dict[str, str], tmp_path: Path) -> AsyncIterator[AppContext]:
    ctx = await build_context()
    await ctx.http.aclose()
    ctx.http = ForbiddenHttp()
    await tsb.import_xlsx(ctx.db, write_inline_xlsx(tmp_path / "202611R3.xlsx", SAMPLE_ROWS))
    settings = ctx.config.settings
    actions.replace_config(ctx, secrets=Secrets.model_validate({"telegram": {"token": "1:A", "chat_id": 5}}),
                           settings=settings.model_copy(update={"telegram": settings.telegram.model_copy(
                               update={"enabled": True})}))
    assert ctx.config.settings.sources.intercity.makes == ["Toyota"]  # config/settings.yaml (U33)
    assert ctx.config.settings.sources.intercity.show_all
    try:
        yield ctx
    finally:
        await close_context(ctx)


def _pipeline(ctx: AppContext) -> Pipeline:
    assert isinstance(ctx.pipeline, Pipeline)
    return ctx.pipeline


def _rows() -> list[dict[str, Any]]:
    pages = json.loads((NEW / "intercity_search_toyota.json").read_text(encoding="utf-8"))["pages"]
    return [row for page in pages.values() for row in page["results"]]


def _raw(number: str, **changes: Any) -> RawListing:
    row = next(r for r in _rows() if r["no"] == number)
    listing = to_raw_listing({**row, **changes})
    assert listing is not None
    extra = {k: v for k, v in listing.extra.items() if k != "photos"}  # no photo downloads here
    return listing.model_copy(update={"extra": extra})


async def _cards(ctx: AppContext) -> dict[int, dict[str, Any]]:
    rows = await ctx.db.fetchall("SELECT listing_id, payload_json FROM outbox WHERE kind = 'verdict' ORDER BY id")
    return {int(r["listing_id"]): json.loads(r["payload_json"]) for r in rows}


async def _group(ctx: AppContext, listing_id: int) -> str | None:
    listing = await repo.get_listing(ctx.db, listing_id)
    evaluation = await repo.latest_evaluation(ctx.db, listing_id)
    python = vv.group_key(listing, evaluation)
    row = await ctx.db.fetchone(f"SELECT {queries.GROUP_SQL} AS g FROM listing l {queries._LATEST_EVAL_JOIN} "
                                "WHERE l.id = ?", (listing_id,))
    assert row is not None and row["g"] == python  # the SQL mirror agrees (notify.queries)
    return python


# --------------------------------------------------------------------------- pure parts


def test_scope_flags(settings: Any) -> None:
    assert scope_flags(settings, ListingSource.INTERCITY, "TOYOTA", user_sent=False) == {
        vv.SHOW_ALL_KEY: True, vv.OUT_OF_SCOPE_KEY: None}
    assert scope_flags(settings, ListingSource.INTERCITY, "Fiat", user_sent=False) == {
        vv.SHOW_ALL_KEY: None, vv.OUT_OF_SCOPE_KEY: True}
    # a link the user sent himself is never hidden
    assert scope_flags(settings, ListingSource.INTERCITY, "Fiat", user_sent=True)[vv.OUT_OF_SCOPE_KEY] is None
    assert scope_flags(settings, ListingSource.RENEW, "Fiat", user_sent=False) == {}  # other sources: untouched


# --------------------------------------------------------------------------- every new Toyota, at once


async def test_every_new_toyota_is_listed_with_a_loud_card_and_a_notice(ictx: AppContext) -> None:
    raws = [_raw(no) for no in ("700101", "700102", "700103", "700104")]
    result = await _pipeline(ictx).process_raw_listings(raws)
    assert not result.errors and len(result.listing_ids) == 4
    cards = await _cards(ictx)
    notices = {n.listing_id: n for n in await notice.unread_notices(ictx.db)}
    for lid, evaluation in zip(result.listing_ids, result.evaluations, strict=True):
        assert evaluation.category is not None and evaluation.scores.extra[SHOW_ALL_CARD_KEY] is True
        assert evaluation.delivery is Delivery.LOUD
        assert await _group(ictx, lid) is not None  # in the main lists, whatever the verdict
        assert cards[lid]["show_all"] is True and cards[lid]["delivery"] == Delivery.LOUD.value
        assert notices[lid].kind == notice.KIND_NEW and notices[lid].text.startswith("🆕 Yeni Intercity ilanı")
    # the 9.5 M Camry: far outside the price band, still evaluated and shown, the band is a note
    camry = result.evaluations[3]
    assert camry.filter_result is not None and camry.filter_result.passed
    assert any(SHOW_ALL_NOTE_PREFIX in (r.message or "") for r in camry.filter_result.flags)
    page = await queries.listing_page(ictx.db, queries.ListFilter.parse(kaynak="intercity"), limit=100)
    assert {r.listing_id for r in page.rows} == set(result.listing_ids)
    # the next evaluation is no new announcement
    again = await _pipeline(ictx).process_raw_listings([_raw("700101")])
    assert not again.evaluations or not again.evaluations[0].scores.extra.get(SHOW_ALL_CARD_KEY)
    assert len(await notice.unread_notices(ictx.db)) == 4


@pytest.mark.parametrize(("changes", "needle"), [
    ({"yakit_turu": "Benzin & LPG"}, "lpg"),  # F4 (filters): LPG is always rejected
    ({"ekspertiz": {"kaput": "changed"}}, "kaput"),  # R (decision): a changed bonnet hides the car
])
async def test_a_hard_rule_toyota_is_a_visible_alinmaz_with_its_reason(ictx: AppContext, changes: dict[str, Any],
                                                                       needle: str) -> None:
    result = await _pipeline(ictx).process_raw_listings([_raw("700101", **changes)])
    lid, evaluation = result.listing_ids[0], result.evaluations[0]
    assert evaluation.category is Category.ALINMAZ and vv.is_hidden(evaluation)
    reason = vv.hidden_reason(evaluation)
    assert reason and needle in reason.lower()
    assert await _group(ictx, lid) == vv.GROUP_ALINMAZ
    card = (await _cards(ictx))[lid]
    assert card["show_all"] is True and card["category"] == Category.ALINMAZ.value
    assert "🚫 " in card["card"] and needle in card["card"].lower()
    # never on 'Elenenler' (it is in the main list) and never counted there
    assert lid not in {r.listing_id for r in await queries.hidden_rows(ictx.db, since=evaluation.created_at)}
    # U24: the AI never reviews or overrides it
    assert vv.ai_review(await repo.get_listing(ictx.db, lid), evaluation).state == "yok"


async def test_a_baseline_toyota_gets_no_announcement(ictx: AppContext) -> None:
    raw = _raw("700102")
    raw = raw.model_copy(update={"extra": {**raw.extra, "baseline": True}})
    result = await _pipeline(ictx).process_raw_listings([raw])
    assert not result.evaluations[0].scores.extra.get(SHOW_ALL_CARD_KEY)
    assert await notice.unread_notices(ictx.db) == []
    assert await _group(ictx, result.listing_ids[0]) is not None  # still listed


# --------------------------------------------------------------------------- other makes


async def test_other_makes_are_hidden_not_deleted_and_follow_the_setting(ictx: AppContext) -> None:
    pipeline = _pipeline(ictx)
    _set_intercity(ictx, makes=[], show_all=True)  # every make, every listing shown
    fiat = (await pipeline.process_raw_listings([_raw("700199")])).listing_ids[0]
    assert await _group(ictx, fiat) is not None
    _set_intercity(ictx, makes=["Toyota"], show_all=True)
    summary = await pipeline.apply_source_scope(source="intercity")
    assert summary["changed"] == 1
    stored = await repo.get_listing(ictx.db, fiat)
    assert stored is not None and vv.out_of_scope(stored)  # kept in the database
    assert await _group(ictx, fiat) is None
    page = await queries.listing_page(ictx.db, queries.ListFilter.parse(kaynak="intercity"), limit=100)
    assert fiat not in {r.listing_id for r in page.rows}
    assert (await pipeline.apply_source_scope(source="intercity"))["changed"] == 0  # idempotent
    # a new Fiat row never gets a card or a notice
    told = len(await notice.unread_notices(ictx.db))
    again = await pipeline.process_raw_listings([_raw("700199", no="700198")])
    assert again.listing_ids and await _group(ictx, again.listing_ids[0]) is None
    assert again.listing_ids[0] not in await _cards(ictx) and len(await notice.unread_notices(ictx.db)) == told
    # back to every make: listed again
    _set_intercity(ictx, makes=[], show_all=True)
    await pipeline.apply_source_scope(source="intercity")
    assert await _group(ictx, fiat) is not None


# --------------------------------------------------------------------------- sold / price news


async def test_sale_and_price_changes_of_a_toyota_are_told(ictx: AppContext) -> None:
    pipeline = _pipeline(ictx)
    lid = (await pipeline.process_raw_listings([_raw("700103")])).listing_ids[0]
    assert await takip.check_all(ictx) == 0  # first sight: its arrival was announced already
    await pipeline.process_raw_listings([_raw("700103", tahmini_satis_fiyati="1450000")])
    assert await takip.check_all(ictx) == 1
    texts = [n.text for n in await notice.unread_notices(ictx.db) if n.listing_id == lid]
    assert any(t.startswith("📉 Fiyat düştü") for t in texts)
    listing = await repo.get_listing(ictx.db, lid)
    assert listing is not None
    await pipeline._set_extra(listing, {"removed_at": to_db(now())})  # what run_source's removal does
    assert await takip.check_all(ictx) == 1
    texts = [n.text for n in await notice.unread_notices(ictx.db) if n.listing_id == lid]
    assert any("Intercity" in t and "Toyota ilanı satılmış" in t for t in texts)
    outbox = await ictx.db.fetchall("SELECT payload_json FROM outbox WHERE kind = 'text' ORDER BY id")
    html = [json.loads(r["payload_json"])["texts"][0] for r in outbox]
    assert any("Toyota ilanı" in h and "satılmış" in h for h in html)
    assert all(json.loads(r["payload_json"])["silent"] is False for r in outbox)
