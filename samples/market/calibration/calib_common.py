"""Shared data preparation for the 2026-11-29 valuation calibration (offline, read-only).

Joins ``samples/market/2026-11-29/price_points.csv`` with the per-source snapshot rows
(damage parts, tramer, seller kind) and rebuilds, for every price point, what the app itself
would see:

* a :class:`kelepir.core.models.Listing` (corporate listing, detail known),
* the app's model match (``kelepir.normalize.generation.match_model``),
* the app's TSB type and K (``kelepir.valuation.tsb_match.match_listing_to_tsb`` on the
  202611R3 rows + ``kelepir.valuation.tsb.smooth_k``, exactly like ``tsb_match.lookup_k``),
* a :class:`kelepir.core.models.FactSheet` with the listing's part statuses and tramer.

Nothing here writes outside ``samples/market/calibration`` and nothing touches ``data/`` or the
network. The snapshot loaders of ``scripts/market/analyze_snapshot.py`` are reused read-only
(imported from its path; its ``main`` is not run).
"""

from __future__ import annotations

import csv
import importlib.util
import json
import sys
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any

sys.dont_write_bytecode = True  # never leave __pycache__ here or in scripts/market (read-only reuse)

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[2]
SNAP = REPO / "samples" / "market" / "2026-11-29"
TSB_JSONL = REPO / "samples" / "market" / "tsb" / "tsb_202611.jsonl"
CONFIG = REPO / "config"
# Comparison baseline: the prior file as it was on 2026-11-29 (copied next to these scripts), so a
# re-run after the integrator swapped the file still compares against the old priors.
_BEFORE = HERE / "kasko_ratio_prior.before.yaml"
CURRENT_PRIOR = _BEFORE if _BEFORE.exists() else CONFIG / "kasko_ratio_prior.yaml"

if str(REPO / "src") not in sys.path:  # the venv normally has kelepir installed already
    sys.path.insert(0, str(REPO / "src"))

from kelepir.config.loader import load_cities, load_kasko_prior, load_models, load_settings  # noqa: E402
from kelepir.config.schemas import CitiesFile, KaskoRatioPriorFile, ModelsFile  # noqa: E402
from kelepir.config.settings import Settings  # noqa: E402
from kelepir.core.enums import (  # noqa: E402
    GearboxClass,
    ListingSource,
    Part,
    PartStatus,
    PriceStatus,
    SellerType,
    Tier,
    Visibility,
)
from kelepir.core.models import DamagePart, FactSheet, Listing, ModelMatch, PriceInfo, TramerInfo  # noqa: E402
from kelepir.core.timeutil import to_tr  # noqa: E402
from kelepir.normalize.generation import match_model  # noqa: E402
from kelepir.valuation.tsb import smooth_k  # noqa: E402
from kelepir.valuation.tsb_match import TsbCandidate, match_listing_to_tsb  # noqa: E402

AS_OF = to_tr(datetime(2026, 11, 29, 12, 0))
CURRENT_YEAR = 2026

GEAR = {
    "dct": GearboxClass.DCT_WET,
    "cvt": GearboxClass.CVT,
    "torque_converter": GearboxClass.TORQUE_CONVERTER,
    "hybrid_ecvt": GearboxClass.E_CVT,
}
FUEL_TR = {"benzin": "Benzin", "dizel": "Dizel", "hibrit": "Hibrit", "hafif_hibrit": "Hibrit",
           "elektrik": "Elektrik"}
BODY_TR = {"sedan": "Sedan", "hatchback": "Hatchback", "station_wagon": "Station Wagon", "suv": "SUV",
           "crossover": "Crossover"}
STATUS = {
    "orijinal": PartStatus.ORIGINAL,
    "boyali": PartStatus.PAINTED,
    "lokal_boyali": PartStatus.LOCAL_PAINTED,
    "degisen": PartStatus.REPLACED,
    "sokulup_takilmis": PartStatus.REMOVED_REFITTED,
    "belirtilmemis": PartStatus.UNKNOWN,
}
PART_VALUES = {p.value for p in Part}
SELLER = {"corporate": SellerType.CORPORATE_FIXED, "konsinye": SellerType.CORPORATE_FIXED,
          "private": SellerType.PRIVATE}


@dataclass
class Point:
    """One usable price point with everything the app would compute for it."""

    id: str
    source: str
    family_snap: str
    label: str
    tier_snap: str
    year: int
    km: int | None
    price: int
    in_band: bool
    seller: str                  # corporate | konsinye | private (snapshot loader)
    dealer: str
    city: str | None
    k_csv: int
    tsb_key_snap: str
    tsb_type_snap: str
    listing: Listing
    facts: FactSheet
    match: ModelMatch
    tsb_key_app: str | None
    tsb_type_app: str | None
    k_app: int | None
    k_smoothed: bool
    painted: int = 0             # body panels (bumpers/lights ignored)
    local_painted: int = 0
    replaced: int = 0
    unknown_parts: int = 0
    damage_known: bool = False   # any part status known
    tramer_tl: int | None = None
    extra: dict[str, Any] = field(default_factory=dict)

    @property
    def ratio(self) -> float:
        return self.price / self.k_app if self.k_app else float("nan")

    @property
    def tier(self) -> Tier:
        return self.match.tier if self.match is not None else Tier.P4

    @property
    def batch(self) -> str:
        """Fleet batch proxy: same source + dealer + TSB type + model year."""
        return f"{self.source}|{self.dealer}|{self.tsb_key_app}|{self.year}"


def _load_snapshot_module() -> Any:
    path = REPO / "scripts" / "market" / "analyze_snapshot.py"
    spec = importlib.util.spec_from_file_location("analyze_snapshot_ro", path)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"cannot load {path}")
    mod = importlib.util.module_from_spec(spec)
    sys.modules["analyze_snapshot_ro"] = mod
    spec.loader.exec_module(mod)
    return mod


def load_config() -> tuple[Settings, ModelsFile, CitiesFile, KaskoRatioPriorFile]:
    return (load_settings(CONFIG / "settings.yaml"), load_models(CONFIG / "models.yaml"),
            load_cities(CONFIG / "cities.yaml"), load_kasko_prior(CURRENT_PRIOR))


def _tsb_tables() -> tuple[dict[str, dict[int, int]], dict[tuple[int, int], list[TsbCandidate]]]:
    series: dict[str, dict[int, int]] = {}
    by_brand_year: dict[tuple[int, int], list[TsbCandidate]] = defaultdict(list)
    with TSB_JSONL.open(encoding="utf-8") as fh:
        for line in fh:
            row = json.loads(line)
            values = {int(y): int(v) for y, v in row["values"].items() if v}
            series[row["key"]] = values
            for year, amount in values.items():
                by_brand_year[(row["brand_code"], year)].append(
                    TsbCandidate(brand_code=row["brand_code"], type_code=row["type_code"],
                                 type_name=row["type_name"], amount=amount))
    return series, by_brand_year


def facts_from_car(car: Any) -> tuple[FactSheet, dict[str, int]]:
    damage: dict[Part, DamagePart] = {}
    counts = {"painted": 0, "local": 0, "replaced": 0, "unknown": 0, "known": 0}
    for name, raw_status in (car.parts or {}).items():
        if name not in PART_VALUES:
            continue  # taillights / door panels have no Part in the app
        part = Part(name)
        status = STATUS.get(raw_status, PartStatus.UNKNOWN)
        damage[part] = DamagePart(part=part, status=status)
        body = part not in (Part.FRONT_BUMPER, Part.REAR_BUMPER, Part.HEADLIGHT_LEFT, Part.HEADLIGHT_RIGHT)
        if status is PartStatus.UNKNOWN:
            counts["unknown"] += 1
            continue
        counts["known"] += 1
        if not body:
            continue
        if status is PartStatus.PAINTED:
            counts["painted"] += 1
        elif status is PartStatus.LOCAL_PAINTED:
            counts["local"] += 1
        elif status is PartStatus.REPLACED:
            counts["replaced"] += 1
    tramer = TramerInfo(total_tl=int(car.tramer_tl)) if isinstance(car.tramer_tl, (int, float)) else None
    return FactSheet(damage=damage, tramer=tramer), counts


def build_listing(car: Any, seller: SellerType) -> Listing:
    return Listing(
        source=ListingSource(car.source),
        source_listing_id=car.id.split(":", 1)[1],
        visibility=Visibility.FULL_INVENTORY,
        title=car.title or None,
        make=car.make or None,
        model=car.model or None,
        package_text=car.version or None,
        body=BODY_TR.get(car.body or "", car.body),
        fuel=FUEL_TR.get(car.fuel, car.fuel),
        gearbox_raw=car.gearbox_raw,
        gearbox_class=GEAR.get(car.gearbox, GearboxClass.UNKNOWN),
        model_year=car.year,
        km=car.km,
        city=car.city,
        seller_type=seller,
        price=PriceInfo(raw=str(car.price), status=PriceStatus.NAKIT, amount=car.price, cash=car.price),
    )


def load_points(*, include_unusable: bool = False) -> tuple[list[Point], dict[str, Any]]:
    """All usable price points (snapshot 'usable' flag) with app-faithful listing, match, K, facts."""
    settings, catalog, cities, _ = load_config()
    mod = _load_snapshot_module()
    snap_cities = mod.load_cities(CONFIG / "cities.yaml")
    cars = {}
    for src, loader in (("renew", mod.load_renew), ("toyota", mod.load_toyota), ("otokoc", mod.load_otokoc)):
        for car in loader(SNAP / src / "listings.jsonl", snap_cities):
            cars[car.id] = car
    series, by_brand_year = _tsb_tables()
    stats = {"rows": 0, "usable_snapshot": 0, "no_app_k": 0, "ratio_out_of_range": 0, "k_smoothed": 0,
             "tsb_type_differs": 0, "k_differs_3pct": 0}
    points: list[Point] = []
    with (SNAP / "price_points.csv").open(encoding="utf-8") as fh:
        rows = list(csv.DictReader(fh))
    for row in rows:
        stats["rows"] += 1
        if row["usable"] != "True" and not include_unusable:
            continue
        stats["usable_snapshot"] += 1
        car = cars[row["id"]]
        seller = SELLER.get(car.seller, SellerType.UNKNOWN)
        listing = build_listing(car, seller)
        mm = match_model(listing, catalog, current_year=CURRENT_YEAR)
        family = catalog.family(mm.family_key) if mm.family_key else None
        variant = family.variant(mm.variant_key) if family is not None and mm.variant_key else None
        listing = listing.model_copy(update={"family_key": mm.family_key})
        codes = list(family.tsb_brand_codes) if family is not None and family.tsb_brand_codes else []
        if not codes and row["tsb_key"]:
            codes = [int(row["tsb_key"].split("-")[0])]  # pipeline: brand codes looked up from the make
        cands = [c for code in codes for c in by_brand_year.get((code, car.year), [])]
        tm = match_listing_to_tsb(listing, cands, match=mm, patterns=variant.tsb_type_patterns if variant else None)
        k_app: int | None = None
        smoothed = False
        if tm is not None:
            s = dict(series.get(tm.tsb_key, {}))
            s[car.year] = tm.k
            k_app, smoothed = smooth_k(s, car.year)
            listing = listing.model_copy(update={"tsb_key": tm.tsb_key})
        facts, counts = facts_from_car(car)
        pt = Point(
            id=car.id, source=car.source, family_snap=row["family"], label=row["label"], tier_snap=row["tier"],
            year=int(row["year"]), km=int(row["km"]) if row["km"] else None, price=int(row["price"]),
            in_band=row["in_band"] == "True", seller=car.seller, dealer=row["dealer"], city=car.city,
            k_csv=int(row["kasko"]) if row["kasko"] else 0, tsb_key_snap=row["tsb_key"],
            tsb_type_snap=row["tsb_type"], listing=listing, facts=facts, match=mm,
            tsb_key_app=tm.tsb_key if tm else None, tsb_type_app=tm.type_name if tm else None,
            k_app=k_app, k_smoothed=smoothed, painted=counts["painted"], local_painted=counts["local"],
            replaced=counts["replaced"], unknown_parts=counts["unknown"], damage_known=counts["known"] > 0,
            tramer_tl=int(car.tramer_tl) if isinstance(car.tramer_tl, (int, float)) else None,
            extra={"hidden_min_price": car.hidden_min_price, "damage_basis": car.damage_basis,
                   "distance_km_snapshot": car.distance_km},
        )
        if not k_app:
            stats["no_app_k"] += 1
            continue
        if not 0.4 <= pt.ratio <= 2.0:
            stats["ratio_out_of_range"] += 1
            continue
        stats["k_smoothed"] += int(smoothed)
        stats["tsb_type_differs"] += int(pt.tsb_key_app != pt.tsb_key_snap)
        stats["k_differs_3pct"] += int(pt.k_csv > 0 and abs(k_app / pt.k_csv - 1) > 0.03)
        points.append(pt)
    stats["points"] = len(points)
    return points, stats


def renew_hidden_floor(points: list[Point]) -> list[float]:
    """Renew 'satisfiyatimin' / shown price (hidden dealer floor), plausible values only."""
    out = []
    for p in points:
        hidden = p.extra.get("hidden_min_price")
        if p.source == "renew" and hidden:
            out.append(hidden / p.price)
    return out
