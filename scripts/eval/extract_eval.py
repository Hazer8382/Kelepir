"""Live EXTRACT evaluation on real and synthetic documents (round 2a, task R2a-2).

Runs the app's own EXTRACT path (``kelepir.ai.tasks.build_extract_request`` +
``kelepir.ai.claude_cli.run_claude`` + ``ai/schema/extract.json`` + ``ai/prompts/extract.md``)
on prepared inputs, stores every (PII-scrubbed) structured output under ``samples/eval/runs/``
and scores it against hand-built / generated ground truth -> ``samples/eval/results.json``.

Inputs
- real inspection reports: ``samples/market/2026-11-29/*/pdfs/*.pdf`` (ground truth hand-built:
  ``samples/eval/ground_truth/{dexpert,arabam,garanti}.json``);
- synthetic golden artifacts ``samples/golden/artifacts/<id>/`` (ground truth generated from the
  case YAML with ``samples/golden/tools/artifact_content.py``, i.e. exactly what was rendered);
- extension captures: ``extension/tests/fixtures/*.html`` rendered to ``sayfa.txt`` text
  (``scripts/eval/sayfa_txt.py``; ground truth ``samples/eval/ground_truth/ext_*.json``).

Variants (how the material reaches EXTRACT)
- ``img``          every PDF page rendered at 150 dpi (scanned-PDF path / "send the report as photos")
- ``hybrid``       proposed path: layout text (``pdf_layout.py``) as VERİ + only the pages that need pixels
- ``app``          today's app path: ``ingest.intake.prepare_sync`` -> only text-less pages become images
- ``combo``        golden: listing screenshot + report pages as images (user sends screenshots)
- ``text_current`` report text exactly as ``ingest.pdf.read_pdf_text`` gives it (= what ANALYZE reads today)
- ``text_layout``  report text from the proposed layout reader, no images
- ``text``         extension ``sayfa.txt`` (+ the capture note), no images
- ``pipeline``     full app run (Pipeline.process_input + the queued F6 job) for the Konya Taliant

Safety
- Never touches ``data/``: a throwaway KELEPIR_DATA_DIR (default: a new temp folder) with a copy of
  ``config/`` (watch/processed folders redirected into it) is used; the script refuses the repo data dir.
- No network from this script. claude runs with the app's flags (Read only for EXTRACT; ANALYZE
  may use WebSearch/WebFetch with sahibinden/arabam denied by the app's permission rules).
- Stored outputs are scrubbed (plates, VIN-like tokens, phones, names); leaks are counted, not stored.

Usage (PowerShell, repo root)
  .\\.venv\\Scripts\\python.exe scripts\\eval\\extract_eval.py --list
  .\\.venv\\Scripts\\python.exe scripts\\eval\\extract_eval.py --dry-run
  .\\.venv\\Scripts\\python.exe scripts\\eval\\extract_eval.py --limit 3            # next 3 not-yet-run items
  .\\.venv\\Scripts\\python.exe scripts\\eval\\extract_eval.py --only g030.combo --force
  .\\.venv\\Scripts\\python.exe scripts\\eval\\extract_eval.py --rescore            # score stored runs only
  .\\.venv\\Scripts\\python.exe scripts\\eval\\extract_eval.py --only dexpert.hybrid --tag v2 \\
      --prompt-file samples\\eval\\proposed\\extract.md --schema-file samples\\eval\\proposed\\extract.json
  .\\.venv\\Scripts\\python.exe scripts\\eval\\extract_eval.py --only garanti.pipeline --analyze
"""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import os
import re
import shutil
import sys
import tempfile
import time
import unicodedata
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any

REPO = Path(__file__).resolve().parents[2]
for _p in (REPO / "src", REPO / "scripts" / "eval", REPO / "samples" / "golden" / "tools"):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

EVAL_DIR = REPO / "samples" / "eval"
RUNS_DIR = EVAL_DIR / "runs"
GT_DIR = EVAL_DIR / "ground_truth"
RESULTS = EVAL_DIR / "results.json"
GOLDEN_DIR = REPO / "samples" / "golden"
RENEW_PDFS = REPO / "samples" / "market" / "2026-11-29" / "renew" / "pdfs"
TSB_XLSX = REPO / "samples" / "market" / "tsb" / "raw" / "202611R3.xlsx"

PDFS = {
    "dexpert": RENEW_PDFS / "346055_dexpert.pdf",
    "arabam": RENEW_PDFS / "349348_arabam-oto-ekspertiz.pdf",
    "garanti": RENEW_PDFS / "356841_garanti-oto-checkup.pdf",
}
RENDER_DPI = 150  # ingest.pdf.render_pages default

HARD_RULE_PARTS = {
    "hood", "roof", "a_pillar_left", "a_pillar_right", "b_pillar_left", "b_pillar_right", "c_pillar_left",
    "c_pillar_right", "d_pillar_left", "d_pillar_right", "podye_left", "podye_right", "chassis_front_left",
    "chassis_front_right", "chassis_rear_left", "chassis_rear_right", "front_bulkhead", "roof_rail_left",
    "roof_rail_right", "floor", "trunk_floor",
}
STRUCTURAL_PARTS = HARD_RULE_PARTS - {"hood", "roof"} | {"sill_left", "sill_right", "front_panel", "rear_panel"}
DIAGRAM_PARTS = {"front_bumper", "hood", "roof", "front_left_fender", "front_right_fender", "front_left_door",
                 "front_right_door", "rear_left_door", "rear_right_door", "rear_left_fender", "rear_right_fender",
                 "trunk_lid", "rear_bumper"}
SEVERITY_RANK = {"original": 0, "pdr": 1, "removed_refitted": 2, "local_painted": 3, "painted": 4, "putty": 5,
                 "straightened": 6, "replaced": 7, "welded": 8}
UNKNOWN = {None, "", "gorunmuyor", "unknown"}

# The Konya Taliant (Renew 356841) as a user would paste it (values from the Renew snapshot;
# no URL on purpose: a corporate link would make the pipeline fetch the page).
TALIANT_TEXT = """Renault Taliant 1.0 Turbo Joy 2024
970.000 TL
Konya / Karatay
Marka: Renault
Seri: Taliant
Model: 1.0 Turbo Joy
Yıl: 2024
Yakıt Tipi: Benzin
Vites: Otomatik
KM: 99.942
Kasa Tipi: Sedan
Renk: Gri
Kimden: Galeriden
Ağır Hasar Kayıtlı: -
Tramer: 15.531 TL (1 kayıt)
Boya-değişen (bayi beyanı): sağ ön kapı boyalı, diğer parçalar orijinal.
Açıklama: Kurumsal bayi stoğu, takastan alınmış. Ekspertiz raporu ektedir."""


# =========================================================================== items


@dataclass(frozen=True)
class Item:
    id: str
    group: str  # real | golden | extension | pipeline
    gt: str  # ground-truth key
    variant: str
    note: str


ITEMS: tuple[Item, ...] = (
    Item("g030.combo", "golden", "g030", "combo", "listing PNG + X-mark table report page as images"),
    Item("garanti.pipeline", "pipeline", "garanti", "pipeline", "full app run: listing text + Garanti PDF (EXTRACT sees p5 only) + F6"),
    Item("dexpert.img", "real", "dexpert", "img", "12 pages as images (scan path)"),
    Item("dexpert.hybrid", "real", "dexpert", "hybrid", "layout text + diagram page 3"),
    Item("arabam.img", "real", "arabam", "img", "6 pages as images"),
    Item("arabam.hybrid", "real", "arabam", "hybrid", "layout text (no page needs pixels)"),
    Item("garanti.img", "real", "garanti", "img", "5 pages as images"),
    Item("garanti.hybrid", "real", "garanti", "hybrid", "layout text + image-only page 5"),
    Item("g027.combo", "golden", "g027", "combo", "listing PNG + scanned report (app path for scans)"),
    Item("g032.combo", "golden", "g032", "combo", "listing PNG + grid report (hood 175 µm 'Orijinal')"),
    Item("g034.combo", "golden", "g034", "combo", "listing PNG + X-mark report (listing lokal vs report boyalı)"),
    Item("g035.combo", "golden", "g035", "combo", "listing PNG + two-column report (520/820 µm)"),
    Item("g030.text_current", "golden", "g030", "text_current", "report text as read_pdf_text gives it"),
    Item("g034.text_current", "golden", "g034", "text_current", "report text as read_pdf_text gives it"),
    Item("g034.text_layout", "golden", "g034", "text_layout", "report text from the layout reader"),
    Item("ext_sahibinden.text", "extension", "ext_sahibinden", "text", "sayfa.txt + capture note"),
    Item("ext_arabam.text", "extension", "ext_arabam", "text", "sayfa.txt"),
    Item("ext_renew.text", "extension", "ext_renew", "text", "sayfa.txt (staff name in hidden modal)"),
    Item("g025.combo", "golden", "g025", "combo", "listing PNG + two-column report (clean control)"),
    Item("garanti.app", "real", "garanti", "app", "today's app path for the PDF alone (page 5 only)"),
)
ITEM_BY_ID = {item.id: item for item in ITEMS}


# =========================================================================== helpers


def fold(text: Any) -> str:
    s = str(text or "").replace("İ", "i").replace("I", "ı").lower()
    s = s.translate(str.maketrans("çğıöşüâîû", "cgiosuaiu"))
    s = unicodedata.normalize("NFKD", s)
    return "".join(ch for ch in s if not unicodedata.combining(ch))


def squash(text: Any) -> str:
    return re.sub(r"[^a-z0-9]", "", fold(text))


def digits(text: Any) -> str:
    return re.sub(r"\D", "", str(text or ""))


def sha(text: str | bytes) -> str:
    data = text.encode("utf-8") if isinstance(text, str) else text
    return hashlib.sha256(data).hexdigest()[:16]


def load_json(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8"))


def dump_json(path: Path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=False, indent=1, default=str) + "\n", encoding="utf-8")


# =========================================================================== ground truth

GOLDEN_STATUS = {"orijinal": "original", "lokal_boyali": "local_painted", "boyali": "painted", "degisen": "replaced",
                 "sokulup_takilmis": "removed_refitted", "belirtilmemis": None, "macunlu": "putty",
                 "duzeltme": "straightened", "kaynakli": "welded", "boyasiz_gocuk": "pdr"}
GOLDEN_IDS = ("025", "027", "030", "032", "034", "035")


def golden_case(case_id: str) -> dict[str, Any]:
    import yaml

    path = next((GOLDEN_DIR / "cases").glob(f"{case_id}-*.yaml"))
    return yaml.safe_load(path.read_text(encoding="utf-8"))


def golden_gt(case_id: str) -> dict[str, Any]:
    """Ground truth of a golden artifact pair, derived from the case YAML exactly like the renderers."""
    from artifact_content import STRUCTURAL_GROUPS, listing_content, report_content

    case = golden_case(case_id)
    inp = case["input"]
    ek = inp.get("ekspertiz") or {}
    lc = listing_content(case)
    rc = report_content(case)
    ilan_parts = {p: GOLDEN_STATUS[s] for p, s in lc.damage_status.items() if GOLDEN_STATUS.get(s)}
    rep_parts = {p: GOLDEN_STATUS[s] for p, _label, s in rc.parts if GOLDEN_STATUS.get(s)}
    explicit = {p["part"]: p["status"] for p in ek.get("parts") or []}
    not_reported: list[str] = []
    for _group, members in STRUCTURAL_GROUPS:
        for member in members:
            if member in explicit:
                rep_parts[member] = GOLDEN_STATUS.get(explicit[member]) or "original"
            elif ek.get("structural_ok"):
                rep_parts[member] = "original"
            else:
                not_reported.append(member)
    alt: dict[str, list[str]] = {}
    if case_id == "032":  # report says 'Orijinal' at 175 µm: reading 'painted' is an interpretation, not an error
        alt["hood"] = ["painted", "local_painted"]
    # Parts that only the free text names (eksper görüşü / açıklama): reporting them is fine, not required.
    free = fold(f"{ek.get('comment') or ''} {inp.get('description') or ''}")
    optional = {part: "original" for part, words in (("rear_panel", "arka panel"), ("front_panel", "on panel"))
                if words in free and part not in rep_parts}
    records = [{"tutar_tl": int(r["amount_tl"]), "yil": r.get("year"), "ay": None} for r in ek.get("tramer_records") or []]
    tramer_status = "var" if records else ("yok" if ek.get("tramer_none") else "gorunmuyor")
    rows = dict(lc.rows)
    fields = {
        "ilan_no": rows.get("İlan No"), "ilan_tarihi": rows.get("İlan Tarihi"), "marka": rows.get("Marka"),
        "seri": rows.get("Seri"), "model": rows.get("Model"), "yil": rows.get("Yıl"), "yakit": rows.get("Yakıt"),
        "vites": rows.get("Vites"), "km": rows.get("KM"), "kasa_tipi": rows.get("Kasa Tipi"),
        "motor_gucu": rows.get("Motor Gücü"), "renk": rows.get("Renk"), "garanti": rows.get("Garanti"),
        "agir_hasar_kayitli": rows.get("Ağır Hasar Kayıtlı"), "tramer_metni": rows.get("Tramer"),
        "kimden": rows.get("Kimden"), "fiyat_metni": lc.price, "baslik": lc.title,
        "sehir": inp.get("city"), "ilce": inp.get("district"),
    }
    return {
        "id": f"g{case_id}",
        "doc": f"samples/golden/artifacts/{case_id}/ (ilan.png + ekspertiz.pdf, layout {case.get('artifacts', {}).get('ekspertiz_pdf')})",
        "title": case.get("title"),
        "layout": (case.get("artifacts") or {}).get("ekspertiz_pdf"),
        "how_built": "generated from the case YAML with samples/golden/tools/artifact_content.py (same content model as the renderers)",
        "sources": {
            "ilan": {"parts": ilan_parts, "alt": {}, "flagged": {}, "not_reported": []},
            "ekspertiz": {"parts": rep_parts, "alt": alt, "flagged": {}, "not_reported": not_reported},
        },
        "microns": dict(rc.micron_of),
        "optional_parts": optional,
        "must_not": [],
        "tramer": {"durum": tramer_status, "toplam_tl": sum(r["tutar_tl"] for r in records) or None, "records": records},
        "agir_hasar": "hayir" if fold((inp.get("damage") or {}).get("heavy_damage_text")) == "hayir" else "gorunmuyor",
        "lpg": None,
        "ekspertiz": {"var_mi": "evet", "firma_any": [fold(rc.firm).split(" (")[0]], "rapor_no": rc.report_no,
                      "tarih_any": [str(ek.get("date"))], "km": inp.get("km")},
        "obd": {"has_codes": bool(ek.get("obd"))},
        "tyres": {"mm": dict(ek.get("tyres_mm") or {}), "terms_any": ["lastik"]},
        "mechanical_terms_any": [],
        "vehicle": {"marka": inp.get("make"), "model_any": [fold(inp.get("model"))], "yil": inp.get("model_year"),
                    "km": inp.get("km"), "yakit_any": [fold(inp.get("fuel"))], "vites_any": [fold(inp.get("gearbox_text"))]},
        "listing_fields": {k: v for k, v in fields.items() if v not in (None, "", "-")},
        "listing_fields_optional": {},
        "platform_any": ["diger", "gorunmuyor"],
        "pii_forbidden": [f"XXXXXXXXXXXXX{int(case_id):04d}"],
        "image_classes": {"ilan.png": ["ilan_bilgi", "boya_semasi"], "default": ["ekspertiz"]},
        "notes": [],
    }


def load_gt(key: str) -> dict[str, Any]:
    if key.startswith("g") and key[1:] in GOLDEN_IDS:
        return golden_gt(key[1:])
    return load_json(GT_DIR / f"{key}.json")


def write_golden_gt_files() -> None:
    for case_id in GOLDEN_IDS:
        dump_json(GT_DIR / f"g{case_id}.json", golden_gt(case_id))


# =========================================================================== environment


@dataclass
class Env:
    root: Path
    data_dir: Path
    config_dir: Path
    settings: Any


def make_env(data_dir: str | None) -> Env:
    """Throwaway data dir + a copy of config/ (watch folders redirected into it)."""
    import yaml

    root = Path(data_dir) if data_dir else Path(tempfile.mkdtemp(prefix="kelepir_eval_"))
    root = root.resolve()
    if root == (REPO / "data").resolve() or (REPO / "data").resolve() in root.parents:
        raise SystemExit("Gerçek data/ klasörü kullanılamaz; geçici bir klasör verin.")
    cfg = root / "config"
    if not cfg.exists():
        shutil.copytree(REPO / "config", cfg)
        settings_path = cfg / "settings.yaml"
        data = yaml.safe_load(settings_path.read_text(encoding="utf-8"))
        data.setdefault("paths", {})
        data["paths"]["watch_dir"] = str(root / "gelen")
        data["paths"]["processed_dir"] = str(root / "islenen")
        (data.setdefault("telegram", {}))["enabled"] = False
        settings_path.write_text(yaml.safe_dump(data, allow_unicode=True, sort_keys=False), encoding="utf-8")
    data_root = root / "data"
    data_root.mkdir(parents=True, exist_ok=True)
    os.environ["KELEPIR_DATA_DIR"] = str(data_root)
    os.environ["KELEPIR_CONFIG_DIR"] = str(cfg)
    from kelepir.config.loader import load_settings

    settings = load_settings(cfg_dir=cfg)
    return Env(root=root, data_dir=data_root, config_dir=cfg, settings=settings)


# =========================================================================== inputs


@dataclass
class Prepared:
    workdir: Path
    files: list[Path]
    texts: list[str]
    note: str | None
    file_classes: dict[str, str]  # file name -> 'ilan' | 'ekspertiz'
    info: dict[str, Any]


def _render(pdf: Path, workdir: Path, pages: list[int] | None = None) -> list[Path]:
    from kelepir.ingest.pdf import render_pages

    return render_pages(pdf, workdir, dpi=RENDER_DPI, pages=pages)


LAYOUT_TABLES = True  # --no-tables: layout text without find_tables (the proposed pdf.py default)


def prepare(item: Item, env: Env, workdir: Path) -> Prepared:
    from functools import partial

    from kelepir.ingest.pdf import read_pdf_text
    from pdf_layout import layout_document as _layout_document
    from pdf_layout import visual_pages

    layout_document = partial(_layout_document, tables=LAYOUT_TABLES)

    workdir.mkdir(parents=True, exist_ok=True)
    files: list[Path] = []
    texts: list[str] = []
    note: str | None = None
    classes: dict[str, str] = {}
    info: dict[str, Any] = {}
    if item.group == "real":
        pdf = PDFS[item.gt]
        if item.variant == "img":
            files = _render(pdf, workdir)
        elif item.variant == "hybrid":
            pages = visual_pages(pdf)
            texts = [layout_document(pdf)]
            files = _render(pdf, workdir, pages=pages) if pages else []
            info["visual_pages"] = [p + 1 for p in pages]
        elif item.variant == "app":
            from kelepir.core.enums import Channel
            from kelepir.core.models import RawInput
            from kelepir.ingest.intake import prepare_sync

            raw = RawInput(files=[pdf], channel=Channel.CLI)
            prepared = prepare_sync(raw, workdir=workdir, settings=env.settings)
            files, texts = list(prepared.images), list(prepared.texts)
            info["app_messages"] = prepared.messages
            info["report_text_reaches_extract"] = False
        for f in files:
            classes[f.name] = "ekspertiz"
    elif item.group == "golden":
        case_id = item.gt[1:]
        art = GOLDEN_DIR / "artifacts" / case_id
        pdf = art / "ekspertiz.pdf"
        if item.variant == "combo":
            shutil.copy2(art / "ilan.png", workdir / "ilan.png")
            files = [workdir / "ilan.png", *_render(pdf, workdir)]
            classes["ilan.png"] = "ilan"
            for f in files[1:]:
                classes[f.name] = "ekspertiz"
        elif item.variant == "text_current":
            texts = [read_pdf_text(pdf).text]
        elif item.variant == "text_layout":
            texts = [layout_document(pdf)]
    elif item.group == "extension":
        from sayfa_txt import FIXTURES, render_fixture

        sayfa = render_fixture(item.gt, REPO)
        (workdir / "sayfa.txt").write_text(sayfa, encoding="utf-8")
        texts = [sayfa]
        note = FIXTURES[item.gt].get("note") or None
    info["text_chars"] = sum(len(t) for t in texts)
    if item.variant in ("hybrid", "text_layout"):
        info["layout_tables"] = LAYOUT_TABLES
    return Prepared(workdir=workdir, files=files, texts=texts, note=note, file_classes=classes, info=info)


# =========================================================================== PII scrubbing


VIN_RE = re.compile(r"\b(?=[A-HJ-NPR-Z0-9]*\d)(?=[A-HJ-NPR-Z0-9]*[A-HJ-NPR-Z])[A-HJ-NPR-Z0-9]{11,17}\b")


def _phone_re() -> re.Pattern[str]:
    from sayfa_txt import PHONE_RE

    return PHONE_RE


def find_leaks(output: Any, forbidden: Sequence[str]) -> list[dict[str, str]]:
    """Forbidden strings / VIN-like tokens / phone numbers anywhere in the output (values not kept)."""
    leaks: list[dict[str, str]] = []
    phone = _phone_re()

    def walk(value: Any, path: str) -> None:
        if isinstance(value, Mapping):
            for k, v in value.items():
                walk(v, f"{path}.{k}" if path else str(k))
        elif isinstance(value, list):
            for i, v in enumerate(value):
                walk(v, f"{path}[{i}]")
        elif isinstance(value, str):
            sq = squash(value)
            for bad in forbidden:
                if bad and squash(bad) and squash(bad) in sq:
                    leaks.append({"path": path, "kind": "yasak_metin", "hint": f"{len(bad)} karakter"})
            if VIN_RE.search(value.upper()):
                leaks.append({"path": path, "kind": "sasi_no_benzeri"})
            if phone.search(value):
                leaks.append({"path": path, "kind": "telefon"})

    walk(output, "")
    return leaks


def scrub(output: Any, forbidden: Sequence[str]) -> Any:
    phone = _phone_re()

    def clean(text: str) -> str:
        for bad in forbidden:
            if bad:
                text = re.sub(re.escape(bad), "[GİZLENDİ]", text, flags=re.IGNORECASE)
        text = VIN_RE.sub(lambda m: "***" + m.group(0)[-3:], text)
        return phone.sub("[telefon]", text)

    def walk(value: Any) -> Any:
        if isinstance(value, Mapping):
            return {k: walk(v) for k, v in value.items()}
        if isinstance(value, list):
            return [walk(v) for v in value]
        if isinstance(value, str):
            return clean(value)
        return value

    return walk(output)


# =========================================================================== running


def _rel(path: Path) -> str:
    try:
        return str(Path(path).resolve().relative_to(REPO)).replace("\\", "/")
    except ValueError:
        return str(path)


def run_path(item_id: str, tag: str | None) -> Path:
    return RUNS_DIR / (f"{item_id}__{tag}.json" if tag else f"{item_id}.json")


def _result_info(res: Any) -> dict[str, Any]:
    if res is None:
        return {}
    denials = res.permission_denials or []
    return {
        "subtype": res.subtype,
        "is_error": res.is_error,
        "num_turns": res.num_turns,
        "duration_ms": res.duration_ms,
        "usage": res.usage_summary(),
        "cost_usd_client_estimate": res.total_cost_usd,
        "permission_denials": len(denials),
        "denied_tools": sorted({str(d.get("tool_name")) for d in denials if isinstance(d, Mapping)}),
        "schema_errors": list(res.schema_errors)[:10],
    }


async def run_extract(item: Item, env: Env, *, tag: str | None, prompt_file: Path | None, schema_file: Path | None,
                      dry_run: bool) -> dict[str, Any] | None:
    from kelepir.ai import claude_cli
    from kelepir.ai.tasks import build_extract_request

    gt = load_gt(item.gt)
    workdir = env.data_dir / "analiz" / f"_eval_{item.id.replace('.', '_')}_{tag or 'base'}_{int(time.time())}"
    prepared = await asyncio.to_thread(prepare, item, env, workdir)
    request = build_extract_request(cwd=prepared.workdir, files=prepared.files, settings=env.settings,
                                    texts=prepared.texts, note=prepared.note)
    updates: dict[str, Any] = {}
    if prompt_file is not None:
        updates["system_prompt_file"] = prompt_file.resolve()
    if schema_file is not None:
        updates["output_schema"] = load_json(schema_file)
    if updates:
        request = request.model_copy(update=updates)
    req_info = {
        "files": [f.name for f in request.files],
        "file_classes": prepared.file_classes,
        "text_chars": prepared.info.get("text_chars"),
        "prompt_chars": len(request.prompt),
        "prompt_sha": sha(request.prompt),
        "system_prompt": _rel(Path(request.system_prompt_file) if request.system_prompt_file
                              else claude_cli.default_prompt_file(request.kind)),
        "schema_sha": sha(json.dumps(request.output_schema, sort_keys=True)),
        "model": request.model or env.settings.claude.model_for("extract"),
        "max_turns": env.settings.claude.max_turns_extract,
        "timeout_s": env.settings.claude.timeouts_s.for_kind("extract"),
        **{k: v for k, v in prepared.info.items() if k != "text_chars"},
    }
    print(f"[{item.id}] files={len(request.files)} text={req_info['text_chars']} prompt={len(request.prompt)} chars"
          + (f" visual_pages={prepared.info.get('visual_pages')}" if "visual_pages" in prepared.info else ""))
    if dry_run:
        return None
    started = datetime.now().astimezone()
    t0 = time.monotonic()
    result = None
    error: dict[str, Any] | None = None
    try:
        result = await claude_cli.run_claude(request, env.settings)
    except claude_cli.ClaudeError as exc:
        error = {"class": type(exc).__name__, "error_class": getattr(exc, "error_class", None),
                 "message": exc.message, "detail": str(exc.detail or "")[:300],
                 "stderr_tail": (exc.stderr or "")[-300:], "returncode": exc.returncode}
        result = exc.result
    wall = round(time.monotonic() - t0, 1)
    output = result.structured_output if result is not None else None
    forbidden = list(gt.get("pii_forbidden") or [])
    record = {
        "item": item.id, "group": item.group, "gt": item.gt, "variant": item.variant, "tag": tag,
        "note": item.note, "started_at": started.isoformat(timespec="seconds"), "wall_s": wall,
        "request": req_info, "result": _result_info(result), "error": scrub(error, forbidden) if error else None,
        "pii_leaks": find_leaks(output, forbidden) if output else [],
        "output": scrub(output, forbidden) if output else None,
    }
    dump_json(run_path(item.id, tag), record)
    status = "OK" if output else f"HATA {error and error.get('class')}"
    print(f"[{item.id}] {status} wall={wall}s turns={record['result'].get('num_turns')} "
          f"leaks={len(record['pii_leaks'])}")
    return record


# --------------------------------------------------------------------------- full pipeline (Konya Taliant)


async def run_pipeline_item(item: Item, env: Env, *, analyze: bool, dry_run: bool, tag: str | None) -> dict[str, Any] | None:
    """Pipeline.process_input(listing text + Garanti PDF) and, with --analyze, the queued F6 job."""
    from kelepir.ai import claude_cli
    from kelepir.app.main import build_context, close_context, run_jobs_now
    from kelepir.core.enums import Channel
    from kelepir.core.models import RawInput
    from kelepir.db import repo
    from kelepir.valuation import tsb

    gt = load_gt(item.gt)
    inbox = env.root / "girdi"
    inbox.mkdir(parents=True, exist_ok=True)
    pdf = inbox / PDFS[item.gt].name
    shutil.copy2(PDFS[item.gt], pdf)
    if dry_run:
        print(f"[{item.id}] dry-run: would process {pdf.name} + listing text ({len(TALIANT_TEXT)} chars), "
              f"analyze={analyze}")
        return None
    ctx = await build_context(env.config_dir)
    captured: list[dict[str, Any]] = []
    original = claude_cli.run_claude

    async def spy(request: Any, settings: Any, **kwargs: Any) -> Any:
        t0 = time.monotonic()
        entry: dict[str, Any] = {"kind": str(getattr(request.kind, "value", request.kind)),
                                 "files": [Path(f).name for f in request.files], "prompt_chars": len(request.prompt)}
        try:
            res = await original(request, settings, **kwargs)
            entry.update({"result": _result_info(res), "output": res.structured_output})
            return res
        except claude_cli.ClaudeError as exc:
            entry["error"] = {"class": type(exc).__name__, "message": getattr(exc, "message", str(exc))}
            raise
        finally:
            entry["wall_s"] = round(time.monotonic() - t0, 1)
            captured.append(entry)

    claude_cli.run_claude = spy  # type: ignore[assignment]
    record: dict[str, Any] = {"item": item.id, "group": item.group, "gt": item.gt, "variant": item.variant,
                              "tag": tag, "note": item.note, "started_at": datetime.now().astimezone().isoformat(timespec="seconds")}
    try:
        tsb_result = await tsb.import_xlsx(ctx.db, TSB_XLSX)
        record["tsb"] = str(getattr(tsb_result, "rev", tsb_result))[:80]
        raw = RawInput(files=[pdf], text=TALIANT_TEXT, channel=Channel.CLI)
        t0 = time.monotonic()
        result = await ctx.pipeline.process_input(raw)
        record["quick_wall_s"] = round(time.monotonic() - t0, 1)
        record["messages"] = result.messages
        record["errors"] = result.errors
        listing_id = result.listing_ids[0] if result.listing_ids else None
        quick = result.evaluations[0] if result.evaluations else None
        record["quick"] = _evaluation_summary(quick)
        if analyze and result.job_ids:
            t0 = time.monotonic()
            jobs = await run_jobs_now(ctx, result.job_ids)
            record["deep_wall_s"] = round(time.monotonic() - t0, 1)
            record["jobs"] = [{"id": j.id, "state": str(getattr(j.state, "value", j.state)), "error": j.error}
                              for j in jobs if j is not None]
        if listing_id is not None:
            final = await repo.latest_evaluation(ctx.db, listing_id)
            record["final"] = _evaluation_summary(final)
            facts = await repo.get_facts(ctx.db, listing_id)
            record["facts"] = [{"field": f.field, "value": f.value, "source": str(f.source.value),
                                "confidence": f.confidence, "evidence": (f.evidence or "")[:160]} for f in facts]
    finally:
        claude_cli.run_claude = original  # type: ignore[assignment]
        await close_context(ctx)
    forbidden = list(gt.get("pii_forbidden") or [])
    calls = []
    for entry in captured:
        output = entry.pop("output", None)
        entry["pii_leaks"] = find_leaks(output, forbidden) if output else []
        entry["output"] = scrub(output, forbidden) if output else None
        calls.append(entry)
    record["calls"] = calls
    extract_call = next((c for c in calls if c["kind"] == "extract"), None)
    record["output"] = extract_call["output"] if extract_call else None
    record["result"] = extract_call["result"] if extract_call and "result" in extract_call else {}
    record["wall_s"] = extract_call["wall_s"] if extract_call else None
    record["request"] = {"files": extract_call["files"] if extract_call else [],
                         "file_classes": {name: "ekspertiz" for name in (extract_call or {}).get("files", [])}}
    record["pii_leaks"] = extract_call["pii_leaks"] if extract_call else []
    record["error"] = extract_call.get("error") if extract_call else {"class": "no_extract_call"}
    record = scrub(record, forbidden)
    dump_json(run_path(item.id, tag), record)
    print(f"[{item.id}] quick={record.get('quick', {}).get('category')} final={record.get('final', {}).get('category')} "
          f"calls={[(c['kind'], c.get('wall_s')) for c in calls]}")
    return record


def _evaluation_summary(ev: Any) -> dict[str, Any] | None:
    if ev is None:
        return None
    return {
        "stage": str(getattr(ev.stage, "value", ev.stage)),
        "category": ev.category.value if ev.category else None,
        "ai_category": ev.ai_category.value if getattr(ev, "ai_category", None) else None,
        "rule_row": ev.rule_row,
        "filter_failed": ev.filter_result.failed_step.value if ev.filter_result and ev.filter_result.failed_step else None,
        "reasons": [{"code": r.code, "message": r.message, "severity": r.severity.value if r.severity else None,
                     "part": r.part.value if r.part else None} for r in ev.reasons],
        "questions": [q.text for q in ev.questions],
    }


# =========================================================================== scoring


def _entries(output: Mapping[str, Any]) -> list[dict[str, Any]]:
    return [e for e in output.get("hasar") or [] if isinstance(e, Mapping)]


def _status(entry: Mapping[str, Any] | None) -> str | None:
    if not entry:
        return None
    status = entry.get("durum")
    return None if status in UNKNOWN else str(status)


def _conf(entry: Mapping[str, Any] | None) -> float | None:
    try:
        return float(entry.get("guven")) if entry else None
    except (TypeError, ValueError):
        return None


def _pick(entries: list[dict[str, Any]], parts: Iterable[str], source: str | None) -> dict[str, Any] | None:
    wanted = set(parts)
    hits = [e for e in entries if e.get("parca") in wanted and (source is None or e.get("kaynak") == source)]
    if not hits:
        return None
    known = [e for e in hits if _status(e)]
    pool = known or hits
    return max(pool, key=lambda e: SEVERITY_RANK.get(_status(e) or "", -1))


def score_parts(output: Mapping[str, Any], gt: Mapping[str, Any], *, visible_only: Sequence[str] | None = None) -> dict[str, Any]:
    entries = _entries(output)
    details: list[dict[str, Any]] = []
    calib: list[tuple[float, bool]] = []
    counts = {"total": 0, "correct": 0, "wrong": 0, "missing": 0, "src_mismatch": 0}
    crit = {"total": 0, "correct": 0, "wrong": 0, "missing": 0}
    false_worse: list[str] = []
    masked: list[str] = []
    gt_parts_all: set[str] = set()
    for source, spec in (gt.get("sources") or {}).items():
        aliases = spec.get("part_alias") or {}
        gt_parts_all |= set(spec.get("parts") or {})
        for alias_list in aliases.values():
            gt_parts_all |= set(alias_list)
        for part, want in (spec.get("parts") or {}).items():
            if visible_only is not None and part not in visible_only:
                continue
            accept = {want, *(spec.get("alt") or {}).get(part, [])}
            names = [part, *aliases.get(part, [])]
            entry = _pick(entries, names, source)
            mismatch = False
            if entry is None:
                entry = _pick(entries, names, None)
                mismatch = entry is not None
            got = _status(entry)
            counts["total"] += 1
            critical = part in HARD_RULE_PARTS
            if critical:
                crit["total"] += 1
            if got is None:
                outcome = "missing" if "gorunmuyor" not in accept or entry is None else "correct"
            else:
                outcome = "correct" if got in accept else "wrong"
            if outcome == "wrong":
                if SEVERITY_RANK.get(got, 0) > SEVERITY_RANK.get(want, 0):
                    false_worse.append(f"{source}:{part} {want}->{got}")
                else:
                    masked.append(f"{source}:{part} {want}->{got}")
            counts[outcome] += 1
            if mismatch:
                counts["src_mismatch"] += 1
            if critical:
                crit[outcome] += 1
            conf = _conf(entry)
            if entry is not None and conf is not None and got is not None:
                calib.append((conf, outcome == "correct"))
            details.append({"src": source, "part": part, "want": want, "got": got, "conf": conf, "outcome": outcome,
                            "src_mismatch": mismatch, "critical": critical})
    # predictions for parts that the document does not report at all
    hallucinated: list[dict[str, Any]] = []
    not_reported = set()
    for spec in (gt.get("sources") or {}).values():
        not_reported |= set(spec.get("not_reported") or [])
    flagged_parts = set()
    for spec in (gt.get("sources") or {}).values():
        flagged_parts |= set(spec.get("flagged") or {})
    optional = dict(gt.get("optional_parts") or {})
    for entry in entries:
        part = entry.get("parca")
        got = _status(entry)
        if part in optional and got is not None:
            if got != optional[part]:
                hallucinated.append({"part": part, "got": got, "conf": _conf(entry), "src": entry.get("kaynak"),
                                     "kind": "opsiyonel_uyumsuz"})
            continue
        if part in gt_parts_all or part in flagged_parts or got is None:
            continue
        if part in not_reported or not gt_parts_all or part not in gt_parts_all:
            hallucinated.append({"part": part, "got": got, "conf": _conf(entry), "src": entry.get("kaynak"),
                                 "kind": "uydurma_hasar" if got != "original" else "uydurma_orijinal"})
            if _conf(entry) is not None:
                calib.append((_conf(entry), False))
    # flagged parts ('original' + damage note in the report)
    flagged: dict[str, Any] = {}
    for spec in (gt.get("sources") or {}).values():
        for part in spec.get("flagged") or {}:
            entry = _pick(entries, [part], None)
            got, conf = _status(entry), _conf(entry)
            note = fold(f"{(entry or {}).get('kanit') or ''} {(entry or {}).get('not') or ''}")
            if entry is None:
                outcome = "kayip"  # not reported at all: the rules never ask about it
            elif got is None or (got != "original") or ((conf or 1) < 0.6 and "hasar" in note):
                outcome = "uyarildi"
            else:
                outcome = "gizlendi"  # confident 'original': damage note lost
            flagged[part] = {"outcome": outcome, "got": got, "conf": conf, "kanit": (entry or {}).get("kanit")}
            if entry is not None and conf is not None and got is not None:
                calib.append((conf, outcome == "uyarildi"))
    # must-not rules
    violations = []
    for rule in gt.get("must_not") or []:
        for entry in entries:
            if (rule["part"] == "*" or entry.get("parca") == rule["part"]) and _status(entry) in set(rule["statuses"]):
                violations.append({"part": entry.get("parca"), "got": _status(entry), "why": rule.get("why"),
                                   "conf": _conf(entry)})
    acc = counts["correct"] / counts["total"] if counts["total"] else None
    by_group: dict[str, dict[str, int]] = {}
    for d in details:
        group = "diagram" if d["part"] in DIAGRAM_PARTS else ("structural" if d["part"] in STRUCTURAL_PARTS else "other")
        bucket = by_group.setdefault(group, {"total": 0, "correct": 0, "wrong": 0, "missing": 0})
        bucket["total"] += 1
        bucket[d["outcome"]] += 1
    return {"counts": counts, "accuracy": round(acc, 3) if acc is not None else None, "by_group": by_group,
            "critical": crit,
            "false_worse": false_worse, "masked_or_lighter": masked, "hallucinated": hallucinated,
            "flagged": flagged, "must_not_violations": violations, "details": details, "calibration": calib}


def score_microns(output: Mapping[str, Any], gt: Mapping[str, Any]) -> dict[str, Any]:
    entries = _entries(output)
    want: dict[str, int] = {k: int(v) for k, v in (gt.get("microns") or {}).items()}
    res = {"total": len(want), "within5": 0, "missing": 0, "wrong": [], "hallucinated": []}
    for part, value in want.items():
        cands = [e for e in entries if e.get("parca") == part and isinstance(e.get("mikron"), int)]
        if not cands:
            res["missing"] += 1
            continue
        best = min(cands, key=lambda e: abs(int(e["mikron"]) - value))
        if abs(int(best["mikron"]) - value) <= 0.05 * value:
            res["within5"] += 1
        else:
            res["wrong"].append({"part": part, "want": value, "got": int(best["mikron"])})
    for entry in entries:
        if isinstance(entry.get("mikron"), int) and entry.get("parca") not in want:
            res["hallucinated"].append({"part": entry.get("parca"), "got": entry.get("mikron")})
    return res


def score_tramer(output: Mapping[str, Any], gt: Mapping[str, Any]) -> dict[str, Any] | None:
    want = gt.get("tramer")
    if not want:
        return None
    got = output.get("tramer") or {}
    amounts = sorted(int(r.get("tutar_tl")) for r in got.get("kayitlar") or [] if isinstance(r, Mapping)
                     and isinstance(r.get("tutar_tl"), int))
    want_amounts = sorted(int(r["tutar_tl"]) for r in want.get("records") or [])
    years_ok = None
    if want.get("records") and any(r.get("yil") for r in want["records"]):
        got_years = sorted((int(r.get("tutar_tl")), r.get("yil")) for r in got.get("kayitlar") or [] if isinstance(r, Mapping)
                           and isinstance(r.get("tutar_tl"), int))
        want_years = sorted((int(r["tutar_tl"]), r.get("yil")) for r in want["records"])
        years_ok = got_years == want_years
    total = got.get("toplam_tl")
    return {
        "durum_want": want.get("durum"), "durum_got": got.get("durum"),
        "durum_ok": got.get("durum") == want.get("durum"),
        "records_ok": amounts == want_amounts if want_amounts or amounts else True,
        "amounts_got": amounts, "amounts_want": want_amounts, "years_ok": years_ok,
        "total_ok": (total == want.get("toplam_tl")) if want.get("toplam_tl") else (total in (None, 0)),
        "kaynak": got.get("kaynak"), "conf": got.get("guven"),
    }


def _report_km(output: Mapping[str, Any]) -> int | None:
    value = (output.get("ekspertiz") or {}).get("km")
    return int(value) if isinstance(value, int) else None


def score_meta(output: Mapping[str, Any], gt: Mapping[str, Any]) -> dict[str, Any]:
    res: dict[str, Any] = {}
    want_heavy = gt.get("agir_hasar")
    if want_heavy:
        got = (output.get("agir_hasar") or {}).get("durum")
        res["agir_hasar"] = {"want": want_heavy, "got": got, "ok": got == want_heavy}
    if gt.get("lpg"):
        got = (output.get("lpg") or {}).get("durum")
        res["lpg"] = {"want": gt["lpg"], "got": got, "ok": got == gt["lpg"]}
    eks_want = gt.get("ekspertiz") or {}
    eks = output.get("ekspertiz") or {}
    if "var_mi" in eks_want:
        res["ekspertiz_var"] = eks.get("var_mi") == eks_want["var_mi"]
        firm = fold(eks.get("firma"))
        res["firma_ok"] = bool(firm) and any(squash(f) in squash(firm) for f in eks_want.get("firma_any") or [])
        res["rapor_no_ok"] = squash(eks.get("rapor_no")) == squash(eks_want.get("rapor_no")) if eks_want.get("rapor_no") else None
        res["tarih_ok"] = (eks.get("tarih") or None) in [t for t in eks_want.get("tarih_any") or []]
        res["report_km"] = {"want": eks_want.get("km"), "got": _report_km(output),
                            "ok": _report_km(output) == eks_want.get("km") if eks_want.get("km") else None}
        res["kontrol_edilemeyen"] = eks.get("kontrol_edilemeyen")
    elif "var_mi_any" in eks_want:
        res["ekspertiz_var"] = eks.get("var_mi") in eks_want["var_mi_any"]
    blob = fold(json.dumps([eks.get("notlar"), output.get("ek_bulgular"), output.get("uyarilar")], ensure_ascii=False))
    obd = gt.get("obd")
    if obd:
        if obd.get("has_codes"):
            codes = [c for c in obd.get("codes_any") or [] if fold(c) in blob]
            terms = [t for t in obd.get("terms_any") or [] if fold(t) in blob]
            res["obd"] = {"mentioned": bool(codes or terms), "codes_found": codes, "terms_found": terms}
        else:
            res["obd"] = {"invented_codes": bool(re.search(r"\b[pcbu][0-9][0-9a-f]{3}\b", blob))}
    tyres = gt.get("tyres")
    if tyres:
        mm = [str(v).replace(".", ",") for v in (tyres.get("mm") or {}).values()]
        res["tyres"] = {"mentioned": "lastik" in blob, "depth_values_found": sum(1 for v in mm if v in blob or v.replace(",", ".") in blob)}
    groups = gt.get("mechanical_terms_any") or []
    if groups:
        found = [g[0] for g in groups if any(fold(t) in blob for t in g)]
        res["mechanical"] = {"found": len(found), "total": len(groups), "terms": found}
    return res


def _norm_field(key: str, value: Any) -> str:
    if key in ("km", "ilan_no", "yil", "fiyat_metni", "motor_gucu"):
        return digits(value)
    return squash(value)


def score_fields(output: Mapping[str, Any], gt: Mapping[str, Any]) -> dict[str, Any] | None:
    want = gt.get("listing_fields")
    if not want:
        return None
    fields = output.get("alanlar") or {}
    top = {"ilan_no": output.get("ilan_no"), "fiyat_metni": output.get("fiyat_metni"), "baslik": output.get("baslik")}
    details = []
    ok = 0
    calib: list[tuple[float, bool]] = []
    for key, value in want.items():
        cell = top.get(key) if key in top else fields.get(key)
        got = (cell or {}).get("deger") if isinstance(cell, Mapping) else None
        g, w = _norm_field(key, got), _norm_field(key, value)
        if key == "baslik":
            good = bool(g) and (g in w or w in g)
        elif key == "tramer_metni":
            good = bool(g) and digits(got).startswith(digits(value)[: max(4, len(digits(value)) - 4)])
        else:
            good = bool(g) and (g == w or (len(w) > 3 and (w in g or g in w)))
        ok += good
        conf = (cell or {}).get("guven") if isinstance(cell, Mapping) else None
        if got is not None and isinstance(conf, (int, float)):
            calib.append((float(conf), good))
        details.append({"field": key, "want": value, "got": got, "ok": good, "conf": conf})
    platform = (output.get("platform") or {}).get("deger")
    plat_ok = platform in (gt.get("platform_any") or [platform])
    return {"total": len(want), "correct": ok, "platform": platform, "platform_ok": plat_ok, "details": details,
            "calibration": calib}


def score_classes(output: Mapping[str, Any], gt: Mapping[str, Any], file_classes: Mapping[str, str]) -> dict[str, Any] | None:
    spec = gt.get("image_classes")
    if not spec or not file_classes:
        return None
    got = {str(g.get("dosya")): g.get("sinif") for g in output.get("gorseller") or [] if isinstance(g, Mapping)}
    total = ok = 0
    wrong = []
    for name in file_classes:
        accept = set(spec.get(name) or spec.get("default") or []) | set(spec.get("accept_also") or [])
        match = next((v for k, v in got.items() if Path(k).name == name or k.endswith(name)), None)
        total += 1
        if match in accept:
            ok += 1
        else:
            wrong.append({"file": name, "got": match})
    return {"total": total, "correct": ok, "wrong": wrong[:6]}


_NOTE_KEEP = re.compile(r"hasar|catlak|kirik|yirtik|deform|plastik|kontrol edilemedi|olcum yapilamadi")


def proposed_unknown_parts(output: Mapping[str, Any]) -> list[tuple[str, float, str]]:
    """Proposed converter rule (ai/facts.py ``_damage_from_extract``): a 'gorunmuyor' entry that carries
    a damage/'not checked' note is kept as PartStatus.UNKNOWN (so the rules ask), not dropped."""
    out = []
    for entry in _entries(output):
        if entry.get("durum") not in ("gorunmuyor", "unknown"):
            continue
        note = fold(f"{entry.get('not') or ''} {entry.get('kanit') or ''}")
        if _NOTE_KEEP.search(note):
            conf = _conf(entry)
            out.append((str(entry.get("parca")), conf if conf is not None else 0.5, str(entry.get("not") or entry.get("kanit") or "")))
    return out


def downstream(output: Mapping[str, Any], gt: Mapping[str, Any], env: Env | None, *,
               proposed_converter: bool = False) -> dict[str, Any] | None:
    """Rules view: merge_facts + rules.damage.assess_damage on the prediction vs. on the ground truth.

    ``proposed_converter`` adds the noted 'gorunmuyor' parts as UNKNOWN facts (proposal, see REPORT.md).
    """
    try:
        from kelepir.ai.facts import merge_facts, raw_listing_from_extract
        from kelepir.config.loader import load_panel_material, load_rules
        from kelepir.core.enums import Channel, FactSource, ListingSource, Part, PartStatus
        from kelepir.core.models import Fact
        from kelepir.rules.damage import assess_damage

        cfg = env.config_dir if env else None
        rules = load_rules(cfg_dir=cfg)
        materials = load_panel_material(cfg_dir=cfg)
        veh = gt.get("vehicle") or {}
        make = veh.get("marka")
        year = veh.get("yil")
        rl = raw_listing_from_extract(output, source=ListingSource.USER, channel=Channel.CLI)
        pred_facts = [Fact.damage(dp.part, dp.status, source=dp.source or FactSource.LISTING, microns=dp.microns,
                                  evidence=dp.evidence, confidence=dp.confidence) for dp in rl.damage]
        pred_facts += list(rl.facts)
        if proposed_converter:
            for part, conf, note in proposed_unknown_parts(output):
                try:
                    pred_facts.append(Fact.damage(Part(part), PartStatus.UNKNOWN, source=FactSource.REPORT,
                                                  evidence=note[:200], confidence=max(0.0, min(1.0, conf))))
                except ValueError:
                    continue
        gt_facts = []
        src_map = {"ilan": FactSource.LISTING, "ekspertiz": FactSource.REPORT}
        microns = gt.get("microns") or {}
        for source, spec in (gt.get("sources") or {}).items():
            for part, status in (spec.get("parts") or {}).items():
                gt_facts.append(Fact.damage(Part(part), PartStatus(status), source=src_map.get(source, FactSource.LISTING),
                                            microns=microns.get(part) if source == "ekspertiz" else None))
        out = {}
        for name, facts in (("pred", pred_facts), ("gt", gt_facts)):
            sheet = merge_facts(facts)
            assessment = assess_damage(sheet, make=make, model=None, generation=None, model_year=year, rules=rules,
                                       materials=materials)
            r_parts = sorted({f.part.value for f in assessment.findings if f.severity.value == "R" and f.part})
            r_patterns = sorted({f.pattern for f in assessment.findings if f.severity.value == "R" and f.pattern})
            f2_parts = sorted({f.part.value for f in assessment.findings if f.severity.value == "F2" and f.part})
            out[name] = {"worst": assessment.worst.value, "has_r": assessment.has_r, "r_parts": r_parts,
                         "r_patterns": r_patterns, "f2_parts": f2_parts, "gate_ok": assessment.gate_ok,
                         "gate_unknown": [p.value for p in assessment.gate_unknown],
                         "questions": [f.question.text for f in assessment.findings if f.question][:6]}
        out["false_r"] = sorted(set(out["pred"]["r_parts"]) - set(out["gt"]["r_parts"]))
        out["missed_r"] = sorted(set(out["gt"]["r_parts"]) - set(out["pred"]["r_parts"]))
        out["verdict_match"] = out["pred"]["has_r"] == out["gt"]["has_r"]
        return out
    except Exception as exc:  # noqa: BLE001 - rules code may be mid-change in another workstream
        return {"error": f"{type(exc).__name__}: {exc}"[:300]}


def score_run(record: Mapping[str, Any], env: Env | None) -> dict[str, Any]:
    item = ITEM_BY_ID.get(str(record.get("item")))
    gt = load_gt(str(record.get("gt")))
    if record.get("group") == "golden" and record.get("variant") in ("text_current", "text_layout"):
        # Only the report text was given: no listing screenshot, so no listing-side expectations.
        gt = {**gt, "sources": {k: v for k, v in gt["sources"].items() if k != "ilan"}, "listing_fields": None,
              "agir_hasar": "gorunmuyor", "image_classes": None}
    if record.get("variant") == "pipeline":
        # EXTRACT saw the pasted listing text (TALIANT_TEXT) + report page 5 only.
        gt = {**gt,
              "sources": {**gt["sources"], "ilan": {"parts": {"front_right_door": "painted"}, "alt": {}, "flagged": {},
                                                    "not_reported": []}},
              "tramer": {"durum": "var", "toplam_tl": 15531, "records": [{"tutar_tl": 15531, "yil": None, "ay": None}]},
              "ekspertiz": {"var_mi": "evet", "firma_any": ["garanti"], "rapor_no": None, "tarih_any": [None], "km": None},
              "optional_parts": {p: "original" for p in DIAGRAM_PARTS if p != "front_right_door"}}
    output = record.get("output")
    base = {
        "item": record.get("item"), "tag": record.get("tag"), "group": record.get("group"),
        "variant": record.get("variant"), "ok": bool(output), "error": record.get("error"),
        "wall_s": record.get("wall_s"), "turns": (record.get("result") or {}).get("num_turns"),
        "usage": (record.get("result") or {}).get("usage"),
        "cost_usd_client_estimate": (record.get("result") or {}).get("cost_usd_client_estimate"),
        "schema_errors": (record.get("result") or {}).get("schema_errors"),
        "pii_leaks": len(record.get("pii_leaks") or []),
        "pii_leak_kinds": sorted({leak.get("kind") for leak in record.get("pii_leaks") or []}),
    }
    if not output:
        return base
    visible = gt.get("app_visible_parts") if item is not None and item.variant in ("app", "pipeline") else None
    parts = score_parts(output, gt)
    base["parts"] = {k: v for k, v in parts.items() if k != "calibration"}
    if visible:
        vis = score_parts(output, gt, visible_only=visible)
        base["parts_visible_only"] = {"counts": vis["counts"], "accuracy": vis["accuracy"]}
    base["microns"] = score_microns(output, gt)
    base["tramer"] = score_tramer(output, gt)
    base["meta"] = score_meta(output, gt)
    fields = score_fields(output, gt)
    base["fields"] = {k: v for k, v in fields.items() if k != "calibration"} if fields else None
    base["classes"] = score_classes(output, gt, (record.get("request") or {}).get("file_classes") or {})
    base["downstream"] = downstream(output, gt, env)
    if proposed_unknown_parts(output):
        base["downstream_proposed_converter"] = downstream(output, gt, env, proposed_converter=True)
    base["calibration_points"] = [[round(c, 2), bool(ok)] for c, ok in parts["calibration"] + (fields or {}).get("calibration", [])]
    base["uyarilar"] = output.get("uyarilar")
    if record.get("group") == "pipeline":
        base["pipeline"] = {k: record.get(k) for k in ("quick", "final", "jobs", "messages", "errors", "quick_wall_s",
                                                         "deep_wall_s")}
        base["pipeline"]["calls"] = [{k: c.get(k) for k in ("kind", "files", "wall_s", "result", "error", "pii_leaks")}
                                     for c in record.get("calls") or []]
        base["pipeline"]["report_facts"] = [f for f in record.get("facts") or [] if f.get("source") == "report"]
    return base


def calibration_table(points: Sequence[Sequence[Any]]) -> dict[str, Any]:
    buckets = [(0.0, 0.6), (0.6, 0.8), (0.8, 0.9), (0.9, 1.01)]
    table = []
    ece = 0.0
    n = len(points)
    for lo, hi in buckets:
        sel = [(c, ok) for c, ok in points if lo <= c < hi]
        if not sel:
            table.append({"band": f"{lo:.1f}-{min(hi, 1.0):.1f}", "n": 0})
            continue
        acc = sum(ok for _c, ok in sel) / len(sel)
        mean_c = sum(c for c, _ok in sel) / len(sel)
        ece += len(sel) / n * abs(acc - mean_c)
        table.append({"band": f"{lo:.1f}-{min(hi, 1.0):.1f}", "n": len(sel), "accuracy": round(acc, 3),
                      "mean_conf": round(mean_c, 3)})
    brier = sum((c - (1.0 if ok else 0.0)) ** 2 for c, ok in points) / n if n else None
    wrong_hi = sum(1 for c, ok in points if not ok and c >= 0.8)
    return {"n": n, "bands": table, "ece": round(ece, 3) if n else None, "brier": round(brier, 3) if brier is not None else None,
            "confident_wrong": wrong_hi}


def aggregate(scores: list[dict[str, Any]]) -> dict[str, Any]:
    def acc(sel: list[dict[str, Any]], key: str = "parts") -> dict[str, Any]:
        tot = sum((s.get(key) or {}).get("counts", {}).get("total", 0) for s in sel)
        cor = sum((s.get(key) or {}).get("counts", {}).get("correct", 0) for s in sel)
        wrong = sum((s.get(key) or {}).get("counts", {}).get("wrong", 0) for s in sel)
        miss = sum((s.get(key) or {}).get("counts", {}).get("missing", 0) for s in sel)
        return {"total": tot, "correct": cor, "wrong": wrong, "missing": miss,
                "accuracy": round(cor / tot, 3) if tot else None}

    by_variant: dict[str, list[dict[str, Any]]] = {}
    for s in scores:
        if s.get("ok"):
            by_variant.setdefault(f"{s['variant']}{'__' + s['tag'] if s.get('tag') else ''}", []).append(s)
    out: dict[str, Any] = {"by_variant": {}}
    for variant, sel in sorted(by_variant.items()):
        mic_tot = sum(s["microns"]["total"] for s in sel)
        mic_ok = sum(s["microns"]["within5"] for s in sel)
        groups: dict[str, dict[str, int]] = {}
        for s in sel:
            for name, bucket in (s["parts"].get("by_group") or {}).items():
                g = groups.setdefault(name, {"total": 0, "correct": 0, "wrong": 0, "missing": 0})
                for k in g:
                    g[k] += bucket.get(k, 0)
        out["by_variant"][variant] = {
            "runs": len(sel), "parts": acc(sel), "parts_by_group": groups,
            "microns": {"total": mic_tot, "within5": mic_ok, "rate": round(mic_ok / mic_tot, 3) if mic_tot else None},
            "false_r_runs": sum(1 for s in sel if (s.get("downstream") or {}).get("false_r")),
            "missed_r_runs": sum(1 for s in sel if (s.get("downstream") or {}).get("missed_r")),
            "hallucinated": sum(len(s["parts"]["hallucinated"]) for s in sel),
            "mean_wall_s": round(sum(s.get("wall_s") or 0 for s in sel) / len(sel), 1),
            "mean_turns": round(sum(s.get("turns") or 0 for s in sel) / len(sel), 1),
        }
    base = [s for s in scores if s.get("ok") and not s.get("tag")]
    points = [p for s in base for p in s.get("calibration_points") or []]
    out["calibration_baseline"] = calibration_table(points)
    tagged = [s for s in scores if s.get("ok") and s.get("tag")]
    if tagged:
        out["calibration_tagged"] = calibration_table([p for s in tagged for p in s.get("calibration_points") or []])
    out["runs_total"] = len(scores)
    out["runs_failed"] = [s["item"] + (f"__{s['tag']}" if s.get("tag") else "") for s in scores if not s.get("ok")]
    out["pii_leaks_total"] = sum(s.get("pii_leaks") or 0 for s in scores)
    return out


def _capture_listing(key: str, env: Env | None) -> tuple[Any, str]:
    """RawListing the app builds from an extension capture without claude.

    Current intake path (``ingest.intake.prepare_sync`` with the RawInput that
    ``ingest.capture.capture_raw_input`` would build); falls back to ``normalize.listing.raw_from_text``
    on the whole sayfa.txt when the intake path is not available.
    """
    from kelepir.core.enums import Channel, ListingSource
    from kelepir.core.models import RawInput
    from sayfa_txt import FIXTURES, render_fixture

    text = render_fixture(key, REPO)
    spec = FIXTURES[key]
    if env is not None:
        try:
            from kelepir.ingest.intake import prepare_sync

            folder = env.data_dir / "analiz" / f"_eval_capture_{key}"
            folder.mkdir(parents=True, exist_ok=True)
            page = folder / "sayfa.txt"
            page.write_text(text, encoding="utf-8")
            source = {"sahibinden": ListingSource.SAHIBINDEN, "arabam": ListingSource.ARABAM,
                      "renew": ListingSource.RENEW}.get(spec["site"])
            raw = RawInput(files=[page], text=text, links=[spec["url"]], note=spec.get("note") or None, source=source,
                           channel=Channel.WATCH_FOLDER)
            prepared = prepare_sync(raw, workdir=folder / "work", settings=env.settings)
            if prepared.raw_listing is not None:
                return prepared.raw_listing, "ingest.intake.prepare_sync (eklenti yolu)"
        except Exception as exc:  # noqa: BLE001 - intake may be mid-change in another workstream
            print(f"[{key}] intake path failed: {type(exc).__name__}: {exc}")
    from kelepir.normalize.listing import raw_from_text

    return raw_from_text(text, channel=Channel.WATCH_FOLDER), "normalize.listing.raw_from_text (tüm metin)"


def deterministic_text_parse(env: Env | None = None) -> dict[str, Any]:
    """What the app does with a text-only extension capture (no claude): fields + paint diagram."""
    out: dict[str, Any] = {}
    try:
        from sayfa_txt import FIXTURES
    except Exception as exc:  # noqa: BLE001
        return {"error": f"{type(exc).__name__}: {exc}"}
    for key in FIXTURES:
        try:
            rl, path = _capture_listing(key, env)
            gt = load_gt(key)
            want = gt.get("listing_fields") or {}
            mapping = {"marka": "make", "seri": "model", "model": "version", "yil": "year", "km": "km", "vites": "gearbox",
                       "yakit": "fuel", "kimden": "seller", "agir_hasar_kayitli": "heavy_damage", "ilan_tarihi": "listing_date",
                       "takas": "swap"}
            checks = {}
            for k, v in want.items():
                if k in ("fiyat_metni",):
                    got = rl.price_text
                elif k == "baslik":
                    got = rl.title
                elif k == "ilan_no":
                    got = rl.source_listing_id
                else:
                    got = rl.fields.get(mapping.get(k, k))
                checks[k] = {"want": v, "got": got, "ok": bool(got) and _norm_field(k, got) == _norm_field(k, v)}
            want_parts = ((gt.get("sources") or {}).get("ilan") or {}).get("parts") or {}
            got_parts = {d.part.value: d.status.value for d in rl.damage}
            out[key] = {"path": path, "fields": checks,
                        "fields_ok": f"{sum(c['ok'] for c in checks.values())}/{len(checks)}",
                        "damage_ok": f"{sum(got_parts.get(p) == s for p, s in want_parts.items())}/{len(want_parts)}",
                        "damage": [f"{d.part.value}:{d.status.value}" for d in rl.damage],
                        "facts": [f"{f.field}={f.value}" for f in rl.facts][:12]}
        except Exception as exc:  # noqa: BLE001
            out[key] = {"error": f"{type(exc).__name__}: {exc}"[:300]}
    return out


def rescore(env: Env | None) -> dict[str, Any]:
    records = [load_json(p) for p in sorted(RUNS_DIR.glob("*.json"))]
    scores = [score_run(r, env) for r in records]
    results = {
        "generated_at": datetime.now().astimezone().isoformat(timespec="seconds"),
        "scorer": "scripts/eval/extract_eval.py",
        "summary": aggregate(scores),
        "deterministic_text_parse": deterministic_text_parse(env),
        "runs": scores,
    }
    dump_json(RESULTS, results)
    return results


def print_summary(results: Mapping[str, Any]) -> None:
    print("\n| run | ok | parça doğru/toplam | yanlış | eksik | kritik yanlış | mikron ±5% | tramer | km | false R | missed R | işaretli | sn | tur |")
    print("|---|---|---|---|---|---|---|---|---|---|---|---|---|---|")
    for s in results["runs"]:
        name = s["item"] + (f"__{s['tag']}" if s.get("tag") else "")
        if not s.get("ok"):
            print(f"| {name} | HATA {((s.get('error') or {}).get('class'))} | | | | | | | | | | {s.get('wall_s')} | {s.get('turns')} |")
            continue
        c = s["parts"]["counts"]
        crit = s["parts"]["critical"]
        mic = s["microns"]
        tr = s.get("tramer") or {}
        km = (s.get("meta") or {}).get("report_km", {})
        ds = s.get("downstream") or {}
        flagged = ",".join(f"{p}={v['outcome']}" for p, v in (s["parts"].get("flagged") or {}).items()) or "-"
        print(f"| {name} | ✓ | {c['correct']}/{c['total']} | {c['wrong']} | {c['missing']} | {crit['wrong']} | "
              f"{mic['within5']}/{mic['total']} | {'✓' if tr.get('durum_ok') and tr.get('records_ok') else '✗'} | "
              f"{'✓' if km.get('ok') else ('-' if km.get('ok') is None else '✗')} | {','.join(ds.get('false_r') or []) or '-'} | "
              f"{','.join(ds.get('missed_r') or []) or '-'} | {flagged} | {s.get('wall_s')} | {s.get('turns')} |")
    print("\nkalibrasyon:", json.dumps(results["summary"]["calibration_baseline"], ensure_ascii=False))


# =========================================================================== CLI


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--list", action="store_true", help="list items and whether a run exists")
    parser.add_argument("--dry-run", action="store_true", help="prepare inputs and requests, call nothing")
    parser.add_argument("--limit", type=int, default=None, help="run at most N items (claude calls) this time")
    parser.add_argument("--only", nargs="*", default=None, help="item ids to run")
    parser.add_argument("--force", action="store_true", help="run even if a stored run exists")
    parser.add_argument("--rescore", action="store_true", help="only score stored runs -> results.json")
    parser.add_argument("--tag", default=None, help="suffix for stored runs (e.g. v2 for a prompt B-test)")
    parser.add_argument("--prompt-file", type=Path, default=None, help="system prompt override (B-test)")
    parser.add_argument("--schema-file", type=Path, default=None, help="output schema override (B-test)")
    parser.add_argument("--analyze", action="store_true", help="pipeline item: also run the queued F6 ANALYZE job")
    parser.add_argument("--data-dir", default=None, help="throwaway KELEPIR_DATA_DIR root (default: new temp folder)")
    parser.add_argument("--write-gt", action="store_true", help="dump generated golden ground truth to samples/eval/ground_truth")
    parser.add_argument("--no-tables", action="store_true", help="layout text without find_tables (proposed pdf.py default)")
    args = parser.parse_args(argv)
    global LAYOUT_TABLES
    LAYOUT_TABLES = not args.no_tables

    if args.write_gt:
        write_golden_gt_files()
        print("golden ground truth written")
    if args.list:
        for item in ITEMS:
            done = "✓" if run_path(item.id, args.tag).exists() else " "
            print(f"{done} {item.id:22s} {item.group:9s} {item.variant:12s} {item.note}")
        return 0
    if args.rescore:
        env = make_env(args.data_dir)
        print_summary(rescore(env))
        return 0

    env = make_env(args.data_dir)
    print(f"geçici veri klasörü: {env.root}")
    selected = [ITEM_BY_ID[i] for i in args.only] if args.only else list(ITEMS)
    todo = [it for it in selected if args.force or args.dry_run or not run_path(it.id, args.tag).exists()]
    if args.limit is not None:
        todo = todo[: max(0, args.limit)]

    async def go() -> None:
        for item in todo:
            if item.group == "pipeline":
                await run_pipeline_item(item, env, analyze=args.analyze, dry_run=args.dry_run, tag=args.tag)
            else:
                await run_extract(item, env, tag=args.tag, prompt_file=args.prompt_file, schema_file=args.schema_file,
                                  dry_run=args.dry_run)

    asyncio.run(go())
    if not args.dry_run:
        print_summary(rescore(env))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
