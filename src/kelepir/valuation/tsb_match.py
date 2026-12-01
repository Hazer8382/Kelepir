"""Listing -> TSB type matching (spec 6.5). Owner: B (valuation).

Catalog key ``brand_code-type_code`` (see :func:`tsb_key`). Brands: RENAULT (OYAK)=122 (Bursa:
Clio, Megane Sedan), RENAULT=123 (imports: Megane HB; exclude E-Tech EV), TOFAS-FIAT=100 (Egea),
TOYOTA=144. Determine the body type first (Corolla sedan vs HB/TS vs Cross). Gearbox tokens in
type names (EDC, X-TRONIC, MULTIDRIVE S, E-CVT, DCT, AT6) are strong signals but not always
present. Unknown package/body -> the cheapest plausible variant's K + a question.

Matching is hierarchical and explainable (docs/research/valuation_market.json,
verify_priority_models.json): model -> body -> fuel (electric types such as MEGANE E-TECH EV60
never match) -> displacement -> gearbox -> engine family -> power -> drive (4x4) -> trim. Each
stage narrows the plausible set and never empties it silently (a stage with no survivor is
skipped and noted); no narrowing step drops the listing's displacement while the pool still has
it (Civic 2021: the 1.6 sedan is 'CIVIC 4D ...', the 'CIVIC SEDAN' rows of that year are 1.5
Turbo). When no trim word of the listing matches, the cheapest plausible type is chosen
(conservative: a lower K gives a lower fair value) and a Turkish question asks for the package.
TSB names are normalised with :mod:`kelepir.valuation._text` (never raw substrings: 'STATION'
contains 'AT'); T-Roc / T-Cross / C-HR are single model tokens.

When TSB has no type with the listing's engine in its model year, :func:`lookup_k` never uses
another engine's K: it retries without the variant patterns, then takes the same engine from the
nearest model year (low confidence, model-year question), else returns no K.
"""

from __future__ import annotations

import functools
import logging
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from typing import Any

from pydantic import Field
from rapidfuzz import fuzz

from kelepir.config.schemas import Family, ModelsFile
from kelepir.core.enums import GearboxClass
from kelepir.core.models import KModel, Listing, ModelMatch, Question
from kelepir.db.connection import Database
from kelepir.valuation import tsb as tsb_mod
from kelepir.valuation._text import (
    BODY_TOKENS,
    FUEL_DIESEL,
    FUEL_ELECTRIC,
    FUEL_HYBRID,
    FUEL_LPG,
    FUEL_PETROL,
    GEAR_AUTO,
    NOISE_TOKENS,
    body_of,
    format_tl,
    fuel_class,
    fuel_field_class,
    gear_signal,
    is_displacement,
    is_year,
    normalize_vehicle_text,
    pattern_matches,
    power_value,
    tokens_of,
    vehicle_tokens,
)

log = logging.getLogger(__name__)

# Plausible types whose K differ by more than this make a match 'ambiguous'.
AMBIGUOUS_K_SPREAD = 0.03
MAX_ALTERNATIVES = 5

_CROSS_BODIES = frozenset({"cross", "crosswagon"})
# Generic words ('Otomatik', 'OV') say "some automatic" but name no gearbox type.
_SPECIFIC_GEAR = GEAR_AUTO - {"otomatik", "automatic", "ov"}
_NOT_TRIMS = NOISE_TOKENS | {"etech"}
# Drive train words. TSB names a four-wheel-drive type '... 4x4 ...' (Vitara, C-HR) next to the
# cheaper two-wheel-drive type of the same trim; listings say '4x4', 'AllGrip', '4WD (Sürekli)',
# 'AWD (Elektronik)' (sahibinden 'Çekiş') or 'Önden Çekiş'. The 4x4 words are also NOISE_TOKENS,
# so they never count as trims; the drive stage uses them instead. ('4D' is left out: TSB writes
# it for SEAT 4Drive and for the Civic 4-door sedan.)
_DRIVE_4X4 = frozenset({"4x4", "4wd", "awd", "allgrip", "4motion", "quattro", "xdrive", "4matic", "4drive"})
_DRIVE_2WD = frozenset({"4x2", "2wd", "fwd", "onden", "arkadan"})
# Nearest model year searched when TSB has no type with the listing's engine in its own year
# (e.g. a 2022 Civic 1.6: TSB 2022 lists only 1.5 types; the 1.6 ends in 2021).
NEAREST_YEAR_MAX_DISTANCE = 3
NEAREST_YEAR_MAX_SCORE = 0.5
# Engine family words ('BLUEDCI' vs 'DCI', 'E-TORQ', 'M.JET', 'TCE'); fuel names are not families.
_ENGINE_TOKENS = (FUEL_DIESEL | FUEL_PETROL | FUEL_HYBRID | FUEL_LPG | FUEL_ELECTRIC) - {
    "benzin", "benzinli", "petrol", "dizel", "diesel", "lpg", "otogaz", "elektrik", "electric", "elektrikli",
}  # fmt: skip


class TsbCandidate(KModel):
    brand_code: int
    type_code: int
    type_name: str
    amount: int


class TsbMatch(KModel):
    tsb_key: str
    type_name: str
    k: int
    score: float
    ambiguous: bool = False
    cheapest_plausible: bool = False
    alternatives: list[str] = Field(default_factory=list)
    question: Question | None = None
    # Module-internal extras (defaults keep the contract shape).
    trim_known: bool = True
    body: str | None = None
    considered: int = 0
    notes: list[str] = Field(default_factory=list)
    k_raw: int | None = None  # TSB cell before year smoothing (set by lookup_k when it differs)
    # No candidate had the listing's displacement (another engine's K): lookup_k then looks for
    # the same engine in the nearest model year instead of using it.
    engine_mismatch: bool = False
    k_year: int | None = None  # model year of the TSB cell when it is not the listing's (lookup_k)


def tsb_key(brand_code: int, type_code: int) -> str:
    """Catalog key, e.g. ``tsb_key(122, 1246) == "122-1246"``."""
    return f"{brand_code}-{type_code}"


# =========================================================================== analysis


@dataclass(frozen=True)
class _Cand:
    cand: TsbCandidate
    tokens: tuple[str, ...]
    text: str
    body: str | None
    disp: str | None
    fuel: str | None
    gear: str
    gear_tokens: frozenset[str]
    engine_tokens: frozenset[str]
    powers: frozenset[int]
    trims: frozenset[str]
    head: str | None = None  # model word ('corolla'; joined for a lone first letter: 'xtrail')
    heads: frozenset[str] = frozenset()  # head plus a possible second model word ('MC QASHQAI')
    drive: str | None = None

    @property
    def auto_compatible(self) -> bool:
        return self.gear == "auto" or (self.gear == "none" and self.fuel == "hybrid")


@dataclass(frozen=True)
class _Evidence:
    model_tokens: tuple[str, ...]
    tokens: frozenset[str]
    grams: frozenset[str]
    text: str
    body: str | None
    disp: str | None
    fuel: str | None
    automatic: bool | None
    gear_tokens: frozenset[str]
    engine_tokens: frozenset[str]
    powers: frozenset[int]
    drive: str | None = None

    @property
    def model_head(self) -> str | None:
        return _model_head(self.model_tokens)


def _model_len(tokens: Sequence[str]) -> int:
    """Tokens that name the model: a lone letter joins the next word ('X TRAIL', 'C ELYSEE');
    T-Roc / T-Cross / C-HR are single tokens already (``_text`` aliases)."""
    if len(tokens) >= 2 and len(tokens[0]) == 1 and tokens[0].isalpha():
        return 2
    return 1 if tokens else 0


def _model_head(tokens: Sequence[str]) -> str | None:
    size = _model_len(tokens)
    return "".join(tokens[:size]) if size else None


def _drive_of(tokens: Iterable[str]) -> str | None:
    """'4x4' | '2wd' | None from drive-train words (4x4 wins when both appear)."""
    toks = set(tokens)
    if toks & _DRIVE_4X4:
        return "4x4"
    if toks & _DRIVE_2WD:
        return "2wd"
    return None


def _grams(tokens: Sequence[str], max_n: int = 3) -> frozenset[str]:
    """Tokens plus concatenations of 2-3 adjacent tokens ('dynamic techno' -> 'dynamictechno')."""
    out = set(tokens)
    for n in range(2, max_n + 1):
        for i in range(len(tokens) - n + 1):
            out.add("".join(tokens[i : i + n]))
    return frozenset(out)


def analyze_candidate(cand: TsbCandidate) -> _Cand:
    """Split a TSB type name into model/body/engine/gearbox/power/trim parts."""
    tokens = tuple(vehicle_tokens(cand.type_name))
    disp = next((t for t in tokens if is_displacement(t)), None)
    gear_tokens = frozenset(t for t in tokens if t in GEAR_AUTO)
    powers = frozenset(p for p in (power_value(t) for t in tokens) if p is not None)
    model_len = _model_len(tokens)
    model_part = tokens[:model_len]
    excluded = set(model_part) | set(BODY_TOKENS) | _NOT_TRIMS
    trims = frozenset(
        t
        for t in tokens
        if t not in excluded
        and len(t) >= 2
        and not is_displacement(t)
        and not is_year(t)
        and power_value(t) is None
        and not t.isdigit()
        and fuel_class([t]) is None
        and gear_signal([t]) == "none"
    )
    head = _model_head(tokens)
    # 'MC QASHQAI', 'GRAND VITARA': the model word may be the second token; a joined head
    # ('x'+'trail') replaces its parts, which alone name no model
    heads = {head} if model_len == 2 else set(tokens[:2])
    return _Cand(
        cand=cand,
        tokens=tokens,
        text=" ".join(tokens),
        body=body_of(tokens[max(model_len, 1):]),
        disp=disp,
        fuel=fuel_class(tokens),
        gear=gear_signal(tokens),
        gear_tokens=gear_tokens,
        engine_tokens=frozenset(t for t in tokens if t in _ENGINE_TOKENS),
        powers=powers,
        trims=trims,
        head=head,
        heads=frozenset(h for h in heads if h),
        drive=_drive_of(tokens),
    )


@functools.lru_cache(maxsize=65536)
def _analyze_cached(brand_code: int, type_code: int, type_name: str, amount: int) -> _Cand:
    return analyze_candidate(
        TsbCandidate(brand_code=brand_code, type_code=type_code, type_name=type_name, amount=amount)
    )


def _analyzed(cand: TsbCandidate) -> _Cand:
    """:func:`analyze_candidate`, memoised: the same few hundred TSB rows are analysed for every
    listing and comparable (pure function of the row)."""
    return _analyze_cached(cand.brand_code, cand.type_code, cand.type_name, cand.amount)


def _hint_tokens(match: ModelMatch | None) -> list[str]:
    if match is None:
        return []
    parts = [match.family_key or "", match.variant_key or ""]
    return vehicle_tokens(" ".join(p.replace("_", " ") for p in parts))


def listing_evidence(listing: Listing, match: ModelMatch | None = None) -> _Evidence:
    """What the listing says about body, engine, fuel, gearbox and trim (normalised tokens)."""
    model_text = listing.model or (match.model if match else None) or ""
    model_tokens = tuple(
        t for t in vehicle_tokens(model_text) if t not in NOISE_TOKENS and not is_displacement(t) and not is_year(t)
    )
    detail = tokens_of([listing.model, listing.package_text, listing.engine_text, listing.title])
    tokens = frozenset(detail)
    hints = _hint_tokens(match)

    body = body_of(vehicle_tokens(listing.body)) or body_of(detail) or body_of(hints)

    disp = next((t for t in detail if is_displacement(t)), None)
    if disp is None:
        disp = next((t for t in hints if is_displacement(t)), None)
        if disp is None:
            # variant keys such as 'hybrid_18' / 'mds_16' encode the displacement as two digits
            disp = next((f"{t[0]}.{t[1]}" for t in hints if len(t) == 2 and t.isdigit() and t[0] in "12"), None)

    text_fuel = fuel_class(detail)
    field_fuel = fuel_field_class(listing.fuel)
    hint_fuel = fuel_class(hints)
    if text_fuel in ("hybrid", "diesel", "electric"):
        fuel = text_fuel
    elif hint_fuel == "hybrid" and field_fuel in (None, "petrol"):
        # Otokoç/Toyota write 'Benzin' for factory hybrids ('1.8 Dream'); the matched hybrid family
        # (models.yaml engine tokens) is the stronger signal, else a 1.6 petrol type would be chosen.
        fuel = "hybrid"
    else:
        fuel = field_fuel or text_fuel or hint_fuel

    gear_words = tokens_of([listing.package_text, listing.engine_text, listing.title, listing.gearbox_raw])
    gear_tokens = frozenset(t for t in gear_words if t in _SPECIFIC_GEAR)
    automatic: bool | None
    if listing.gearbox_class.is_real_automatic:
        automatic = True
    elif listing.gearbox_class in (GearboxClass.MANUAL, GearboxClass.AMT):
        automatic = False
    elif gear_tokens or "otomatik" in gear_words:
        automatic = True
    elif match is not None and match.gearbox_options and all(g.is_real_automatic for g in match.gearbox_options):
        automatic = True
    else:
        automatic = None

    # Power only from the version/engine fields: titles carry km ('150 BİN KM') and prices.
    version_words = tokens_of([listing.model, listing.package_text, listing.engine_text])
    powers = frozenset(p for p in (power_value(t) for t in version_words) if p is not None)
    drive_field = listing.extra.get("drive") if isinstance(listing.extra, dict) else None
    drive = _drive_of([*detail, *vehicle_tokens(drive_field if isinstance(drive_field, str) else None)])
    return _Evidence(
        model_tokens=model_tokens,
        tokens=tokens,
        grams=_grams(detail),
        text=" ".join(detail),
        body=body,
        disp=disp,
        fuel=fuel,
        automatic=automatic,
        gear_tokens=gear_tokens,
        engine_tokens=frozenset(t for t in detail if t in _ENGINE_TOKENS),
        powers=powers,
        drive=drive,
    )


# =========================================================================== stages


def _filter_model(cands: list[_Cand], ev: _Evidence) -> list[_Cand]:
    """Types of the listing's model. The model word may be the second TSB token ('MC QASHQAI');
    a lone first letter joins the next word on both sides ('X TRAIL'), and T-Roc / T-Cross are
    single tokens (``_text`` aliases), so 'T-Roc' never takes a 'T-CROSS' type."""
    if not ev.model_tokens:
        # No model field: accept types whose model word appears in the title/version text.
        return [c for c in cands if c.head is not None and c.head in ev.grams]
    primary = ev.model_head
    return [c for c in cands if primary in c.heads]


def _keeps_engine(subset: Sequence[_Cand], pool: Sequence[_Cand], ev: _Evidence) -> bool:
    """A narrowing step may not drop every type of the listing's displacement while the pool
    still has one (Civic 2021: the 1.6 sedan is 'CIVIC 4D ... 1.6 125' without a body word,
    the 'CIVIC SEDAN' rows of that year are 1.5 Turbo types)."""
    if ev.disp is None or any(c.disp == ev.disp for c in subset):
        return True
    return not any(c.disp == ev.disp for c in pool)


def _filter_body(cands: list[_Cand], ev: _Evidence) -> list[_Cand]:
    """Body first (spec 6.5). Unknown body -> the model's unlabelled base body (Corolla sedan,
    Clio 5) when such types exist; Cross is always named in listings and TSB names."""
    lb = ev.body
    if lb is None:
        pool = [c for c in cands if c.body not in _CROSS_BODIES] or cands
        unlabelled = [c for c in pool if c.body is None]
        return unlabelled if unlabelled and _keeps_engine(unlabelled, pool, ev) else pool
    pool = [c for c in cands if c.body is None or c.body == lb] or cands
    if lb != "hb":  # Clio 5 rows carry no HB token while Clio 4 rows say 'CLIO HB'
        explicit = [c for c in pool if c.body == lb]
        if explicit and _keeps_engine(explicit, pool, ev):
            pool = explicit
    if lb not in _CROSS_BODIES:
        pool = [c for c in pool if c.body not in _CROSS_BODIES] or pool
    return pool


def _filter_drive(cands: list[_Cand], ev: _Evidence) -> list[_Cand]:
    """'4x4' / 'AllGrip' / '4WD' -> the 4x4 types; an explicit two-wheel drive -> the others.
    Without a drive word nothing changes (the cheapest plausible type is usually the 4x2)."""
    if ev.drive == "4x4":
        return [c for c in cands if c.drive == "4x4"] or cands
    if ev.drive == "2wd":
        return [c for c in cands if c.drive != "4x4"] or cands
    return cands


def _filter_fuel(cands: list[_Cand], ev: _Evidence) -> list[_Cand]:
    lf = ev.fuel
    if lf == "electric":
        return [c for c in cands if c.fuel == "electric"] or cands
    pool = [c for c in cands if c.fuel != "electric"]
    if lf == "hybrid":
        pool = [c for c in pool if c.fuel != "diesel"]
        pool = [c for c in pool if c.fuel == "hybrid"] or pool
    elif lf == "diesel":
        pool = [c for c in pool if c.fuel in ("diesel", None)]
        pool = [c for c in pool if c.fuel == "diesel"] or pool
    elif lf in ("petrol", "lpg"):
        pool = [c for c in pool if c.fuel != "diesel"]
        pool = [c for c in pool if c.fuel != "hybrid"] or pool
    return pool


def _filter_displacement(cands: list[_Cand], ev: _Evidence) -> tuple[list[_Cand], bool]:
    """Returns (plausible, mismatch) - mismatch when no type has the listing's displacement."""
    if ev.disp is None:
        return cands, False
    exact = [c for c in cands if c.disp == ev.disp]
    if exact:
        return exact, False
    unlabelled = [c for c in cands if c.disp is None]
    if unlabelled:
        return unlabelled, False
    return cands, True


def _filter_gearbox(cands: list[_Cand], ev: _Evidence) -> tuple[list[_Cand], bool]:
    """Returns (plausible, fallback) - fallback when the listing is automatic but TSB has no
    automatic type for that year (e.g. 2021 Egea: only '1.6 M.JET 130 E6D' manual rows)."""
    pool = cands
    fallback = False
    if ev.automatic is True:
        auto = [c for c in pool if c.auto_compatible]
        if auto:
            pool = auto
        else:
            pool = [c for c in pool if c.gear != "amt"] or pool
            fallback = True
    elif ev.automatic is False:
        pool = [c for c in pool if c.gear != "auto"] or pool
    if ev.gear_tokens:
        same = [c for c in pool if c.gear_tokens & ev.gear_tokens]
        if same:
            pool = same
    return pool, fallback


def _filter_engine(cands: list[_Cand], ev: _Evidence) -> list[_Cand]:
    """Prefer the listing's engine family ('Blue dCi' -> BLUEDCI rows, not DCI rows)."""
    if not ev.engine_tokens:
        return cands
    return [c for c in cands if c.engine_tokens & ev.engine_tokens] or cands


def _filter_power(cands: list[_Cand], ev: _Evidence) -> list[_Cand]:
    if not ev.powers:
        return cands
    return [c for c in cands if c.powers & ev.powers] or cands


def _trim_hit(trim: str, ev: _Evidence) -> bool:
    """Trim word present in the listing (also as part of adjacent words written together:
    TSB 'DYNAMICTECHNO' vs listing 'Dynamic Techno', or listing 'DreamXPack' vs 'DREAM X-PACK')."""
    if trim in ev.grams:
        return True
    if len(trim) < 4:
        return False
    return any(len(tok) >= len(trim) + 3 and (tok.startswith(trim) or tok.endswith(trim)) for tok in ev.tokens)


def _trim_overlap(c: _Cand, ev: _Evidence) -> int:
    return sum(1 for t in c.trims if _trim_hit(t, ev))


def _unmatched_trims(c: _Cand, ev: _Evidence) -> int:
    return len(c.trims) - _trim_overlap(c, ev)


def _similarity(c: _Cand, ev: _Evidence) -> float:
    return fuzz.token_set_ratio(ev.text, c.text) / 100.0


def filter_by_patterns(
    candidates: Sequence[TsbCandidate],
    patterns: Sequence[str],
    *,
    exclude: Sequence[str] = (),
) -> list[TsbCandidate]:
    """Candidates whose type name matches any ``models.yaml: tsb_type_patterns`` entry and none of
    ``exclude`` (regular expressions on the folded type name, or token sequences with ``*`` = any
    tokens; see ``_text.pattern_matches``)."""
    out = []
    for cand in candidates:
        tokens = vehicle_tokens(cand.type_name)
        if patterns and not any(pattern_matches(p, tokens, text=cand.type_name) for p in patterns):
            continue
        if any(pattern_matches(p, tokens, text=cand.type_name) for p in exclude):
            continue
        out.append(cand)
    return out


def _describe(c: _Cand) -> str:
    return f"{tsb_key(c.cand.brand_code, c.cand.type_code)} {c.cand.type_name} ({format_tl(c.cand.amount)} TL)"


def _trim_examples(group: Iterable[_Cand], limit: int = 4) -> list[str]:
    seen: list[str] = []
    for c in sorted(group, key=lambda x: x.cand.amount):
        label = " ".join(t for t in c.tokens if t in c.trims).upper()
        if label and label not in seen:
            seen.append(label)
        if len(seen) >= limit:
            break
    return seen


def match_listing_to_tsb(
    listing: Listing,
    candidates: Sequence[TsbCandidate],
    *,
    match: ModelMatch | None = None,
    patterns: Sequence[str] | None = None,
    exclude_patterns: Sequence[str] = (),
) -> TsbMatch | None:
    """Pick the best TSB type for the listing (fuzzy on version/package text + gearbox tokens).

    ``candidates`` are the TSB types of the listing's brand codes and model year
    (:func:`candidates_for`). ``patterns`` (``models.yaml`` variant ``tsb_type_patterns``)
    pre-filter the candidates when given. Returns ``None`` when no type of the listing's model
    is among the candidates.
    """
    notes: list[str] = []
    usable = [c for c in candidates if c.amount > 0]
    if patterns or exclude_patterns:
        narrowed = filter_by_patterns(usable, patterns or (), exclude=exclude_patterns)
        if narrowed:
            usable = narrowed
        else:
            notes.append("models.yaml TSB kalıplarına uyan tip yok; tüm tipler denendi")
    ev = listing_evidence(listing, match)
    pool = _filter_model([_analyzed(c) for c in usable], ev)
    if not pool:
        return None
    considered = len(pool)
    pool = _filter_body(pool, ev)
    pool = _filter_fuel(pool, ev)
    pool, disp_mismatch = _filter_displacement(pool, ev)
    pool, gear_fallback = _filter_gearbox(pool, ev)
    pool = _filter_engine(pool, ev)
    pool = _filter_power(pool, ev)
    pool = _filter_drive(pool, ev)
    if not pool:
        return None

    best_overlap = max(_trim_overlap(c, ev) for c in pool)
    if best_overlap > 0:
        group = [c for c in pool if _trim_overlap(c, ev) == best_overlap]
        fewest = min(_unmatched_trims(c, ev) for c in group)
        group = [c for c in group if _unmatched_trims(c, ev) == fewest]
        trim_known = True
    else:
        group = pool
        trim_known = False
    if ev.body is not None:
        group = [c for c in group if c.body == ev.body] or group
    body_ambiguous = ev.body is None and len({c.body for c in group}) > 1

    chosen = min(group, key=lambda c: c.cand.amount)
    amounts = [c.cand.amount for c in group]
    spread = (max(amounts) - min(amounts)) / min(amounts) if len(amounts) > 1 else 0.0
    cheapest = not trim_known and len(group) > 1
    ambiguous = body_ambiguous or (len(group) > 1 and spread > AMBIGUOUS_K_SPREAD)
    alternatives = [_describe(c) for c in sorted(group, key=lambda c: c.cand.amount) if c is not chosen]

    question: Question | None = None
    if gear_fallback:
        notes.append("TSB'de bu model yılı için otomatik tip yok")
        question = Question(
            code="tsb_model_yili",
            text="TSB kasko listesinde bu model yılı için otomatik tip yok. Model yılı ve ilk tescil yılı nedir?",
            priority=40,
        )
    elif body_ambiguous:
        notes.append("Kasa tipi belirsiz: en ucuz uygun TSB tipi esas alındı")
        question = Question(
            code="tsb_kasa_tipi",
            text="Kasa tipi nedir (sedan / hatchback / station wagon)? Kasko değeri kasa tipine göre değişiyor.",
            priority=55,
        )
    elif cheapest and spread > AMBIGUOUS_K_SPREAD:
        examples = _trim_examples(group)
        notes.append("Donanım paketi belirsiz: en ucuz uygun TSB tipi esas alındı")
        question = Question(
            code="tsb_paket",
            text=(
                f"Donanım paketi nedir ({' / '.join(examples)})? Kasko değeri pakete göre değişiyor; "
                f"şimdilik en ucuz paket esas alındı."
            ),
            priority=60,
        )
    if disp_mismatch:
        notes.append(f"TSB'de {ev.disp} motor hacimli tip bulunamadı")

    score = 0.45
    if ev.disp and chosen.disp == ev.disp:
        score += 0.15
    if ev.fuel and chosen.fuel == ev.fuel:
        score += 0.10
    if ev.gear_tokens and chosen.gear_tokens & ev.gear_tokens:
        score += 0.10
    elif ev.automatic and chosen.auto_compatible:
        score += 0.05
    if trim_known and chosen.trims:
        score += 0.15 * min(1.0, best_overlap / len(chosen.trims))
    if ev.body is not None and chosen.body == ev.body:
        score += 0.05
    score += 0.05 * _similarity(chosen, ev)
    if not trim_known:
        score -= 0.10
    if body_ambiguous:
        score -= 0.10
    if gear_fallback or disp_mismatch:
        score -= 0.15
    notes.insert(0, f"TSB tipi: {chosen.cand.type_name} ({tsb_key(chosen.cand.brand_code, chosen.cand.type_code)})")

    return TsbMatch(
        tsb_key=tsb_key(chosen.cand.brand_code, chosen.cand.type_code),
        type_name=chosen.cand.type_name,
        k=chosen.cand.amount,
        score=round(max(0.0, min(1.0, score)), 3),
        ambiguous=ambiguous,
        cheapest_plausible=cheapest,
        alternatives=alternatives[:MAX_ALTERNATIVES],
        question=question,
        trim_known=trim_known,
        body=chosen.body or ev.body,
        considered=considered,
        notes=notes,
        engine_mismatch=disp_mismatch,
    )


# =========================================================================== database


async def candidates_for(
    db: Database,
    brand_codes: Sequence[int],
    model_year: int,
    *,
    rev: str | None = None,
) -> list[TsbCandidate]:
    """TSB types of the given brands with a value in ``model_year`` (newest revision)."""
    if not brand_codes:
        return []
    the_rev = rev or await tsb_mod.latest_rev(db)
    if the_rev is None:
        return []
    placeholders = ", ".join("?" for _ in brand_codes)
    rows = await db.fetchall(
        "SELECT brand_code, type_code, type_name, amount FROM tsb_value "
        f"WHERE file_rev = ? AND model_year = ? AND brand_code IN ({placeholders}) "
        "ORDER BY brand_code, type_code",
        [the_rev, model_year, *(int(b) for b in brand_codes)],
    )
    return [TsbCandidate(**r) for r in rows if r["amount"] and r["amount"] > 0]


async def lookup_k(
    db: Database,
    listing: Listing,
    *,
    brand_codes: Sequence[int] | None = None,
    match: ModelMatch | None = None,
    patterns: Sequence[str] | None = None,
    smooth: bool = True,
) -> TsbMatch | None:
    """Convenience for the pipeline: brand codes (given, e.g. ``family.tsb_brand_codes``, or
    looked up from the make) -> :func:`candidates_for` -> :func:`match_listing_to_tsb`, then the
    chosen cell is checked against the type's neighbouring model years (``tsb.smooth_k``)."""
    if listing.model_year is None:
        return None
    codes = list(brand_codes or [])
    if not codes:
        codes = await tsb_mod.brand_codes_for_make(db, listing.make or (match.make if match else None))
    if not codes:
        return None
    candidates = await candidates_for(db, codes, listing.model_year)
    result = match_listing_to_tsb(listing, candidates, match=match, patterns=patterns)
    if result is not None and result.engine_mismatch:
        result = await _same_engine_elsewhere(db, listing, codes, candidates, match=match, patterns=patterns)
    if result is None or not smooth:
        return result
    year = result.k_year or listing.model_year
    brand_code, type_code = (int(p) for p in result.tsb_key.split("-"))
    series = await tsb_mod.k_series(db, brand_code, type_code)
    series[year] = result.k
    smoothed, changed = tsb_mod.smooth_k(series, year)
    if not changed or smoothed is None:
        return result
    note = (f"TSB değeri komşu model yıllarına göre aykırı: {format_tl(result.k)} TL yerine "
            f"{format_tl(smoothed)} TL kullanıldı")
    return result.model_copy(update={"k": smoothed, "k_raw": result.k, "notes": [*result.notes, note]})


async def _same_engine_elsewhere(
    db: Database,
    listing: Listing,
    codes: Sequence[int],
    candidates: Sequence[TsbCandidate],
    *,
    match: ModelMatch | None,
    patterns: Sequence[str] | None,
) -> TsbMatch | None:
    """TSB has no type with the listing's engine (displacement) in its model year.

    Another engine's K would price the car wrongly (a 2021 Civic 1.6 must not take the 1.5 Turbo
    type), so: first the same year without the variant patterns (they may name another engine),
    then the same engine in the nearest model year (+-1..3, the older year first: a lower,
    conservative K) with low confidence, a note and a model-year question. ``None`` when TSB never
    lists that engine near the year (no K is better than a wrong one: comps or a question decide).
    """
    year0 = listing.model_year
    if year0 is None:
        return None
    if patterns:
        same_year = match_listing_to_tsb(listing, candidates, match=match)
        if same_year is not None and not same_year.engine_mismatch:
            note = ("models.yaml TSB kalıpları ilandaki motoru kapsamıyor; "
                    "aynı model yılının tüm tipleri denendi")
            return same_year.model_copy(update={"notes": [*same_year.notes, note]})
    disp = listing_evidence(listing, match).disp or "?"
    for distance in range(1, NEAREST_YEAR_MAX_DISTANCE + 1):
        for year in (year0 - distance, year0 + distance):
            found = match_listing_to_tsb(listing, await candidates_for(db, codes, year), match=match)
            if found is None or found.engine_mismatch:
                continue
            note = (f"TSB'de {year0} model yılı için {disp} motorlu tip yok; en yakın model yılı {year} "
                    f"({found.type_name}, {format_tl(found.k)} TL) esas alındı — fiyat güveni düşük")
            question = Question(
                code="tsb_model_yili",
                text=(f"TSB kasko listesinde {year0} model yılı için {disp} motorlu tip yok; "
                      f"{year} değeri esas alındı. Model yılı ve ilk tescil yılı nedir?"),
                priority=40,
            )
            return found.model_copy(update={
                "k_year": year,
                "ambiguous": True,
                "score": round(min(found.score, NEAREST_YEAR_MAX_SCORE), 3),
                "question": question,
                "notes": [*found.notes, note],
            })
    log.info("TSB has no %s type near model year %s for listing %s; no K used", disp, year0, listing.id)
    return None


async def variant_availability(
    db: Database,
    catalog: ModelsFile,
    *,
    rev: str | None = None,
) -> dict[str, set[int]]:
    """``{"<family_key>.<variant_key>": {model years}}`` for variants with ``tsb_type_patterns``
    (spec 5.6: a variant existed in a model year when a matching TSB type has a value)."""
    the_rev = rev or await tsb_mod.latest_rev(db)
    if the_rev is None:
        return {}
    out: dict[str, set[int]] = {}
    # type name -> model years, per brand-code set (families of one make share the same rows)
    names_cache: dict[tuple[int, ...], dict[str, set[int]]] = {}
    token_cache: dict[str, list[str]] = {}
    for family in catalog.families:
        if not family.tsb_brand_codes or not any(v.tsb_type_patterns for v in family.variants):
            continue
        codes = tuple(sorted(family.tsb_brand_codes))
        if codes not in names_cache:
            placeholders = ", ".join("?" for _ in codes)
            rows = await db.fetchall(
                f"SELECT type_name, model_year FROM tsb_value WHERE file_rev = ? AND brand_code IN ({placeholders})",
                [the_rev, *codes],
            )
            years_by_name: dict[str, set[int]] = {}
            for r in rows:
                years_by_name.setdefault(r["type_name"], set()).add(int(r["model_year"]))
            names_cache[codes] = years_by_name
        for variant in family.variants:
            if not variant.tsb_type_patterns:
                continue
            years: set[int] = set()
            for name, name_years in names_cache[codes].items():
                tokens = token_cache.setdefault(name, vehicle_tokens(name))
                if any(pattern_matches(p, tokens, text=name) for p in variant.tsb_type_patterns):
                    years |= name_years
            out[f"{family.key}.{variant.key}"] = years
    return out


class TsbKeyResolver:
    """TSB type key for stored listings that have none (comparables, spec 6.5 comps).

    The pipeline stores ``listing.tsb_key`` only for listings it evaluates and that pass F1-F4
    (never for first-crawl baseline rows), so most corporate-inventory comps (asks outside the
    price band: 1002 of 1368 rows in the 2026-11-29 snapshot) had no K and were dropped from the
    fair value. This runs the listing matcher on the
    comp's own text: the family's TSB brand codes and the union of its variants' patterns when
    the catalog is given, else the make's brand codes. Brand codes, candidates and results are
    cached for one batch (one ``load_comps`` call).
    """

    def __init__(self, db: Database, *, catalog: ModelsFile | None = None) -> None:
        self._db = db
        self._catalog = catalog
        self._codes: dict[tuple[str | None, str | None], list[int]] = {}
        self._cands: dict[tuple[tuple[int, ...], int], list[TsbCandidate]] = {}
        self._results: dict[tuple[Any, ...], str | None] = {}

    def _family(self, family_key: str | None) -> Family | None:
        if self._catalog is None or not family_key:
            return None
        return self._catalog.family(family_key)

    async def _brand_codes(self, listing: Listing, family: Family | None) -> list[int]:
        if family is not None and family.tsb_brand_codes:
            return list(family.tsb_brand_codes)
        key = (listing.family_key, listing.make)
        if key not in self._codes:
            self._codes[key] = await tsb_mod.brand_codes_for_make(self._db, listing.make)
        return self._codes[key]

    async def _candidates(self, codes: Sequence[int], model_year: int) -> list[TsbCandidate]:
        key = (tuple(sorted(codes)), model_year)
        if key not in self._cands:
            self._cands[key] = await candidates_for(self._db, codes, model_year)
        return self._cands[key]

    async def tsb_key(self, listing: Listing) -> str | None:
        """Best TSB type key for the listing's own text, or ``None`` (no model year / no match)."""
        if listing.model_year is None:
            return None
        signature = (
            listing.family_key, listing.make, listing.model, listing.body, listing.package_text,
            listing.engine_text, listing.title, listing.fuel, listing.gearbox_raw, listing.gearbox_class,
            listing.model_year,
        )
        if signature in self._results:
            return self._results[signature]
        family = self._family(listing.family_key)
        key: str | None = None
        codes = await self._brand_codes(listing, family)
        if codes:
            candidates = await self._candidates(codes, listing.model_year)
            patterns = [p for v in family.variants for p in v.tsb_type_patterns] if family is not None else []
            hint = (
                ModelMatch(family_key=listing.family_key, make=listing.make, model=listing.model)
                if listing.family_key
                else None
            )
            result = match_listing_to_tsb(listing, candidates, match=hint, patterns=patterns or None)
            if result is not None and result.engine_mismatch and patterns:
                result = match_listing_to_tsb(listing, candidates, match=hint)  # patterns of another engine
            # A comp whose engine TSB does not list in its year gets no K (skipped), never another
            # engine's K (a 1.3 Multijet comp priced with the 1.6 DCT K would pull the market down).
            key = result.tsb_key if result is not None and not result.engine_mismatch else None
        self._results[signature] = key
        return key


def describe_candidate(cand: TsbCandidate) -> str:
    """Normalised view of a type name (debugging / panel): '144-1282 corolla 1.8 hybrid dream ecvt'."""
    return f"{tsb_key(cand.brand_code, cand.type_code)} {normalize_vehicle_text(cand.type_name)}"
