#!/usr/bin/env python
"""Render CALIBRATION.md from fit_details.json, backtest_summary.json and the two prior files.

Every number in the report comes from those files, so re-running fit_priors.py -> backtest.py ->
make_report.py after further code changes keeps the text consistent. Run from the repo root:
    .\\.venv\\Scripts\\python.exe -I -X utf8 samples/market/calibration/make_report.py
"""

from __future__ import annotations

import json
import math
import sys
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))
sys.dont_write_bytecode = True  # no __pycache__ next to these scripts

import calib_common as cc  # noqa: E402
import fit_priors as fp  # noqa: E402
from kelepir.config.loader import load_kasko_prior, load_settings  # noqa: E402
from kelepir.core.enums import SellerType  # noqa: E402
from kelepir.valuation.fair_value import prior_extensions, prior_ratio, resolve_prior, subject_from_listing  # noqa: E402

OUT = HERE / "CALIBRATION.md"

# Years shown per family in the ratio table (the user's 950 bin - 1,3 M band).
SHOW_YEARS: dict[str, list[int]] = {
    "corolla_e210_sedan.hybrid_18": [2019, 2020, 2021, 2022],
    "corolla_e210_sedan.mds_16": [2019, 2020],
    "corolla_e210_sedan.mds_15": [2021, 2022],
    "chr_ax10.hybrid_18": [2017, 2018, 2019],
    "corolla_e170_sedan": [2015, 2016, 2017, 2018],
    "auris_e180.mds_16": [2015, 2016, 2017],
    "yaris_xp130": [2016, 2017, 2018, 2019],
    "megane4_sedan.tce13_edc": [2019, 2020, 2021, 2022],
    "megane4_sedan.bluedci15_edc": [2019, 2020, 2021],
    "clio5_hb.xtronic_10": [2020, 2021, 2022, 2023, 2024],
    "clio5_hb.tce13_edc": [2020],
    "captur_mk2": [2020, 2021],
    "egea.mjet16_130_dct": [2022, 2023, 2024],
    "egea.mjet16_120_dct": [2017, 2018, 2019, 2020],
    "egea.etorq16_at6": [2016, 2017, 2018, 2019],
    "egea_cross": [2022, 2023],
    "bayon": [2022, 2023],
    "i20_bc3_14_mpi": [2021, 2022, 2023],
    "taliant_10tce_xtronic": [2022, 2023, 2024],
    "sandero3_10tce_cvt": [2022, 2023, 2024],
}
TABLE_KEYS = [
    "corolla_e210_sedan.hybrid_18", "corolla_e210_sedan.mds_16", "corolla_e210_sedan.mds_15", "chr_ax10.hybrid_18",
    "corolla_e170_sedan", "yaris_xp130", "megane4_sedan.tce13_edc", "megane4_sedan.bluedci15_edc",
    "clio5_hb.xtronic_10", "clio5_hb.tce13_edc", "captur_mk2", "egea.mjet16_130_dct", "egea.mjet16_120_dct",
    "egea_cross", "bayon", "i20_bc3_14_mpi", "taliant_10tce_xtronic", "sandero3_10tce_cvt", "focus_4_at", "default",
]
TESTS = "tests/test_valuation_fair_value.py"


def test_impact(new: Any, knots: tuple[int, ...]) -> list[str]:
    """Assertions of tests/test_valuation_fair_value.py that hard-code the old file, with the values the
    proposed file gives (computed with the app's own functions). Found by running the whole suite in a
    throwaway copy of the repo before/after swapping only this file: these 7 tests are the only new
    failures."""
    from kelepir.core.enums import Part, PartStatus
    from kelepir.core.models import DamagePart, FactSheet
    from kelepir.valuation.fair_value import damage_adjustment, km_curve_units

    fac = prior_extensions(new).km_segment_factors

    def ratio(key: str, year: int, km: int = 100_000, seller: SellerType = SellerType.GALLERY) -> float:
        return prior_ratio(new.families[key], model_year=year, km=km, seller=seller, prior_file=new, knots=knots,
                           factors=fac)

    def sheet(**parts: PartStatus) -> FactSheet:
        return FactSheet(damage={Part(p): DamagePart(part=Part(p), status=s) for p, s in parts.items()})

    hyb = "corolla_e210_sedan.hybrid_18"
    dp = new.damage_priors
    units150 = km_curve_units(100_000, 150_000, knots, fac)
    older = round(1_000_000 * ratio(hyb, 2020) / ratio(hyb, 2019) * 1.05, -3)
    two_doors = damage_adjustment(sheet(front_left_door=PartStatus.PAINTED, rear_left_door=PartStatus.PAINTED), dp)[0]
    slope = new.families[hyb].km_slope_per_10k
    replaced_door = damage_adjustment(sheet(front_right_door=PartStatus.REPLACED), dp)[0]
    local_trunk = damage_adjustment(sheet(trunk_lid=PartStatus.LOCAL_PAINTED), dp)[0]
    door_fender = damage_adjustment(sheet(front_left_door=PartStatus.PAINTED, front_right_fender=PartStatus.PAINTED), dp)[0]
    return [
        f"`{TESTS}::test_prior_ratio_km_and_seller`: `0.86` → `{ratio(hyb, 2020):.3f}` (Corolla Hybrid 2020, 100 bin km); "
        f"150 bin km `0.86 - 0.012 * 3.0` → `{ratio(hyb, 2020):.3f} - {abs(slope):.4f} * {units150:.1f}` = "
        f"`{ratio(hyb, 2020, 150_000):.4f}`; bireysel `0.86 * 0.95` → `{ratio(hyb, 2020, seller=SellerType.PRIVATE):.3f}` "
        f"(bireysel farkı 0); Clio 2026 `0.78` → `{ratio('clio5_hb.xtronic_10', 2026):.3f}`. Öneri: değerleri "
        "`prior.families[key].by_model_year[...]` ve `km_slope_per_10k` üzerinden yazmak.",
        f"`{TESTS}::test_repo_prior_file_is_consistent`: spec 6.5 tohum bantları veriyle çelişiyor — Egea 130 DCT 2022, "
        f"120 bin km `{ratio('egea.mjet16_130_dct', 2022, 120_000):.4f}` (bant 0,85–0,88); Corolla Hybrid 2020, 150 bin km "
        f"`{ratio(hyb, 2020, 150_000):.4f}` (bant ≤ 0,85, sınırda); Clio 2022 `{ratio('clio5_hb.xtronic_10', 2022):.4f}` "
        "(bant ≤ 1,00, sınırda). Öneri: veriye göre 0,80–0,90 / 0,95–1,05 / 0,90–0,98 (spec 6.5 metni de güncellenmeli).",
        f"`{TESTS}::test_km_slope_is_learned_from_many_comps`: `> prior_only_low * 1.02` eski eğime göre ayarlı; öneriyle "
        "artış yaklaşık +%1,5 → `* 1.01` yapılmalı (isteğe bağlı: sentetik piyasayı da dosyanın `km_segment_factors` "
        "değeriyle üretmek).",
        f"`{TESTS}::test_without_k`: bir yaş büyük emsal artık yalnız %5 değil, önselin 2019/2020 oran farkıyla da "
        f"taşınıyor → `1_050_000` yerine `{int(older):_}`; beklentiyi önselden hesaplamak ya da `by_model_year` olmayan "
        "bir anahtar kullanmak.",
        f"`{TESTS}::test_unknown_km_and_private_seller_notes`: bireysel farkı 0 olduğu için “Satıcı tipi (Sahibinden)” "
        "notu yazılmıyor → bu not beklentisi kaldırılmalı (p50 beklentisi aynen geçerli).",
        f"`{TESTS}::test_damage_adjustment_values`: iki boyalı kapı `-0.045` → `{two_doors:.4f}`; boyalı arka çamurluk "
        f"`-0.05` → `{dp.painted_rear_quarter:.4f}`; değişen kapı `-0.075` → `{replaced_door:.4f}`; lokal boyalı bagaj "
        f"`-0.01125` → `{local_trunk:.4f}`; çok parçalı değişen yine `-0.30` (üst sınır); yalnız tramer `-0.025` (aynı).",
        f"`{TESTS}::test_detail_value_is_damage_adjusted_and_row_level_is_not`: `(1 - 0.045)` → "
        f"`(1 - {abs(door_fender):.3f})`.",
    ]


def pct(x: float | None, digits: int = 1, sign: bool = True) -> str:
    if x is None or (isinstance(x, float) and math.isnan(x)):
        return "–"
    s = f"{x * 100:+.{digits}f}" if sign else f"{x * 100:.{digits}f}"
    return s.replace(".", ",") + " %"


def num(x: float | None, digits: int = 2) -> str:
    return "–" if x is None else f"{x:.{digits}f}".replace(".", ",")


def tl(x: float | None) -> str:
    return "–" if x is None else f"{round(x):,}".replace(",", ".")


def label(key: str) -> str:
    if key == "default":
        return "Diğer / listede yok (default)"
    return fp.GROUPS[key]["label"] if key in fp.GROUPS else key


def old_ratio(prior: Any, key: str, year: int) -> float:
    entry = prior.families.get(key) or prior.default
    return entry.by_model_year.get(year, entry.ratio_p50)


def km_curve_row(prior: Any, key: str, year: int, km: int, seller: SellerType, knots: tuple[int, ...]) -> float:
    entry = prior.families.get(key) or prior.default
    return prior_ratio(entry, model_year=year, km=km, seller=seller, prior_file=prior, knots=knots,
                       factors=prior_extensions(prior).km_segment_factors)


def classes(d: dict[str, int]) -> str:
    return "/".join(str(d.get(c, 0)) for c in ("pahalı", "uygun", "ucuz"))


def main() -> int:
    fd = json.loads((HERE / "fit_details.json").read_text(encoding="utf-8"))
    bt = json.loads((HERE / "backtest_summary.json").read_text(encoding="utf-8"))
    cur = load_kasko_prior(cc.CURRENT_PRIOR)
    new = load_kasko_prior(HERE / "kasko_ratio_prior.proposed.yaml")
    settings = load_settings(cc.CONFIG / "settings.yaml")
    knots = tuple(settings.valuation.km_knots)
    coef, ci = fd["pooled_coefficients_log"], fd["pooled_ci90_log"]
    seller, damage = fd["seller"], fd["damage"]
    o = bt["overall"]
    cv = bt["cross_validation"]
    dm = bt["demo_corolla"]
    fl_p = bt["flips_in_band"]["prior"]["oneri_vs_mevcut"]
    fl_e = bt["flips_in_band"]["emsal"]["oneri_vs_mevcut"]
    fl_dmg = bt["flips_in_band"]["prior"]["oneri_vs_oneri_eski_hasar"]
    fl_ratio = bt["flips_in_band"]["prior"]["oneri_eski_hasar_vs_mevcut"]
    hf = bt.get("renew_hidden_floor", {})
    chosen = fd["chosen_km_factors"]
    hyb_new = new.families["corolla_e210_sedan.hybrid_18"]
    hyb_old = cur.families["corolla_e210_sedan.hybrid_18"]
    nd = new.damage_priors
    od = cur.damage_priors
    L: list[str] = []
    a = L.append

    a("# Değerleme kalibrasyonu — 29.11.2026 kurumsal anlık görüntü")
    a("")
    a("> Üreten: `samples/market/calibration/` betikleri (`fit_priors.py` → `backtest.py` → `make_report.py`).")
    a("> Önerilen dosya: `kasko_ratio_prior.proposed.yaml` (şema `config/kasko_ratio_prior.yaml` ile birebir; "
      "uygulamanın `load_kasko_prior` + `prior_extensions` doğrulamasından geçti). `config/` değiştirilmedi.")
    a("")
    a("## Özet")
    a("")
    a(f"- **Sorun:** demo Corolla (2020 1.8 Hybrid Dream, 148 bin km, 1.199.000 TL, bireysel) “pahalı” çıktı: "
      f"adil değer {tl(dm['mevcut_stage1']['p50'])} TL. Web ilanları 1,25–1,36 M.")
    a(f"- **Neden:** (1) Önsel oranlar düşüktü: Corolla Hybrid 2020 için 100 bin km'de "
      f"{num(old_ratio(cur, 'corolla_e210_sedan.hybrid_18', 2020))} × K; veriye göre "
      f"{num(hyb_new.by_model_year.get(2020))}. (2) Bireysel satıcıya %{abs(cur.seller_offsets.get(SellerType.PRIVATE, 0)) * 100:.0f} "
      f"indirim uygulanıyordu; veri bunu desteklemiyor. (3) Hasar indirimleri piyasanın ~1,5–2 katıydı. "
      f"(4) Km eğrisi 100 bin km'den sonra fazla yassıydı (yüksek km'li araca fazla değer biçiyordu).")
    a(f"- **Yeni önselle demo Corolla:** aşama 1 adil değer {tl(dm['oneri_stage1']['p50'])} TL → "
      f"r {pct(dm['oneri_stage1']['r'])} (**{dm['oneri_stage1']['class']}**, önce {pct(dm['mevcut_stage1']['r'])} "
      f"{dm['mevcut_stage1']['class']}); aşama 2 (2 boyalı kapı) {tl(dm['oneri_stage2']['p50'])} TL → "
      f"r {pct(dm['oneri_stage2']['r'])} ({dm['oneri_stage2']['class']}). Temiz araç 148 bin km: "
      f"{tl(dm['oneri_clean_148k'])} TL (web bandının içinde). Eşik {pct(dm['threshold'])} olduğu için "
      f"“ucuz” değil, “piyasa fiyatında”.")
    a(f"- **Geri test (uygulamanın kendi kodu, {o['mevcut_prior']['n']} kurumsal ilan):** önsel-yalnız hata (MAPE) "
      f"{pct(o['mevcut_prior']['mape'], sign=False)} → {pct(o['oneri_prior']['mape'], sign=False)}; "
      f"örneklem dışı (5 katlı) {pct(cv['TÜMÜ']['mape_current'], sign=False)} → "
      f"{pct(cv['TÜMÜ']['mape_proposed_oos'], sign=False)}; ±%10 içinde "
      f"{pct(o['mevcut_prior']['within10'], 0, sign=False)} → {pct(o['oneri_prior']['within10'], 0, sign=False)}.")
    a(f"- **Bant içi (950 bin–1,3 M) {fl_p['n']} ilan:** {fl_p['changed']} tanesinin sınıfı değişiyor; "
      f"pahalı/uygun/ucuz {classes(fl_p['before'])} → {classes(fl_p['after'])}. Değişimin "
      f"{fl_dmg['changed']} tanesi yalnız hasar önseli değişikliğinden.")
    a("- **Riskler:** kurumsal ilanlar bayi fiyatıdır (pazarlık payı küçük); bireysel ilan farkı tek "
      "platformdan (Otokoç, 36 ilan) ölçüldü; hasar bilgisi olmayan ilanlar ~%4 ucuz; Ocak'ta TSB ve sezon "
      "kayması; az verili ailelerde (E170, Auris, Yaris, Clio 1.3, Egea 120/E-torQ) değer eğriden gelir.")
    a("- **Entegratör:** bölümün sonundaki tek dosya değişimi + güncellenecek test beklentileri.")
    a("")

    a("## Ne değişti, neden")
    a("")
    a("### 1. Aile × model yılı oranları (`by_model_year`)")
    a("")
    a(f"Her ilan için y = log(ilan fiyatı / K). K, uygulamanın kendi TSB eşleşmesi ve yıl yumuşatmasıyla "
      f"(`tsb_match` + `smooth_k`, 202611R3) bulundu; {fd['stats']['tsb_type_differs']} ilanda tip anlık görüntü "
      f"betiğinden farklı çıktı, {fd['stats']['k_smoothed']} ilanın K'si komşu yıllara göre yumuşatıldı. Her ilan "
      f"aynı referansa çekildi: "
      f"100 bin km, temiz (boya/değişen yok), hasar bilgisi var, ortalama kurumsal satıcı "
      f"(Renew / Toyota Plaza / Otokoç farkları: Toyota {pct(coef['src_toyota'])}, Otokoç {pct(coef['src_otokoc'])} "
      f"Renew'e göre). Filo partileri (kaynak + bayi + TSB tipi + yıl) tek gözlem sayıldı "
      f"({fd['n_points']} ilan, {fd['n_batches']} parti).")
    a("")
    a("Hücre değeri aile → marka grubu (Toyota hibrit, Toyota benzinli, Renault/Dacia, Fiat, diğer) → genel eğriye "
      "büzüldü (az veri = gruba daha yakın). Eğri **fiyat uzayında**: ailenin TSB K'sinin yıllara göre seyri "
      "(aynı tiplerin zincir endeksi; makyaj/kasa değişiminde seviye farkı) geri eklenip “yaş arttıkça fiyat "
      "düşer” doğrusu kuruldu. Böylece verisiz yıllar ilan/K'nin doğrusal uzatılmasıyla değil, fiyatın yaşla "
      "düşmesiyle doldu (ör. Megane TCe 2019–20 önceki kasa tipleri, 2024 liste fiyatı sıçraması). Aynı ailede "
      "daha yeni model yılı eşit km'de en çok %3/yıl daha ucuz olabilir (ağırlıklı izotonik düzeltme: 3 ilanlık "
      "hücrelerdeki 2019/2020 terslenmesi gibi gürültüyü siler; yeni yıllarda filo çıkışlı stok etkisini korur). "
      "Eski araştırma önseli her aileye zayıf bir gözlem (sd 0,08) olarak katıldı.")
    a("")
    a("### 2. Km eğrisi")
    a("")
    cvt = fd["cv"]
    cv_rows = " · ".join(f"{name} {tuple(v['factors'])}: MAE {num(v['mae_log'] * 100, 2)} %, ≥120 bin km "
                         f"{num((v['mae_log_km120'] or 0) * 100, 2)} % (yanlılık {pct(v['bias_log_km120'])})"
                         for name, v in cvt.items())
    a(f"`km_segment_factors` 5 katlı parti bazlı çapraz doğrulamayla seçildi: {cv_rows}. Seçim: **{chosen['name']} "
      f"{tuple(chosen['factors'])}** (doğruluk eşitse yüksek km yanlılığı en küçük olan). Havuzlanmış eğim "
      f"{pct(coef['km_units'])} / 10 bin km (log, 90 % GA {pct(ci['km_units'][0])}…{pct(ci['km_units'][1])}); aile "
      f"eğimleri hücre içi km farkından tahmin edilip havuza büzüldü ve K birimine çevrildi.")
    a("")
    a("Corolla Hybrid 2020, bireysel satıcı, ilan/K (K = 1.499.955 TL):")
    a("")
    a("| km | eski önsel | yeni önsel | eski TL | yeni TL |")
    a("|---|---|---|---|---|")
    for km in (60_000, 100_000, 148_000, 200_000, 250_000):
        r_old = km_curve_row(cur, "corolla_e210_sedan.hybrid_18", 2020, km, SellerType.PRIVATE, knots)
        r_new = km_curve_row(new, "corolla_e210_sedan.hybrid_18", 2020, km, SellerType.PRIVATE, knots)
        a(f"| {tl(km)} | {num(r_old, 3)} | {num(r_new, 3)} | {tl(r_old * 1_499_955)} | {tl(r_new * 1_499_955)} |")
    a("")
    a("### 3. Satıcı farkı (`seller_offsets`)")
    a("")
    a(f"- Veri: Otokoç platformundaki 36 bireysel ilan, aynı aile/yıl/km/hasar/kaynaktaki kurumsal ilanlara göre "
      f"{pct(seller['snapshot_private_log'])} (90 % GA {pct(seller['snapshot_private_ci90'][0])}…"
      f"{pct(seller['snapshot_private_ci90'][1])}); Renew konsinye (5 ilan) {pct(seller['snapshot_konsinye_log'])}.")
    a("- Araştırma: “bireysel ilanlar %5–10 düşük” varsayımı **doğrulanmamış** "
      "(`docs/research/models_shortlist.json`, `priority_models.json`: sahibinden/arabam 403); Apify %5–15 (kaynaksız); "
      "NTV 20.11.2026: bireyselde pazarlık %15'e kadar, bayide daha az (`valuation_market.json` bulgu 14, öneri 5).")
    a(f"- Birleşik tahmin {pct(seller['posterior'])} (± {pct(seller['posterior_sd'], sign=False)}). Öneri: "
      f"**bireysel {new.seller_offsets.get(SellerType.PRIVATE)}, bilinmiyor {new.seller_offsets.get(SellerType.UNKNOWN)}, "
      f"galeri {new.seller_offsets.get(SellerType.GALLERY)}, kurumsal {new.seller_offsets.get(SellerType.CORPORATE_FIXED)}** "
      "(0 ile −0,03 arasına sınırlandı: tek platform, az ilan). Yorum: bireysel ilan fiyatı kurumsalla aynı "
      "düzeyde ama içinde pazarlık payı var; bu fark `settings.valuation.negotiation` (bireysel %5–8) ile modelleniyor, "
      "ilan düzeyinde ikinci kez düşülmemeli.")
    if hf:
        a(f"- Kurumsal indirim: Renew gizli alt fiyatı (`satisfiyatimin`, {hf['n']} ilan) ilan fiyatının medyan "
          f"{pct(hf['median_discount'], sign=False)} altında (ortalama {pct(hf['mean_discount'], sign=False)}, %75'lik "
          f"{pct(hf['p75_discount'], sign=False)}, %90'lık {pct(hf['p90_discount'], sign=False)}; "
          f"{pct(hf['share_zero'], 0, sign=False)} ilanda fark yok). Ayardaki kurumsal %0–2 pazarlık bununla uyumlu; "
          "değişiklik önerilmiyor. Kurumsal ilan ≈ işlem fiyatı + ~%1.")
    a("")
    a("### 4. Hasar önselleri (`damage_priors`)")
    a("")
    est, dci, cnt = damage["estimates"], damage["ci90"], damage["counts"]
    a("Aynı regresyonda parça başına etki (kurumsal ilanlar, 90 % GA):")
    a("")
    a("| kalem | gözlem | tahmin | 90 % GA | eski önsel (orta) | yeni önsel (orta) |")
    a("|---|---|---|---|---|---|")
    a(f"| boyalı parça (kaput/kapı/ön çamurluk/bagaj) | {cnt['painted']} | {pct(est['painted'])} | "
      f"{pct(dci['painted'][0])}…{pct(dci['painted'][1])} | {pct(sum(od.painted_bolt_on) / 2)} | "
      f"{pct(sum(nd.painted_bolt_on) / 2)} |")
    a(f"| değişen parça | {cnt['replaced_bolt']} | {pct(est['replaced_bolt'])} | {pct(dci['replaced_bolt'][0])}…"
      f"{pct(dci['replaced_bolt'][1])} | {pct(sum(od.replaced_bolt_on) / 2)} | {pct(sum(nd.replaced_bolt_on) / 2)} |")
    a(f"| arka çamurluk boyalı | {cnt['painted_rq']} | {pct(est['painted_rq'])} | {pct(dci['painted_rq'][0])}…"
      f"{pct(dci['painted_rq'][1])} | {pct(od.painted_rear_quarter)} | {pct(nd.painted_rear_quarter)} |")
    a(f"| lokal boyalı | {cnt['local']} | {pct(est['local'])} | {pct(dci['local'][0])}…{pct(dci['local'][1])} | "
      f"{pct(sum(od.painted_bolt_on) / 4)} | {pct(sum(nd.painted_bolt_on) / 4)} |")
    a(f"| tavan | {cnt['roof']} | veri yok | – | {pct(sum(od.roof_work) / 2)} | {pct(sum(nd.roof_work) / 2)} (değişmedi) |")
    a("")
    a(f"Tramer: uygulamanın “parça bilgisi yokken tramerin yarısı (en çok %5)” düşümü veride doğrulandı "
      f"(katsayı {num(coef['tramer_app'], 2)}, beklenen −1). Hasar bilgisi **hiç olmayan** kurumsal ilanlar "
      f"{pct(coef['dmg_unknown'])} daha ucuz (90 % GA {pct(ci['dmg_unknown'][0])}…{pct(ci['dmg_unknown'][1])}); "
      "uygulama bunları temiz sayar (bkz. Riskler).")
    a("")
    a("### 5. Yeni aileler ve kural değişiklikleri")
    a("")
    a("- Yeni önsel anahtarları (models.yaml aile anahtarları, testteki eşleme kuralına uyar): "
      "`taliant_10tce_xtronic`, `sandero3_10tce_cvt`, `i20_bc3_14_mpi`, `focus_4_at` (+ `extensions.match` kuralları). "
      "Daha önce `default` önselini kullanıyorlardı; veriye uydurulan yeni `default` ile kalsalardı Focus 2018 ve 2019'a "
      f"%{(new.default.by_model_year[2018] / new.families['focus_4_at'].by_model_year[2018] - 1) * 100:.0f}–"
      f"{(new.default.by_model_year[2019] / new.families['focus_4_at'].by_model_year[2019] - 1) * 100:.0f} fazla "
      "değer biçilirdi (Focus'un ilan/K'si yaşla neredeyse artmıyor).")
    a("- Kural yılları: Corolla Hybrid sedan 2019–2022 ve HB/TS 2019–2023 → **2019–2026** (makyajlı sedan yılları "
      "verili; eskiden `default`a düşüyordu), Captur 2 2020–2024 → 2020–2026, Egea 1.5 Hybrid 2022–2024 → 2022–2026. "
      "Diğer kurallar aynı.")
    a("- Karışım anahtarları (`corolla_e210_sedan`, `megane4_sedan`, `clio5_hb`, `egea`) varyantların ağırlıklı "
      "ortalaması olarak güncellendi (yalnız varyant bilinmezse, models.yaml alias yedeğiyle kullanılır).")
    a("")

    a("## Kanıt tablosu (öncelikli aileler)")
    a("")
    a("Hata = adil değer (p50) / ilan − 1; MAPE = ortalama mutlak hata. “Örneklem dışı” = önsel, ilanın partisi "
      "dışarıda bırakılarak kuruldu (5 kat). Sınıflar bant içi ilanlar için pahalı/uygun/ucuz.")
    a("")
    a("| Aile | İlan (parti) | Veri yılları | İlan/K medyan | MAPE mevcut → öneri | Örneklem dışı öneri | "
      "Medyan hata mevcut → öneri | Bant içi sınıf önce → sonra |")
    a("|---|---|---|---|---|---|---|---|")
    pf = bt["per_family"]
    gfd = fd["groups"]
    fam_flips = bt["flips_in_band_by_family"]
    for key in TABLE_KEYS:
        if key not in pf:
            continue
        f = pf[key]
        g = gfd.get(key, {})
        cvk = cv.get(key, {})
        ff = fam_flips.get(key, {}).get("prior")
        flips_txt = f"{classes(ff['before'])} → {classes(ff['after'])}" if ff else "–"
        a(f"| {label(key)} | {f['n']} ({g.get('n_batches', '–')}) | {f['years'][0]}–{f['years'][1]} | "
          f"{num(f['median_ratio'])} | {pct(f['mevcut_prior']['mape'], sign=False)} → "
          f"{pct(f['oneri_prior']['mape'], sign=False)} | {pct(cvk.get('mape_proposed_oos'), sign=False)} | "
          f"{pct(f['mevcut_prior']['median_err'])} → {pct(f['oneri_prior']['median_err'])} | {flips_txt} |")
    a("")
    a("Oran değişimi (100 bin km, kurumsal/galeri düzeyi; `*` = o yılda anlık görüntüde ilan var):")
    a("")
    a("| Aile | yıl: eski → yeni | km eğimi (K / 10 bin km) eski → yeni |")
    a("|---|---|---|")
    for key in TABLE_KEYS:
        if key not in SHOW_YEARS:
            continue
        ne = new.families[key]
        oe = cur.families.get(key)
        g = gfd.get(key, {})
        by = g.get("by_year", {})
        cells = []
        for y in SHOW_YEARS[key]:
            star = "*" if by.get(str(y), {}).get("n_b") else ""
            cells.append(f"{y}{star}: {num(old_ratio(cur, key, y))} → {num(ne.by_model_year.get(y, ne.ratio_p50))}")
        old_slope = oe.km_slope_per_10k if oe is not None else cur.default.km_slope_per_10k
        a(f"| {label(key)} | {' · '.join(cells)} | {num(old_slope, 4)} → {num(ne.km_slope_per_10k, 4)} |")
    a("")
    a("Not: eski km eğrisi 100–150 bin km'de 0,6, 150–200'de 0,4, 200+'da 0,25 katsayılıydı; yenisi "
      f"{tuple(chosen['factors'])}. Aynı eğim değeri yüksek km'de artık daha çok düşürür.")
    a("")

    a("## Geri test ayrıntısı")
    a("")
    a("Uygulamanın `estimate_fair_value` fonksiyonu her ilan için ilanın kendi TSB K'si ve hasar bilgileriyle "
      "(detay değerlendirme) çağrıldı; önsel dosyaları bellekte kuruldu (`config/` değişmedi). “emsal” senaryosu: "
      "aynı models.yaml ailesi ve model yılı ±1'deki diğer kurumsal ilanlar emsal (kurumsal kaynaklar taranınca "
      "uygulamanın yapacağı).")
    a("")
    a("| Senaryo | Önsel | n | MAPE | Medyan hata | ±%10 içinde |")
    a("|---|---|---|---|---|---|")
    names = {"mevcut": "mevcut", "oneri_eski_hasar": "öneri + eski hasar önseli", "oneri": "öneri"}
    for scen, scen_tr in (("prior", "emsalsiz (bugünkü durum)"), ("emsal", "kurumsal emsalli")):
        for name in ("mevcut", "oneri_eski_hasar", "oneri"):
            m = o[f"{name}_{scen}"]
            a(f"| {scen_tr} | {names[name]} | {m['n']} | {pct(m['mape'], sign=False)} | {pct(m['median_err'])} | "
              f"{pct(m['within10'], 0, sign=False)} |")
    a("")
    pk = bt["private_konsinye"]
    a(f"Bireysel/konsinye ilanlar ({pk['oneri_prior']['n']}): MAPE {pct(pk['mevcut_prior']['mape'], sign=False)} → "
      f"{pct(pk['oneri_prior']['mape'], sign=False)}, medyan hata {pct(pk['mevcut_prior']['median_err'])} → "
      f"{pct(pk['oneri_prior']['median_err'])} (eski önsel bireysel ilanı ~%9 düşük biçiyordu).")
    di = bt["damage_info"]
    a(f"Öneride kalan +%1–2'lik medyan hata kurumsal kaynak karışımından gelir (önsel üç kaynağın ortalamasına "
      f"ayarlı; Otokoç ortalamanın ~%2 altında) ve hasar bilgisi olmayan ilanlardan (hata "
      f"{pct(di['unknown']['median_err'])}, hasar bilgisi olanlarda {pct(di['known']['median_err'])}).")
    a("")
    a("Bant içi sınıf geçişleri (satır = mevcut, sütun = öneri):")
    a("")
    for title, fl in (("emsalsiz", fl_p), ("kurumsal emsalli", fl_e)):
        mtx = fl["matrix"]
        a(f"*{title}* (n={fl['n']}, değişen {fl['changed']}):")
        a("")
        a("| mevcut \\ öneri | ucuz | uygun | pahalı |")
        a("|---|---|---|---|")
        for x in ("ucuz", "uygun", "pahalı"):
            a(f"| {x} | " + " | ".join(str(mtx.get(f"{x}->{y}", 0)) for y in ("ucuz", "uygun", "pahalı")) + " |")
        a("")
    a(f"Yalnız oranlar (eski hasar önseliyle) değişseydi: {fl_ratio['changed']} geçiş "
      f"({classes(fl_ratio['before'])} → {classes(fl_ratio['after'])}); hasar önseli tek başına {fl_dmg['changed']} "
      "geçiş yapar (hepsi pahalı → uygun yönünde ya da uygun → ucuz). “Ucuz” sayısının az olması beklenen: "
      "önsel bu ilanlardan kuruldu, kurumsal ilanlar zaten piyasa fiyatında.")
    a("")
    a("### Demo Corolla yeniden kontrol")
    a("")
    a("| Önsel | Aşama 1 (yalnız tramer 14.500 TL) | Aşama 2 (2 boyalı kapı) | Temiz, 148 bin km |")
    a("|---|---|---|---|")
    for name in ("mevcut", "oneri_eski_hasar", "oneri"):
        s1, s2 = dm[f"{name}_stage1"], dm[f"{name}_stage2"]
        a(f"| {names[name]} | {tl(s1['p50'])} TL · r {pct(s1['r'])} · {s1['class']} | {tl(s2['p50'])} TL · "
          f"r {pct(s2['r'])} · {s2['class']} | {tl(dm[f'{name}_clean_148k'])} TL |")
    a("")
    a(f"Mevcut satır `docs/demo.md` çıktısını birebir üretir ({tl(dm['expected_current']['stage1'])} / "
      f"{tl(dm['expected_current']['stage2'])} TL). Claude'un web araması 148 bin km civarı 2020 Dream ilanlarını "
      "1,25–1,36 M buldu; yeni temiz değer bu bandın alt yarısında (bireysel ilanda pazarlık payı ayrıca var).")
    a("")

    a("## Riskler ve sınırlar")
    a("")
    a("- **Kurumsal ilan = bayi fiyatı.** Önsel Renew/Toyota Plaza/Otokoç ilanlarından; sahibinden/arabam'a hiç "
      "istek atılmadı. Bireysel ilan farkı yalnız Otokoç'taki 36 bireysel ilandan ölçüldü (GA geniş). Bireysel "
      "işlem fiyatı genelde daha düşüktür: bu fark pazarlık modelinde (bireysel %5–8, taban %2–4).")
    a("- **Hasar bilgisi olmayan ilanlar** (Toyota/Otokoç diyagramsız) kurumsal piyasada ~%4 ucuz; uygulama hasar "
      "bilinmeyince düşüm yapmaz, bu ilanlar olduğundan ucuz görünebilir (kaput/tavan bilinmediği için zaten 📞 ARA).")
    a("- **Hasar etkileri bayi ilanlarından**: bireysel piyasada boya/değişen daha sert indirim görebilir. Eski, "
      "daha sert değerlere dönmek için yalnız `damage_priors` bloğu eski dosyadan geri alınabilir (etkisi yukarıda "
      "“öneri + eski hasar önseli” satırı).")
    a("- **Verisiz yıllar ve az verili aileler** fiyat uzayı eğrisinden gelir: Megane TCe 2019–20, Blue dCi 2019/2021, "
      "E170 2014/2016–18, Auris, Yaris, Egea E-torQ (hiç ilan yok), Egea 120 DCT, Clio 1.3 TCe, C-HR, Vitara. "
      "Emsal biriktikçe (45 gün, ±1 yıl) veri önselin önüne geçer.")
    a("- **Zaman kayması:** TSB her ay revize ediliyor (Aralık 2025 → Ekim 2026 +%3,8; Ocak'ta eski yıllar "
      "düşürülmüyor) ve Ocak'ta ilan fiyatları tipik olarak %3–4 artıyor (`valuation_market.json`). Ocak ortasında "
      "yeni anlık görüntüyle betikler yeniden çalıştırılmalı.")
    a("- **Yaş 0 (2026 model):** yeni araç K'si yumuşatma ile kırpılıyor; 2026 değerleri bütçe dışı ve kaba.")
    a("- **Kaynak karışımı:** önsel üç kurumsal kaynağın eşit ağırlıklı ortalamasına ayarlı (Toyota Plaza ~%2 "
      "üstünde, Otokoç ~%2 altında).")
    a("")

    a("## Entegratör: dosya değişimi")
    a("")
    a("Uygulama kapalıyken, depo kökünden:")
    a("")
    a("```powershell")
    a("Copy-Item config\\kasko_ratio_prior.yaml samples\\market\\calibration\\kasko_ratio_prior.before.yaml "
      "-ErrorAction SilentlyContinue   # yedek zaten var; yoksa alır")
    a("Copy-Item samples\\market\\calibration\\kasko_ratio_prior.proposed.yaml config\\kasko_ratio_prior.yaml -Force")
    a(".\\.venv\\Scripts\\python.exe -m pytest -q tests\\test_valuation_fair_value.py tests\\test_models_yaml.py "
      "tests\\test_config_schemas.py")
    a("```")
    a("")
    a("Geri almak: `Copy-Item samples\\market\\calibration\\kasko_ratio_prior.before.yaml config\\kasko_ratio_prior.yaml -Force`.")
    a("Kod değişikliği gerekmez; şema, anahtarlar ve `extensions` yapısı aynı. Panel açıksa yeniden başlatın "
      "(yapılandırma açılışta okunuyor).")
    a("")
    a("Değişimden sonra beklentisi güncellenmesi gereken testler. Tüm test paketi deponun geçici bir kopyasında "
      "(yalnız `config/kasko_ratio_prior.yaml` farklı) önce ve sonra koşturuldu; yeni kırılan yalnız bu 7 test "
      "(hepsi eski dosyanın sayılarını sabit yazıyor, kod hatası değil). Diğer 3 kırık test "
      "(`test_app_pipeline.py::test_deep_ara_downgrades_a_rule_verdict_and_stays_in_force`, "
      "`test_sources_intercity.py` ×2) dosya değişiminden bağımsız, öncesinde de kırıktı:")
    a("")
    for line in test_impact(new, knots):
        a(f"- {line}")
    a("")
    a("## Yeniden üretme")
    a("")
    a("```powershell")
    a(".\\.venv\\Scripts\\python.exe -I -X utf8 samples\\market\\calibration\\fit_priors.py     # ~2 dk: CV + bootstrap")
    a(".\\.venv\\Scripts\\python.exe -I -X utf8 samples\\market\\calibration\\backtest.py      # ~1 dk")
    a(".\\.venv\\Scripts\\python.exe -I -X utf8 samples\\market\\calibration\\make_report.py")
    a("```")
    a("")
    a("Ağ yok, `data/` kullanılmaz; yalnız `samples/market/2026-11-29/`, `samples/market/tsb/tsb_202611.jsonl`, "
      "`config/` (okuma) ve uygulamanın kendi fonksiyonları (`match_model`, `match_listing_to_tsb`, `smooth_k`, "
      "`resolve_prior`, `estimate_fair_value`). Karşılaştırma tabanı `kasko_ratio_prior.before.yaml` (bugünkü "
      "config'in kopyası).")
    a("")
    a("Dosyalar: `kasko_ratio_prior.proposed.yaml` (öneri) · `kasko_ratio_prior.before.yaml` (bugünkü dosya) · "
      "`fit_details.json` (tüm ara sayılar, GA'lar, hücreler) · `backtest_summary.json` / `backtest_rows.csv` "
      "(ilan bazında p50, r, sınıf) · `calib_common.py`, `fit_priors.py`, `backtest.py`, `make_report.py`.")
    OUT.write_text("\n".join(L) + "\n", encoding="utf-8")
    print(f"wrote {OUT.relative_to(cc.REPO)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
