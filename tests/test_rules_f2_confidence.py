"""F2 rejects only a confidently read, plausible asking price (listing 3394, decision 2026-11-30: a
single uncertain number never eliminates a car). A weak read (an unlabelled amount from free text)
or an amount no car costs passes with an F2 flag and the price question, and the car ends as 📞 ARA;
a reject names the price it read and where it read it, so a user-sent listing is never dropped
silently."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from helpers_rules import (
    cash_price,
    clean_facts,
    context,
    corolla_match,
    make_listing,
    real_materials,
    real_rules,
    real_settings,
)

from kelepir.ai.facts import merge_facts
from kelepir.app.main import build_context, close_context
from kelepir.app.pipeline import Pipeline
from kelepir.config.loader import load_keywords, load_models
from kelepir.core.enums import Category, Channel, FilterStep, PriceStatus, Severity
from kelepir.core.models import EvaluationContext, RawInput
from kelepir.normalize.keywords import compile_keywords
from kelepir.normalize.listing import normalize_listing, raw_from_text
from kelepir.normalize.price_status import (
    PRICE_SOURCE_IMAGE,
    PRICE_SOURCE_LABEL,
    PRICE_SOURCE_PAGE,
    PRICE_SOURCE_STRUCTURED,
    PRICE_SOURCE_TEXT,
    price_source_text,
)
from kelepir.rules.decision import evaluate
from kelepir.rules.filters import check_f2, run_filters

SETTINGS = real_settings()
RULES = real_rules()
MATERIALS = real_materials()
MODELS = load_models()
ENGINE = compile_keywords(load_keywords())
TITLE = "Toyota Corolla 1.8 Hybrid Dream 2019"
BODY = "Marka: Toyota\nSeri: Corolla\nModel: 1.8 Hybrid Dream\nYıl: 2019\nKM: 120.000\nVites: Otomatik"


def _codes(items: Any) -> list[str]:
    return [i.code for i in items]


# =========================================================================== check_f2


def test_a_weak_price_is_not_rejected_but_asked() -> None:
    result = check_f2(cash_price(850_000), SETTINGS, source=PRICE_SOURCE_TEXT)
    assert result.passed
    assert _codes(result.flags) == ["f2_fiyat_teyitsiz"] and result.flags[0].severity is Severity.F2
    assert _codes(result.questions) == ["soru_nakit_fiyat"]
    assert "850.000 TL" in result.flags[0].message and price_source_text(PRICE_SOURCE_TEXT) in result.flags[0].message


def test_an_implausible_stored_price_is_not_rejected() -> None:
    """Listing 3394 as stored before the fix (price_cash 44.340 nakit, no source) on re-evaluation."""
    result = check_f2(cash_price(44_340), SETTINGS)
    assert result.passed and _codes(result.flags) == ["f2_fiyat_teyitsiz"]
    assert "44.340 TL" in result.flags[0].message and _codes(result.questions) == ["soru_nakit_fiyat"]


@pytest.mark.parametrize("source", [PRICE_SOURCE_LABEL, PRICE_SOURCE_PAGE, PRICE_SOURCE_STRUCTURED,
                                    PRICE_SOURCE_IMAGE, None])
def test_a_confident_price_under_the_band_is_still_rejected(source: str | None) -> None:
    result = check_f2(cash_price(850_000), SETTINGS, source=source)
    assert not result.passed and result.failed_step is FilterStep.F2
    message = result.reasons[0].message
    assert "850.000 TL" in message and "bant altında" in message
    assert source is None or f"850.000 TL ({price_source_text(source)})" in message


def test_a_confident_price_over_the_band_names_its_source() -> None:
    result = check_f2(cash_price(1_450_000), SETTINGS, source=PRICE_SOURCE_LABEL)
    assert not result.passed
    assert result.reasons[0].message.startswith("nakit fiyat 1.450.000 TL (ilandaki 'Fiyat' bilgisinden okundu)")


def test_run_filters_reads_the_listings_price_source() -> None:
    def f2(source: str | None) -> Any:
        listing = make_listing(price=cash_price(850_000), extra={"price_source": source} if source else {})
        return run_filters(listing, clean_facts(), corolla_match(), [], settings=SETTINGS, rules=RULES)

    assert f2(PRICE_SOURCE_TEXT).passed
    rejected = f2(PRICE_SOURCE_LABEL)
    assert not rejected.passed and rejected.failed_step is FilterStep.F2
    assert price_source_text(PRICE_SOURCE_LABEL) in rejected.reasons[0].message
    assert not f2(None).passed  # an unknown source counts as confident, as before


def test_an_implausible_stored_price_ends_as_ara_never_alinir() -> None:
    """The F2 flag is an open item: a 44.340 TL 'cash price' must not look like a -97 % bargain."""
    listing = make_listing(price=cash_price(44_340))
    fr = run_filters(listing, clean_facts(), corolla_match(), [], settings=SETTINGS, rules=RULES)
    ev = evaluate(context(listing=listing, filter_result=fr), settings=SETTINGS, rules=RULES, materials=MATERIALS)
    assert ev.category is Category.ARA
    assert "soru_nakit_fiyat" in _codes(ev.questions)


# =========================================================================== pasted text


def _paste(text: str) -> tuple[Any, Any]:
    raw = raw_from_text(text, channel=Channel.PANEL)
    norm = normalize_listing(raw, catalog=MODELS, engine=ENGINE, settings=SETTINGS, current_year=2026)
    sheet = merge_facts(norm.facts)
    fr = run_filters(norm.listing, sheet, norm.model_match, norm.keyword_hits, settings=SETTINGS, rules=RULES,
                     catalog=MODELS, current_year=2026)
    return norm, fr


def test_a_labelled_price_under_the_band_is_still_rejected() -> None:
    norm, fr = _paste(f"{TITLE}\nFiyat: 850.000 TL\n{BODY}")
    assert norm.listing.extra["price_source"] == PRICE_SOURCE_LABEL and norm.listing.price.cash == 850_000
    assert not fr.passed and fr.failed_step is FilterStep.F2
    assert fr.reasons[0].message == ("nakit fiyat 850.000 TL (ilandaki 'Fiyat' bilgisinden okundu): bant altında "
                                     "(950.000 TL–1.300.000 TL)")


def test_the_page_price_under_the_band_is_still_rejected() -> None:
    norm, fr = _paste(f"{TITLE}\n850.000 TL\nKonya / Selçuklu\n{BODY}")
    assert norm.listing.extra["price_source"] == PRICE_SOURCE_PAGE
    assert not fr.passed and fr.failed_step is FilterStep.F2


@pytest.mark.parametrize("amount", ["850.000 TL", "1.185.000 TL", "1.650.000 TL"])
def test_a_weak_free_text_price_is_not_rejected_and_ends_as_ara(amount: str) -> None:
    norm, fr = _paste(f"{TITLE}\n{BODY}\nAçıklamaya ek: aracımız bakımlıdır, görmeye bekleriz.\n{amount}\n"
                      "Ekspertize açığız.")
    price = norm.listing.price
    assert norm.listing.extra["price_source"] == PRICE_SOURCE_TEXT
    assert price.status is PriceStatus.BELIRSIZ and price.cash is None and price.raw == amount
    assert fr.passed and _codes(fr.questions).count("soru_nakit_fiyat") == 1
    ctx = EvaluationContext(listing=norm.listing, facts=merge_facts(norm.facts), keyword_hits=norm.keyword_hits,
                            model_match=norm.model_match, filter_result=fr, user_sent=True, flags=norm.flags)
    ev = evaluate(ctx, settings=SETTINGS, rules=RULES, materials=MATERIALS, catalog=MODELS)
    assert ev.category is Category.ARA and "soru_nakit_fiyat" in _codes(ev.questions)
    assert any("Fiyat kesin değil" in r.message for r in norm.flags)


# =========================================================================== user-sent reject is not silent


class _ForbiddenHttp:
    """ctx.http stand-in: any use is a test failure (nothing here may go to the network)."""

    def __getattr__(self, name: str) -> Any:
        raise AssertionError(f"unexpected HTTP use: http.{name}")

    async def aclose(self) -> None:
        return None


async def test_a_user_sent_f2_reject_shows_the_price_and_where_it_was_read(tmp_env: dict[str, str],
                                                                          tmp_path: Path) -> None:
    ctx = await build_context()
    await ctx.http.aclose()
    ctx.http = _ForbiddenHttp()  # type: ignore[assignment]
    try:
        assert isinstance(ctx.pipeline, Pipeline)
        result = await ctx.pipeline.process_input(
            RawInput(text=f"{TITLE}\nFiyat: 850.000 TL\n{BODY}", channel=Channel.TELEGRAM, chat_id="1"), deep=False)
        assert result.evaluations, (result.messages, result.errors)
        evaluation = result.evaluations[0]
        assert evaluation.category is None and evaluation.filter_result.failed_step is FilterStep.F2
        line = next(m for m in result.messages if m.startswith("Elendi"))
        assert "850.000 TL" in line and "ilandaki 'Fiyat' bilgisinden okundu" in line
    finally:
        await close_context(ctx)
