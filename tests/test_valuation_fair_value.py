"""Fair value v1: km curve, prior resolution, shrinkage toward the kasko-ratio prior, batches,
outliers, damage priors, thresholds and the comps query."""

from __future__ import annotations

import math
from datetime import datetime, timedelta
from pathlib import Path

import pytest
from helpers_valuation import comp, corolla, listing, write_inline_xlsx

from kelepir.config.loader import load_kasko_prior, load_models
from kelepir.config.schemas import KaskoRatioPriorFile, ModelsFile
from kelepir.config.settings import Settings
from kelepir.core.enums import (
    Channel,
    Confidence,
    FactSource,
    GearboxClass,
    ListingSource,
    Part,
    PartStatus,
    PriceStatus,
    SellerType,
    Tier,
    Visibility,
)
from kelepir.core.models import DamagePart, FactSheet, Listing, PriceInfo, TramerInfo
from kelepir.core.timeutil import now, tr_tz
from kelepir.db import repo
from kelepir.db.connection import Database
from kelepir.valuation import tsb
from kelepir.valuation.fair_value import (
    Z_QUARTILE,
    clean_p50,
    damage_adjustment,
    effective_threshold,
    estimate_fair_value,
    fair_value_for_listing,
    family_prior_aliases,
    km_curve_units,
    load_comps,
    prior_extensions,
    prior_ratio,
    prior_sigma,
    relative_price,
    relative_price_clean,
    resolve_prior,
    subject_from_listing,
    typical_km,
)

KNOTS = (50_000, 100_000, 150_000, 200_000)
K = 1_500_000


@pytest.fixture(scope="module")
def prior() -> KaskoRatioPriorFile:
    return load_kasko_prior()


def _ratio(prior: KaskoRatioPriorFile, key: str, *, year: int | None = 2020, km: float = 100_000,
           seller: SellerType = SellerType.GALLERY) -> float:
    return prior_ratio(prior.families[key], model_year=year, km=km, seller=seller, prior_file=prior, knots=KNOTS,
                       factors=prior_extensions(prior).km_segment_factors)


def _sheet(**parts: PartStatus) -> FactSheet:
    return FactSheet(damage={Part(p): DamagePart(part=Part(p), status=s, source=FactSource.REPORT)
                             for p, s in parts.items()})


# --------------------------------------------------------------------------- km curve / prior maths


@pytest.mark.parametrize(
    ("km_from", "km_to", "units"),
    [
        (100_000, 100_000, 0.0),
        (100_000, 150_000, 3.0),  # 5 x 0.6
        (100_000, 50_000, -5.0),
        (100_000, 190_000, 4.6),  # 3.0 + 4 x 0.4
        (100_000, 250_000, 6.25),  # 3.0 + 2.0 + 5 x 0.25
        (0, 50_000, 5.0),
    ],
)
def test_km_curve_units(km_from: float, km_to: float, units: float) -> None:
    assert km_curve_units(km_from, km_to, KNOTS) == pytest.approx(units)


def test_prior_ratio_km_and_seller(prior: KaskoRatioPriorFile) -> None:
    # 2026-11-29 calibration (samples/market/calibration/CALIBRATION.md): Corolla Hybrid 2020 at
    # 100k km 0.938 x K, slope -0.0169 K / 10k km on a flat curve to 150k km, no private-seller offset
    key = "corolla_e210_sedan.hybrid_18"
    entry = prior.families[key]
    base = entry.by_model_year[2020]
    assert base == pytest.approx(0.938)
    assert _ratio(prior, key) == pytest.approx(base)
    assert _ratio(prior, key, km=150_000) == pytest.approx(base + entry.km_slope_per_10k * 5.0)
    assert _ratio(prior, key, km=150_000) == pytest.approx(0.938 - 0.0169 * 5.0)  # 0.8535
    assert _ratio(prior, key, km=60_000) > _ratio(prior, key) > _ratio(prior, key, km=200_000)
    assert _ratio(prior, key, seller=SellerType.PRIVATE) == pytest.approx(0.938)  # seller offset 0
    assert _ratio(prior, "clio5_hb.xtronic_10", year=2026) == pytest.approx(0.726)  # by_model_year


def test_typical_km() -> None:
    assert typical_km(2020, datetime(2026, 11, 29, tzinfo=tr_tz())) == 111_000  # 6.5 years x 17k, half up
    assert typical_km(2026, datetime(2026, 11, 29, tzinfo=tr_tz())) == 9_000
    assert typical_km(None, now()) == 100_000


# --------------------------------------------------------------------------- prior resolution


@pytest.mark.parametrize(
    ("kwargs", "key"),
    [
        ({}, "corolla_e210_sedan.hybrid_18"),
        ({"body": "Hatchback/5"}, "corolla_e210_hb_ts.hybrid_18"),
        ({"package_text": "1.6 Dream Multidrive S", "fuel": "Benzin", "model_year": 2019},
         "corolla_e210_sedan.mds_16"),
        ({"package_text": "1.5 Vision Multidrive S", "fuel": "Benzin", "model_year": 2022},
         "corolla_e210_sedan.mds_15"),
        ({"package_text": "1.6 Advance", "fuel": "Benzin", "model_year": 2016}, "corolla_e170_sedan"),
        ({"model": "C-HR", "body": "SUV", "model_year": 2018}, "chr_ax10.hybrid_18"),
        ({"make": "Renault", "model": "Megane", "package_text": "1.5 Blue dCi Touch", "fuel": "Dizel",
          "model_year": 2020}, "megane4_sedan.bluedci15_edc"),
        ({"make": "Renault", "model": "Megane", "package_text": "1.5 dCi Icon", "fuel": "Dizel",
          "model_year": 2017}, "megane4_sedan.dci15_edc"),
        ({"make": "Renault", "model": "Clio", "package_text": "1.0 TCe Joy X-Tronic", "fuel": "Benzin",
          "body": "Hatchback/5", "model_year": 2021}, "clio5_hb.xtronic_10"),
        ({"make": "Fiat", "model": "Egea", "package_text": "1.6 Urban", "fuel": "Benzin", "model_year": 2018},
         "egea.etorq16_at6"),
        ({"make": "Fiat", "model": "Egea", "package_text": "1.6 Multijet Urban", "fuel": "Dizel",
          "model_year": 2018}, "egea.mjet16_120_dct"),
        ({"make": "Fiat", "model": "Egea", "package_text": "1.6 Multijet Easy", "fuel": "Dizel",
          "model_year": 2023}, "egea.mjet16_130_dct"),
        ({"make": "Fiat", "model": "Egea Cross", "package_text": "1.6 Multijet Urban", "fuel": "Dizel",
          "model_year": 2022}, "egea_cross"),
        ({"make": "Volkswagen", "model": "Golf", "package_text": "1.4 TSI", "fuel": "Benzin"}, "default"),
    ],
)
def test_resolve_prior_by_rules(prior: KaskoRatioPriorFile, kwargs: dict, key: str) -> None:
    _, used = resolve_prior(prior, subject_from_listing(corolla(**kwargs)))
    assert used == key


def test_resolve_prior_key_order(prior: KaskoRatioPriorFile) -> None:
    # explicit family.variant key wins over rules; an unknown variant falls back to rules/family
    golf = corolla(make="Volkswagen", model="Golf", family_key="corolla_e210_sedan")
    assert resolve_prior(prior, subject_from_listing(golf, "mds_16"))[1] == "corolla_e210_sedan.mds_16"
    assert resolve_prior(prior, subject_from_listing(golf, "nope"))[1] == "corolla_e210_sedan"
    extra = corolla(make="Volkswagen", model="Golf", family_key="egea", extra={"variant_key": "etorq16_at6"})
    assert resolve_prior(prior, subject_from_listing(extra))[1] == "egea.etorq16_at6"


def test_repo_prior_file_is_consistent(prior: KaskoRatioPriorFile) -> None:
    ext = prior_extensions(prior)
    assert ext.match, "extensions.match rules missing"
    assert all(rule.key in prior.families for rule in ext.match)
    assert len(ext.km_segment_factors) == len(KNOTS) + 1
    assert set(prior.seller_offsets) == set(SellerType)
    for key, entry in prior.families.items():
        assert entry.source, f"{key} has no source"
        assert entry.km_slope_per_10k < 0
        assert entry.ratio_low is not None and entry.ratio_high is not None
    # Data bands from the 2026-11-29 corporate snapshot (CALIBRATION.md; the spec 6.5 seed bands
    # 0.70-0.85 / 0.90-1.00 / 0.85-0.88 contradicted the data): Corolla Hybrid 2020 at 150k km 0.8535,
    # Clio X-Tronic 2022 0.999, Egea 130 DCT 2022 at 120k km 0.9414
    assert 0.80 <= _ratio(prior, "corolla_e210_sedan.hybrid_18", km=150_000) <= 0.90
    assert 0.95 <= _ratio(prior, "clio5_hb.xtronic_10", year=2022) <= 1.05
    assert 0.90 <= _ratio(prior, "egea.mjet16_130_dct", year=2022, km=120_000) <= 0.98
    # data-based priors: flat curve to 150k km, no listing-level seller offset (the negotiation
    # model carries the private-seller margin), damage effects from the corporate regression
    assert ext.km_segment_factors == [1.0, 1.0, 1.0, 0.8, 0.6]
    assert all(offset == 0.0 for offset in prior.seller_offsets.values())
    assert prior.damage_priors.painted_bolt_on == (-0.01, -0.02)
    assert prior.damage_priors.replaced_bolt_on == (-0.0275, -0.0425)
    assert prior.damage_priors.painted_rear_quarter == pytest.approx(-0.01)
    assert prior.damage_priors.roof_work == (-0.15, -0.25)  # no data for the roof: old value kept


# --------------------------------------------------------------------------- estimation


def test_tsb_only_estimate(prior: KaskoRatioPriorFile, settings: Settings) -> None:
    target = corolla(km=150_000)
    fv = estimate_fair_value(target, FactSheet(), [], k=K, prior=prior, settings=settings)
    assert fv is not None
    expected = K * _ratio(prior, "corolla_e210_sedan.hybrid_18", km=150_000)
    assert fv.p50 == round(expected, -3)
    assert (fv.method, fv.n, fv.confidence, fv.k) == ("tsb_prior", 0, Confidence.LOW, K)
    sigma = prior_sigma(prior.families["corolla_e210_sedan.hybrid_18"], settings.valuation.min_sigma)
    assert fv.p75 == round(expected * math.exp(Z_QUARTILE * sigma), -3)
    assert fv.p25 < fv.p50 < fv.p75
    assert fv.ratio_p50 == pytest.approx(fv.p50 / K, abs=1e-4)
    assert any("Emsal yok" in n for n in fv.notes)


def test_shrinkage_toward_prior(prior: KaskoRatioPriorFile, settings: Settings) -> None:
    target = corolla()
    base = K * _ratio(prior, "corolla_e210_sedan.hybrid_18")
    rich = [comp(i, round(base * 1.10)) for i in range(8)]  # every comp asks 10 % above the prior
    fv8 = estimate_fair_value(target, FactSheet(), rich, k=K, prior=prior, settings=settings)
    assert fv8 is not None and fv8.n == 8 and fv8.method == "comps_tsb"
    assert fv8.p50 == round(base * 1.10 ** (8 / 16), -3)  # prior_weight 8 -> halfway in log space
    many = [comp(i, round(base * 1.10)) for i in range(40)]
    fv40 = estimate_fair_value(target, FactSheet(), many, k=K, prior=prior, settings=settings)
    assert fv40 is not None
    assert fv40.p50 == round(base * 1.10 ** (40 / 48), -3)
    assert fv8.p50 < fv40.p50 < round(base * 1.10)


def test_confidence_levels(prior: KaskoRatioPriorFile, settings: Settings) -> None:
    base = K * _ratio(prior, "corolla_e210_sedan.hybrid_18")

    def fv_for(n: int) -> Confidence:
        comps = [comp(i, round(base * (1 + 0.01 * ((i % 5) - 2)))) for i in range(n)]
        fv = estimate_fair_value(corolla(), FactSheet(), comps, k=K, prior=prior, settings=settings)
        assert fv is not None
        return fv.confidence

    assert fv_for(7) is Confidence.LOW
    assert fv_for(8) is Confidence.MEDIUM
    assert fv_for(25) is Confidence.HIGH


def test_fleet_batch_counts_once_and_outliers_drop(prior: KaskoRatioPriorFile, settings: Settings) -> None:
    base = K * _ratio(prior, "corolla_e210_sedan.hybrid_18")
    batch = [comp(i, round(base * 0.95), batch="otokoc|144-1282|2020|beyaz") for i in range(10)]
    fv = estimate_fair_value(corolla(), FactSheet(), batch, k=K, prior=prior, settings=settings)
    assert fv is not None and fv.n == 1
    assert any("filo partisi" in n for n in fv.notes)
    normal = [comp(i, round(base * (1 + 0.01 * (i % 3)))) for i in range(9)]
    crazy = comp(99, round(base * 1.9))
    fv2 = estimate_fair_value(corolla(), FactSheet(), [*normal, crazy], k=K, prior=prior, settings=settings)
    assert fv2 is not None and fv2.n == 9
    assert any("aykırı" in n for n in fv2.notes)


def test_comps_of_other_variants_are_compared_to_their_own_prior(prior: KaskoRatioPriorFile,
                                                                 settings: Settings) -> None:
    """1.6 MDS comps asking exactly their own prior (1.10 x K) must not move a hybrid target."""
    k16 = 1_200_000
    mds = [comp(i, round(k16 * _ratio(prior, "corolla_e210_sedan.mds_16", year=2019)), k=k16, model_year=2019,
                text="Corolla 1.6 Dream Multidrive S", fuel="Benzin") for i in range(12)]
    alone = estimate_fair_value(corolla(), FactSheet(), [], k=K, prior=prior, settings=settings)
    pooled = estimate_fair_value(corolla(), FactSheet(), mds, k=K, prior=prior, settings=settings)
    assert alone is not None and pooled is not None
    assert pooled.p50 == alone.p50
    assert pooled.n == 12


def test_km_slope_is_learned_from_many_comps(prior: KaskoRatioPriorFile, settings: Settings) -> None:
    key = "corolla_e210_sedan.hybrid_18"
    comps = []
    for i, km in enumerate(range(40_000, 220_000, 15_000)):
        expected = _ratio(prior, key, km=km)
        steeper = expected * math.exp(-0.03 * km_curve_units(100_000, km, KNOTS))  # market is km-shyer
        comps.append(comp(i, round(K * steeper), km=km))
    low_km = estimate_fair_value(corolla(km=40_000), FactSheet(), comps, k=K, prior=prior, settings=settings)
    high_km = estimate_fair_value(corolla(km=200_000), FactSheet(), comps, k=K, prior=prior, settings=settings)
    assert low_km is not None and high_km is not None
    assert any("eğimi" in n for n in low_km.notes)
    prior_only_low = K * _ratio(prior, key, km=40_000)
    prior_only_high = K * _ratio(prior, key, km=200_000)
    # low km is worth more than the prior slope says (+~1.5 % with the calibrated, steeper prior)
    assert low_km.p50 > prior_only_low * 1.01
    assert high_km.p50 < prior_only_high


def test_comps_without_k_are_skipped_when_target_has_k(prior: KaskoRatioPriorFile, settings: Settings) -> None:
    fv = estimate_fair_value(corolla(), FactSheet(), [comp(1, 1_000_000, k=None)], k=K, prior=prior,
                             settings=settings)
    assert fv is not None and fv.n == 0 and fv.method == "tsb_prior"
    assert any("kasko değeri bilinmediği" in n for n in fv.notes)


def test_without_k(prior: KaskoRatioPriorFile, settings: Settings) -> None:
    assert estimate_fair_value(corolla(), FactSheet(), [], k=None, prior=prior, settings=settings) is None
    comps = [comp(i, 1_250_000 + 10_000 * (i % 3), k=None) for i in range(9)]
    fv = estimate_fair_value(corolla(), FactSheet(), comps, k=None, prior=prior, settings=settings)
    assert fv is not None and fv.method == "comps_only" and fv.k is None and fv.ratio_p50 is None
    assert 1_240_000 <= fv.p50 <= 1_280_000
    assert fv.confidence is Confidence.MEDIUM
    # a comp one model year older is moved by the 5 % year step and by the prior's own 2019 -> 2020
    # ratio step (calibrated by_model_year: 0.978 -> 0.938): 1.000.000 x 0.938 / 0.978 x 1.05
    older = estimate_fair_value(corolla(), FactSheet(), [comp(1, 1_000_000, k=None, model_year=2019)], k=None,
                                prior=prior, settings=settings)
    years = prior.families["corolla_e210_sedan.hybrid_18"].by_model_year
    expected = round(1_000_000 * years[2020] / years[2019] * 1.05, -3)
    assert older is not None and older.p50 == expected == 1_007_000


def test_unknown_km_and_private_seller_notes(prior: KaskoRatioPriorFile, settings: Settings) -> None:
    fv = estimate_fair_value(corolla(km=None, seller_type=SellerType.PRIVATE), FactSheet(), [], k=K, prior=prior,
                             settings=settings, as_of=datetime(2026, 11, 29, tzinfo=tr_tz()))
    assert fv is not None
    assert any("Kilometre bilinmiyor: 111.000 km" in n for n in fv.notes)
    # calibrated seller offsets are 0: no 'Satıcı tipi (Sahibinden)' note (the private-seller
    # margin lives in the negotiation model, settings.valuation.negotiation)
    assert not any("Satıcı tipi" in n for n in fv.notes)
    expected = K * _ratio(prior, "corolla_e210_sedan.hybrid_18", km=111_000, seller=SellerType.PRIVATE)
    assert fv.p50 == round(expected, -3)


# --------------------------------------------------------------------------- damage priors


def test_damage_adjustment_values(prior: KaskoRatioPriorFile) -> None:
    dp = prior.damage_priors
    # calibrated damage priors (CALIBRATION.md section 4): painted bolt-on -1.5 %, replaced -3.5 %,
    # painted rear quarter -1 %, local paint half of a painted panel
    two_doors = _sheet(front_left_door=PartStatus.PAINTED, rear_left_door=PartStatus.PAINTED)
    assert damage_adjustment(two_doors, dp)[0] == pytest.approx(-0.0300)
    assert damage_adjustment(_sheet(rear_right_fender=PartStatus.PAINTED), dp)[0] == pytest.approx(-0.0100)
    assert damage_adjustment(_sheet(front_right_door=PartStatus.REPLACED), dp)[0] == pytest.approx(-0.0350)
    assert damage_adjustment(_sheet(trunk_lid=PartStatus.LOCAL_PAINTED), dp)[0] == pytest.approx(-0.0075)
    ignored = _sheet(front_bumper=PartStatus.PAINTED, hood=PartStatus.UNKNOWN, roof=PartStatus.ORIGINAL)
    assert damage_adjustment(ignored, dp) == (0.0, [])
    wreck = _sheet(**{p.value: PartStatus.REPLACED for p in (Part.ROOF, Part.HOOD, Part.FRONT_LEFT_DOOR,
                                                             Part.FRONT_RIGHT_DOOR, Part.REAR_LEFT_FENDER)})
    assert damage_adjustment(wreck, dp)[0] == pytest.approx(-0.30)  # capped
    tramer_only = FactSheet(tramer=TramerInfo(total_tl=60_000))
    effect, notes = damage_adjustment(tramer_only, dp, k=1_200_000)
    assert effect == pytest.approx(-0.025) and "Tramer" in notes[0]
    # Panels excused by the U17 cosmetic allowance are part information: the tramer fallback
    # (meant for listings without any part data) does not apply (calibration #11 Egea E-torQ).
    painted = _sheet(front_left_door=PartStatus.PAINTED, rear_left_door=PartStatus.PAINTED)
    painted = painted.model_copy(update={"tramer": TramerInfo(total_tl=30_000)})
    effect, notes = damage_adjustment(painted, dp, k=892_356, cosmetic_allowance=3)
    assert effect == 0.0 and not any("Tramer" in n for n in notes)


def test_detail_value_is_damage_adjusted_and_row_level_is_not(prior: KaskoRatioPriorFile,
                                                               settings: Settings) -> None:
    # U17: cosmetic paint on up to 3 bolt-on panels is the market norm; a replaced door is not.
    facts = _sheet(front_left_door=PartStatus.REPLACED, front_right_fender=PartStatus.PAINTED)
    clean = estimate_fair_value(corolla(), FactSheet(), [], k=K, prior=prior, settings=settings)
    damaged = estimate_fair_value(corolla(), facts, [], k=K, prior=prior, settings=settings)
    row = estimate_fair_value(corolla(), facts, [], k=K, prior=prior, settings=settings, row_level=True)
    assert clean is not None and damaged is not None and row is not None
    assert damaged.p50 == round(K * _ratio(prior, "corolla_e210_sedan.hybrid_18") * (1 - 0.035), -3)
    assert row.p50 == clean.p50
    assert clean_p50(damaged) == clean.p50 and clean_p50(clean) == clean.p50
    price = 1_200_000
    assert relative_price_clean(price, damaged) == pytest.approx(price / clean.p50 - 1)
    assert relative_price(price, damaged) == pytest.approx(price / damaged.p50 - 1)
    assert relative_price(price, damaged) > relative_price_clean(price, damaged)


# --------------------------------------------------------------------------- r and thresholds


def test_relative_price(prior: KaskoRatioPriorFile, settings: Settings) -> None:
    fv = estimate_fair_value(corolla(), FactSheet(), [], k=K, prior=prior, settings=settings)
    assert fv is not None
    assert relative_price(fv.p50, fv) == 0.0
    assert relative_price(round(fv.p50 * 0.9), fv) == pytest.approx(-0.10, abs=1e-6)


def test_effective_threshold(settings: Settings) -> None:
    assert effective_threshold(Tier.P1, row_level=False, distance_pp=4, settings=settings) == pytest.approx(-0.12)
    assert effective_threshold(Tier.P2, row_level=False, distance_pp=0, settings=settings) == pytest.approx(-0.10)
    assert effective_threshold(Tier.P3, row_level=True, distance_pp=6, settings=settings) == pytest.approx(-0.24)
    with pytest.raises(ValueError):
        effective_threshold(Tier.X, row_level=False, distance_pp=0, settings=settings)


# --------------------------------------------------------------------------- comps from the DB


async def _seed(db: Database, *, sid: str, visibility: Visibility, price: int, km: int, model_year: int = 2020,
                seller: SellerType = SellerType.GALLERY, family: str = "corolla_e210_sedan",
                channel: Channel = Channel.IMAP, seen: datetime | None = None, color: str | None = None,
                status: PriceStatus = PriceStatus.NAKIT) -> int:
    item = Listing(source=ListingSource.SAHIBINDEN if channel is not Channel.CORPORATE else ListingSource.OTOKOC,
                   source_listing_id=sid, visibility=visibility, make="Toyota", model="Corolla",
                   package_text="1.8 Hybrid Dream", fuel="Hibrit", model_year=model_year, km=km,
                   seller_type=seller, family_key=family, tsb_key="144-1282", color=color)
    lid = await repo.upsert_listing(db, item, seen_at=seen)
    cash = price if status.enters_band else None
    await repo.add_observation(db, lid, price=PriceInfo(raw=str(price), status=status, amount=price, cash=cash),
                               km=km, channel=channel, observed_at=seen)
    return lid


async def test_load_comps_rules(db: Database, tmp_path: Path) -> None:
    await tsb.import_xlsx(db, write_inline_xlsx(tmp_path / "202611R3.xlsx"))
    old = now() - timedelta(days=90)
    a = await _seed(db, sid="1", visibility=Visibility.ALERT_ONLY, price=1_200_000, km=150_000)
    b = await _seed(db, sid="2", visibility=Visibility.FULL_INVENTORY, price=1_390_000, km=120_000,
                    model_year=2021, seller=SellerType.CORPORATE_FIXED, channel=Channel.CORPORATE, color="Beyaz")
    await _seed(db, sid="3", visibility=Visibility.USER_SUBMITTED, price=1_100_000, km=100_000)  # single user sub
    await _seed(db, sid="4", visibility=Visibility.ALERT_ONLY, price=1_000_000, km=100_000, seen=old)  # too old
    await _seed(db, sid="5", visibility=Visibility.ALERT_ONLY, price=1_000_000, km=100_000, model_year=2023)
    await _seed(db, sid="6", visibility=Visibility.ALERT_ONLY, price=1_000_000, km=100_000, family="egea")
    await _seed(db, sid="7", visibility=Visibility.ALERT_ONLY, price=999_999, km=90_000,
                status=PriceStatus.PLACEHOLDER)  # no cash price
    comps = await load_comps(db, "corolla_e210_sedan", 2020, window_days=45)
    assert {c.listing_id for c in comps} == {a, b}
    by_id = {c.listing_id: c for c in comps}
    assert by_id[a].row_level and by_id[a].k == 1499955 and by_id[a].batch_key is None
    assert by_id[b].k == 1573924 and not by_id[b].row_level
    assert by_id[b].batch_key == "otokoc|144-1282|2021|beyaz"
    assert await load_comps(db, "corolla_e210_sedan", 2020, window_days=45, exclude_listing_id=a) == [by_id[b]]


async def test_fair_value_for_listing_end_to_end(db: Database, tmp_path: Path, settings: Settings,
                                                 prior: KaskoRatioPriorFile) -> None:
    await tsb.import_xlsx(db, write_inline_xlsx(tmp_path / "202611R3.xlsx"))
    for i in range(10):
        await _seed(db, sid=f"c{i}", visibility=Visibility.ALERT_ONLY, price=1_250_000 + 5_000 * i, km=130_000)
    target = corolla(id=None, family_key="corolla_e210_sedan", km=130_000, price=1_150_000)
    fv = await fair_value_for_listing(db, target, FactSheet(), k=1499955, prior=prior, settings=settings)
    assert fv is not None and fv.n == 10 and fv.method == "comps_tsb"
    assert fv.confidence is Confidence.MEDIUM
    assert fv.p25 < fv.p50 < fv.p75
    lone = await fair_value_for_listing(db, listing(make="Toyota", model="Corolla"), FactSheet(), k=None,
                                        prior=prior, settings=settings)
    assert lone is None


# --------------------------------------------------------------------------- 2026-11-29 review fixes
# (VAL: p50_clean always set with damage priors; family-key prior aliases; comps without stored
# tsb_key get a K; confidence per spec 6.5)


@pytest.fixture(scope="module")
def catalog() -> ModelsFile:
    return load_models()


def _rear_fender_replaced() -> FactSheet:
    return _sheet(rear_left_fender=PartStatus.REPLACED)


@pytest.mark.parametrize(
    ("facts", "k", "comps_only"),
    [
        (_sheet(front_left_door=PartStatus.PAINTED, front_right_door=PartStatus.PAINTED,  # 4th painted
                rear_left_door=PartStatus.PAINTED, rear_right_door=PartStatus.PAINTED), K, False),
        (_rear_fender_replaced(), K, False),  # X case (decision row 4 'vs clean p50')
        (_sheet(c_pillar_left=PartStatus.LOCAL_PAINTED), K, False),  # small C pillar work (X)
        (FactSheet(tramer=TramerInfo(total_tl=60_000)), K, False),  # tramer only, no part known
        (_sheet(front_left_door=PartStatus.REPLACED), None, True),  # comps-only path (no K)
    ],
)
def test_p50_clean_is_set_whenever_damage_priors_are_deducted(prior: KaskoRatioPriorFile, settings: Settings,
                                                              facts: FactSheet, k: int | None,
                                                              comps_only: bool) -> None:
    comps = [comp(i, 1_250_000 + 10_000 * (i % 3), k=None) for i in range(9)] if comps_only else []
    clean = estimate_fair_value(corolla(), FactSheet(), comps, k=k, prior=prior, settings=settings)
    damaged = estimate_fair_value(corolla(), facts, comps, k=k, prior=prior, settings=settings)
    assert clean is not None and damaged is not None
    assert clean.p50_clean is None  # nothing deducted
    assert damaged.p50 < clean.p50
    assert damaged.p50_clean == clean.p50  # what decision row 4 compares with
    assert clean_p50(damaged) == clean.p50
    assert any("temiz araç p50" in n for n in damaged.notes)
    price = round(clean.p50 * 0.75)
    assert relative_price_clean(price, damaged) == pytest.approx(price / clean.p50 - 1)


def test_row_level_never_deducts_and_has_no_clean_p50(prior: KaskoRatioPriorFile, settings: Settings) -> None:
    fv = estimate_fair_value(corolla(), _rear_fender_replaced(), [], k=K, prior=prior, settings=settings,
                             row_level=True)
    assert fv is not None and fv.p50_clean is None
    assert clean_p50(fv) == fv.p50


def test_family_prior_aliases_from_models_yaml(catalog: ModelsFile) -> None:
    aliases = family_prior_aliases(catalog)
    assert aliases["corolla_e210_sedan_hybrid"][0] == "corolla_e210_sedan.hybrid_18"
    assert "corolla_e210_sedan" in aliases["corolla_e210_sedan_hybrid"]  # mixture after the 1:1 alias
    assert aliases["megane4_13tce"][0] == "megane4_sedan.tce13_edc"
    assert aliases["clio5_10tce_xtronic"][0] == "clio5_hb.xtronic_10"
    assert aliases["egea_16_mjet_130_dct"][0] == "egea.mjet16_130_dct"
    assert family_prior_aliases(None) == {}
    assert family_prior_aliases(catalog.model_copy(update={"extensions": {}})) == {}


def test_prior_falls_back_to_the_family_alias_when_rules_miss(prior: KaskoRatioPriorFile,
                                                              catalog: ModelsFile) -> None:
    # Otokoç/Toyota style: '1.8 Dream', fuel 'Benzin' -> no 'hybrid' word for the prior rules
    otokoc = corolla(package_text="1.8 Dream", fuel="Benzin", family_key="corolla_e210_sedan_hybrid")
    subject = subject_from_listing(otokoc, "hybrid_18")
    assert resolve_prior(prior, subject)[1] == "default"  # the 2026-11-29 behaviour
    aliases = family_prior_aliases(catalog)
    assert resolve_prior(prior, subject, aliases=aliases)[1] == "corolla_e210_sedan.hybrid_18"
    # rules still come first: a 2019 Megane HB keeps the HB prior although the alias says sedan
    megane_hb = corolla(make="Renault", model="Megane", package_text="1.3 TCe Touch EDC", fuel="Benzin",
                        body="Hatchback/5", model_year=2019, family_key="megane4_13tce")
    assert resolve_prior(prior, subject_from_listing(megane_hb, "tce13_hb"), aliases=aliases)[1] == "megane4_hb"


def test_estimate_uses_the_alias_prior_when_the_catalog_is_given(prior: KaskoRatioPriorFile, settings: Settings,
                                                                 catalog: ModelsFile) -> None:
    otokoc = corolla(package_text="1.8 Dream", fuel="Benzin", family_key="corolla_e210_sedan_hybrid")
    with_catalog = estimate_fair_value(otokoc, FactSheet(), [], k=K, prior=prior, settings=settings,
                                       variant_key="hybrid_18", catalog=catalog)
    assert with_catalog is not None
    assert with_catalog.p50 == round(K * _ratio(prior, "corolla_e210_sedan.hybrid_18"), -3)
    assert any("corolla_e210_sedan.hybrid_18" in n for n in with_catalog.notes)


def test_tsb_only_estimate_is_low_confidence_as_the_spec_says(prior: KaskoRatioPriorFile,
                                                              settings: Settings) -> None:
    """Spec 6.5: confidence low if n < 8 or TSB-only; decision row 9 handles it ('fiyat teyidi')."""
    fv = estimate_fair_value(corolla(), FactSheet(), [], k=K, prior=prior, settings=settings)
    assert fv is not None and (fv.n, fv.confidence, fv.method) == (0, Confidence.LOW, "tsb_prior")
    assert settings.valuation.min_comps == 8
    base = K * _ratio(prior, "corolla_e210_sedan.hybrid_18")
    seven = estimate_fair_value(corolla(), FactSheet(), [comp(i, round(base)) for i in range(7)], k=K, prior=prior,
                                settings=settings)
    eight = estimate_fair_value(corolla(), FactSheet(), [comp(i, round(base)) for i in range(8)], k=K, prior=prior,
                                settings=settings)
    assert seven is not None and seven.confidence is Confidence.LOW
    assert any("Fiyat güveni düşük: 7 emsal var, en az 8 gerekir" in n for n in seven.notes)
    assert eight is not None and eight.confidence is Confidence.MEDIUM
    assert not any("Fiyat güveni düşük" in n for n in eight.notes)


async def _seed_untyped(db: Database, *, sid: str, price: int, km: int, model_year: int = 2020,
                        package: str = "1.8 Hybrid Dream", body: str | None = "Sedan", make: str = "Toyota",
                        model: str = "Corolla", fuel: str = "Hibrit", family: str = "corolla_e210_sedan_hybrid",
                        color: str | None = None) -> int:
    """A stored corporate listing WITHOUT tsb_key: it never passed F1-F4 (e.g. ask above the band)."""
    item = Listing(source=ListingSource.RENEW, source_listing_id=sid, visibility=Visibility.FULL_INVENTORY,
                   make=make, model=model, package_text=package, body=body, fuel=fuel, model_year=model_year,
                   km=km, seller_type=SellerType.CORPORATE_FIXED, family_key=family,
                   gearbox_class=GearboxClass.E_CVT, color=color)
    lid = await repo.upsert_listing(db, item)
    await repo.add_observation(db, lid, price=PriceInfo(raw=str(price), status=PriceStatus.NAKIT, amount=price,
                                                        cash=price), km=km, channel=Channel.CORPORATE)
    return lid


async def test_comps_without_stored_tsb_key_get_k_from_their_own_text(db: Database, tmp_path: Path) -> None:
    await tsb.import_xlsx(db, write_inline_xlsx(tmp_path / "202611R3.xlsx"))
    dream21 = await _seed_untyped(db, sid="r1", price=1_480_000, km=90_000, model_year=2021, color="Beyaz")
    flame20 = await _seed_untyped(db, sid="r2", price=1_350_000, km=120_000, package="1.8 Hybrid Flame", color="Gri")
    benzin = await _seed_untyped(db, sid="r3", price=1_390_000, km=100_000, package="1.8 Dream", fuel="Benzin")
    alien = await _seed_untyped(db, sid="r4", price=1_300_000, km=80_000, make="Tesla", model="Model 3",
                                package="Long Range", fuel="Elektrik")
    comps = await load_comps(db, "corolla_e210_sedan_hybrid", 2020, window_days=45)
    by_id = {c.listing_id: c for c in comps}
    assert (by_id[dream21].tsb_key, by_id[dream21].k) == ("144-1282", 1_573_924)
    assert (by_id[flame20].tsb_key, by_id[flame20].k) == ("144-1283", 1_448_925)
    # 'Benzin' written for a hybrid of the hybrid family: the hybrid DREAM type, not a 1.6 petrol one
    assert (by_id[benzin].tsb_key, by_id[benzin].k) == ("144-1282", 1_499_955)
    assert by_id[alien].k is None and by_id[alien].tsb_key is None  # no TSB brand -> skipped later
    assert by_id[flame20].batch_key == "renew|144-1283|2020|gri"  # batch key from the resolved type
    stored = await repo.get_listing(db, dream21)
    assert stored is not None and stored.tsb_key is None  # valuation never writes the listing table


async def test_comp_k_lookup_uses_family_brand_codes_and_patterns_with_catalog(db: Database, tmp_path: Path,
                                                                               catalog: ModelsFile) -> None:
    await tsb.import_xlsx(db, write_inline_xlsx(tmp_path / "202611R3.xlsx"))
    lid = await _seed_untyped(db, sid="r1", price=1_420_000, km=110_000, package="1.8 Dream", body=None,
                              fuel="Benzin")
    comps = await load_comps(db, "corolla_e210_sedan_hybrid", 2020, window_days=45, catalog=catalog)
    assert [(c.listing_id, c.tsb_key, c.k) for c in comps] == [(lid, "144-1282", 1_499_955)]


async def test_out_of_band_corporate_comps_now_count_toward_confidence(db: Database, tmp_path: Path,
                                                                       settings: Settings,
                                                                       prior: KaskoRatioPriorFile,
                                                                       catalog: ModelsFile) -> None:
    """Corporate asks above the price band never get a tsb_key from the pipeline; they still are
    comps (spec 6.5), so 10 of them lift the confidence from low (TSB-only) to medium."""
    await tsb.import_xlsx(db, write_inline_xlsx(tmp_path / "202611R3.xlsx"))
    colors = ["Beyaz", "Gri", "Siyah", "Kırmızı", "Mavi", "Füme", "Bej", "Lacivert", "Bordo", "Gümüş"]
    for i, color in enumerate(colors):
        await _seed_untyped(db, sid=f"x{i}", price=1_380_000 + 10_000 * i, km=95_000 + 3_000 * i, color=color)
    target = corolla(id=None, family_key="corolla_e210_sedan_hybrid", km=100_000, price=1_190_000)
    alone = estimate_fair_value(target, FactSheet(), [], k=1_499_955, prior=prior, settings=settings)
    fv = await fair_value_for_listing(db, target, FactSheet(), k=1_499_955, prior=prior, settings=settings,
                                      variant_key="hybrid_18", catalog=catalog)
    assert alone is not None and alone.confidence is Confidence.LOW
    assert fv is not None and (fv.n, fv.method, fv.confidence) == (10, "comps_tsb", Confidence.MEDIUM)
    assert not any("kasko değeri bilinmediği" in n for n in fv.notes)
    assert fv.p50 > alone.p50  # these asks sit above the 0.86 x K prior, so the market moves up
