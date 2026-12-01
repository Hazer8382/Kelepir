#!/usr/bin/env python
"""Fit ask/K (kasko) ratio priors from the 2026-11-29 corporate snapshot.

Output: ``kasko_ratio_prior.proposed.yaml`` (exact schema of ``config/kasko_ratio_prior.yaml``,
validated with ``kelepir.config.loader.load_kasko_prior`` + ``fair_value.prior_extensions``) and
``fit_details.json`` (all intermediate numbers).

Method (log scale, y = log(ask / K_app); K_app = the app's own TSB match + year smoothing):

1. Pooled robust (Huber) regression over all usable price points with one fixed effect per
   (prior key x model year) cell: km curve (app ``km_curve_units`` with the candidate
   ``km_segment_factors``), damage counts by the app's damage categories, "no damage data",
   source (Renew / Toyota Plaza / Otokoc) and seller kind (Otokoc private, Renew consignment).
   Batch bootstrap (fleet batch = source + dealer + TSB type + model year) gives 90 % CIs.
2. Every corporate point is moved to the reference car: 100k km, clean (no body work), damage
   data known, average corporate source -> a_i. Batches collapse to their median; a cell value is
   the median of its batch medians (n_eff = number of batches).
3. Hierarchical shrinkage: global trend -> brand group (toyota_hybrid, toyota_petrol, renault,
   fiat, other) -> family (prior key) -> family x year cell. Trends live in PRICE space: the
   family's typical TSB K per model year (median of the app-smoothed K of its TSB types, regexes
   seeded from models.yaml) is added back, and log(ask at 100k / K at the mid model year) is
   linear in age. Years without listings therefore follow "the car is ~x %/year cheaper" instead
   of extrapolating ask/K across facelift breaks and list-price jumps (e.g. Megane 2019-20 vs
   FAZ2 2021+, the 2024 K jump). 'default' (unlisted mix) keeps a plain ask/K trend. A pooled
   offset handles the newest model year (2026). Finally, within a family a newer model year may be
   at most 3 %/year cheaper at equal km (weighted isotonic regression in price space; noisy
   3-listing cells could otherwise invert 2019/2020; the tolerance keeps the ex-fleet effect of
   newer corporate stock that the big cells show). The old research prior of each family enters as
   one weak pseudo-cell (sd 0.08), so families without snapshot data land between their research
   value and their brand group's trend.
4. Per-family km slopes are within-cell estimates shrunk toward the pooled slope.
5. km_segment_factors are chosen by 5-fold batch cross-validation of the app's own prior-only
   fair value (``estimate_fair_value`` with no comps) among a few candidate curves.

Run from the repo root (offline; no network, nothing written outside this folder):
    .\\.venv\\Scripts\\python.exe -I -X utf8 samples/market/calibration/fit_priors.py
"""

from __future__ import annotations

import argparse
import functools
import json
import math
import statistics
import sys
from collections import defaultdict
from collections.abc import Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import numpy as np

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))
sys.dont_write_bytecode = True  # no __pycache__ next to these scripts

import calib_common as cc  # noqa: E402
from kelepir.config.loader import load_kasko_prior  # noqa: E402
from kelepir.config.schemas import KaskoRatioPriorFile, RatioPrior  # noqa: E402
from kelepir.core.enums import Part, PartStatus, SellerType  # noqa: E402
from kelepir.core.models import FactSheet  # noqa: E402
from kelepir.valuation.fair_value import (  # noqa: E402
    estimate_fair_value,
    km_curve_units,
    part_effect,
    prior_extensions,
    resolve_prior,
    subject_from_listing,
)
from kelepir.valuation.tsb import smooth_k  # noqa: E402

@functools.cache
def current_damage_priors() -> Any:
    """Damage priors of the current config file (used to decide when the app applies tramer)."""
    return load_kasko_prior(cc.CURRENT_PRIOR).damage_priors

OUT_YAML = HERE / "kasko_ratio_prior.proposed.yaml"
OUT_JSON = HERE / "fit_details.json"
KNOTS = (50_000, 100_000, 150_000, 200_000)
REF_KM = 100_000
AGE_YEAR = 2026            # age = 2026 - model year (snapshot 2026-11-29)
AGE_CENTER = 3.0
Z90 = 1.2816

# --------------------------------------------------------------------------- proposed structure
# key -> brand group (pooling parent) and the model years written to by_model_year.
GROUPS: dict[str, dict[str, Any]] = {
    # Toyota hybrids
    "corolla_e210_sedan.hybrid_18": {"parent": "toyota_hybrid", "years": (2019, 2026), "label": "Corolla 1.8 Hybrid sedan"},
    "corolla_e210_hb_ts.hybrid_18": {"parent": "toyota_hybrid", "years": (2019, 2026), "label": "Corolla 1.8 Hybrid HB/TS"},
    "chr_ax10.hybrid_18": {"parent": "toyota_hybrid", "years": (2016, 2023), "label": "C-HR 1.8 Hybrid"},
    "auris_e180.hybrid_18": {"parent": "toyota_hybrid", "years": (2013, 2018), "label": "Auris 1.8 Hybrid"},
    # Toyota petrol automatics
    "corolla_e210_sedan.mds_16": {"parent": "toyota_petrol", "years": (2019, 2020), "label": "Corolla 1.6 Multidrive S (E210)"},
    "corolla_e210_sedan.mds_15": {"parent": "toyota_petrol", "years": (2021, 2026), "label": "Corolla 1.5 Multidrive S"},
    "corolla_e170_sedan": {"parent": "toyota_petrol", "years": (2013, 2018), "label": "Corolla E170 1.6 MDS"},
    "auris_e180.mds_16": {"parent": "toyota_petrol", "years": (2013, 2018), "label": "Auris 1.6 MDS"},
    "yaris_xp130": {"parent": "toyota_petrol", "years": (2012, 2020), "label": "Yaris (XP130)"},
    # Renault / Dacia
    "megane4_sedan.tce13_edc": {"parent": "renault", "years": (2019, 2026), "label": "Megane 4 1.3 TCe EDC"},
    "megane4_sedan.bluedci15_edc": {"parent": "renault", "years": (2019, 2026), "label": "Megane 4 1.5 Blue dCi EDC"},
    "megane4_sedan.dci15_edc": {"parent": "renault", "years": (2016, 2019), "label": "Megane 4 1.5 dCi EDC"},
    "megane4_sedan.tce12_edc": {"parent": "renault", "years": (2016, 2019), "label": "Megane 4 1.2 TCe EDC"},
    "megane4_hb": {"parent": "renault", "years": (2016, 2020), "label": "Megane 4 HB"},
    "clio5_hb.xtronic_10": {"parent": "renault", "years": (2020, 2026), "label": "Clio 5 1.0 TCe X-Tronic"},
    "clio5_hb.tce13_edc": {"parent": "renault", "years": (2019, 2020), "label": "Clio 5 1.3 TCe EDC"},
    "captur_mk2": {"parent": "renault", "years": (2020, 2026), "label": "Captur 2 1.3 TCe EDC"},
    "taliant_10tce_xtronic": {"parent": "renault", "years": (2021, 2026), "label": "Taliant 1.0 X-Tronic (yeni)"},
    "sandero3_10tce_cvt": {"parent": "renault", "years": (2021, 2026), "label": "Sandero 3 1.0 CVT (yeni)"},
    # Fiat
    "egea.mjet16_130_dct": {"parent": "fiat", "years": (2021, 2026), "label": "Egea 1.6 Multijet 130 DCT"},
    "egea.mjet16_120_dct": {"parent": "fiat", "years": (2015, 2020), "label": "Egea 1.6 Multijet 120 DCT"},
    "egea.etorq16_at6": {"parent": "fiat", "years": (2015, 2019), "label": "Egea 1.6 E-torQ AT6"},
    "egea.t4_15_hybrid": {"parent": "fiat", "years": (2022, 2026), "label": "Egea 1.5 Hybrid"},
    "egea_cross": {"parent": "fiat", "years": (2021, 2026), "label": "Egea Cross"},
    # other listed families
    "vitara_ly": {"parent": "other", "years": (2015, 2019), "label": "Vitara"},
    "bayon": {"parent": "other", "years": (2021, 2026), "label": "Bayon"},
    "i20_bc3_14_mpi": {"parent": "other", "years": (2020, 2026), "label": "i20 1.4 MPI AT (yeni)"},
    "focus_4_at": {"parent": "other", "years": (2018, 2026), "label": "Focus 4 otomatik (yeni)"},
}
DEFAULT_YEARS = (2012, 2026)
NEW_KEYS = ("taliant_10tce_xtronic", "sandero3_10tce_cvt", "i20_bc3_14_mpi", "focus_4_at")
# Mixture keys (kept for schema compatibility; unreachable with today's models.yaml family keys).
MIXTURES: dict[str, list[str]] = {
    "corolla_e210_sedan": ["corolla_e210_sedan.hybrid_18", "corolla_e210_sedan.mds_16", "corolla_e210_sedan.mds_15"],
    "megane4_sedan": ["megane4_sedan.tce13_edc", "megane4_sedan.bluedci15_edc", "megane4_sedan.dci15_edc",
                      "megane4_sedan.tce12_edc"],
    "clio5_hb": ["clio5_hb.xtronic_10", "clio5_hb.tce13_edc"],
    "egea": ["egea.mjet16_130_dct", "egea.mjet16_120_dct", "egea.etorq16_at6", "egea.t4_15_hybrid"],
}
FAMILY_ORDER = [
    "corolla_e210_sedan", "corolla_e210_sedan.hybrid_18", "corolla_e210_sedan.mds_16", "corolla_e210_sedan.mds_15",
    "corolla_e210_hb_ts.hybrid_18", "corolla_e170_sedan", "auris_e180.hybrid_18", "auris_e180.mds_16",
    "chr_ax10.hybrid_18", "yaris_xp130",
    "megane4_sedan", "megane4_sedan.tce13_edc", "megane4_sedan.bluedci15_edc", "megane4_sedan.dci15_edc",
    "megane4_sedan.tce12_edc", "megane4_hb", "clio5_hb", "clio5_hb.xtronic_10", "clio5_hb.tce13_edc", "captur_mk2",
    "taliant_10tce_xtronic", "sandero3_10tce_cvt",
    "egea", "egea.mjet16_130_dct", "egea.mjet16_120_dct", "egea.etorq16_at6", "egea.t4_15_hybrid", "egea_cross",
    "vitara_ly", "bayon", "i20_bc3_14_mpi", "focus_4_at",
]
SECTION_BEFORE = {
    "corolla_e210_sedan": "Toyota",
    "megane4_sedan": "Renault / Dacia",
    "egea": "Fiat (TOFAŞ)",
    "vitara_ly": "diğer",
}

# extensions.match (first match wins). Changes vs config: Corolla hybrid sedan/HB-TS up to 2026
# (facelift years had data), Captur 2 and Egea 1.5 Hybrid up to 2026, four new families.
RULES: list[dict[str, Any]] = [
    {"key": "corolla_e210_hb_ts.hybrid_18", "make": ["Toyota"], "model": ["Corolla"], "all": ["hybrid"],
     "any": ["hb", "ts", "wagon"], "none": ["cross"], "years": {"min": 2019, "max": 2026}},
    {"key": "corolla_e210_sedan.hybrid_18", "make": ["Toyota"], "model": ["Corolla"], "all": ["hybrid"],
     "none": ["cross"], "years": {"min": 2019, "max": 2026}},
    {"key": "corolla_e210_sedan.mds_16", "make": ["Toyota"], "model": ["Corolla"], "all": ["1.6"], "none": ["cross"],
     "years": {"min": 2019, "max": 2020}},
    {"key": "corolla_e210_sedan.mds_15", "make": ["Toyota"], "model": ["Corolla"], "all": ["1.5"], "none": ["cross"],
     "years": {"min": 2021, "max": 2026}},
    {"key": "corolla_e170_sedan", "make": ["Toyota"], "model": ["Corolla"], "none": ["cross", "hybrid", "hb"],
     "years": {"min": 2013, "max": 2018}},
    {"key": "auris_e180.hybrid_18", "make": ["Toyota"], "model": ["Auris"], "all": ["hybrid"]},
    {"key": "auris_e180.mds_16", "make": ["Toyota"], "model": ["Auris"]},
    {"key": "chr_ax10.hybrid_18", "make": ["Toyota"], "model": ["C-HR"], "years": {"min": 2016, "max": 2023}},
    {"key": "yaris_xp130", "make": ["Toyota"], "model": ["Yaris"], "years": {"min": 2014, "max": 2020}},
    {"key": "megane4_hb", "make": ["Renault"], "model": ["Megane"], "any": ["hb"], "years": {"min": 2016, "max": 2020}},
    {"key": "megane4_sedan.tce13_edc", "make": ["Renault"], "model": ["Megane"], "all": ["1.3"],
     "years": {"min": 2019, "max": 2026}},
    {"key": "megane4_sedan.bluedci15_edc", "make": ["Renault"], "model": ["Megane"], "any": ["Blue dCi"],
     "years": {"min": 2019, "max": 2026}},
    {"key": "megane4_sedan.dci15_edc", "make": ["Renault"], "model": ["Megane"], "any": ["dCi", "diesel"],
     "years": {"min": 2016, "max": 2019}},
    {"key": "megane4_sedan.tce12_edc", "make": ["Renault"], "model": ["Megane"], "all": ["1.2"],
     "years": {"min": 2016, "max": 2019}},
    {"key": "clio5_hb.tce13_edc", "make": ["Renault"], "model": ["Clio"], "all": ["1.3"], "years": {"min": 2019, "max": 2020}},
    {"key": "clio5_hb.xtronic_10", "make": ["Renault"], "model": ["Clio"], "any": ["1.0", "X-Tronic"],
     "years": {"min": 2020, "max": 2026}},
    {"key": "captur_mk2", "make": ["Renault"], "model": ["Captur"], "years": {"min": 2020, "max": 2026}},
    {"key": "taliant_10tce_xtronic", "make": ["Renault"], "model": ["Taliant"], "years": {"min": 2021, "max": 2026}},
    {"key": "sandero3_10tce_cvt", "make": ["Dacia"], "model": ["Sandero"], "years": {"min": 2021, "max": 2026}},
    {"key": "egea_cross", "make": ["Fiat"], "model": ["Egea"], "any": ["cross"]},
    {"key": "egea.t4_15_hybrid", "make": ["Fiat"], "model": ["Egea"], "any": ["hybrid", "MHEV", "1.5"],
     "years": {"min": 2022, "max": 2026}},
    {"key": "egea.etorq16_at6", "make": ["Fiat"], "model": ["Egea"], "any": ["E-Torq", "petrol"],
     "years": {"min": 2015, "max": 2019}},
    {"key": "egea.mjet16_130_dct", "make": ["Fiat"], "model": ["Egea"], "years": {"min": 2021, "max": 2026}},
    {"key": "egea.mjet16_120_dct", "make": ["Fiat"], "model": ["Egea"], "years": {"min": 2015, "max": 2020}},
    {"key": "vitara_ly", "make": ["Suzuki"], "model": ["Vitara"], "years": {"min": 2015, "max": 2019}},
    {"key": "bayon", "make": ["Hyundai"], "model": ["Bayon"]},
    {"key": "i20_bc3_14_mpi", "make": ["Hyundai"], "model": ["i20"], "all": ["1.4"], "years": {"min": 2020, "max": 2026}},
    {"key": "focus_4_at", "make": ["Ford"], "model": ["Focus"], "years": {"min": 2018, "max": 2026}},
]

KM_FACTOR_CANDIDATES: dict[str, tuple[float, ...]] = {
    "mevcut": (1.0, 1.0, 0.6, 0.4, 0.25),
    "orta": (1.0, 1.0, 0.85, 0.7, 0.5),
    "hafif": (1.0, 1.0, 1.0, 0.8, 0.6),
    "dogrusal": (1.0, 1.0, 1.0, 1.0, 1.0),
}

# Hyper-parameters (log scale). Documented in fit_details.json and CALIBRATION.md.
HYPER = {
    "tau_parent_level": 0.08, "tau_parent_slope": 0.02,     # brand group around the global trend
    "tau_group_level": 0.06, "tau_group_slope": 0.015,      # family around its brand group
    "tau_research": 0.08,                                   # old research prior as one pseudo-cell
    "tau_km_slope": 0.004,                                  # family km slope around the pooled slope
    "tau_cell_floor": 0.02, "sigma_batch_floor": 0.03,
    "sigma_channel": 0.06,   # corporate-ask calibration applied to private/gallery asks (extra spread)
    "sigma_prior_floor": 0.07,  # p10-p90 of a prior-only estimate never narrower than about +-9 %
    "max_newer_cheaper_per_year": 0.03,  # isotonic tolerance (log price per newer model year)
    "research_prior_private": -0.075, "research_prior_private_sd": 0.05,
}

_BOLT_ON = frozenset({Part.HOOD, Part.TRUNK_LID, Part.FRONT_LEFT_FENDER, Part.FRONT_RIGHT_FENDER,
                      Part.FRONT_LEFT_DOOR, Part.FRONT_RIGHT_DOOR, Part.REAR_LEFT_DOOR, Part.REAR_RIGHT_DOOR})
_REAR_Q = frozenset({Part.REAR_LEFT_FENDER, Part.REAR_RIGHT_FENDER})
_IGNORED = frozenset({Part.FRONT_BUMPER, Part.REAR_BUMPER, Part.HEADLIGHT_LEFT, Part.HEADLIGHT_RIGHT, Part.WINDSHIELD})
_PAINT = frozenset({PartStatus.PAINTED, PartStatus.PUTTY, PartStatus.STRAIGHTENED})
_REPLACE = frozenset({PartStatus.REPLACED, PartStatus.WELDED})
DAMAGE_COLS = ["painted", "local", "painted_rq", "local_rq", "replaced_bolt", "replaced_other", "roof"]
COEF_NAMES = ["km_units", *DAMAGE_COLS, "tramer_app", "dmg_unknown", "src_toyota", "src_otokoc", "private",
              "konsinye"]


# =========================================================================== helpers


def damage_counts(facts: FactSheet) -> dict[str, int]:
    """Counts by the app's damage-prior categories (fair_value.part_effect)."""
    out = dict.fromkeys(DAMAGE_COLS, 0)
    for part, dp in facts.damage.items():
        part = Part(part)
        st = dp.status
        if part in _IGNORED or st in (PartStatus.ORIGINAL, PartStatus.UNKNOWN, PartStatus.PDR,
                                      PartStatus.REMOVED_REFITTED):
            continue
        if part is Part.ROOF:
            out["roof"] += 1
        elif part in _REAR_Q:
            if st is PartStatus.LOCAL_PAINTED:
                out["local_rq"] += 1
            elif st in _PAINT:
                out["painted_rq"] += 1
            elif st in _REPLACE:
                out["replaced_other"] += 1
        elif st is PartStatus.LOCAL_PAINTED:
            out["local"] += 1
        elif st in _PAINT:
            out["painted"] += 1
        elif st in _REPLACE:
            out["replaced_bolt" if part in _BOLT_ON else "replaced_other"] += 1
    return out


def tramer_share(p: cc.Point, priors: Any) -> float:
    """The app's tramer deduction (fair_value.damage_adjustment): only when no part has work."""
    if p.facts.tramer is None or not p.k_app:
        return 0.0
    for part, dp in p.facts.damage.items():
        if part_effect(Part(part), dp.status, priors)[0] < 0:
            return 0.0
    total = p.facts.tramer.known_total
    return min(0.05, 0.5 * total / p.k_app) if total else 0.0


def age_of(year: int) -> float:
    return float(AGE_YEAR - year)


def huber(X: np.ndarray, y: np.ndarray, *, c: float = 1.345, iters: int = 60,
          w0: np.ndarray | None = None) -> tuple[np.ndarray, float]:
    """Huber IRLS; returns (beta, robust residual scale)."""
    base_w = np.ones(len(y)) if w0 is None else w0
    sw = np.sqrt(base_w)
    beta = np.linalg.lstsq(X * sw[:, None], y * sw, rcond=None)[0]
    for _ in range(iters):
        r = y - X @ beta
        s = 1.4826 * float(np.median(np.abs(r - np.median(r)))) or 1e-6
        u = np.abs(r / s)
        w = base_w * np.where(u <= c, 1.0, c / np.maximum(u, 1e-12))
        sw = np.sqrt(w)
        new = np.linalg.lstsq(X * sw[:, None], y * sw, rcond=None)[0]
        if float(np.max(np.abs(new - beta))) < 1e-9:
            beta = new
            break
        beta = new
    r = y - X @ beta
    return beta, 1.4826 * float(np.median(np.abs(r - np.median(r))))


def skeleton_prior(current: KaskoRatioPriorFile) -> KaskoRatioPriorFile:
    """Proposed key structure with placeholder numbers (only for prior-key resolution)."""
    ph = {"ratio_p50": 0.9, "ratio_low": 0.8, "ratio_high": 1.0, "source": "placeholder"}
    data = current.model_dump(mode="json")
    data["families"] = {k: dict(ph) for k in FAMILY_ORDER}
    data["extensions"] = {**data.get("extensions", {}), "match": RULES}
    return KaskoRatioPriorFile.model_validate(data)


def assign_keys(points: Sequence[cc.Point], prior: KaskoRatioPriorFile) -> None:
    ext = prior_extensions(prior)
    for p in points:
        _, key = resolve_prior(prior, subject_from_listing(p.listing, p.match.variant_key), ext)
        p.extra["key"] = key


def parent_of(key: str) -> str:
    return GROUPS[key]["parent"] if key in GROUPS else "default"


def km_of(p: cc.Point) -> float:
    if p.km is not None:
        return float(p.km)
    return float(max(0.5, AGE_YEAR - p.year + 0.5) * 17_000)


# =========================================================================== fit


@dataclass
class FitResult:
    factors: tuple[float, ...]
    coef: dict[str, float]
    coef_ci: dict[str, tuple[float, float]]
    sigma_point: float
    groups: dict[str, dict[str, Any]] = field(default_factory=dict)
    parents: dict[str, dict[str, Any]] = field(default_factory=dict)
    global_trend: tuple[float, float] = (0.0, 0.0)
    age0_offset: float = 0.0
    hyper: dict[str, float] = field(default_factory=dict)
    seller: dict[str, Any] = field(default_factory=dict)
    damage: dict[str, Any] = field(default_factory=dict)
    n_points: int = 0
    n_batches: int = 0


def _design(points: Sequence[cc.Point], factors: Sequence[float]) -> tuple[np.ndarray, list[tuple[str, int]]]:
    cells = sorted({(p.extra["key"], p.year) for p in points})
    cidx = {c: i for i, c in enumerate(cells)}
    X = np.zeros((len(points), len(cells) + len(COEF_NAMES)))
    for i, p in enumerate(points):
        X[i, cidx[(p.extra["key"], p.year)]] = 1.0
        d = damage_counts(p.facts)
        row = [km_curve_units(REF_KM, km_of(p), KNOTS, factors), *[d[c] for c in DAMAGE_COLS],
               tramer_share(p, current_damage_priors()),
               0.0 if p.damage_known else 1.0, 1.0 if p.source == "toyota" else 0.0,
               1.0 if p.source == "otokoc" else 0.0, 1.0 if p.seller == "private" else 0.0,
               1.0 if p.seller == "konsinye" else 0.0]
        X[i, len(cells):] = row
    return X, cells


def pooled_regression(points: Sequence[cc.Point], factors: Sequence[float], *, boot: int = 200,
                      seed: int = 7) -> tuple[dict[str, float], dict[str, tuple[float, float]], float]:
    X, cells = _design(points, factors)
    y = np.array([math.log(p.ratio) for p in points])
    beta, scale = huber(X, y)
    nc = len(cells)
    coef = {n: float(b) for n, b in zip(COEF_NAMES, beta[nc:])}
    ci: dict[str, tuple[float, float]] = {}
    if boot:
        rng = np.random.default_rng(seed)
        by_batch: dict[str, list[int]] = defaultdict(list)
        for i, p in enumerate(points):
            by_batch[p.batch].append(i)
        keys = sorted(by_batch)
        draws = []
        for _ in range(boot):
            pick = rng.integers(0, len(keys), len(keys))
            idx = [i for b in pick for i in by_batch[keys[b]]]
            Xb, yb = X[idx], y[idx]
            keep = Xb[:, :nc].sum(axis=0) > 0
            Xk = np.hstack([Xb[:, :nc][:, keep], Xb[:, nc:]])
            bb, _ = huber(Xk, yb, iters=25)
            draws.append(bb[int(keep.sum()):])
        arr = np.array(draws)
        lo, hi = np.percentile(arr, 5, axis=0), np.percentile(arr, 95, axis=0)
        ci = {n: (float(a), float(b)) for n, a, b in zip(COEF_NAMES, lo, hi)}
    return coef, ci, scale


def _penalized_trend(cells: list[tuple[float, float, float]], prior_theta: np.ndarray,
                     prior_prec: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """WLS of value on (1, x) with a Gaussian prior. cells = (x, value, variance)."""
    A = prior_prec.copy()
    b = prior_prec @ prior_theta
    for xv, val, var in cells:
        x = np.array([1.0, xv])
        A += np.outer(x, x) / var
        b += x * val / var
    cov = np.linalg.inv(A)
    return cov @ b, cov


# --------------------------------------------------------------------------- TSB K profile per family
# Regexes on TSB 'Tip Adı' (case-insensitive), seeded from models.yaml tsb_type_patterns and widened to
# the years each prior key covers (facelift names, automatic-only types). Used only to learn how a
# family's typical K moves across model years (generation/facelift breaks, list-price jumps).
TSB_PATTERNS: dict[str, tuple[tuple[int, ...], tuple[str, ...]]] = {
    "corolla_e210_sedan.hybrid_18": ((144,), (r"^corolla 1\.8 hybrid\b", r"^corolla hybrid 1\.8\b")),
    "corolla_e210_hb_ts.hybrid_18": ((144,), (r"^corolla (hb|touring sports|ts)\b.*1\.8 hybrid",)),
    "chr_ax10.hybrid_18": ((144,), (r"^c-?hr 1\.8 hybrid",)),
    "auris_e180.hybrid_18": ((144,), (r"^auris (ts )?1\.8 hybrid",)),
    "corolla_e210_sedan.mds_16": ((144,), (r"^corolla 1\.6\b.*(multi|muldi)\s?d",)),
    "corolla_e210_sedan.mds_15": ((144,), (r"^corolla 1\.5\b.*(multi|muldi)\s?d",)),
    "corolla_e170_sedan": ((144,), (r"^corolla 1\.6\b.*(multi|muldi)\s?d", r"^corolla sedan 1\.6\b.*\bov\b")),
    "auris_e180.mds_16": ((144,), (r"^auris (ts )?.*1\.6\b.*(multi|muldi)\s?d",)),
    "yaris_xp130": ((144,), (r"^yaris\b(?!.*cross).*(multidrive|multi drive|\bmds\b|hybrid)",)),
    "megane4_sedan.tce13_edc": ((122, 123), (r"^megane sedan\b.*1\.3 tce edc",)),
    "megane4_sedan.bluedci15_edc": ((122,), (r"^megane sedan\b.*1\.5 ?blue ?dci edc",)),
    "megane4_sedan.dci15_edc": ((122, 123), (r"^megane sedan\b.*1\.5 dci edc",)),
    "megane4_sedan.tce12_edc": ((122, 123), (r"^megane sedan\b.*1\.2 tce edc",)),
    "megane4_hb": ((122, 123), (r"^megane hb\b.*\bedc\b",)),
    "clio5_hb.xtronic_10": ((122,), (r"^clio\b.*1\.0 tce x-?tronic",)),
    "clio5_hb.tce13_edc": ((122,), (r"^clio\b.*1\.3 tce edc",)),
    "captur_mk2": ((122, 123), (r"^captur\b.*1\.3 tce",)),
    "taliant_10tce_xtronic": ((122, 123), (r"^taliant\b.*x-?tronic",)),
    "sandero3_10tce_cvt": ((445,), (r"^sandero\b.*\b(cvt|x-?tronic)\b",)),
    "egea.mjet16_130_dct": ((100,), (r"^egea (sedan|hb|hatchback)\b.*1\.6 m\.?jet 130 ?dct",)),
    "egea.mjet16_120_dct": ((100,), (r"^egea\b.*1\.6 (m\.?jet|multijet|\.jet) 120 dct",)),
    "egea.etorq16_at6": ((100,), (r"^egea\b.*1\.6 e-?torq\b.*\bat6?\b",)),
    "egea.t4_15_hybrid": ((100,), (r"^egea (sedan|hb|hatchback)\b.*1\.5 t4",)),
    "egea_cross": ((100,), (r"^egea cross\b.*(1\.6 m\.?jet 130 ?dct|1\.5 t4)",)),
    "vitara_ly": ((130,), (r"^vitara\b.*\bat\b",)),
    "bayon": ((177,), (r"^bayon\b.*\b(at|dct)\b",)),
    "i20_bc3_14_mpi": ((177,), (r"^i20\b.*1\.4 mpi.*\b(6at|ov|at)\b",)),
    "focus_4_at": ((53,), (r"^focus\b(?!.*c-max).*\b(at|8at|6at|ov|powershift)\b",)),
}
# valuation_market.json: TSB step between consecutive model years, priority models median 5.0 %
YEAR_K_STEP = 0.05


@functools.cache
def k_profiles() -> dict[str, dict[str, Any]]:
    """Per prior key: a chained TSB K index across model years (log) + matched type counts.

    Year-to-year step = median log change of the SAME types present in both years (removes trim-mix
    changes); at a generation/facelift break without common types, the difference of the median
    levels. All K values pass through the app's ``smooth_k`` first (what the app will use).
    """
    import re

    rows = [json.loads(line) for line in cc.TSB_JSONL.open(encoding="utf-8")]
    out: dict[str, dict[str, Any]] = {}
    for key, (codes, pats) in TSB_PATTERNS.items():
        rx = [re.compile(p, re.IGNORECASE) for p in pats]
        per_type: list[dict[int, float]] = []
        for r in rows:
            if r["brand_code"] not in codes or not any(x.search(r["type_name"]) for x in rx):
                continue
            series = {int(y): int(v) for y, v in r["values"].items() if v}
            smoothed = {y: math.log(k) for y in series if (k := smooth_k(series, y)[0])}
            if smoothed:
                per_type.append(smoothed)
        years = sorted({y for t in per_type for y in t})
        index: dict[int, float] = {}
        if years:
            index[years[0]] = 0.0
            for a, b in zip(years, years[1:]):
                common = [t[b] - t[a] for t in per_type if a in t and b in t]
                if common:
                    step = statistics.median(common)
                else:
                    step = (statistics.median(t[b] for t in per_type if b in t)
                            - statistics.median(t[a] for t in per_type if a in t))
                index[b] = index[a] + step   # a gap year is bridged by the same types/levels
        out[key] = {"log_k": index, "types": {y: sum(1 for t in per_type if y in t) for y in years}}
    return out


def kappa_of(key: str, years: Sequence[int]) -> dict[int, float]:
    """Family K profile relative to its mid model year (log). Gaps: nearest year with a 5 %/year step;
    no TSB types at all (or 'default', a mix of families): a plain 5 %/year profile."""
    mid = (years[0] + years[-1]) // 2
    prof = k_profiles().get(key, {"log_k": {}})["log_k"] if key != "default" else {}
    if key == "default":
        return {y: 0.0 for y in years}
    full: dict[int, float] = {}
    for y in years:
        if y in prof:
            full[y] = prof[y]
        elif prof:
            near = min(prof, key=lambda z: (abs(z - y), z))
            full[y] = prof[near] + YEAR_K_STEP * (y - near)
        else:
            full[y] = YEAR_K_STEP * (y - mid)
    ref = full[mid]
    return {y: v - ref for y, v in full.items()}


def fit(points: Sequence[cc.Point], current: KaskoRatioPriorFile, *, factors: Sequence[float],
        boot: int = 200, settings: Any = None) -> FitResult:
    """Fit on the given points (keys must already be assigned with :func:`assign_keys`)."""
    factors = tuple(factors)
    pts = [p for p in points if math.isfinite(p.ratio)]
    coef, ci, scale = pooled_regression(pts, factors, boot=boot)
    res = FitResult(factors=factors, coef=coef, coef_ci=ci, sigma_point=scale, hyper=dict(HYPER),
                    n_points=len(pts), n_batches=len({p.batch for p in pts}))
    src_mean = (0.0 + coef["src_toyota"] + coef["src_otokoc"]) / 3.0
    beta = coef["km_units"]

    corp = [p for p in pts if p.seller == "corporate"]

    def adjusted(p: cc.Point, slope: float) -> float:
        d = damage_counts(p.facts)
        val = math.log(p.ratio) - slope * km_curve_units(REF_KM, km_of(p), KNOTS, factors)
        val -= sum(coef[c] * d[c] for c in DAMAGE_COLS)
        val -= coef["tramer_app"] * tramer_share(p, current_damage_priors())
        if not p.damage_known:
            val -= coef["dmg_unknown"]
        src = coef["src_toyota"] if p.source == "toyota" else coef["src_otokoc"] if p.source == "otokoc" else 0.0
        return val - (src - src_mean)

    # ---- per-family km slope (within-cell), shrunk toward the pooled slope
    by_key: dict[str, list[cc.Point]] = defaultdict(list)
    for p in corp:
        by_key[p.extra["key"]].append(p)
    slopes: dict[str, dict[str, float]] = {}
    for key, ps in by_key.items():
        cells: dict[int, list[cc.Point]] = defaultdict(list)
        for p in ps:
            cells[p.year].append(p)
        xs, ys = [], []
        for cps in cells.values():
            if len(cps) < 2:
                continue
            u = [km_curve_units(REF_KM, km_of(p), KNOTS, factors) for p in cps]
            v = [adjusted(p, 0.0) for p in cps]
            mu, mv = statistics.fmean(u), statistics.fmean(v)
            xs.extend(x - mu for x in u)
            ys.extend(w - mv for w in v)
        sxx = sum(x * x for x in xs)
        if len(xs) >= 10 and sxx > 1e-9:
            bk, sk = huber(np.array(xs)[:, None], np.array(ys))
            b_hat = float(bk[0])
            se = max(sk, 1e-3) / math.sqrt(sxx)
            w = HYPER["tau_km_slope"] ** 2 / (HYPER["tau_km_slope"] ** 2 + se ** 2)
            slopes[key] = {"beta_hat": b_hat, "se": se, "weight": w, "beta": beta + w * (b_hat - beta), "n": len(xs)}
        else:
            slopes[key] = {"beta_hat": float("nan"), "se": float("nan"), "weight": 0.0, "beta": beta, "n": len(xs)}

    # ---- cell values from batch medians
    cell_batches: dict[tuple[str, int], dict[str, list[float]]] = defaultdict(lambda: defaultdict(list))
    for p in corp:
        key = p.extra["key"]
        cell_batches[(key, p.year)][p.batch].append(adjusted(p, slopes[key]["beta"]))
    cell_stats: dict[tuple[str, int], dict[str, Any]] = {}
    devs: list[float] = []
    for ck, batches in cell_batches.items():
        meds = [statistics.median(v) for v in batches.values()]
        m = statistics.median(meds)
        cell_stats[ck] = {"m": m, "n_b": len(meds), "n": sum(len(v) for v in batches.values())}
        if len(meds) >= 3:
            devs.extend(abs(x - m) for x in meds)
    sigma_b = max(HYPER["sigma_batch_floor"], 1.4826 * statistics.median(devs) * 1.1) if devs else 0.06

    def var_of(n_b: int, tau_c: float) -> float:
        return tau_c ** 2 + sigma_b ** 2 / n_b

    # ---- price-space trends. For family g and model year y: kappa = log(typical K_y / K_mid) from the
    # TSB table, v = m + kappa = log(100k-km clean ask / K_mid) is linear in age (price falls with age),
    # x = mid - y (years older than the family's mid model year). Ratio-space trend = a + b*x - kappa.
    keys_all = sorted({*GROUPS, "default"})
    span: dict[str, list[int]] = {}
    for key in keys_all:
        yr = GROUPS[key]["years"] if key in GROUPS else DEFAULT_YEARS
        data_years = [y for (k, y) in cell_stats if k == key]
        lo, hi = min([yr[0], *data_years]), max([yr[1], *data_years])
        span[key] = list(range(lo, hi + 1))
    mids = {key: ((GROUPS[key]["years"] if key in GROUPS else DEFAULT_YEARS)[0]
                  + (GROUPS[key]["years"] if key in GROUPS else DEFAULT_YEARS)[1]) // 2 for key in keys_all}
    kap = {key: kappa_of(key, span[key]) for key in keys_all}
    # kappa must be relative to the same mid year used for x
    kap = {key: {y: v - kap[key].get(mids[key], 0.0) for y, v in kap[key].items()} for key in keys_all}

    tau_c = 0.03
    for _ in range(3):
        fam_cells = [(float(mids[k] - y), s["m"] + kap[k][y], var_of(s["n_b"], tau_c))
                     for (k, y), s in cell_stats.items() if y < AGE_YEAR and k != "default"]
        theta_g, _ = _penalized_trend(fam_cells, np.zeros(2), np.diag([1e-6, 1e-6]))
        parents, groups = _hier(cell_stats, theta_g, tau_c, sigma_b, current, slopes, kap, mids)
        resid, noise = [], []
        for (k, y), s in cell_stats.items():
            if s["n_b"] >= 3 and y < AGE_YEAR:
                t = groups[k]["theta"]
                resid.append((s["m"] - (t[0] + t[1] * (mids[k] - y) - kap[k][y])) ** 2)
                noise.append(sigma_b ** 2 / s["n_b"])
        if resid:
            tau_c = max(HYPER["tau_cell_floor"], math.sqrt(max(0.0, statistics.fmean(resid) - statistics.fmean(noise))))
    res.global_trend = (float(theta_g[0]), float(theta_g[1]))

    # ---- newest model year (age 0) offset, pooled
    offs, wts = [], []
    for (k, y), s in cell_stats.items():
        if y == AGE_YEAR:
            t = groups[k]["theta"]
            offs.append(s["m"] - (t[0] + t[1] * (mids[k] - y) - kap[k][y]))
            wts.append(s["n_b"])
    age0 = _weighted_median(offs, wts) if offs else -0.10
    res.age0_offset = age0

    # ---- final per-group by_model_year with cell-level shrinkage
    for key, g in groups.items():
        t = g["theta"]
        years = GROUPS[key]["years"] if key in GROUPS else DEFAULT_YEARS
        by_year: dict[int, dict[str, float]] = {}
        for y in range(years[0], years[1] + 1):
            xv = float(mids[key] - y)
            trend = t[0] + t[1] * xv - kap[key][y] + (age0 if y == AGE_YEAR else 0.0)
            x = np.array([1.0, xv])
            se_trend = math.sqrt(float(x @ g["cov"] @ x))
            s = cell_stats.get((key, y))
            if s is not None:
                v = sigma_b ** 2 / s["n_b"]
                w = tau_c ** 2 / (tau_c ** 2 + v)
                val = trend + w * (s["m"] - trend)
                se = math.sqrt((1 - w) ** 2 * se_trend ** 2 + w ** 2 * v + (1 - w) * w * tau_c ** 2)
                by_year[y] = {"log": val, "se": se, "trend": trend, "cell": s["m"], "n": s["n"], "n_b": s["n_b"],
                              "w": w, "kappa": kap[key][y]}
            else:
                by_year[y] = {"log": trend, "se": math.sqrt(se_trend ** 2 + tau_c ** 2), "trend": trend,
                              "cell": None, "n": 0, "n_b": 0, "w": 0.0, "kappa": kap[key][y]}
        # A newer model year of the same family is not much cheaper at equal km: weighted isotonic
        # regression of the price-space values (log ratio + kappa) over model years, tolerating up to
        # HYPER['max_newer_cheaper_per_year'] per year (newer corporate stock is more ex-fleet, which the
        # data shows). 'default' is a mix of families without a K profile, so it is left alone.
        if key != "default":
            ys = sorted(by_year)
            tol = HYPER["max_newer_cheaper_per_year"]
            vals = [by_year[y]["log"] + kap[key][y] + tol * (y - ys[0]) for y in ys]
            wts = [1.0 / max(by_year[y]["se"], 1e-3) ** 2 for y in ys]
            iso = _isotonic_increasing(vals, wts)
            for y, before, after in zip(ys, vals, iso):
                if abs(after - before) > 1e-9:
                    by_year[y]["log_before_isotonic"] = by_year[y]["log"]
                    by_year[y]["log"] = after - tol * (y - ys[0]) - kap[key][y]
        g["by_year"] = by_year
        g["years"] = years
        g["mid"] = mids[key]
        g["tsb_types"] = k_profiles().get(key, {}).get("types", {})
    # within-cell spread per group (batch level), shrunk toward the pooled value
    for key, g in groups.items():
        devs_k = []
        for (k, y), batches in cell_batches.items():
            if k != key or len(batches) < 2:
                continue
            meds = [statistics.median(v) for v in batches.values()]
            m = statistics.median(meds)
            devs_k.extend(abs(x - m) for x in meds)
        n = len(devs_k)
        s_k = 1.4826 * statistics.median(devs_k) * 1.1 if n >= 4 else sigma_b
        g["sigma_within"] = (n * s_k + 8 * sigma_b) / (n + 8)
    res.groups = groups
    res.parents = parents
    res.hyper.update({"sigma_batch": sigma_b, "tau_cell": tau_c})
    res.seller = seller_offsets(coef, ci)
    res.damage = damage_priors(coef, ci, current, pts)
    return res


def _isotonic_increasing(values: Sequence[float], weights: Sequence[float]) -> list[float]:
    """Weighted least-squares non-decreasing fit (pool-adjacent-violators)."""
    blocks: list[list[float]] = []  # [weighted mean, total weight, count]
    for v, w in zip(values, weights):
        blocks.append([v, w, 1])
        while len(blocks) >= 2 and blocks[-2][0] > blocks[-1][0]:
            v2, w2, c2 = blocks.pop()
            v1, w1, c1 = blocks.pop()
            blocks.append([(v1 * w1 + v2 * w2) / (w1 + w2), w1 + w2, c1 + c2])
    out: list[float] = []
    for mean, _w, count in blocks:
        out.extend([mean] * int(count))
    return out


def _weighted_median(values: Sequence[float], weights: Sequence[float]) -> float:
    pairs = sorted(zip(values, weights))
    total = sum(w for _, w in pairs)
    acc = 0.0
    for v, w in pairs:
        acc += w
        if acc >= total / 2:
            return v
    return pairs[-1][0]


def _research_log_ratio(current: KaskoRatioPriorFile, key: str) -> tuple[int, float] | None:
    """Old prior at 100k km for the family's central model year (gallery = dealer level)."""
    entry = current.families.get(key) if key != "default" else current.default
    if entry is None:
        return None
    years = GROUPS[key]["years"] if key in GROUPS else DEFAULT_YEARS
    mid = (years[0] + years[1]) // 2
    base = entry.by_model_year.get(mid, entry.ratio_p50)
    return mid, math.log(base)


def _hier(cell_stats: dict[tuple[str, int], dict[str, Any]], theta_global: np.ndarray, tau_c: float,
          sigma_b: float, current: KaskoRatioPriorFile, slopes: dict[str, dict[str, float]],
          kap: dict[str, dict[int, float]], mids: dict[str, int],
          ) -> tuple[dict[str, dict[str, Any]], dict[str, dict[str, Any]]]:
    """Price-space trends v = a + b * (mid - year): global -> brand group -> family (Gaussian priors).

    'default' (a mix of unlisted families, no K profile) gets its own unpenalised trend.
    """
    keys = sorted({*GROUPS, "default"})
    parent_names = sorted({parent_of(k) for k in keys})
    prec_p = np.diag([1 / HYPER["tau_parent_level"] ** 2, 1 / HYPER["tau_parent_slope"] ** 2])
    prec_g = np.diag([1 / HYPER["tau_group_level"] ** 2, 1 / HYPER["tau_group_slope"] ** 2])
    flat = np.diag([1e-6, 1e-6])

    def var_of(n_b: int) -> float:
        return tau_c ** 2 + sigma_b ** 2 / n_b

    def v_cells(pred: Any, extra_var: float = 0.0) -> list[tuple[float, float, float]]:
        return [(float(mids[k] - y), s["m"] + kap[k][y], var_of(s["n_b"]) + extra_var)
                for (k, y), s in cell_stats.items() if pred(k) and y < AGE_YEAR]

    parents: dict[str, dict[str, Any]] = {}
    for par in parent_names:
        # cells of different families are not exchangeable: add the family-level variance
        member_cells = v_cells(lambda k, par=par: parent_of(k) == par, HYPER["tau_group_level"] ** 2)
        prior_prec = flat if par == "default" else prec_p
        theta, cov = _penalized_trend(member_cells, theta_global, prior_prec)
        parents[par] = {"theta": theta, "cov": cov, "n_cells": len(member_cells)}
    groups: dict[str, dict[str, Any]] = {}
    for key in keys:
        par = parents[parent_of(key)]
        own = v_cells(lambda k, key=key: k == key)
        research = _research_log_ratio(current, key)
        cells = list(own)
        if research is not None:  # research value is the ratio at the family's mid year (x = 0, kappa = 0)
            cells.append((0.0, research[1], HYPER["tau_research"] ** 2))
        theta, cov = _penalized_trend(cells, par["theta"], flat if key == "default" else prec_g)
        groups[key] = {"theta": theta, "cov": cov, "parent": parent_of(key), "n_cells": len(own),
                       "n_points": sum(s["n"] for (k, y), s in cell_stats.items() if k == key),
                       "n_batches": sum(s["n_b"] for (k, y), s in cell_stats.items() if k == key),
                       "research": research, "km": slopes.get(key, {"beta": None})}
    return parents, groups


def seller_offsets(coef: dict[str, float], ci: dict[str, tuple[float, float]]) -> dict[str, Any]:
    """Private offset: precision-weighted research prior + snapshot estimate; proposal rounded."""
    est = coef["private"]
    lo, hi = ci.get("private", (est - 0.05, est + 0.05))
    se = max((hi - lo) / (2 * 1.645), 0.01)
    rp, rsd = HYPER["research_prior_private"], HYPER["research_prior_private_sd"]
    post = (est / se ** 2 + rp / rsd ** 2) / (1 / se ** 2 + 1 / rsd ** 2)
    post_sd = math.sqrt(1 / (1 / se ** 2 + 1 / rsd ** 2))
    # Proposal: the posterior rounded to 0.01 and capped to [-0.03, 0] - one platform (Otokoc) and
    # ~36 private asks are too little to claim private asks sit above corporate asks.
    proposal = float(min(0.0, max(-0.03, round(post, 2)))) + 0.0   # + 0.0 turns -0.0 into 0.0
    return {
        "snapshot_private_log": est, "snapshot_private_ci90": [lo, hi], "snapshot_private_se": se,
        "snapshot_konsinye_log": coef["konsinye"], "snapshot_konsinye_ci90": list(ci.get("konsinye", (math.nan,) * 2)),
        "research_prior": rp, "research_prior_sd": rsd, "posterior": post, "posterior_sd": post_sd,
        "proposed": {"corporate_fixed": 0.0, "gallery": 0.0, "private": proposal,
                     "unknown": round(proposal / 2, 3) + 0.0},
    }


def damage_priors(coef: dict[str, float], ci: dict[str, tuple[float, float]], current: KaskoRatioPriorFile,
                  pts: Sequence[cc.Point]) -> dict[str, Any]:
    """Data-based damage priors (fractions) where the batch-bootstrap CI is tight enough."""
    counts = {c: sum(damage_counts(p.facts)[c] for p in pts) for c in DAMAGE_COLS}
    cur = current.damage_priors

    def usable(name: str, min_obs: int = 30, max_half_ci: float = 0.015) -> bool:
        if name not in ci:          # no bootstrap (cross-validation folds): counts only
            return counts[name] >= min_obs
        lo, hi = ci[name]
        return counts[name] >= min_obs and (hi - lo) / 2 <= max_half_ci

    def frac(name: str) -> float:
        return math.exp(coef[name]) - 1.0

    out: dict[str, Any] = {"counts": counts, "estimates": {n: frac(n) for n in DAMAGE_COLS},
                           "ci90": {n: [math.exp(ci[n][0]) - 1, math.exp(ci[n][1]) - 1] for n in DAMAGE_COLS if n in ci}}
    painted = list(cur.painted_bolt_on)
    if usable("painted") and frac("painted") < 0:
        mid = round(frac("painted") * 200) / 200          # nearest 0.005
        painted = [round(mid + 0.005, 3), round(mid - 0.005, 3)]
    replaced = list(cur.replaced_bolt_on)
    if usable("replaced_bolt") and frac("replaced_bolt") < 0:
        mid = round(frac("replaced_bolt") * 200) / 200
        replaced = [round(mid + 0.0075, 4), round(mid - 0.0075, 4)]
    rq = cur.painted_rear_quarter
    if usable("painted_rq", min_obs=20, max_half_ci=0.02) and frac("painted_rq") < 0:
        rq = round(frac("painted_rq") * 200) / 200
    out["proposed"] = {"painted_bolt_on": painted, "replaced_bolt_on": replaced, "painted_rear_quarter": rq,
                       "roof_work": list(cur.roof_work)}
    return out


# =========================================================================== proposed file


def family_numbers(res: FitResult, key: str) -> dict[str, Any]:
    g = res.groups[key]
    by_year = {y: math.exp(v["log"]) for y, v in g["by_year"].items()}
    years = g["years"]
    mid = (years[0] + years[1]) // 2
    base = by_year[mid]
    beta = g["km"]["beta"] if g["km"].get("beta") is not None else res.coef["km_units"]
    slope = beta * base
    se_mid = g["by_year"][mid]["se"]
    sigma = max(HYPER["sigma_prior_floor"],
                math.sqrt(g["sigma_within"] ** 2 + se_mid ** 2 + HYPER["sigma_channel"] ** 2))
    return {"ratio_p50": base, "ratio_low": base * math.exp(-Z90 * sigma), "ratio_high": base * math.exp(Z90 * sigma),
            "km_slope_per_10k": min(-0.005, slope), "by_model_year": by_year, "sigma": sigma, "beta_log": beta}


def mixture_numbers(res: FitResult, members: list[str]) -> dict[str, Any]:
    nums = {m: family_numbers(res, m) for m in members}
    weights = {m: 1.0 + res.groups[m]["n_batches"] for m in members}
    years = sorted({y for m in members for y in nums[m]["by_model_year"]})
    by_year = {}
    for y in years:
        have = [m for m in members if y in nums[m]["by_model_year"]]
        tot = sum(weights[m] for m in have)
        by_year[y] = math.exp(sum(weights[m] * math.log(nums[m]["by_model_year"][y]) for m in have) / tot)
    tot = sum(weights.values())
    base = math.exp(sum(weights[m] * math.log(nums[m]["ratio_p50"]) for m in members) / tot)
    sigma = max(n["sigma"] for n in nums.values())
    slope = sum(weights[m] * nums[m]["km_slope_per_10k"] for m in members) / tot
    return {"ratio_p50": base, "ratio_low": base * math.exp(-Z90 * sigma), "ratio_high": base * math.exp(Z90 * sigma),
            "km_slope_per_10k": slope, "by_model_year": by_year, "sigma": sigma}


def build_prior_dict(res: FitResult, current: KaskoRatioPriorFile) -> dict[str, Any]:
    families: dict[str, dict[str, Any]] = {}
    for key in FAMILY_ORDER:
        nums = mixture_numbers(res, MIXTURES[key]) if key in MIXTURES else family_numbers(res, key)
        families[key] = _ratio_entry(nums, source=source_text(res, key))
    default = _ratio_entry(family_numbers(res, "default"), source=source_text(res, "default"))
    default["reference_km"] = REF_KM
    default["prior_weight"] = 8
    damage = res.damage["proposed"]
    seller = res.seller["proposed"]
    ext = dict(current.extensions)
    ext["km_segment_factors"] = list(res.factors)
    ext["typical_km_per_year"] = int(ext.get("typical_km_per_year", 17_000))
    ext["match"] = RULES
    return {"version": 1, "default": default, "families": families,
            "damage_priors": {"painted_bolt_on": damage["painted_bolt_on"],
                              "replaced_bolt_on": damage["replaced_bolt_on"],
                              "painted_rear_quarter": damage["painted_rear_quarter"],
                              "roof_work": damage["roof_work"]},
            "seller_offsets": seller, "extensions": ext}


def _ratio_entry(nums: dict[str, Any], *, source: str) -> dict[str, Any]:
    p50 = round(nums["ratio_p50"], 3)
    return {
        "ratio_p50": p50,
        "ratio_low": min(p50, round(nums["ratio_low"], 3)),
        "ratio_high": max(p50, round(nums["ratio_high"], 3)),
        "km_slope_per_10k": round(nums["km_slope_per_10k"], 4),
        "by_model_year": {int(y): round(v, 3) for y, v in sorted(nums["by_model_year"].items())},
        "source": source,
    }


def source_text(res: FitResult, key: str) -> str:
    if key in MIXTURES:
        return ("aşağıdaki varyantların ağırlıklı karışımı (yalnız varyant bilinmezse, models.yaml "
                "family_key_aliases yedeğiyle kullanılır)")
    g = res.groups[key]
    cells = {y: v for y, v in g["by_year"].items() if v["n_b"] > 0}
    parent = g["parent"]
    if not cells:
        res_txt = ""
        if g["research"] is not None:
            res_txt = f"; eski araştırma önseli {math.exp(g['research'][1]):.2f} zayıf gözlem olarak katıldı"
        return (f"2026-11-29 kurumsal anlık görüntüde ilan yok: '{parent}' grubu yıl eğrisi{res_txt}; "
                f"teyitsiz, emsal biriktikçe güncelle")
    parts = []
    for y, v in sorted(cells.items()):
        parts.append(f"{y} n={v['n']}/{v['n_b']} parti {math.exp(v['cell']):.2f}")
    n = sum(v["n"] for v in cells.values())
    nb = sum(v["n_b"] for v in cells.values())
    return (f"2026-11-29 kurumsal anlık görüntü (Renew/Toyota Plaza/Otokoç, K = uygulamanın TSB eşleşmesi + yıl "
            f"yumuşatması 202611R3): {n} ilan / {nb} parti, 100 bin km + temiz + ortalama kurumsal satıcıya "
            f"çekilmiş hücre medyanları: {'; '.join(parts)}; '{parent}' grubuna büzüldü (calibration/fit_details.json)")


def yaml_text(prior: dict[str, Any], res: FitResult) -> str:
    """Hand-written YAML (keeps the config file's layout and Turkish comments)."""
    seller = res.seller
    dmg = res.damage
    lines = [
        "# Kelepir Radar — ilan fiyatı / TSB kasko değeri (K) önsel oranları. Sahibi: B (valuation).",
        "# Şema: kelepir.config.schemas.KaskoRatioPriorFile (+ extensions: src/kelepir/valuation/fair_value.py)",
        "#",
        "# KALİBRASYON ÖNERİSİ (2026-11-29): samples/market/calibration/fit_priors.py üretti; ayrıntı ve",
        "# geri test: samples/market/calibration/CALIBRATION.md, fit_details.json, backtest_summary.json.",
        f"# Veri: {res.n_points} ilan / {res.n_batches} parti (Renew + Toyota Xchange + Otokoç taramasından",
        "# model listesi + gerçek otomatik + LPG'siz, fiyatı ve iyi TSB eşleşmesi olanlar; 41'i bireysel/konsinye),",
        "# K = uygulamanın kendi TSB eşleşmesi + yıl yumuşatması (202611R3).",
        "#",
        "# ratio_p50   : 100.000 km'deki (reference_km) temiz, ortalama kurumsal ilan fiyatı / K (aile yıl",
        "#               aralığının orta model yılı; diğer yıllar by_model_year'da)",
        "# ratio_low/high: ilanların yaklaşık %10–%90 aralığı (kurumsal yayılım + önsel belirsizliği +",
        "#               kurumsal fiyattan bireysel/galeri ilanına aktarım payı)",
        "# km_slope_per_10k: her 10 bin km için K cinsinden değişim; segment katsayıları",
        f"#               extensions.km_segment_factors ({', '.join(str(f) for f in res.factors)}) — 5 katlı",
        "#               çapraz doğrulamayla seçildi (eski 0.6/0.4/0.25 yüksek km'li araca fazla değer biçiyordu)",
        "# by_model_year: model yılı başına ratio_p50; veri az/yoksa aile -> marka grubu eğrisine büzülür.",
        "#               Eğri fiyat uzayında: ailenin TSB K'sinin yıllara göre seyri (makyaj/liste fiyatı",
        "#               sıçramaları) kullanılır, ilan/K doğrusal uzatılmaz",
        "# prior_weight: önselin 'sanal emsal' sayısı; 8 emsalde veri ile önsel yarı yarıya",
        "#",
        "# Anahtarlar: \"<aile>.<varyant>\" veya models.yaml aile anahtarı. extensions.match kuralları",
        "# marka/model/motor kelimeleriyle doğru önseli bulur (ilk eşleşen).",
        "",
        "version: 1",
        "",
        "default:   # listede olmayan aileler (anlık görüntüde 'diğer' ve Dikkat grubu ilanları)",
    ]
    lines += _entry_lines(prior["default"], indent="  ", include_ref=True)
    lines += ["", "families:"]
    for key in FAMILY_ORDER:
        if key in SECTION_BEFORE:
            title = SECTION_BEFORE[key]
            lines.append(f"  # {'-' * (66 - len(title))} {title}")
        tag = "   # YENİ aile (anlık görüntüde yeterli veri)" if key in NEW_KEYS else ""
        lines.append(f"  {key}:{tag}")
        lines += _entry_lines(prior["families"][key], indent="    ")
    dp = prior["damage_priors"]
    est = dmg["estimates"]
    ci = dmg["ci90"]
    lines += [
        "",
        "damage_priors:   # sabit hasar etkileri (değerin oranı); kurumsal ilanlardan tahmin edildi",
        f"  # tahmin (parça başı, 90% GA): boyalı {est['painted']:+.3f} [{ci['painted'][0]:+.3f}, {ci['painted'][1]:+.3f}],"
        f" değişen {est['replaced_bolt']:+.3f} [{ci['replaced_bolt'][0]:+.3f}, {ci['replaced_bolt'][1]:+.3f}],",
        f"  # arka çamurluk boyalı {est['painted_rq']:+.3f} [{ci['painted_rq'][0]:+.3f}, {ci['painted_rq'][1]:+.3f}],"
        f" lokal boyalı {est['local']:+.3f}; tavan için veri yok (eski değer)",
        f"  painted_bolt_on: [{dp['painted_bolt_on'][0]}, {dp['painted_bolt_on'][1]}]",
        f"  replaced_bolt_on: [{dp['replaced_bolt_on'][0]}, {dp['replaced_bolt_on'][1]}]",
        f"  painted_rear_quarter: {dp['painted_rear_quarter']}",
        f"  roof_work: [{dp['roof_work'][0]}, {dp['roof_work'][1]}]",
        "",
        "seller_offsets:  # ilan fiyatı düzeyi farkı (pazarlık payı ayrı: settings.valuation.negotiation)",
        f"  # anlık görüntü: Otokoç'taki bireysel ilanlar kurumsala göre {seller['snapshot_private_log']:+.3f}"
        f" [{seller['snapshot_private_ci90'][0]:+.3f}, {seller['snapshot_private_ci90'][1]:+.3f}] (log, n=36);",
        f"  # araştırma (teyitsiz) {seller['research_prior']:+.3f}; birleşik {seller['posterior']:+.3f};"
        " öneri 0 ile -0,03 arasına sınırlandı",
    ]
    for st in ("corporate_fixed", "gallery", "private", "unknown"):
        lines.append(f"  {st}: {prior['seller_offsets'][st]}")
    ext = prior["extensions"]
    lines += [
        "",
        "extensions:",
        f"  km_segment_factors: [{', '.join(str(f) for f in ext['km_segment_factors'])}]"
        "   # 0-50k, 50-100k, 100-150k, 150-200k, 200k+",
        f"  typical_km_per_year: {ext['typical_km_per_year']}                       # km bilinmiyorsa: yaş x yıllık km",
        "  match:   # ilk eşleşen kural kazanır; kelimeler Türkçe katlama + yazım birleştirme ile aranır",
    ]
    section = {"corolla_e210_hb_ts.hybrid_18": "Toyota", "megane4_hb": "Renault / Dacia", "egea_cross": "Fiat",
               "vitara_ly": "diğer"}
    for rule in ext["match"]:
        if rule["key"] in section:
            lines.append(f"    # {section[rule['key']]}")
        lines.append("    - " + _flow(rule))
    for key, value in ext.items():
        if key in ("km_segment_factors", "typical_km_per_year", "match"):
            continue
        lines.append(f"  {key}: {json.dumps(value, ensure_ascii=False)}")
    return "\n".join(lines) + "\n"


def _q(word: str) -> str:
    needs = any(ch in word for ch in ":#{}[],&*?|<>=!%@`'\"") or word.replace(".", "").isdigit() or word.strip() != word
    return json.dumps(word, ensure_ascii=False) if needs else word


def _flow(rule: dict[str, Any]) -> str:
    bits = [f"key: {rule['key']}"]
    for name in ("make", "model", "all", "any", "none"):
        if name in rule:
            bits.append(f"{name}: [{', '.join(_q(w) for w in rule[name])}]")
    if "years" in rule:
        ys = rule["years"]
        inner = ", ".join(f"{k}: {v}" for k, v in ys.items())
        bits.append(f"years: {{{inner}}}")
    return "{" + ", ".join(bits) + "}"


def _entry_lines(entry: dict[str, Any], *, indent: str, include_ref: bool = False) -> list[str]:
    out = [
        f"{indent}ratio_p50: {entry['ratio_p50']}",
        f"{indent}ratio_low: {entry['ratio_low']}",
        f"{indent}ratio_high: {entry['ratio_high']}",
        f"{indent}km_slope_per_10k: {entry['km_slope_per_10k']}",
    ]
    if include_ref:
        out.append(f"{indent}reference_km: {entry.get('reference_km', REF_KM)}")
        out.append(f"{indent}prior_weight: {entry.get('prior_weight', 8)}")
    items = list(entry["by_model_year"].items())
    chunks = [items[i:i + 8] for i in range(0, len(items), 8)]
    body = (",\n" + indent + " " * 16).join(", ".join(f"{y}: {v}" for y, v in chunk) for chunk in chunks)
    out.append(f"{indent}by_model_year: {{{body}}}")
    out.append(f"{indent}source: {json.dumps(entry['source'], ensure_ascii=False)}")
    return out


def to_prior_file(prior_dict: dict[str, Any]) -> KaskoRatioPriorFile:
    prior = KaskoRatioPriorFile.model_validate(prior_dict)
    prior_extensions(prior)
    return prior


# =========================================================================== cross-validation


def cv_score(points: Sequence[cc.Point], current: KaskoRatioPriorFile, settings: Any, factors: Sequence[float],
             *, folds: int = 5, seed: int = 11) -> dict[str, Any]:
    """5-fold batch CV of the app's prior-only fair value (corporate points only)."""
    corp = [p for p in points if p.seller == "corporate"]
    batches = sorted({p.batch for p in corp})
    rng = np.random.default_rng(seed)
    order = rng.permutation(len(batches))
    fold_of = {batches[i]: int(k % folds) for k, i in enumerate(order)}
    errs: list[float] = []
    errs_hi: list[float] = []
    for f in range(folds):
        train = [p for p in corp if fold_of[p.batch] != f]
        test = [p for p in corp if fold_of[p.batch] == f]
        res = fit(train, current, factors=factors, boot=0)
        prior = to_prior_file(build_prior_dict(res, current))
        for p in test:
            fv = estimate_fair_value(p.listing, p.facts, [], k=p.k_app, prior=prior, settings=settings,
                                     row_level=False, variant_key=p.match.variant_key, as_of=cc.AS_OF)
            if fv is None:
                continue
            e = math.log(fv.p50 / p.price)
            errs.append(e)
            if (p.km or 0) >= 120_000:
                errs_hi.append(e)
    return {"n": len(errs), "mae_log": statistics.fmean(abs(e) for e in errs),
            "median_abs_log": statistics.median(abs(e) for e in errs), "bias_log": statistics.median(errs),
            "n_km120": len(errs_hi), "mae_log_km120": statistics.fmean(abs(e) for e in errs_hi) if errs_hi else None,
            "bias_log_km120": statistics.median(errs_hi) if errs_hi else None}


# =========================================================================== main


def run(*, factor_name: str | None = None, cv: bool = True, boot: int = 200) -> tuple[FitResult, dict[str, Any], dict]:
    settings, _catalog, _cities, current = cc.load_config()
    points, stats = cc.load_points()
    skel = skeleton_prior(current)
    assign_keys(points, skel)
    cv_table: dict[str, Any] = {}
    if factor_name is None:
        if cv:
            for name, fac in KM_FACTOR_CANDIDATES.items():
                cv_table[name] = {"factors": list(fac), **cv_score(points, current, settings, fac)}
                print(f"CV {name:9} {fac}: MAE(log) {cv_table[name]['mae_log']:.4f}  "
                      f">=120k MAE {cv_table[name]['mae_log_km120']:.4f} bias {cv_table[name]['bias_log_km120']:+.4f}",
                      flush=True)
            # accuracy first (at 0.01 % resolution: smaller differences are noise), then the
            # smallest bias above 120k km (the high-km end decides many budget cars)
            factor_name = min(cv_table, key=lambda n: (round(cv_table[n]["mae_log"], 4),
                                                       abs(cv_table[n]["bias_log_km120"] or 0.0)))
        else:
            factor_name = "dogrusal"
    factors = KM_FACTOR_CANDIDATES[factor_name]
    res = fit(points, current, factors=factors, boot=boot)
    prior_dict = build_prior_dict(res, current)
    details = {"stats": stats, "chosen_km_factors": {"name": factor_name, "factors": list(factors)}, "cv": cv_table}
    return res, prior_dict, details


def fit_details_json(res: FitResult, details: dict[str, Any]) -> dict[str, Any]:
    def g_json(key: str, g: dict[str, Any]) -> dict[str, Any]:
        return {
            "parent": g["parent"], "n_points": g["n_points"], "n_batches": g["n_batches"], "n_cells": g["n_cells"],
            "trend_log": [float(g["theta"][0]), float(g["theta"][1])],
            "research_log_ratio": g["research"], "sigma_within": g["sigma_within"],
            "km": {k: (None if isinstance(v, float) and math.isnan(v) else v) for k, v in g["km"].items()},
            "by_year": {str(y): {k: (round(v, 5) if isinstance(v, float) else v) for k, v in d.items()}
                        for y, d in g["by_year"].items()},
        }

    return {
        "generated_by": "samples/market/calibration/fit_priors.py",
        "snapshot": "2026-11-29",
        **details,
        "n_points": res.n_points, "n_batches": res.n_batches,
        "pooled_coefficients_log": res.coef,
        "pooled_ci90_log": res.coef_ci,
        "sigma_point_log": res.sigma_point,
        "global_trend_log": list(res.global_trend), "age0_offset_log": res.age0_offset,
        "hyper": res.hyper,
        "seller": res.seller,
        "damage": res.damage,
        "parents": {k: {"trend_log": [float(v["theta"][0]), float(v["theta"][1])], "n_cells": v["n_cells"]}
                    for k, v in res.parents.items()},
        "groups": {k: g_json(k, g) for k, g in sorted(res.groups.items())},
    }


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--factors", choices=sorted(KM_FACTOR_CANDIDATES), default=None,
                    help="skip the CV selection and use these km segment factors")
    ap.add_argument("--no-cv", action="store_true")
    ap.add_argument("--boot", type=int, default=200)
    args = ap.parse_args(argv)
    res, prior_dict, details = run(factor_name=args.factors, cv=not args.no_cv, boot=args.boot)
    text = yaml_text(prior_dict, res)
    OUT_YAML.write_text(text, encoding="utf-8")
    prior = load_kasko_prior(OUT_YAML)                 # the app's own loader + schema
    prior_extensions(prior)
    assert prior.model_dump() == to_prior_file(prior_dict).model_dump(), "YAML text and fitted numbers differ"
    OUT_JSON.write_text(json.dumps(fit_details_json(res, details), ensure_ascii=False, indent=1, default=float),
                        encoding="utf-8")
    print(f"wrote {OUT_YAML.relative_to(cc.REPO)} ({len(prior.families)} families) and {OUT_JSON.relative_to(cc.REPO)}")
    print("pooled (log):", {k: round(v, 4) for k, v in res.coef.items()})
    print("seller:", res.seller["proposed"], "damage:", res.damage["proposed"])
    return 0


if __name__ == "__main__":
    sys.exit(main())
