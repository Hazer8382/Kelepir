"""decisions.md U34: the system works without AI, searches only the focus families (Corolla Hybrid)
and sends every new focus listing to Telegram.

The suite loads ``ai`` / ``focus`` with their neutral defaults (tests/conftest.py); these tests switch
them on explicitly, like the owner's config/settings.yaml does (checked by
:func:`test_owner_config_switches_ai_off_and_focuses_on_corolla_hybrid`). Temp data dir, an HTTP client
that fails on any use, Intercity rows from tests/fixtures/sources/new/intercity_search_toyota.json
(three 2023 Corolla Hybrids, a Camry, an Egea).
"""

from __future__ import annotations

import json
from collections.abc import AsyncIterator
from datetime import datetime, time
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
import yaml
from helpers_valuation import SAMPLE_ROWS, write_inline_xlsx

from kelepir.ai import providers
from kelepir.ai.queue import JobRunner, enqueue
from kelepir.app.main import build_context, close_context
from kelepir.app.pipeline import SHOW_ALL_CARD_KEY, Pipeline, scope_flags
from kelepir.config.gozcu_whitelist import whitelist_for_config
from kelepir.config.loader import apply_overrides, load_all
from kelepir.config.settings import AiSection, FocusSection, Secrets, Settings
from kelepir.core.context import AppContext
from kelepir.core.enums import Category, Delivery, FilterStep, JobKind, JobLane, ListingSource, Visibility
from kelepir.core.models import Listing, ModelMatch, OutboxItem, RawListing
from kelepir.core.timeutil import now, to_db
from kelepir.db import repo
from kelepir.notify import actions, notice, outbox, queries, takip
from kelepir.notify import verdicts as vv
from kelepir.ops.health import collect_health
from kelepir.rules.focus import FOCUS_REASON_CODE, focus_member
from kelepir.sources.intercity import to_raw_listing
from kelepir.sources.registry import source_scope
from kelepir.valuation import tsb

REPO = Path(__file__).resolve().parents[1]
NEW = Path(__file__).resolve().parent / "fixtures" / "sources" / "new"
OWNER_FOCUS = FocusSection(families=["corolla*hybrid*"], label="Corolla Hybrid", only=True, notify_all=True)
COROLLAS = ("700101", "700102", "700103")


class ForbiddenHttp:
    """ctx.http stand-in: any use is a test failure."""

    def __getattr__(self, name: str) -> Any:
        raise AssertionError(f"unexpected HTTP use: http.{name}")

    async def aclose(self) -> None:
        return None


def _owner(settings: Settings, *, ai_off: bool = True, focus: FocusSection = OWNER_FOCUS) -> Settings:
    return settings.model_copy(update={"ai": AiSection(provider="none" if ai_off else None), "focus": focus})


def _set(ctx: AppContext, **kwargs: Any) -> None:
    actions.replace_config(ctx, settings=_owner(ctx.config.settings, **kwargs))


@pytest.fixture
async def fctx(tmp_env: dict[str, str], tmp_path: Path) -> AsyncIterator[AppContext]:
    ctx = await build_context()
    await ctx.http.aclose()
    ctx.http = ForbiddenHttp()
    await tsb.import_xlsx(ctx.db, write_inline_xlsx(tmp_path / "202611R3.xlsx", SAMPLE_ROWS))
    settings = ctx.config.settings
    actions.replace_config(ctx, secrets=Secrets.model_validate({"telegram": {"token": "1:A", "chat_id": 5}}),
                           settings=_owner(settings.model_copy(update={"telegram": settings.telegram.model_copy(
                               update={"enabled": True})})))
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


async def _analyze_jobs(ctx: AppContext) -> int:
    return int(await ctx.db.fetchval("SELECT COUNT(*) FROM job WHERE kind = 'analyze'", (), 0) or 0)


# --------------------------------------------------------------------------- the owner's config


def test_owner_config_switches_ai_off_and_focuses_on_corolla_hybrid() -> None:
    raw = yaml.safe_load((REPO / "tests" / "fixtures" / "config_ref" / "settings.yaml").read_text(encoding="utf-8"))
    settings = Settings.model_validate(raw)  # the file as it is (the suite neutralises ai / focus)
    assert settings.ai.off
    focus = settings.focus
    assert focus.only and focus.notify_all and focus.label == "Corolla Hybrid"
    models = yaml.safe_load((REPO / "tests" / "fixtures" / "config_ref" / "models.yaml").read_text(encoding="utf-8"))
    keys = [str(f["key"]) for f in models["families"]]
    chosen = [k for k in keys if focus.matches(k)]
    # every Corolla hybrid family of the catalog, nothing else (no E170/E180 hybrid family exists)
    assert chosen == ["corolla_e210_sedan_hybrid", "corolla_e210_hb_ts_hybrid"]
    assert chosen == [k for k in keys if k.startswith("corolla") and "hybrid" in k]


def test_neutral_defaults_in_code() -> None:
    s = Settings()
    assert s.ai.provider is None and not s.ai.off
    assert s.focus.families == [] and not s.focus.only_active and not s.focus.notify_active
    assert not FocusSection(families=["x"]).only_active  # only / notify_all are opt-in


def test_focus_patterns_and_ai_section() -> None:
    focus = FocusSection(families=[" Corolla*Hybrid* ", "clio5_13tce"])
    assert focus.families == ["corolla*hybrid*", "clio5_13tce"]
    assert focus.matches("corolla_e210_sedan_hybrid") and focus.matches("CLIO5_13TCE")
    assert not focus.matches("corolla_e210_sedan_16") and not focus.matches(None)
    assert AiSection(provider=" NONE ").off
    with pytest.raises(ValueError):
        AiSection(provider="gpt")


# --------------------------------------------------------------------------- AI switch


def test_settings_none_wins_over_the_profile_and_a_db_override_turns_it_off(settings: Settings) -> None:
    profile = SimpleNamespace(ai=SimpleNamespace(provider="anthropic", model="m"))
    on = SimpleNamespace(config=SimpleNamespace(settings=settings, profile=profile))
    assert providers.ai_choice(on).provider == "anthropic" and providers.ai_enabled(on)
    off = SimpleNamespace(config=SimpleNamespace(settings=_owner(settings), profile=profile))
    assert providers.ai_choice(off).provider == providers.PROVIDER_NONE and not providers.ai_enabled(off)
    # no profile (the owner's server): a DB override is enough
    overridden, errors = apply_overrides(settings, {"ai.provider": "none"})
    assert not errors and not providers.ai_enabled(SimpleNamespace(config=SimpleNamespace(
        settings=overridden, profile=None)))
    assert apply_overrides(settings, {"ai.provider": "chatgpt"})[1]  # a typo is refused (last-known-good)
    assert providers.ai_enabled(SimpleNamespace(config=SimpleNamespace(settings=settings, profile=None)))


async def test_the_queue_claims_nothing_while_the_ai_is_off(db: Any, settings: Settings) -> None:
    switch = {"on": False}
    ran: list[int] = []

    async def handler(job: Any) -> dict[str, Any]:
        ran.append(job.id)
        return {}

    runner = JobRunner(db, settings, {JobKind.ANALYZE: handler}, ai_enabled=lambda: switch["on"])
    job_id, _created = await enqueue(db, kind=JobKind.ANALYZE, lane=JobLane.U, listing_id=None, content_hash="x")
    assert await runner.run_once(JobLane.U) is None and await runner.run_once(JobLane.A) is None
    job = await repo.get_job(db, job_id)
    assert job is not None and job.state.value == "pending" and not ran  # waits, not failed
    switch["on"] = True
    assert (await runner.run_once(JobLane.U)) is not None and ran == [job_id]


# --------------------------------------------------------------------------- F1 / membership


def test_focus_membership_and_the_f1_reject(settings: Settings) -> None:
    bundle = load_all(REPO / "tests" / "fixtures" / "config_ref")
    owner = _owner(settings)
    corolla = Listing(source=ListingSource.INTERCITY, source_listing_id="1", url="https://intercity2.com/arac/1",
                      make="Toyota", model="Corolla", model_year=2024, fuel="Hibrit",
                      visibility=Visibility.ALERT_ONLY)
    # matched to a focus family
    assert focus_member(corolla, ModelMatch(family_key="corolla_e210_sedan_hybrid"), owner, bundle.models)
    # a hybrid of the same model the catalog placed elsewhere (a newer facelift / a guessed petrol family)
    assert focus_member(corolla, ModelMatch(family_key=None, candidates=["corolla_e170"]), owner, bundle.models)
    assert focus_member(corolla, ModelMatch(family_key="corolla_e210_sedan_16"), owner, bundle.models)
    petrol = corolla.model_copy(update={"fuel": "Benzin"})
    assert not focus_member(petrol, ModelMatch(family_key="corolla_e210_sedan_16"), owner, bundle.models)
    camry = corolla.model_copy(update={"model": "Camry", "fuel": "Hibrit"})
    assert not focus_member(camry, ModelMatch(family_key=None), owner, bundle.models)
    assert not focus_member(corolla, ModelMatch(family_key="corolla_e210_sedan_hybrid"), settings, bundle.models)


async def test_only_corolla_hybrids_pass_f1_and_nothing_is_sent_for_the_rest(fctx: AppContext) -> None:
    result = await _pipeline(fctx).process_raw_listings([_raw("700104"), _raw("700199")])  # Camry, Egea
    cards = await _cards(fctx)
    for lid, evaluation in zip(result.listing_ids, result.evaluations, strict=True):
        assert evaluation.category is None and evaluation.filter_result is not None
        assert evaluation.filter_result.failed_step is FilterStep.F1
        assert evaluation.filter_result.reasons[0].code == FOCUS_REASON_CODE
        assert evaluation.filter_result.reasons[0].message == "yalnız Corolla Hybrid aranıyor"
        assert await _group(fctx, lid) is None and lid not in cards
        listing = await repo.get_listing(fctx.db, lid)
        assert listing is not None and not vv.focused(listing)
    assert await notice.unread_notices(fctx.db) == []
    # a link the user sends himself is judged as usual (he asks about that car)
    asked = await _pipeline(fctx).process_raw_listings([_raw("700104", no="700777")], user_sent=True)
    fr = asked.evaluations[0].filter_result
    assert fr is None or not any(r.code == FOCUS_REASON_CODE for r in fr.reasons)


def test_focus_only_suspends_a_sources_show_all(settings: Settings) -> None:
    section = settings.sources.intercity.model_copy(update={"makes": ["Toyota"], "show_all": True})
    shown = settings.model_copy(update={"sources": settings.sources.model_copy(update={"intercity": section})})
    assert source_scope(shown, ListingSource.INTERCITY, "Toyota") == (True, True)
    assert source_scope(_owner(shown), ListingSource.INTERCITY, "Toyota") == (True, False)
    assert scope_flags(_owner(shown), ListingSource.INTERCITY, "Toyota", user_sent=False)[vv.SHOW_ALL_KEY] is None


# --------------------------------------------------------------------------- every Corolla Hybrid to Telegram


async def test_every_new_corolla_hybrid_is_one_loud_card_and_a_notice_without_ai(fctx: AppContext) -> None:
    result = await _pipeline(fctx).process_raw_listings([_raw(no) for no in COROLLAS])
    assert not result.errors and len(result.listing_ids) == 3
    cards = await _cards(fctx)
    notices = {n.listing_id: n for n in await notice.unread_notices(fctx.db)}
    for lid, evaluation in zip(result.listing_ids, result.evaluations, strict=True):
        listing = await repo.get_listing(fctx.db, lid)
        assert listing is not None and vv.focused(listing) and vv.shown_all(listing)
        assert evaluation.category is not None and evaluation.scores.extra[SHOW_ALL_CARD_KEY] is True
        assert evaluation.delivery is Delivery.LOUD
        # AI off: the rules' own verdict, no AI job, no 'AI değerlendiriyor'
        assert not vv.is_ai_pending(evaluation) and vv.summary_line(evaluation) != vv.AI_PENDING_LINE
        assert any("yapay zekâ kapalı" in r.message for r in evaluation.reasons)
        assert await _group(fctx, lid) is not None
        card = cards[lid]
        assert card["show_all"] is True and card[outbox.FOCUS_PAYLOAD_KEY] is True
        assert card["delivery"] == Delivery.LOUD.value and "AI değerlendiriyor" not in card["card"]
        assert notices[lid].kind == notice.KIND_NEW
        assert notices[lid].text.startswith("🆕 Yeni Corolla Hybrid ilanı (")
    assert await _analyze_jobs(fctx) == 0
    # the next reading is no new announcement
    again = await _pipeline(fctx).process_raw_listings([_raw("700101")])
    assert not again.evaluations or not again.evaluations[0].scores.extra.get(SHOW_ALL_CARD_KEY)
    assert len(await notice.unread_notices(fctx.db)) == 3


async def test_a_hard_rule_corolla_hybrid_is_sent_with_its_reason(fctx: AppContext) -> None:
    result = await _pipeline(fctx).process_raw_listings([_raw("700101", ekspertiz={"kaput": "changed"})])
    lid, evaluation = result.listing_ids[0], result.evaluations[0]
    assert evaluation.category is Category.ALINMAZ and vv.is_hidden(evaluation)
    assert await _group(fctx, lid) == vv.GROUP_ALINMAZ  # a visible ❌, not 'Elenenler'
    card = (await _cards(fctx))[lid]
    assert card[outbox.FOCUS_PAYLOAD_KEY] is True and card["category"] == Category.ALINMAZ.value
    assert "🚫 " in card["card"] and "kaput" in card["card"].lower()


async def test_a_corolla_known_before_the_focus_is_not_announced_again(fctx: AppContext) -> None:
    _set(fctx, focus=FocusSection())  # no focus yet (and no U33 show-all for Intercity either)
    section = fctx.config.settings.sources.intercity.model_copy(update={"show_all": False})
    actions.replace_config(fctx, settings=fctx.config.settings.model_copy(update={
        "sources": fctx.config.settings.sources.model_copy(update={"intercity": section})}))
    lid = (await _pipeline(fctx).process_raw_listings([_raw("700102")])).listing_ids[0]
    sent = len(await _cards(fctx))
    _set(fctx)  # the owner's focus switched on
    evaluation = await _pipeline(fctx).reevaluate(lid, reason="test")
    assert evaluation is not None and not evaluation.scores.extra.get(SHOW_ALL_CARD_KEY)
    listing = await repo.get_listing(fctx.db, lid)
    assert listing is not None and vv.focused(listing)  # shown like the others, watched for news
    assert len(await _cards(fctx)) == sent and await notice.unread_notices(fctx.db) == []


async def test_focus_cards_and_news_ring_inside_the_quiet_hours(fctx: AppContext) -> None:
    def item(kind: str, payload: dict[str, Any]) -> OutboxItem:
        return OutboxItem(id=1, dedupe_key="k", kind=kind, payload=payload, created_at=now())

    budget = outbox._LoudBudget("2026-12-08", 99, 8)  # the daily loud budget is used up too
    loud_card = {"delivery": Delivery.LOUD.value, "category": Category.ALINMAZ.value, "show_all": True}
    assert not outbox._wants_sound(item("verdict", loud_card), quiet=True, silent_mode=False, budget=budget)
    focus_card = {**loud_card, outbox.FOCUS_PAYLOAD_KEY: True}
    assert outbox._wants_sound(item("verdict", focus_card), quiet=True, silent_mode=False, budget=budget)
    news = {"texts": ["x"], "silent": False, outbox.FOCUS_PAYLOAD_KEY: True}
    assert outbox._wants_sound(item("text", news), quiet=True, silent_mode=False, budget=budget)
    assert not outbox._wants_sound(item("text", {**news, outbox.FOCUS_PAYLOAD_KEY: False}), quiet=True,
                                   silent_mode=False, budget=budget)
    # the user's silent mode still mutes them
    assert not outbox._wants_sound(item("verdict", focus_card), quiet=True, silent_mode=True, budget=budget)
    # end to end: a focus card queued now is delivered with sound at 03:00 (inside 23:00-08:00)
    lid = (await _pipeline(fctx).process_raw_listings([_raw("700101")])).listing_ids[0]
    sent: list[OutboxItem] = []

    class Sender:
        async def send(self, it: OutboxItem) -> list[int]:
            sent.append(it)
            return [len(sent)]

    night = datetime.combine(now().date(), time(3, 0), tzinfo=now().tzinfo)
    assert fctx.config.settings.notifications.quiet_hours.contains(night.time())
    assert await outbox.flush(fctx.db, Sender(), settings=fctx.config.settings, at=night) >= 1
    card = next(it for it in sent if it.listing_id == lid and it.kind == "verdict")
    assert card.payload["silent"] is False


async def test_sale_and_price_changes_of_a_focus_listing_are_told(fctx: AppContext) -> None:
    pipeline = _pipeline(fctx)
    lid = (await pipeline.process_raw_listings([_raw("700103")])).listing_ids[0]
    assert await takip.check_all(fctx) == 0  # first sight: its arrival was announced already
    await pipeline.process_raw_listings([_raw("700103", tahmini_satis_fiyati="1450000")])
    assert await takip.check_all(fctx) == 1
    listing = await repo.get_listing(fctx.db, lid)
    assert listing is not None
    await pipeline._set_extra(listing, {"removed_at": to_db(now())})
    assert await takip.check_all(fctx) == 1
    texts = [n.text for n in await notice.unread_notices(fctx.db) if n.listing_id == lid]
    assert any(t.startswith("📉 Fiyat düştü") for t in texts)
    assert any(t.startswith("Corolla Hybrid ilanı (") and "satılmış" in t for t in texts)
    rows = await fctx.db.fetchall("SELECT payload_json FROM outbox WHERE kind = 'text' ORDER BY id")
    payloads = [json.loads(r["payload_json"]) for r in rows]
    assert len(payloads) == 2 and all(p[outbox.FOCUS_PAYLOAD_KEY] is True and p["silent"] is False for p in payloads)


async def test_a_gozcu_corolla_row_is_announced_once_with_its_page(fctx: AppContext, tmp_path: Path) -> None:
    from test_gozcu_pipeline import ROW_A, ROW_D, URL_A, Captures

    caps = Captures(tmp_path / "gelen")
    pipeline = _pipeline(fctx)
    await pipeline.process_input(caps.make([ROW_A, ROW_D]))  # a Corolla Hybrid row and a Megane row
    corolla = await repo.find_listing(fctx.db, "sahibinden", "1310352801")
    megane = await repo.find_listing(fctx.db, "arabam", "45794801")
    assert corolla is not None and megane is not None and corolla.id is not None and megane.id is not None
    row = await repo.latest_evaluation(fctx.db, corolla.id)
    assert row is not None and vv.is_pending(row)  # ⏳ waits for its page: no announcement yet
    other = await repo.latest_evaluation(fctx.db, megane.id)
    assert other is not None and other.category is None  # 'yalnız Corolla Hybrid aranıyor'
    assert other.filter_result is not None and other.filter_result.reasons[0].code == FOCUS_REASON_CODE
    assert await _cards(fctx) == {} and await notice.unread_notices(fctx.db) == []
    await pipeline.process_input(caps.detail(URL_A, "1310352801"))
    cards = await _cards(fctx)
    assert list(cards) == [corolla.id] and cards[corolla.id][outbox.FOCUS_PAYLOAD_KEY] is True
    assert [n.listing_id for n in await notice.unread_notices(fctx.db)] == [corolla.id]
    await pipeline.process_input(caps.detail(URL_A, "1310352801"))  # read again: no second card
    rows = await fctx.db.fetchval("SELECT COUNT(*) FROM outbox WHERE kind = 'verdict'", (), 0)
    assert rows == 1 and await _analyze_jobs(fctx) == 0


# --------------------------------------------------------------------------- AI switched off later


async def test_listings_waiting_for_the_ai_get_the_rules_verdict_once_it_is_off(fctx: AppContext) -> None:
    _set(fctx, ai_off=False, focus=FocusSection())  # AI on (claude_cli), no focus: the U24 behaviour
    result = await _pipeline(fctx).process_raw_listings([_raw("700101")])
    lid = result.listing_ids[0]
    waiting = await repo.latest_evaluation(fctx.db, lid)
    assert waiting is not None and vv.is_ai_pending(waiting) and await _analyze_jobs(fctx) == 1
    assert await _pipeline(fctx).ai_off_sweep() == []  # nothing while the AI is on
    _set(fctx, ai_off=True, focus=FocusSection())
    assert await _pipeline(fctx).ai_off_sweep() == [lid]
    after = await repo.latest_evaluation(fctx.db, lid)
    assert after is not None and not vv.is_ai_pending(after) and vv.summary_line(after) != vv.AI_PENDING_LINE
    assert any("yapay zekâ kapalı" in r.message for r in after.reasons)
    assert after.scores.extra.get("card") == "none"  # silent: no card for the switch itself
    # the queued job is left alone (it waits; the runner takes nothing while the AI is off)
    state = await fctx.db.fetchval("SELECT state FROM job WHERE kind = 'analyze'", (), None)
    assert state == "pending"
    report = await collect_health(fctx)
    assert report.snapshot is not None and report.snapshot.claude.ai_off
    assert report.snapshot.claude.waiting_jobs == 1
    assert any(i.name == "Yapay zekâ" and i.status == "ok" for i in report.items)
    # the AI catch-up of the user's own cars (⭐ Takip / ✅ Alınır) does nothing either
    assert await takip.promote_user_ai(fctx, lid) is None


# --------------------------------------------------------------------------- the Gözcü's model list


def test_gozcu_list_holds_only_the_focus_families(settings: Settings) -> None:
    bundle = load_all(REPO / "tests" / "fixtures" / "config_ref")
    full = whitelist_for_config(bundle)
    assert len(full["entries"]) > 2 and full["priceBand"] is not None
    focused = whitelist_for_config(SimpleNamespace(models=bundle.models, rules=bundle.rules,
                                                   settings=_owner(bundle.settings)))
    assert [e["family"] for e in focused["entries"]] == ["corolla_e210_sedan_hybrid", "corolla_e210_hb_ts_hybrid"]
    assert focused["priceBand"] is None  # notify_all: every price is shown
    assert all(e["years"] == [2019, None] for e in focused["entries"])  # a newer facelift is opened too
    assert all("corolla" in e["words"] for e in focused["entries"])
    # the shape the extension checks (lib/gozcu-plan.js normalizeWhitelist)
    for entry in focused["entries"]:
        assert entry["makes"] and entry["words"] and isinstance(entry["fav"], bool)
        assert entry["kmMax"] is None or entry["kmMax"] > 0
    assert isinstance(focused["exclude"], list)
    only = whitelist_for_config(SimpleNamespace(models=bundle.models, rules=bundle.rules, settings=_owner(
        bundle.settings, focus=OWNER_FOCUS.model_copy(update={"notify_all": False}))))
    assert [e["family"] for e in only["entries"]] == [e["family"] for e in focused["entries"]]
    assert only["priceBand"] == full["priceBand"]
    assert all(e["years"] == [2019, 2022] for e in only["entries"])
