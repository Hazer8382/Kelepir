"""Golden end-to-end runner for Kelepir Radar.

Runs only the deterministic part of the pipeline for every case in ``samples/golden/cases``:
RawListing -> normalize -> facts merge -> F1-F4 -> (fixture valuation, real negotiation and
distance) -> F5 quick decision, then compares the result with the case's ``expect`` block and
prints a Turkish table (id | beklenen | gerçek | sonuç). No database, no network, no claude.

Aligned with the integrated pipeline (``kelepir.app.pipeline.Pipeline._ingest/_evaluate``,
docs/contracts.md 5.8) on 2026-11-29: the same optional arguments are passed (``current_year``,
TSB ``availability``, ``as_of``, ``catalog``) and the context gets one observation, like a
freshly ingested listing.

Functions it calls (docs/contracts.md sections 3-5, 5.8 integration entry points):
  kelepir.config.loader.load_settings / load_models / load_rules / load_keywords /
      load_cities / load_kasko_prior / load_panel_material                     (contracts 7)
  kelepir.normalize.keywords.compile_keywords(cfg) -> KeywordEngine              (5.1)
  kelepir.normalize.listing.normalize_listing(raw, catalog=, engine=, settings=
      [, availability=, current_year=])                                          (5.1)
  kelepir.ai.facts.merge_facts(facts) -> FactSheet                                (5.5)
  kelepir.ai.facts.facts_from_note(text, source=) -> list[Fact]   (follow-up notes only, 5.5)
  kelepir.rules.filters.run_filters(listing, facts, match, hits, settings=, rules=
      [, catalog=, current_year=])  -> FilterResult                               (5.3)
  kelepir.valuation.distance.distance_km(city, cities) -> float | None            (5.2)
  kelepir.valuation.negotiation.estimate_negotiation(listing, fv, facts, keyword_hits=,
      history=, settings= [, as_of=]) -> Negotiation | None                       (5.2)
  kelepir.valuation.fair_value.estimate_fair_value(...)       (only with --fair-value model, 5.2)
  kelepir.rules.decision.evaluate(ctx, settings=, rules=, materials=, k_history=
      [, catalog=]) -> Evaluation                                                 (5.3)
Optional keyword arguments are passed only when the function's signature accepts them, so
small interface drifts do not break the run.

TSB availability (spec 5.6, contracts 5.1): the pipeline answers "did this variant exist in
that model year" from the imported TSB list. The runner rebuilds the same map from the TSB
snapshot ``samples/market/tsb/tsb_202611.jsonl`` (pure, no DB) with the helpers used by
``valuation.tsb_match.variant_availability``; ``--no-tsb`` turns it off.

What the runner injects instead of AI/DB (deterministic stand-ins, see README):
  - ``input.ekspertiz`` -> report facts (source=report): part statuses + microns, structural parts,
    tramer records with claim years, OBD codes (what EXTRACT would read from the PDF). A part's
    ``note`` ('HAVUZ İÇİNDE HASAR MEVCUTTUR') goes into the evidence like EXTRACT's ``not`` field.
  - ``input.badges`` (corporate only) -> ``RawListing.extra`` reserved/sold flags, as the Otokoç and
    Toyota sources store them.
  - ``market`` -> a FairValue fixture (p25/p50/p75, n, confidence, k = TSB kasko, p50_clean); comps/TSB
    are not loaded. ``market.p50_tl`` is the fair value of THIS listing (its seller type, km and
    damage priors, spec 6.5); ``market.p50_clean_tl`` is the same without damage deductions (row 4).
    ``--fair-value model`` calls estimate_fair_value(k=market.k_tl, comps=[]) instead: that is a
    TSB-only estimate (confidence low), so rows 6-8 cannot fire there; use it as a smoke test only.
  - ``followup.note`` -> facts_from_note(); ``followup.ekspertiz`` -> report facts; then the
    same filters + decision run again (user note / uploaded report re-evaluation).

U24/U25 (2026-11-30 evening): the runner calls no AI, so every car the hard rules do not decide comes
out as the provisional '📞 ARA · 🤖 AI değerlendiriyor' (``ai_pending``); ``rule_category`` is the rules'
own pre-computation (``scores.extra['rule_category']``, the decision row stays ``rule_row``) and
``inceleme`` (+ ``inceleme_reason_any``) the U25 '🔍 İnceleme' state.
Verdict flags of the 2026-11-30 afternoon rules (U15-U19, ``Evaluation.scores.extra``, keys in
``kelepir.rules.verdict``) are compared when the case states them: ``hidden`` (+ ``hidden_reason_any``),
``pending_detail``, ``price_band``, ``firsat``, ``favourite``, ``olur``, ``offer_tl`` (opening offer
range), ``first_action_any``, ``budget_tl`` and ``maintenance_cost_tl``. ``auto_card`` is the Telegram
card a listing would get if it had arrived automatically (Gözcü, mail, corporate source):
``kelepir.notify.outbox.automatic_card`` in minimal mode -> none | loud | silent.
``awaits_patch`` names a code patch of the round's integrator_todo the case needs: its FARK is
shown as YAMA (not a failure unless --strict-patches); once the case passes the runner warns that
the marker can go.

Usage (repo root):
  .\\.venv\\Scripts\\python.exe samples\\golden\\run_golden.py
  .\\.venv\\Scripts\\python.exe samples\\golden\\run_golden.py --case 025 --case 037 --verbose
Options: --strict-soft (text/code matchers and ``soft`` matchers count as FARK), --strict-gaps
(FARK in spec-gap cases also fails; a spec gap only softens step/category/row/delivery
differences, never enum reason checks), --strict-patches (a YAMA row fails too), --fair-value
case|model, --no-tsb, --json PATH (machine-readable results).
Exit code: 0 all OK (warnings allowed), 1 at least one FARK/HATA, 2 setup error.
"""

from __future__ import annotations

import argparse
import fnmatch
import inspect
import json
import re
import sys
import traceback
import unicodedata
from dataclasses import dataclass, field
from datetime import date, datetime
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

GOLDEN_DIR = Path(__file__).resolve().parent
REPO_ROOT = GOLDEN_DIR.parents[1]
CASES_DIR = GOLDEN_DIR / "cases"
for _extra in (REPO_ROOT / "src", GOLDEN_DIR / "tools"):
    if str(_extra) not in sys.path:
        sys.path.insert(0, str(_extra))

CURRENT_YEAR = 2026
TSB_SNAPSHOT = REPO_ROOT / "samples" / "market" / "tsb" / "tsb_202611.jsonl"

CHANNEL_MAP = {  # case channel -> (Channel, Visibility, row_level, user_sent)
    "user_text": ("panel", "user_submitted", False, True),
    "email_alert": ("imap", "alert_only", True, False),
    "corporate": ("corporate", "full_inventory", False, False),
    "extension": ("extension", "user_submitted", False, True),
}
HOST_SOURCES = {
    "sahibinden.com": "sahibinden",
    "arabam.com": "arabam",
    "renewturkiye.com": "renew",
    "toyota.com.tr": "toyota",
    "otokocikinciel.com": "otokoc",
}
SELLER_TEXT = {"private": "Sahibinden", "gallery": "Galeriden", "corporate_fixed": "Kurumsal"}
STRUCTURAL_PARTS = (
    "a_pillar_left", "a_pillar_right", "b_pillar_left", "b_pillar_right", "c_pillar_left",
    "c_pillar_right", "podye_left", "podye_right", "chassis_front_left", "chassis_front_right",
    "chassis_rear_left", "chassis_rear_right", "sill_left", "sill_right", "front_bulkhead",
    "roof_rail_left", "roof_rail_right", "floor", "trunk_floor",
)
FROZEN_MATCH_KEYS = ("step", "severity", "part")
ALL_MATCH_KEYS = ("step", "severity", "part", "code_any", "text_any")

_TR_FOLD = str.maketrans({"ı": "i", "İ": "i", "ş": "s", "Ş": "s", "ğ": "g", "Ğ": "g", "ç": "c", "Ç": "c",
                          "ö": "o", "Ö": "o", "ü": "u", "Ü": "u", "â": "a", "î": "i", "û": "u"})


def fold(text: str | None) -> str:
    """Turkish-aware case/diacritic folding for text matchers (matching only)."""
    if not text:
        return ""
    lowered = text.translate(_TR_FOLD).lower()
    decomposed = unicodedata.normalize("NFKD", lowered)
    return " ".join("".join(ch for ch in decomposed if not unicodedata.combining(ch)).split())


def tl(amount: int) -> str:
    return f"{amount:,}".replace(",", ".") + " TL"


# --------------------------------------------------------------------------- pipeline imports


class Pipeline:
    """Lazy holder of the kelepir modules (imported only when a run starts)."""

    def __init__(self) -> None:
        from kelepir.config import loader
        from kelepir.core import enums, models

        self.loader = loader
        self.enums = enums
        self.models = models
        self._mods: dict[str, Any] = {}

    def func(self, module: str, name: str) -> Any:
        """Import ``module.name`` on first use (import errors surface per case, not at start)."""
        mod = self._mods.get(module)
        if mod is None:
            import importlib

            mod = importlib.import_module(module)
            self._mods[module] = mod
        return getattr(mod, name)


def call_flexible(fn: Any, *args: Any, optional: dict[str, Any] | None = None, **kwargs: Any) -> Any:
    """Call ``fn`` passing ``optional`` keyword arguments only if its signature accepts them."""
    extra: dict[str, Any] = {}
    if optional:
        try:
            params = inspect.signature(fn).parameters
            var_kw = any(p.kind is inspect.Parameter.VAR_KEYWORD for p in params.values())
            extra = {k: v for k, v in optional.items() if var_kw or k in params}
        except (TypeError, ValueError):
            extra = {}
    return fn(*args, **kwargs, **extra)


@dataclass
class Config:
    settings: Any
    models: Any
    rules: Any
    keywords: Any
    cities: Any
    kasko_prior: Any
    panel_material: Any
    availability: Any = None  # (family_key, variant_key, model_year) -> bool | None, like the pipeline


def load_config(pl: Pipeline, cfg_dir: Path) -> Config:
    ld = pl.loader
    return Config(
        settings=ld.load_settings(cfg_dir=cfg_dir),
        models=ld.load_models(cfg_dir=cfg_dir),
        rules=ld.load_rules(cfg_dir=cfg_dir),
        keywords=ld.load_keywords(cfg_dir=cfg_dir),
        cities=ld.load_cities(cfg_dir=cfg_dir),
        kasko_prior=ld.load_kasko_prior(cfg_dir=cfg_dir),
        panel_material=ld.load_panel_material(cfg_dir=cfg_dir),
    )


def build_tsb_availability(catalog: Any, path: Path) -> Any:
    """Pure replica of ``valuation.tsb_match.variant_availability`` + ``Pipeline.availability``.

    Reads the TSB snapshot (one JSON row per type: brand_code, type_name, values{year: TL}) and
    returns the same callable the pipeline injects into ``normalize_listing``: True/False when the
    variant has TSB evidence, None when it has none (empty year set = unknown, never 'did not
    exist'). Returns None when the snapshot or the helpers are missing.
    """
    if not path.is_file():
        return None
    try:
        from kelepir.valuation._text import pattern_matches, vehicle_tokens
    except ImportError:
        return None
    rows: list[tuple[int, str, set[int]]] = []
    with path.open(encoding="utf-8") as fh:
        for line in fh:
            line = line.strip()
            if not line:
                continue
            item = json.loads(line)
            years = {int(y) for y, v in (item.get("values") or {}).items() if v}
            rows.append((int(item["brand_code"]), str(item["type_name"]), years))
    token_cache: dict[str, list[str]] = {}
    mapping: dict[str, set[int]] = {}

    def matches(pattern: str, tokens: list[str], name: str) -> bool:
        # Same call as valuation.tsb_match.variant_availability: the raw TSB type name goes along,
        # so models.yaml regular expressions see it (patterns with parentheses, 'rs line', ...).
        try:
            return bool(pattern_matches(pattern, tokens, text=name))
        except TypeError:  # older helper without ``text=``
            return bool(pattern_matches(pattern, tokens))

    for family in catalog.families:
        if not family.tsb_brand_codes or not any(v.tsb_type_patterns for v in family.variants):
            continue
        brands = set(family.tsb_brand_codes)
        family_rows = [(name, years) for brand, name, years in rows if brand in brands]
        for variant in family.variants:
            if not variant.tsb_type_patterns:
                continue
            found: set[int] = set()
            for name, years in family_rows:
                tokens = token_cache.setdefault(name, vehicle_tokens(name))
                if any(matches(p, tokens, name) for p in variant.tsb_type_patterns):
                    found |= years
            mapping[f"{family.key}.{variant.key}"] = found

    def available(family_key: str, variant_key: str | None, year: int) -> bool | None:
        if not variant_key:
            return None
        years = mapping.get(f"{family_key}.{variant_key}")
        if not years:
            return None
        return year in years

    return available


# --------------------------------------------------------------------------- input building


def source_from_url(url: str | None) -> tuple[str, str | None]:
    """(ListingSource value, listing id parsed from the URL string). URLs are never fetched."""
    if not url:
        return "user", None
    host = (urlparse(url).hostname or "").lower()
    source = "other"
    for domain, value in HOST_SOURCES.items():
        if host == domain or host.endswith("." + domain):
            source = value
            break
    digits = re.findall(r"(\d{6,})", url)
    ident = digits[-1] if digits else None
    if ident is None:
        tail = re.findall(r"([a-z]{2}\d{5,})", url)
        ident = tail[-1] if tail else None
    return source, ident


def price_text_of(inp: dict[str, Any]) -> str | None:
    if inp.get("price_text"):
        return str(inp["price_text"])
    if inp.get("price_tl") is not None:
        return tl(int(inp["price_tl"]))
    return None


def status_value(word: str) -> str:
    from check_cases import STATUS_MAP

    return STATUS_MAP[word]


def build_raw_listing(pl: Pipeline, case: dict[str, Any], as_of: datetime) -> tuple[Any, bool]:
    """RawListing exactly as a producer would emit it (contracts 4.2). Returns (raw, user_sent)."""
    e, m = pl.enums, pl.models
    inp = case["input"]
    channel, visibility, row_level, user_sent = CHANNEL_MAP[inp["channel"]]
    source, ident = source_from_url(inp.get("url"))
    fields: dict[str, str] = {}

    def put(key: str, value: Any) -> None:
        if value is not None and value != "":
            fields[key] = str(value)

    put("make", inp.get("make"))
    put("model", inp.get("model"))
    put("version", inp.get("version"))
    put("year", inp.get("model_year"))
    put("first_reg_year", inp.get("first_reg_year"))
    if inp.get("km") is not None:
        put("km", f"{int(inp['km']):,}".replace(",", "."))
    put("gearbox", inp.get("gearbox_text"))
    put("fuel", inp.get("fuel"))
    put("body", inp.get("body"))
    put("color", inp.get("color"))
    seller_type = inp.get("seller_type") or "unknown"
    put("seller", inp.get("seller_text") or SELLER_TEXT.get(seller_type))
    put("city", inp.get("city"))
    put("district", inp.get("district"))
    put("listing_date", inp.get("listing_date"))
    put("engine_power", inp.get("engine_power"))
    put("warranty", inp.get("warranty"))
    damage = inp.get("damage") or {}
    put("heavy_damage", damage.get("heavy_damage_text"))
    tramer = damage.get("tramer_text")
    if tramer is None and damage.get("tramer_tl") is not None:
        tramer = tl(int(damage["tramer_tl"]))
    put("tramer", tramer)

    diagram_source = {"corporate": "corporate_json", "email_alert": "alert_mail"}.get(inp["channel"], "listing")
    parts: dict[str, str] = {}
    if damage.get("default"):
        for part in e.DIAGRAM_PARTS:
            parts[part.value] = damage["default"]
    for item in damage.get("parts") or []:
        parts[item["part"]] = item["status"]
    part_notes = {item["part"]: item["note"] for item in damage.get("parts") or [] if item.get("note")}
    damage_parts = [
        m.DamagePart(part=e.Part(name), status=e.PartStatus(status_value(word)), source=e.FactSource(diagram_source),
                     evidence=part_notes.get(name))
        for name, word in sorted(parts.items())
    ]
    title = inp.get("listing_title") or " ".join(
        str(x) for x in (inp.get("make"), inp.get("model"), inp.get("version"), inp.get("model_year")) if x
    )
    extra: dict[str, Any] = {"golden_case": str(case["id"])}
    # Corporate badges as the sources store them (Otokoç 'Rezerve Edildi', Toyota 'Rezerve'/'Satıldı').
    for key, value in (inp.get("badges") or {}).items():
        extra[key] = bool(value)
    raw = m.RawListing(
        source=e.ListingSource(source),
        source_listing_id=ident,
        url=inp.get("url"),
        visibility=e.Visibility(visibility),
        channel=e.Channel(channel),
        observed_at=as_of,
        title=title,
        description=inp.get("description"),
        price_text=price_text_of(inp),
        fields=fields,
        damage=damage_parts,
        seller_type=e.SellerType(seller_type),
        row_level=row_level,
        extra=extra,
    )
    return raw, user_sent


def report_facts(pl: Pipeline, ek: dict[str, Any] | None) -> list[Any]:
    """Facts an EXTRACT of the ekspertiz PDF would produce (source=report, confidence 1.0)."""
    if not ek:
        return []
    e, m = pl.enums, pl.models
    src = e.FactSource.REPORT
    evidence = f"golden ekspertiz {ek.get('report_no', '')}".strip()
    microns = {k: int(v) for k, v in (ek.get("microns") or {}).items()}
    statuses = {p["part"]: p["status"] for p in ek.get("parts") or []}
    # The report's note next to a part (EXTRACT keeps it in the evidence: 'kanit; not: ...').
    notes = {p["part"]: p["note"] for p in ek.get("parts") or [] if p.get("note")}
    names = set(statuses) | set(microns)
    if ek.get("structural_ok"):
        names |= set(STRUCTURAL_PARTS)
    default = ek.get("default_status", "orijinal")
    facts: list[Any] = []
    for name in sorted(names):
        # structural_ok = the unlisted structural parts are original, whatever default_status says
        # (a fully repainted body keeps original pillars/podye; golden 114).
        fallback = "orijinal" if ek.get("structural_ok") and name in STRUCTURAL_PARTS else default
        status = e.PartStatus(status_value(statuses.get(name, fallback)))
        part_evidence = f"{evidence}; not: {notes[name]}" if name in notes else evidence
        facts.append(m.Fact.damage(e.Part(name), status, source=src, microns=microns.get(name), evidence=part_evidence))
    records = ek.get("tramer_records")
    if records is not None or ek.get("tramer_none"):
        recs = [
            m.TramerRecord(amount_tl=int(r["amount_tl"]), year=r.get("year"), month=r.get("month"), note=r.get("note"))
            for r in records or []
        ]
        info = m.TramerInfo(
            declared_none=bool(ek.get("tramer_none")) and not recs,
            records=recs,
            total_tl=sum(r.amount_tl for r in recs) if recs else (0 if ek.get("tramer_none") else None),
            bolt_on_only=ek.get("bolt_on_only"),
        )
        facts.append(m.Fact(field="tramer", value=info.model_dump(mode="json"), source=src, evidence=evidence))
    report_date = date.fromisoformat(ek["date"]) if ek.get("date") else None
    meta = m.EkspertizInfo(
        present=True, firm=ek.get("firm"), report_no=ek.get("report_no"), report_date=report_date,
        not_checked_count=ek.get("not_checked_count"),
    )
    facts.append(m.Fact(field="ekspertiz", value=meta.model_dump(mode="json"), source=src, evidence=evidence))
    for code in ek.get("obd") or []:
        facts.append(m.Fact(field="mechanical", value=f"OBD {code}", source=src, evidence=evidence))
    return facts


def fixture_fair_value(pl: Pipeline, market: dict[str, Any] | None) -> Any:
    """FairValue exactly as the case states it (listing-level p50, see README 'market')."""
    if not market:
        return None
    p50 = int(market["p50_tl"])
    k = market.get("k_tl")
    extra: dict[str, Any] = {}
    clean = market.get("p50_clean_tl")
    if clean and "p50_clean" in getattr(pl.models.FairValue, "model_fields", {}):
        extra["p50_clean"] = int(clean)
    return pl.models.FairValue(
        p25=int(market.get("p25_tl", round(p50 * 0.95))),
        p50=p50,
        p75=int(market.get("p75_tl", round(p50 * 1.05))),
        n=int(market.get("n", 0)),
        confidence=pl.enums.Confidence(market.get("confidence", "medium")),
        method="golden_fixture",
        k=int(k) if k else None,
        ratio_p50=(p50 / int(k)) if k else None,
        notes=["golden fixture"],
        **extra,
    )


# --------------------------------------------------------------------------- one evaluation


@dataclass
class Outcome:
    stops_at: str | None = None
    category: str | None = None
    rule_row: int | None = None
    delivery: str | None = None
    filter_reasons: list[Any] = field(default_factory=list)
    reasons: list[Any] = field(default_factory=list)
    questions: list[Any] = field(default_factory=list)
    hits: list[Any] = field(default_factory=list)
    sheet: Any = None
    normalized: dict[str, Any] = field(default_factory=dict)
    extra: dict[str, Any] = field(default_factory=dict)  # Evaluation.scores.extra (U15-U19 flags)
    auto_card: str | None = None  # minimal-mode automatic card: none | loud | silent
    error: str | None = None


def collect_reasons(norm: Any, fr: Any, ev: Any | None) -> list[Any]:
    reasons: list[Any] = []
    match = getattr(norm, "model_match", None)
    if match is not None:
        reasons += list(match.x_reasons) + list(match.data_errors) + list(match.flags)
    reasons += list(getattr(norm, "flags", []) or [])
    reasons += list(fr.reasons) + list(fr.flags)
    if ev is not None:
        reasons += list(ev.reasons)
    return reasons


def evaluate_case(
    pl: Pipeline,
    cfg: Config,
    engine: Any,
    case: dict[str, Any],
    *,
    as_of: datetime,
    extra_facts: list[Any],
    fair_value_mode: str,
) -> Outcome:
    e, m = pl.enums, pl.models
    out = Outcome()
    raw, user_sent = build_raw_listing(pl, case, as_of)
    normalize_listing = pl.func("kelepir.normalize.listing", "normalize_listing")
    norm = call_flexible(
        normalize_listing, raw, catalog=cfg.models, engine=engine, settings=cfg.settings,
        optional={"availability": cfg.availability, "current_year": CURRENT_YEAR},
    )
    listing = norm.listing
    merge_facts = pl.func("kelepir.ai.facts", "merge_facts")
    sheet = merge_facts([*norm.facts, *extra_facts])
    out.sheet = sheet
    out.hits = list(norm.keyword_hits)
    price = listing.price
    out.normalized = {
        "price_status": price.status.value if price is not None else None,
        "price_cash": price.cash if price is not None else None,
        "gearbox_class": listing.gearbox_class.value,
        "lpg": sheet.lpg.value,
        "seller_type": listing.seller_type.value,
        "row_level": bool(norm.row_level),
        "tier": norm.model_match.tier.value if norm.model_match is not None else None,
    }
    run_filters = pl.func("kelepir.rules.filters", "run_filters")
    fr = call_flexible(
        run_filters, listing, sheet, norm.model_match, norm.keyword_hits,
        settings=cfg.settings, rules=cfg.rules,
        optional={"catalog": cfg.models, "current_year": CURRENT_YEAR},
    )
    if fr.tier is not None:
        out.normalized["tier"] = fr.tier.value
    out.filter_reasons = list(fr.reasons)
    if not fr.passed:
        out.stops_at = fr.failed_step.value
        out.reasons = collect_reasons(norm, fr, None)
        out.questions = list(fr.questions)
        return out

    market = case.get("market") or {}
    match = norm.model_match
    if fair_value_mode == "model":
        estimate_fair_value = pl.func("kelepir.valuation.fair_value", "estimate_fair_value")
        fv = call_flexible(
            estimate_fair_value, listing, sheet, [], k=market.get("k_tl"), prior=cfg.kasko_prior,
            settings=cfg.settings, row_level=norm.row_level,
            optional={"variant_key": match.variant_key if match is not None else None, "as_of": as_of},
        )
    else:
        fv = fixture_fair_value(pl, market)
    # The pipeline stores one observation at ingestion and passes the stored history.
    history = [
        m.Observation(
            listing_id=0, observed_at=as_of, price_raw=price.raw if price is not None else None,
            price_status=price.status if price is not None else None,
            price_cash=price.cash if price is not None else None, km=listing.km, channel=raw.channel.value,
        )
    ]
    estimate_negotiation = pl.func("kelepir.valuation.negotiation", "estimate_negotiation")
    neg = call_flexible(
        estimate_negotiation, listing, fv, sheet, keyword_hits=norm.keyword_hits, history=history,
        settings=cfg.settings, optional={"as_of": as_of},
    )
    distance_km = pl.func("kelepir.valuation.distance", "distance_km")
    dist = distance_km(listing.city, cfg.cities)
    ctx = m.EvaluationContext(
        listing=listing,
        facts=sheet,
        keyword_hits=norm.keyword_hits,
        model_match=norm.model_match,
        filter_result=fr,
        fair_value=fv,
        negotiation=neg,
        distance_km=dist,
        row_level=norm.row_level,
        user_sent=user_sent,
        tracked=False,
        stage=e.Stage.QUICK,
        history=history,
        flags=list(norm.flags),
        questions=list(norm.questions),
        as_of=as_of,
    )
    k_history = {int(y): int(v) for y, v in (market.get("k_history") or {}).items()} or None
    evaluate = pl.func("kelepir.rules.decision", "evaluate")
    ev = call_flexible(
        evaluate, ctx, settings=cfg.settings, rules=cfg.rules, materials=cfg.panel_material, k_history=k_history,
        optional={"catalog": cfg.models},
    )
    out.category = ev.category.value if ev.category is not None else None
    out.rule_row = ev.rule_row
    out.delivery = _enum_value(getattr(ev, "delivery", None))
    out.reasons = collect_reasons(norm, fr, ev)
    out.questions = [*ev.questions, *fr.questions]
    out.extra = dict(getattr(ev.scores, "extra", None) or {})
    out.auto_card = automatic_card_of(pl, cfg, ev)
    return out


def automatic_card_of(pl: Pipeline, cfg: Config, evaluation: Any) -> str | None:
    """The card a listing the user did not send would get (minimal mode, notify.outbox); None when
    the policy function is not available."""
    try:
        automatic_card = pl.func("kelepir.notify.outbox", "automatic_card")
    except (ImportError, AttributeError):
        return None
    settings = cfg.settings
    if not settings.telegram.minimal:
        settings = settings.model_copy(update={"telegram": settings.telegram.model_copy(update={"minimal": True})})
    delivery = automatic_card(evaluation, settings)
    return _enum_value(delivery) if delivery is not None else "none"


# --------------------------------------------------------------------------- comparison


@dataclass
class Issue:
    level: str  # "FARK" | "UYARI" | "HATA"
    text: str
    gap_ok: bool = False  # step/category/row/delivery difference: a spec-gap case shows it as FARK*


def _as_list(value: Any) -> list[Any]:
    if value is None:
        return []
    return value if isinstance(value, list) else [value]


def _enum_value(obj: Any) -> str | None:
    return getattr(obj, "value", obj) if obj is not None else None


def reason_matches(reason: Any, matcher: dict[str, Any], keys: tuple[str, ...]) -> bool:
    for key in keys:
        if key not in matcher:
            continue
        wants = [str(w) for w in _as_list(matcher[key])]
        if key == "code_any":
            if not any(fnmatch.fnmatchcase(reason.code, pattern) for pattern in wants):
                return False
        elif key == "text_any":
            message = fold(reason.message)
            if not any(fold(w) in message for w in wants):
                return False
        elif key in ("step", "severity", "part"):
            if _enum_value(getattr(reason, key, None)) not in wants:
                return False
    return True


def describe(matcher: dict[str, Any]) -> str:
    return "{" + ", ".join(f"{k}: {v}" for k, v in matcher.items() if k != "soft") + "}"


def check_included(matcher: dict[str, Any], reasons: list[Any], label: str, strict_soft: bool) -> Issue | None:
    keys = tuple(k for k in ALL_MATCH_KEYS if k in matcher)
    frozen = tuple(k for k in FROZEN_MATCH_KEYS if k in matcher)
    if any(reason_matches(r, matcher, keys) for r in reasons):
        return None
    soft = bool(matcher.get("soft")) or not frozen
    if frozen and any(reason_matches(r, matcher, frozen) for r in reasons):
        # Only the non-frozen code/text part failed: a warning, a FARK under --strict-soft.
        level = "FARK" if strict_soft else "UYARI"
        return Issue(level, f"{label}: {describe(matcher)} enum alanlarıyla bulundu, kod/metin tutmadı")
    level = "UYARI" if soft and not strict_soft else "FARK"
    return Issue(level, f"{label} bulunamadı: {describe(matcher)}")


def check_not_triggered(matcher: dict[str, Any], out: Outcome) -> Issue | None:
    if "category" in matcher:
        if out.category == matcher["category"]:
            return Issue("FARK", f"olmaması gereken kategori: {matcher['category']}")
        return None
    if "stops_at" in matcher:
        if out.stops_at == matcher["stops_at"]:
            return Issue("FARK", f"olmaması gereken durma adımı: {matcher['stops_at']}")
        return None
    if "keyword_group" in matcher:
        hits = [h for h in out.hits if h.group == matcher["keyword_group"] and not h.negated]
        if hits:
            texts = ", ".join(repr(h.matched_text) for h in hits[:3])
            return Issue("FARK", f"tetiklenmemesi gereken anahtar kelime grubu {matcher['keyword_group']}: {texts}")
        return None
    if "fact" in matcher:
        value = getattr(out.sheet, matcher["fact"], None) if out.sheet is not None else None
        if value == matcher.get("value"):
            return Issue("FARK", f"olmaması gereken olgu: {matcher['fact']} = {value}")
        return None
    if "lpg_state" in matcher:
        if out.sheet is not None and _enum_value(out.sheet.lpg) == matcher["lpg_state"]:
            return Issue("FARK", f"olmaması gereken LPG durumu: {matcher['lpg_state']}")
        return None
    keys = tuple(k for k in ALL_MATCH_KEYS if k in matcher)
    found = [r for r in out.reasons if reason_matches(r, matcher, keys)]
    if found:
        frozen = any(k in matcher for k in FROZEN_MATCH_KEYS)
        sample = "; ".join(f"{r.code}: {r.message}" for r in found[:2])
        return Issue("FARK" if frozen else "UYARI", f"olmaması gereken gerekçe {describe(matcher)} → {sample}")
    return None


def _flag(out: Outcome, key: str) -> Any:
    return out.extra.get(key)


def _olur_level(out: Outcome) -> str | None:
    value = _flag(out, "olur")
    if isinstance(value, dict):
        level = value.get("level")
        return str(level) if level else None
    return None


def _offer_opening(out: Outcome) -> int | None:
    value = _flag(out, "offer")
    if isinstance(value, dict):
        opening = value.get("opening", value.get("acilis"))
        return int(opening) if isinstance(opening, (int, float)) else None
    return None


def _maintenance_cost(out: Outcome) -> list[int] | None:
    value = _flag(out, "maintenance_reserve")
    if isinstance(value, dict) and isinstance(value.get("cost_tl"), list):
        return [int(v) for v in value["cost_tl"]]
    return None


# Texts that must never reach the user (checked on every evaluated case): the distance to the base
# city (U21: not even 'uzaklık +2 puan') and 'no need to negotiate' (U17: always negotiate).
_DISTANCE_TEXT = re.compile(r"uzakl[ıi]k\s*\+?\s*\d|\b\d+\s*km\s+uzak|konya'?ya\s+\d", re.IGNORECASE)
_NO_NEGOTIATION_TEXT = re.compile(r"pazarl[ıi](?:ğ|g)a\s+gerek\s+yok|pazarl[ıi]k\s+gerek(?:mez|miyor)", re.IGNORECASE)


def forbidden_texts(out: Outcome) -> list[Issue]:
    """U21/U17 invariants over every reason and question text of an evaluated case."""
    issues: list[Issue] = []
    texts = [r.message for r in out.reasons] + [q.text for q in out.questions]
    for value in (out.extra.get("hidden_reason"), out.extra.get("first_action")):
        if isinstance(value, str):
            texts.append(value)
    offer = out.extra.get("offer")
    if isinstance(offer, dict):
        texts.extend(str(v) for k, v in offer.items() if k in ("line", "detail"))
    for text in texts:
        if _DISTANCE_TEXT.search(text):
            issues.append(Issue("FARK", f"uzaklık metni görünmemeli (U21): {text!r}"))
        if _NO_NEGOTIATION_TEXT.search(text):
            issues.append(Issue("FARK", f"'pazarlığa gerek yok' görünmemeli (U17): {text!r}"))
    return issues


def compare_flags(expect: dict[str, Any], out: Outcome, *, primary_category: bool, strict_soft: bool) -> list[Issue]:
    """U15-U19 verdict flags (``scores.extra``) and the automatic Telegram card. ``hidden``,
    ``pending_detail`` and ``auto_card`` are always checked; the others only when the primary
    category came out (an accepted alternative category may carry other flags)."""
    issues: list[Issue] = []
    evaluated = out.stops_at is None and out.error is None
    if "hidden" in expect:
        actual = True if out.stops_at is not None else bool(_flag(out, "hidden"))
        if actual != bool(expect["hidden"]):
            issues.append(Issue("FARK", f"gizli (Elenenler, U15): beklenen {expect['hidden']}, gerçek {actual}"))
    if expect.get("hidden_reason_any"):
        reason = _flag(out, "hidden_reason") if evaluated else (out.filter_reasons[0].message if out.filter_reasons else "")
        if not any(fold(t) in fold(str(reason or "")) for t in expect["hidden_reason_any"]):
            level = "FARK" if strict_soft else "UYARI"
            issues.append(Issue(level, f"gizleme nedeni {expect['hidden_reason_any']} değil: {reason!r}"))
    if "pending_detail" in expect and evaluated:
        actual = bool(_flag(out, "pending_detail"))
        if actual != bool(expect["pending_detail"]):
            issues.append(Issue("FARK", f"⏳ İnceleniyor (U16): beklenen {expect['pending_detail']}, gerçek {actual}"))
    if "auto_card" in expect and evaluated:
        if out.auto_card != expect["auto_card"]:
            issues.append(Issue("FARK", f"otomatik Telegram kartı: beklenen {expect['auto_card']}, gerçek {out.auto_card}"))
    # U24/U25 (decisions.md, 2026-11-30 evening): who decides and what the rules computed.
    if "ai_pending" in expect and evaluated:
        actual = bool(_flag(out, "ai_pending"))
        if actual != bool(expect["ai_pending"]):
            issues.append(Issue("FARK", f"🤖 AI değerlendiriyor (U24): beklenen {expect['ai_pending']}, gerçek {actual}"))
    if "rule_category" in expect and evaluated:
        actual = _flag(out, "rule_category")
        wants = _as_list(expect["rule_category"])
        if actual not in wants:
            issues.append(Issue("FARK", f"kuralların ön hesabı (U24): beklenen {'/'.join(wants)}, gerçek {actual}"))
    if "inceleme" in expect and evaluated:
        actual = isinstance(_flag(out, "inceleme"), dict) and not _flag(out, "hidden")
        if actual != bool(expect["inceleme"]):
            issues.append(Issue("FARK", f"🔍 İnceleme (U25): beklenen {expect['inceleme']}, gerçek {actual}"))
    if expect.get("inceleme_reason_any") and evaluated:
        value = _flag(out, "inceleme")
        reason = " ".join(str(r) for r in (value.get("reasons") or [value.get("reason")])) if isinstance(value, dict) else ""
        if not any(fold(t) in fold(reason) for t in expect["inceleme_reason_any"]):
            level = "FARK" if strict_soft else "UYARI"
            issues.append(Issue(level, f"İnceleme nedeni {expect['inceleme_reason_any']} değil: {reason!r}"))
    if not (evaluated and primary_category):
        return issues
    if "price_band" in expect:
        wants = _as_list(expect["price_band"])
        actual = _flag(out, "price_band")
        if actual not in wants:
            issues.append(Issue("FARK", f"fiyat bandı (U17): beklenen {'/'.join(map(str, wants))}, gerçek {actual}"))
    if "firsat" in expect:
        actual = bool(_flag(out, "firsat"))
        if actual != bool(expect["firsat"]):
            issues.append(Issue("FARK", f"⭐ FIRSAT: beklenen {expect['firsat']}, gerçek {actual}"))
    if "favourite" in expect:
        actual = bool(_flag(out, "favourite"))
        if actual != bool(expect["favourite"]):
            issues.append(Issue("FARK", f"favori (U19): beklenen {expect['favourite']}, gerçek {actual}"))
    if "olur" in expect:
        wants = _as_list(expect["olur"])
        actual = _olur_level(out)
        if actual not in wants:
            issues.append(Issue("FARK", f"olur ihtimali: beklenen {'/'.join(map(str, wants))}, gerçek {actual}"))
    if "offer_tl" in expect:
        want = expect["offer_tl"]
        actual = _offer_opening(out)
        if want is None and actual is not None:
            issues.append(Issue("FARK", f"teklif satırı beklenmiyordu, gerçek {tl(actual)}"))
        elif want is not None and (actual is None or not int(want[0]) <= actual <= int(want[1])):
            shown = tl(actual) if actual is not None else "yok"
            issues.append(Issue("FARK", f"🤝 açılış teklifi {tl(int(want[0]))}–{tl(int(want[1]))} olmalıydı, gerçek {shown}"))
    if expect.get("first_action_any"):
        action = _flag(out, "first_action")
        if not any(fold(t) in fold(str(action or "")) for t in expect["first_action_any"]):
            level = "FARK" if strict_soft else "UYARI"
            issues.append(Issue(level, f"ilk iş {expect['first_action_any']} değil: {action!r}"))
    if "budget_tl" in expect:
        actual = _flag(out, "budget")
        if actual != expect["budget_tl"]:
            issues.append(Issue("FARK", f"bütçe tavanı: beklenen {expect['budget_tl']}, gerçek {actual}"))
    if "maintenance_cost_tl" in expect:
        want = expect["maintenance_cost_tl"]
        actual = _maintenance_cost(out)
        if (want is None) != (actual is None) or (want is not None and list(map(int, want)) != actual):
            issues.append(Issue("FARK", f"bakım rezervi: beklenen {want}, gerçek {actual}"))
    return issues


def compare(expect: dict[str, Any], out: Outcome, *, strict_soft: bool) -> list[Issue]:
    issues: list[Issue] = []
    exp_stop = expect.get("stops_at")
    ok_stops = {exp_stop, *_as_list(expect.get("stops_at_also_ok"))}
    if out.stops_at not in ok_stops:
        issues.append(Issue("FARK", f"durma adımı: beklenen {exp_stop or 'yok (F5)'}, gerçek {out.stops_at or 'yok (F5)'}",
                            gap_ok=True))
    primary_category = False
    if out.stops_at is None and exp_stop is None:
        exp_cat = expect.get("category")
        ok_cats = {exp_cat, *_as_list(expect.get("category_also_ok"))}
        if out.category not in ok_cats:
            issues.append(Issue("FARK", f"kategori: beklenen {exp_cat}, gerçek {out.category}", gap_ok=True))
        primary_category = out.category == exp_cat
        exp_row = expect.get("rule_row")
        ok_rows = {exp_row, *_as_list(expect.get("rule_row_also_ok"))}
        if exp_row is not None and primary_category and out.rule_row not in ok_rows:
            issues.append(Issue("FARK", f"karar satırı: beklenen {exp_row}, gerçek {out.rule_row}", gap_ok=True))
        exp_delivery = expect.get("delivery")
        if exp_delivery is not None and primary_category and out.delivery != exp_delivery:
            issues.append(Issue("FARK", f"bildirim: beklenen {exp_delivery}, gerçek {out.delivery}", gap_ok=True))
    if out.stops_at is not None:
        for matcher in expect.get("reject_reasons") or []:
            issue = check_included(matcher, out.filter_reasons, "eleme gerekçesi", strict_soft)
            if issue:
                issues.append(issue)
    if out.stops_at is None and exp_stop is None:
        for matcher in expect.get("must_include_reasons") or []:
            issue = check_included(matcher, out.reasons, "gerekçe", strict_soft)
            if issue:
                issues.append(issue)
    for matcher in expect.get("must_not_trigger") or []:
        issue = check_not_triggered(matcher, out)
        if issue:
            issues.append(issue)
    # Questions belong to the primary category (an accepted alternative such as ALINMAZ may ask nothing).
    if expect.get("call_questions_expected") and primary_category and not out.questions:
        issues.append(Issue("FARK", "satıcıya soru bekleniyordu, hiç soru yok"))
    if primary_category:
        for matcher in expect.get("must_ask") or []:
            keys = tuple(k for k in ("code_any", "text_any") if k in matcher)
            hit = any(
                (("code_any" not in matcher) or any(fnmatch.fnmatchcase(q.code, p) for p in matcher["code_any"]))
                and (("text_any" not in matcher) or any(fold(t) in fold(q.text) for t in matcher["text_any"]))
                for q in out.questions
            )
            if not hit and keys:
                level = "FARK" if strict_soft else "UYARI"
                issues.append(Issue(level, f"beklenen soru bulunamadı: {describe(matcher)}"))
    issues.extend(compare_flags(expect, out, primary_category=primary_category, strict_soft=strict_soft))
    issues.extend(forbidden_texts(out))
    for key, want in (expect.get("normalized") or {}).items():
        actual = out.normalized.get(key)
        wants = _as_list(want) if want is not None else [None]
        if actual not in wants:
            issues.append(Issue("FARK", f"normalize {key}: beklenen {want}, gerçek {actual}"))
    return issues


# --------------------------------------------------------------------------- reporting


@dataclass
class Row:
    case_id: str
    expected: str
    actual: str
    result: str
    issues: list[Issue] = field(default_factory=list)
    gap: bool = False
    verbose: list[str] = field(default_factory=list)
    detail: dict[str, Any] = field(default_factory=dict)  # machine-readable outcome (--json)


def outcome_detail(out: Outcome) -> dict[str, Any]:
    """Compact machine-readable view of one outcome (for --json triage)."""
    if out.error:
        return {"hata": out.error.splitlines()[0]}
    return {
        "durma": out.stops_at,
        "kategori": out.category,
        "satir": out.rule_row,
        "bildirim": out.delivery,
        "bayraklar": flags_summary(out),
        "otomatik_kart": out.auto_card,
        "normalize": out.normalized,
        "gerekceler": [
            {"kod": r.code, "adim": _enum_value(r.step), "seviye": _enum_value(r.severity),
             "parca": _enum_value(r.part), "metin": r.message}
            for r in out.reasons
        ],
        "sorular": [{"kod": q.code, "metin": q.text} for q in out.questions],
    }


def expected_label(expect: dict[str, Any]) -> str:
    if expect.get("stops_at"):
        alts = "/".join(str(a) for a in _as_list(expect.get("stops_at_also_ok")) if a)
        return expect["stops_at"] + (f" ({alts})" if alts else "")
    label = str(expect.get("category"))
    if expect.get("rule_row"):
        rows = [expect["rule_row"], *_as_list(expect.get("rule_row_also_ok"))]
        label += f" (satır {'/'.join(str(r) for r in rows)})"
    alts = _as_list(expect.get("category_also_ok"))
    if alts:
        label += " /" + "/".join(alts)
    if expect.get("stops_at_also_ok"):
        label += " /" + "/".join(str(a) for a in _as_list(expect.get("stops_at_also_ok")) if a)
    return label


def actual_label(out: Outcome) -> str:
    if out.error:
        return "HATA"
    if out.stops_at:
        return out.stops_at
    return f"{out.category} (satır {out.rule_row})" if out.rule_row else str(out.category)


def result_of(issues: list[Issue], error: str | None, gap: bool) -> str:
    """OK / UYARI / FARK / FARK* / HATA. A spec gap softens only step/category/row/delivery FARKs."""
    if error:
        return "HATA"
    farks = [i for i in issues if i.level == "FARK"]
    if farks:
        return "FARK*" if gap and all(i.gap_ok for i in farks) else "FARK"
    if issues:
        return "UYARI"
    return "OK"


def flags_summary(out: Outcome) -> dict[str, Any]:
    """The U15-U19 flags of an outcome (compact; JSON and verbose output)."""
    keys = ("hidden", "hidden_reason", "pending_detail", "price_band", "firsat", "market_ask", "budget",
            "first_action", "authority", "rule_category", "ai_pending", "inceleme")
    summary = {k: out.extra.get(k) for k in keys if out.extra.get(k) not in (None, False, "")}
    if out.extra.get("favourite"):
        summary["favourite"] = (out.extra["favourite"] or {}).get("label", True)
    if _olur_level(out) is not None:
        summary["olur"] = f"{out.extra['olur'].get('score')} {_olur_level(out)}"
    if _offer_opening(out) is not None:
        summary["teklif"] = _offer_opening(out)
    if _maintenance_cost(out) is not None:
        summary["bakim_rezervi"] = _maintenance_cost(out)
    return summary


def verbose_lines(out: Outcome) -> list[str]:
    lines = [f"      normalize: {out.normalized}"]
    if out.delivery:
        lines.append(f"      bildirim: {out.delivery}")
    flags = flags_summary(out)
    if flags or out.auto_card:
        lines.append(f"      bayraklar: {flags} · otomatik kart: {out.auto_card}")
    for r in out.reasons:
        lines.append(f"      gerekçe [{_enum_value(r.step)}/{_enum_value(r.severity)}/{_enum_value(r.part)}] {r.code}: {r.message}")
    for q in out.questions:
        lines.append(f"      soru ({q.priority}) {q.code}: {q.text}")
    active = [h for h in out.hits if not h.negated]
    if active:
        lines.append("      anahtar kelime: " + ", ".join(f"{h.group}:{h.matched_text!r}" for h in active))
    return lines


def run_one(
    pl: Pipeline, cfg: Config, engine: Any, case: dict[str, Any], args: argparse.Namespace, as_of: datetime
) -> list[Row]:
    rows: list[Row] = []
    base_facts = report_facts(pl, case["input"].get("ekspertiz"))
    stages: list[tuple[str, dict[str, Any], list[Any]]] = [(str(case["id"]), case["expect"], base_facts)]
    followup = case.get("followup")
    if followup:
        stages.append((f"{case['id']}+", followup["expect"], base_facts))
    for index, (row_id, expect, facts) in enumerate(stages):
        gap = bool(expect.get("spec_gap"))
        try:
            extra = list(facts)
            if index == 1 and followup:
                if followup.get("note"):
                    facts_from_note = pl.func("kelepir.ai.facts", "facts_from_note")
                    source = pl.enums.FactSource(followup.get("note_source", "seller_phone"))
                    extra += facts_from_note(followup["note"], source=source)
                extra += report_facts(pl, followup.get("ekspertiz"))
            out = evaluate_case(pl, cfg, engine, case, as_of=as_of, extra_facts=extra, fair_value_mode=args.fair_value)
        except NotImplementedError:
            tb = traceback.extract_tb(sys.exc_info()[2])
            where = tb[-1].name if tb else "?"
            out = Outcome(error=f"henüz hazır değil: {where}()")
        except Exception as exc:  # noqa: BLE001 - every failure becomes a HATA row
            out = Outcome(error=f"{type(exc).__name__}: {exc}")
            if args.verbose:
                out.error += "\n" + traceback.format_exc()
        issues = [] if out.error else compare(expect, out, strict_soft=args.strict_soft)
        result = result_of(issues, out.error, gap)
        patch = expect.get("awaits_patch")
        if patch and result in ("FARK", "FARK*"):
            # The case needs a code patch listed in the round's integrator_todo (README "YAMA").
            result = "YAMA"
            issues = [Issue("YAMA", f"yama bekliyor: {patch}"), *issues]
        elif patch and not out.error:
            issues = [*issues, Issue("UYARI", f"awaits_patch ({patch}) yazılı ama vaka geçiyor: işareti kaldırın")]
            if result == "OK":
                result = "UYARI"
        row = Row(
            case_id=row_id,
            expected=expected_label(expect),
            actual=actual_label(out),
            result=result,
            issues=issues if not out.error else [Issue("HATA", out.error)],
            gap=gap,
            detail=outcome_detail(out),
        )
        if args.verbose and not out.error:
            row.verbose = verbose_lines(out)
        rows.append(row)
        if out.error and index == 0:
            break
    return rows


def print_table(rows: list[Row]) -> None:
    headers = ("id", "beklenen", "gerçek", "sonuç")
    widths = [max(len(headers[0]), *(len(r.case_id) for r in rows)),
              max(len(headers[1]), *(len(r.expected) for r in rows)),
              max(len(headers[2]), *(len(r.actual) for r in rows)),
              max(len(headers[3]), *(len(r.result) for r in rows))]
    line = " | ".join(h.ljust(w) for h, w in zip(headers, widths))
    print(line)
    print("-+-".join("-" * w for w in widths))
    for r in rows:
        print(" | ".join(v.ljust(w) for v, w in zip((r.case_id, r.expected, r.actual, r.result), widths)))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Golden uçtan uca vakaları çalıştırır (taslak).")
    parser.add_argument("--case", action="append", default=[], help="yalnız bu id(ler) (ör. 025)")
    parser.add_argument("--verbose", "-v", action="store_true", help="gerekçe/soru ayrıntıları")
    parser.add_argument("--strict-soft", action="store_true", help="metin/kod eşleşmeleri de FARK sayılır")
    parser.add_argument("--strict-gaps", action="store_true", help="spec boşluklu vakalardaki FARK da başarısız")
    parser.add_argument("--strict-patches", action="store_true",
                        help="yama bekleyen (awaits_patch) vakalardaki YAMA da başarısız")
    parser.add_argument("--fair-value", choices=("case", "model"), default="case",
                        help="case = vaka dosyasındaki piyasa varsayımı (varsayılan); model = estimate_fair_value")
    parser.add_argument("--config-dir", type=Path, default=REPO_ROOT / "config")
    parser.add_argument("--no-tsb", action="store_true",
                        help="TSB yıl/varyant uygunluğunu (samples/market/tsb anlık görüntüsü) kullanma")
    parser.add_argument("--json", type=Path, default=None, help="sonuçları JSON olarak yaz")
    args = parser.parse_args(argv)
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")

    from check_cases import load_case_files, validate_case

    cases = []
    invalid = 0
    for path, case in load_case_files(CASES_DIR):
        if args.case and str(case.get("id")) not in args.case:
            continue
        problems = validate_case(case, path.name)
        if problems:
            invalid += 1
            print(f"Geçersiz vaka dosyası {path.name}: " + "; ".join(problems))
            continue
        cases.append(case)
    if not cases:
        print("Çalıştırılacak vaka yok.")
        return 2

    try:
        pl = Pipeline()
        cfg = load_config(pl, args.config_dir)
        if not args.no_tsb:
            cfg.availability = build_tsb_availability(cfg.models, TSB_SNAPSHOT)
        compile_keywords = pl.func("kelepir.normalize.keywords", "compile_keywords")
        engine = compile_keywords(cfg.keywords)
        from kelepir.core.timeutil import tr_tz

        as_of = datetime(2026, 12, 3, 10, 0, tzinfo=tr_tz())
    except NotImplementedError:
        print("Kurulum hatası: uygulama henüz hazır değil (compile_keywords / config).")
        return 2
    except Exception as exc:  # noqa: BLE001
        print(f"Kurulum hatası: {type(exc).__name__}: {exc}")
        return 2
    if args.fair_value == "model":
        print("Not: --fair-value model seçildi; vakaların beklentileri sabit piyasa varsayımına göre yazıldı.")
    if cfg.availability is None and not args.no_tsb:
        print(f"Not: TSB anlık görüntüsü okunamadı ({TSB_SNAPSHOT.name}); yıl/varyant uygunluğu kullanılmadı.")

    rows: list[Row] = []
    for case in cases:
        rows.extend(run_one(pl, cfg, engine, case, args, as_of))
    print_table(rows)

    details = [r for r in rows if r.issues or r.verbose]
    if details:
        print("\nAyrıntılar:")
        for r in details:
            if r.issues:
                print(f"  {r.case_id} [{r.result}]")
                for issue in r.issues:
                    print(f"    - {issue.level}: {issue.text}")
            if r.verbose:
                if not r.issues:
                    print(f"  {r.case_id} [{r.result}]")
                print("\n".join(r.verbose))

    counts: dict[str, int] = {}
    for r in rows:
        counts[r.result] = counts.get(r.result, 0) + 1
    order = ("OK", "UYARI", "YAMA", "FARK", "FARK*", "HATA")
    summary = ", ".join(f"{counts[k]} {k}" for k in order if counts.get(k))
    print(f"\nToplam {len(rows)} satır ({len(cases)} vaka): {summary}. (FARK* = spec boşluğu olan vakada fark; "
          "YAMA = integrator_todo'daki kod yamasını bekleyen vaka)")
    if invalid:
        print(f"{invalid} vaka dosyası geçersiz olduğu için atlandı.")
    if args.json:
        payload = {
            "secenekler": {"strict_soft": args.strict_soft, "strict_gaps": args.strict_gaps,
                           "strict_patches": args.strict_patches, "fair_value": args.fair_value,
                           "tsb": cfg.availability is not None},
            "ozet": counts,
            "satirlar": [
                {"id": r.case_id, "beklenen": r.expected, "gercek": r.actual, "sonuc": r.result,
                 "spec_boslugu": r.gap, "sorunlar": [{"seviye": i.level, "metin": i.text} for i in r.issues],
                 "ayrinti": r.detail}
                for r in rows
            ],
        }
        args.json.parent.mkdir(parents=True, exist_ok=True)
        args.json.write_text(json.dumps(payload, ensure_ascii=False, indent=2, default=str), encoding="utf-8")
    failed = any(
        r.result in ("FARK", "HATA")
        or (r.result == "FARK*" and args.strict_gaps)
        or (r.result == "YAMA" and args.strict_patches)
        for r in rows
    )
    return 1 if failed or invalid else 0


if __name__ == "__main__":
    raise SystemExit(main())
