"""Listing 3394 (2026-11-30): a sahibinden description ([Metin 1]) and an ekspertiz report page
([Metin 2]) pasted into the panel's 'Yeni analiz', without the asking price. The SBM damage record
'44.340,47 TL' was read as the price and F2-rejected the car; 'Yazdır / PDF kaydet' became the city,
'Marka / model' the make, 'Paket içeriği' the package, 'Şanzıman kontrol İyi' the gearbox, so a
P1 Toyota Corolla 1.8 Hybrid Dream e-CVT 2019 was tiered P4.

Fixture: tests/fixtures/normalize/case3394_metin.txt (anonymised: fake plate, chassis number and
report numbers; no names). Real config (models.yaml, keywords.yaml, rules.yaml, settings.yaml)."""

from __future__ import annotations

from collections import Counter
from pathlib import Path
from typing import Any

from kelepir.ai.facts import merge_facts
from kelepir.app.main import build_context, close_context
from kelepir.app.pipeline import Pipeline
from kelepir.config.loader import load_keywords, load_models, load_panel_material, load_rules, load_settings
from kelepir.core.enums import Category, Channel, GearboxClass, PriceStatus, Tier
from kelepir.core.models import EvaluationContext, NormalizedListing, RawInput
from kelepir.db import repo
from kelepir.normalize.keywords import compile_keywords
from kelepir.normalize.listing import normalize_listing, raw_from_text
from kelepir.rules.decision import evaluate
from kelepir.rules.filters import run_filters

FIXTURE = Path(__file__).resolve().parent / "fixtures" / "normalize" / "case3394_metin.txt"
SETTINGS = load_settings()
MODELS = load_models()
RULES = load_rules()
MATERIALS = load_panel_material()
ENGINE = compile_keywords(load_keywords())
FAMILY = "corolla_e210_sedan_hybrid"
# Fake sahibinden URL with the listing's slug shape (…_corolla_dream_1.8_hybrid_ecvt_122bg-<id>); never fetched.
URL = ("https://www.sahibinden.com/ilan/vasita-otomobil-toyota-2019-model-toyota_corolla_dream_1.8_hybrid_ecvt_"
       "122bg-1300000001/detay")

# The facts the paste gave before the fix (they were right and must not change).
DAMAGE_BEFORE = {
    "damage.roof": "original", "damage.hood": "original", "damage.front_right_door": "painted",
    "damage.rear_right_door": "painted", "damage.rear_right_fender": "painted", "damage.front_left_fender": "original",
    "damage.front_left_door": "original", "damage.rear_left_door": "original", "damage.rear_left_fender": "original",
    "damage.trunk_lid": "original", "damage.front_right_fender": "original",
}


def _texts() -> list[str]:
    """The two pasted texts, as the panel's intake hands them over (header comments dropped)."""
    chunks: list[list[str]] = []
    for line in FIXTURE.read_text(encoding="utf-8").splitlines():
        if line.startswith("#"):
            continue
        if line.startswith("[Metin ") and line.endswith("]"):
            chunks.append([])
        elif chunks:
            chunks[-1].append(line)
    return ["\n".join(c).strip() for c in chunks]


def _paste() -> str:
    return "\n\n".join(_texts())  # ingest.intake joins the texts like this for normalize.raw_from_text


def _normalize(text: str, *, url: str | None = None) -> NormalizedListing:
    raw = raw_from_text(text, channel=Channel.PANEL, url=url)
    return normalize_listing(raw, catalog=MODELS, engine=ENGINE, settings=SETTINGS, current_year=2026)


def _evaluate(norm: NormalizedListing) -> Any:
    sheet = merge_facts(norm.facts)
    fr = run_filters(norm.listing, sheet, norm.model_match, norm.keyword_hits, settings=SETTINGS, rules=RULES,
                     catalog=MODELS, current_year=2026)
    assert fr.passed, [r.message for r in fr.reasons]
    ctx = EvaluationContext(listing=norm.listing, facts=sheet, keyword_hits=norm.keyword_hits,
                            model_match=norm.model_match, filter_result=fr, user_sent=True, flags=norm.flags)
    return evaluate(ctx, settings=SETTINGS, rules=RULES, materials=MATERIALS, catalog=MODELS)


def test_fixture_has_the_two_texts() -> None:
    description, report = _texts()
    assert description.startswith("2020-01.Ay Çıkış") and "Hasar Kaydı 44.000 TL" in description
    assert report.startswith("Ekspertiz 100001") and "44.340,47 TL" in report


def test_the_damage_record_is_never_the_price() -> None:
    raw = raw_from_text(_paste(), channel=Channel.PANEL)
    assert raw.price_text is None and "price_source" not in raw.extra
    price = _normalize(_paste()).listing.price
    assert price.status is PriceStatus.BELIRSIZ and price.amount is None and price.cash is None


def test_buttons_and_labels_are_never_values() -> None:
    raw = raw_from_text(_paste(), channel=Channel.PANEL)
    for key in ("make", "model", "package", "city", "district"):
        assert key not in raw.fields, (key, raw.fields.get(key))
    assert raw.fields["drive"] == "Önden çekiş" and raw.fields["version"] == "1.8 Hybrid Dream e-CVT (SBM kaydı)"
    assert raw.fields["year"] == "2019" and raw.fields["km"] == "138.068" and raw.fields["body"] == "Sedan"
    # round 5: the report's compound labels ('Yakıt / şanzıman', 'Motor hacmi / gücü', 'Tescil / ilk
    # tescil') give their own 'a / b' values; 'Şanzıman kontrol İyi' still is no gearbox
    assert raw.fields["fuel"] == "Benzin - Elektrik" and raw.fields["gearbox"] == "Otomatik"
    assert raw.fields["engine_volume"] == "1798 cc" and raw.fields["engine_power"] == "72 kW"
    assert raw.fields["first_reg_year"] == "01.01.2020"
    listing = _normalize(_paste()).listing
    assert listing.city is None and listing.district is None
    assert listing.gearbox_raw == "Otomatik" and listing.fuel == "Benzin - Elektrik"
    assert listing.first_reg_year == 2020
    assert listing.description is not None and "Yazdır" not in listing.description


def test_the_car_is_the_p1_corolla_hybrid() -> None:
    norm = _normalize(_paste())
    listing, match = norm.listing, norm.model_match
    assert (listing.make, listing.model) == ("Toyota", "Corolla")
    assert listing.engine_text == "1.8 Hybrid" and listing.gearbox_class is GearboxClass.E_CVT
    assert listing.model_year == 2019 and listing.km == 138_068
    assert match.family_key == FAMILY and match.variant_key == "hybrid_18" and match.tier is Tier.P1
    assert listing.family_key == FAMILY


def test_the_damage_facts_are_unchanged() -> None:
    facts = _normalize(_paste()).facts
    damage = Counter((f.field, f.value["status"]) for f in facts if f.field.startswith("damage."))
    assert damage == Counter(DAMAGE_BEFORE.items())
    tramer = [f.value for f in facts if f.field == "tramer"]
    assert len(tramer) == 1 and [r["amount_tl"] for r in tramer[0]["records"]] == [44_000]


def test_the_paste_is_not_f2_rejected_and_the_price_is_asked() -> None:
    norm = _normalize(_paste())
    assert [f.message for f in norm.flags] == ["Fiyat ilanda bulunamadı; nakit fiyatı sorulmalı"]
    ev = _evaluate(norm)
    assert ev.category is Category.ARA and ev.tier is Tier.P1
    assert "soru_nakit_fiyat" in {q.code for q in ev.questions}


def test_the_description_alone_names_the_car() -> None:
    """Its first car line 'Toyota COROLLA 1.8 e-CVT DREAM OTOMATİK 122 HP_HYBRİD' (no info table)."""
    description, _report = _texts()
    norm = _normalize(description)
    assert (norm.listing.make, norm.listing.model) == ("Toyota", "Corolla")
    assert norm.model_match.family_key == FAMILY and norm.model_match.tier is Tier.P1
    assert norm.listing.gearbox_class is GearboxClass.E_CVT
    assert _evaluate(norm).category is Category.ARA


def test_the_report_alone_names_the_car() -> None:
    """Its header 'Toyota Corolla 1.8 Hybrid Dream e-CVT · 2019' (the first line names no make)."""
    _description, report = _texts()
    norm = _normalize(report)
    assert (norm.listing.make, norm.listing.model) == ("Toyota", "Corolla")
    assert norm.model_match.family_key == FAMILY and norm.model_match.tier is Tier.P1


def test_the_url_slug_names_the_car_when_the_text_does_not() -> None:
    norm = _normalize("2020-01.Ay Çıkış / Metalik Bej Renk\nHatasız - Değişensiz\nYazdır / PDF kaydet", url=URL)
    assert (norm.listing.make, norm.listing.model) == ("Toyota", "Corolla")
    assert norm.model_match.family_key == FAMILY and norm.model_match.tier is Tier.P1


# =========================================================================== whole panel analysis


class _ForbiddenHttp:
    """ctx.http stand-in: any use is a test failure (nothing here may go to the network)."""

    def __getattr__(self, name: str) -> Any:
        raise AssertionError(f"unexpected HTTP use: http.{name}")

    async def aclose(self) -> None:
        return None


async def test_the_whole_paste_through_the_panel_analysis(tmp_env: dict[str, str], tmp_path: Path) -> None:
    """[Metin 1] as the pasted text and [Metin 2] as an uploaded text file, channel panel."""
    description, report = _texts()
    report_file = tmp_path / "ekspertiz-raporu.txt"
    report_file.write_text(report, encoding="utf-8")
    ctx = await build_context()
    await ctx.http.aclose()
    ctx.http = _ForbiddenHttp()  # type: ignore[assignment]
    try:
        assert isinstance(ctx.pipeline, Pipeline)
        result = await ctx.pipeline.process_input(
            RawInput(text=description, files=[report_file], channel=Channel.PANEL), deep=False)
        assert result.listing_ids and result.evaluations, (result.messages, result.errors)
        evaluation = result.evaluations[0]
        assert evaluation.filter_result.passed  # no F2 reject
        assert evaluation.category is Category.ARA and evaluation.tier is Tier.P1
        assert "soru_nakit_fiyat" in {q.code for q in evaluation.questions}
        listing = await repo.get_listing(ctx.db, result.listing_ids[0])
        assert listing is not None
        assert (listing.make, listing.model, listing.family_key) == ("Toyota", "Corolla", FAMILY)
        assert listing.price is None or listing.price.cash is None
        assert listing.city is None and listing.km == 138_068
    finally:
        await close_context(ctx)
