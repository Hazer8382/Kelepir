"""config/models.yaml (workstream D): schema, integrity and key facts.

The file is data for normalize.generation / normalize.gearbox (A). Those modules are not written
yet, so this test carries a small *reference matcher* that follows the semantics documented in
the header of config/models.yaml. It is a test helper only, not production code.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from pathlib import Path

import pytest

from kelepir.config import loader
from kelepir.config.schemas import Family, GearboxOption, ModelsFile, Variant, XEntry, YearRange
from kelepir.core.enums import GearboxClass, Tier

CONFIG_DIR = Path(__file__).resolve().parents[1] / "tests" / "fixtures" / "config_ref"

_FOLD = str.maketrans({"İ": "i", "I": "i", "ı": "i", "Ş": "s", "ş": "s", "Ğ": "g", "ğ": "g",
                       "Ç": "c", "ç": "c", "Ö": "o", "ö": "o", "Ü": "u", "ü": "u", "é": "e",
                       "ë": "e", "ò": "o"})
_TIER_RANK = {Tier.P1: 1, Tier.P2: 2, Tier.P3: 3, Tier.P4: 4, Tier.X: 5}
_AUTO_FIELDS = {"otomatik", "yari otomatik"}


# --------------------------------------------------------------------------- reference matcher
def fold(text: str | None) -> str:
    if not text:
        return ""
    folded = text.translate(_FOLD).lower()
    folded = re.sub(r"(?<=\d),(?=\d)", ".", folded)
    return re.sub(r"\s+", " ", folded).strip()


def has_phrase(text: str, phrase: str) -> bool:
    """Whole-token phrase match on folded text (never a raw substring)."""
    wanted = fold(phrase)
    return bool(wanted) and re.search(rf"(?<![0-9a-z]){re.escape(wanted)}(?![0-9a-z])", text) is not None


@dataclass
class L:
    """Minimal listing for the reference matcher."""

    make: str
    model: str
    version: str = ""
    year: int | None = None
    fuel: str | None = None
    body: str | None = None
    gearbox_field: str | None = None
    title: str = ""

    @property
    def text(self) -> str:
        return fold(f"{self.make} {self.model} {self.version} {self.title}")

    @property
    def model_text(self) -> str:
        return fold(f"{self.model} {self.version} {self.title}")


@dataclass
class Match:
    family: Family | None = None
    variant: Variant | None = None
    tier: Tier = Tier.P4
    gearbox: GearboxClass = GearboxClass.UNKNOWN
    x_ids: list[str] = field(default_factory=list)
    data_errors: list[str] = field(default_factory=list)

    @property
    def family_key(self) -> str | None:
        return self.family.key if self.family else None


def family_candidates(cat: ModelsFile, lst: L) -> list[Family]:
    scored: list[tuple[int, Family]] = []
    for fam in cat.families:
        if fold(fam.make) != fold(lst.make):
            continue
        hits = [len(fold(n)) for n in (fam.model, *fam.model_aliases) if has_phrase(lst.model_text, n)]
        if hits:
            scored.append((max(hits), fam))
    if not scored:
        return []
    best = max(score for score, _ in scored)
    return [fam for score, fam in scored if score == best]


def variant_matches(fam: Family, var: Variant, lst: L) -> bool:
    text = lst.text
    if not any(has_phrase(text, t) for t in var.engine_tokens):
        return False
    if any(has_phrase(text, t) for t in var.exclude_tokens):
        return False
    if lst.year is not None:
        if not fam.years.contains(lst.year):
            return False
        if not var.years.is_open and not var.years.contains(lst.year):
            return False
    body = var.body or fam.body
    if lst.body and body and fold(lst.body) not in {fold(b) for b in body}:
        return False
    if lst.fuel and var.fuel and fold(lst.fuel) not in {fold(f) for f in var.fuel}:
        return False
    return True


def classify(var: Variant, lst: L) -> GearboxClass:
    if fold(lst.gearbox_field) == "manuel":
        return GearboxClass.MANUAL
    options = var.options_for_year(lst.year)
    auto = [o for o in options if o.gearbox is not GearboxClass.MANUAL]
    by_token = {o.gearbox for o in auto if any(has_phrase(lst.text, t) for t in o.tokens)}
    if len(by_token) == 1:
        return next(iter(by_token))
    classes = {o.gearbox for o in auto}
    has_manual = len(auto) < len(options)
    claims_auto = fold(lst.gearbox_field) in _AUTO_FIELDS
    if len(classes) == 1 and (claims_auto or not has_manual):
        return next(iter(classes))
    return GearboxClass.UNKNOWN


def tier_for(fam: Family, var: Variant, gearbox: GearboxClass, year: int | None) -> Tier:
    option_tier = next((o.tier for o in var.options_for_year(year) if o.gearbox is gearbox and o.tier), None)
    return option_tier or var.tier or fam.tier


def entry_matches(entry: XEntry, lst: L, gearbox: GearboxClass, *, automatic: bool = False) -> bool:
    if entry.makes and fold(lst.make) not in {fold(m) for m in entry.makes}:
        return False
    if entry.models and not any(has_phrase(lst.model_text, m) for m in entry.models):
        return False
    if entry.tokens and not any(has_phrase(lst.text, t) for t in entry.tokens):
        return False
    if not entry.years.is_open and not entry.years.contains(lst.year):
        return False
    if entry.fuel and fold(lst.fuel) not in {fold(f) for f in entry.fuel}:
        return False
    if entry.gearbox_classes and gearbox not in entry.gearbox_classes:
        return False
    if automatic:
        claims = fold(lst.gearbox_field) in _AUTO_FIELDS or gearbox not in (GearboxClass.MANUAL, GearboxClass.UNKNOWN)
        if not claims:
            return False
    return True


def match(cat: ModelsFile, lst: L) -> Match:
    result = Match(tier=cat.defaults.unlisted_tier)
    pairs = [(f, v) for f in family_candidates(cat, lst) for v in f.variants if variant_matches(f, v, lst)]
    if pairs:
        rated = []
        for fam, var in pairs:
            gearbox = classify(var, lst)
            rated.append((_TIER_RANK[tier_for(fam, var, gearbox, lst.year)], fam, var, gearbox))
        rank, result.family, result.variant, result.gearbox = max(rated, key=lambda r: r[0])
        result.tier = next(t for t, r in _TIER_RANK.items() if r == rank)
    elif fold(lst.gearbox_field) == "manuel":
        result.gearbox = GearboxClass.MANUAL
    if fold(lst.make) in {fold(b) for b in cat.x.brands}:
        result.x_ids.append("brand")
    for entry in (*cat.x.engines, *cat.x.gearboxes, *cat.x.models):
        if entry_matches(entry, lst, result.gearbox):
            result.x_ids.append(entry.id)
    if result.x_ids:
        result.tier = Tier.X
    for combo in cat.impossible:
        as_entry = XEntry(id=combo.id, reason=combo.reason, makes=combo.makes, models=combo.models,
                          tokens=combo.tokens, years=combo.years, gearbox_classes=combo.gearbox_classes)
        if entry_matches(as_entry, lst, result.gearbox, automatic=combo.automatic):
            result.data_errors.append(combo.id)
    return result


# --------------------------------------------------------------------------- fixtures
@pytest.fixture(scope="module")
def cat() -> ModelsFile:
    return loader.load_models(cfg_dir=CONFIG_DIR)


# U23 (2026-11-30, user decision): every 1.0-litre engine is never shown; these families are tier X.
U23_FAMILIES = {"clio5_10tce_xtronic", "taliant_10tce_xtronic", "sandero3_10tce_cvt"}
# U28 (2026-11-30 evening, user decision): the Corolla 1.5 Dynamic Force (M15A, 2020+) is never bought.
U28_FAMILIES = {"corolla_e210_sedan_15"}


def fam(cat: ModelsFile, key: str) -> Family:
    found = cat.family(key)
    assert found is not None, key
    return found


# --------------------------------------------------------------------------- schema / integrity
def test_models_yaml_validates_and_is_filled(cat: ModelsFile) -> None:
    assert cat.defaults.unlisted_tier is Tier.P4
    assert len(cat.families) >= 60
    tiers = {f.tier for f in cat.families}
    assert {Tier.P1, Tier.P2, Tier.P3} <= tiers
    # U23 (2026-11-30): the 1.0-litre families and (U28) the Corolla 1.5 are tier X (kept for matching
    # and kasko).
    assert {f.key for f in cat.families if f.tier is Tier.X} == U23_FAMILIES | U28_FAMILIES
    assert len(cat.x.brands) >= 30 and cat.x.engines and cat.x.gearboxes and cat.x.models
    assert len(cat.impossible) >= 10


def _within(inner: YearRange, outer: YearRange) -> bool:
    """``inner`` lies inside ``outer``; an open end of ``outer`` accepts anything on that side."""
    low_ok = outer.min is None or (inner.min is not None and inner.min >= outer.min)
    high_ok = outer.max is None or (inner.max is not None and inner.max <= outer.max)
    return low_ok and high_ok


_REGEX_CHARS = re.compile(r"[\^$\\()\[\]?+|{}]")


def test_families_are_consistent(cat: ModelsFile) -> None:
    brands = {fold(b) for b in cat.x.brands}
    for f in cat.families:
        assert fold(f.make) not in brands, f"{f.key}: listed family of an X brand"
        assert f.sources and f.notes, f"{f.key}: sources/notes missing"
        assert f.years.min is not None, f"{f.key}: family years need a start"
        assert all(f.years.contains(y) for y in f.extension_years), f.key  # open max: 'MY2019+'
        if f.tier in (Tier.P1, Tier.P2):
            assert f.chronic_issues and f.checklist, f"{f.key}: chronic issues/checklist missing"
        for v in f.variants:
            where = f"{f.key}.{v.key}"
            assert v.engine_tokens, where
            if not v.years.is_open:
                assert _within(v.years, f.years), where
            span = v.years if not v.years.is_open else f.years
            autos = [o for o in v.gearbox_options if o.gearbox is not GearboxClass.MANUAL]
            # manual-only variants exist only in P4 engine separators (e.g. Egea 1.3 Multijet / 1.4 Fire):
            # their table keeps a manual car manual instead of borrowing an automatic family's table
            assert autos or (f.tier is Tier.P4 and "manuel" in fold(v.engine)), f"{where}: needs an automatic/AMT option"
            for o in v.gearbox_options:
                if not o.years.is_open:
                    assert _within(o.years, span), where
                _check_option(o, v, where)
            for p in v.price_hints:
                assert f.years.contains(p.model_year), f"{where}: price hint year {p.model_year}"
                assert p.source, where
                assert p.min_tl is not None and p.max_tl is not None and p.min_tl <= p.max_tl, where
                assert 500_000 <= p.min_tl <= 3_000_000, where
            for pattern in v.tsb_type_patterns:
                # token sequences by default; a regular expression (K10) must be anchored with '^' and
                # compile (pattern_matches reads any pattern with regex syntax as a regex)
                if _REGEX_CHARS.search(pattern):
                    assert pattern.startswith("^"), f"{where}: regex pattern without '^': {pattern!r}"
                    re.compile(pattern)


def _check_option(option: GearboxOption, variant: Variant, where: str) -> None:
    if option.gearbox is GearboxClass.AMT:
        assert option.tier is Tier.X and option.note, f"{where}: AMT option must be tier X with a note"
    if option.gearbox is GearboxClass.E_CVT:
        assert "hibrit" in {fold(x) for x in variant.fuel}, f"{where}: e-CVT only for hybrids"


def test_x_and_impossible_entries_have_criteria(cat: ModelsFile) -> None:
    for e in (*cat.x.engines, *cat.x.gearboxes, *cat.x.models):
        assert e.makes or e.models or e.tokens or e.fuel, e.id
        assert e.reason.strip(), e.id
    for c in cat.impossible:
        assert c.makes and (c.tokens or not c.years.is_open), c.id
        assert c.reason.strip(), c.id


def _resolves(cat: ModelsFile, key: str, aliases: dict[str, object]) -> bool:
    """A prior key is a family key, a 'family.variant' pair or a mapped provisional key."""
    if cat.family(key) is not None:
        return True
    fam_key, _, var_key = key.partition(".")
    family = cat.family(fam_key)
    if family is not None and var_key and family.variant(var_key) is not None:
        return True
    target = aliases.get(key)
    targets = target if isinstance(target, list) else [target]
    return target is not None and all(isinstance(t, str) and cat.family(t) is not None for t in targets)


def test_kasko_prior_keys_resolve_to_models(cat: ModelsFile) -> None:
    """Workstream B keys its ratio priors by models.yaml family keys (contracts.md 5.4)."""
    aliases = cat.extensions.get("family_key_aliases", {})
    for target in aliases.values():
        for t in target if isinstance(target, list) else [target]:
            assert cat.family(t) is not None, f"alias target {t} is not a family"
    prior = loader.load_kasko_prior(cfg_dir=CONFIG_DIR)
    unresolved = sorted(k for k in prior.families if not _resolves(cat, k, aliases))
    assert not unresolved, f"kasko_ratio_prior.yaml keys unknown to models.yaml: {unresolved}"


def test_reference_matcher_folds_and_respects_boundaries() -> None:
    assert fold("COROLLA 1,8 HİBRİT Şık") == "corolla 1.8 hibrit sik"
    assert has_phrase(fold("Egea 1.6 E-torQ AT6"), "at6")
    assert not has_phrase(fold("Egea Station Wagon Laureate"), "at")
    assert not has_phrase(fold("Yaris 1.33"), "1.3") and not has_phrase(fold("500X 1.6"), "500")


# --------------------------------------------------------------------------- key facts (task list)
def test_peugeot_308_16_thp_is_x(cat: ModelsFile) -> None:
    m = match(cat, L("Peugeot", "308", "1.6 THP Allure", 2014, "Benzin", gearbox_field="Otomatik"))
    assert m.tier is Tier.X and "psa_16_thp" in m.x_ids


@pytest.mark.parametrize("version", ["1.6 THP 156", ""])
def test_rcz_is_x(cat: ModelsFile, version: str) -> None:
    m = match(cat, L("Peugeot", "RCZ", version, 2013))
    assert m.tier is Tier.X and "peugeot_rcz" in m.x_ids


def test_egea_13_multijet_automatic_is_data_error(cat: ModelsFile) -> None:
    auto = match(cat, L("Fiat", "Egea", "1.3 Multijet Urban", 2018, "Dizel", gearbox_field="Otomatik"))
    assert "egea_13_multijet_auto" in auto.data_errors
    assert auto.tier is not Tier.X  # data errors never fail F1 by themselves
    manual = match(cat, L("Fiat", "Egea", "1.3 Multijet Urban", 2018, "Dizel", gearbox_field="Manuel"))
    assert "egea_13_multijet_auto" not in manual.data_errors


@pytest.mark.parametrize("version", ["1.8 Hybrid Dream", "1.8 Dream"])  # otonomi omits 'Hybrid'
def test_corolla_18_hybrid_2020_is_p1(cat: ModelsFile, version: str) -> None:
    m = match(cat, L("Toyota", "Corolla", version, 2020, "Hibrit", "Sedan", "Otomatik"))
    assert m.family_key == "corolla_e210_sedan_hybrid" and m.tier is Tier.P1
    assert m.gearbox is GearboxClass.E_CVT and not m.x_ids and not m.data_errors


def test_clio5_xtronic_is_x_u23(cat: ModelsFile) -> None:
    """U23: the Clio 5 1.0 TCe X-Tronic was P1; a 1.0 engine is never shown now."""
    m = match(cat, L("Renault", "Clio", "1.0 TCe Touch X-Tronic", 2022, "Benzin", gearbox_field="Otomatik"))
    assert m.family_key == "clio5_10tce_xtronic" and m.tier is Tier.X and m.gearbox is GearboxClass.CVT
    assert {"engine_10_litre", "clio_xtronic_10"} <= set(m.x_ids)


def test_bmw_is_x_brand(cat: ModelsFile) -> None:
    m = match(cat, L("BMW", "3 Serisi", "320i ED Techno Plus", 2014, gearbox_field="Otomatik"))
    assert m.tier is Tier.X and m.x_ids == ["brand"]


def test_honda_civic_eco_carries_lpg_note(cat: ModelsFile) -> None:
    m = match(cat, L("Honda", "Civic", "1.6 i-VTEC Eco Elegance", 2014, gearbox_field="Otomatik"))
    assert m.family_key == "civic_fb7_16" and m.tier is Tier.P2
    assert m.gearbox is GearboxClass.TORQUE_CONVERTER
    for key in ("civic_fb7_16", "civic_fc5_16"):
        f = fam(cat, key)
        assert "LPG" in (f.notes or "") and "Eco" in (f.notes or "")
        assert any("LPG" in item and "Eco" in item for item in f.checklist)


# --------------------------------------------------------------------------- more table tests
@pytest.mark.parametrize(
    ("lst", "family_key", "tier", "gearbox"),
    [
        (L("Toyota", "Corolla", "1.6 Vision Multidrive S", 2019, "Benzin", "Sedan"), "corolla_e210_sedan_16", Tier.P1, GearboxClass.CVT),
        (L("Toyota", "Corolla", "1.6 Advance Multidrive S", 2015, "Benzin", "Sedan"), "corolla_e170", Tier.P2, GearboxClass.CVT),
        (L("Toyota", "Corolla", "HB 1.8 Hybrid Flame", 2020, "Hibrit", "Hatchback"), "corolla_e210_hb_ts_hybrid", Tier.P1, GearboxClass.E_CVT),
        (L("Toyota", "C-HR", "1.8 Hybrid Dynamic", 2017, "Hibrit"), "chr_ax10_hybrid", Tier.P1, GearboxClass.E_CVT),
        (L("Toyota", "Auris", "1.8 Hybrid Advance", 2017, "Hibrit"), "auris_e180_hybrid", Tier.P1, GearboxClass.E_CVT),
        (L("Toyota", "Prius", "1.8 Hybrid", 2013, "Hibrit"), "prius_xw30_hybrid", Tier.P1, GearboxClass.E_CVT),
        (L("Toyota", "Prius", "1.8 Hybrid", 2017, "Hibrit"), "prius_xw50_hybrid", Tier.P1, GearboxClass.E_CVT),
        (L("Toyota", "Yaris", "1.5 Hybrid Cool", 2018), "yaris_xp130", Tier.P2, GearboxClass.E_CVT),
        (L("Renault", "Megane", "Sedan 1.3 TCe Touch EDC", 2021, "Benzin", "Sedan"), "megane4_13tce", Tier.P1, GearboxClass.DCT_WET),
        (L("Renault", "Megane", "1.5 dCi Touch EDC", 2020, "Dizel", "Sedan"), "megane4_15bluedci", Tier.P1, GearboxClass.DCT_WET),
        (L("Renault", "Megane", "1.5 dCi Touch EDC", 2017, "Dizel", "Sedan"), "megane4_15dci_110", Tier.P1, GearboxClass.DCT_DRY),
        (L("Renault", "Megane", "1.2 TCe Icon EDC", 2018, "Benzin", "Sedan"), "megane4_12tce", Tier.P3, GearboxClass.DCT_WET),
        (L("Renault", "Clio", "1.3 TCe Icon EDC", 2020, "Benzin"), "clio5_13tce", Tier.P1, GearboxClass.DCT_WET),
        # MY2019 'CLIO HB ICON 1.3 TCE EDC 130' (TSB 122-1218) is an early Clio 5 (Clio 4 had no 1.3 TCe)
        (L("Renault", "Clio", "1.3 TCe Icon EDC", 2019, "Benzin"), "clio5_13tce", Tier.P1, GearboxClass.DCT_WET),
        (L("Renault", "Clio", "1.2 TCe Evolution Plus EDC", 2025, "Benzin"), "clio6", Tier.P4, GearboxClass.DCT_DRY),
        (L("Fiat", "Egea", "1.6 E-torQ Urban AT6", 2018, "Benzin"), "egea_16_etorq_at", Tier.P1, GearboxClass.TORQUE_CONVERTER),
        (L("Fiat", "Egea", "1.6 Multijet Easy DCT", 2023, "Dizel"), "egea_16_mjet_130_dct", Tier.P1, GearboxClass.DCT_DRY),
        (L("Fiat", "Egea", "1.6 Multijet Urban DCT", 2019, "Dizel"), "egea_16_mjet_120_dct", Tier.P2, GearboxClass.DCT_DRY),
        (L("Fiat", "Egea", "Cross 1.6 Multijet Street DCT", 2022, "Dizel"), "egea_cross", Tier.P1, GearboxClass.DCT_DRY),
        # Egea 1.5 T4 Hybrid: wet Magna 7HDT300 (fiat-egea.json), not the dry C635
        (L("Fiat", "Egea", "Cross 1.5 Hybrid Lounge", 2023, "Hibrit"), "egea_cross", Tier.P3, GearboxClass.DCT_WET),
        (L("Fiat", "Egea", "1.5 T4 Hybrid Urban", 2023, "Hibrit"), "egea_15_t4_hybrid", Tier.P3, GearboxClass.DCT_WET),
        (L("Hyundai", "Bayon", "1.4 MPI Jump DCT", 2023, "Benzin"), "bayon_14_mpi", Tier.P2, GearboxClass.TORQUE_CONVERTER),
        (L("Volkswagen", "Golf", "1.4 TSI Highline DSG", 2015, "Benzin"), "golf_7", Tier.P2, GearboxClass.DCT_DRY),
        (L("Citroen", "C4", "1.6 BlueHDi Feel EAT6", 2016, "Dizel"), "c4_b7_bluehdi", Tier.P3, GearboxClass.TORQUE_CONVERTER),
        (L("Ford", "Focus", "1.5 Ti-VCT Trend X", 2019, "Benzin"), "focus_4_at", Tier.P3, GearboxClass.TORQUE_CONVERTER),
        (L("Opel", "Crossland", "1.5 D Innovation", 2020, "Dizel"), "opel_crossland_15d", Tier.P3, GearboxClass.TORQUE_CONVERTER),
        # U3 made Taliant / Sandero 1.0 TCe Öncelik 2; U23 (1.0 engines never shown): test_u23_one_litre_matches
    ],
)
def test_listed_variants(cat: ModelsFile, lst: L, family_key: str, tier: Tier, gearbox: GearboxClass) -> None:
    lst.gearbox_field = lst.gearbox_field or "Otomatik"
    m = match(cat, lst)
    assert (m.family_key, m.tier, m.gearbox) == (family_key, tier, gearbox)
    assert not m.x_ids and not m.data_errors


@pytest.mark.parametrize(
    ("lst", "x_id"),
    [
        (L("Toyota", "Corolla", "1.4 D-4D Touch", 2015, "Dizel", gearbox_field="Otomatik"), "toyota_14_d4d_auto"),
        (L("Toyota", "Corolla", "1.4 D-4D MM", 2014), "toyota_multimode"),
        (L("Toyota", "Yaris", "1.33", 2010, gearbox_field="Yarı Otomatik"), "toyota_yaris_xp90_mmt"),
        (L("Toyota", "Corolla Cross", "1.8 Hybrid Flame", 2023, "Hibrit"), "corolla_cross"),
        (L("Renault", "Clio", "1.2 TCe Icon EDC", 2017, "Benzin", gearbox_field="Otomatik"), "clio4_dry_edc"),
        (L("Renault", "Fluence", "1.5 dCi Touch EDC", 2015, "Dizel", gearbox_field="Otomatik"), "fluence_dry_edc"),
        (L("Renault", "Captur", "1.2 TCe Icon EDC", 2017, "Benzin", gearbox_field="Otomatik"), "renault_h5ft_12tce_dry_edc"),
        (L("Citroen", "C4", "1.6 BlueHDi Feel", 2016, "Dizel", gearbox_field="Otomatik"), "citroen_c4_celysee_without_eat6"),
        (L("Citroen", "C-Elysee", "1.6 HDi", 2016, "Dizel", gearbox_field="Otomatik"), "citroen_c4_celysee_without_eat6"),
        (L("Peugeot", "2008", "1.2 PureTech Allure", 2018, "Benzin", gearbox_field="Otomatik"), "psa_12_puretech"),
        (L("Opel", "Crossland", "1.2 Turbo Excellence", 2019, "Benzin", gearbox_field="Otomatik"), "opel_12_turbo_puretech"),
        (L("Ford", "Focus", "1.6 Ti-VCT Trend X", 2015, "Benzin", gearbox_field="Otomatik"), "ford_dps6_by_engine"),
        (L("Ford", "Focus", "1.5 TDCi Titanium PowerShift", 2018, "Dizel"), "ford_powershift"),
        (L("Ford", "Focus", "1.0 EcoBoost Titanium", 2019, "Benzin", gearbox_field="Otomatik"), "ford_10_ecoboost"),
        (L("Volkswagen", "Jetta", "1.4 TSI 160 Highline DSG", 2013, "Benzin"), "vw_14_tsi_twincharger"),
        (L("Dacia", "Sandero", "1.5 dCi Easy-R", 2018, "Dizel"), "dacia_sandero_auto_before_2020"),
        (L("Dacia", "Symbol", "1.5 dCi Laureate", 2019, "Dizel", gearbox_field="Otomatik"), "dacia_symbol_auto_before_2021"),
        (L("Suzuki", "Vitara", "1.5 Hybrid AllGrip", 2023, "Hibrit", gearbox_field="Otomatik"), "suzuki_15_hybrid_ags"),
        (L("Opel", "Corsa", "1.3 CDTI Easytronic", 2016, "Dizel"), "amt_single_clutch"),
        (L("Audi", "A4", "2.0 TDI Multitronic", 2012, "Dizel"), "audi_multitronic"),
        (L("Renault", "Megane", "E-Tech Electric", 2023, "Elektrik"), "ev_fuel"),
        (L("Fiat", "Doblo", "Combi 1.6 Multijet", 2020, "Dizel"), "lcv_fiat"),
        (L("Ford", "Tourneo Courier", "1.5 TDCi", 2021, "Dizel"), "lcv_ford"),
    ],
)
def test_x_hits(cat: ModelsFile, lst: L, x_id: str) -> None:
    m = match(cat, lst)
    assert m.tier is Tier.X and x_id in m.x_ids, m.x_ids


@pytest.mark.parametrize(
    "lst",
    [
        L("Toyota", "Corolla", "1.4 D-4D Touch", 2015, "Dizel", gearbox_field="Manuel"),  # manual: F3, not X
        L("Renault", "Megane", "1.2 TCe Icon EDC", 2018, "Benzin", gearbox_field="Otomatik"),  # P3, not X
        L("Renault", "Clio", "1.3 TCe Icon EDC", 2019, "Benzin", gearbox_field="Otomatik"),  # Clio 5 MY2019: P1
        L("Toyota", "Corolla", "1.8 Hybrid Flame", 2021, "Hibrit", "Sedan", "Otomatik", "Elektrikli koltuk, cam tavan"),
        L("Mazda", "3", "1.5 Skyactiv-G Motion", 2016, "Benzin", gearbox_field="Otomatik"),  # unlisted: P4
    ],
)
def test_not_x(cat: ModelsFile, lst: L) -> None:
    m = match(cat, lst)
    assert m.tier is not Tier.X and not m.x_ids, m.x_ids


def test_amt_variant_gives_amt_and_tier_x(cat: ModelsFile) -> None:
    m = match(cat, L("Toyota", "Auris", "1.4 D-4D Advance", 2013, "Dizel", gearbox_field="Otomatik"))
    assert m.family_key == "auris_e180_16" and m.gearbox is GearboxClass.AMT and m.tier is Tier.X


def test_unlisted_automatic_defaults_to_p4(cat: ModelsFile) -> None:
    m = match(cat, L("Mazda", "3", "1.5 Skyactiv-G Motion", 2016, "Benzin", gearbox_field="Otomatik"))
    assert m.family is None and m.tier is Tier.P4


@pytest.mark.parametrize(
    ("lst", "error_id"),
    [
        (L("Fiat", "Egea", "1.6 Multijet Urban", 2021, "Dizel", gearbox_field="Otomatik"), "egea_2021_auto"),
        (L("Fiat", "Egea", "1.4 Fire Easy", 2019, "Benzin", gearbox_field="Otomatik"), "egea_manual_only_petrol_auto"),
        (L("Fiat", "Egea", "1.6 E-torQ Urban", 2020, "Benzin", gearbox_field="Otomatik"), "egea_etorq_after_2019"),
        (L("Fiat", "500", "1.0 Hybrid Dolcevita", 2021, "Hibrit", gearbox_field="Otomatik"), "fiat_mild_hybrid_auto"),
        (L("Renault", "Megane", "1.6 X-Tronic Touch", 2018, "Benzin", gearbox_field="Otomatik"), "megane4_xtronic"),
        (L("Renault", "Megane", "1.5 Blue dCi Touch EDC", 2017, "Dizel"), "megane_bluedci_before_2019"),
        (L("Renault", "Clio", "1.3 TCe Icon EDC", 2021, "Benzin", gearbox_field="Otomatik"), "clio5_13tce_not_2020"),
        (L("Renault", "Clio", "1.2 TCe Joy EDC", 2022, "Benzin", gearbox_field="Otomatik"), "clio_12tce_auto_2020_2024"),
        (L("Renault", "Clio", "1.5 Blue dCi Touch", 2021, "Dizel", gearbox_field="Otomatik"), "clio5_manual_only_engines_auto"),
        (L("Toyota", "Corolla", "1.5 Vision Multidrive S", 2020, "Benzin"), "corolla_15_before_2021"),
        (L("Toyota", "Corolla", "1.6 Dream Multidrive S", 2021, "Benzin"), "corolla_16_after_2020"),
        (L("Dacia", "Duster", "1.5 dCi Prestige EDC", 2019, "Dizel", gearbox_field="Otomatik"), "duster_auto_2019_2020"),
    ],
)
def test_data_errors(cat: ModelsFile, lst: L, error_id: str) -> None:
    assert error_id in match(cat, lst).data_errors


def test_row_without_gearbox_info(cat: ModelsFile) -> None:
    """Only-automatic variant -> accept without a token; a manual sibling makes it ambiguous."""
    hybrid = match(cat, L("Toyota", "Corolla", "1.8 Hybrid Dream", 2020, body="Sedan"))
    assert hybrid.gearbox is GearboxClass.E_CVT
    petrol = match(cat, L("Toyota", "Corolla", "1.6 Dream", 2020, body="Sedan"))
    assert petrol.family_key == "corolla_e210_sedan_16" and petrol.gearbox is GearboxClass.UNKNOWN


# --------------------------------------------------------------------------- plan coverage
@pytest.mark.parametrize(
    ("family_key", "first", "last"),
    [
        ("corolla_e210_sedan_hybrid", 2019, 2022),
        ("corolla_e210_sedan_16", 2019, 2020),
        ("corolla_e210_hb_ts_hybrid", 2019, 2022),
        ("chr_ax10_hybrid", 2016, 2023),  # AX10 sold to MY2023 (TSB 144-1295..1297); 2021-2023 extension years
        ("auris_e180_hybrid", 2017, 2018),  # TSB 144-1257..1263: Toyota TR Auris Hybrid only MY2017-2018
        ("prius_xw30_hybrid", 2011, 2015),  # MY2011 in the 202512R6 list
        ("prius_xw50_hybrid", 2016, 2018),
        ("megane4_13tce", 2019, None),  # plan: 2019+ (open-ended)
        ("megane4_15bluedci", 2019, None),  # open-ended: TSB FAZ2 Blue dCi EDC to MY2026
        ("megane4_15dci_110", 2016, 2019),
        ("clio5_13tce", 2019, 2020),  # MY2019 Icon (122-1218) is a Clio 5 too
        ("egea_16_etorq_at", 2015, 2019),
        ("egea_16_mjet_130_dct", 2022, 2026),
    ],
)
def test_p1_list_from_the_plan(cat: ModelsFile, family_key: str, first: int, last: int | None) -> None:
    f = fam(cat, family_key)
    assert f.tier is Tier.P1
    assert f.years.min == first and f.years.max == last
    assert all(v.tier in (None, Tier.P1) for v in f.variants)


def test_megane_13tce_hatchback_only_2019_2020(cat: ModelsFile) -> None:
    hb = fam(cat, "megane4_13tce").variant("tce13_hb")
    assert hb is not None and (hb.years.min, hb.years.max) == (2019, 2020) and hb.body == ["hatchback"]


@pytest.mark.parametrize(
    ("family_key", "tier"),
    [
        ("corolla_e210_sedan_15", Tier.X), ("corolla_e170", Tier.P2), ("auris_e180_16", Tier.P2),  # U28 (was P2)
        ("yaris_xp130", Tier.P2), ("civic_fb7_16", Tier.P2), ("civic_fc5_16", Tier.P2),
        ("elantra_ad_16_mpi", Tier.P2), ("cerato_yd_16_mpi", Tier.P2), ("i20_gb_14_mpi", Tier.P2),
        ("i20_bc3_14_mpi", Tier.P2), ("bayon_14_mpi", Tier.P2), ("stonic_14_mpi", Tier.P2),
        ("sportage_sl_16_gdi", Tier.P2), ("sportage_ql_16_gdi", Tier.P2), ("vitara_ly", Tier.P2),
        ("captur_mk2_13tce", Tier.P2), ("egea_16_mjet_120_dct", Tier.P2), ("golf_7", Tier.P2),
        ("jetta_a6", Tier.P2), ("octavia_a7", Tier.P2), ("polo_6c", Tier.P2), ("polo_aw", Tier.P2),
        ("megane4_12tce", Tier.P3), ("egea_15_t4_hybrid", Tier.P3), ("taliant_10tce_xtronic", Tier.X),  # U23 (U3: P2)
        ("sandero3_10tce_cvt", Tier.X), ("captur_mk1_15dci_edc", Tier.P3), ("kadjar_15dci_edc", Tier.P3),  # U23
        ("duster_mk1_15dci_edc", Tier.P3), ("duster_mk2_13tce_edc", Tier.P3), ("leon_mk3", Tier.P3),
        ("ibiza_6f", Tier.P3), ("arona", Tier.P3), ("rapid", Tier.P3), ("scala", Tier.P3),
        ("fabia_3", Tier.P3), ("elantra_ad_16_crdi_dct", Tier.P3), ("cerato_yd_16_crdi_dct", Tier.P3),
        ("ceed_jd_16_crdi_dct", Tier.P3), ("i30_16_crdi_dct", Tier.P3), ("peugeot_308_t9_bluehdi", Tier.P3),
        ("astra_j_at", Tier.P3), ("astra_k_at", Tier.P3), ("mokka_x_at", Tier.P3), ("focus_4_at", Tier.P3),
        ("qashqai_j11", Tier.P3), ("ix35_16_gdi", Tier.P3), ("tucson_tl_16_gdi", Tier.P3),
    ],
)
def test_p2_p3_tiers_from_the_plan(cat: ModelsFile, family_key: str, tier: Tier) -> None:
    assert fam(cat, family_key).tier is tier


@pytest.mark.parametrize(
    "brand",
    ["BMW", "Mercedes-Benz", "Audi", "Volvo", "Land Rover", "Jaguar", "Porsche", "Jeep", "Alfa Romeo",
     "DS", "MINI", "Cupra", "Chevrolet", "Mitsubishi", "Subaru", "Infiniti", "Lancia", "Saab", "Lada",
     "Proton", "Tata", "SsangYong", "KGM", "Chrysler", "Buick", "Dodge", "Cadillac", "Lincoln", "GMC",
     "MG", "Chery", "Omoda", "Jaecoo", "BYD", "Geely", "Togg"],
)
def test_excluded_brands(cat: ModelsFile, brand: str) -> None:
    assert fold(brand) in {fold(b) for b in cat.x.brands}


# --------------------------------------------------------------------------- review fixes (29.11.2026)
# docs/knowledge/models_yaml_proposals.md section A (evidence fixes) and C (knowledge), rules-spec
# review M5 (data part) and the light-commercial / caution-group notes.
REPO_ROOT = CONFIG_DIR.parent
TSB_SNAPSHOT = REPO_ROOT / "samples" / "market" / "tsb" / "tsb_202611.jsonl"
KB_FILE = REPO_ROOT / "docs" / "knowledge" / "models_kb.json"
# samples/market/tsb/manifest.json brand codes (families without tsb_brand_codes: K lookup by make)
_MAKE_TSB_CODES = {"toyota": [144], "renault": [122, 123], "fiat": [100], "honda": [61], "hyundai": [177],
                   "kia": [800], "volkswagen": [153], "skoda": [133], "seat": [19], "suzuki": [130],
                   "nissan": [107], "dacia": [445], "ford": [53], "opel": [111], "peugeot": [114],
                   "citroen": [34]}


@pytest.fixture(scope="module")
def tsb_rows() -> list[tuple[int, str, set[int]]]:
    if not TSB_SNAPSHOT.is_file():
        pytest.skip("TSB snapshot samples/market/tsb/tsb_202611.jsonl missing")
    rows: list[tuple[int, str, set[int]]] = []
    for line in TSB_SNAPSHOT.read_text(encoding="utf-8").splitlines():
        if line.strip():
            item = json.loads(line)
            years = {int(y) for y, v in (item.get("values") or {}).items() if v}
            rows.append((int(item["brand_code"]), str(item["type_name"]), years))
    return rows


def _pattern_hit(patterns: list[str], type_name: str) -> bool:
    """As the app matches (valuation.tsb_match): token text plus the raw type name for regexes."""
    from kelepir.valuation._text import pattern_matches, vehicle_tokens

    tokens = vehicle_tokens(type_name)
    return any(pattern_matches(p, tokens, text=type_name) for p in patterns)


def test_tsb_patterns_match_the_tsb_snapshot(cat: ModelsFile, tsb_rows: list[tuple[int, str, set[int]]]) -> None:
    """Every pattern hits TSB 202611 rows. Families with tsb_brand_codes feed the spec 5.6
    availability check, so their variants must cover every model year of the 2012-2026 window
    (a gap would raise a false 'tsb_unavailable' data error)."""
    for f in cat.families:
        codes = set(f.tsb_brand_codes or _MAKE_TSB_CODES.get(fold(f.make), []))
        rows = [(name, years) for brand, name, years in tsb_rows if brand in codes]
        for v in f.variants:
            where = f"{f.key}.{v.key}"
            for pattern in v.tsb_type_patterns:
                assert any(_pattern_hit([pattern], name) for name, _ in rows), f"{where}: no TSB row for {pattern!r}"
            if f.tsb_brand_codes and v.tsb_type_patterns:
                covered = set().union(*(years for name, years in rows if _pattern_hit(v.tsb_type_patterns, name)))
                span = v.years if not v.years.is_open else f.years
                wanted = {y for y in range(span.min or 2012, (span.max or 2026) + 1) if 2012 <= y <= 2026}
                assert wanted <= covered, f"{where}: TSB years missing {sorted(wanted - covered)}"


@pytest.mark.parametrize(
    ("type_name", "family_key", "variant_key", "expected"),
    [
        ("PRIUS 1.8 VVT-i HIBRID CVT ELEGANT", "prius_xw30_hybrid", "hybrid_18", True),
        ("PRIUS 1.8 HYBRID SYNERGY DRIVE PREMIUM", "prius_xw30_hybrid", "hybrid_18", True),
        ("PRIUS C HYBRID 1.5", "prius_xw30_hybrid", "hybrid_18", False),  # Prius C is another car
        ("PRIUS HYBRID 1.8 PREMIUM", "prius_xw30_hybrid", "hybrid_18", False),
        ("PRIUS HYBRID 1.8 PREMIUM", "prius_xw50_hybrid", "hybrid_18", True),
        ("PRIUS C HYBRID 1.5", "prius_xw50_hybrid", "hybrid_18", False),
        ("PRIUS C HYBRID 1.5", "prius_c_hybrid", "hybrid_15", True),
        ("CLIO HB ICON 1.3 TCE EDC 130", "clio5_13tce", "tce13_edc", True),
        ("CLIO TOUCH 1.0 TCE X-TRONIC 90", "clio5_10tce_xtronic", "tce10_xtronic", True),
        ("COROLLA 1.8 HYBRID DREAM E-CVT", "corolla_e210_sedan_hybrid", "hybrid_18", True),
        ("COROLLA HB 1.8 HYBRID DREAM E-CVT", "corolla_e210_sedan_hybrid", "hybrid_18", False),
        ("COROLLA HYBRID 1.8 DREAM E-CVT FL", "corolla_e210_sedan_hybrid", "hybrid_18", False),
        ("COROLLA TOURING SPORTS 1.8 HYBRID", "corolla_e210_hb_ts_hybrid", "hybrid_18", True),
        ("COROLLA 1.6 PREMIUM 50. YIL MULDIDRIVE S", "corolla_e170", "vvt_16", True),
        ("SANDERO STEPWAY PRESTIGE 1.0 TURBO XTRONIC 90", "sandero3_10tce_cvt", "tce10_cvt", True),
        ("SANDERO STEPWAY EXPRESSION TCE 90 CVT", "sandero3_10tce_cvt", "tce10_cvt", True),
        ("SANDERO STEPWAY TURBO 90 EASY-R E6D TEMP", "sandero3_10tce_cvt", "tce10_cvt", False),
        ("TALIANT JOY 1.0 TURBO X-TRONIC 90", "taliant_10tce_xtronic", "tce10_xtronic", True),
        ("MEGANE HB TOUCH PLUS 1.5 DCI 110 EDC", "megane4_15dci_110", "dci110_hb", False),  # Megane 3
        ("MEGANE HB TOUCH 1.5 DCI EDC 110", "megane4_15dci_110", "dci110_hb", True),
        ("SPORTAGE GT-LINE PRESTIGE 1.6 (177) DCT", "sportage_ql_16_gdi", "gdi_16", False),
        ("SPORTAGE GT-LINE PRESTIGE 1.6 (177) DCT", "sportage_ql_16_gdi", "tgdi_16_dct", True),
        ("SPORTAGE CONCEPT PLUS 1.6 (132) OV", "sportage_ql_16_gdi", "gdi_16", True),
        ("CIVIC SEDAN 1.6 125 ELEGANCE ECO OV (Y)", "civic_fb7_16", "ivtec_16", False),  # Eco = factory LPG
        ("CIVIC SEDAN 1.6 (125) ELEGANCE OV (Y)", "civic_fb7_16", "ivtec_16", True),
        ("CIVIC SEDAN 1.6 DIZEL (120) ELEGANCE OV", "civic_fb7_16", "ivtec_16", False),
        ("CIVIC SEDAN ECO ELEGANCE 1.6 (125) OV", "civic_fc5_16", "ivtec_16", False),
        ("CIVIC SEDAN ELEGANCE 1.6 (125) OV", "civic_fc5_16", "ivtec_16", True),
        ("VITARA 1.6 GLX DIZEL 4x4 AT", "vitara_ly", "vvt_16", False),  # TCSS dry dual clutch
        ("VITARA 1.6 GLX 4x4 AT", "vitara_ly", "vvt_16", True),
        ("VITARA MILD HYBRID 1.4 129 GL ELEGANCE 4x2 AT", "vitara_ly", "boosterjet_14", False),
        ("MC QASHQAI 1.6 DCI XTRO.PLATINUM PREMIUMPACK", "qashqai_j11", "dci_16", True),
        ("MC QASHQAI 1.2DIG-T XTR.PLATINUM PREMIUM PACK", "qashqai_j11", "digt_12", True),
        ("EGEA HB URBAN PLUS 1.6 M.JET 120 DCT", "egea_16_mjet_130_dct", "mjet_130_dct", False),
        ("EGEA SEDAN EASY 1.6 M.JET 130 DCT GSR", "egea_16_mjet_130_dct", "mjet_130_dct", True),
        ("EGEA CROSS STREET 1.6 M.JET130DCTGSR TRAC+", "egea_cross", "mjet_130_dct", True),
        ("GOLF 1.5 eTSI 150 DSG STYLE", "golf_7", "tsi_15", False),  # Golf 8
        ("OCTAVIA ELITE 1.5 TSI ACT e-TEC 150 DSG", "octavia_a7", "tsi_15", False),  # Octavia A8
        ("LEON 1.0 eTSI 110 DSG STYLE PLUS", "leon_mk3", "tsi_10", False),  # Leon Mk4
        # round 2c (K10 tightening): E170 vs E210 by trim, facelift / GR Sport rows left out
        ("COROLLA 1.6 ADVANCE MULTIDRIVE S", "corolla_e210_sedan_16", "vvt_16", False),  # E170
        ("COROLLA 1.6 DREAM MULTIDRIVE S", "corolla_e210_sedan_16", "vvt_16", True),
        ("COROLLA 1.6 FLAME X-PACK MULTIDRIVE S", "corolla_e210_sedan_16", "vvt_16", True),
        ("COROLLA 1.6 DREAM MULTIDRIVE S", "corolla_e170", "vvt_16", False),  # E210
        ("COROLLA 1.6 TOUCH MULTIDRIVE S", "corolla_e170", "vvt_16", True),
        ("COROLLA 1.5 VISION MULTIDRIVE S", "corolla_e210_sedan_15", "df_15", True),
        ("COROLLA 1.5 VISION MULTIDRIVE S FL", "corolla_e210_sedan_15", "df_15", False),  # facelift
        ("COROLLA 1.5 DREAM X-PACK MULTIDRIVE S FL", "corolla_e210_sedan_15", "df_15", False),
        ("COROLLA HB 1.8 HYBRID FLAME E-CVT", "corolla_e210_hb_ts_hybrid", "hybrid_18", True),
        ("COROLLA HB 1.8 HYBRID FLAME E-CVT FL", "corolla_e210_hb_ts_hybrid", "hybrid_18", False),
        ("COROLLA HB 1.8 HYBRID PASSIONX-PACK E-CVT FL", "corolla_e210_hb_ts_hybrid", "hybrid_18", False),
        ("COROLLA HB 1.8 HYBRID GR SPORT E-CVT", "corolla_e210_hb_ts_hybrid", "hybrid_18", False),
        ("YARIS 1.5 HYBRID SPIRIT X-TREND", "yaris_xp130", "hybrid_15", True),
        ("YARIS 1.5 HYBRID FLAME E-CVT", "yaris_xp130", "hybrid_15", False),  # XP210
        ("C-HR 1.8 HYBRID PASSION E-CVT", "chr_ax10_hybrid", "hybrid_18", True),
        ("C-HR 1.8 (140) HYBRID PASSION E-CVT", "chr_ax10_hybrid", "hybrid_18", False),  # 2nd generation
        ("C-HR 1.8 (140) HYBRID PASSION E-CVT", "chr_ax20_hybrid", "hybrid_18_140", True),
        ("MEGANE HB GT-LINE 1.5 DCI 110 EDC E5", "megane4_15dci_110", "dci110_hb", False),  # Megane 3
        # Otokoç writes the Cross as 'Egea' + '... CROSS ...': the sedan family's TSB lookup keeps Cross types
        ("EGEA CROSS LOUNGE 1.6 M.JET 130 DCT", "egea_16_mjet_130_dct", "mjet_130_dct", True),
        ("EGEA CROSS LOUNGE 1.5 T4 HIBRIT 130 AT", "egea_15_t4_hybrid", "t4_hybrid", True),
        ("EGEA SEDAN EASY 1.3 M.JET 95 E6D", "egea_manual_engines", "mjet_13", True),
        ("EGEA CROSS STREET 1.4 FIRE 95 GSR TRACTION+", "egea_manual_engines", "fire_14", True),
        ("VITARA 1.6 GLX DIZEL 4x4 AT", "vitara_ly", "ddis_16", True),  # P-B12 (D13)
        ("VITARA 1.6 GLX 4x4 AT", "vitara_ly", "ddis_16", False),
    ],
)
def test_tsb_pattern_examples(cat: ModelsFile, type_name: str, family_key: str, variant_key: str, expected: bool) -> None:
    variant = fam(cat, family_key).variant(variant_key)
    assert variant is not None and variant.tsb_type_patterns
    assert _pattern_hit(variant.tsb_type_patterns, type_name) is expected


@pytest.mark.parametrize(
    ("lst", "family_key", "tier", "gearbox"),
    [
        # P-A07: Sandero 3 X-Tronic exists from MY2020 (TSB 445-1133, 445-1140); U23: test_u23_one_litre_matches
        # P-A15..P-A17: Golf 7.5 / Octavia A7 / Leon Mk3 to MY2019-2020 incl. 1.0 and 1.5 TSI
        (L("Volkswagen", "Golf", "1.5 TSI ACT Comfortline DSG", 2019, "Benzin"), "golf_7", Tier.P2, GearboxClass.DCT_DRY),
        # Golf 7.5 1.0 TSI DSG (MY2018): U23 -> test_u23_one_litre_matches
        (L("Skoda", "Octavia", "1.5 TSI ACT Sport DSG", 2018, "Benzin"), "octavia_a7", Tier.P2, GearboxClass.DCT_DRY),
        (L("Seat", "Leon", "1.5 EcoTSI ACT FR DSG", 2019, "Benzin"), "leon_mk3", Tier.P3, GearboxClass.DCT_DRY),
        # P-A13 / P-A14: Vitara 1.4 to MY2020, Qashqai J11 from MY2014
        (L("Suzuki", "Vitara", "1.4 Boosterjet GL+", 2019, "Benzin"), "vitara_ly", Tier.P2, GearboxClass.TORQUE_CONVERTER),
        (L("Nissan", "Qashqai", "1.6 dCi Tekna X-Tronic", 2014, "Dizel"), "qashqai_j11", Tier.P3, GearboxClass.CVT),
        # P-A01 / P-A02 / P-A10 year ranges
        (L("Toyota", "Auris", "1.8 Hybrid Advance", 2018, "Hibrit"), "auris_e180_hybrid", Tier.P1, GearboxClass.E_CVT),
        (L("Toyota", "Prius", "1.8 Hybrid", 2011, "Hibrit"), "prius_xw30_hybrid", Tier.P1, GearboxClass.E_CVT),
        (L("Kia", "Cerato", "1.6 MPI Comfort", 2016, "Benzin"), "cerato_yd_16_mpi", Tier.P2, GearboxClass.TORQUE_CONVERTER),
        # P-A12: '1.6 (177) DCT' is the T-GDI + dry 7DCT, never the 1.6 GDI torque-converter variant;
        # P4 (= unlisted automatic) until the user decides on the P3 proposal P-B07
        (L("Kia", "Sportage", "1.6 T-GDI GT-Line DCT", 2017, "Benzin"), "sportage_ql_16_gdi", Tier.P4, GearboxClass.DCT_DRY),
        (L("Kia", "Sportage", "1.6 GT-Line Prestige DCT", 2017, "Benzin"), "sportage_ql_16_gdi", Tier.P4, GearboxClass.DCT_DRY),
        (L("Kia", "Sportage", "1.6 GDI Concept Plus", 2017, "Benzin"), "sportage_ql_16_gdi", Tier.P2, GearboxClass.TORQUE_CONVERTER),
        # Prius C (1.5) is not the user's P1 Prius 1.8: own P4 family
        (L("Toyota", "Prius", "C 1.5 Hybrid", 2014, "Hibrit"), "prius_c_hybrid", Tier.P4, GearboxClass.E_CVT),
        (L("Toyota", "Prius C", "1.5 Hybrid", 2014, "Hibrit"), "prius_c_hybrid", Tier.P4, GearboxClass.E_CVT),
    ],
)
def test_review_listed_variants(cat: ModelsFile, lst: L, family_key: str, tier: Tier, gearbox: GearboxClass) -> None:
    lst.gearbox_field = lst.gearbox_field or "Otomatik"
    m = match(cat, lst)
    assert (m.family_key, m.tier, m.gearbox) == (family_key, tier, gearbox)
    assert not m.x_ids and not m.data_errors


def test_review_extension_years(cat: ModelsFile) -> None:
    """Evidence-based extension years (D1: unchanged unless evidence says otherwise)."""
    assert fam(cat, "corolla_e210_sedan_hybrid").extension_years == [2022]
    assert fam(cat, "auris_e180_hybrid").extension_years == []  # 2016 left the range (P-A01)
    assert fam(cat, "golf_7").extension_years == [2017, 2019, 2020]
    assert fam(cat, "octavia_a7").extension_years == [2018, 2019]
    assert fam(cat, "leon_mk3").extension_years == [2019, 2020]
    assert fam(cat, "vitara_ly").extension_years == [2019, 2020]


@pytest.mark.parametrize(
    ("lst", "x_id"),
    [
        # P-A09: 2016 'Touch Plus' is a Megane 3 (dry EDC6), TSB 122-1146 has no 'E5'
        (L("Renault", "Megane", "HB Touch Plus 1.5 dCi 110 EDC", 2016, "Dizel", gearbox_field="Otomatik"), "megane3_2016_touch_plus"),
        # P-A07: MY2020 Sandero 2 engines are Easy-R; up to MY2019 every automatic Sandero
        (L("Dacia", "Sandero", "Stepway 0.9 TCe", 2020, "Benzin", gearbox_field="Otomatik"), "dacia_sandero2_engines_2020"),
        (L("Dacia", "Sandero", "Stepway 1.0 TCe", 2019, "Benzin", gearbox_field="Otomatik"), "dacia_sandero_auto_before_2020"),
        # P-A18 / P-A19
        (L("Toyota", "Corolla", "1.6 Elegant", 2012, "Benzin", gearbox_field="Otomatik"), "toyota_e150_mmt_2010_2014"),
        (L("Toyota", "Corolla", "1.4 Touch", 2016, "Dizel", gearbox_field="Otomatik"), "toyota_diesel_auto_by_fuel"),
        # light commercials under their usual multi-word model names
        (L("Fiat", "Doblo Combi", "1.6 Multijet Premio", 2020, "Dizel", gearbox_field="Otomatik"), "lcv_fiat"),
        (L("Fiat", "Fiorino Combi", "1.3 Multijet", 2020, "Dizel"), "lcv_fiat"),
        (L("Peugeot", "Partner Tepee", "1.6 BlueHDi Active", 2017, "Dizel", gearbox_field="Otomatik"), "lcv_psa_toyota"),
        (L("Opel", "Combo Life", "1.5 D Excellence AT8", 2021, "Dizel"), "lcv_psa_toyota"),
        (L("Citroen", "Berlingo Multispace", "1.6 BlueHDi Feel", 2018, "Dizel", gearbox_field="Otomatik"), "lcv_psa_toyota"),
        (L("Volkswagen", "Caddy Maxi", "2.0 TDI DSG", 2018, "Dizel"), "lcv_vw"),
        (L("Ford", "Transit Connect", "1.5 TDCi", 2019, "Dizel", gearbox_field="Otomatik"), "lcv_ford"),
        (L("Renault", "Kangoo Multix", "1.5 dCi Touch", 2019, "Dizel", gearbox_field="Otomatik"), "lcv_renault_dacia"),
        (L("Hyundai", "H-1 Starex", "2.5 CRDi", 2016, "Dizel", gearbox_field="Otomatik"), "lcv_other"),
        (L("Fiat", "500e", "Icon", 2022, "Elektrik", gearbox_field="Otomatik"), "ev_fuel"),
    ],
)
def test_review_x_hits(cat: ModelsFile, lst: L, x_id: str) -> None:
    m = match(cat, lst)
    assert m.tier is Tier.X and x_id in m.x_ids, m.x_ids


@pytest.mark.parametrize(
    "lst",
    [
        L("Honda", "Jazz", "1.5 i-VTEC Elegance CVT", 2018, "Benzin", gearbox_field="Otomatik"),  # caution group (P4)
        L("Toyota", "Corolla", "1.6 Advance Multidrive S", 2016, gearbox_field="Otomatik"),  # no fuel field
        L("Toyota", "Prius", "C 1.5 Hybrid", 2014, "Hibrit", gearbox_field="Otomatik"),
        L("Renault", "Megane", "1.5 dCi Touch EDC", 2017, "Dizel", "Sedan", "Otomatik"),
    ],
)
def test_review_not_x(cat: ModelsFile, lst: L) -> None:
    m = match(cat, lst)
    assert m.tier is not Tier.X and not m.x_ids, m.x_ids


@pytest.mark.parametrize(
    ("lst", "error_id"),
    [
        (L("Toyota", "Auris", "1.8 Hybrid Advance", 2016, "Hibrit", gearbox_field="Otomatik"), "toyota_auris_hybrid_before_2017"),
        (L("Toyota", "Corolla", "HB 1.8 Hybrid Flame", 2019, "Hibrit", "Hatchback", "Otomatik"), "toyota_corolla_hb_before_2020"),
        (L("Toyota", "Corolla", "Touring Sports 1.8 Hybrid Flame", 2021, "Hibrit", gearbox_field="Otomatik"), "toyota_corolla_ts_after_2019"),
        (L("Kia", "Cerato", "1.6 MPI Prestige", 2014, "Benzin", gearbox_field="Otomatik"), "kia_cerato_auto_2013_2015"),
        (L("Renault", "Clio", "1.3 TCe Icon EDC", 2021, "Benzin", gearbox_field="Otomatik"), "clio5_13tce_not_2020"),
    ],
)
def test_review_data_errors(cat: ModelsFile, lst: L, error_id: str) -> None:
    assert error_id in match(cat, lst).data_errors


@pytest.mark.parametrize(
    "lst",
    [
        L("Toyota", "Auris", "1.8 Hybrid Advance", 2017, "Hibrit", gearbox_field="Otomatik"),
        L("Toyota", "Corolla", "HB 1.8 Hybrid Flame", 2020, "Hibrit", "Hatchback", "Otomatik"),
        L("Toyota", "Corolla", "Touring Sports 1.8 Hybrid", 2019, "Hibrit", gearbox_field="Otomatik"),
        L("Kia", "Cerato", "1.6 MPI Prestige", 2014, "Benzin", gearbox_field="Manuel"),  # 'automatic: true' only
        L("Renault", "Clio", "1.3 TCe Icon EDC", 2019, "Benzin", gearbox_field="Otomatik"),
    ],
)
def test_review_no_data_error(cat: ModelsFile, lst: L) -> None:
    assert not match(cat, lst).data_errors


def test_x_entries_with_a_fuel_rule_skip_classified_real_automatics(cat: ModelsFile) -> None:
    """rules-spec review M5 (data part): an X entry that needs the fuel must not fire for a listing
    whose gearbox was classified as a real automatic, or every listing without a fuel field would get
    a 'yakıt nedir?' F2 question. EVs never get a classified gearbox (normalize.gearbox)."""
    allowed = {GearboxClass.AMT, GearboxClass.UNKNOWN}
    for e in (*cat.x.engines, *cat.x.gearboxes, *cat.x.models):
        if e.fuel:
            assert e.gearbox_classes and set(e.gearbox_classes) <= allowed, e.id
    ev = next(e for e in cat.x.models if e.id == "ev_fuel")
    assert ev.gearbox_classes == [GearboxClass.UNKNOWN] and "elektrik" in ev.fuel


def test_every_variant_has_a_known_non_electric_fuel(cat: ModelsFile) -> None:
    """Rules may resolve an unknown listing fuel from the matched variant (rules-spec M5 fix C)."""
    for f in cat.families:
        for v in f.variants:
            fuels = {fold(x) for x in v.fuel}
            assert fuels and not fuels & {"elektrik", "elektrikli"}, f"{f.key}.{v.key}"


def _listing(**fields: object):  # noqa: ANN202 - test factory
    from kelepir.core.enums import ListingSource, Visibility
    from kelepir.core.models import Listing

    return Listing(source=ListingSource.USER, source_listing_id="t1", visibility=Visibility.USER_SUBMITTED, **fields)


def test_ev_fuel_question_only_while_the_gearbox_is_unknown(cat: ModelsFile) -> None:
    from kelepir.rules.filters import find_x_reasons

    # no fuel field and no engine token that would settle the fuel: only the gearbox class tells
    clio = _listing(make="Renault", model="Megane", title="Renault Megane Touch EDC 2021", model_year=2021,
                    gearbox_class=GearboxClass.DCT_WET)  # U23: a Clio X-Tronic is a 1.0 (X) now
    reasons, flags, _questions = find_x_reasons(clio, cat)
    assert not reasons and not [f.code for f in flags if f.code.startswith("x_olasi_ev")]
    unknown = _listing(make="Renault", model="Clio", title="Renault Clio 2023", model_year=2023)
    _reasons, flags, _questions = find_x_reasons(unknown, cat)
    assert "x_olasi_ev_fuel" in {f.code for f in flags}  # nothing settles fuel or gearbox: still asked
    zoe = _listing(make="Renault", model="Zoe", package_text="R110 Z.E. 50", fuel="Elektrik", model_year=2021)
    reasons, _flags, _questions = find_x_reasons(zoe, cat)
    assert "x_ev_fuel" in {r.code for r in reasons}


@pytest.mark.parametrize(
    ("fields", "family_key", "tier"),
    [
        ({"make": "Renault", "model": "Clio", "package_text": "1.3 TCe Icon EDC", "model_year": 2019, "fuel": "Benzin",
          "gearbox_class": GearboxClass.DCT_WET}, "clio5_13tce", Tier.P1),
        ({"make": "Toyota", "model": "Prius", "title": "Toyota Prius C 1.5 Hybrid", "package_text": "C 1.5 Hybrid",
          "model_year": 2014, "fuel": "Hibrit", "gearbox_class": GearboxClass.E_CVT}, "prius_c_hybrid", Tier.P4),
        ({"make": "Kia", "model": "Sportage", "package_text": "1.6 T-GDI GT-Line DCT", "model_year": 2017,
          "fuel": "Benzin", "gearbox_class": GearboxClass.DCT_DRY}, "sportage_ql_16_gdi", Tier.P4),
    ],
)
def test_real_matcher_review_cases(cat: ModelsFile, fields: dict[str, object], family_key: str, tier: Tier) -> None:
    from kelepir.normalize.generation import match_model

    m = match_model(_listing(**fields), cat, current_year=2026)
    assert (m.family_key, m.tier) == (family_key, tier) and not m.x_reasons


def test_knowledge_entries(cat: ModelsFile) -> None:
    """Section C: every P1/P2 family has seller questions and near-term costs (TL ranges)."""
    knowledge = cat.extensions.get("knowledge", {})
    kb_variants = set(json.loads(KB_FILE.read_text(encoding="utf-8"))["variants"]) if KB_FILE.is_file() else None
    for key, entry in knowledge.items():
        assert cat.family(key) is not None, f"knowledge for unknown family {key}"
        assert entry["seller_questions"] and all(isinstance(q, str) and q.strip() for q in entry["seller_questions"]), key
        for cost in entry.get("near_term_costs", []):
            low, high = cost["cost_tl"]
            assert isinstance(low, int) and isinstance(high, int) and 0 < low <= high <= 500_000, (key, cost)
            assert str(cost["item"]).strip() and str(cost["when"]).strip(), (key, cost)
        if kb_variants is not None:
            assert entry["kb_keys"] and set(entry["kb_keys"]) <= kb_variants, key
    for f in cat.families:
        if f.tier in (Tier.P1, Tier.P2):
            assert f.key in knowledge and knowledge[f.key].get("near_term_costs"), f"{f.key}: knowledge missing"


# --------------------------------------------------------------------------- round 2c (2026-11-30)
# K10 pattern tightening (E170 vs E210, facelift rows, Yaris/C-HR generations, Megane 3 vs 4 HB), U3,
# family/year fixes from the calibration and the new-source reports, P-B12 under D13, and the
# manual-only Egea engines that the 2026-11-29 corporate snapshot turned into automatic hybrids.


def _variant_years(cat: ModelsFile, tsb_rows: list[tuple[int, str, set[int]]], family_key: str,
                   variant_key: str) -> set[int]:
    """Model years of the TSB rows the variant's patterns match (= valuation.variant_availability)."""
    f = fam(cat, family_key)
    v = f.variant(variant_key)
    assert v is not None, (family_key, variant_key)
    codes = set(f.tsb_brand_codes or _MAKE_TSB_CODES.get(fold(f.make), []))
    hits = [years for brand, name, years in tsb_rows if brand in codes and _pattern_hit(v.tsb_type_patterns, name)]
    return set().union(*hits) if hits else set()


def test_regex_patterns_agree_on_the_folded_name_and_the_token_text(cat: ModelsFile,
                                                                   tsb_rows: list[tuple[int, str, set[int]]]) -> None:
    """The app searches a regex pattern in the folded TSB name and in the canonical token text; the
    golden runner passes only the token text. Both must give the same answer for every row."""
    from kelepir.valuation._text import fold as tsb_fold
    from kelepir.valuation._text import vehicle_tokens

    checked = 0
    for f in cat.families:
        codes = set(f.tsb_brand_codes or _MAKE_TSB_CODES.get(fold(f.make), []))
        for v in f.variants:
            for pattern in (p for p in v.tsb_type_patterns if _REGEX_CHARS.search(p)):
                rx = re.compile(pattern, re.IGNORECASE)
                for brand, name, _years in tsb_rows:
                    if brand in codes:
                        on_name = rx.search(" ".join(tsb_fold(name).split())) is not None
                        on_tokens = rx.search(" ".join(vehicle_tokens(name))) is not None
                        assert on_name == on_tokens, (f.key, v.key, pattern, name)
                        checked += 1
    assert checked > 0  # the facelift exclusions are regular expressions


@pytest.mark.parametrize(
    ("family_key", "variant_key", "years"),
    [
        ("corolla_e210_sedan_16", "vvt_16", {2019, 2020}),  # no E170 MDS rows (2013-2018): spec 5.6 trap
        ("corolla_e170", "vvt_16", set(range(2013, 2019))),  # no E210 MDS rows (2019-2020)
        ("corolla_e210_sedan_15", "df_15", {2021, 2022}),  # no facelift 'MULTIDRIVE S FL' (2023+)
        ("corolla_e210_hb_ts_hybrid", "hybrid_18", {2019, 2020, 2021, 2022}),  # no FL / GR Sport rows
        ("corolla_e210_sedan_hybrid", "hybrid_18", {2019, 2020, 2021, 2022, 2024}),  # 2024 'VISION PLUS'
        ("prius_xw30_hybrid", "hybrid_18", {2012, 2013, 2014, 2015}),  # the two Prius generations are disjoint
        ("prius_xw50_hybrid", "hybrid_18", {2016, 2017, 2018}),
        ("yaris_xp130", "hybrid_15", set(range(2012, 2021))),  # no XP210 'DREAM/FLAME/PASSION E-CVT'
        ("chr_ax10_hybrid", "hybrid_18", set(range(2016, 2025))),  # never the 140 hp AX20 rows
        ("chr_ax20_hybrid", "hybrid_18_140", {2023, 2024, 2025, 2026}),
        ("clio5_10tce_xtronic", "tce10_xtronic", set(range(2020, 2027))),  # MY2025-2026 Evolution
        ("clio6", "tce12_edc_mhev", {2025, 2026}),
        ("megane4_15bluedci", "bluedci_115", set(range(2019, 2027))),
        ("egea_16_mjet_130_dct", "mjet_130_dct", set(range(2022, 2027))),
        ("egea_15_t4_hybrid", "t4_hybrid", {2022, 2023, 2024}),
    ],
)
def test_tsb_availability_years_after_tightening(cat: ModelsFile, tsb_rows: list[tuple[int, str, set[int]]],
                                                 family_key: str, variant_key: str, years: set[int]) -> None:
    assert _variant_years(cat, tsb_rows, family_key, variant_key) == years


def test_prius_generations_never_share_a_tsb_row(cat: ModelsFile, tsb_rows: list[tuple[int, str, set[int]]]) -> None:
    xw30 = fam(cat, "prius_xw30_hybrid").variant("hybrid_18")
    xw50 = fam(cat, "prius_xw50_hybrid").variant("hybrid_18")
    assert xw30 is not None and xw50 is not None
    for brand, name, _years in tsb_rows:
        if brand == 144:
            assert not (_pattern_hit(xw30.tsb_type_patterns, name) and _pattern_hit(xw50.tsb_type_patterns, name)), name


@pytest.mark.parametrize(("family_key", "variant_key"),
                         [("megane4_15dci_110", "dci110_hb"), ("megane4_12tce", "tce12_hb"), ("megane4_13tce", "tce13_hb")])
def test_megane4_hb_patterns_skip_megane3_rows_in_megane4_years(cat: ModelsFile,
                                                                tsb_rows: list[tuple[int, str, set[int]]],
                                                                family_key: str, variant_key: str) -> None:
    """Megane 3 HB (RENAULT (OYAK) 122) and Megane 4 HB (RENAULT 123, imported) share names up to 2015;
    from MY2016 on (the Megane 4 years) a matched row must be a Megane 4 row: the 2016 Megane 3
    'TOUCH PLUS' / '... E5' names never match (golden 088 trap)."""
    variant = fam(cat, family_key).variant(variant_key)
    assert variant is not None
    for brand, name, years in tsb_rows:
        if brand in (122, 123) and _pattern_hit(variant.tsb_type_patterns, name) and years & set(range(2016, 2027)):
            assert brand == 123, name


def test_u23_taliant_sandero_and_clio_xtronic_are_x(cat: ModelsFile) -> None:
    """U23 (2026-11-30) supersedes U3 (Taliant / Sandero Öncelik 2) and the Clio X-Tronic P1: 1.0 engines are X."""
    for key in U23_FAMILIES:
        f = fam(cat, key)
        assert f.tier is Tier.X
        assert all(v.tier is None for v in f.variants)
        assert {o.gearbox for v in f.variants for o in v.gearbox_options} == {GearboxClass.MANUAL, GearboxClass.CVT}


@pytest.mark.parametrize(
    ("lst", "family_key", "gearbox", "x_id"),
    [
        (L("Dacia", "Sandero", "Stepway 1.0 TCe CVT", 2022, "Benzin", gearbox_field="Otomatik"), "sandero3_10tce_cvt",
         GearboxClass.CVT, "engine_10_litre"),
        (L("Dacia", "Sandero", "Stepway 1.0 TCe X-Tronic Prestige", 2020, "Benzin", gearbox_field="Otomatik"),
         "sandero3_10tce_cvt", GearboxClass.CVT, "dacia_sandero_10"),
        (L("Renault", "Taliant", "1.0 TCe Touch X-Tronic", 2023, "Benzin", gearbox_field="Otomatik"),
         "taliant_10tce_xtronic", GearboxClass.CVT, "renault_taliant_10"),
        (L("Volkswagen", "Golf", "1.0 TSI Midline Plus DSG", 2018, "Benzin", gearbox_field="Otomatik"), "golf_7",
         GearboxClass.DCT_DRY, "engine_10_litre"),
        (L("Nissan", "Juke", "1.0 DIG-T 115 Tekna DCT", 2020, "Benzin", gearbox_field="Otomatik"), None,
         GearboxClass.UNKNOWN, "engine_10_litre"),  # unlisted: no gearbox table
    ],
)
def test_u23_one_litre_matches(cat: ModelsFile, lst: L, family_key: str | None, gearbox: GearboxClass,
                               x_id: str) -> None:
    m = match(cat, lst)
    assert m.tier is Tier.X and x_id in m.x_ids, m.x_ids
    assert m.gearbox is gearbox
    if family_key is not None:
        assert m.family_key == family_key


@pytest.mark.parametrize("version", ["1.0L MPI Cool", "1,0L MPI Cool", "1.0 L MPI Cool", "1.0Lt Comfort", "1,0 MPI"])
def test_u23_one_litre_written_with_a_litre_suffix_is_x(cat: ModelsFile, version: str) -> None:
    """Round 5: 'Kia Picanto 1.0L MPI' slipped through U23 ('1.0l' was one token, not '1.0')."""
    m = match(cat, L("Kia", "Picanto", version, 2019, "Benzin", gearbox_field="Otomatik"))
    assert m.tier is Tier.X and "engine_10_litre" in m.x_ids, (version, m.x_ids)


@pytest.mark.parametrize(
    "lst",
    [
        L("Toyota", "Corolla", "1.5 Dream Multidrive S", 2022, "Benzin", "Sedan"),
        L("Toyota", "Corolla", "1,5 Vision", 2021, "Benzin", "Sedan"),
        L("Toyota", "Corolla", "1.5 Dynamic Force Flame X-Pack", 2023, "Benzin", "Sedan"),
    ],
)
def test_u28_corolla_15_dynamic_force_is_never_shown(cat: ModelsFile, lst: L) -> None:
    """U28 (2026-11-30 evening): 'Corolla 1.5 Dynamic Force (M15A, 2020+) asla alınmaz' -> X (F1)."""
    lst.gearbox_field = lst.gearbox_field or "Otomatik"
    m = match(cat, lst)
    assert m.tier is Tier.X and m.x_ids, (m.family_key, m.x_ids)
    # the other Corolla engines are untouched
    hybrid = match(cat, L("Toyota", "Corolla", "1.8 Hybrid Dream", 2021, "Hibrit", "Sedan", gearbox_field="Otomatik"))
    assert hybrid.tier is Tier.P1 and not hybrid.x_ids
    sixteen = match(cat, L("Toyota", "Corolla", "1.6 Vision Multidrive S", 2019, "Benzin", "Sedan",
                           gearbox_field="Otomatik"))
    assert sixteen.tier is Tier.P1 and not sixteen.x_ids


@pytest.mark.parametrize(
    "row",
    [
        ("Renault", "Clio", "1.0 TCE Evolution X-Tronic", 2026, "Benzin", "Otomatik"),
        ("Renault", "Clio", "EVOLUTION 1.0 TCE X-TRONIC 90 BG", 2025, "Benzin", "Otomatik"),
        ("Renault", "Taliant", "1.0 TCe Touch X-Tronic", 2023, "Benzin", "Otomatik"),
        ("Fiat", "Egea", "1.0 FireFly Lounge", 2021, "Benzin", "Manuel"),
    ],
)
def test_u23_one_litre_rows_are_x_in_the_normalizer(normalize_row, row: tuple) -> None:  # noqa: ANN001
    match, _gearbox = normalize_row(*row)
    assert match.tier is Tier.X and any(r.code == "x_engine_10_litre" for r in match.x_reasons)


def test_section_b_only_d13_blocks_are_applied(cat: ModelsFile) -> None:
    """D13: only P-B12 (Vitara DDiS TCSS variant, no tier change) is applied; the tier changes for other
    reasons wait for the user (models_yaml_proposals.md) and the clutch gates contradict U5."""
    vitara = fam(cat, "vitara_ly")
    ddis = vitara.variant("ddis_16")
    assert ddis is not None and ddis.tier is None and vitara.tier is Tier.P2
    assert [o.gearbox for o in ddis.gearbox_options] == [GearboxClass.MANUAL, GearboxClass.DCT_DRY]
    assert fam(cat, "prius_xw30_hybrid").tier is Tier.P1  # P-B01 left for the user
    assert fam(cat, "megane4_15dci_110").tier is Tier.P1  # P-B02 contradicts U5
    tgdi = fam(cat, "sportage_ql_16_gdi").variant("tgdi_16_dct")
    assert tgdi is not None and tgdi.tier is Tier.P4  # P-B07 (tier change for clutch risk) left for the user
    assert fam(cat, "sportage_sl_16_gdi").tier is Tier.P2  # P-B06
    assert fam(cat, "leon_mk3").tier is Tier.P3 and fam(cat, "scala").tier is Tier.P3  # P-B09
    m12 = fam(cat, "megane4_12tce")
    assert all(o.tier is None for v in m12.variants for o in v.gearbox_options)  # P-B04 not applied


def test_clio6_price_hints_for_the_k3_generation_signal(cat: ModelsFile) -> None:
    """K3 (golden 069): a real Clio 6 asks far more than 950 bin TL (TSB 2025 1.489M+)."""
    hints = {p.model_year: p for p in fam(cat, "clio6").variant("tce12_edc_mhev").price_hints}  # type: ignore[union-attr]
    assert set(hints) == {2025, 2026}
    assert hints[2025].min_tl is not None and hints[2025].min_tl >= 1_300_000 > 950_000 / 0.8
    assert hints[2026].min_tl is not None and hints[2026].min_tl >= hints[2025].min_tl


@pytest.fixture(scope="module")
def normalize_row(cat: ModelsFile, tsb_rows: list[tuple[int, str, set[int]]]):  # noqa: ANN201 - test factory
    """The real normalizer (match -> gearbox -> re-match) with TSB availability from the snapshot."""
    from kelepir.core.enums import Channel, ListingSource, Visibility
    from kelepir.core.models import RawListing
    from kelepir.normalize.keywords import KeywordEngine
    from kelepir.normalize.listing import normalize_listing

    engine = KeywordEngine(loader.load_keywords(cfg_dir=CONFIG_DIR))
    settings = loader.load_settings(CONFIG_DIR / "settings.yaml")
    mapping = {
        f"{f.key}.{v.key}": _variant_years(cat, tsb_rows, f.key, v.key)
        for f in cat.families if f.tsb_brand_codes for v in f.variants if v.tsb_type_patterns
    }

    def available(family_key: str, variant_key: str | None, year: int) -> bool | None:
        years = mapping.get(f"{family_key}.{variant_key}") if variant_key else None
        return (year in years) if years else None

    def run(make: str, model: str, version: str, year: int, fuel: str, gearbox: str | None, body: str | None = None):  # noqa: ANN202
        fields = {"make": make, "model": model, "version": version, "year": str(year), "fuel": fuel}
        if gearbox:
            fields["gearbox"] = gearbox
        if body:
            fields["body"] = body
        raw = RawListing(source=ListingSource.OTOKOC, source_listing_id="t1", visibility=Visibility.FULL_INVENTORY,
                         channel=Channel.CORPORATE, title=f"{make} {model} {version}", fields=fields,
                         price_text="1.000.000 TL")
        out = normalize_listing(raw, catalog=cat, engine=engine, settings=settings, availability=available,
                                current_year=2026)
        assert out.model_match is not None
        return out.model_match, out.listing.gearbox_class

    return run


@pytest.mark.parametrize(
    ("row", "family_key"),
    [
        # Renew/Otokoç fleet rows: manual 1.3 Multijet / 1.4 Fire / 1.0 FireFly (never the hybrid's DCT)
        (("Fiat", "Egea", "1.3 MJET II DS 95 HP Easy", 2023, "Dizel", "Manuel", "sedan"), "egea_manual_engines"),
        (("Fiat", "Egea", "SEDAN EASY 1.4 FIRE 95 E6D", 2023, "Benzin", "Manuel"), "egea_manual_engines"),
        (("Fiat", "Egea", "1.3 MJET 95 HP EU6D Urban", 2021, "Dizel", None), "egea_manual_engines"),
        (("Fiat", "Egea", "1.4 FIRE BZ 95 HP CROSS Street", 2023, "Benzin", "Manuel", "crossover"), "egea_manual_engines"),
        (("Fiat", "Egea Cross", "1.4 Fire Street", 2023, "Benzin", "Manuel"), "egea_manual_engines"),
        (("Fiat", "Egea", "1.3 Multijet Easy", 2018, "Dizel", "Manuel"), "egea_manual_engines"),
    ],
)
def test_manual_only_egea_engines_stay_manual(normalize_row, row: tuple, family_key: str) -> None:  # noqa: ANN001
    match, gearbox = normalize_row(*row)
    assert match.family_key == family_key and match.tier is Tier.P4
    assert gearbox is GearboxClass.MANUAL


def test_an_automatic_claim_on_a_manual_only_egea_engine_is_a_data_error_not_a_hybrid(normalize_row) -> None:  # noqa: ANN001
    match, gearbox = normalize_row("Fiat", "Egea", "1.3 Multijet Urban", 2023, "Dizel", "Otomatik")
    assert match.family_key == "egea_manual_engines" and gearbox is GearboxClass.UNKNOWN
    assert "data_error_egea_13_multijet_auto" in {r.code for r in match.data_errors}


@pytest.mark.parametrize(
    ("row", "family_key", "tier", "gearbox"),
    [
        # Otokoç / Toyota Plaza write the Cross as model 'Egea' + '... CROSS ...' (body crossover/SUV/SW)
        (("Fiat", "Egea", "1.6 MJET 130HP CROSS LOUNGE DCT", 2023, "Dizel", "Otomatik", "crossover"),
         "egea_16_mjet_130_dct", Tier.P1, GearboxClass.DCT_DRY),
        (("Fiat", "Egea", "1.6 MJET 130HP CROSS WAGON URBAN DCT", 2022, "Dizel", "Otomatik", "station_wagon"),
         "egea_16_mjet_130_dct", Tier.P1, GearboxClass.DCT_DRY),
        (("Fiat", "Egea", "Cross 1.6 Multijet II Urban Dct 130HP", 2024, "Dizel", "Otomatik", "SUV"),
         "egea_16_mjet_130_dct", Tier.P1, GearboxClass.DCT_DRY),
        (("Fiat", "Egea", "1.6 M.Jet 130 HP Easy DCT", 2023, "Dizel", "Otomatik"),
         "egea_16_mjet_130_dct", Tier.P1, GearboxClass.DCT_DRY),
        (("Fiat", "Egea", "1.5 T4 HYBRID 130HP CROSS LOUNGE", 2023, "Hibrit", "Otomatik", "crossover"),
         "egea_15_t4_hybrid", Tier.P3, GearboxClass.DCT_WET),
        (("Fiat", "Egea Cross", "1.6 Multijet Urban DCT", 2022, "Dizel", "Otomatik"),
         "egea_cross", Tier.P1, GearboxClass.DCT_DRY),
        (("Renault", "Megane", "1.5 Blue dCi Icon", 2022, "Dizel", "Otomatik", "Sedan"),
         "megane4_15bluedci", Tier.P1, GearboxClass.DCT_WET),  # EDC option beyond 2021
        (("Renault", "Megane", "1.5 Blue dCi Touch EDC", 2023, "Dizel", "Otomatik", "Sedan"),
         "megane4_15bluedci", Tier.P1, GearboxClass.DCT_WET),  # was the 1.3 TCe family
        (("Renault", "Megane", "1.3 TCe Touch EDC", 2025, "Benzin", "Otomatik", "Sedan"),
         "megane4_13tce", Tier.P1, GearboxClass.DCT_WET),  # plan: 2019+
        (("Renault", "Clio", "1.2 TCE Evolution Plus", 2026, "Benzin", "Otomatik"),
         "clio6", Tier.P4, GearboxClass.DCT_DRY),
        (("Toyota", "C-HR Hybrid", "1.8 Flame", 2019, "Hibrit", "Otomatik"),
         "chr_ax10_hybrid", Tier.P1, GearboxClass.E_CVT),
        (("Toyota", "C-HR", "1.8 Hybrid 4x2 Flame e-CVT 122HP", 2021, "Hibrit", "Otomatik"),
         "chr_ax10_hybrid", Tier.P1, GearboxClass.E_CVT),
        (("Toyota", "C-HR", "1.8 Hybrid 4x2 Passion e-CVT 140HP", 2023, "Hibrit", "Otomatik"),
         "chr_ax20_hybrid", Tier.P4, GearboxClass.E_CVT),
        (("Toyota", "C-HR", "1.8 Hybrid 4x2 Passion e-CVT 140HP", 2025, "Hibrit", "Otomatik"),
         "chr_ax20_hybrid", Tier.P4, GearboxClass.E_CVT),
        (("Suzuki", "Vitara", "1.6 DDiS GLX 4x4 AT", 2017, "Dizel", "Otomatik"),
         "vitara_ly", Tier.P2, GearboxClass.DCT_DRY),  # P-B12: TCSS, not the petrol 6AT
        (("Dacia", "Duster", "COMFORT 1.3 TURBO 150 BG EDC 4X2", 2022, "Benzin", "Otomatik"),
         "duster_mk2_13tce_edc", Tier.P3, GearboxClass.DCT_DRY),
    ],
)
def test_real_normalizer_round_2c_cases(normalize_row, row: tuple, family_key: str, tier: Tier,  # noqa: ANN001
                                        gearbox: GearboxClass) -> None:
    match, got = normalize_row(*row)
    assert (match.family_key, match.tier, got) == (family_key, tier, gearbox)
    assert not match.x_reasons


@pytest.mark.parametrize(
    "row",
    [
        ("Renault", "Clio", "0.9 TCe Touch", 2020, "Benzin", "Manuel"),
        ("Renault", "Clio", "1.0 SCe Joy", 2020, "Benzin", "Manuel"),
        ("Dacia", "Duster", "1.0 Turbo Comfort 4x2", 2022, "Benzin", "Manuel"),
        ("Dacia", "Duster", "1.5 BlueDCI Comfort 4x4", 2022, "Dizel", "Manuel"),
        ("Dacia", "Duster", "COMFORT 1.3 TCE 150 BG 4x4", 2022, "Benzin", "Manuel"),  # 1.3 TCe manual existed
    ],
)
def test_manual_rows_never_borrow_an_automatic_only_table(normalize_row, row: tuple) -> None:  # noqa: ANN001
    """2026-11-29 snapshot: manual Clio/Duster rows took the single automatic variant of a family
    without an engine match and its EDC table turned 'Manuel' into an automatic class."""
    _match, gearbox = normalize_row(*row)
    assert gearbox is GearboxClass.MANUAL


def test_corolla_facelift_2023_is_not_the_pre_facelift_hybrid_or_15(normalize_row) -> None:  # noqa: ANN001
    """The facelift (MY2023+) rows no longer give a free TSB signal: the 1.5 gets 'tsb_unavailable'
    and a 1.8 Hybrid is never the HB/TS family through its FL rows."""
    match_15, _ = normalize_row("Toyota", "Corolla", "1.5 Vision Multidrive S", 2023, "Benzin", "Otomatik", "Sedan")
    assert match_15.family_key == "corolla_e210_sedan_15"
    assert "tsb_unavailable" in {r.code for r in match_15.data_errors}
    match_hybrid, _ = normalize_row("Toyota", "Corolla", "1.8 Hybrid Dream", 2023, "Hibrit", "Otomatik")
    assert match_hybrid.family_key == "corolla_e210_sedan_hybrid"
    assert "tsb_unavailable" in {r.code for r in match_hybrid.data_errors}
