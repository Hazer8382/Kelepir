#!/usr/bin/env python
"""Offline backtest: the app's fair value with the current vs the proposed kasko ratio priors.

For every usable 2026-11-29 price point the app's own code is run (no copy of the maths):
``kelepir.valuation.fair_value.estimate_fair_value`` with the app's listing, model match, TSB K
(``tsb_match`` + ``smooth_k``) and the listing's damage facts (detail evaluation), exactly as the
pipeline calls it. Prior files are constructed in memory from:

* ``mevcut``  config/kasko_ratio_prior.yaml (read only),
* ``oneri``   samples/market/calibration/kasko_ratio_prior.proposed.yaml,
* ``oneri_eski_hasar``  the proposal with the current damage_priors (isolates that change).

Scenarios: ``prior`` = no comps (what a new listing gets today: method tsb_prior), ``emsal`` =
leave-one-out comps from the same models.yaml family and model year +-1 (what the app does once
corporate sources fill the DB). Classes follow rules.decision row 10 / thresholds: pahalı r > +2 %,
ucuz r <= tier threshold (detail table, made stricter by distance to Konya), uygun otherwise.
Out-of-sample: 5-fold batch cross-validation of the whole fit (fit_priors.fit) for the proposal.

Outputs (this folder): backtest_rows.csv, backtest_summary.json; Markdown tables on stdout.
Run from the repo root:
    .\\.venv\\Scripts\\python.exe -I -X utf8 samples/market/calibration/backtest.py
"""

from __future__ import annotations

import csv
import json
import math
import statistics
import sys
from collections import Counter, defaultdict
from collections.abc import Sequence
from pathlib import Path
from typing import Any

import numpy as np

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))
sys.dont_write_bytecode = True  # no __pycache__ next to these scripts

import calib_common as cc  # noqa: E402
import fit_priors as fp  # noqa: E402
from kelepir.config.loader import load_kasko_prior  # noqa: E402
from kelepir.config.schemas import KaskoRatioPriorFile  # noqa: E402
from kelepir.core.enums import (  # noqa: E402
    Channel,
    GearboxClass,
    ListingSource,
    Part,
    PartStatus,
    PriceStatus,
    SellerType,
    Tier,
    Visibility,
)
from kelepir.core.models import DamagePart, FactSheet, Listing, PriceInfo, TramerInfo, TramerRecord  # noqa: E402
from kelepir.valuation.distance import city_distance  # noqa: E402
from kelepir.valuation.fair_value import (  # noqa: E402
    Comp,
    effective_threshold,
    estimate_fair_value,
    prior_extensions,
    resolve_prior,
    subject_from_listing,
)
from kelepir.valuation.tsb import smooth_k  # noqa: E402

OUT_ROWS = HERE / "backtest_rows.csv"
OUT_SUMMARY = HERE / "backtest_summary.json"
PROPOSED = HERE / "kasko_ratio_prior.proposed.yaml"
CLASSES = ("ucuz", "uygun", "pahalı")
PRIORITY = [
    "corolla_e210_sedan.hybrid_18", "corolla_e210_sedan.mds_16", "corolla_e210_sedan.mds_15", "chr_ax10.hybrid_18",
    "corolla_e170_sedan", "yaris_xp130", "megane4_sedan.tce13_edc", "megane4_sedan.bluedci15_edc",
    "clio5_hb.xtronic_10", "clio5_hb.tce13_edc", "captur_mk2", "egea.mjet16_130_dct", "egea.mjet16_120_dct",
    "egea_cross", "bayon", "i20_bc3_14_mpi", "taliant_10tce_xtronic", "sandero3_10tce_cvt", "focus_4_at", "default",
]


def variants(current: KaskoRatioPriorFile, proposed: KaskoRatioPriorFile) -> dict[str, KaskoRatioPriorFile]:
    mixed = proposed.model_dump(mode="json")
    mixed["damage_priors"] = current.damage_priors.model_dump(mode="json")
    return {"mevcut": current, "oneri": proposed, "oneri_eski_hasar": KaskoRatioPriorFile.model_validate(mixed)}


def classify(r: float, thr: float | None) -> str:
    if r > 0.02:
        return "pahalı"
    if thr is not None and r <= thr:
        return "ucuz"
    return "uygun"


def threshold(p: cc.Point, settings: Any, cities: Any) -> tuple[float | None, float | None, float]:
    km, pp = city_distance(p.city, cities, settings)
    tier = p.tier
    if tier is Tier.X:
        return None, km, pp
    return effective_threshold(tier, row_level=False, distance_pp=pp, settings=settings), km, pp


def comps_for(p: cc.Point, pool: dict[str, list[cc.Point]]) -> list[Comp]:
    """What fair_value.load_comps would return from the corporate rows (leave-one-out)."""
    fam = p.listing.family_key
    if not fam:
        return []
    out = []
    for q in pool.get(fam, []):
        if q.id == p.id or abs(q.year - p.year) > 1:
            continue
        lst = q.listing
        text = " ".join(str(v) for v in (lst.make, lst.model, lst.body, lst.package_text, lst.engine_text, lst.title)
                        if v)
        out.append(Comp(
            listing_id=abs(hash(q.id)) % 10**9, family_key=fam, model_year=q.year, km=q.km, price_cash=q.price,
            k=q.k_app, seller_type=lst.seller_type, channel=Channel.CORPORATE, observed_at=cc.AS_OF, row_level=False,
            batch_key=(f"{q.source}|{q.tsb_key_app}|{q.year}|" if lst.seller_type is SellerType.CORPORATE_FIXED else None),
            make=lst.make, text=text, fuel=lst.fuel, tsb_key=q.tsb_key_app,
        ))
    return out


def evaluate(points: Sequence[cc.Point], priors: dict[str, KaskoRatioPriorFile], settings: Any, cities: Any,
             proposed_keys: dict[str, str]) -> list[dict[str, Any]]:
    pool: dict[str, list[cc.Point]] = defaultdict(list)
    for p in points:
        if p.listing.family_key:
            pool[p.listing.family_key].append(p)
    rows = []
    for p in points:
        thr, km_dist, pp = threshold(p, settings, cities)
        row: dict[str, Any] = {
            "id": p.id, "source": p.source, "seller": p.seller, "family_snapshot": p.family_snap,
            "key": proposed_keys[p.id], "year": p.year, "km": p.km, "price": p.price, "k_app": p.k_app,
            "in_band": p.in_band, "tier": p.tier.value, "distance_km": km_dist, "distance_pp": pp, "threshold": thr,
            "painted": p.painted, "replaced": p.replaced, "damage_known": p.damage_known,
        }
        comps = comps_for(p, pool)
        row["n_comps"] = len(comps)
        for name, prior in priors.items():
            ext = prior_extensions(prior)
            _, used = resolve_prior(prior, subject_from_listing(p.listing, p.match.variant_key), ext)
            row[f"key_{name}"] = used
            for scen, cps in (("prior", []), ("emsal", comps)):
                fv = estimate_fair_value(p.listing, p.facts, cps, k=p.k_app, prior=prior, settings=settings,
                                         row_level=False, variant_key=p.match.variant_key, as_of=cc.AS_OF)
                r = p.price / fv.p50 - 1.0
                row[f"p50_{name}_{scen}"] = fv.p50
                row[f"r_{name}_{scen}"] = round(r, 4)
                row[f"class_{name}_{scen}"] = classify(r, thr)
                if scen == "emsal":
                    row[f"n_{name}_emsal"] = fv.n
        rows.append(row)
    return rows


def metrics(rows: Sequence[dict[str, Any]], name: str, scen: str) -> dict[str, Any]:
    errs = [r[f"p50_{name}_{scen}"] / r["price"] - 1.0 for r in rows]
    if not errs:
        return {"n": 0}
    return {"n": len(errs), "mape": statistics.fmean(abs(e) for e in errs), "median_err": statistics.median(errs),
            "within10": sum(abs(e) <= 0.10 for e in errs) / len(errs)}


def flips(rows: Sequence[dict[str, Any]], a: str, b: str, scen: str) -> dict[str, Any]:
    table = Counter((r[f"class_{a}_{scen}"], r[f"class_{b}_{scen}"]) for r in rows)
    return {"matrix": {f"{x}->{y}": table.get((x, y), 0) for x in CLASSES for y in CLASSES},
            "changed": sum(n for (x, y), n in table.items() if x != y), "n": len(rows),
            "before": dict(Counter(r[f"class_{a}_{scen}"] for r in rows)),
            "after": dict(Counter(r[f"class_{b}_{scen}"] for r in rows))}


# --------------------------------------------------------------------------- demo case (docs/demo.md 2a)


def demo_listing(settings: Any) -> tuple[Listing, int]:
    """2020 Corolla 1.8 Hybrid Dream, 148,000 km, 1,199,000 TL, Konya, 'Kimden: Sahibinden'."""
    listing = Listing(
        source=ListingSource.USER, source_listing_id="demo-2a", visibility=Visibility.USER_SUBMITTED,
        title="SAHİBİNDEN TEMİZ 2020 COROLLA 1.8 HYBRID DREAM", make="Toyota", model="Corolla",
        package_text="1.8 Hybrid Dream", body="Sedan", fuel="Hibrit", gearbox_raw="Otomatik",
        gearbox_class=GearboxClass.E_CVT, model_year=2020, km=148_000, city="Konya", seller_type=SellerType.PRIVATE,
        family_key="corolla_e210_sedan_hybrid",
        price=PriceInfo(raw="1.199.000 TL", status=PriceStatus.NAKIT, amount=1_199_000, cash=1_199_000),
    )
    return listing, 1_499_955  # docs/demo.md: "Kasko değeri (TSB): 1.499.955 TL" (144-1282, 202611R3)


def demo_case(priors: dict[str, KaskoRatioPriorFile], settings: Any, cities: Any) -> dict[str, Any]:
    listing, k = demo_listing(settings)
    tramer = TramerInfo(records=[TramerRecord(amount_tl=14_500, year=2023)])
    stage1 = FactSheet(tramer=tramer)
    stage2 = FactSheet(tramer=tramer, damage={
        Part.HOOD: DamagePart(part=Part.HOOD, status=PartStatus.ORIGINAL),
        Part.ROOF: DamagePart(part=Part.ROOF, status=PartStatus.ORIGINAL),
        Part.FRONT_LEFT_DOOR: DamagePart(part=Part.FRONT_LEFT_DOOR, status=PartStatus.PAINTED),
        Part.REAR_LEFT_DOOR: DamagePart(part=Part.REAR_LEFT_DOOR, status=PartStatus.PAINTED),
    })
    km_dist, pp = city_distance(listing.city, cities, settings)
    thr = effective_threshold(Tier.P1, row_level=False, distance_pp=pp, settings=settings)
    out: dict[str, Any] = {"price": 1_199_000, "k": k, "threshold": thr,
                           "web_asks_claude": [1_250_000, 1_360_000], "expected_current": {"stage1": 1_171_000,
                                                                                          "stage2": 1_123_000}}
    for name, prior in priors.items():
        for stage, facts in (("stage1", stage1), ("stage2", stage2)):
            fv = estimate_fair_value(listing, facts, [], k=k, prior=prior, settings=settings, row_level=False,
                                     variant_key="hybrid_18", as_of=cc.AS_OF)
            r = 1_199_000 / fv.p50 - 1
            out[f"{name}_{stage}"] = {"p50": fv.p50, "p25": fv.p25, "p75": fv.p75, "r": round(r, 4),
                                      "class": classify(r, thr), "p50_clean": fv.p50_clean}
        # the clean private ask the prior implies at 148k km (no tramer, no damage)
        fv = estimate_fair_value(listing, FactSheet(), [], k=k, prior=prior, settings=settings, row_level=False,
                                 variant_key="hybrid_18", as_of=cc.AS_OF)
        out[f"{name}_clean_148k"] = fv.p50
    return out


# --------------------------------------------------------------------------- out-of-sample


def cross_validated(points: Sequence[cc.Point], current: KaskoRatioPriorFile, settings: Any, factors: Sequence[float],
                    *, folds: int = 5, seed: int = 11) -> dict[str, Any]:
    """Out-of-sample prior-only errors of the proposal (fit on 4/5 of the batches) vs the current file."""
    batches = sorted({p.batch for p in points})
    rng = np.random.default_rng(seed)
    order = rng.permutation(len(batches))
    fold_of = {batches[i]: int(k % folds) for k, i in enumerate(order)}
    per_key: dict[str, list[tuple[float, float]]] = defaultdict(list)
    for f in range(folds):
        train = [p for p in points if fold_of[p.batch] != f]
        test = [p for p in points if fold_of[p.batch] == f]
        res = fp.fit(train, current, factors=factors, boot=0)
        prior = fp.to_prior_file(fp.build_prior_dict(res, current))
        for p in test:
            new = estimate_fair_value(p.listing, p.facts, [], k=p.k_app, prior=prior, settings=settings,
                                      row_level=False, variant_key=p.match.variant_key, as_of=cc.AS_OF)
            old = estimate_fair_value(p.listing, p.facts, [], k=p.k_app, prior=current, settings=settings,
                                      row_level=False, variant_key=p.match.variant_key, as_of=cc.AS_OF)
            per_key[p.extra["key"]].append((old.p50 / p.price - 1.0, new.p50 / p.price - 1.0))
    out: dict[str, Any] = {}
    allv = [v for vs in per_key.values() for v in vs]
    for key, vs in [("TÜMÜ", allv), *sorted(per_key.items())]:
        out[key] = {"n": len(vs),
                    "mape_current": statistics.fmean(abs(a) for a, _ in vs),
                    "mape_proposed_oos": statistics.fmean(abs(b) for _, b in vs),
                    "median_err_current": statistics.median(a for a, _ in vs),
                    "median_err_proposed_oos": statistics.median(b for _, b in vs)}
    return out


# --------------------------------------------------------------------------- report helpers


def pct(x: float | None, digits: int = 1, sign: bool = True) -> str:
    if x is None or (isinstance(x, float) and math.isnan(x)):
        return "–"
    s = f"{x * 100:+.{digits}f}" if sign else f"{x * 100:.{digits}f}"
    return s.replace(".", ",") + " %"


def tl(x: float | None) -> str:
    return "–" if x is None else f"{round(x):,}".replace(",", ".")


def label_of(key: str) -> str:
    return fp.GROUPS[key]["label"] if key in fp.GROUPS else ("diğer / listede yok (default)" if key == "default" else key)


def main() -> int:
    settings, _catalog, cities, current = cc.load_config()
    proposed = load_kasko_prior(PROPOSED)
    prior_extensions(proposed)
    pv = variants(current, proposed)
    points, stats = cc.load_points()
    skel = fp.skeleton_prior(current)
    fp.assign_keys(points, skel)
    keys = {p.id: p.extra["key"] for p in points}
    rows = evaluate(points, pv, settings, cities, keys)

    fieldnames = list(rows[0].keys())
    with OUT_ROWS.open("w", encoding="utf-8", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=fieldnames)
        w.writeheader()
        w.writerows(rows)

    summary: dict[str, Any] = {"generated_by": "samples/market/calibration/backtest.py", "stats": stats,
                               "classes": "pahalı r > +2 %; ucuz r <= eşik (P1 -8, P2 -10, P3/P4 -15 puan, uzaklıkla "
                                          "sıkılaşır); uygun arada",
                               "error": "p50 / ilan fiyatı - 1 (pozitif = adil değer ilanın üstünde)"}
    corp = [r for r in rows if r["seller"] == "corporate"]
    priv = [r for r in rows if r["seller"] != "corporate"]
    summary["overall"] = {f"{name}_{scen}": metrics(corp, name, scen) for name in pv for scen in ("prior", "emsal")}
    summary["private_konsinye"] = {f"{name}_prior": metrics(priv, name, "prior") for name in pv}
    by_key: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for r in corp:
        by_key[r["key"]].append(r)
    summary["per_family"] = {
        key: {"label": label_of(key), "n": len(rs), "n_batches": len({(x["source"], x["year"], x["k_app"]) for x in rs}),
              "years": [min(x["year"] for x in rs), max(x["year"] for x in rs)],
              "median_ratio": statistics.median(x["price"] / x["k_app"] for x in rs),
              "in_band": sum(x["in_band"] for x in rs),
              **{f"{name}_{scen}": metrics(rs, name, scen) for name in pv for scen in ("prior", "emsal")}}
        for key, rs in sorted(by_key.items(), key=lambda kv: -len(kv[1]))
    }
    band = [r for r in rows if r["in_band"] and r["threshold"] is not None]
    summary["flips_in_band"] = {
        scen: {"oneri_vs_mevcut": flips(band, "mevcut", "oneri", scen),
               "oneri_eski_hasar_vs_mevcut": flips(band, "mevcut", "oneri_eski_hasar", scen),
               "oneri_vs_oneri_eski_hasar": flips(band, "oneri_eski_hasar", "oneri", scen)}
        for scen in ("prior", "emsal")
    }
    summary["flips_in_band_by_family"] = {}
    for key in sorted({r["key"] for r in band}):
        rs = [r for r in band if r["key"] == key]
        summary["flips_in_band_by_family"][key] = {scen: flips(rs, "mevcut", "oneri", scen) for scen in ("prior", "emsal")}
    known = [r for r in corp if r["damage_known"]]
    unknown = [r for r in corp if not r["damage_known"]]
    summary["damage_info"] = {"known": metrics(known, "oneri", "prior"), "unknown": metrics(unknown, "oneri", "prior")}
    floor = cc.renew_hidden_floor(points)          # Renew 'satisfiyatimin' / shown price
    disc = sorted(1.0 - f for f in floor)
    summary["renew_hidden_floor"] = {
        "n": len(disc), "median_discount": statistics.median(disc) if disc else None,
        "mean_discount": statistics.fmean(disc) if disc else None,
        "p75_discount": float(np.percentile(disc, 75)) if disc else None,
        "p90_discount": float(np.percentile(disc, 90)) if disc else None,
        "share_zero": sum(1 for d in disc if d < 0.0005) / len(disc) if disc else None,
        "median_discount_if_positive": statistics.median([d for d in disc if d >= 0.0005]) if disc else None,
    }
    summary["demo_corolla"] = demo_case(pv, settings, cities)
    factors = tuple(proposed.extensions.get("km_segment_factors", fp.KM_FACTOR_CANDIDATES["hafif"]))
    summary["cross_validation"] = cross_validated(points, current, settings, factors)
    OUT_SUMMARY.write_text(json.dumps(summary, ensure_ascii=False, indent=1), encoding="utf-8")
    print_report(summary)
    return 0


def print_report(s: dict[str, Any]) -> None:
    o = s["overall"]
    print("## Genel (kurumsal ilanlar, uygulamanın kendi kodu)\n")
    print("| senaryo | önsel | n | MAPE | medyan hata | ±%10 içinde |")
    print("|---|---|---|---|---|---|")
    for scen in ("prior", "emsal"):
        for name in ("mevcut", "oneri_eski_hasar", "oneri"):
            m = o[f"{name}_{scen}"]
            print(f"| {scen} | {name} | {m['n']} | {pct(m['mape'], sign=False)} | {pct(m['median_err'])} | "
                  f"{pct(m['within10'], 0, sign=False)} |")
    print("\n## Aile bazında (önsel-yalnız; emsal = aynı aile ±1 yıl kurumsal emsallerle)\n")
    print("| aile | n | yıllar | ilan/K medyan | MAPE mevcut → öneri | medyan hata mevcut → öneri | emsalli MAPE mevcut → öneri | bant içi |")
    print("|---|---|---|---|---|---|---|---|")
    pf = s["per_family"]
    for key in PRIORITY:
        if key not in pf:
            continue
        f = pf[key]
        a, b = f["mevcut_prior"], f["oneri_prior"]
        c, d = f["mevcut_emsal"], f["oneri_emsal"]
        print(f"| {f['label']} | {f['n']} | {f['years'][0]}–{f['years'][1]} | {f['median_ratio']:.2f} | "
              f"{pct(a['mape'], sign=False)} → {pct(b['mape'], sign=False)} | {pct(a['median_err'])} → {pct(b['median_err'])} | "
              f"{pct(c['mape'], sign=False)} → {pct(d['mape'], sign=False)} | {f['in_band']} |")
    print("\n## Bant içi (950 bin–1,3 M) sınıf değişimi\n")
    for scen in ("prior", "emsal"):
        fl = s["flips_in_band"][scen]["oneri_vs_mevcut"]
        print(f"senaryo={scen}: n={fl['n']} değişen={fl['changed']} önce={fl['before']} sonra={fl['after']}")
        print("  " + ", ".join(f"{k}: {v}" for k, v in fl["matrix"].items() if v))
        fl2 = s["flips_in_band"][scen]["oneri_vs_oneri_eski_hasar"]
        print(f"  yalnız hasar önseli etkisi: değişen={fl2['changed']} " + ", ".join(
            f"{k}: {v}" for k, v in fl2["matrix"].items() if v and k.split('->')[0] != k.split('->')[1]))
    print("\n## Aile bazında bant içi değişim (önsel-yalnız)\n")
    for key, d in s["flips_in_band_by_family"].items():
        fl = d["prior"]
        moved = {k: v for k, v in fl["matrix"].items() if v and k.split("->")[0] != k.split("->")[1]}
        print(f"{label_of(key)}: n={fl['n']} önce={fl['before']} sonra={fl['after']} değişimler={moved}")
    dm = s["demo_corolla"]
    print("\n## Demo Corolla (2020 1.8 Hybrid Dream, 148 bin km, 1.199.000 TL, Konya, bireysel)\n")
    for name in ("mevcut", "oneri_eski_hasar", "oneri"):
        a, b = dm[f"{name}_stage1"], dm[f"{name}_stage2"]
        print(f"{name}: aşama1 p50 {tl(a['p50'])} r {pct(a['r'])} {a['class']} | aşama2 p50 {tl(b['p50'])} "
              f"r {pct(b['r'])} {b['class']} | temiz 148k {tl(dm[f'{name}_clean_148k'])}")
    print(f"eşik {pct(dm['threshold'])}; web ilanları (Claude) 1,25–1,36 M")
    print("\n## Örneklem dışı (5 katlı, parti bazında) önsel-yalnız\n")
    cv = s["cross_validation"]
    print("| aile | n | MAPE mevcut | MAPE öneri (örneklem dışı) | medyan hata mevcut | medyan hata öneri |")
    print("|---|---|---|---|---|---|")
    for key in ["TÜMÜ", *PRIORITY]:
        if key not in cv:
            continue
        c = cv[key]
        print(f"| {label_of(key) if key != 'TÜMÜ' else 'TÜMÜ'} | {c['n']} | {pct(c['mape_current'], sign=False)} | "
              f"{pct(c['mape_proposed_oos'], sign=False)} | {pct(c['median_err_current'])} | {pct(c['median_err_proposed_oos'])} |")
    di = s["damage_info"]
    print(f"\nhasar bilgisi var: {di['known']}\nhasar bilgisi yok: {di['unknown']}")
    print(f"\nbireysel/konsinye: {s['private_konsinye']}")


if __name__ == "__main__":
    sys.exit(main())
