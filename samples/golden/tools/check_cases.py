"""Validate the golden case files (structure and enum values) without running the pipeline.

Usage (from the repo root)::

    .\\.venv\\Scripts\\python.exe samples\\golden\\tools\\check_cases.py            # all cases
    .\\.venv\\Scripts\\python.exe samples\\golden\\tools\\check_cases.py --summary  # + coverage table

Only ``kelepir.core.enums`` is imported (frozen contract, no side effects), so this works while
the rest of the application is still being built. ``run_golden.py`` reuses :func:`validate_case`.
Exit code 0 = all files valid, 1 = at least one problem.
"""

from __future__ import annotations

import argparse
import re
import sys
from collections import Counter
from pathlib import Path
from typing import Any

import yaml

GOLDEN_DIR = Path(__file__).resolve().parents[1]
CASES_DIR = GOLDEN_DIR / "cases"
REPO_ROOT = GOLDEN_DIR.parents[1]
_SRC = REPO_ROOT / "src"
if str(_SRC) not in sys.path:
    sys.path.insert(0, str(_SRC))

from kelepir.core.enums import (  # noqa: E402  (path set up above)
    Category,
    Confidence,
    Delivery,
    FilterStep,
    GearboxClass,
    KeywordGroup,
    LpgState,
    Part,
    PriceStatus,
    SellerType,
    Severity,
    Tier,
)

# Turkish listing/report status words used in the case files -> PartStatus values.
STATUS_MAP: dict[str, str] = {
    "orijinal": "original",
    "boyali": "painted",
    "lokal_boyali": "local_painted",
    "degisen": "replaced",
    "sokulup_takilmis": "removed_refitted",
    "belirtilmemis": "unknown",
    "macunlu": "putty",
    "duzeltme": "straightened",
    "kaynakli": "welded",
    "boyasiz_gocuk": "pdr",
}

CHANNELS = ("user_text", "email_alert", "corporate", "extension")
LAYOUTS = ("table", "two_column", "grid", "scanned")
FILTER_STEPS = ("F1", "F2", "F3", "F4")
MATCHER_KEYS = {"step", "severity", "part", "code_any", "text_any", "soft"}
SPECIAL_NOT_KEYS = {"category", "stops_at", "keyword_group", "fact", "value", "lpg_state"}
FACT_FLAGS = {
    "heavy_damage", "flood_fire", "airbag_deployed", "taxi_commercial", "fleet_rental", "ma_plate",
    "otv_exempt_recent", "proxy_sale", "full_repaint", "film_ppf",
}
NORMALIZED_KEYS = {
    "price_status": {e.value for e in PriceStatus},
    "gearbox_class": {e.value for e in GearboxClass},
    "lpg": {e.value for e in LpgState},
    "tier": {e.value for e in Tier},
    "seller_type": {e.value for e in SellerType},
    "price_cash": None,  # int or null
    "row_level": None,   # bool
}
EXPECT_KEYS = {
    "stops_at", "stops_at_also_ok", "reject_reasons", "category", "category_also_ok", "rule_row",
    "rule_row_also_ok", "delivery", "must_include_reasons", "must_not_trigger", "call_questions_expected",
    "must_ask", "normalized", "notes", "spec_gap",
    # U15-U19 verdict flags (Evaluation.scores.extra) and the automatic Telegram card (README "Bayraklar")
    "hidden", "hidden_reason_any", "pending_detail", "price_band", "firsat", "favourite", "olur", "offer_tl",
    "first_action_any", "budget_tl", "maintenance_cost_tl", "auto_card", "awaits_patch",
    # U24/U25 (2026-11-30 evening): the rules' pre-computation, the provisional 'AI değerlendiriyor' and İnceleme
    "rule_category", "ai_pending", "inceleme", "inceleme_reason_any",
}
BOOL_FLAGS = ("hidden", "pending_detail", "firsat", "favourite", "ai_pending", "inceleme")
PRICE_BANDS = {"firsat", "alinir", "ara", "ara_dusuk", "alinmaz"}
OLUR_LEVELS = {"yuksek", "orta", "dusuk"}
AUTO_CARDS = {"none", "loud", "silent"}
# market = FairValue fixture of THIS listing (README "market"); dealer_p50_tl/calc/source are notes.
# app_prior_tl / calibration (2026-11-30): what the app's own prior gives for the car (TSB K x kasko
# prior, no comps) and why the fixture differs (user calibration, docs/kullanici-kalibrasyon.md).
MARKET_KEYS = {
    "p25_tl", "p50_tl", "p75_tl", "p50_clean_tl", "dealer_p50_tl", "n", "confidence", "k_tl", "k_history",
    "source", "calc", "app_prior_tl", "calibration",
}
INPUT_KEYS = {
    "channel", "url", "listing_title", "listing_date", "make", "model", "version", "model_year",
    "first_reg_year", "km", "price_tl", "price_text", "fuel", "gearbox_text", "body", "color",
    "engine_power", "warranty", "seller_type", "seller_text", "city", "district", "description", "damage",
    "ekspertiz", "badges",
}
# Corporate badges stored in RawListing.extra by the sources (Otokoç 'Rezerve Edildi', Toyota
# 'Rezerve'/'Satıldı').
BADGE_KEYS = {"reserved", "sold"}
EKSPERTIZ_KEYS = {
    "firm", "report_no", "date", "default_status", "structural_ok", "parts", "microns", "tramer_records",
    "tramer_none", "bolt_on_only", "obd", "tyres_mm", "comment", "not_checked_count",
}
PART_VALUES = {p.value for p in Part}
FILE_RE = re.compile(r"^(\d{3})-[a-z0-9-]+\.yaml$")


def _as_list(value: Any) -> list[Any]:
    if value is None:
        return []
    return value if isinstance(value, list) else [value]


def _check_parts(entries: Any, where: str, problems: list[str]) -> None:
    if entries is None:
        return
    if not isinstance(entries, list):
        problems.append(f"{where}: liste olmalı")
        return
    for item in entries:
        # 'note': the text next to the part (report column 'HASAR MEVCUTTUR', 'Plastik'), kept as evidence.
        if not isinstance(item, dict) or set(item) - {"part", "status", "note"}:
            problems.append(f"{where}: geçersiz öğe {item!r}")
            continue
        if "note" in item and not isinstance(item["note"], str):
            problems.append(f"{where}: note metin olmalı ({item!r})")
        if item.get("part") not in PART_VALUES:
            problems.append(f"{where}: bilinmeyen parça {item.get('part')!r}")
        if item.get("status") not in STATUS_MAP:
            problems.append(f"{where}: bilinmeyen durum {item.get('status')!r}")


def _check_ekspertiz(ek: Any, where: str, problems: list[str]) -> None:
    if ek is None:
        return
    if not isinstance(ek, dict):
        problems.append(f"{where}: sözlük olmalı")
        return
    for key in set(ek) - EKSPERTIZ_KEYS:
        problems.append(f"{where}: bilinmeyen alan {key!r}")
    if ek.get("default_status", "orijinal") not in STATUS_MAP:
        problems.append(f"{where}.default_status geçersiz")
    _check_parts(ek.get("parts"), f"{where}.parts", problems)
    for part, value in (ek.get("microns") or {}).items():
        if part not in PART_VALUES:
            problems.append(f"{where}.microns: bilinmeyen parça {part!r}")
        if not isinstance(value, int) or value <= 0:
            problems.append(f"{where}.microns.{part}: pozitif tamsayı olmalı")
    for rec in ek.get("tramer_records") or []:
        if not isinstance(rec, dict) or not isinstance(rec.get("amount_tl"), int):
            problems.append(f"{where}.tramer_records: amount_tl tamsayı olmalı ({rec!r})")
        elif rec.get("year") is not None and not isinstance(rec.get("year"), int):
            problems.append(f"{where}.tramer_records: year tamsayı olmalı")
    if ek.get("bolt_on_only") not in (None, True, False):
        problems.append(f"{where}.bolt_on_only: true/false/null olmalı")
    if ek.get("obd") is not None and not isinstance(ek.get("obd"), list):
        problems.append(f"{where}.obd: liste olmalı")


def _check_matcher(m: Any, where: str, problems: list[str], *, allow_special: bool = False) -> None:
    if not isinstance(m, dict) or not m:
        problems.append(f"{where}: boş/geçersiz eşleştirici {m!r}")
        return
    keys = set(m)
    special = keys & SPECIAL_NOT_KEYS
    if special:
        if not allow_special:
            problems.append(f"{where}: özel anahtar yalnız must_not_trigger'da olur ({sorted(special)})")
            return
        if "category" in m and m["category"] not in {c.value for c in Category}:
            problems.append(f"{where}: bilinmeyen kategori {m['category']!r}")
        if "stops_at" in m and m["stops_at"] not in FILTER_STEPS:
            problems.append(f"{where}: stops_at F1..F4 olmalı")
        if "keyword_group" in m and m["keyword_group"] not in {g.value for g in KeywordGroup}:
            problems.append(f"{where}: bilinmeyen keyword_group {m['keyword_group']!r}")
        if "fact" in m and (m["fact"] not in FACT_FLAGS or "value" not in m):
            problems.append(f"{where}: fact bilinen bir FactSheet bayrağı olmalı ve value içermeli")
        if "lpg_state" in m and m["lpg_state"] not in {s.value for s in LpgState}:
            problems.append(f"{where}: bilinmeyen lpg_state")
        if keys - SPECIAL_NOT_KEYS:
            problems.append(f"{where}: özel anahtar ile eşleştirici anahtarı karışmış")
        return
    for key in keys - MATCHER_KEYS:
        problems.append(f"{where}: bilinmeyen eşleştirici anahtarı {key!r}")
    for value in _as_list(m.get("step")):
        if value not in {s.value for s in FilterStep}:
            problems.append(f"{where}: bilinmeyen step {value!r}")
    for value in _as_list(m.get("severity")):
        if value not in {s.value for s in Severity}:
            problems.append(f"{where}: bilinmeyen severity {value!r}")
    for value in _as_list(m.get("part")):
        if value not in PART_VALUES:
            problems.append(f"{where}: bilinmeyen parça {value!r}")
    for key in ("code_any", "text_any"):
        if key in m and (not isinstance(m[key], list) or not all(isinstance(x, str) for x in m[key])):
            problems.append(f"{where}.{key}: metin listesi olmalı")
    if not keys & {"step", "severity", "part", "code_any", "text_any"}:
        problems.append(f"{where}: en az bir eşleşme alanı gerekli")


def _check_expect(exp: Any, where: str, problems: list[str], *, followup: bool = False) -> None:
    if not isinstance(exp, dict):
        problems.append(f"{where}: sözlük olmalı")
        return
    for key in set(exp) - EXPECT_KEYS:
        problems.append(f"{where}: bilinmeyen alan {key!r}")
    stops = exp.get("stops_at")
    if stops not in (None, *FILTER_STEPS):
        problems.append(f"{where}.stops_at: F1..F4 ya da null olmalı")
    for alt in _as_list(exp.get("stops_at_also_ok")):
        if alt not in (None, *FILTER_STEPS):
            problems.append(f"{where}.stops_at_also_ok: geçersiz {alt!r}")
    cat = exp.get("category")
    valid_cats = {c.value for c in Category}
    if stops is None and cat not in valid_cats:
        problems.append(f"{where}.category: F1–F4'ü geçen vakada geçerli kategori gerekli")
    if stops is not None and cat is not None:
        problems.append(f"{where}.category: F1–F4'te duran vakada null olmalı")
    for alt in _as_list(exp.get("category_also_ok")):
        if alt not in valid_cats:
            problems.append(f"{where}.category_also_ok: geçersiz {alt!r}")
    row = exp.get("rule_row")
    if row is not None and (not isinstance(row, int) or not 1 <= row <= 10):
        problems.append(f"{where}.rule_row: 1..10 olmalı")
    if row is not None and stops is not None:
        problems.append(f"{where}.rule_row: duran vakada olmaz")
    for alt in _as_list(exp.get("rule_row_also_ok")):
        if not isinstance(alt, int) or not 1 <= alt <= 10:
            problems.append(f"{where}.rule_row_also_ok: 1..10 olmalı ({alt!r})")
    if exp.get("rule_row_also_ok") and row is None:
        problems.append(f"{where}.rule_row_also_ok: rule_row olmadan anlamsız")
    delivery = exp.get("delivery")
    if delivery is not None:
        if delivery not in {d.value for d in Delivery}:
            problems.append(f"{where}.delivery: loud/bundle/silent olmalı ({delivery!r})")
        if stops is not None:
            problems.append(f"{where}.delivery: duran vakada olmaz")
    if not isinstance(exp.get("call_questions_expected", False), bool):
        problems.append(f"{where}.call_questions_expected: bool olmalı")
    for i, m in enumerate(exp.get("reject_reasons") or []):
        _check_matcher(m, f"{where}.reject_reasons[{i}]", problems)
    if exp.get("reject_reasons") and stops is None:
        problems.append(f"{where}.reject_reasons: yalnız duran vakada anlamlı")
    for i, m in enumerate(exp.get("must_include_reasons") or []):
        _check_matcher(m, f"{where}.must_include_reasons[{i}]", problems)
    for i, m in enumerate(exp.get("must_not_trigger") or []):
        _check_matcher(m, f"{where}.must_not_trigger[{i}]", problems, allow_special=True)
    for i, m in enumerate(exp.get("must_ask") or []):
        if not isinstance(m, dict) or not set(m) <= {"code_any", "text_any", "soft"} or not m:
            problems.append(f"{where}.must_ask[{i}]: yalnız code_any/text_any/soft")
    norm = exp.get("normalized") or {}
    if not isinstance(norm, dict):
        problems.append(f"{where}.normalized: sözlük olmalı")
        norm = {}
    for key, value in norm.items():
        if key not in NORMALIZED_KEYS:
            problems.append(f"{where}.normalized: bilinmeyen alan {key!r}")
            continue
        allowed = NORMALIZED_KEYS[key]
        for item in _as_list(value) if value is not None else [None]:
            if allowed is None:
                if key == "price_cash" and item is not None and not isinstance(item, int):
                    problems.append(f"{where}.normalized.price_cash: tamsayı/null olmalı")
                if key == "row_level" and not isinstance(item, bool):
                    problems.append(f"{where}.normalized.row_level: bool olmalı")
            elif item not in allowed:
                problems.append(f"{where}.normalized.{key}: geçersiz değer {item!r}")
    if followup and stops is not None:
        problems.append(f"{where}: takip beklentisi şu an yalnız F5 sonucu için tanımlı")
    _check_flags(exp, where, problems)


def _int_pair(value: Any) -> bool:
    return isinstance(value, list) and len(value) == 2 and all(isinstance(v, int) for v in value) and value[0] <= value[1]


def _check_flags(exp: dict[str, Any], where: str, problems: list[str]) -> None:
    """U15-U19 verdict flags and the automatic card (types and allowed values)."""
    for key in BOOL_FLAGS:
        if key in exp and not isinstance(exp[key], bool):
            problems.append(f"{where}.{key}: true/false olmalı")
    for value in _as_list(exp.get("rule_category")):
        if value not in {c.value for c in Category}:
            problems.append(f"{where}.rule_category: geçersiz {value!r}")
    for key in ("hidden_reason_any", "first_action_any", "inceleme_reason_any"):
        if key in exp and (not isinstance(exp[key], list) or not all(isinstance(x, str) for x in exp[key])):
            problems.append(f"{where}.{key}: metin listesi olmalı")
    for value in _as_list(exp.get("price_band")):
        if value not in PRICE_BANDS:
            problems.append(f"{where}.price_band: {sorted(PRICE_BANDS)} olmalı ({value!r})")
    for value in _as_list(exp.get("olur")):
        if value not in OLUR_LEVELS:
            problems.append(f"{where}.olur: {sorted(OLUR_LEVELS)} olmalı ({value!r})")
    if "offer_tl" in exp and exp["offer_tl"] is not None and not _int_pair(exp["offer_tl"]):
        problems.append(f"{where}.offer_tl: [alt, üst] tamsayı ya da null olmalı")
    if "maintenance_cost_tl" in exp and exp["maintenance_cost_tl"] is not None and not _int_pair(
        exp["maintenance_cost_tl"]
    ):
        problems.append(f"{where}.maintenance_cost_tl: [alt, üst] tamsayı ya da null olmalı")
    if "budget_tl" in exp and not isinstance(exp["budget_tl"], int):
        problems.append(f"{where}.budget_tl: tamsayı olmalı")
    if "auto_card" in exp and exp["auto_card"] not in AUTO_CARDS:
        problems.append(f"{where}.auto_card: {sorted(AUTO_CARDS)} olmalı")
    if "awaits_patch" in exp and (not isinstance(exp["awaits_patch"], str) or not exp["awaits_patch"].strip()):
        problems.append(f"{where}.awaits_patch: yama adı (metin) olmalı")
    if exp.get("stops_at") is not None and any(k in exp for k in ("pending_detail", "price_band", "firsat", "olur",
                                                                   "ai_pending", "inceleme", "rule_category")):
        problems.append(f"{where}: F1–F4'te duran vakada F5 bayrağı olmaz")


def validate_case(case: Any, filename: str) -> list[str]:
    """Return a list of Turkish problem descriptions (empty = valid)."""
    problems: list[str] = []
    match = FILE_RE.match(filename)
    if not match:
        problems.append("dosya adı NNN-kisa-ad.yaml olmalı")
    if not isinstance(case, dict):
        return [*problems, "üst düzey sözlük değil"]
    if match and str(case.get("id")) != match.group(1):
        problems.append(f"id ({case.get('id')!r}) dosya adıyla uyuşmuyor")
    for key in ("id", "title", "why", "input", "expect"):
        if key not in case:
            problems.append(f"zorunlu alan eksik: {key}")
    for key in set(case) - {"id", "title", "why", "input", "market", "artifacts", "expect", "followup"}:
        problems.append(f"bilinmeyen üst alan {key!r}")
    inp = case.get("input") or {}
    if not isinstance(inp, dict):
        return [*problems, "input sözlük olmalı"]
    for key in set(inp) - INPUT_KEYS:
        problems.append(f"input: bilinmeyen alan {key!r}")
    if inp.get("channel") not in CHANNELS:
        problems.append(f"input.channel geçersiz: {inp.get('channel')!r}")
    if inp.get("price_tl") is None and not inp.get("price_text"):
        problems.append("input: price_tl ya da price_text gerekli")
    if inp.get("price_tl") is not None and not isinstance(inp.get("price_tl"), int):
        problems.append("input.price_tl tamsayı olmalı")
    for key in ("model_year", "km", "first_reg_year"):
        if inp.get(key) is not None and not isinstance(inp.get(key), int):
            problems.append(f"input.{key} tamsayı olmalı")
    if inp.get("seller_type") is not None and inp.get("seller_type") not in {s.value for s in SellerType}:
        problems.append(f"input.seller_type geçersiz: {inp.get('seller_type')!r}")
    url = inp.get("url")
    if url is not None and not str(url).startswith("https://"):
        problems.append("input.url https:// ile başlamalı (asla açılmaz)")
    damage = inp.get("damage") or {}
    if damage:
        for key in set(damage) - {"default", "parts", "tramer_tl", "tramer_text", "heavy_damage_text"}:
            problems.append(f"input.damage: bilinmeyen alan {key!r}")
        if damage.get("default") is not None and damage.get("default") not in STATUS_MAP:
            problems.append("input.damage.default geçersiz")
        _check_parts(damage.get("parts"), "input.damage.parts", problems)
    _check_ekspertiz(inp.get("ekspertiz"), "input.ekspertiz", problems)
    badges = inp.get("badges")
    if badges is not None:
        if not isinstance(badges, dict) or set(badges) - BADGE_KEYS or not all(
            isinstance(v, bool) for v in badges.values()
        ):
            problems.append("input.badges: {reserved: bool, sold: bool} olmalı")
        elif inp.get("channel") != "corporate":
            problems.append("input.badges yalnız kurumsal kaynakta olur")
    market = case.get("market")
    if market is not None:
        for key in set(market) - MARKET_KEYS:
            problems.append(f"market: bilinmeyen alan {key!r}")
        try:
            p25, p50, p75 = int(market["p25_tl"]), int(market["p50_tl"]), int(market["p75_tl"])
            if not p25 <= p50 <= p75:
                problems.append("market: p25 ≤ p50 ≤ p75 olmalı")
            clean = market.get("p50_clean_tl")
            if clean is not None and (not isinstance(clean, int) or clean < p50):
                problems.append("market.p50_clean_tl: tamsayı ve ≥ p50_tl olmalı (hasar düşülmemiş değer)")
        except (KeyError, TypeError, ValueError):
            problems.append("market: p25_tl/p50_tl/p75_tl tamsayı olmalı")
        for key in ("dealer_p50_tl", "k_tl", "app_prior_tl"):
            if market.get(key) is not None and not isinstance(market.get(key), int):
                problems.append(f"market.{key}: tamsayı ya da null olmalı")
        if market.get("calibration") is not None and not isinstance(market.get("calibration"), str):
            problems.append("market.calibration: metin olmalı")
        if market.get("confidence") not in {c.value for c in Confidence}:
            problems.append("market.confidence geçersiz")
        if not isinstance(market.get("n"), int):
            problems.append("market.n tamsayı olmalı")
    artifacts = case.get("artifacts")
    if artifacts is not None:
        if artifacts.get("ekspertiz_pdf") not in (None, *LAYOUTS):
            problems.append("artifacts.ekspertiz_pdf geçersiz")
        if artifacts.get("ekspertiz_pdf") and not inp.get("ekspertiz"):
            problems.append("artifacts.ekspertiz_pdf için input.ekspertiz gerekli")
    exp = case.get("expect")
    _check_expect(exp, "expect", problems)
    if isinstance(exp, dict):
        for key in ("reject_reasons", "must_include_reasons", "must_not_trigger", "call_questions_expected", "notes"):
            if key not in exp:
                problems.append(f"expect.{key} eksik (boşsa [] yazın)")
    if isinstance(exp, dict) and exp.get("stops_at") is None and market is None:
        problems.append("F1–F4'ü geçen vaka için market (değerleme varsayımı) gerekli")
    followup = case.get("followup")
    if followup is not None:
        if not isinstance(followup, dict):
            problems.append("followup sözlük olmalı")
        else:
            for key in set(followup) - {"label", "note", "note_source", "ekspertiz", "expect"}:
                problems.append(f"followup: bilinmeyen alan {key!r}")
            if not followup.get("note") and not followup.get("ekspertiz"):
                problems.append("followup: note ya da ekspertiz gerekli")
            if followup.get("note_source", "seller_phone") not in ("seller_phone", "user"):
                problems.append("followup.note_source seller_phone/user olmalı")
            _check_ekspertiz(followup.get("ekspertiz"), "followup.ekspertiz", problems)
            _check_expect(followup.get("expect"), "followup.expect", problems, followup=True)
    return problems


def load_case_files(cases_dir: Path = CASES_DIR) -> list[tuple[Path, Any]]:
    """All case files sorted by name, parsed with ``yaml.safe_load``."""
    out: list[tuple[Path, Any]] = []
    for path in sorted(cases_dir.glob("*.yaml")):
        with path.open(encoding="utf-8") as fh:
            out.append((path, yaml.safe_load(fh)))
    return out


def _price_cash(inp: dict[str, Any]) -> int | None:
    if isinstance(inp.get("price_tl"), int):
        return int(inp["price_tl"])
    digits = re.sub(r"[^\d]", "", str(inp.get("price_text") or ""))
    return int(digits) if digits else None


def summary(cases: list[tuple[Path, Any]]) -> None:
    """Print coverage counts and r for every F5 case (sanity check of the notes).

    r = price / p50 - 1 with the listing-level p50; r_temiz uses p50_clean_tl (row 4); r_bayi uses
    dealer_p50_tl (the clean dealer reference) to show how far the result is from the dealer reading.
    The price is ``expect.normalized.price_cash`` when the case states it (KDV-corrected, or null for
    peşinat/placeholder/belirsiz prices), else the raw amount in the input.
    """
    stops = Counter()
    cats = Counter()
    gaps = []
    print("\nF5 vakaları: r = fiyat / p50 − 1 (r_temiz: p50_clean_tl, r_bayi: dealer_p50_tl)")
    for path, case in cases:
        exp = case.get("expect") or {}
        stops[exp.get("stops_at") or "F5"] += 1
        if exp.get("stops_at") is None:
            cats[exp.get("category")] += 1
            normalized = exp.get("normalized") or {}
            price = normalized["price_cash"] if "price_cash" in normalized else _price_cash(case["input"])
            market = case.get("market") or {}
            if price is None:
                print(f"  {case['id']}  {exp.get('category'):<14} satır {exp.get('rule_row')!s:<4} r yok (nakit fiyat yok)")
            elif market.get("p50_tl"):
                r = price / int(market["p50_tl"]) - 1
                extra = ""
                if market.get("p50_clean_tl"):
                    extra += f"  r_temiz = {price / int(market['p50_clean_tl']) - 1:+.1%}"
                if market.get("dealer_p50_tl"):
                    extra += f"  r_bayi = {price / int(market['dealer_p50_tl']) - 1:+.1%}"
                print(f"  {case['id']}  {exp.get('category'):<14} satır {exp.get('rule_row')!s:<4} r = {r:+.1%}{extra}")
        if exp.get("spec_gap") or ((case.get("followup") or {}).get("expect") or {}).get("spec_gap"):
            gaps.append(case["id"])
    print("\nDurma adımı:", dict(sorted(stops.items())))
    print("Kategori:", dict(sorted(cats.items())))
    print("Spec boşluğu olan vakalar:", ", ".join(gaps))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Golden vaka dosyalarını doğrular.")
    parser.add_argument("--summary", action="store_true", help="kapsam ve r özetini yazdır")
    args = parser.parse_args(argv)
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    cases = load_case_files()
    bad = 0
    ids = Counter(str((c or {}).get("id")) for _, c in cases)
    for path, case in cases:
        problems = validate_case(case, path.name)
        if ids[str((case or {}).get("id"))] > 1:
            problems.append("id tekrar ediyor")
        if problems:
            bad += 1
            print(f"HATA {path.name}:")
            for p in problems:
                print(f"   - {p}")
    print(f"{len(cases)} vaka dosyası, {bad} sorunlu.")
    if args.summary:
        summary(cases)
    return 1 if bad else 0


if __name__ == "__main__":
    raise SystemExit(main())
