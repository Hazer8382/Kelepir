"""Listing -> TSB type matching (body first, brand splits, gearbox tokens, cheapest plausible K)."""

from __future__ import annotations

from pathlib import Path

import pytest
from helpers_valuation import SAMPLE_ROWS, corolla, listing, write_inline_xlsx

from kelepir.config.loader import load_models
from kelepir.config.schemas import ModelsFile
from kelepir.core.enums import GearboxClass, SellerType
from kelepir.core.models import ModelMatch
from kelepir.db.connection import Database
from kelepir.valuation import tsb
from kelepir.valuation._text import is_regex_pattern, normalize_vehicle_text, pattern_matches, vehicle_tokens
from kelepir.valuation.tsb_match import (
    TsbCandidate,
    TsbKeyResolver,
    candidates_for,
    filter_by_patterns,
    lookup_k,
    match_listing_to_tsb,
    tsb_key,
    variant_availability,
)


def cands(brand_codes: tuple[int, ...], year: int) -> list[TsbCandidate]:
    return [
        TsbCandidate(brand_code=b, type_code=t, type_name=name, amount=values[year])
        for b, t, _, name, values in SAMPLE_ROWS
        if b in brand_codes and year in values
    ]


TOYOTA, RENAULT, FIAT = (144,), (122, 123), (100,)


def test_tsb_key() -> None:
    assert tsb_key(122, 1246) == "122-1246"


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("EGEA HATCBACK EASY PLUS 1.6 E-TORQ 110  AT", "egea hb easy plus 1.6 etorq 110 at"),
        ("COROLLA 1.6 PREMIUM 50. YIL MULDIDRIVE S", "corolla 1.6 premium 50 yil multidrives s"),
        ("C-HR 1.2 TURBO DYNAMICTECHNO NAVI MULTIDRIVES", "chr 1.2 turbo dynamictechno navi multidrives"),
        ("EGEA CROSS URBAN 1.6 M.JET 130DCTGSR TRAC+", "egea cross urban 1.6 mjet 130 dct gsr trac"),
        ("EGEA S.WAGON MIRROR 1.6 .JET 120 DCT E6D", "egea wagon mirror 1.6 mjet 120 dct e6d"),
        ("COROLLA HB 1.8 HYBRID PASSIONX-PACK E-CVT FL", "corolla hb 1.8 hybrid passion xpack ecvt fl"),
        ("Corolla 1,8 Hibrit", "corolla 1.8 hybrid"),
        ("CLIO TOUCH 1.0 TCE XTRONIC 100", "clio touch 1.0 tce xtronic 100"),
        ("Clio 1.0 TCe X-Tronic", "clio 1.0 tce xtronic"),
        ("MEGANE SEDAN JOY 1.5 BLUEDCI EDC 115", "megane sedan joy 1.5 bluedci edc 115"),
        ("Megane 1.5 Blue dCi", "megane 1.5 bluedci"),
        ("COROLLA 1.4 D-4D ACTIVE M/M", "corolla 1.4 d4d active mm"),
    ],
)
def test_normalize_vehicle_text(text: str, expected: str) -> None:
    assert normalize_vehicle_text(text) == expected


def test_station_and_laureate_do_not_yield_at_token() -> None:
    assert "at" not in vehicle_tokens("EGEA STATION WAGON URBAN PLUS M.JET 120")
    assert "at" not in vehicle_tokens("LAUREATE 1.6")


def test_pattern_matches_contiguous_tokens_and_wildcards() -> None:
    sedan = vehicle_tokens("COROLLA 1.8 HYBRID DREAM E-CVT")
    hb = vehicle_tokens("COROLLA HB 1.8 HYBRID DREAM E-CVT")
    facelift = vehicle_tokens("COROLLA HYBRID 1.8 DREAM E-CVT FL")
    assert pattern_matches("COROLLA 1.8 HYBRID", sedan)
    assert not pattern_matches("COROLLA 1.8 HYBRID", hb)
    assert not pattern_matches("COROLLA 1.8 HYBRID", facelift)
    assert pattern_matches("COROLLA * 1.8 HYBRID", hb)
    assert pattern_matches("Corolla 1,8 Hibrit", sedan)


def test_filter_by_patterns() -> None:
    kept = filter_by_patterns(cands(TOYOTA, 2022), ["COROLLA 1.8 HYBRID"], exclude=["X-PACK"])
    assert {tsb_key(c.brand_code, c.type_code) for c in kept} == {"144-1282", "144-1283"}


def test_corolla_hybrid_dream_sedan() -> None:
    m = match_listing_to_tsb(corolla(model_year=2020), cands(TOYOTA, 2020))
    assert m is not None
    assert (m.tsb_key, m.k, m.trim_known, m.ambiguous, m.cheapest_plausible) == ("144-1282", 1499955, True,
                                                                                  False, False)
    assert m.question is None
    assert m.score >= 0.9
    assert "COROLLA 1.8 HYBRID DREAM E-CVT" in m.notes[0]


def test_unknown_package_takes_cheapest_plausible_and_asks() -> None:
    m = match_listing_to_tsb(corolla(model_year=2021, package_text="1.8 Hybrid", body=None), cands(TOYOTA, 2021))
    assert m is not None
    assert m.tsb_key == "144-1283" and m.k == 1461271  # FLAME is the cheapest 2021 sedan hybrid
    assert m.cheapest_plausible and not m.trim_known and m.ambiguous
    assert m.question is not None and m.question.code == "tsb_paket"
    assert "DREAM" in m.question.text
    assert any(alt.startswith("144-1282 ") for alt in m.alternatives)
    assert not any("HB" in alt or "CROSS" in alt for alt in m.alternatives)


def test_body_type_first_hatchback_vs_sedan_vs_cross() -> None:
    hb = match_listing_to_tsb(corolla(model_year=2021, body="Hatchback/5"), cands(TOYOTA, 2021))
    assert hb is not None and hb.tsb_key == "144-1302" and not hb.ambiguous
    unknown = match_listing_to_tsb(corolla(model_year=2022, body=None), cands(TOYOTA, 2022))
    assert unknown is not None and unknown.tsb_key == "144-1282"  # base body (sedan), never the Cross
    cross = match_listing_to_tsb(corolla(model="Corolla Cross", package_text="1.8 Hybrid Flame", body="SUV",
                                         model_year=2022), cands(TOYOTA, 2022))
    assert cross is not None and cross.tsb_key == "144-1361"


def test_automatic_prefers_types_with_gearbox_token() -> None:
    m = match_listing_to_tsb(
        corolla(model_year=2019, package_text="1.6 Vision", fuel="Benzin", gearbox_class=GearboxClass.CVT),
        cands(TOYOTA, 2019),
    )
    assert m is not None and m.tsb_key == "144-1270"  # MULTIDRIVE S row, not the manual 'COROLLA 1.6 VISION'


def test_automatic_listing_without_automatic_type_flags_model_year() -> None:
    egea = listing(make="Fiat", model="Egea", package_text="1.6 Multijet Urban", fuel="Dizel", body="Sedan",
                   model_year=2021, gearbox_class=GearboxClass.DCT_DRY)
    m = match_listing_to_tsb(egea, cands(FIAT, 2021))
    assert m is not None and m.tsb_key == "100-1383"
    assert m.question is not None and m.question.code == "tsb_model_yili"


def test_egea_sedan_and_cross() -> None:
    sedan = listing(make="Fiat", model="Egea", package_text="1.6 Multijet Easy", fuel="Dizel", body="Sedan",
                    model_year=2022, gearbox_class=GearboxClass.DCT_DRY)
    m = match_listing_to_tsb(sedan, cands(FIAT, 2022))
    assert m is not None and (m.tsb_key, m.k) == ("100-1449", 1130428)
    cross = sedan.model_copy(update={"model": "Egea Cross", "package_text": "1.6 Multijet Urban",
                                     "body": "Crossover"})
    m2 = match_listing_to_tsb(cross, cands(FIAT, 2022))
    assert m2 is not None and m2.tsb_key == "100-1456"


def test_renault_brand_split_and_electric_exclusion() -> None:
    clio = listing(make="Renault", model="Clio", package_text="1.0 TCe Touch X-Tronic", fuel="Benzin",
                   body="Hatchback/5", model_year=2022, gearbox_class=GearboxClass.CVT)
    m = match_listing_to_tsb(clio, cands(RENAULT, 2022))
    assert m is not None and (m.tsb_key, m.k) == ("122-1239", 1162518)
    megane_hb = listing(make="Renault", model="Megane", package_text="1.3 TCe Touch EDC", fuel="Benzin",
                        body="Hatchback/5", model_year=2020, gearbox_class=GearboxClass.DCT_WET)
    m2 = match_listing_to_tsb(megane_hb, cands(RENAULT, 2020))
    assert m2 is not None and m2.tsb_key == "123-2186"  # imported HB lives under RENAULT (123)
    megane_2023 = megane_hb.model_copy(update={"model_year": 2023, "body": "Sedan"})
    assert match_listing_to_tsb(megane_2023, cands(RENAULT, 2023)) is None  # only MEGANE E-TECH EV60 exists


def test_unknown_model_returns_none() -> None:
    assert match_listing_to_tsb(corolla(model="Yaris"), cands(TOYOTA, 2020)) is None
    assert match_listing_to_tsb(corolla(), []) is None


def test_model_match_hints_fill_missing_listing_fields() -> None:
    bare = listing(make="Toyota", model="Corolla", model_year=2020, seller_type=SellerType.PRIVATE)
    hint = ModelMatch(family_key="corolla_e210_sedan", variant_key="hybrid_18", model="Corolla",
                      gearbox_options=[GearboxClass.E_CVT])
    m = match_listing_to_tsb(bare, cands(TOYOTA, 2020), match=hint)
    assert m is not None
    assert m.tsb_key == "144-1283"  # hybrid 1.8 sedan from the hints, cheapest trim (Flame 1.448.925)
    assert m.cheapest_plausible


async def test_candidates_and_lookup_from_db(db: Database, tmp_path: Path) -> None:
    await tsb.import_xlsx(db, write_inline_xlsx(tmp_path / "202611R3.xlsx"))
    found = await candidates_for(db, [144], 2020)
    assert {tsb_key(c.brand_code, c.type_code) for c in found} == {
        "144-1269", "144-1270", "144-1281", "144-1282", "144-1283", "144-1302"
    }
    assert await candidates_for(db, [], 2020) == []
    m = await lookup_k(db, corolla(model_year=2020))
    assert m is not None and (m.tsb_key, m.k, m.k_raw) == ("144-1282", 1499955, None)
    assert await lookup_k(db, corolla(model_year=None)) is None
    assert await lookup_k(db, corolla(make="Tesla", model="Model Y")) is None
    # the noisy 2020 Corolla HB Dream cell (1.375.785 next to 1.861.045 / 2.035.000) is smoothed
    hb = await lookup_k(db, corolla(model_year=2020, body="Hatchback/5"))
    assert hb is not None and hb.tsb_key == "144-1302" and hb.k_raw == 1375785
    assert 1_480_000 < hb.k < 1_540_000
    assert any("komşu model yıllarına göre aykırı" in n for n in hb.notes)
    raw = await lookup_k(db, corolla(model_year=2020, body="Hatchback/5"), smooth=False)
    assert raw is not None and raw.k == 1375785


async def test_variant_availability(db: Database, tmp_path: Path) -> None:
    await tsb.import_xlsx(db, write_inline_xlsx(tmp_path / "202611R3.xlsx"))
    catalog = ModelsFile.model_validate({
        "families": [{
            "key": "corolla_e210_sedan", "tier": "P1", "make": "Toyota", "model": "Corolla", "generation": "E210",
            "years": {"min": 2019, "max": 2022}, "tsb_brand_codes": [144],
            "variants": [
                {"key": "hybrid_18", "engine": "1.8 Hybrid", "tsb_type_patterns": ["COROLLA 1.8 HYBRID"],
                 "gearbox_options": [{"gearbox": "e_cvt"}]},
                {"key": "mds_16", "engine": "1.6", "tsb_type_patterns": ["COROLLA 1.6 * MULTIDRIVE S"],
                 "gearbox_options": [{"gearbox": "cvt"}]},
            ],
        }],
    })
    matrix = await variant_availability(db, catalog)
    assert matrix == {"corolla_e210_sedan.hybrid_18": {2019, 2020, 2021, 2022},
                      "corolla_e210_sedan.mds_16": {2019, 2020}}


# --------------------------------------------------------------------------- models.yaml regex patterns
# models.yaml documents tsb_type_patterns as Python regular expressions on the folded TSB 'Tip Adı';
# until 2026-11-29 they were read as token sequences and never matched (K lookups ignored them and
# the spec 5.6 variant x model-year availability map was empty).


def test_regex_patterns_match_the_folded_type_name() -> None:
    sedan, hb, facelift = ("COROLLA 1.8 HYBRID DREAM E-CVT", "COROLLA HB 1.8 HYBRID DREAM E-CVT",
                           "COROLLA HYBRID 1.8 DREAM E-CVT FL")
    rx = r"^corolla 1\.8 hybrid\b"
    assert is_regex_pattern(rx) and not is_regex_pattern("COROLLA 1.6 * MULTIDRIVE S")
    assert pattern_matches(rx, vehicle_tokens(sedan), text=sedan)
    assert not pattern_matches(rx, vehicle_tokens(hb), text=hb)
    assert not pattern_matches(rx, vehicle_tokens(facelift), text=facelift)
    assert pattern_matches(rx, vehicle_tokens(sedan))  # canonical token text works too
    # written for the folded name: parentheses and 'rs line' survive only there
    civic = "CIVIC SEDAN 1.6 (125) ELEGANCE OV"
    assert pattern_matches(r"^civic sedan\b.*1\.6 \(125\).*\bov\b", vehicle_tokens(civic), text=civic)
    assert not pattern_matches(r"^civic sedan\b.*1\.6 \(125\).*\bov\b", vehicle_tokens(civic))
    clio = "CLIO RS LINE 1.3 TCE EDC 130"
    assert pattern_matches(r"^clio (touch|icon|rs line) 1\.3 tce edc 130", vehicle_tokens(clio), text=clio)
    egea = "EGEA SEDAN 1.6 .JET 130DCTGSR"
    assert pattern_matches(r"^egea (sedan|hb|hatchback)\b.*1\.6 (m\.?jet|multijet|\.jet) 130 ?dct",
                           vehicle_tokens(egea), text=egea)
    # an invalid expression falls back to the token rule instead of raising
    assert pattern_matches("COROLLA 1.8 ([", vehicle_tokens(sedan), text=sedan)
    assert not pattern_matches("COROLLA 1.6 ([", vehicle_tokens(sedan), text=sedan)


def test_filter_by_patterns_with_models_yaml_regex() -> None:
    kept = filter_by_patterns(cands(TOYOTA, 2022), [r"^corolla 1\.8 hybrid\b"])
    assert {tsb_key(c.brand_code, c.type_code) for c in kept} == {"144-1282", "144-1283", "144-1284"}
    hb = filter_by_patterns(cands(TOYOTA, 2022), [r"^corolla (hb|touring sports|ts)\b.*1\.8 hybrid"])
    assert {tsb_key(c.brand_code, c.type_code) for c in hb} == {"144-1302"}
    egea = filter_by_patterns(cands(FIAT, 2022), [r"^egea (sedan|hb|hatchback)\b.*1\.6 m\.?jet 130 ?dct"])
    assert {tsb_key(c.brand_code, c.type_code) for c in egea} == {"100-1449"}  # not the Cross


async def test_variant_availability_with_the_repo_models_yaml(db: Database, tmp_path: Path) -> None:
    await tsb.import_xlsx(db, write_inline_xlsx(tmp_path / "202611R3.xlsx"))
    matrix = await variant_availability(db, load_models())
    assert matrix["corolla_e210_sedan_hybrid.hybrid_18"] == {2019, 2020, 2021, 2022}
    assert matrix["corolla_e210_hb_ts_hybrid.hybrid_18"] == {2020, 2021, 2022}
    assert matrix["egea_16_mjet_130_dct.mjet_130_dct"] == {2022, 2023, 2024}
    assert matrix["egea_cross.mjet_130_dct"] == {2022, 2023}
    assert matrix["clio5_10tce_xtronic.tce10_xtronic"] == {2021, 2022, 2023}
    assert matrix["megane4_13tce.tce13_sedan"] == {2021, 2022}
    assert matrix["megane4_13tce.tce13_hb"] == {2019, 2020}


async def test_lookup_k_uses_the_variant_regex(db: Database, tmp_path: Path) -> None:
    await tsb.import_xlsx(db, write_inline_xlsx(tmp_path / "202611R3.xlsx"))
    family = load_models().family("corolla_e210_sedan_hybrid")
    assert family is not None
    patterns = family.variant("hybrid_18").tsb_type_patterns  # type: ignore[union-attr]
    # no body, no trim: the sedan pattern keeps HB/Cross types out, cheapest sedan hybrid wins
    bare = corolla(model_year=2022, package_text="1.8", body=None, fuel="Benzin")
    m = await lookup_k(db, bare, brand_codes=family.tsb_brand_codes, patterns=patterns)
    assert m is not None and m.tsb_key == "144-1283"
    assert not any("kalıplarına uyan tip yok" in n for n in m.notes)
    assert not any("HB" in alt or "CROSS" in alt for alt in m.alternatives)


def test_hybrid_family_beats_a_benzin_fuel_field() -> None:
    """Otokoç/Toyota write 'Benzin' for factory hybrids: the hybrid family hint decides the fuel."""
    otokoc = corolla(model_year=2020, package_text="1.8 Dream", fuel="Benzin")
    hint = ModelMatch(family_key="corolla_e210_sedan_hybrid", variant_key="hybrid_18", model="Corolla")
    m = match_listing_to_tsb(otokoc, cands(TOYOTA, 2020), match=hint)
    assert m is not None and m.tsb_key == "144-1282"
    petrol = corolla(model_year=2020, package_text="1.6 Vision", fuel="Benzin", gearbox_class=GearboxClass.CVT)
    m2 = match_listing_to_tsb(petrol, cands(TOYOTA, 2020), match=ModelMatch(family_key="corolla_e210_sedan_16"))
    assert m2 is not None and m2.tsb_key == "144-1270"  # a petrol family keeps the petrol type


async def test_tsb_key_resolver_caches_and_never_needs_a_catalog(db: Database, tmp_path: Path) -> None:
    await tsb.import_xlsx(db, write_inline_xlsx(tmp_path / "202611R3.xlsx"))
    resolver = TsbKeyResolver(db)
    comp_listing = corolla(model_year=2021, family_key="corolla_e210_sedan_hybrid")
    assert await resolver.tsb_key(comp_listing) == "144-1282"
    assert await resolver.tsb_key(comp_listing) == "144-1282"  # cached
    assert await resolver.tsb_key(corolla(model_year=None)) is None
    assert await resolver.tsb_key(corolla(make="Tesla", model="Model 3", model_year=2021)) is None
    with_catalog = TsbKeyResolver(db, catalog=load_models())
    assert await with_catalog.tsb_key(comp_listing.model_copy(update={"body": None})) == "144-1282"


# --------------------------------------------------------------------------- round 2c (2026-11-30)
# K10 verification with real TSB rows, hyphenated model names, the drive train, the displacement-
# preserving body step and the nearest-year rule for an engine TSB does not list in that year.

TSB_SNAPSHOT = Path(__file__).resolve().parents[1] / "samples" / "market" / "tsb" / "tsb_202611.jsonl"


def _rows(names: dict[str, tuple[str, str, dict[int, int]]]) -> list[tuple[int, int, str, str, dict[int, int]]]:
    out = []
    for key, (brand_name, type_name, values) in names.items():
        brand, type_code = (int(p) for p in key.split("-"))
        out.append((brand, type_code, brand_name, type_name, values))
    return out


def _cands(rows: list[tuple[int, int, str, str, dict[int, int]]], year: int) -> list[TsbCandidate]:
    return [TsbCandidate(brand_code=b, type_code=t, type_name=name, amount=values[year])
            for b, t, _, name, values in rows if year in values]


# TSB 202611R3 values (samples/market/tsb/tsb_202611.jsonl)
VW_ROWS = _rows({
    "153-1550": ("VOLKSWAGEN", "T-CROSS 1.0 TSI 110 LIFE", {2022: 1318000, 2023: 1345000}),
    "153-1551": ("VOLKSWAGEN", "T-CROSS 1.0 TSI 110 LIFE DSG", {2022: 1519697, 2023: 1583000}),
    "153-1552": ("VOLKSWAGEN", "T-CROSS 1.0 TSI 110 STYLE DSG", {2022: 1595000, 2023: 1662000}),
    "153-1563": ("VOLKSWAGEN", "T-ROC 1.5 TSI 150 DSG LIFE", {2022: 1779347, 2023: 1834000}),
    "153-1564": ("VOLKSWAGEN", "T-ROC 1.5 TSI 150 DSG STYLE", {2022: 1931000, 2023: 1991000}),
})
VITARA_ROWS = _rows({
    "130-1019": ("SUZUKI", "VITARA 1.6 GL+ 120 AT", {2017: 1006991}),
    "130-1020": ("SUZUKI", "VITARA 1.6 GL+ 120 4x4 AT", {2017: 1044424}),
    "130-1022": ("SUZUKI", "VITARA 1.6 GLX AT", {2017: 1104368}),
    "130-1023": ("SUZUKI", "VITARA 1.6 GLX 4x4 AT", {2017: 1132703}),
})
CIVIC_ROWS = _rows({
    "61-1196": ("HONDA", "CIVIC 4D ELEGANCE 1.6 125 OV", {2019: 1473000, 2020: 1491000, 2021: 1500259}),
    "61-1199": ("HONDA", "CIVIC 4D ELEGANCE ECO 1.6 125 OV", {2019: 1391000, 2020: 1499000, 2021: 1538000}),
    "61-1202": ("HONDA", "CIVIC 4D ELEGANCE 1.5 182 OV", {2019: 1531000, 2020: 1550000, 2021: 1748000}),
    "61-1223": ("HONDA", "CIVIC SEDAN 1.5 129 ECO AT PREMIUM", {2021: 1659000, 2022: 1754000, 2023: 1862000}),
    "61-1226": ("HONDA", "CIVIC SEDAN 1.5 182 ELEGANCE AT", {2021: 1750181, 2022: 1944652, 2023: 2057000,
                                                          2024: 2099000}),
})
CHR_ROWS = _rows({
    "144-1295": ("TOYOTA", "C-HR 1.8 HYBRID FLAME E-CVT", {2023: 1947000, 2024: 1987000}),
    "144-1296": ("TOYOTA", "C-HR 1.8 HYBRID PASSION E-CVT", {2023: 2150000, 2024: 2208000}),
    "144-1383": ("TOYOTA", "C-HR 1.8 (140) HYBRID PASSION E-CVT", {2023: 2164000, 2024: 2208500}),
})


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("T-ROC 1.5 TSI 150 DSG LIFE", "troc 1.5 tsi 150 dsg life"),
        ("T-CROSS 1.0 TSI 110 LIFE DSG", "tcross 1.0 tsi 110 life dsg"),
        ("Volkswagen T Roc 1.5 TSI", "volkswagen troc 1.5 tsi"),
        ("EGEA CROSS URBAN 1.6 M.JET 130 DCT", "egea cross urban 1.6 mjet 130 dct"),  # body word stays
        ("1.6 MJET 130HP CROSS LOUNGE DCT", "1.6 mjet 130 hp cross lounge dct"),
        ("1.8 Hybrid 4x2 Passion e-CVT 140HP", "1.8 hybrid 4x2 passion ecvt 140 hp"),
        ("1.4 TCe 90 BG", "1.4 tce 90 bg"),
    ],
)
def test_round_2c_normalisation(text: str, expected: str) -> None:
    assert normalize_vehicle_text(text) == expected


def test_t_roc_never_takes_a_t_cross_type() -> None:
    """'T-Roc' and 'T-Cross' used to share the model token 't' and the SUV body made 'CROSS' win."""
    troc = listing(make="Volkswagen", model="T-Roc", package_text="1.5 TSI Life DSG", body="SUV", fuel="Benzin",
                   model_year=2022, gearbox_class=GearboxClass.DCT_WET)
    m = match_listing_to_tsb(troc, _cands(VW_ROWS, 2022))
    assert m is not None and m.tsb_key == "153-1563" and not m.engine_mismatch
    tcross = troc.model_copy(update={"model": "T-Cross", "package_text": "1.0 TSI Life DSG"})
    m2 = match_listing_to_tsb(tcross, _cands(VW_ROWS, 2022))
    assert m2 is not None and m2.tsb_key == "153-1551"
    spaced = troc.model_copy(update={"model": "T Roc"})
    assert match_listing_to_tsb(spaced, _cands(VW_ROWS, 2022)).tsb_key == "153-1563"  # type: ignore[union-attr]
    title_only = troc.model_copy(update={"model": None, "title": "Volkswagen T-Roc 1.5 TSI Style DSG"})
    m3 = match_listing_to_tsb(title_only, _cands(VW_ROWS, 2022))
    assert m3 is not None and m3.tsb_key.startswith("153-156")  # a T-ROC type, never a T-CROSS one


@pytest.mark.parametrize(
    ("package", "extra", "expected"),
    [
        ("1.6 GLX 4x4", {}, "130-1023"),
        ("1.6 GL+ AllGrip", {}, "130-1020"),
        ("1.6 GLX", {"drive": "4WD (Sürekli)"}, "130-1023"),  # sahibinden 'Çekiş'
        ("1.6 GLX", {"drive": "AWD (Elektronik)"}, "130-1023"),
        ("1.6 GLX", {"drive": "Önden Çekiş"}, "130-1022"),
        ("1.6 GLX", {}, "130-1022"),  # no drive word: the cheaper two-wheel-drive type
    ],
)
def test_vitara_4x4_prefers_4x4_types(package: str, extra: dict, expected: str) -> None:
    vitara = listing(make="Suzuki", model="Vitara", package_text=package, fuel="Benzin", model_year=2017,
                     gearbox_class=GearboxClass.TORQUE_CONVERTER, extra=extra)
    m = match_listing_to_tsb(vitara, _cands(VITARA_ROWS, 2017))
    assert m is not None and m.tsb_key == expected


def test_civic_2021_16_sedan_keeps_its_engine() -> None:
    """The 2021 1.6 sedan is 'CIVIC 4D ... 1.6 125'; the 'CIVIC SEDAN' rows of 2021 are 1.5 Turbo types:
    the body step used to keep only those and the car took the 1.5 Turbo's K."""
    civic = listing(make="Honda", model="Civic", package_text="1.6 i-VTEC Elegance", body="Sedan", fuel="Benzin",
                    model_year=2021, gearbox_class=GearboxClass.CVT)
    m = match_listing_to_tsb(civic, _cands(CIVIC_ROWS, 2021))
    assert m is not None and (m.tsb_key, m.k, m.engine_mismatch) == ("61-1196", 1500259, False)


def test_power_written_with_its_unit_selects_the_generation() -> None:
    """Toyota Plaza: '... e-CVT 140HP' = 2nd generation C-HR, '122HP' = 1st generation."""
    ax20 = listing(make="Toyota", model="C-HR", package_text="1.8 Hybrid 4x2 Passion e-CVT 140HP", fuel="Hibrit",
                   model_year=2023, gearbox_class=GearboxClass.E_CVT)
    m = match_listing_to_tsb(ax20, _cands(CHR_ROWS, 2023))
    assert m is not None and m.tsb_key == "144-1383"
    ax10 = ax20.model_copy(update={"package_text": "1.8 Hybrid 4x2 Passion e-CVT 122HP"})
    m2 = match_listing_to_tsb(ax10, _cands(CHR_ROWS, 2023))
    assert m2 is not None and m2.tsb_key == "144-1296"


async def test_lookup_k_takes_the_same_engine_from_the_nearest_model_year(db: Database, tmp_path: Path) -> None:
    """A 2022 Civic 1.6: TSB 2022 lists only 1.5 types. The 1.5 Turbo's K is never used; the 1.6 type
    of the nearest year (2021) is, with low confidence and a model-year question."""
    await tsb.import_xlsx(db, write_inline_xlsx(tmp_path / "202611R3.xlsx", CIVIC_ROWS))
    civic = listing(make="Honda", model="Civic", package_text="1.6 i-VTEC Elegance", body="Sedan", fuel="Benzin",
                    model_year=2022, gearbox_class=GearboxClass.CVT)
    pure = match_listing_to_tsb(civic, await candidates_for(db, [61], 2022))
    assert pure is not None and pure.engine_mismatch  # what lookup_k must not return as is
    m = await lookup_k(db, civic, brand_codes=[61])
    assert m is not None
    assert (m.tsb_key, m.k, m.k_year) == ("61-1196", 1500259, 2021)
    assert m.ambiguous and m.score <= 0.5 and not m.engine_mismatch
    assert m.question is not None and m.question.code == "tsb_model_yili" and "2022" in m.question.text
    assert any("en yakın model yılı 2021" in n for n in m.notes)
    # the listing's own year with a 1.6 type: no fallback, no question
    own = await lookup_k(db, civic.model_copy(update={"model_year": 2021}), brand_codes=[61])
    assert own is not None and own.tsb_key == "61-1196" and own.k_year is None and own.question is None


async def test_lookup_k_gives_no_k_for_an_engine_tsb_never_lists_nearby(db: Database, tmp_path: Path) -> None:
    await tsb.import_xlsx(db, write_inline_xlsx(tmp_path / "202611R3.xlsx", CIVIC_ROWS))
    odd = listing(make="Honda", model="Civic", package_text="1.8 i-VTEC Elegance", body="Sedan", fuel="Benzin",
                  model_year=2022, gearbox_class=GearboxClass.CVT)
    assert await lookup_k(db, odd, brand_codes=[61]) is None


async def test_lookup_k_retries_without_patterns_of_another_engine(db: Database, tmp_path: Path) -> None:
    await tsb.import_xlsx(db, write_inline_xlsx(tmp_path / "202611R3.xlsx", CIVIC_ROWS))
    civic = listing(make="Honda", model="Civic", package_text="1.6 i-VTEC Elegance", body="Sedan", fuel="Benzin",
                    model_year=2021, gearbox_class=GearboxClass.CVT)
    m = await lookup_k(db, civic, brand_codes=[61], patterns=["civic sedan 1.5 182"])
    assert m is not None and m.tsb_key == "61-1196" and m.k_year is None
    assert any("kalıpları ilandaki motoru kapsamıyor" in n for n in m.notes)


async def test_tsb_key_resolver_skips_comps_of_an_engine_tsb_does_not_list(db: Database, tmp_path: Path) -> None:
    """A comp never gets another engine's K (a 1.3 Multijet comp priced with a 1.6 DCT K)."""
    await tsb.import_xlsx(db, write_inline_xlsx(tmp_path / "202611R3.xlsx", CIVIC_ROWS))
    resolver = TsbKeyResolver(db)
    odd = listing(make="Honda", model="Civic", package_text="1.8 i-VTEC Elegance", body="Sedan", fuel="Benzin",
                  model_year=2022, gearbox_class=GearboxClass.CVT)
    assert await resolver.tsb_key(odd) is None
    good = odd.model_copy(update={"package_text": "1.6 i-VTEC Elegance", "model_year": 2021})
    assert await resolver.tsb_key(good) == "61-1196"


async def test_variant_availability_reads_regex_patterns(db: Database, tmp_path: Path) -> None:
    """K10: a regex pattern (models.yaml facelift exclusions) works in variant_availability."""
    rows = _rows({
        "144-1302": ("TOYOTA", "COROLLA HB 1.8 HYBRID DREAM E-CVT", {2020: 1375785, 2021: 1861045, 2022: 2035000}),
        "144-1379": ("TOYOTA", "COROLLA HB 1.8 HYBRID FLAME E-CVT FL", {2023: 1780000, 2024: 1816000}),
        "144-1395": ("TOYOTA", "COROLLA TOURING SPORTS 1.8 HYBRID", {2019: 1565000}),
        "144-1404": ("TOYOTA", "COROLLA HB 1.8 HYBRID GR SPORT E-CVT", {2025: 2208000}),
    })
    await tsb.import_xlsx(db, write_inline_xlsx(tmp_path / "202611R3.xlsx", rows))
    catalog = ModelsFile.model_validate({
        "families": [{
            "key": "corolla_hb", "tier": "P1", "make": "Toyota", "model": "Corolla", "generation": "E210",
            "years": {"min": 2019, "max": 2022}, "tsb_brand_codes": [144],
            "variants": [
                {"key": "regex", "engine": "1.8 Hybrid", "gearbox_options": [{"gearbox": "e_cvt"}],
                 "tsb_type_patterns": [r"^corolla (hb|ts|touring sports) 1\.8 hybrid\b(?!.*\b(fl|gr sport)\b)"]},
                {"key": "tokens", "engine": "1.8 Hybrid", "gearbox_options": [{"gearbox": "e_cvt"}],
                 "tsb_type_patterns": ["corolla hb 1.8 hybrid", "corolla ts 1.8 hybrid"]},
            ],
        }],
    })
    matrix = await variant_availability(db, catalog)
    assert matrix["corolla_hb.regex"] == {2019, 2020, 2021, 2022}  # FL and GR Sport rows left out
    assert matrix["corolla_hb.tokens"] == {2019, 2020, 2021, 2022, 2023, 2024, 2025}  # token form cannot


async def test_variant_availability_with_the_repo_models_yaml_and_real_toyota_rows(db: Database,
                                                                                   tmp_path: Path) -> None:
    """K10 with the real TSB 202611 Toyota rows: E170 and E210 1.6 MDS no longer share a pattern (the
    spec 5.6 '2019 Corolla 1.6 MDS' trap), facelift rows stay out, Prius/Yaris/C-HR generations apart."""
    import json

    if not TSB_SNAPSHOT.is_file():
        pytest.skip("TSB snapshot samples/market/tsb/tsb_202611.jsonl missing")
    rows = []
    for line in TSB_SNAPSHOT.read_text(encoding="utf-8").splitlines():
        item = json.loads(line)
        if item["brand_code"] == 144:
            rows.append((144, int(item["type_code"]), "TOYOTA", item["type_name"],
                         {int(y): int(v) for y, v in item["values"].items() if v}))
    await tsb.import_xlsx(db, write_inline_xlsx(tmp_path / "202611R3.xlsx", rows))
    matrix = await variant_availability(db, load_models())
    assert matrix["corolla_e210_sedan_16.vvt_16"] == {2019, 2020}
    assert matrix["corolla_e170.vvt_16"] == set(range(2013, 2019))
    assert matrix["corolla_e210_sedan_15.df_15"] == {2021, 2022}
    assert matrix["corolla_e210_hb_ts_hybrid.hybrid_18"] == {2019, 2020, 2021, 2022}
    assert matrix["prius_xw30_hybrid.hybrid_18"] == {2012, 2013, 2014, 2015}
    assert matrix["prius_xw50_hybrid.hybrid_18"] == {2016, 2017, 2018}
    assert matrix["yaris_xp130.hybrid_15"] == set(range(2012, 2021))
    assert matrix["chr_ax20_hybrid.hybrid_18_140"] == {2023, 2024, 2025, 2026}
    assert 2025 not in matrix["chr_ax10_hybrid.hybrid_18"]
