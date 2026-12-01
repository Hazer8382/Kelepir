"""Round 2c regressions (2026-11-30) for normalize: pasted text labels, corporate free text,
engine/fuel contradictions in variant matching, K4 trim names, brand-group reasons, the
conservative tier for an unknown engine, the 'Düz' gearbox field and the new keyword rules
(K5 count phrase, K6 roof rail, front bulkhead)."""

from __future__ import annotations

from datetime import datetime

import pytest
import yaml

from kelepir.config.loader import load_keywords, load_models, load_rules, load_settings
from kelepir.config.schemas import ModelsFile
from kelepir.core.enums import (
    Channel,
    FactSource,
    GearboxClass,
    ListingSource,
    LpgState,
    Severity,
    Tier,
    Visibility,
)
from kelepir.core.models import Listing, RawListing
from kelepir.core.timeutil import tr_tz
from kelepir.normalize.gearbox import classify_gearbox
from kelepir.normalize.generation import brand_reason, family_trims, match_model
from kelepir.normalize.keywords import compile_keywords
from kelepir.normalize.listing import corporate_text, normalize_listing, raw_from_text
from kelepir.rules.filters import check_f4, find_x_reasons

SETTINGS = load_settings()
ENGINE = compile_keywords(load_keywords())
RULES = load_rules()
AS_OF = datetime(2026, 11, 30, 21, 0, tzinfo=tr_tz())

CATALOG_YAML = """
defaults: {unlisted_tier: P4}
extensions:
  brand_groups:
    premium: [BMW]
    new_uncertain_resale: [Chery, Togg]
  generation_hints:
    toyota_corolla_new: {trims: [Vision, Dream, Flame]}
    toyota_corolla_old: {trims: [Life, Touch, Advance, Premium]}
families:
  - key: corolla_new_16
    tier: P1
    make: Toyota
    model: Corolla
    generation: E210
    body: [sedan]
    years: {min: 2019, max: 2020}
    variants:
      - key: vvt_16
        engine: "1.6 Valvematic"
        engine_tokens: ["1.6"]
        fuel: [benzin]
        gearbox_options: [{gearbox: cvt}, {gearbox: manual}]
  - key: corolla_old
    tier: P2
    make: Toyota
    model: Corolla
    generation: E170
    body: [sedan]
    years: {min: 2013, max: 2018}
    variants:
      - key: vvt_16
        engine: "1.6 Valvematic"
        engine_tokens: ["1.6"]
        fuel: [benzin]
        gearbox_options: [{gearbox: cvt}, {gearbox: manual}]
  - key: egea_diesel
    tier: P1
    make: Fiat
    model: Egea
    generation: phase2
    years: {min: 2022, max: 2024}
    variants:
      - key: mjet_16
        engine: "1.6 Multijet 130 DCT"
        engine_tokens: ["1.6 multijet"]
        fuel: [dizel]
        gearbox_options: [{gearbox: manual}, {gearbox: dct_dry}]
  - key: egea_hybrid
    tier: P3
    make: Fiat
    model: Egea
    generation: phase2 hybrid
    years: {min: 2022, max: 2024}
    variants:
      - key: t4
        engine: "1.5 T4 Hybrid"
        engine_tokens: ["1.5 t4", "hybrid"]
        fuel: [hibrit, benzin]
        gearbox_options: [{gearbox: dct_wet}]
  - key: egea_manual
    tier: P4
    make: Fiat
    model: Egea
    model_aliases: [egea cross]
    generation: manual engines
    years: {min: 2015, max: 2026}
    variants:
      - key: mjet_13
        engine: "1.3 Multijet 95"
        engine_tokens: ["1.3 multijet"]
        fuel: [dizel]
        gearbox_options: [{gearbox: manual}]
  - key: cross
    tier: P1
    make: Fiat
    model: Egea Cross
    generation: cross
    years: {min: 2022, max: 2024}
    variants:
      - key: mjet
        engine: "1.6 Multijet 130 DCT"
        engine_tokens: ["1.6 multijet"]
        fuel: [dizel]
        gearbox_options: [{gearbox: manual}, {gearbox: dct_dry}]
      - key: t4
        engine: "1.5 T4 Hybrid"
        tier: P3
        engine_tokens: ["1.5 t4"]
        fuel: [hibrit, benzin]
        gearbox_options: [{gearbox: dct_wet}]
x:
  brands: [BMW, Chery, Togg, Lada]
  brand_reason: "marka kapsam dışı"
"""
CATALOG = ModelsFile.model_validate(yaml.safe_load(CATALOG_YAML))


def _raw(title: str, fields: dict[str, str], *, channel: Channel = Channel.PANEL,
         source: ListingSource = ListingSource.USER, description: str | None = None,
         extra: dict | None = None) -> RawListing:
    corporate = channel is Channel.CORPORATE
    return RawListing(
        source=source, source_listing_id="t1",
        visibility=Visibility.FULL_INVENTORY if corporate else Visibility.USER_SUBMITTED,
        channel=channel, observed_at=AS_OF, title=title, description=description, price_text="1.000.000 TL",
        fields=fields, extra=extra or {},
    )


def _norm(raw: RawListing, catalog: ModelsFile = CATALOG):
    return normalize_listing(raw, catalog=catalog, engine=ENGINE, settings=SETTINGS, current_year=2026)


# =========================================================================== pasted text


def test_label_alone_on_a_line_takes_the_next_line_as_value() -> None:
    """Eval REPORT.md: 'Vites Tipi⏎Yarı Otomatik' used to give gearbox 'Tipi'."""
    text = ("Toyota Corolla 1.6 Vision 2019\n1.050.000 TL\nMarka\nToyota\nSeri\nCorolla\n"
            "Vites Tipi\nYarı Otomatik\nYakıt Tipi\nBenzin\nKM\n85.000\nFiyat\n1.040.000 TL")
    raw = raw_from_text(text, channel=Channel.PANEL)
    assert raw.fields["gearbox"] == "Yarı Otomatik"
    assert raw.fields["fuel"] == "Benzin"
    assert raw.fields["km"] == "85.000" and raw.fields["make"] == "Toyota" and raw.fields["model"] == "Corolla"
    assert raw.price_text == "1.050.000 TL"


def test_label_and_value_run_together_in_inner_text() -> None:
    text = ("Clio 1.0 TCe X-Tronic Touch\nYakıt TipiHybrid\nAğır Hasar KayıtlıHayır\nModel Yılı2020\n"
            "KimdenSahibinden\nKM85.000\nRenkli ekran ve geri görüş kamerası var")
    raw = raw_from_text(text, channel=Channel.PANEL)
    assert raw.fields["fuel"] == "Hybrid"
    assert raw.fields["heavy_damage"] == "Hayır"
    assert raw.fields["year"] == "2020"
    assert raw.fields["seller"] == "Sahibinden"
    assert raw.fields["km"] == "85.000"
    assert "color" not in raw.fields  # 'Renkli ekran' is not 'Renk' + 'li ekran'
    assert raw.title == "Clio 1.0 TCe X-Tronic Touch"


def test_a_label_without_value_does_not_swallow_the_next_label() -> None:
    raw = raw_from_text("Başlık satırı burada\nRenk\nKimden\nSahibinden", channel=Channel.PANEL)
    assert "color" not in raw.fields and raw.fields["seller"] == "Sahibinden"


def test_pasted_label_lines_reach_the_normalized_listing() -> None:
    text = "Fiat Egea 1.6 Multijet Easy\nMarka\nFiat\nSeri\nEgea\nModel Yılı\n2023\nYakıt Tipi\nDizel\nVites Tipi\nDüz"
    norm = _norm(raw_from_text(text, channel=Channel.PANEL))
    assert norm.listing.fuel == "Dizel" and norm.listing.gearbox_raw == "Düz"
    assert norm.listing.gearbox_class is GearboxClass.MANUAL


# =========================================================================== corporate free text


def test_corporate_free_text_becomes_the_description() -> None:
    raw = _raw("Fiat Egea 1.6 Multijet", {"make": "Fiat", "model": "Egea", "year": "2023"},
               channel=Channel.CORPORATE, source=ListingSource.INTERCITY,
               extra={"ek_bilgiler": "HASAR KAYDI: YOK\nAraç LPG'lidir, ruhsata işlidir."})
    assert corporate_text(raw) and "LPG" in corporate_text(raw)
    norm = _norm(raw)
    assert norm.listing.description and "LPG'lidir" in norm.listing.description
    assert any(h.group == "lpg" and h.active for h in norm.keyword_hits)


def test_corporate_free_text_heavy_damage_and_lpg_reach_f4() -> None:
    raw = _raw("Fiat Egea 1.6 Multijet", {"make": "Fiat", "model": "Egea", "year": "2023"},
               channel=Channel.CORPORATE, source=ListingSource.INTERCITY,
               extra={"ek_bilgiler": "Araç ağır hasar kayıtlıdır. Sıralı LPG takılıdır."})
    norm = _norm(raw)
    from kelepir.ai.facts import merge_facts

    sheet = merge_facts(norm.facts)
    assert sheet.heavy_damage is True and sheet.lpg is LpgState.PRESENT
    f4 = check_f4(norm.listing, sheet, norm.keyword_hits, RULES, current_year=2026)
    assert not f4.passed and {"f4_agir_hasar", "f4_lpg"} <= {r.code for r in f4.reasons}


def test_user_material_never_uses_the_corporate_extra_text() -> None:
    raw = _raw("Clio", {"make": "Renault"}, extra={"ek_bilgiler": "LPG'lidir"})
    assert corporate_text(raw) is None and _norm(raw).listing.description is None


# =========================================================================== engine / fuel contradictions


def test_explicit_manual_is_not_overridden_by_another_engines_table() -> None:
    """Intercity Egea 1.3 M.JET 95 Dizel 'Düz' was matched to the 1.5 T4 Hybrid table (dct_wet)."""
    norm = _norm(_raw("Fiat EGEA SEDAN EASY 1.4 FIRE 95", {"make": "Fiat", "model": "Egea", "version": "SEDAN EASY 1.4 FIRE",
                                                           "year": "2023", "fuel": "Benzin", "gearbox": "Düz"}))
    match = norm.model_match
    assert norm.listing.gearbox_class is GearboxClass.MANUAL
    assert GearboxClass.DCT_WET not in match.gearbox_options
    assert match.variant_key is None


def test_a_diesel_listing_never_takes_a_hybrid_variant() -> None:
    norm = _norm(_raw("Fiat Egea Easy 2023", {"make": "Fiat", "model": "Egea", "year": "2023", "fuel": "Dizel",
                                              "gearbox": "Manuel"}))
    assert norm.model_match.family_key != "egea_hybrid"
    assert norm.listing.gearbox_class is GearboxClass.MANUAL


def test_engine_name_proves_the_fuel_without_a_fuel_field() -> None:
    norm = _norm(_raw("Fiat Egea 1.3 Multijet Easy 2023", {"make": "Fiat", "model": "Egea", "year": "2023",
                                                           "gearbox": "Manuel"}))
    assert norm.model_match.family_key == "egea_manual" and norm.model_match.variant_key == "mjet_13"
    assert norm.listing.gearbox_class is GearboxClass.MANUAL


def test_unknown_engine_with_several_variants_takes_the_most_conservative_tier() -> None:
    """models.yaml header: several variants left (engine unknown) -> most conservative tier;
    a manual-only family is a poor guess for an 'Otomatik' listing."""
    norm = _norm(_raw("Fiat Egea Cross 2023", {"make": "Fiat", "model": "Egea Cross", "year": "2023",
                                               "gearbox": "Otomatik"}))
    assert norm.model_match.family_key == "cross" and norm.model_match.tier is Tier.P3


def test_unconfirmed_generation_keeps_every_possible_gearbox_table() -> None:
    norm = _norm(_raw("Fiat Egea Easy 2023", {"make": "Fiat", "model": "Egea", "year": "2023", "gearbox": "Manuel"}))
    assert GearboxClass.MANUAL in norm.model_match.gearbox_options
    assert norm.listing.gearbox_class is GearboxClass.MANUAL


def test_gearbox_field_duz_is_manual() -> None:
    tokens = load_keywords().gearbox
    decision = classify_gearbox(texts=["Egea 1.3 Multijet"], gearbox_field="Düz", fuel="Dizel", options=[],
                                tokens=tokens)
    assert decision.gearbox_class is GearboxClass.MANUAL
    vites = classify_gearbox(texts=[], gearbox_field="Düz Vites", fuel=None, options=[], tokens=tokens)
    assert vites.gearbox_class is GearboxClass.MANUAL


# =========================================================================== K4 trim names


def _corolla(version: str) -> Listing:
    return Listing(source=ListingSource.USER, source_listing_id="c", visibility=Visibility.USER_SUBMITTED,
                   title=f"Toyota Corolla {version} 2019", make="Toyota", model="Corolla", package_text=version,
                   engine_text="1.6", fuel="Benzin", gearbox_raw="Otomatik", model_year=2019, first_reg_year=2019,
                   km=88_000, body="Sedan")


def test_family_trims_map_hint_keys_to_family_prefixes() -> None:
    trims = family_trims(CATALOG)
    assert trims["corolla_old"] == ["Life", "Touch", "Advance", "Premium"]
    assert "Vision" in trims["corolla_new_16"]


def test_another_generations_trim_keeps_the_generation_open() -> None:
    """Golden 089: '1.6 Advance' 2019 - the first registration year never overrides the E170 trim."""
    match = match_model(_corolla("1.6 Advance Multidrive S"), CATALOG, current_year=2026)
    flag = next(f for f in match.flags if f.code == "generation_unconfirmed")
    assert flag.severity is Severity.F2  # P1 vs P2: tier changes -> no ALINIR until confirmed
    assert "donanım" in flag.message and "advance" in flag.message.lower()


def test_own_generation_trim_confirms() -> None:
    match = match_model(_corolla("1.6 Vision Multidrive S"), CATALOG, current_year=2026)
    assert match.family_key == "corolla_new_16"
    assert not any(f.code == "generation_unconfirmed" for f in match.flags)


def test_marketing_word_premium_is_not_a_trim_signal() -> None:
    match = match_model(_corolla("1.6 Vision Premium Paket"), CATALOG, current_year=2026)
    assert not any(f.code == "generation_unconfirmed" for f in match.flags)


def test_real_catalog_corolla_advance_2019_is_flagged() -> None:
    norm = _norm(_raw("TOYOTA COROLLA 1.6 ADVANCE MULTIDRIVE S 2019",
                      {"make": "Toyota", "model": "Corolla", "version": "1.6 Advance Multidrive S", "year": "2019",
                       "first_reg_year": "2019", "km": "88.000", "fuel": "Benzin", "gearbox": "Otomatik",
                       "body": "Sedan"}), load_models())
    assert any(f.code == "generation_unconfirmed" and f.severity is Severity.F2 for f in norm.model_match.flags)


# =========================================================================== brand reasons


@pytest.mark.parametrize(
    ("make", "expected", "absent"),
    [
        ("Chery", "yeni marka", "premium"),
        ("Togg", "yeni marka", "premium"),
        ("BMW", "premium", "yeni marka"),
        ("Lada", "marka kapsam dışı", "premium"),
    ],
)
def test_excluded_brand_reason_follows_its_group(make: str, expected: str, absent: str) -> None:
    text = brand_reason(make, CATALOG)
    assert expected in text and absent not in text
    match = match_model(Listing(source=ListingSource.USER, source_listing_id="b", visibility=Visibility.USER_SUBMITTED,
                                make=make, model="X", model_year=2023), CATALOG, current_year=2026)
    assert match.tier is Tier.X and expected in match.x_reasons[0].message
    reasons, _flags, _questions = find_x_reasons(
        Listing(source=ListingSource.USER, source_listing_id="b", visibility=Visibility.USER_SUBMITTED, make=make),
        CATALOG,
    )
    assert reasons and expected in reasons[0].message and absent not in reasons[0].message


def test_real_catalog_chery_is_not_called_premium() -> None:
    text = brand_reason("Chery", load_models())
    assert "premium" not in text.lower()


# =========================================================================== keyword rules


def _active(text: str) -> list[tuple[str, Severity | None]]:
    return [(h.keyword_id, h.severity) for h in ENGINE.scan(None, text) if h.active]


def test_roof_rail_work_is_r() -> None:
    """K6 (golden 086): 'Sol tavan rayında kaynak işlemi var' is R."""
    assert ("tavan_rayi_islemli", Severity.R) in _active("Kaput ve tavan orijinal. Sol tavan rayında kaynak işlemi var.")
    assert ("tavan_rayi_islemli", Severity.R) in _active("Sağ tavan rayı değişen.")


def test_roof_rail_mentions_without_work_are_not_r() -> None:
    assert not any(s is Severity.R for _id, s in _active("Tavan rayları mevcut, portbagaj takılabilir."))
    assert ("tavan_rayi_mention", Severity.F2) in _active("Tavan rayı boyalı.")
    assert not _active("Tavan rayında işlem yoktur.")


def test_front_bulkhead_work_is_r() -> None:
    assert ("taban_islemli", Severity.R) in _active("Ön göğüste kaynak var.")


def test_count_paint_phrase_is_a_safety_net_hit() -> None:
    """K5 (golden 097): '2 parça lokal boya' with no part named -> F2 hit (rules decide coverage)."""
    assert ("parca_boyali_sayi", Severity.F2) in _active("Aracımda 2 parça lokal boya var, değişen yok.")
    # U15 (2026-11-30): >= 5 painted panels stated in the text hide the listing (R).
    assert ("cok_parca_boyali", Severity.R) in _active("6 parça boyalı.")
    assert not any(k == "parca_boyali_sayi" for k, _s in _active("Boyalı parça yoktur."))


def test_keyword_facts_from_corporate_text_use_the_corporate_source() -> None:
    raw = _raw("Fiat Egea", {"make": "Fiat", "model": "Egea", "year": "2023"}, channel=Channel.CORPORATE,
               source=ListingSource.INTERCITY, extra={"ek_bilgiler": "Kaput ve tavan orijinaldir."})
    facts = _norm(raw).facts
    hood = [f for f in facts if f.field == "damage.hood"]
    assert hood and all(f.source is FactSource.CORPORATE_JSON for f in hood)
