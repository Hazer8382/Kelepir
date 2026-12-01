#!/usr/bin/env python
"""M5 - tonight's candidate list and market calibration (Kelepir Radar, snapshot 2026-11-29).

Inputs (read-only):
  samples/market/<date>/{renew,toyota,otokoc}/listings.jsonl  corporate snapshots (M1-M3)
  samples/market/<date>/renew/pdfs/*.pdf                       3 ekspertiz PDFs (facts overlay)
  samples/market/tsb/tsb_202611.jsonl, priority_types.json     TSB kasko list Nov 2026 (M4)
  config/kasko_ratio_prior.yaml, config/cities.yaml            priors, Konya distances

Outputs (samples/market/<date>/):
  candidates.json    F1-F5 result per listing with reason codes, near misses, funnel
  price_points.csv   one row per in-scope listing (model list + automatic + no LPG, any price)
  kasko_ratios.json  ask/kasko per family and model year, compared with the prior file
  RAPOR.md           short Turkish report for the user

Offline only: no network, no imports from the app package (it is being written concurrently).
Deterministic output. Run from the repo root:
    .\\.venv\\Scripts\\python.exe -I scripts/market/analyze_snapshot.py
"""

from __future__ import annotations

import argparse
import csv
import hashlib
import io
import json
import math
import re
import statistics
import sys
import unicodedata
import warnings
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from datetime import date, datetime
from pathlib import Path
from typing import Any

import yaml
from rapidfuzz import fuzz

REPO = Path(__file__).resolve().parents[2]
TSB_DIR = REPO / "samples" / "market" / "tsb"
CONFIG_DIR = REPO / "config"
DEFAULT_SNAPSHOT = "2026-11-29"
TODAY = date(2026, 11, 29)

# ------------------------------------------------------------------ user rules (docs/spec.md 0)
BAND_MIN, BAND_MAX = 950_000, 1_300_000          # F2 asking-price band
CAP = 1_150_000                                   # F5: after negotiation, car price only

# ------------------------------------------------------------------ negotiation priors
# spec 6.5: corporate_fixed 0-2 %, private 5-8 % (2-4 % floor). Renew evidence: the hidden
# 'satisfiyatimin' field is a median 1.1 % under the shown price (renew/notes.md). No public
# statement of Renew/Toyota/Otokoc negotiation policy was found (web search 2026-11-29);
# Nov 2026 press: dealers bargain less than private sellers. Discount d ~ Normal(mean, sd),
# truncated at [0, max]; P(final <= CAP) = P(d >= 1 - CAP/price).
NEGOTIATION: dict[str, dict[str, Any]] = {
    "renew": {"mean": 0.015, "sd": 0.009, "max": 0.04, "label": "Renew bayisi ~%1,5 (%0-3)"},
    "toyota": {"mean": 0.015, "sd": 0.010, "max": 0.04, "label": "Toyota Plaza bayisi ~%1,5 (%0-3)"},
    "otokoc": {"mean": 0.0075, "sd": 0.006, "max": 0.025, "label": "Otokoç (sabit fiyat) ~%0,75 (%0-2)"},
    "konsinye": {"mean": 0.03, "sd": 0.012, "max": 0.06, "label": "konsinye (sahibi bireysel) ~%3"},
    "private": {"mean": 0.05, "sd": 0.0175, "max": 0.10, "label": "bireysel satıcı ~%5 (%2-8)"},
}
P_OK, P_MAYBE = 0.5, 0.2                          # spec 6.6 rows 6 and 8
DIKKAT_R_MAX = -0.15                              # spec 6.5: P3/P4 detail threshold -15 pp
RISKY_R_MAX = -0.22                               # spec 6.6 row 4 (only X findings)
# spec 6.6 row 10 rejects 'pahalı' listings; corporate asks sit at market, so only clear
# overpricing is rejected: > +10 % vs the comps-based fair price (> +15 % when comps are few).
EXPENSIVE_R_MIN = {"orta": 0.10, "düşük": 0.15}
PRIOR_WEIGHT_DEFAULT = 8                          # kasko_ratio_prior.yaml: virtual comps
# spec 6.3 CPI fallback: claim year-end TL -> Nov 2026 TL. Older claims capped at the 2019 factor.
CPI_TO_NOV2026 = {2019: 10.0, 2020: 8.9, 2021: 6.5, 2022: 3.9, 2023: 2.4, 2024: 1.65, 2025: 1.26, 2026: 1.0}
RATIO_SANE = (0.40, 2.00)                         # ask/kasko outside this = match or data error

SOURCE_LABEL = {"renew": "Renew", "toyota": "Toyota Xchange", "otokoc": "Otokoç"}

# ================================================================== text helpers
_FOLD = str.maketrans({"ı": "i", "İ": "i", "I": "i", "ş": "s", "Ş": "s", "ğ": "g", "Ğ": "g",
                       "ç": "c", "Ç": "c", "ö": "o", "Ö": "o", "ü": "u", "Ü": "u", "â": "a",
                       "î": "i", "û": "u", "é": "e", "ë": "e", "ò": "o"})


def nfc(text: Any) -> Any:
    """Renew writes 'İ' decomposed (I + U+0307); recompose for display and matching."""
    return unicodedata.normalize("NFC", text) if isinstance(text, str) else text


def fold(text: Any) -> str:
    """Turkish folding for matching only (spec 5.2)."""
    if not text:
        return ""
    t = unicodedata.normalize("NFC", str(text)).translate(_FOLD).lower()
    t = "".join(ch for ch in unicodedata.normalize("NFKD", t) if not unicodedata.combining(ch))
    t = re.sub(r"(?<=\d),(?=\d)", ".", t)
    return re.sub(r"\s+", " ", t).strip()


def has(text: str, *phrases: str) -> bool:
    """Whole-token phrase match on folded text (never a raw substring; spec 1.4)."""
    for phrase in phrases:
        wanted = fold(phrase)
        if wanted and re.search(rf"(?<![0-9a-z]){re.escape(wanted)}(?![0-9a-z])", text):
            return True
    return False


def displacement(text: str) -> float | None:
    m = re.search(r"(?<![0-9.])([0-6]\.\d{1,2})(?![0-9])", text)
    return float(m.group(1)) if m else None


def power_hp(text: str) -> int | None:
    m = re.search(r"(?<![0-9.])(\d{2,3})\s?(?:hp|ps|bg|bhp)(?![a-z])", text)
    if not m:
        m = re.search(r"(?:tce|dci|bluedci|mjet|m\.jet|multijet|tsi|tdi|crdi|hp:)\s?(\d{2,3})(?![0-9])", text)
    if m:
        value = int(m.group(1))
        return value if 50 <= value <= 400 else None
    return None


def slug(text: str) -> str:
    return re.sub(r"[^0-9a-z]+", "_", fold(text)).strip("_")


def tl(n: int | float | None) -> str:
    return "-" if n is None else f"{int(round(n)):,}".replace(",", ".")


def pct(x: float | None, digits: int = 1, sign: bool = False) -> str:
    if x is None:
        return "-"
    value = x * 100
    text = f"{value:+.{digits}f}" if sign else f"{value:.{digits}f}"
    return "%" + text.replace(".", ",")


def mtl(n: int | float | None) -> str:
    return "-" if n is None else f"{n / 1e6:.2f}".replace(".", ",") + " M"


def quantile(values: list[float], q: float) -> float | None:
    if not values:
        return None
    xs = sorted(values)
    if len(xs) == 1:
        return xs[0]
    pos = (len(xs) - 1) * q
    lo = math.floor(pos)
    hi = math.ceil(pos)
    return xs[lo] + (xs[hi] - xs[lo]) * (pos - lo)


def sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def load_jsonl(path: Path) -> list[dict[str, Any]]:
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


# ================================================================== reference data
def load_cities(path: Path) -> dict[str, tuple[str, int]]:
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    index: dict[str, tuple[str, int]] = {}
    for city in data["cities"]:
        entry = (city["name"], int(city["distance_km"]))
        index[fold(city["name"])] = entry
        for alias in city.get("aliases") or []:
            index.setdefault(fold(alias), entry)
    return index


def resolve_city(raw: str | None, index: dict[str, tuple[str, int]]) -> tuple[str | None, int | None]:
    if not raw:
        return None, None
    key = fold(nfc(raw))
    for candidate in (key, key.replace(" ", ""), key.split("/")[0].strip(), key.split(" ")[0]):
        if candidate in index:
            return index[candidate]
    return nfc(raw), None


# ================================================================== listing model
@dataclass
class Car:
    id: str
    source: str
    url: str
    title: str
    make: str
    model: str
    version: str
    year: int | None
    km: int | None
    price: int | None
    gearbox: str
    gearbox_raw: str | None
    gearbox_basis: str               # source agent's rule: 'token:...' = read from the text
    fuel: str
    body: str | None
    city: str | None
    distance_km: int | None
    dealer: str | None
    plate: str | None
    seller: str                      # corporate | private | konsinye
    parts: dict[str, str] | None     # canonical part -> status; None = no panel data at all
    damage_basis: str
    tramer_tl: int | None
    tramer_records: list[dict[str, Any]] | None
    tramer_query_date: str | None
    damage_count: int | None
    heavy_damage: bool | None
    micro: list[tuple[str, str]]
    lpg_cue: bool
    acquisition: str | None          # renew 'alissekli' (folded)
    hidden_min_price: int | None     # renew 'satisfiyatimin' if plausible
    data_level: str                  # detail | list
    lcv_hint: bool
    pdf_facts: list[dict[str, Any]] = field(default_factory=list)
    duplicates: list[str] = field(default_factory=list)
    res: dict[str, Any] = field(default_factory=dict)

    @property
    def text(self) -> str:
        return fold(f"{self.make} {self.model} {self.version} {self.title}")

    @property
    def model_text(self) -> str:
        return fold(f"{self.model} {self.version}")


PART_TR = {
    "hood": "kaput", "roof": "tavan", "trunk_lid": "bagaj kapağı", "front_bumper": "ön tampon",
    "rear_bumper": "arka tampon", "front_left_fender": "sol ön çamurluk",
    "front_right_fender": "sağ ön çamurluk", "rear_left_fender": "sol arka çamurluk",
    "rear_right_fender": "sağ arka çamurluk", "front_left_door": "sol ön kapı",
    "front_right_door": "sağ ön kapı", "rear_left_door": "sol arka kapı",
    "rear_right_door": "sağ arka kapı", "sill_left": "sol marşpiyel", "sill_right": "sağ marşpiyel",
    "headlight_left": "sol far", "headlight_right": "sağ far", "taillight_left": "sol stop",
    "taillight_right": "sağ stop", "door_panel_left": "sol kapı paneli",
    "door_panel_right": "sağ kapı paneli",
}
MICRO_TR = {"gocuk": "göçük", "ezik": "ezik", "hasarli": "hasar", "kirik": "kırık", "catlak": "çatlak",
            "dolu hasari": "dolu izi", "cizik": "çizik", "surtme": "sürtme"}
STATUS_TR = {"boyali": "boyalı", "lokal_boyali": "lokal boyalı", "degisen": "değişen",
             "sokulup_takilmis": "sökülüp takılmış", "belirtilmemis": "belirtilmemiş", "orijinal": "orijinal"}
VALID_STATUS = set(STATUS_TR)
MAIN_PANELS = ["hood", "roof", "trunk_lid", "front_left_fender", "front_right_fender",
               "rear_left_fender", "rear_right_fender", "front_left_door", "front_right_door",
               "rear_left_door", "rear_right_door"]
PAINT = {"boyali", "lokal_boyali"}
WORKED = {"boyali", "lokal_boyali", "degisen"}

TOYOTA_PARTS = {
    "sag_marspiyel": "sill_right", "sol_marspiyel": "sill_left", "sag_on_kapi": "front_right_door",
    "sag_arka_kapi": "rear_right_door", "sol_on_kapi": "front_left_door",
    "sol_arka_kapi": "rear_left_door", "sag_on_camurluk": "front_right_fender",
    "sag_arka_camurluk": "rear_right_fender", "sol_on_camurluk": "front_left_fender",
    "sol_arka_camurluk": "rear_left_fender", "on_tampon": "front_bumper", "arka_tampon": "rear_bumper",
    "kaput": "hood", "tavan": "roof", "bagaj_kapagi": "trunk_lid",
}
OTOKOC_PARTS = {
    "on tampon": "front_bumper", "arka tampon": "rear_bumper", "motor kaputu": "hood",
    "bagaj kaputu": "trunk_lid", "bagaj kapagi": "trunk_lid", "tavan": "roof",
    "sol on kapi": "front_left_door", "sol onkapi": "front_left_door",
    "sol arka kapi": "rear_left_door", "sol arkakapi": "rear_left_door",
    "sag on kapi": "front_right_door", "sag onkapi": "front_right_door",
    "sag arka kapi": "rear_right_door", "sag arkakapi": "rear_right_door",
    "sol on camurluk": "front_left_fender", "sag on camurluk": "front_right_fender",
    "sol arka camurluk": "rear_left_fender", "sag arka camurluk": "rear_right_fender",
    "sol marspiyel": "sill_left", "sag marspiyel": "sill_right",
    "sol kapi paneli": "door_panel_left", "sag kapi paneli": "door_panel_right",
}


def norm_fuel(raw: str | None) -> str:
    value = fold(raw)
    if not value:
        return "unknown"
    if "lpg" in value:
        return "lpg"
    if value in ("cng",):
        return "cng"
    if value in ("mhev", "hafif_hibrit"):
        return "hafif_hibrit"
    if value in ("benzin", "dizel", "hibrit", "elektrik"):
        return value
    return value


def norm_body(raw: str | None) -> str | None:
    value = fold(raw)
    if not value:
        return None
    if value in ("hatchback", "hb") or value.startswith("hatchback"):
        return "hatchback"
    if value.startswith("sedan"):
        return "sedan"
    if value in ("station wagon", "station_wagon") or value.startswith("station"):
        return "station_wagon"
    if value in ("suv", "suv lwb", "4x2", "4x4", "awd", "crossover"):
        return "suv" if value != "crossover" else "crossover"
    if value in ("van", "camlivan", "truck", "minibus", "pickup", "panelvan", "kamyonet"):
        return "lcv"
    return value


def norm_status(raw: str | None) -> str:
    value = fold(raw).replace(" ", "_")
    return value if value in VALID_STATUS else "belirtilmemis"


# ---------------------------------------------------------------- per-source loaders
def _plate(raw: str | None) -> str | None:
    if not raw:
        return None
    value = re.sub(r"\s+", "", str(raw)).upper()
    return value or None


def load_renew(path: Path, cities: dict) -> list[Car]:
    cars = []
    for r in load_jsonl(path):
        rr = r.get("raw_ref") or {}
        parts = {d["part"]: norm_status(d["status"]) for d in r.get("damage_parts") or []}
        acq = fold(rr.get("alissekli"))
        seller = "konsinye" if "konsi" in acq else "corporate"
        hidden = rr.get("satisfiyatimin")
        price = r.get("price_tl")
        if not (isinstance(hidden, (int, float)) and price and 0.80 <= hidden / price <= 1.0):
            hidden = None  # renew/notes.md: values outside 80-100 % of the price are typos
        city, dist = resolve_city(r.get("city"), cities)
        cars.append(Car(
            id=f"renew:{rr.get('renew_id')}", source="renew", url=r["url"], title=nfc(r.get("title") or ""),
            make=nfc(r.get("make") or ""), model=nfc(r.get("model") or ""),
            version=nfc(r.get("version") or ""),
            year=r.get("model_year"), km=r.get("km"), price=price, gearbox=r.get("gearbox_type") or "unknown",
            gearbox_raw=r.get("gearbox_raw"), gearbox_basis=str(rr.get("gearbox_basis") or ""),
            fuel=norm_fuel(r.get("fuel")), body=norm_body(r.get("body")),
            city=city, distance_km=dist, dealer=nfc(r.get("dealer")), plate=_plate(r.get("plate")),
            seller=seller, parts=parts or None, damage_basis="renew_eksper_kodlari" if parts else "yok",
            tramer_tl=r.get("tramer_tl"), tramer_records=None, tramer_query_date=None,
            damage_count=r.get("damage_count"), heavy_damage=r.get("heavy_damage"), micro=[],
            lpg_cue=bool(rr.get("lpg_detected")), acquisition=acq or None,
            hidden_min_price=int(hidden) if hidden else None,
            data_level="detail" if "detail" in (rr.get("data_from") or "") else "list",
            lcv_hint=fold(rr.get("binekticari")) in ("hafif ticari", "ticari"),
        ))
    return cars


def load_toyota(path: Path, cities: dict) -> list[Car]:
    cars = []
    for r in load_jsonl(path):
        rr = r.get("raw_ref") or {}
        eks = rr.get("ekspertiz") or {}
        parts = None
        if r.get("damage_parts"):
            parts = {TOYOTA_PARTS.get(d["part"], d["part"]): norm_status(d["status"])
                     for d in r["damage_parts"]}
        records = eks.get("tramer_records") or None
        city, dist = resolve_city(r.get("city"), cities)
        cars.append(Car(
            id=f"toyota:{rr.get('uuid')}", source="toyota", url=r["url"], title=nfc(r.get("title") or ""),
            make=nfc(r.get("make") or ""), model=nfc(r.get("model") or ""),
            version=nfc(r.get("version") or ""),
            year=r.get("model_year"), km=r.get("km"), price=r.get("price_tl"),
            gearbox=r.get("gearbox_type") or "unknown", gearbox_raw=r.get("gearbox_raw"),
            gearbox_basis=str(rr.get("gearbox_rule") or ""),
            fuel=norm_fuel(r.get("fuel")), body=norm_body(r.get("body")), city=city, distance_km=dist,
            dealer=nfc(r.get("dealer")), plate=_plate(r.get("plate")), seller="corporate", parts=parts,
            damage_basis="toyota_diyagram" if parts else "yok", tramer_tl=r.get("tramer_tl"),
            tramer_records=records, tramer_query_date=eks.get("sorgu_tarihi"),
            damage_count=r.get("damage_count"), heavy_damage=r.get("heavy_damage"), micro=[],
            lpg_cue=bool(rr.get("lpg_cue")), acquisition=None, hidden_min_price=None,
            data_level="detail" if rr.get("detail_status") == "ok" else "list",
            lcv_hint=rr.get("car_type") == "CV",
        ))
    return cars


def load_otokoc(path: Path, cities: dict) -> list[Car]:
    cars = []
    for r in load_jsonl(path):
        rr = r.get("raw_ref") or {}
        parts = None
        if r.get("damage_parts"):
            parts = {}
            for d in r["damage_parts"]:
                key = OTOKOC_PARTS.get(fold(d["part"]))
                if key:
                    parts[key] = norm_status(d["status"])
        micro = [(fold(m.get("part")), fold(m.get("damage"))) for m in rr.get("micro_damage") or []]
        dealer = nfc(r.get("dealer")) or ""
        private = rr.get("seller_corporate") is False or fold(dealer).startswith("bireysel")
        city, dist = resolve_city(r.get("city"), cities)
        cars.append(Car(
            id=f"otokoc:{rr.get('advert_no')}", source="otokoc", url=r["url"],
            title=nfc(r.get("title") or ""), make=nfc(r.get("make") or ""), model=nfc(r.get("model") or ""),
            version=nfc(r.get("version") or ""),
            year=r.get("model_year"), km=r.get("km"), price=r.get("price_tl"),
            gearbox=r.get("gearbox_type") or "unknown", gearbox_raw=r.get("gearbox_raw"),
            gearbox_basis=str(rr.get("gearbox_basis") or ""),
            fuel=norm_fuel(r.get("fuel")), body=norm_body(r.get("body")), city=city, distance_km=dist,
            dealer=dealer or None, plate=_plate(r.get("plate")), seller="private" if private else "corporate",
            parts=parts or None, damage_basis=rr.get("damage_basis") or "yok", tramer_tl=r.get("tramer_tl"),
            tramer_records=None, tramer_query_date=None, damage_count=r.get("damage_count"),
            heavy_damage=r.get("heavy_damage"), micro=micro, lpg_cue=bool(rr.get("lpg_detected")),
            acquisition=None, hidden_min_price=None,
            data_level="detail" if rr.get("data_from") == "detail" else "list",
            lcv_hint=False,
        ))
    return cars


# ---------------------------------------------------------------- ekspertiz PDF facts (Renew)
# Read by hand on 2026-11-29 from the redacted PDFs (page numbers 1-based); each fact is
# re-verified at run time by searching its evidence phrase in the PDF text layer.
PDF_FACTS: dict[str, dict[str, Any]] = {
    "renew:356841": {"pdf": "renew/pdfs/356841_garanti-oto-checkup.pdf", "facts": [
        {"kind": "structural_damage", "part": "trunk_floor", "page": 2,
         "evidence": "HAVUZ İÇİNDE HASAR MEVCUTTUR", "text": "bagaj havuzunda hasar (ekspertiz s.2)"},
        {"kind": "panel_damage", "part": "rear_panel", "page": 2,
         "evidence": "ARKA PANEL", "text": "arka panelde hasar (ekspertiz s.2)"},
    ]},
    "renew:349348": {"pdf": "renew/pdfs/349348_arabam-oto-ekspertiz.pdf", "facts": [
        {"kind": "structure_original", "page": 3, "evidence": "Sol Orta Direk",
         "text": "ekspertiz (24.08.2026): direk, podye, şase, havuz orijinal"},
        {"kind": "note", "page": 2, "evidence": "Boyalı, İşlemli",
         "text": "sol ön kapı 90-900 µm 'işlemli' (macun olabilir)"},
    ]},
    "renew:346055": {"pdf": "renew/pdfs/346055_dexpert.pdf", "facts": [
        {"kind": "tramer", "page": 8, "evidence": "ERP-Çarpma", "tramer_tl": 24750,
         "records": [{"date": "29.09.2025", "type": "ERP-Çarpma", "tl": 13500},
                     {"date": "25.09.2025", "type": "ERP-Çarpma", "tl": 11250}],
         "heavy_damage": False, "text": "ekspertiz: tramer 13.500 + 11.250 TL (2025), ağır hasar Hayır"},
    ]},
}


def pdf_text(path: Path) -> str | None:
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            try:
                import pymupdf as fitz  # type: ignore[import-not-found]
            except ImportError:
                import fitz  # type: ignore[import-not-found, no-redef]
        with fitz.open(path) as doc:
            return "\n".join(page.get_text("text") for page in doc)
    except Exception:  # noqa: BLE001 - optional verification only
        return None


def apply_pdf_facts(cars: list[Car], snap: Path) -> list[dict[str, Any]]:
    by_id = {c.id: c for c in cars}
    log = []
    for car_id, spec in PDF_FACTS.items():
        car = by_id.get(car_id)
        path = snap / spec["pdf"]
        text = pdf_text(path) if path.exists() else None
        folded = fold(text) if text else ""
        for fact in spec["facts"]:
            verified = bool(folded) and fold(fact["evidence"]) in folded
            log.append({"car": car_id, "pdf": spec["pdf"], "fact": fact["text"], "verified": verified})
            if car is None or (text is not None and not verified):
                continue
            entry = dict(fact, verified=verified)
            car.pdf_facts.append(entry)
            if fact["kind"] == "tramer" and car.tramer_tl is None:
                car.tramer_tl = fact["tramer_tl"]
                car.tramer_records = fact["records"]
                car.heavy_damage = fact["heavy_damage"]
    return log


# ================================================================== dedup
def richness(car: Car) -> int:
    return (2 if car.parts else 0) + (1 if car.tramer_tl is not None else 0) + (1 if car.plate else 0) + \
        (1 if car.data_level == "detail" else 0)


def dedup(cars: list[Car]) -> tuple[list[Car], list[dict[str, Any]]]:
    """Plate first; without a plate: make + model + year + km within 1 % + price within 1 %."""
    groups: list[list[Car]] = []
    by_plate: dict[str, list[Car]] = defaultdict(list)
    no_plate: list[Car] = []
    for car in cars:
        (by_plate[car.plate] if car.plate else no_plate).append(car)
    for plate in sorted(by_plate):
        groups.append(by_plate[plate])

    def similar(a: Car, b: Car) -> bool:
        if fold(a.make) != fold(b.make) or fold(a.model) != fold(b.model) or a.year != b.year:
            return False
        if not (a.km and b.km and a.price and b.price):
            return False
        if a.city and b.city and a.city != b.city:
            return False
        km_close = abs(a.km - b.km) <= 0.01 * max(a.km, b.km)
        return km_close and abs(a.price - b.price) <= 0.01 * max(a.price, b.price)

    for car in no_plate:
        for group in groups:
            # a plate-less row may join a group; two different plates never merge
            if any(similar(car, other) for other in group):
                group.append(car)
                break
        else:
            groups.append([car])

    kept, merged = [], []
    for group in groups:
        group.sort(key=lambda c: (-richness(c), c.id))
        head = group[0]
        head.duplicates = [c.id for c in group[1:]]
        kept.append(head)
        if len(group) > 1:
            by_plate_only = bool(head.plate) and all(c.plate == head.plate for c in group)
            merged.append({"kept": head.id, "dropped": head.duplicates,
                           "basis": "plaka" if by_plate_only else "benzerlik"})
    kept.sort(key=lambda c: c.id)
    return kept, merged


# ================================================================== F1: model list (plan)
X_BRANDS = {fold(b) for b in [
    "BMW", "Mercedes-Benz", "Mercedes", "Audi", "Volvo", "Land Rover", "Range Rover", "Porsche", "Jaguar",
    "Jeep", "Alfa Romeo", "DS", "DS Automobiles", "MINI", "Chevrolet", "Mitsubishi", "Subaru", "Lada",
    "Proton", "Tata", "SsangYong", "KGM", "Chrysler", "Buick", "Dodge", "Cadillac", "MG", "Chery",
    "Omoda", "Jaecoo", "BYD", "Geely", "Togg"]}
LCV_MODELS = [fold(m) for m in [
    "Doblo", "Doblò", "Fiorino", "Qubo", "Scudo", "Ducato", "Talento", "Kangoo", "Express", "Trafic",
    "Master", "Dokker", "Caddy", "Transporter", "Crafter", "Amarok", "Berlingo", "Nemo", "Jumpy", "Jumper",
    "Partner", "Rifter", "Bipper", "Expert", "Boxer", "Combo", "Vivaro", "Movano", "Proace", "Hiace",
    "Hilux", "Tourneo Courier", "Tourneo Connect", "Tourneo Custom", "Transit", "Courier", "Connect",
    "Ranger", "Navara", "NV200", "NV300", "Townstar", "Primastar", "Interstar", "Citan", "Vito",
    "Sprinter", "L200", "D-Max", "Pick-up", "Pickup", "H350", "Starex", "Porter", "Bongo"]]
EV_TOKENS = ["electric", "e-tech electric", "zoe", "spring", "e-208", "e-2008", "corsa-e", "mokka-e",
             "id.3", "id.4", "id.5", "leaf", "kona electric", "ioniq electric", "e-niro", "ev6", "ioniq 5"]
LPG_TOKENS = ["lpg", "lpg'li", "lpgli", "eco-g", "ecog", "bi-fuel", "bifuel", "otogaz", "brc", "prins",
              "landi renzo", "atiker", "tomasetto", "lovato", "lpgtec"]
AUTO_CLASSES = {"dct", "cvt", "torque_converter", "hybrid_ecvt"}

DIKKAT = "Dikkat"
ASLA = "Asla"


def _fam(key: str, label: str, tier: str, *, plan_years: tuple[int, int] | None = None,
         note: str | None = None, flags: list[str] | None = None) -> dict[str, Any]:
    return {"family": key, "label": label, "tier": tier, "plan_years": plan_years, "note": note,
            "flags": list(flags or [])}


def _unlisted(car: Car, label: str | None = None) -> dict[str, Any]:
    return _fam(f"diger:{slug(car.make)}_{slug(car.model)}", label or f"{car.make} {car.model}", DIKKAT,
                note="listede olmayan otomatik (Dikkat grubu)")


def _opel_puretech(model: str, year: int | None) -> bool:
    y = year or 0
    if model.startswith(("crossland", "grandland")):
        return True
    if model.startswith("corsa"):
        return y >= 2020
    if model.startswith("mokka"):
        return y >= 2021
    if model.startswith("astra"):
        return y >= 2022
    return False


def asla_reason(car: Car) -> tuple[str, str] | None:
    """(code, Turkish reason) when the plan's 'Asla' list rejects the listing at F1."""
    mk, md, txt, y, fuel, g = fold(car.make), fold(car.model), car.text, car.year, car.fuel, car.gearbox
    disp = displacement(car.model_text)
    auto = g != "manual"
    if fuel == "elektrik" or has(txt, *EV_TOKENS) or mk == "tesla":
        return "F1_EV", "elektrikli"
    if mk in X_BRANDS:
        return "F1_MARKA", f"marka listede yok ({car.make})"
    if car.lcv_hint or car.body == "lcv" or any(md == m or md.startswith(m + " ") for m in LCV_MODELS):
        return "F1_TICARI", "hafif ticari"
    if mk in ("peugeot", "citroen", "ds", "opel") and has(txt, "thp", "e-thp"):
        return "F1_MOTOR", "PSA 1.6 THP motor"
    if mk in ("peugeot", "citroen", "ds", "opel", "toyota") and has(
            txt, "puretech", "pure tech", "1.2 pt", "1.2 vti"):
        return "F1_MOTOR", "1.2 PureTech motor"
    if mk in ("peugeot", "citroen", "ds") and disp == 1.2 and fuel in ("benzin", "unknown"):
        return "F1_MOTOR", "PSA 1.2 benzinli = 1.2 PureTech motor"
    if mk == "opel" and disp == 1.2 and _opel_puretech(md, y):
        return "F1_MOTOR", "Opel 1.2 Turbo = 1.2 PureTech motor"
    if mk == "ford":
        if has(txt, "powershift", "power shift", "pws", "dps6"):
            return "F1_SANZIMAN", "Ford PowerShift şanzıman"
        if has(txt, "1.0 ecoboost", "1.0 eb", "1.0 scti", "1.0 mhev") \
                or (disp == 1.0 and has(txt, "ecoboost")) or md.startswith("puma"):
            return "F1_MOTOR", "Ford 1.0 EcoBoost motor"
        if auto and md.startswith(("fiesta", "ecosport", "b-max")) and (y or 0) >= 2013:
            return "F1_SANZIMAN", "Fiesta/EcoSport/B-Max otomatik = PowerShift / 1.0 EcoBoost"
        # 'EcoBlue' is the Focus 4 diesel name (8-speed torque converter), never a Focus 3 PowerShift
        if auto and md.startswith(("focus", "c-max")) and (y or 9999) <= 2018 and not has(txt, "ecoblue"):
            return "F1_SANZIMAN", "Focus 3 / C-Max otomatik = PowerShift"
    if mk in ("volkswagen", "vw", "skoda", "seat") and has(
            txt, "1.4 tsi 160", "tsi 160", "1.4 tsi 170", "tsi 170", "1.4 tsi 180", "tsi 180", "tsi 185",
            "twincharger"):
        return "F1_MOTOR", "VW 1.4 TSI twincharger"
    if has(txt, "multitronic"):
        return "F1_SANZIMAN", "Audi multitronic"
    if mk == "renault" and auto and g in ("dct", "unknown"):
        if md.startswith("clio") and (y or 0) <= 2019 and has(
                txt, "1.2 tce", "tce 120", "1.2 turbo", "1.5 dci", "dci 90", "dci 75"):
            return "F1_SANZIMAN", "Clio 4 kuru EDC"
        if md.startswith("fluence"):
            return "F1_SANZIMAN", "Fluence kuru EDC"
        if md.startswith("megane") and has(txt, "dci", "edc") and (
                (y or 9999) <= 2015 or (y == 2016 and has(txt, "e5", "euro 5"))):
            return "F1_SANZIMAN", "Megane 3 kuru EDC (Fluence ile aynı kutu)"
    return None


def family_of(car: Car) -> dict[str, Any]:
    """Plan tiers: P1 (user's list), P2 (alternatives), Dikkat (only if very cheap)."""
    mk, md, ver, txt, y, fuel, g = (fold(car.make), fold(car.model), fold(car.version), car.text,
                                    car.year, car.fuel, car.gearbox)
    disp = displacement(car.model_text)
    auto = g != "manual"

    if mk == "toyota":
        hybrid = fuel == "hibrit" or g == "hybrid_ecvt" or has(txt, "hybrid", "hibrit")
        if md.startswith("corolla cross") or (md == "corolla" and has(ver, "cross")):
            if hybrid:
                return _fam("corolla_cross_hybrid", "Corolla Cross 1.8 Hybrid", "P1",
                            note="'Toyota 1.8 Hybrid her kasa' yorumu (planda adı yok)")
            return _unlisted(car)
        if md.startswith(("c-hr", "chr", "c hr")):
            if hybrid and disp in (None, 1.8):
                key = "chr_ax10_hybrid" if (y or 0) <= 2023 else "chr_ax20_hybrid"
                return _fam(key, "C-HR 1.8 Hybrid", "P1", plan_years=(2016, 2020))
            return _unlisted(car, "Toyota C-HR (1.8 Hybrid değil)")
        if md.startswith("auris"):
            if hybrid:
                return _fam("auris_e180_hybrid", "Auris 1.8 Hybrid", "P1")
            if disp == 1.6:
                return _fam("auris_16_mds", "Auris 1.6 Multidrive S", "P2", plan_years=(2010, 2018))
            return _unlisted(car)
        if md.startswith("prius"):
            if has(txt, "plug-in", "phv", "plugin"):
                return _unlisted(car, "Prius Plug-in")
            return _fam("prius_hybrid", "Prius 1.8 Hybrid", "P1")
        if md.startswith("corolla"):
            if hybrid:
                if disp not in (None, 1.8):
                    return _unlisted(car, "Corolla 2.0 Hybrid")
                hb = car.body in ("hatchback", "station_wagon") or has(
                    ver, "hb", "ts", "touring", "hatchback")
                flags = (["Corolla hibrit 2019 öncesi yok (Auris olabilir): model/yıl teyidi"]
                         if (y or 9999) < 2019 else [])
                return _fam("corolla_e210_hb_ts_hybrid" if hb else "corolla_e210_sedan_hybrid",
                            "Corolla 1.8 Hybrid" + (" HB/TS" if hb else ""), "P1", plan_years=(2019, 2022),
                            flags=flags)
            if disp == 1.6:
                if (y or 0) >= 2019:
                    flags = ([] if (y or 0) <= 2020 else
                             ["Corolla 1.6 2020'de bitti (2021+ 1.5): yıl/motor teyidi"])
                    return _fam("corolla_e210_sedan_16", "Corolla 1.6 Multidrive S (E210)", "P1", flags=flags)
                if (y or 0) >= 2013:
                    return _fam("corolla_e170", "Corolla 1.6 Multidrive S (E170)", "P2")
                return _fam("corolla_e150_16", "Corolla 1.6 (2013 öncesi)", DIKKAT,
                            note="plan yılları dışında")
            if disp == 1.5:
                flags = ["Corolla 1.5 2021'den önce yok: yıl teyidi"] if (y or 9999) < 2021 else []
                return _fam("corolla_e210_sedan_15", "Corolla 1.5 Multidrive S", "P2",
                            plan_years=(2021, 2022), flags=flags)
            return _unlisted(car, "Toyota Corolla (diğer motor)")
        if md.startswith("yaris"):
            if "cross" in md or has(ver, "cross"):
                return _fam("yaris_cross", "Yaris Cross otomatik/hibrit", "P2")
            return _fam("yaris_xp130" if (y or 0) <= 2020 else "yaris_xp210", "Yaris otomatik/hibrit", "P2")
        return _unlisted(car)

    if mk == "renault":
        if md.startswith("megane"):
            if (y or 0) < 2016 or (y == 2016 and has(txt, "e5", "euro 5")):
                return _unlisted(car, "Megane 3")
            flags = (["2016 Megane HB: 3 mü 4 mü? (nesil teyidi)"]
                     if y == 2016 and car.body == "hatchback" else [])
            if has(txt, "1.3 tce", "tce 140", "tce 160", "1.3 turbo") or (disp == 1.3 and fuel == "benzin"):
                if (y or 9999) < 2019:
                    flags.append("Megane 1.3 TCe 2019'dan önce yok: yıl teyidi")
                return _fam("megane4_13tce", "Megane 4 1.3 TCe EDC", "P1", flags=flags)
            if has(txt, "blue dci", "bluedci", "blue"):
                if (y or 9999) < 2019:
                    flags.append("Megane Blue dCi 2019'dan önce yok: yıl teyidi")
                return _fam("megane4_15bluedci", "Megane 4 1.5 Blue dCi EDC", "P1", flags=flags)
            if has(txt, "dci") or (disp == 1.5 and fuel == "dizel"):
                if (y or 0) >= 2020:  # models.yaml note: 2020+ automatic diesel Megane = Blue dCi
                    return _fam("megane4_15bluedci", "Megane 4 1.5 Blue dCi EDC", "P1", flags=flags)
                return _fam("megane4_15dci_110", "Megane 4 1.5 dCi EDC (kuru kavrama)", "P1",
                            note="kuru EDC: kavrama aşınma ölçümü iste", flags=flags)
            if has(txt, "1.2 tce", "tce 130", "1.2 turbo"):
                return _fam("megane4_12tce", "Megane 4 1.2 TCe EDC", DIKKAT,
                            note="Dikkat listesi: Megane 1.2 TCe", flags=flags)
            if fuel == "benzin" and (y or 0) >= 2019 and g == "dct":
                return _fam("megane4_13tce", "Megane 4 1.3 TCe EDC", "P1", flags=flags)
            return _unlisted(car, "Megane 4 (motor belirsiz)")
        if md.startswith("clio"):
            if has(txt, "e-tech") or fuel == "hibrit":
                return _unlisted(car, "Clio E-Tech hibrit")
            xtronic = has(txt, "x-tronic", "xtronic", "x tronic") or g == "cvt"
            tce10 = (has(txt, "1.0 tce", "tce 90", "tce 100", "1.0 turbo")
                     or (disp == 1.0 and fuel == "benzin")) and not has(txt, "sce", "eco-g")
            if tce10 and (xtronic or auto):
                flags = ["Clio X-Tronic 2020 öncesi yok: yıl teyidi"] if (y or 9999) < 2020 else []
                return _fam("clio5_10tce_xtronic", "Clio 5 1.0 TCe X-Tronic", "P1", flags=flags)
            if has(txt, "1.3 tce", "tce 130", "tce 140") or disp == 1.3:
                if y == 2020:
                    return _fam("clio5_13tce", "Clio 5 1.3 TCe EDC", "P1")
                if y == 2019:
                    return _fam("clio5_13tce", "Clio 1.3 TCe EDC (2019)", DIKKAT,
                                flags=["2019 Clio 1.3 TCe EDC: Clio 4 mü 5 mi? (nesil teyidi)"])
                if (y or 0) >= 2021:
                    return _fam("clio5_13tce", "Clio 5 1.3 TCe EDC", "P1",
                                flags=["Clio 5 1.3 TCe EDC yalnız 2019-2020 (TSB): yıl teyidi"])
            if (y or 0) >= 2025 and has(txt, "1.2 tce", "tce 115", "1.2 turbo"):
                return _fam("clio6", "Clio 6 1.2 TCe EDC", DIKKAT, note="listede olmayan otomatik (Clio 6)")
            if tce10:
                return _fam("clio5_10tce_xtronic", "Clio 5 1.0 TCe", "P1")
            if (y or 0) >= 2020 and auto and has(txt, "dci", "blue dci", "bluedci"):
                return _fam("diger:renault_clio5_dci", "Clio 5 1.5 Blue dCi", DIKKAT,
                            flags=["Clio 5 1.5 Blue dCi yalnız manuel üretildi: vites/yıl teyidi"])
            return _unlisted(car, "Clio (listede olmayan motor)")
        if md.startswith("taliant"):
            return _fam("taliant_10tce_xtronic", "Taliant 1.0 Turbo X-Tronic", DIKKAT,
                        note="Dikkat listesi: Taliant CVT")
        if md.startswith("captur"):
            if has(txt, "e-tech") or fuel == "hibrit":
                return _unlisted(car, "Captur E-Tech hibrit")
            if (y or 0) >= 2020 and (disp == 1.3 or has(txt, "1.3 tce", "tce 130", "tce 140", "tce 155",
                                                         "tce 160")):
                return _fam("captur_mk2_13tce", "Captur 2 1.3 TCe EDC", "P2", plan_years=(2020, 2021))
            if (y or 0) <= 2019:
                return _fam("captur_mk1_edc", "Captur 1 EDC (kuru)", DIKKAT,
                            note="Dikkat listesi: Captur 1 kuru EDC")
            return _unlisted(car)
        if md.startswith("kadjar"):
            return _fam("kadjar_edc", "Kadjar EDC", DIKKAT, note="Dikkat listesi: Kadjar EDC")
        if md.startswith("duster"):
            return _fam("duster_edc", "Duster EDC", DIKKAT, note="Dikkat listesi: Duster EDC")
        return _unlisted(car)

    if mk == "dacia":
        if md.startswith("sandero"):
            if (y or 0) >= 2021:
                return _fam("sandero3_10tce_cvt", "Sandero (Stepway) 1.0 TCe CVT", DIKKAT,
                            note="Dikkat listesi: Sandero CVT")
            return _unlisted(car, "Sandero (2021 öncesi)")
        if md.startswith("duster"):
            return _fam("duster_edc", "Duster EDC", DIKKAT, note="Dikkat listesi: Duster EDC")
        return _unlisted(car)

    if mk == "fiat":
        if md.startswith("egea"):
            cross = "cross" in md or has(ver, "cross")
            hybrid = fuel in ("hibrit", "hafif_hibrit") or has(txt, "hybrid", "hibrit", "t4", "mhev")
            if hybrid or disp == 1.5:
                flags = ["Egea 1.5 Hybrid 2022'den önce yok: yıl teyidi"] if (y or 9999) < 2022 else []
                return _fam("egea_15_t4_hybrid", "Egea 1.5 Hybrid", DIKKAT,
                            note="Dikkat listesi: Egea 1.5 Hybrid", flags=flags)
            if has(txt, "e-torq", "etorq", "e torq") or (disp == 1.6 and fuel == "benzin"):
                flags = (["Egea E-torQ otomatik 2019'da bitti (TSB): yıl teyidi"]
                         if (y or 0) >= 2020 and auto else [])
                return _fam("egea_16_etorq_at", "Egea 1.6 E-torQ AT", "P1", flags=flags)
            multijet = has(txt, "multijet", "mjet", "m.jet", "mjt")
            if disp == 1.6 or (disp is None and fuel == "dizel" and multijet):
                hp = 130 if has(txt, "130", "130hp") else (120 if has(txt, "120", "120hp") else None)
                flags = []
                if auto and y == 2021:
                    flags.append("2021 model otomatik Egea yok (TSB): model yılı / ilk tescil teyidi")
                if auto and hp == 120 and (y or 0) >= 2021:
                    flags.append("Egea 120 HP DCT 2020'de bitti: güç/yıl teyidi")
                if auto and hp == 130 and (y or 9999) <= 2020:
                    flags.append("Egea 130 HP DCT 2022'de geldi: güç/yıl teyidi")
                if (y or 0) >= 2021:
                    if cross:
                        return _fam("egea_cross", "Egea Cross 1.6 Multijet DCT", "P1", flags=flags)
                    return _fam("egea_16_mjet_130_dct", "Egea 1.6 Multijet 130 DCT", "P1", flags=flags)
                if cross:
                    flags.append("Egea Cross 2021'de geldi: yıl teyidi")
                return _fam("egea_16_mjet_120_dct", "Egea 1.6 Multijet 120 DCT", "P2", flags=flags)
            flags = []
            if auto and (has(txt, "1.3 multijet", "1.3 mjet", "1.3 m.jet", "1.3 mjt") or disp == 1.3):
                flags.append("Egea 1.3 Multijet'in otomatiği hiç üretilmedi: vites teyidi")
            if auto and (has(txt, "1.4 fire", "1.0 firefly", "1.0 turbo") or disp in (1.4, 1.0)):
                flags.append("Egea 1.4 Fire / 1.0 yalnız manuel: vites teyidi")
            return _fam("diger:fiat_egea", "Egea (listede olmayan motor)", DIKKAT, flags=flags)
        return _unlisted(car)

    if mk == "honda":
        if md.startswith("civic") and disp == 1.6 and fuel != "dizel" and not has(txt, "i-dtec", "dtec"):
            return _fam("civic_16_at", "Civic 1.6 otomatik", "P2", plan_years=(2012, 2018))
        return _unlisted(car)

    if mk in ("hyundai", "kia"):
        diesel_dct = fuel == "dizel" and g == "dct"
        if diesel_dct or (fuel == "dizel" and has(txt, "crdi")):
            return _fam(f"diger:{mk}_{slug(car.model)}_crdi", f"{car.make} {car.model} dizel otomatik",
                        DIKKAT, note="Dikkat listesi: Hyundai/Kia dizel DCT")
        petrol = fuel in ("benzin", "unknown")
        turbo = has(txt, "t-gdi", "tgdi", "1.0 t", "1.0t", "turbo") or g == "dct"
        if mk == "hyundai":
            if md.startswith("elantra") and petrol and disp == 1.6 and not turbo:
                return _fam("elantra_16_at", "Elantra 1.6 otomatik", "P2")
            if md.startswith("i20") and petrol and disp == 1.4:
                return _fam("i20_14_at", "i20 1.4 otomatik", "P2")
            if md.startswith("bayon") and petrol and disp == 1.4:
                return _fam("bayon_14_at", "Bayon 1.4 otomatik", "P2")
            if md.startswith(("tucson", "ix35")):
                return _fam(f"diger:hyundai_{slug(car.model)}", f"Hyundai {car.model}", DIKKAT,
                            note="Dikkat listesi: Hyundai ix35/Tucson")
        else:
            if md.startswith("cerato") and petrol and disp == 1.6 and not turbo:
                return _fam("cerato_16_at", "Cerato 1.6 otomatik", "P2")
            if md.startswith("stonic") and petrol and disp == 1.4:
                return _fam("stonic_14_at", "Stonic 1.4 otomatik", "P2")
            if md.startswith("sportage") and petrol and disp == 1.6 and not turbo:
                return _fam("sportage_16_gdi_at", "Sportage 1.6 GDI otomatik", "P2")
        return _unlisted(car)

    if mk == "suzuki":
        if md.startswith("vitara"):
            return _fam("vitara", "Suzuki Vitara otomatik", "P2")
        return _unlisted(car)

    if mk in ("volkswagen", "vw", "skoda", "seat", "cupra"):
        dsg_note = "kuru DSG olabilir: kavrama/mekatronik kontrolü"
        if g == "dct":
            if mk in ("volkswagen", "vw"):
                if md.startswith("golf"):
                    if 2013 <= (y or 0) <= 2020:
                        return _fam("golf_7_dsg", "Golf 7 DSG", "P2", note=dsg_note)
                    return _unlisted(car, "Golf (7 değil) DSG")
                if md.startswith("jetta"):
                    return _fam("jetta_dsg", "Jetta DSG", "P2", note=dsg_note)
                if md.startswith("polo"):
                    return _fam("polo_dsg", "Polo DSG", "P2", note=dsg_note)
            if mk == "skoda" and md.startswith("octavia"):
                return _fam("octavia_dsg", "Octavia DSG", "P2", note=dsg_note)
            if (mk == "skoda" and md.startswith(("fabia", "rapid", "scala", "kamiq"))) or \
                    (mk in ("seat", "cupra") and md.startswith(("ibiza", "arona", "leon", "toledo"))):
                return _fam(f"diger:{mk}_{slug(car.model)}_dsg", f"{car.make} {car.model} DSG", DIKKAT,
                            note="Dikkat listesi: Seat/Skoda küçük DSG")
        return _unlisted(car)

    if mk == "nissan":
        if md.startswith("qashqai") and fuel == "dizel":
            return _fam("qashqai_dci_cvt", "Qashqai dizel CVT", DIKKAT,
                        note="Dikkat listesi: Qashqai dizel CVT")
        return _unlisted(car)

    if mk == "ford":
        if md.startswith("focus") and ((y or 0) >= 2019 or has(txt, "ecoblue")):
            return _fam("focus_4_at", "Ford Focus 4 otomatik", DIKKAT,
                        note="Dikkat listesi: Ford Focus 4 otomatik")
        return _unlisted(car)

    if mk == "opel":
        if md.startswith(("astra", "mokka")):
            return _fam(f"diger:opel_{slug(car.model)}", f"Opel {car.model} otomatik", DIKKAT,
                        note="Dikkat listesi: Opel Astra/Mokka otomatik")
        return _unlisted(car)

    if mk in ("peugeot", "citroen", "citroën"):
        if fuel == "dizel" and has(txt, "eat6", "eat8", "eat 6", "eat 8", "at6", "at8"):
            return _fam(f"diger:{slug(car.make)}_{slug(car.model)}_bluehdi",
                        f"{car.make} {car.model} dizel EAT", DIKKAT,
                        note="Dikkat listesi: PSA dizel otomatik (EAT6/8)")
        return _unlisted(car)

    return _unlisted(car)


def f3_override(car: Car) -> str | None:
    """Single-clutch AMT by model rule (models.yaml x-list) when the listing shows no real token."""
    mk, md, txt, y = fold(car.make), fold(car.model), car.text, car.year or 0
    if car.gearbox == "manual":
        return None
    positive = has(txt, "eat6", "eat8", "eat 6", "eat 8", "at6", "at8", "cvt", "x-tronic", "xtronic", "edc",
                   "dct", "dsg", "multidrive", "e-cvt", "hybrid", "hibrit")
    if mk in ("dacia", "renault") and md.startswith(("sandero", "logan", "symbol", "lodgy", "dokker")) \
            and y <= 2020:
        return "2021 öncesi otomatik Dacia/Symbol = Easy-R robotize"
    if mk == "toyota" and has(txt, "1.4 d-4d", "1.4 d4d", "d-4d", "d4d") \
            and md.startswith(("corolla", "auris", "yaris")):
        return "Toyota 1.4 D-4D otomatik = M/M robotize"
    if mk == "toyota" and md.startswith(("corolla", "auris")) and 2007 <= y <= 2009 and not positive:
        return "2007-2009 Corolla/Auris otomatik = MMT robotize"
    eat = has(txt, "eat6", "eat8", "eat 6", "eat 8", "at6", "at8")
    if mk in ("citroen", "citroën", "peugeot") and not eat and \
            (md.startswith(("c4", "c-elysee", "301")) or (car.fuel == "dizel" and y <= 2019)):
        return "PSA otomatik (EAT yok) = ETG/BMP robotize"
    if mk == "suzuki" and md.startswith(("vitara", "s-cross", "sx4")) and y >= 2022 \
            and has(txt, "1.5 hybrid", "1.5 hibrit"):
        return "Suzuki 1.5 Hybrid = AGS robotize"
    return None


def is_lpg(car: Car) -> bool:
    if car.fuel in ("lpg", "cng") or car.lpg_cue:
        return True
    if has(car.text, *LPG_TOKENS):
        return True
    return fold(car.make) == "honda" and has(fold(car.version), "eco")  # factory-LPG Honda 'Eco' trims


# ================================================================== TSB matching
AMT_RX = re.compile(r"EASY[- ]?R(?![A-Z])|ESASY-?R|M/M|(?<![A-Z])MMT(?![A-Z])|(?<![A-Z])ETG\d?(?![A-Z])|"
                    r"(?<![A-Z])EGS\d?(?![A-Z])|(?<![A-Z])MCP\d?(?![A-Z])|(?<![A-Z])BMP\d?(?![A-Z])|DUALOGIC|"
                    r"EASYTRONIC|(?<![A-Z])AGS(?![A-Z])|I-SHIFT|(?<![A-Z])AMT(?![A-Z])|2-TRONIC|SENSODRIVE|"
                    r"SELESPEED|DURASHIFT|(?<![A-Z])ASG(?![A-Z])|AUTO6R")
GEAR_SUB = [
    ("dct", re.compile(r"DCT|EDC|DSG|POWERSHIFT|S-?TRONIC|DDCT|(?<![A-Z])TCT(?![A-Z])")),
    ("ecvt", re.compile(r"E-CVT|(?<!MILD )(?<!M\.)HYBRID(?! ?4X4 LPG)")),
    ("cvt", re.compile(r"(?<![A-Z])CVT(?![A-Z])|X-TRONIC|MULTIDRIVE|(?<![A-Z])IVT(?![A-Z])")),
    ("tc", re.compile(r"(?<![A-Z0-9])(?:\d?AT\d?|A/T|OV|OTOMATIK|OTM|AUTO|EAT\d|TIPTRONIC|TIPTRO\.?|TIPTR\.?|"
                      r"TIPT\.?|TIP\.|T\.TRONIC|T\.RONIC|STEPTRONIC|GEARTRONIC|SPORTMATIC)(?![A-Z0-9])")),
]
SUB_OF_LISTING = {"dct": "dct", "cvt": "cvt", "torque_converter": "tc", "hybrid_ecvt": "ecvt"}
DIESEL_RX = re.compile(r"(?<![A-Z])(?:B?DCI|BLUEDCI|TDI|CDTI|CRDI|MJET|JTD|HDI|BLUEHDI|D-?4D|TDCI|ECOBLUE|"
                       r"DIZEL|DIESEL|SKY-?D|I-DTEC|DTEC)(?![A-Z])")
HYBRID_RX = re.compile(r"HYBRID|E-TECH|E:HEV|(?<![A-Z])HEV(?![A-Z])")
MILD_RX = re.compile(r"MILD|MHEV|M\.HYBRID|48V")
LPG_RX = re.compile(r"LPG|ECO-?G(?![A-Z])|BI-?FUEL")
BRAND_CODES = {
    "toyota": [144], "renault": [122, 123], "dacia": [445, 123], "fiat": [100], "honda": [61],
    "hyundai": [177], "kia": [800], "volkswagen": [153], "vw": [153], "skoda": [133], "seat": [19],
    "suzuki": [130], "nissan": [107], "ford": [53], "opel": [111], "peugeot": [114], "citroen": [34],
    "citroën": [34],
}
SUBMODEL_QUALIFIERS = ["CROSS", "AIRCROSS", "STEPWAY", "E-TECH", "CONQUEST", "GRAND", "SPORTBACK", "PICASSO",
                       "SPACETOURER", "COMBI"]
FAMILY_TSB_VARIANT = {
    "corolla_e210_sedan_hybrid": "corolla_hybrid", "corolla_e210_hb_ts_hybrid": "corolla_hybrid",
    "chr_ax10_hybrid": "chr_hybrid", "chr_ax20_hybrid": "chr_hybrid", "auris_e180_hybrid": "auris_hybrid",
    "prius_hybrid": "prius_hybrid", "corolla_cross_hybrid": "corolla_cross_hybrid",
    "corolla_e210_sedan_16": "corolla_16_mds_e210", "corolla_e170": "corolla_16_mds_e170",
    "megane4_13tce": "megane4_13tce_edc", "megane4_15dci_110": "megane4_15dci_edc",
    "megane4_15bluedci": "megane4_15bluedci_edc", "clio5_13tce": "clio5_13tce_edc",
    "clio5_10tce_xtronic": "clio5_10tce_xtronic", "egea_16_etorq_at": "egea_16_etorq_at",
    "egea_16_mjet_120_dct": "egea_16_mj120_dct", "egea_16_mjet_130_dct": "egea_16_mj130_dct",
    "egea_cross": "egea_16_mj130_dct",
}


def mnorm(text: str, make: str = "") -> str:
    """Shared normaliser for TSB type names and listing model/version text."""
    t = fold(text).upper()
    t = re.sub(r"M\.?JET(?=\d)", "MJET ", t)
    t = re.sub(r"(\d)(DIZEL|PURETECH|BLUEHDI|BLUEDCI|DCI|TSI|TDI|DCT|EDC|HDI|BLUHDI)", r"\1 \2", t)
    t = re.sub(r"(DCT|EDC)(GSR)", r"\1 \2", t)
    t = re.sub(r"(\d\.\d)T(?![A-Z])", r"\1 T", t)
    t = t.replace("HYB.", "HYBRID ").replace("PASSIONX", "PASSION X")
    reps = [
        (r"MULDIDRIVE ?S|MULTIDRIVE-?S|MULTIDRIVES|MULTID\.S|MULTIDRIVE", "MULTIDRIVE"),
        (r"X ?TRONIC|XTRONIC", "X-TRONIC"), (r"M\.JET|MULTI ?JET|MJT(?![A-Z])", "MJET"),
        (r"BLUE ?DCI", "BLUEDCI"), (r"BLUE ?HDI|BLUHDI", "BLUEHDI"), (r"HIBRIT|HYBRID", "HYBRID"),
        (r"(?<![A-Z])E ?CVT(?![A-Z])", "E-CVT"), (r"HATCHBACK|HATCBACK", "HB"),
        (r"S\.WAGON|STATION WAGON|SPORTS TOURER|TOURING SPORTS|SPORTOURER", "SW"),
        (r"(?<![A-Z])(HP|PS|BG|BHP|KW)(?![A-Z])", " "),
    ]
    for pattern, repl in reps:
        t = re.sub(pattern, repl, t)
    if fold(make) in ("renault", "dacia"):
        t = re.sub(r"(?<![A-Z])TURBO(?![A-Z])", "TCE", t)
    t = re.sub(r"(?<=\d)(HP|PS|BG)(?![A-Z])", "", t)
    t = re.sub(r"[()\[\],+]", " ", t)
    return re.sub(r"\s+", " ", t).strip()


@dataclass
class TsbRow:
    key: str
    brand_code: int
    name: str
    norm: str
    values: dict[int, int]
    disp: float | None
    hps: set[int]
    gear: str | None
    gear_sub: str | None
    fuel: str
    body: str | None


def _tsb_gear(norm: str) -> tuple[str | None, str | None]:
    if AMT_RX.search(norm):
        return "amt", None
    for sub, rx in GEAR_SUB:
        if rx.search(norm):
            if sub == "ecvt" and MILD_RX.search(norm):
                continue
            return "auto", sub
    return None, None


def _tsb_fuel(norm: str) -> str:
    if LPG_RX.search(norm):
        return "lpg"
    if DIESEL_RX.search(norm):
        return "diesel"
    if MILD_RX.search(norm):
        return "mild"
    if HYBRID_RX.search(norm):
        return "hybrid"
    if re.search(r"ELECTRIC|ELEKTRIK|(?<![A-Z])EV(?![A-Z])|\d+ ?KW", norm):
        return "ev"
    return "petrol"


def _tsb_body(norm: str) -> str | None:
    if re.search(r"(?<![A-Z])SEDAN(?![A-Z])", norm):
        return "SEDAN"
    if re.search(r"(?<![A-Z])(SW|WAGON|ESTATE|VARIANT|GRANDTOUR|TS|ST)(?![A-Z])", norm):
        return "SW"
    if re.search(r"(?<![A-Z])HB(?![A-Z])", norm):
        return "HB"
    return None


def load_tsb(path: Path, priority_path: Path) -> tuple[list[TsbRow], dict[str, list[TsbRow]]]:
    rows = []
    by_key = {}
    for raw in load_jsonl(path):
        norm = mnorm(raw["type_name"])
        disp = displacement(fold(norm))
        hps = {int(n) for n in re.findall(r"(?<![0-9.])(\d{2,3})(?![0-9.])", norm) if 50 <= int(n) <= 400}
        gear, sub = _tsb_gear(norm)
        row = TsbRow(key=raw["key"], brand_code=int(raw["brand_code"]), name=raw["type_name"], norm=norm,
                     values={int(y): int(v) for y, v in raw["values"].items() if v},
                     disp=disp, hps=hps, gear=gear, gear_sub=sub, fuel=_tsb_fuel(norm), body=_tsb_body(norm))
        rows.append(row)
        by_key[row.key] = row
    priority = {}
    pdata = json.loads(priority_path.read_text(encoding="utf-8"))
    for variant in pdata["variants"]:
        priority[variant["id"]] = [by_key[t["key"]] for t in variant["types"] if t["key"] in by_key]
    return rows, priority


class TsbMatcher:
    def __init__(self, rows: list[TsbRow], priority: dict[str, list[TsbRow]]):
        self.rows = rows
        self.priority = priority
        self.by_brand: dict[int, list[TsbRow]] = defaultdict(list)
        for row in rows:
            self.by_brand[row.brand_code].append(row)

    def model_rows(self, car: Car) -> list[TsbRow]:
        codes = BRAND_CODES.get(fold(car.make))
        if not codes:
            return []
        prefix = mnorm(car.model, car.make)
        prefix = re.sub(r"^(MEGANE) (SEDAN|HB)$", r"\1", prefix)
        if prefix == "COROLLA" and has(fold(car.version), "cross"):
            prefix = "COROLLA CROSS"
        ltext = fold(f"{car.model} {car.version} {car.title}").upper()
        pool = [r for c in codes for r in self.by_brand.get(c, [])]
        alts = {prefix, prefix.replace("-", ""), prefix.replace("-", " ")}
        out = []
        for row in pool:
            if not any(row.norm == p or row.norm.startswith(p + " ") for p in alts):
                continue
            rest = row.norm[len(prefix):]
            if any(re.match(rf"\s{q}(?![A-Z])", rest) and q not in ltext for q in SUBMODEL_QUALIFIERS):
                continue
            out.append(row)
        if not out:
            first = prefix.split(" ")[0]
            out = [r for r in pool if re.search(rf"(?<![A-Z0-9]){re.escape(first)}(?![A-Z0-9])", r.norm)]
        return out

    @staticmethod
    def score(car: Car, ltext: str, ldisp: float | None, lhp: int | None, row: TsbRow) -> float:
        s = float(fuzz.token_set_ratio(ltext, row.norm))
        if ldisp and row.disp:
            s += 12 if abs(ldisp - row.disp) < 0.06 else -35
        if lhp and row.hps:
            s += 8 if lhp in row.hps else -6
        g = car.gearbox
        if g in AUTO_CLASSES:
            if row.gear == "auto":
                s += 14 + (4 if row.gear_sub == SUB_OF_LISTING[g] else 0)
            elif row.gear == "amt":
                s -= 40
            else:
                s -= 14
        elif g == "manual":
            s += 8 if row.gear is None else -20
        elif g == "amt":
            s += 10 if row.gear == "amt" else (-10 if row.gear == "auto" else 0)
        f = car.fuel
        if f == "dizel":
            s += 10 if row.fuel == "diesel" else -30
        elif f == "hibrit":
            s += 10 if row.fuel == "hybrid" else -30
        elif f == "hafif_hibrit":
            s += 5 if row.fuel in ("mild", "hybrid") else 0
        elif f == "benzin":
            if row.fuel == "diesel":
                s -= 30
            elif row.fuel in ("hybrid", "lpg", "ev"):
                s -= 20
        want = {"sedan": "SEDAN", "hatchback": "HB", "station_wagon": "SW"}.get(car.body or "")
        if want and row.body:
            s += 5 if want == row.body else -10
        return s

    def match(self, car: Car, family: str | None) -> dict[str, Any] | None:
        if car.year is None:
            return None
        year = car.year
        cands: list[TsbRow] = []
        basis = "genel"
        vid = FAMILY_TSB_VARIANT.get(family or "")
        if vid:
            cands = [r for r in self.priority.get(vid, []) if year in r.values]
            # the curated Egea 130 DCT set mixes sedan/HB/SW and Cross rows: keep the matching body line
            is_cross = "cross" in fold(f"{car.model} {car.version}")
            same_line = [r for r in cands if (" CROSS " in f" {r.norm} ") == is_cross]
            cands = same_line or cands
            basis = f"oncelikli:{vid}"
        if not cands:
            cands = [r for r in self.model_rows(car) if year in r.values]
            basis = "genel"
        if not cands:
            return None
        ltext = mnorm(f"{car.model} {car.version}", car.make)
        ldisp = displacement(car.model_text)
        lhp = power_hp(car.model_text)
        scored = sorted(((self.score(car, ltext, ldisp, lhp, r), r.key, r) for r in cands),
                        key=lambda t: (-t[0], t[1]))
        best_score, _, best = scored[0]
        quality = "iyi" if best_score >= 95 else ("orta" if best_score >= 75 else "zayif")
        runner_up = None
        if len(scored) > 1:
            second_score, _, second = scored[1]
            runner_up = {"key": second.key, "name": second.name, "kasko": second.values[year],
                         "score": round(second_score, 1)}
        return {"key": best.key, "name": best.name, "kasko": best.values[year], "score": round(best_score, 1),
                "quality": quality, "basis": basis, "runner_up": runner_up}

    def gearbox_check(self, car: Car) -> tuple[str | None, str]:
        """spec 5.3/5.6: which gearbox kinds TSB lists for this model + engine in this model year.

        Returns ('auto' | 'amt_only' | 'none' | 'no_year' | None, Turkish note). 'amt_only' = the only
        two-pedal types that year are single-clutch AMTs; 'none' = only rows without a gearbox token.
        """
        if car.year is None or car.gearbox == "manual":
            return None, ""
        rows = self.model_rows(car)
        if not rows:
            return None, ""
        in_year = [r for r in rows if car.year in r.values]
        if not in_year:
            return "no_year", f"TSB'de {car.year} model {car.model} yok"
        ldisp = displacement(car.model_text)
        fuel_ok = {"dizel": {"diesel"}, "hibrit": {"hybrid"},
                   "benzin": {"petrol", "mild", "hybrid"}}.get(car.fuel)
        compatible = [r for r in in_year if (not ldisp or not r.disp or abs(ldisp - r.disp) < 0.06)
                      and (not fuel_ok or r.fuel in fuel_ok)]
        if not compatible:
            return None, ""
        motor = f" {ldisp:.1f}" if ldisp else ""
        if any(r.gear == "auto" for r in compatible):
            return "auto", ""
        if any(r.gear == "amt" for r in compatible):
            return "amt_only", f"TSB'de {car.year} {car.model}{motor} yalnız robotize (AMT) var"
        return "none", f"TSB'de {car.year} {car.model}{motor} otomatik satırı yok"


# ================================================================== valuation
SEGMENTS = [(0, 50_000), (50_000, 100_000), (100_000, 150_000), (150_000, 200_000), (200_000, 10**9)]
FAMILY_PRIOR_KEY = {
    "corolla_e210_sedan_hybrid": "corolla_e210_sedan.hybrid_18",
    "corolla_e210_sedan_16": "corolla_e210_sedan.mds_16",
    "corolla_e210_sedan_15": "corolla_e210_sedan.mds_15",
    "corolla_e210_hb_ts_hybrid": "corolla_e210_hb_ts.hybrid_18",
    "corolla_e170": "corolla_e170_sedan", "auris_e180_hybrid": "auris_e180.hybrid_18",
    "auris_16_mds": "auris_e180.mds_16", "chr_ax10_hybrid": "chr_ax10.hybrid_18",
    "yaris_xp130": "yaris_xp130",
    "megane4_13tce": "megane4_sedan.tce13_edc",
    "megane4_15bluedci": "megane4_sedan.bluedci15_edc", "megane4_15dci_110": "megane4_sedan.dci15_edc",
    "megane4_12tce": "megane4_sedan.tce12_edc", "clio5_10tce_xtronic": "clio5_hb.xtronic_10",
    "clio5_13tce": "clio5_hb.tce13_edc", "captur_mk2_13tce": "captur_mk2",
    "egea_16_mjet_130_dct": "egea.mjet16_130_dct", "egea_16_mjet_120_dct": "egea.mjet16_120_dct",
    "egea_16_etorq_at": "egea.etorq16_at6", "egea_15_t4_hybrid": "egea.t4_15_hybrid",
    "egea_cross": "egea_cross", "vitara": "vitara_ly", "bayon_14_at": "bayon",
}


class Prior:
    def __init__(self, path: Path):
        self.data = yaml.safe_load(path.read_text(encoding="utf-8")) if path.exists() else {}
        ext = (self.data or {}).get("extensions") or {}
        self.factors = list(ext.get("km_segment_factors") or [1.0, 1.0, 0.6, 0.4, 0.25])
        self.default = (self.data or {}).get("default") or {"ratio_p50": 0.87, "km_slope_per_10k": -0.02,
                                                           "reference_km": 100_000, "prior_weight": 8}

    def entry(self, family: str | None, car: Car | None = None) -> tuple[str, dict[str, Any]]:
        key = FAMILY_PRIOR_KEY.get(family or "")
        families = (self.data or {}).get("families") or {}
        hatchback = car is not None and car.body == "hatchback"
        if key == "megane4_sedan.tce13_edc" and hatchback and "megane4_hb" in families:
            key = "megane4_hb"
        if key and key in families:
            # inherit slope/reference km/weight from 'default', but never its by_model_year table:
            # that table belongs to the default entry (unlisted families) only
            merged = {k: v for k, v in self.default.items() if k != "by_model_year"}
            merged.update(families[key])
            return key, merged
        return "default", dict(self.default)

    def _cum(self, km: float) -> float:
        total = 0.0
        for (a, b), f in zip(SEGMENTS, self.factors):
            if km > a:
                total += (min(km, b) - a) / 10_000 * f
        return total

    def km_effect(self, entry: dict[str, Any], km: int | None) -> float:
        if km is None:
            return 0.0
        slope = float(entry.get("km_slope_per_10k", -0.02))
        ref = float(entry.get("reference_km", 100_000))
        return slope * (self._cum(km) - self._cum(ref))

    def p50(self, entry: dict[str, Any], year: int | None) -> float:
        by_year = entry.get("by_model_year") or {}
        if year is not None and year in by_year:
            return float(by_year[year])
        return float(entry["ratio_p50"])

    def predict(self, entry: dict[str, Any], year: int | None, km: int | None) -> float:
        return self.p50(entry, year) + self.km_effect(entry, km)


# ================================================================== negotiation
def reach_probability(car: Car) -> dict[str, Any]:
    price = car.price or 0
    prior_key = car.seller if car.seller in ("private", "konsinye") else car.source
    prior = NEGOTIATION[prior_key]
    out: dict[str, Any] = {"prior": prior["label"], "mean": prior["mean"]}
    if price <= CAP:
        out.update(required=0.0, p=1.0, note=None)
        return out
    req = 1 - CAP / price
    if req > prior["max"]:
        p = 0.0
    else:
        z = (req - prior["mean"]) / prior["sd"]
        p = 0.5 * math.erfc(z / math.sqrt(2))
    note = None
    hidden = car.hidden_min_price
    if hidden:
        if hidden <= CAP:
            p = max(p, 0.75)
            note = f"bayinin gizli alt fiyatı {tl(hidden)} (teyitsiz)"
        else:
            req_hidden = 1 - CAP / hidden
            z = (req_hidden - 0.005) / 0.005
            p = min(p, 0.5 * math.erfc(z / math.sqrt(2)))
            note = f"bayinin gizli alt fiyatı {tl(hidden)} > 1.150.000 (teyitsiz)"
    out.update(required=round(req, 4), p=round(p, 3), note=note)
    return out


# ================================================================== F5 rules
def cpi_factor(year: int | None) -> float:
    if year is None:
        return CPI_TO_NOV2026[2019]
    return CPI_TO_NOV2026.get(year, CPI_TO_NOV2026[2019] if year < 2019 else 1.0)


def tramer_band(ratio: float) -> str:
    return "A" if ratio < 0.03 else ("F1" if ratio < 0.10 else ("F2" if ratio < 0.25 else "R"))


def evaluate_damage(car: Car, out: dict[str, list]) -> None:
    """spec 6.1 damage table + user rules. Appends to out[R|X|F2|F1|notes]."""
    structure_ok = any(f["kind"] == "structure_original" for f in car.pdf_facts)
    for fact in car.pdf_facts:
        if fact["kind"] == "structural_damage":
            out["R"].append(fact["text"])
        elif fact["kind"] == "panel_damage":
            out["F2"].append(f"{fact['text']}: ne iş yapıldı?")
        elif fact["kind"] in ("note", "structure_original"):
            out["notes"].append(fact["text"])
    parts = car.parts
    if parts is None:
        out["F2"].append("Boya/değişen bilgisi yok: ekspertiz raporu iste")
        return

    def st(p: str) -> str | None:
        return parts.get(p)

    hood, roof = st("hood"), st("roof")
    if hood in WORKED:
        out["R"].append(f"kaput {STATUS_TR[hood]}")
    elif hood == "sokulup_takilmis":
        out["F2"].append("Kaput sökülüp takılmış: neden? (darbe izi?)")
    if roof in WORKED:
        out["R"].append(f"tavan {STATUS_TR[roof]}")
    elif roof == "sokulup_takilmis":
        out["F2"].append("Tavan sökülüp takılmış: cam tavan mı?")
    unknown_main = [p for p in MAIN_PANELS if st(p) in (None, "belirtilmemis")]
    if unknown_main:
        hr = [PART_TR[p] for p in ("hood", "roof") if p in unknown_main]
        others = len(unknown_main) - len(hr)
        if hr and others:
            out["F2"].append(f"İşaretsiz parçalar ({' + '.join(hr)} + {others} parça) orijinal mi?")
        elif hr:
            out["F2"].append(f"{' ve '.join(hr).capitalize()} orijinal mi? (belirtilmemiş)")
        else:
            names = ", ".join(PART_TR[p] for p in unknown_main[:3])
            out["F2"].append(f"Belirtilmemiş {others} parça ({names}) orijinal mi?")

    for side, tr in (("left", "sol"), ("right", "sağ")):
        sill = st(f"sill_{side}")
        doors = [p for p in (f"front_{side}_door", f"rear_{side}_door") if st(p) == "degisen"]
        if doors:
            door_names = ", ".join(PART_TR[p] for p in doors)
            if sill in PAINT:
                # spec 6.1 doors row: door replaced together with sill/B-pillar work -> R
                out["R"].append(f"değişen kapı ({door_names}) + {tr} marşpiyel boyalı")
            elif structure_ok:
                out["F1"].append(f"değişen kapı ({door_names}), direk orijinal")
            else:
                out["F2"].append(f"Değişen kapı ({door_names}): B direği ve marşpiyel işlemsiz mi?")
        if st(f"front_{side}_fender") == "degisen":
            if structure_ok:
                out["F1"].append(f"{tr} ön çamurluk değişen (podye orijinal)")
            else:
                out["F2"].append(f"{tr.capitalize()} ön çamurluk değişen: {tr} podye işlemsiz mi?")
        rear = st(f"rear_{side}_fender")
        if rear == "degisen":
            out["X"].append(f"{tr} arka çamurluk değişen (kaynaklı parça, C direği yakın)")
        elif rear == "boyali":
            out["F1"].append(f"{tr} arka çamurluk boyalı")
        if sill == "degisen":
            out["R"].append(f"{tr} marşpiyel değişen")
        elif sill in PAINT and not structure_ok and not doors:
            out["F2"].append(f"{tr.capitalize()} marşpiyel boyalı: podye/taban işlemi var mı?")
        side_panels = (f"front_{side}_fender", f"front_{side}_door", f"rear_{side}_door",
                       f"rear_{side}_fender")
        cluster = [st(p) for p in side_panels]
        if all(s in WORKED for s in cluster):
            if sill in WORKED:
                out["R"].append(f"{tr} yan komple işlemli + marşpiyel")
            else:
                out["F2"].append(f"{tr.capitalize()} yan komple işlemli: direk/marşpiyel teyidi")
    if st("trunk_lid") == "degisen":
        out["F1"].append("bagaj kapağı değişen (arka panel/havuz sorulmalı)")
    painted = sum(1 for p in MAIN_PANELS if st(p) in PAINT)
    replaced = sum(1 for p in MAIN_PANELS if st(p) == "degisen")
    if painted + replaced >= 9:
        if hood == "orijinal":
            out["F2"].append("Komple boya şüphesi: kaç parça boyalı?")
        else:
            out["R"].append("komple boyalı")
    elif painted >= 5 or replaced >= 3:
        out["F2"].append(f"Çok parça işlemli (boyalı {painted}, değişen {replaced}): ekspertiz şart")
    elif painted >= 3:
        out["F1"].append(f"{painted} parça boyalı")
    headlight_replaced = "degisen" in (st("headlight_left"), st("headlight_right"))
    if headlight_replaced and st("front_bumper") in WORKED:
        out["F1"].append("önden darbe izi (far değişen)")
    serious = {"gocuk", "ezik", "hasarli", "kirik", "catlak", "dolu hasari"}

    def micro_text(part_test) -> str:
        found = sorted({d for p, d in car.micro if part_test(p) and d in serious})
        return "/".join(MICRO_TR.get(d, d) for d in found)

    roof_dmg = micro_text(lambda p: p == "tavan")
    if roof_dmg:
        out["F2"].append(f"Tavanda {roof_dmg} (Otokoç kaydı): boyasız onarım mı, işlem var mı?")
    pillar_dmg = micro_text(lambda p: "tavan sutunu" in p)
    if pillar_dmg:
        out["F2"].append(f"Tavan sütununda {pillar_dmg} (Otokoç kaydı): direk işlemi var mı?")
    hood_dmg = micro_text(lambda p: p == "motor kaputu")
    if hood_dmg:
        out["notes"].append(f"kaputta {hood_dmg} (boyasız)")
    if any(p == "on cam" and d in ("kirik", "catlak") for p, d in car.micro):
        out["notes"].append("ön camda çatlak/kırık")


def evaluate_tramer(car: Car, kasko: int | None, out: dict[str, list]) -> dict[str, Any]:
    info: dict[str, Any] = {"tl": car.tramer_tl, "kasko": kasko}
    if car.tramer_tl is None:
        out["teyit"].append("tramer bilinmiyor (SBM/PARÇA sorgusu)")
        return info
    if car.tramer_tl == 0:
        out["notes"].append("tramer 0 (kazasız demek değil)")
        info["ratio"] = 0.0
        return info
    if not kasko:
        out["notes"].append(f"tramer {tl(car.tramer_tl)} TL (kasko yok, oran hesaplanamadı)")
        if car.tramer_tl > 100_000:
            out["F2"].append(f"Tramer {tl(car.tramer_tl)} TL: hangi parçalar? (PARÇA sorgusu)")
        return info
    ratio_now = car.tramer_tl / kasko
    info["ratio"] = round(ratio_now, 4)
    dated = [r for r in car.tramer_records or [] if r.get("date") and r.get("tl")]
    if dated:
        adj = sum(r["tl"] * cpi_factor(int(r["date"][-4:])) for r in dated) / kasko
        info["ratio_cpi"] = round(adj, 4)
        years = sorted({int(r["date"][-4:]) for r in dated})
        primary = adj
        label = f"tramer {tl(car.tramer_tl)} TL ({'/'.join(map(str, years))}; enflasyonla {pct(adj)})"
    else:
        worst = car.tramer_tl * cpi_factor(car.year) / kasko
        info["ratio_worst"] = round(worst, 4)
        primary = ratio_now
        label = f"tramer {tl(car.tramer_tl)} TL ({pct(ratio_now)})"
        if tramer_band(worst) in ("F2", "R") and tramer_band(ratio_now) in ("A", "F1"):
            out["F2"].append(f"Tramer {tl(car.tramer_tl)} TL hangi yıl? (eskiyse oran {pct(worst, 0)})")
    band = tramer_band(primary)
    info["band"] = band
    if band == "A":
        out["notes"].append(label)
    elif band == "F1":
        out["notes"].append(label + " → PARÇA sorgusu önerilir")
    elif band == "F2":
        out["F2"].append(f"Tramer yüksek ({pct(primary)}): hangi parçalar? (PARÇA sorgusu)")
    else:
        out["R"].append(f"tramer çok yüksek ({pct(primary, 0)} kasko)")
    if car.tramer_query_date:
        try:
            qd = datetime.strptime(car.tramer_query_date, "%d.%m.%Y").date()
            age = (TODAY - qd).days
            if age > 30:
                out["notes"].append(f"tramer sorgusu {age} gün önce: güncel sorgu şart")
        except ValueError:
            pass
    return info


def decide(car: Car, ctx: dict[str, Any]) -> dict[str, Any]:
    """F5 for one listing that passed F1-F4. Returns the verdict dict stored in car.res['f5']."""
    tier = car.res["f1"]["tier"]
    out: dict[str, list] = {"R": [], "X": [], "F2": [], "F1": [], "notes": [], "teyit": []}
    evaluate_damage(car, out)
    match = car.res.get("tsb")
    kasko = match["kasko"] if match and match["quality"] != "zayif" else None
    tramer = evaluate_tramer(car, kasko, out)
    if car.heavy_damage is None:
        if car.acquisition and "ihale" in car.acquisition:
            out["F2"].append("İhaleden alınmış: ağır hasar / pert kaydı var mı?")
        else:
            out["teyit"].append("ağır hasar kaydı (SBM)")
    if car.seller == "private" and car.parts is not None:
        out["F2"].append("Bireysel satıcı: şema satıcı beyanı, ekspertiz raporu var mı?")
    if car.res["f3"].get("question"):
        out["F2"].append(car.res["f3"]["question"])
    for flag in car.res["f1"].get("flags") or []:
        out["F2"].append(f"Teyit: {flag}")
    if car.res["f3"].get("tsb_flag"):
        out["F2"].append(f"Teyit: {car.res['f3']['tsb_flag']} (model yılı/versiyon)")
    if car.acquisition and any(k in car.acquisition for k in ("kiralama", "filo", "sirket araci")):
        out["notes"].append("eski kiralık/filo")
    if car.km and car.year:
        age = max(0.5, (TODAY.year + 0.9) - car.year)
        per_year = car.km / age
        if per_year > 30_000:
            out["notes"].append(f"yılda ~{round(per_year / 1000)} bin km (filo izi)")
    if car.km and car.km > 200_000:
        out["notes"].append(f"km yüksek ({tl(car.km)})")
    if car.damage_count and car.damage_count >= 3:
        out["notes"].append(f"{car.damage_count} hasar kaydı (SBM)")
    f1_note = car.res["f1"].get("note")
    if f1_note:
        out["notes"].insert(0, f1_note.replace("Dikkat listesi: ", "Dikkat: "))
    if car.seller == "private":
        out["notes"].append("bireysel satıcı (Otokoç platformu)")
    elif car.seller == "konsinye":
        out["notes"].append("konsinye (sahibi bireysel)")

    nego = reach_probability(car)
    value = valuation(car, ctx)
    r = value.get("r")
    if nego.get("note"):
        out["notes"].append(nego["note"])
    expensive = r is not None and r > EXPENSIVE_R_MIN.get(value.get("confidence", "düşük"), 0.15)
    if r is not None and r > 0.05 and not expensive:
        out["notes"].append(f"emsallerden {pct(r, 0)} pahalı")

    category, reason = None, None
    hard = out["R"]
    if hard or out["X"]:
        if not hard and r is not None and r <= RISKY_R_MAX:
            category, reason = "RISKLI_UCUZ", f"{out['X'][0]}, ama piyasanın {pct(-r, 0)} altı"
        else:
            category, reason = "ALINMAZ", (hard or out["X"])[0]
    elif nego["p"] < P_MAYBE:
        category, reason = "ALINMAZ", f"1.150.000'e inmez (gereken indirim {pct(nego['required'])})"
    elif tier == DIKKAT and not (r is not None and r <= DIKKAT_R_MAX):
        why = (f1_note or "Dikkat grubu").replace("Dikkat listesi: ", "Dikkat grubu: ")
        position = f"piyasaya göre {pct(r, 0, sign=True)}" if r is not None else "piyasa verisi az"
        category, reason = "ALINMAZ", f"{why}; çok ucuz değil ({position})"
    elif expensive:
        category, reason = "ALINMAZ", f"pahalı: emsallerin ~{pct(r, 0)} üstünde"
    elif out["F2"]:
        category, reason = "ARA", out["F2"][0]
    elif nego["p"] < P_OK:
        category, reason = "ARA", f"Pazarlıkla 1.150.000'e iner mi? (gereken {pct(nego['required'])})"
    else:
        category = "ALINIR"
        bits = ["kaput/tavan orijinal"]
        if tramer.get("ratio") is not None:
            shown_ratio = tramer.get("ratio_cpi", tramer["ratio"])
            bits.append("tramer 0" if tramer["ratio"] == 0 else f"tramer {pct(shown_ratio)}")
        else:
            bits.append("tramer ?")
        if nego["required"] > 0:
            bits.append(f"~{pct(nego['required'])} pazarlık")
        if r is not None:
            bits.append("piyasa ortası" if abs(r) < 0.03 else
                        (f"piyasanın {pct(-r, 0)} altı" if r < 0 else f"piyasanın {pct(r, 0)} üstü"))
        reason = ", ".join(bits)
    return {"karar": category, "neden": reason, "red": hard, "x": out["X"], "sorular": out["F2"],
            "notlar_f1": out["F1"], "notlar": out["notes"], "teyit": out["teyit"], "tramer": tramer,
            "pazarlik": nego, "piyasa": value}


def valuation(car: Car, ctx: dict[str, Any]) -> dict[str, Any]:
    match = car.res.get("tsb")
    family = car.res["f1"]["family"]
    if not match or match["quality"] == "zayif" or car.price is None:
        return {"r": None, "note": "TSB eşleşmesi yok/zayıf"}
    prior: Prior = ctx["prior"]
    prior_key, entry = prior.entry(family, car)
    kasko = match["kasko"]
    comps = [p for p in ctx["points_by_family"].get(family, []) if p["id"] != car.id]
    same = [p for p in comps if p["year"] == car.year]
    pool = same if len(same) >= 3 else [p for p in comps if p["year"] is not None and car.year is not None
                                         and abs(p["year"] - car.year) <= 1]
    residuals = [p["ratio"] - prior.predict(entry, p["year"], p["km"]) for p in pool]
    batches = {(p["source"], p["dealer"]) for p in pool}
    n_eff = len(batches)
    weight = n_eff / (n_eff + float(entry.get("prior_weight", PRIOR_WEIGHT_DEFAULT))) if pool else 0.0
    shift = statistics.median(residuals) if residuals else 0.0
    expected = prior.predict(entry, car.year, car.km) + weight * shift
    fair = kasko * expected
    r = car.price / fair - 1 if fair > 0 else None
    return {"r": round(r, 4) if r is not None else None, "fair": round(fair),
            "expected_ratio": round(expected, 4), "ratio": round(car.price / kasko, 4), "n_comps": len(pool),
            "n_batches": n_eff, "prior_key": prior_key, "confidence": "orta" if n_eff >= 5 else "düşük"}


# ================================================================== pipeline
def run_filters(car: Car, matcher: TsbMatcher) -> None:
    res = car.res
    asla = asla_reason(car)
    if asla:
        res["f1"] = {"pass": False, "tier": ASLA, "code": asla[0], "reason": asla[1], "family": None,
                     "label": f"{car.make} {car.model}", "flags": []}
    else:
        fam = family_of(car)
        tier = fam["tier"]
        note = fam.get("note")
        if fam.get("plan_years") and car.year:
            lo, hi = fam["plan_years"]
            if car.year < lo:
                tier = DIKKAT
                note = f"plan yılları ({lo}-{hi}) öncesi"
            elif car.year > hi:
                note = (note + "; " if note else "") + f"plan yılı sonrası (plan {lo}-{hi}, aynı aile)"
        res["f1"] = {"pass": True, "tier": tier, "code": None, "reason": None, "family": fam["family"],
                     "label": fam["label"], "note": note, "flags": fam["flags"]}
    # F2 asking price band
    price = car.price
    if price is None:
        res["f2"] = {"pass": False, "code": "F2_FIYAT_YOK", "reason": "fiyat yok"}
    elif price < BAND_MIN:
        res["f2"] = {"pass": False, "code": "F2_ALT", "reason": f"{tl(price)} TL (bant altı)"}
    elif price > BAND_MAX:
        res["f2"] = {"pass": False, "code": "F2_UST", "reason": f"{tl(price)} TL (bant üstü)"}
    else:
        res["f2"] = {"pass": True}
    # F3 automatic (AMT = manual; unknown -> question; TSB variant x year check, spec 5.3/5.6)
    override = f3_override(car)
    status, why = matcher.gearbox_check(car)
    from_text = car.gearbox_basis.startswith("token:")
    if override:
        res["f3"] = {"pass": False, "code": "F3_ROBOTIZE", "reason": override}
    elif car.gearbox == "amt":
        res["f3"] = {"pass": False, "code": "F3_ROBOTIZE", "reason": "robotize tek kavrama (manuel sayılır)"}
    elif car.gearbox == "manual":
        res["f3"] = {"pass": False, "code": "F3_MANUEL", "reason": "manuel"}
    elif status == "amt_only" and not from_text:
        res["f3"] = {"pass": False, "code": "F3_ROBOTIZE", "reason": why}
    elif car.gearbox == "unknown":
        res["f3"] = {"pass": True, "question": "Vites türü teyidi: hangi otomatik kutu? (robotize değil mi?)",
                     "tsb_flag": why if status in ("none", "no_year") else None}
    else:
        res["f3"] = {"pass": True, "tsb_flag": why if status in ("amt_only", "none", "no_year") else None}
    # F4 heavy damage / LPG / MA plate
    if car.heavy_damage is True:
        res["f4"] = {"pass": False, "code": "F4_AGIR_HASAR", "reason": "ağır hasar kaydı"}
    elif is_lpg(car):
        res["f4"] = {"pass": False, "code": "F4_LPG", "reason": "LPG"}
    elif car.plate and re.fullmatch(r"\d{2}MA\d{2,5}", car.plate):
        res["f4"] = {"pass": False, "code": "F4_MA_PLAKA", "reason": "MA plaka"}
    else:
        res["f4"] = {"pass": True}


def first_fail(car: Car) -> tuple[str, str, str] | None:
    for step in ("f1", "f2", "f3", "f4"):
        r = car.res[step]
        if not r["pass"]:
            return step.upper(), r["code"], r["reason"]
    return None


def in_scope(car: Car) -> bool:
    """price_points scope: model list (not Asla) + real automatic + no LPG/heavy damage; any price."""
    return car.res["f1"]["pass"] and car.res["f3"]["pass"] and car.res["f4"]["pass"] and car.price is not None


def build_points(cars: list[Car]) -> list[dict[str, Any]]:
    points = []
    for car in cars:
        if not in_scope(car):
            continue
        match = car.res.get("tsb")
        kasko = match["kasko"] if match else None
        ratio = car.price / kasko if kasko else None
        sane = bool(ratio) and RATIO_SANE[0] <= ratio <= RATIO_SANE[1]
        usable = bool(match and match["quality"] != "zayif" and sane)
        f1 = car.res["f1"]
        points.append({
            "id": car.id, "family": f1["family"], "label": f1["label"], "tier": f1["tier"],
            "make": car.make, "model": car.model, "version": car.version, "year": car.year, "km": car.km,
            "price": car.price, "kasko": kasko, "ratio": round(ratio, 4) if ratio else None, "usable": usable,
            "source": car.source, "city": car.city, "dealer": car.dealer or car.source,
            "gearbox": car.gearbox, "fuel": car.fuel, "in_band": car.res["f2"]["pass"],
            "tsb_key": match["key"] if match else None, "tsb_type": match["name"] if match else None,
            "match_score": match["score"] if match else None,
            "match_quality": match["quality"] if match else None, "url": car.url,
        })
    return points


# ================================================================== aggregates
def aggregate(points: list[dict[str, Any]], prior: Prior) -> dict[str, Any]:
    fams: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for p in points:
        if p["usable"]:
            fams[p["family"]].append(p)
    out = {}
    tier_rank = {"P1": 0, "P2": 1, DIKKAT: 2}
    order = sorted(fams, key=lambda f: (tier_rank.get(fams[f][0]["tier"], 3), -len(fams[f]), f))
    for family in order:
        rows = fams[family]
        prior_key, entry = prior.entry(family)
        by_year = {}
        for year in sorted({p["year"] for p in rows if p["year"] is not None}):
            ys = [p for p in rows if p["year"] == year]
            ratios = [p["ratio"] for p in ys]
            kms = [p["km"] for p in ys if p["km"] is not None]
            adj = [p["ratio"] - prior.km_effect(entry, p["km"]) for p in ys]
            pred = [prior.predict(entry, year, p["km"]) for p in ys]
            obs_med = statistics.median(ratios)
            prior_med = statistics.median(pred)
            by_year[str(year)] = {
                "n": len(ys), "n_batches": len({(p["source"], p["dealer"]) for p in ys}),
                "median": round(obs_med, 3), "p25": round(quantile(ratios, 0.25), 3),
                "p75": round(quantile(ratios, 0.75), 3),
                "km_median": round(statistics.median(kms)) if kms else None,
                "price_median": round(statistics.median(p["price"] for p in ys)),
                "kasko_median": round(statistics.median(p["kasko"] for p in ys)),
                "obs_at_100k_median": round(statistics.median(adj), 3),
                "prior_p50_at_100k": round(prior.p50(entry, year), 3),
                "prior_at_obs_km_median": round(prior_med, 3),
                "diff_pp": round((obs_med - prior_med) * 100, 1),
            }
        ratios = [p["ratio"] for p in rows]
        resid = [p["ratio"] - prior.predict(entry, p["year"], p["km"]) for p in rows]
        diff = statistics.median(resid) * 100
        comment = ("önselle uyumlu" if abs(diff) < 3 else
                   (f"ilanlar önselden {abs(diff):.0f} puan yüksek" if diff > 0 else
                    f"ilanlar önselden {abs(diff):.0f} puan düşük")).replace(".", ",")
        out[family] = {
            "label": rows[0]["label"], "tier": rows[0]["tier"], "prior_key": prior_key,
            "all_years": {"n": len(rows), "median": round(statistics.median(ratios), 3),
                          "p25": round(quantile(ratios, 0.25), 3), "p75": round(quantile(ratios, 0.75), 3)},
            "median_diff_vs_prior_pp": round(diff, 1), "prior_comparison": comment, "by_year": by_year,
        }
    return out


# ================================================================== near misses
def near_miss_reason(car: Car) -> tuple[str, str, float] | None:
    """Exactly one blocking reason for a P1/P2 listing (else None). Returns (kind, text, closeness)."""
    f1 = car.res["f1"]
    if not f1["pass"] or f1["tier"] not in ("P1", "P2") or not car.res["f4"]["pass"] or car.price is None:
        return None
    blockers = []
    if not car.res["f2"]["pass"]:
        if car.price > BAND_MAX:
            if car.price > 1_400_000:
                return None
            blockers.append(("fiyat", f"{tl(car.price)} TL (bant üstü)", (car.price - BAND_MAX) / BAND_MAX))
        elif car.price >= 900_000:
            blockers.append(("fiyat", f"{tl(car.price)} TL (bant altı)", (BAND_MIN - car.price) / BAND_MIN))
        else:
            return None
    if not car.res["f3"]["pass"]:
        blockers.append(("vites", car.res["f3"]["reason"], 0.05))
    # damage-only evaluation with the same rules (independent of price band and gearbox)
    out: dict[str, list] = {"R": [], "X": [], "F2": [], "F1": [], "notes": [], "teyit": []}
    evaluate_damage(car, out)
    match = car.res.get("tsb")
    kasko = match["kasko"] if match and match["quality"] != "zayif" else None
    evaluate_tramer(car, kasko, out)
    for text in out["R"] + out["X"]:
        blockers.append(("hasar", text, 0.04))
    if car.res["f2"]["pass"]:
        nego = reach_probability(car)
        if nego["p"] < P_MAYBE:
            if nego["required"] > 0.07:
                return None
            text = f"1.150.000 için {pct(nego['required'])} indirim gerekir"
            blockers.append(("pazarlik", text, nego["required"]))
    if len(blockers) != 1:
        return None
    kind, text, closeness = blockers[0]
    known_clean = car.parts is not None and not out["F2"]
    return kind, text, closeness + (0 if known_clean else 0.03)


# ================================================================== report
KARAR_TR = {"ALINIR": "✅ ALINIR", "ARA": "📞 ARA", "RISKLI_UCUZ": "⚠️ RİSKLİ UCUZ", "ALINMAZ": "❌ ALINMAZ"}


TRIM_WORDS = [
    "esprit alpine", "rs line", "gt line", "gt-line", "x-pack", "trend x", "joy comfort", "touch plus",
    "urban plus", "easy plus", "lounge plus", "street plus", "black edition", "sky pack", "vision plus",
    "joy", "touch", "icon", "evolution", "equilibre", "techno", "easy", "urban", "lounge", "street",
    "limited", "mirror", "dream", "flame", "passion", "vision", "comfortline", "highline", "trendline",
    "style", "elite", "jump", "prestige", "comfort", "essential", "expression", "extreme", "titanium",
    "active", "advance", "premium", "life", "fun", "cool", "spirit", "tekna", "visia", "platinum",
    "executive", "elegance", "intensive", "shine", "feel", "allure", "edition", "enjoy", "design",
    "impression", "cross"]
TRIM_DISPLAY = {"rs line": "RS Line", "gt line": "GT Line", "gt-line": "GT Line", "x-pack": "X-Pack",
                "trend x": "Trend X"}


def trim_of(version: str) -> str:
    """Package words from the version text (Joy, Touch, Easy, Dream ...) for a short table cell."""
    text = fold(version)
    found: list[tuple[int, int, str]] = []
    for word in sorted(TRIM_WORDS, key=len, reverse=True):
        for m in re.finditer(rf"(?<![0-9a-z]){re.escape(word)}(?![0-9a-z])", text):
            if any(a <= m.start() < b or a < m.end() <= b for a, b, _ in found):
                continue
            found.append((m.start(), m.end(), word))
    found.sort()
    return " ".join(TRIM_DISPLAY.get(w, w.title()) for _, _, w in found[:3])


def short_model(car: Car) -> str:
    label = car.res["f1"]["label"]
    trim = trim_of(car.version)
    if "Cross" in label:
        trim = " ".join(t for t in trim.split() if t != "Cross")
    return f"{label} · {trim}" if trim else label


def city_text(car: Car) -> str:
    if not car.city:
        return "-"
    if car.distance_km is None:
        return car.city
    return f"{car.city} ({car.distance_km} km)" if car.distance_km else "**Konya**"


def md_cell(text: Any) -> str:
    return str(text).replace("|", "/").replace("\n", " ")


def family_market_lines(points: list[dict[str, Any]], families: list[str], prior: Prior) -> list[str]:
    rows = [p for p in points if p["family"] in families]
    if not rows:
        return ["- Bugün üç kaynakta bu aileden otomatik ilan yok."]
    near_budget = [p for p in rows if p["price"] <= 1_350_000] or rows
    years = Counter(p["year"] for p in near_budget if p["year"])
    chosen = [year for year, _ in sorted(years.items(), key=lambda kv: (-kv[1], -kv[0]))[:2]]
    lines = []
    typical = []
    for year in chosen:
        ys = [p for p in rows if p["year"] == year]
        kms = [p["km"] for p in ys if p["km"] is not None]
        prices = [p["price"] for p in ys]
        if len(ys) == 1:
            km_text = f"{round(kms[0] / 1000)} bin km" if kms else "km ?"
            typical.append(f"{year} · {km_text}: {mtl(prices[0])} (n=1)")
            continue
        km_text = "km ?"
        if kms:
            km_text = f"{round(quantile(kms, 0.25) / 1000)}-{round(quantile(kms, 0.75) / 1000)} bin km"
        price_text = f"{mtl(quantile(prices, 0.25))}-{mtl(quantile(prices, 0.75))}"
        typical.append(f"{year} · {km_text}: {price_text} (n={len(ys)})")
    lines.append("- Bütçeye en yakın yıllar: " + "; ".join(typical))
    usable = [p for p in rows if p["usable"] and p["year"] in chosen]
    if usable:
        med = statistics.median(p["ratio"] for p in usable)
        resid = [p["ratio"] - prior.predict(prior.entry(p["family"])[1], p["year"], p["km"]) for p in usable]
        d = statistics.median(resid) * 100
        prior_text = ("önselle uyumlu" if abs(d) < 3 else
                      f"önselden {abs(d):.0f} puan {'düşük' if d < 0 else 'yüksek'} (km'ye göre)")
        head = f"- Bu yıllarda ilan/kasko medyanı {med:.2f} (n={len(usable)}); ".replace(".", ",")
        lines.append(head + prior_text)
    else:
        lines.append("- İlan/kasko: TSB eşleşmesi yok")
    in_band = [p for p in rows if p["in_band"]]
    cheap = [p for p in in_band if p["price"] <= 1_173_000]
    if in_band:
        lines.append(f"- Bant içinde {len(in_band)} ilan; {len(cheap)} tanesi ≤ 1,17 M "
                     "(pazarlıkla bütçeye girebilir)")
    else:
        lines.append("- Bugün bant içinde (950 bin–1,3 M) ilan yok")
    return lines


PRIORITY_FAMILIES = [
    ("Toyota 1.8 Hybrid (Corolla, C-HR, Auris)", ["corolla_e210_sedan_hybrid", "corolla_e210_hb_ts_hybrid",
                                                 "chr_ax10_hybrid", "chr_ax20_hybrid", "auris_e180_hybrid",
                                                 "prius_hybrid", "corolla_cross_hybrid"]),
    ("Corolla 1.6 Multidrive S (2019-20)", ["corolla_e210_sedan_16"]),
    ("Megane 4 1.3 TCe EDC", ["megane4_13tce"]),
    ("Megane 4 1.5 dCi / Blue dCi EDC", ["megane4_15dci_110", "megane4_15bluedci"]),
    ("Clio 5 1.0 TCe X-Tronic", ["clio5_10tce_xtronic"]),
    ("Clio 5 1.3 TCe EDC", ["clio5_13tce"]),
    ("Egea 1.6 Multijet 130 DCT (+ Cross)", ["egea_16_mjet_130_dct", "egea_cross"]),
    ("Egea 1.6 Multijet 120 DCT / E-torQ AT", ["egea_16_mjet_120_dct", "egea_16_etorq_at"]),
]


def render_report(ctx: dict[str, Any], survivors: list[Car], near: list[tuple[Car, str]],
                  points: list[dict[str, Any]], funnel: dict[str, Any]) -> str:
    cat = Counter(c.res["f5"]["karar"] for c in survivors)
    steps = funnel["steps"]

    def dropped(step: str) -> int:
        return steps[step]["in"] - steps[step]["pass"]

    no_reasons: Counter = Counter()
    for c in survivors:
        f5 = c.res["f5"]
        if f5["karar"] != "ALINMAZ":
            continue
        neden = f5["neden"]
        if neden.startswith("1.150.000"):
            no_reasons["1,15 M'ye inmez"] += 1
        elif neden.startswith(("kaput", "tavan")):
            no_reasons["kaput/tavan işlemli"] += 1
        elif neden.startswith("pahalı"):
            no_reasons["emsallerden pahalı"] += 1
        elif "çok ucuz değil" in neden:
            no_reasons["Dikkat grubu, ucuz değil"] += 1
        else:
            no_reasons["diğer hasar"] += 1
    lines = [f"# Kurumsal stok taraması — {ctx['snapshot_tr']}", ""]
    lines += [
        f"- **Taranan:** {funnel['rows_total']} ilan (Renew {funnel['rows_by_source']['renew']}, "
        f"Toyota {funnel['rows_by_source']['toyota']}, Otokoç {funnel['rows_by_source']['otokoc']}); "
        f"tekrarlar çıkınca {funnel['unique']}.",
        f"- **Elenen:** model listesi dışı {dropped('F1')} · fiyat bandı dışı {dropped('F2')} · "
        f"otomatik değil {dropped('F3')} · LPG/ağır hasar {dropped('F4')} → **kalan {len(survivors)}**.",
        f"- **Karar:** ✅ ALINIR {cat.get('ALINIR', 0)} · 📞 ARA {cat.get('ARA', 0)} · ⚠️ RİSKLİ UCUZ "
        f"{cat.get('RISKLI_UCUZ', 0)} · ❌ ALINMAZ {cat.get('ALINMAZ', 0)} ("
        + ", ".join(f"{k} {v}" for k, v in no_reasons.most_common()) + ").",
        "- **Pazarlık varsayımı:** kurumsal fiyatlar neredeyse sabit (Renew/Toyota bayisi ~%1,5, "
        "Otokoç ~%0,75). 1.150.000'e inmesi için ilan fiyatı pratikte **≤ ~1,17 M** olmalı.",
        "- **Her alımdan önce:** SBM/TRAMER sorgusu (ağır hasar + PARÇA) ve kendi ekspertizin. "
        "Bu üç sitede ağır hasar, direk, podye, şase ve bagaj havuzu yazmıyor.",
        "",
    ]

    lines += ["## Bugün kurumsal stoklarda kriterlerine uyan araçlar", ""]
    rank = {"P1": 0, "P2": 1, DIKKAT: 2}

    def r_of(c: Car) -> float:
        r = c.res["f5"]["piyasa"].get("r")
        return r if r is not None else 0.0

    def dikkat_items(c: Car) -> list[str]:
        f5 = c.res["f5"]
        items = f5["notlar_f1"] + [n for n in f5["notlar"] if not n.startswith("tramer 0")]
        if f5["karar"] == "ARA" and len(f5["sorular"]) > 1:
            items.insert(0, f"+{len(f5['sorular']) - 1} soru daha")
        return items[:3]

    alinir = sorted([c for c in survivors if c.res["f5"]["karar"] == "ALINIR"],
                    key=lambda c: (rank.get(c.res["f1"]["tier"], 3), r_of(c), c.distance_km or 0,
                                   c.price or 0))
    risky = sorted([c for c in survivors if c.res["f5"]["karar"] == "RISKLI_UCUZ"], key=r_of)
    def unknown_panels(c: Car) -> int:
        return sum(1 for p in MAIN_PANELS if (c.parts or {}).get(p) in (None, "belirtilmemis"))

    ara = sorted([c for c in survivors if c.res["f5"]["karar"] == "ARA"],
                 key=lambda c: (rank.get(c.res["f1"]["tier"], 3),
                                len(c.res["f5"]["sorular"]) + unknown_panels(c) / 4, r_of(c),
                                c.distance_km if c.distance_km is not None else 9999))
    max_alinir, max_ara = 12, 8
    shown = alinir[:max_alinir] + risky + ara[:max_ara]
    header = ["| Karar | Model / paket | Yıl | Km | Fiyat | Şehir | Link | Neden | Dikkat |",
              "|---|---|---|---|---|---|---|---|---|"]

    def row(c: Car) -> str:
        f5 = c.res["f5"]
        return "| " + " | ".join(md_cell(x) for x in [
            KARAR_TR[f5["karar"]], short_model(c), c.year or "-", tl(c.km), tl(c.price), city_text(c),
            f"[{SOURCE_LABEL[c.source]}]({c.url})", f5["neden"], " · ".join(dikkat_items(c)) or "-"]) + " |"

    if shown:
        lines += header + [row(c) for c in shown]
        hidden_alinir = len(alinir) - min(len(alinir), max_alinir)
        hidden_ara = len(ara) - min(len(ara), max_ara)
        if hidden_alinir or hidden_ara:
            lines += ["", f"Kısa tutmak için gösterilmeyen: ✅ {hidden_alinir}, 📞 {hidden_ara} "
                          f"(toplam ✅ {len(alinir)}, 📞 {len(ara)}). Tamamı `candidates.json` içinde."]
    else:
        lines.append("Bugün kriterlerin hepsine uyan araç yok.")
    lines.append("")

    konya = [c for c in survivors if c.distance_km == 0]
    lines += ["## Konya'da", ""]
    if konya:
        order = {"ALINIR": 0, "RISKLI_UCUZ": 1, "ARA": 2, "ALINMAZ": 3}
        konya.sort(key=lambda c: (order[c.res["f5"]["karar"]], c.price or 0))
        lines += header + [row(c) for c in konya[:10]]
        if len(konya) > 10:
            lines.append(f"\n+{len(konya) - 10} araç daha `candidates.json` içinde.")
    else:
        lines.append("Bugün Konya'da filtre 1-4'ü geçen araç yok.")
    lines.append("")

    lines += ["## Kıl payı kaçanlar", ""]
    if near:
        lines += ["| Model / paket | Yıl | Km | Fiyat | Şehir | Link | Tek neden |",
                  "|---|---|---|---|---|---|---|"]
        for c, why in near:
            lines.append("| " + " | ".join(md_cell(x) for x in [
                short_model(c), c.year or "-", tl(c.km), tl(c.price), city_text(c),
                f"[{SOURCE_LABEL[c.source]}]({c.url})", why]) + " |")
    else:
        lines.append("Tek bir nedenle kaçan öncelikli araç yok.")
    lines.append("")

    lines += ["## Piyasa notu (öncelikli aileler, üç kaynak)", ""]
    for title, fams in PRIORITY_FAMILIES:
        lines.append(f"**{title}**")
        lines += family_market_lines(points, fams, ctx["prior"])
        lines.append("")
    lines.append("Aile ve yıl bazında tüm oranlar ile önsel karşılaştırması: `kasko_ratios.json`.")
    lines.append("")

    lines += ["## Kısaca yöntem", ""]
    lines += [
        "- ❌: kaput/tavan boyalı-değişen, marşpiyel değişen, bagaj havuzu hasarı, tramer > %25 kasko, "
        "1,15 M'ye inme olasılığı < %20, emsallerden > %10 pahalı. Arka çamurluk değişen yalnız piyasanın "
        "%22+ altındaysa ⚠️.",
        "- 📞: kaput/tavan ya da başka parça \"belirtilmemiş\", ekspertiz yok, kapı/ön çamurluk değişen "
        "(direk/podye sorulur), tramer %10–25 ya da tarihi belirsiz, model yılı tutarsız, pazarlık "
        "olasılığı %20–50.",
        "- Tramer oranı = tramer / aynı tipin Kasım 2026 TSB kasko değeri; tarihi bilinen eski hasar "
        "enflasyonla büyütüldü.",
        "- \"Dikkat\" grubu (Taliant/Sandero CVT, Duster EDC, listede olmayan otomatikler…) yalnız "
        "piyasanın %15+ altındaysa değerlendirilir.",
        "- \"Piyasa\" = aynı aile ve yıldaki kurumsal ilanların ilan/kasko oranı (km'ye göre düzeltilmiş). "
        "Otokoç'un \"belirtilmemiş\" yazdığı parça büyük olasılıkla temiz, ama kural gereği soruldu.",
        "",
        "Dosyalar: `candidates.json` (tüm kararlar, sorular, elenenler), `price_points.csv`, "
        "`kasko_ratios.json`.",
    ]
    return "\n".join(lines) + "\n"


# ================================================================== main
def car_record(car: Car) -> dict[str, Any]:
    f1 = car.res["f1"]
    f5 = car.res.get("f5") or {}
    worked = {k: v for k, v in sorted((car.parts or {}).items()) if v != "orijinal"} if car.parts else None
    return {
        "id": car.id, "karar": f5.get("karar"), "neden": f5.get("neden"), "tier": f1["tier"],
        "family": f1["family"], "label": f1["label"], "source": car.source, "url": car.url,
        "make": car.make, "model": car.model, "version": car.version, "year": car.year, "km": car.km,
        "price": car.price, "city": car.city, "distance_km": car.distance_km, "dealer": car.dealer,
        "plate": car.plate, "seller": car.seller, "gearbox": car.gearbox, "fuel": car.fuel,
        "damage_basis": car.damage_basis, "parts": worked,
        "parts_original_count": sum(1 for v in (car.parts or {}).values() if v == "orijinal"),
        "red": f5.get("red"), "x": f5.get("x"), "sorular": f5.get("sorular"),
        "notlar_f1": f5.get("notlar_f1"), "notlar": f5.get("notlar"), "teyit": f5.get("teyit"),
        "tramer": f5.get("tramer"), "pazarlik": f5.get("pazarlik"), "piyasa": f5.get("piyasa"),
        "tsb": car.res.get("tsb"), "f1_flags": f1.get("flags"), "f1_note": f1.get("note"),
        "f3_tsb_flag": car.res["f3"].get("tsb_flag"), "pdf_facts": [f["text"] for f in car.pdf_facts],
        "duplicates": car.duplicates,
    }


POINT_COLUMNS = ["family", "version", "year", "km", "price", "kasko", "ratio", "source", "city", "id",
                 "label", "tier", "make", "model", "gearbox", "fuel", "in_band", "usable", "tsb_key",
                 "tsb_type", "match_score", "match_quality", "dealer", "url"]


def write_json(path: Path, data: Any) -> None:
    path.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")


def write_points_csv(path: Path, points: list[dict[str, Any]]) -> None:
    buf = io.StringIO()
    writer = csv.DictWriter(buf, fieldnames=POINT_COLUMNS, extrasaction="ignore", lineterminator="\n")
    writer.writeheader()
    for p in sorted(points, key=lambda p: (p["family"], p["year"] or 0, p["price"], p["id"])):
        writer.writerow(p)
    path.write_text(buf.getvalue(), encoding="utf-8")


def survivor_near_miss(car: Car) -> tuple[str, str, float] | None:
    """Near-miss reason for a P1/P2 listing that passed F1-F4 but got ALINMAZ for one reason."""
    if car.res["f1"]["tier"] not in ("P1", "P2"):
        return None
    f5 = car.res["f5"]
    hard = f5["red"] + f5["x"]
    penalty = 0.03 if f5["sorular"] else 0.0
    nego = f5["pazarlik"]
    if len(hard) == 1 and nego["p"] >= P_MAYBE:
        return "hasar", hard[0], 0.04 + penalty
    if not hard and nego["p"] < P_MAYBE and nego["required"] <= 0.07:
        text = f"1.150.000 için {pct(nego['required'])} indirim gerekir"
        return "pazarlik", text, nego["required"] + penalty
    return None


def select_near_misses(cars: list[Car], limit: int = 10, per_kind: int = 3) -> list[tuple[Car, str]]:
    """'Kıl payı kaçanlar': P1/P2 listings with exactly one blocking reason, diverse reasons first."""
    pool = []
    for car in cars:
        if first_fail(car) is None:
            if car.res["f5"]["karar"] != "ALINMAZ":
                continue
            hit = survivor_near_miss(car)
        else:
            hit = near_miss_reason(car)
        if hit:
            pool.append((car, hit))
    tier_rank = {"P1": 0, "P2": 1}
    pool.sort(key=lambda t: (tier_rank.get(t[0].res["f1"]["tier"], 2), t[1][2], -(t[0].year or 0),
                             t[0].km or 0))
    chosen: list[tuple[Car, str]] = []
    counts: Counter = Counter()
    for car, (kind, text, _) in pool:
        if counts[kind] >= per_kind:
            continue
        counts[kind] += 1
        chosen.append((car, text))
        if len(chosen) >= limit:
            break
    return chosen


def build_funnel(all_cars: list[Car], loaded: dict[str, list[Car]], cars: list[Car],
                 merged: list[dict[str, Any]], survivors: list[Car]) -> dict[str, Any]:
    fails: Counter = Counter()
    fails_by_source: dict[str, Counter] = defaultdict(Counter)
    for car in cars:
        ff = first_fail(car)
        if ff:
            fails[f"{ff[0]}:{ff[1]}"] += 1
            fails_by_source[car.source][ff[0]] += 1
    steps = {}
    remaining = list(cars)
    for step in ("f1", "f2", "f3", "f4"):
        passed = [c for c in remaining if c.res[step]["pass"]]
        codes = Counter(c.res[step]["code"] for c in remaining if not c.res[step]["pass"])
        steps[step.upper()] = {"in": len(remaining), "pass": len(passed), "fail_codes": dict(codes)}
        remaining = passed
    by_tier = {t: dict(Counter(c.res["f5"]["karar"] for c in survivors if c.res["f1"]["tier"] == t))
               for t in ("P1", "P2", DIKKAT)}
    return {
        "rows_total": len(all_cars), "rows_by_source": {k: len(v) for k, v in loaded.items()},
        "unique": len(cars), "duplicates_removed": len(all_cars) - len(cars), "dedup_groups": merged,
        "steps": steps, "first_fail_counts": dict(sorted(fails.items())),
        "first_fail_by_source": {src: dict(sorted(c.items())) for src, c in sorted(fails_by_source.items())},
        "survivors": len(survivors), "survivors_by_source": dict(Counter(c.source for c in survivors)),
        "categories": dict(Counter(c.res["f5"]["karar"] for c in survivors)),
        "categories_by_tier": by_tier,
    }


def rejected_rows(cars: list[Car]) -> list[dict[str, Any]]:
    """'Elenenler': every listing that failed F1-F4, with its step, code and reason."""
    rows = []
    for car in cars:
        ff = first_fail(car)
        if ff:
            rows.append({"id": car.id, "source": car.source, "make": car.make, "model": car.model,
                         "version": car.version, "year": car.year, "km": car.km, "price": car.price,
                         "city": car.city, "step": ff[0], "code": ff[1], "reason": ff[2],
                         "tier": car.res["f1"]["tier"], "family": car.res["f1"].get("family")})
    rows.sort(key=lambda r: (r["step"], r["code"] or "", r["id"]))
    return rows


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--snapshot", default=DEFAULT_SNAPSHOT)
    args = parser.parse_args(argv)
    snap = REPO / "samples" / "market" / args.snapshot

    cities = load_cities(CONFIG_DIR / "cities.yaml")
    loaders = {"renew": load_renew, "toyota": load_toyota, "otokoc": load_otokoc}
    inputs = {src: snap / src / "listings.jsonl" for src in loaders}
    loaded = {src: loader(inputs[src], cities) for src, loader in loaders.items()}
    all_cars = [c for src in ("renew", "toyota", "otokoc") for c in loaded[src]]
    pdf_log = apply_pdf_facts(all_cars, snap)
    cars, merged = dedup(all_cars)

    tsb_rows, tsb_priority = load_tsb(TSB_DIR / "tsb_202611.jsonl", TSB_DIR / "priority_types.json")
    matcher = TsbMatcher(tsb_rows, tsb_priority)
    prior = Prior(CONFIG_DIR / "kasko_ratio_prior.yaml")

    for car in cars:
        run_filters(car, matcher)
        if car.res["f1"]["pass"]:
            car.res["tsb"] = matcher.match(car, car.res["f1"]["family"])

    points = build_points(cars)
    points_by_family: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for p in points:
        if p["usable"]:
            points_by_family[p["family"]].append(p)
    snapshot_tr = datetime.strptime(args.snapshot, "%Y-%m-%d").strftime("%d.%m.%Y")
    ctx = {"prior": prior, "points_by_family": points_by_family, "snapshot_tr": snapshot_tr}

    survivors = [c for c in cars if first_fail(c) is None]
    for car in survivors:
        car.res["f5"] = decide(car, ctx)

    near = select_near_misses(cars)
    ratios = aggregate(points, prior)
    funnel = build_funnel(all_cars, loaded, cars, merged, survivors)
    order = {"ALINIR": 0, "RISKLI_UCUZ": 1, "ARA": 2, "ALINMAZ": 3}
    rank = {"P1": 0, "P2": 1, DIKKAT: 2}
    survivors_sorted = sorted(survivors, key=lambda c: (
        order[c.res["f5"]["karar"]], rank.get(c.res["f1"]["tier"], 3), c.res["f5"]["piyasa"].get("r") or 0.0,
        c.price or 0, c.id))
    rejected = rejected_rows(cars)

    file_info = {name: {"path": str(path.relative_to(REPO)).replace("\\", "/"), "sha256": sha256(path)}
                 for name, path in {**inputs, "tsb": TSB_DIR / "tsb_202611.jsonl",
                                    "tsb_priority": TSB_DIR / "priority_types.json",
                                    "kasko_ratio_prior": CONFIG_DIR / "kasko_ratio_prior.yaml",
                                    "cities": CONFIG_DIR / "cities.yaml"}.items()}
    meta = {
        "generated_by": "scripts/market/analyze_snapshot.py", "snapshot": args.snapshot,
        "today": TODAY.isoformat(), "inputs": file_info,
        "rules": {"band": [BAND_MIN, BAND_MAX], "cap_after_negotiation": CAP, "p_ok": P_OK,
                  "p_maybe": P_MAYBE, "dikkat_r_max": DIKKAT_R_MAX, "risky_r_max": RISKY_R_MAX,
                  "tramer_bands": "<3 A, 3-10 not, 10-25 ARA, >25 ALINMAZ", "cpi_to_nov2026": CPI_TO_NOV2026},
        "negotiation_priors": NEGOTIATION, "pdf_facts": pdf_log,
        "notes": [
            "F1 follows the approved plan (P1/P2/Dikkat/Asla); config/models.yaml was not used as "
            "code input.",
            "AMT is rejected at F3 (task rule), not F1. Unknown gearbox passes F3 with a question "
            "(spec 5.3).",
            "Corporate sources show no heavy-damage field: unknown heavy damage is 'teyit edilecek', except "
            "Renew 'İhale' acquisitions (question). Taxi history is not visible in any source.",
            "'Belirtilmemiş' is unknown, never original (spec 6.1); Otokoç diagram pages mark every part "
            "without a record as 'Belirtilmemiş'.",
            "Market position r = price / (K x expected ratio) - 1; expected ratio = prior at the car's km "
            "+ weight x median residual of same family/year corporate comps (weight = batches/(batches+8)).",
        ],
    }
    out_candidates = {"meta": meta, "funnel": funnel,
                      "candidates": [car_record(c) for c in survivors_sorted],
                      "kil_payi": [dict(car_record(c), tek_neden=why) for c, why in near],
                      "elenenler": rejected}
    write_json(snap / "candidates.json", out_candidates)
    write_points_csv(snap / "price_points.csv", points)

    unusable = [p for p in points if not p["usable"]]
    weak = sum(1 for p in unusable if p["match_quality"] in (None, "zayif"))
    ratio_meta = {
        "generated_by": "scripts/market/analyze_snapshot.py", "snapshot": args.snapshot,
        "tsb_file": "202611R3.xlsx (Kasım 2026)", "prior_file": file_info["kasko_ratio_prior"],
        "ratio": "asking price / TSB kasko value of the matched type and model year",
        "rows_used": len(points) - len(unusable),
        "rows_excluded": {"no_or_weak_tsb_match": weak, "ratio_outside_0.4_2.0": len(unusable) - weak},
        "prior_comparison": "diff_pp = observed median - prior predicted at each listing's km "
                            "(prior p50 by model year + km slope with segment factors)",
        "batches": "n_batches = distinct (source, dealer); a fleet batch counts once in valuation",
    }
    write_json(snap / "kasko_ratios.json", {"meta": ratio_meta, "families": ratios})

    report = render_report(ctx, survivors, near, points, funnel)
    (snap / "RAPOR.md").write_text(report, encoding="utf-8")

    print(json.dumps({"rows": len(all_cars), "unique": len(cars), "survivors": len(survivors),
                      "categories": funnel["categories"], "points": len(points),
                      "points_usable": sum(1 for p in points if p["usable"]), "near_misses": len(near)},
                     ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
