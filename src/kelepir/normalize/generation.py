"""models.yaml matching: family, variant, generation, tier, X and data errors (spec 5.6, F1).

Owner: A (normalize). Policy (spec 5.6): variant x model-year availability from TSB (a type code
with a value in that year existed); generation needs >= 2 agreeing signals (model year, TSB
type/package names, km/year plausibility, photo cues); a +-1 year mismatch -> 'yıl teyit' flag
(never a silent drop); if the generation decision changes tier or X status -> no ALINIR until
confirmed (flag). Known traps: 2021 automatic Egea; Egea 1.3 Multijet automatic; Clio 6 vs 5;
Megane 3 vs 4 in 2016; Corolla E170 vs E210 1.6 MDS in 2019. Not listed -> ``unlisted_tier``
(P4). X: excluded brands, problem engines/gearboxes (models.yaml ``x``).

Signals only count when they *discriminate*: the model year counts for a family when no other
generation of the same model covers that year; engine/gearbox/body count when the alternatives
(other generations, or X entries matching the same tokens in any year) do not fit them too.
'CLIO 1.2 TCE EDC 2025' therefore has a single signal (the year; the engine and EDC also fit the
excluded Clio 4 1.2 TCe EDC) and needs confirmation before ALINIR; a plausible km for the stated
year adds the second signal.

Flags (``ModelMatch.flags``) with ``severity=F2`` block ALINIR until confirmed (codes:
``yil_teyit``, ``generation_unconfirmed``, ``km_year_implausible``, ``year_inconsistent``);
data errors never fail F1 (docs/contracts.md 5.3).
"""

from __future__ import annotations

import re
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field

from pydantic import Field

from kelepir.config.schemas import Family, ImpossibleCombo, ModelsFile, Variant, XEntry
from kelepir.core.enums import Confidence, FilterStep, GearboxClass, Severity, Tier
from kelepir.core.models import KModel, Listing, ModelMatch, Question, Reason
from kelepir.core.timeutil import now
from kelepir.normalize.phrases import Stream, compact_pattern, find_compact, make_stream
from kelepir.normalize.text import compact, fold

AvailabilityFn = Callable[[str, str | None, int], bool | None]
"""``(family_key, variant_key, model_year) -> True/False/None`` (None = no TSB data); injected by
the caller (pipeline) from the TSB archive (valuation layer)."""

YEAR_QUESTION = Question(
    code="model_year", text="Model yılı ve ilk tescil yılı nedir? (ruhsattaki bilgiler)", priority=30
)
BODY_QUESTION = Question(code="body_type", text="Kasa tipi nedir? (sedan / hatchback / station wagon)", priority=35)
VARIANT_QUESTION = Question(
    code="variant", text="Motor ve paket tam olarak nedir? (ör. 1.6 Vision Multidrive S)", priority=35
)
KM_PER_YEAR_HIGH = 60_000
"""Above this the stated model year is doubtful (docs/research/tramer_legal_scams.json km notes)."""
KM_PER_YEAR_PLAUSIBLE = 40_000

_BODY_WORDS = frozenset(
    {"sedan", "hb", "hatchback", "hatch", "sw", "tourer", "ts", "grandtour", "station", "wagon", "sport", "cabrio",
     "coupe", "cc", "kombi", "5", "3", "kapi"}
)


# --------------------------------------------------------------------------- small helpers


def _same(a: str | None, b: str | None) -> bool:
    return bool(a) and bool(b) and compact(a) == compact(b)  # type: ignore[arg-type]


def _streams(texts: Sequence[str | None]) -> list[Stream]:
    return [make_stream(t) for t in texts if t and t.strip()]


def _present(streams: Sequence[Stream], words: Sequence[str]) -> list[str]:
    """Configured ``words`` found as whole (compact) tokens in the streams."""
    patterns = [p for p in (compact_pattern(w) for w in words if w and w.strip()) if p is not None]
    if not patterns:
        return []
    found: list[str] = []
    for stream in streams:
        for pattern, _i, _j in find_compact(stream, patterns):
            if pattern.label not in found:
                found.append(pattern.label)
    return found


def _listing_texts(listing: Listing) -> list[str | None]:
    """Texts used for model/engine tokens: never the free description."""
    return [listing.title, listing.model, listing.package_text, listing.engine_text]


def _name_tokens(name: str) -> list[str]:
    return [t.norm for t in make_stream(name).toks]


def _name_in_tokens(tokens: Sequence[str], name: str) -> bool:
    """Model name as whole tokens, followed by nothing, a number or a body word
    ('Corolla 1.6' yes, 'Corolla Cross' no)."""
    wanted = _name_tokens(name)
    if not wanted:
        return False
    size = len(wanted)
    for i in range(len(tokens) - size + 1):
        if tokens[i : i + size] != wanted:
            continue
        nxt = tokens[i + size] if i + size < len(tokens) else None
        if nxt is None or nxt[0].isdigit() or nxt in _BODY_WORDS:
            return True
    return False


def _model_names(family: Family) -> list[str]:
    return [family.model, *family.model_aliases]


def _model_matches(listing: Listing, family: Family, title_stream: Stream | None) -> bool:
    return _names_match(listing, _model_names(family), title_stream)


def _names_match(listing: Listing, names: Sequence[str], title_stream: Stream | None) -> bool:
    """The listing's model (or, without one, its title) names one of ``names``."""
    if listing.model and listing.model.strip():
        if any(_same(listing.model, n) for n in names):
            return True
        model_tokens = _name_tokens(listing.model)
        return any(_name_in_tokens(model_tokens, n) for n in names)
    if title_stream is None:
        return False
    tokens = [t.norm for t in title_stream.toks]
    return any(_name_in_tokens(tokens, n) for n in names)


def _infer_make(listing: Listing, catalog: ModelsFile) -> str | None:
    if listing.make and listing.make.strip():
        return listing.make.strip()
    if not listing.title:
        return None
    stream = make_stream(listing.title)
    makes = list(dict.fromkeys([f.make for f in catalog.families] + list(catalog.x.brands)))
    found = _present([stream], makes)
    return found[0] if found else None


def identity_from_text(text: str | None, catalog: ModelsFile) -> tuple[str | None, str | None]:
    """``(make, model)`` named by a short car text, e.g. the words of a marketplace URL slug
    ('toyota corolla 1.8 hybrid flame x pack'): the first catalogue make (or X brand) found as
    whole tokens, then the longest model name (family model or alias) of that make found with the
    same rule as titles ('Corolla 1.6' yes, 'Corolla Cross' no). ``(None, None)`` without a make;
    the model stays None when no listed model of that make is named (verifier, round 2c)."""
    if not text or not text.strip():
        return None, None
    stream = make_stream(text)
    makes = list(dict.fromkeys([f.make for f in catalog.families] + list(catalog.x.brands)))
    found = _present([stream], makes)
    if not found:
        return None, None
    make = found[0]
    tokens = [t.norm for t in stream.toks]
    names = sorted({n for f in catalog.families if _same(f.make, make) for n in _model_names(f) if n},
                   key=lambda n: (-len(_name_tokens(n)), n))
    model = next((n for n in names if _name_in_tokens(tokens, n)), None)
    return make, model


def _body_matches(body: str | None, family_or_variant_bodies: Sequence[str]) -> bool | None:
    """True/False when both sides are known, None otherwise."""
    if not body or not body.strip() or not family_or_variant_bodies:
        return None
    return bool(_present([make_stream(body)], family_or_variant_bodies))


def _fuel_matches(fuel: str | None, fuels: Sequence[str]) -> bool | None:
    if not fuel or not fuel.strip() or not fuels:
        return None
    return bool(_present([make_stream(fuel)], fuels))


def _claims_automatic(listing: Listing) -> bool:
    if listing.gearbox_class.is_real_automatic or listing.gearbox_class is GearboxClass.AMT:
        return True
    raw = fold(listing.gearbox_raw or "")
    return "otomatik" in raw or "automatic" in raw


def _current_year(current_year: int | None) -> int:
    return current_year if current_year is not None else now().year


# --------------------------------------------------------------------------- years


class YearCheck(KModel):
    """Model year vs first registration year, km/year plausibility (spec 5.6)."""

    model_year: int | None = None
    first_reg_year: int | None = None
    candidate_years: list[int] = Field(default_factory=list)
    km_per_year: float | None = None
    km_plausible: bool | None = None
    flags: list[Reason] = Field(default_factory=list)
    questions: list[Question] = Field(default_factory=list)


def check_years(
    model_year: int | None,
    first_reg_year: int | None,
    *,
    km: int | None = None,
    current_year: int | None = None,
) -> YearCheck:
    """Separate model year and first registration year; flag doubtful years (never drop).

    ``candidate_years`` lists the model years valuation should try: the stated year and, when
    the first registration year is unknown (it may have been typed as the model year), also
    ``model_year - 1`` (spec 5.6: 're-run valuation with model_year-1').
    """
    year_now = _current_year(current_year)
    check = YearCheck(model_year=model_year, first_reg_year=first_reg_year)
    if model_year is None:
        check.questions.append(YEAR_QUESTION)
        return check
    if model_year > year_now + 1:
        check.flags.append(
            Reason(code="year_inconsistent", message=f"Model yılı {model_year} ileri bir tarih (yazım hatası?)",
                   severity=Severity.F2, step=FilterStep.F5)
        )
        check.questions.append(YEAR_QUESTION)
    if first_reg_year is None:
        check.candidate_years = [model_year, model_year - 1]
    else:
        check.candidate_years = [model_year]
        if first_reg_year < model_year - 1:
            check.flags.append(
                Reason(code="year_inconsistent",
                       message=f"İlk tescil ({first_reg_year}) model yılından ({model_year}) önce görünüyor",
                       severity=Severity.F2, step=FilterStep.F5)
            )
            check.questions.append(YEAR_QUESTION)
        elif first_reg_year > model_year + 1:
            check.flags.append(
                Reason(code="late_registration",
                       message=f"Geç tescil: model {model_year}, ilk tescil {first_reg_year} (stok/ithal araç olabilir)",
                       severity=Severity.F1, step=FilterStep.F5)
            )
    if km is not None and km > 0:
        age = max(year_now - model_year + 0.5, 0.5)
        per_year = km / age
        check.km_per_year = round(per_year)
        check.km_plausible = per_year <= KM_PER_YEAR_PLAUSIBLE
        if per_year > KM_PER_YEAR_HIGH:
            check.flags.append(
                Reason(code="km_year_implausible",
                       message=f"{model_year} model için {km:,} km çok yüksek; model yılı yanlış olabilir".replace(",", "."),
                       severity=Severity.F2, step=FilterStep.F5)
            )
            check.questions.append(YEAR_QUESTION)
    return check


def variant_available(
    family_key: str,
    variant_key: str | None,
    model_year: int | None,
    *,
    availability: AvailabilityFn | None = None,
    tsb_years: Mapping[str, set[int]] | None = None,
    tsb_key: str | None = None,
) -> bool | None:
    """Did this variant exist in this model year? (TSB has a value for the type that year.)

    Uses ``tsb_years[tsb_key]`` when the listing's TSB key is known (re-evaluation), else the
    injected ``availability`` callable; ``None`` when neither knows.
    """
    if model_year is None:
        return None
    if tsb_years is not None and tsb_key and tsb_key in tsb_years:
        return model_year in tsb_years[tsb_key]
    if availability is not None:
        return availability(family_key, variant_key, model_year)
    return None


# --------------------------------------------------------------------------- X and data errors


def _entry_matches(
    entry: XEntry | ImpossibleCombo,
    listing: Listing,
    make: str | None,
    streams: Sequence[Stream],
    title_stream: Stream | None,
    *,
    ignore_years: bool = False,
) -> bool:
    fuel_rule = entry.fuel if isinstance(entry, XEntry) else []
    if not (entry.makes or entry.models or entry.tokens or fuel_rule or entry.gearbox_classes):
        return False  # a years-only entry would match everything
    if entry.makes and not any(_same(make, m) for m in entry.makes):
        return False
    if entry.models and not _names_match(listing, entry.models, title_stream):
        return False
    if entry.tokens and not _present(streams, entry.tokens):
        return False
    if not ignore_years and not entry.years.is_open and not entry.years.contains(listing.model_year):
        return False
    if isinstance(entry, XEntry) and entry.fuel and _fuel_matches(listing.fuel, entry.fuel) is not True:
        return False
    if entry.gearbox_classes and listing.gearbox_class not in entry.gearbox_classes:
        return False
    return not (isinstance(entry, ImpossibleCombo) and entry.automatic and not _claims_automatic(listing))


def _x_entries(catalog: ModelsFile) -> list[XEntry]:
    return [*catalog.x.engines, *catalog.x.gearboxes, *catalog.x.models]


def _title_stream(listing: Listing) -> Stream | None:
    return make_stream(listing.title) if listing.title and listing.title.strip() else None


# Why an excluded brand is excluded, per models.yaml ``extensions.brand_groups`` (the single
# ``x.brand_reason`` text said 'premium' for Chery/Togg too; golden triage).
BRAND_GROUP_REASONS: dict[str, str] = {
    "premium": "premium marka (parça ve bakım pahalı)",
    "low_liquidity_or_niche": "az satılan / niş marka (ikinci elde alıcısı az, parça zor)",
    "new_uncertain_resale": "yeni marka (ikinci el değeri ve servis/parça ağı belirsiz)",
}


def brand_reason(make: str | None, catalog: ModelsFile) -> str:
    """Turkish reason for an excluded brand: its brand group's text, else ``x.brand_reason``."""
    groups = catalog.extensions.get("brand_groups") if isinstance(catalog.extensions, Mapping) else None
    if make and isinstance(groups, Mapping):
        for group, brands in groups.items():
            if isinstance(brands, (list, tuple)) and any(_same(make, str(b)) for b in brands):
                text = BRAND_GROUP_REASONS.get(str(group))
                if text:
                    return f"Marka listede yok: {text}"
    return catalog.x.brand_reason


def _find_x(
    listing: Listing, catalog: ModelsFile, make: str | None, streams: Sequence[Stream], title: Stream | None
) -> list[Reason]:
    reasons: list[Reason] = []
    if make and any(_same(make, brand) for brand in catalog.x.brands):
        reasons.append(
            Reason(code="x_brand", message=f"{make}: {brand_reason(make, catalog)}", step=FilterStep.F1)
        )
    for entry in _x_entries(catalog):
        if _entry_matches(entry, listing, make, streams, title):
            reasons.append(Reason(code=f"x_{entry.id}", message=entry.reason, step=FilterStep.F1))
    return reasons


def find_x_hits(listing: Listing, catalog: ModelsFile) -> list[Reason]:
    """Reasons why the listing is tier X (excluded brand, engine or gearbox); empty if none."""
    make = _infer_make(listing, catalog)
    return _find_x(listing, catalog, make, _streams(_listing_texts(listing)), _title_stream(listing))


def _find_data_errors(
    listing: Listing, catalog: ModelsFile, make: str | None, streams: Sequence[Stream], title: Stream | None
) -> list[Reason]:
    errors: list[Reason] = []
    for combo in catalog.impossible:
        if _entry_matches(combo, listing, make, streams, title):
            errors.append(
                Reason(code=f"data_error_{combo.id}", message=combo.reason, severity=Severity.F2, step=FilterStep.F1)
            )
    return errors


def find_data_errors(listing: Listing, catalog: ModelsFile) -> list[Reason]:
    """Impossible combinations from models.yaml ``impossible`` (e.g. 2021 automatic Egea)."""
    make = _infer_make(listing, catalog)
    return _find_data_errors(listing, catalog, make, _streams(_listing_texts(listing)), _title_stream(listing))


# --------------------------------------------------------------------------- variants


@dataclass
class _VariantFit:
    variant: Variant | None
    engine_matched: bool
    ambiguous: bool
    candidates: list[str] = field(default_factory=list)
    # Every variant was ruled out by its exclude_tokens or by a hard engine/fuel contradiction
    # (e.g. an i20 '1.0 T-GDI DCT' against the 1.4 MPI family, an Egea '1.3 M.JET 95 Dizel'
    # against the 1.5 T4 Hybrid family): the car is not in the list (models.yaml: family found
    # but no variant -> unlisted tier with a flag) and the family's gearbox table does not apply.
    all_excluded: bool = False
    remaining: list[Variant] = field(default_factory=list)  # variants not ruled out


# Engine displacement written in the listing ('1.3', '1,6'); never part of a bigger number
# ('1.020.000 TL', '2008').
_DISPLACEMENT_RE = re.compile(r"(?<![\d.,])(\d)[.,](\d)(?!\d|[.,]\d)")
# Engine names that prove the fuel when the listing has no fuel field (models.yaml fuel vocabulary:
# benzin / dizel / hibrit / elektrik; hybrids count as petrol, LPG retrofits are F4's business).
_DIESEL_ENGINE_TOKENS = ("multijet", "m.jet", "mjet", "mjt", "dci", "blue dci", "bluedci", "tdi", "crdi", "hdi",
                         "bluehdi", "d-4d", "d4d", "tdci", "cdti", "ecoblue", "jtd", "ddis", "dizel", "diesel")
_PETROL_ENGINE_TOKENS = ("tce", "tsi", "tfsi", "e-torq", "etorq", "vvt-i", "vvti", "valvematic", "mpi", "gdi",
                         "t-gdi", "fire", "firefly", "sce", "puretech", "thp", "ecoboost", "vtec", "i-vtec",
                         "hybrid", "hibrit", "benzin", "benzinli")


def _displacements(texts: Sequence[str | None]) -> frozenset[str]:
    found: set[str] = set()
    for text in texts:
        for match in _DISPLACEMENT_RE.finditer(fold(text or "")):
            found.add(f"{match.group(1)}.{match.group(2)}")
    return frozenset(found)


def _fuel_class(text: str | None) -> str | None:
    """'diesel' / 'petrol' (petrol, hybrid, petrol + LPG) / 'electric' for a fuel text."""
    folded = fold(text or "")
    if not folded.strip():
        return None
    # 'Benzin - Elektrik' (an ekspertiz report's 'Yakıt / şanzıman' value, round 5) is a hybrid
    hybrid = any(word in folded for word in ("hibrit", "hybrid", "benzin", "petrol", "gasoline"))
    if ("elektrik" in folded or "electric" in folded) and not hybrid:
        return "electric"
    if "dizel" in folded or "diesel" in folded:
        return "diesel"
    if any(word in folded for word in ("benzin", "hibrit", "hybrid", "lpg")):
        return "petrol"
    return None


def _listing_fuel_class(listing: Listing, streams: Sequence[Stream]) -> str | None:
    """The fuel class of the listing: its fuel field, else an engine name that proves it."""
    stated = _fuel_class(listing.fuel)
    if stated is not None:
        return stated
    if _present(streams, _DIESEL_ENGINE_TOKENS):
        return "diesel"
    if _present(streams, _PETROL_ENGINE_TOKENS):
        return "petrol"
    return None


def _variant_contradicted(variant: Variant, displacements: frozenset[str], fuel: str | None) -> bool:
    """A hard contradiction rules a variant out (it is not a soft score): the listing names an
    engine size the variant never had, or a fuel class the variant never had (diesel vs petrol/
    hybrid vs electric). Toyota hybrids written as 'Benzin' stay compatible (both petrol)."""
    if displacements:
        own = _displacements([variant.engine, *variant.engine_tokens])
        if own and not (own & displacements):
            return True
    if fuel is not None and variant.fuel:
        classes = {c for c in (_fuel_class(f) for f in variant.fuel) if c is not None}
        if classes and fuel not in classes:
            return True
    return False


def _match_variant(family: Family, listing: Listing, streams: Sequence[Stream]) -> _VariantFit:
    scored: list[tuple[int, bool, Variant]] = []
    displacements = _displacements(_listing_texts(listing))
    fuel_class = _listing_fuel_class(listing, streams)
    for variant in family.variants:
        if variant.exclude_tokens and _present(streams, variant.exclude_tokens):
            continue
        if _variant_contradicted(variant, displacements, fuel_class):
            continue
        engine = bool(variant.engine_tokens and _present(streams, variant.engine_tokens))
        score = 3 if engine else 0
        fuel = _fuel_matches(listing.fuel, variant.fuel)
        if fuel is True:
            score += 1
        elif fuel is False:
            score -= 3
        if listing.model_year is not None and not variant.years.is_open:
            score += 1 if variant.years.contains(listing.model_year) else -1
        body = _body_matches(listing.body, variant.body)
        if body is True:
            score += 1
        elif body is False:
            score -= 2
        scored.append((score, engine, variant))
    if not scored:
        return _VariantFit(variant=None, engine_matched=False, ambiguous=False,
                           all_excluded=bool(family.variants))
    remaining = [v for _s, _e, v in scored]
    scored.sort(key=lambda s: -s[0])
    best_score, best_engine, best = scored[0]
    ties = [v.key for s, _e, v in scored if s == best_score]
    if not best_engine and (len(family.variants) > 1 or best_score < 0):
        return _VariantFit(variant=None, engine_matched=False, ambiguous=len(ties) > 1, candidates=ties,
                           remaining=remaining)
    if len(ties) > 1:
        return _VariantFit(variant=None, engine_matched=best_engine, ambiguous=True, candidates=ties,
                           remaining=remaining)
    return _VariantFit(variant=best, engine_matched=best_engine, ambiguous=False, remaining=remaining)


def _fit_variants(family: Family, fit: _VariantFit) -> list[Variant]:
    """The variants the listing may be: the matched one, else those not ruled out."""
    if fit.variant is not None:
        return [fit.variant]
    return list(fit.remaining) if fit.remaining else list(family.variants)


def _options(family: Family, fit: _VariantFit, model_year: int | None) -> list[GearboxClass]:
    if fit.all_excluded:  # another engine than every listed variant: the table says nothing
        return []
    out: list[GearboxClass] = []
    for variant in _fit_variants(family, fit):
        for option in variant.options_for_year(model_year):
            if option.gearbox not in out:
                out.append(option.gearbox)
    return out


def _all_options(family: Family) -> set[GearboxClass]:
    return {o.gearbox for v in family.variants for o in v.gearbox_options}


# --------------------------------------------------------------------------- generation


class GenerationSignal(KModel):
    """Extra evidence for a family (AI photo cues, TSB/package names, user confirmation)."""

    family_key: str
    source: str
    weight: float = 1.0
    detail: str | None = None


class GenerationDecision(KModel):
    """Which generation (family) the listing is, and whether that is confirmed."""

    family_key: str | None = None
    confirmed: bool = False
    support: float = 0.0
    signals: list[str] = Field(default_factory=list)
    candidates: list[str] = Field(default_factory=list)
    unrefuted: list[str] = Field(default_factory=list)  # family keys still possible (unconfirmed)
    blocks_alinir: bool = False
    flags: list[Reason] = Field(default_factory=list)
    questions: list[Question] = Field(default_factory=list)


def _year_relation(family: Family, model_year: int | None) -> str:
    if model_year is None:
        return "unknown"
    if family.years.contains(model_year) or model_year in family.extension_years:
        return "exact"
    low, high = family.years.min, family.years.max
    if (low is not None and model_year == low - 1) or (high is not None and model_year == high + 1):
        return "near"
    return "out"


def _family_tier(
    family: Family,
    fit: _VariantFit,
    gearbox: GearboxClass,
    model_year: int | None,
    *,
    unlisted: Tier = Tier.P4,
) -> Tier:
    tier = family.tier
    if fit.all_excluded:  # not a listed variant: unlisted tier (never laxer than the family's)
        return tier if _TIER_STRICTNESS[tier] >= _TIER_STRICTNESS[unlisted] else unlisted
    if fit.variant is not None:
        return _variant_tier(family, fit.variant, gearbox, model_year)
    # Engine unknown, several variants left (models.yaml header): the most conservative tier of
    # them. An X variant/option is never inferred without evidence (no silent drop).
    tiers = [_variant_tier(family, v, gearbox, model_year) for v in _fit_variants(family, fit)]
    shown = [t for t in tiers if t is not Tier.X]
    if not shown:
        return tier
    return max(shown, key=lambda t: _TIER_STRICTNESS[t])


def _variant_tier(family: Family, variant: Variant, gearbox: GearboxClass, model_year: int | None) -> Tier:
    tier = variant.tier if variant.tier is not None else family.tier
    for option in variant.options_for_year(model_year):
        if option.gearbox is gearbox and option.tier is not None:
            tier = option.tier
    return tier


def _generation_label(family: Family) -> str:
    """'Corolla E210 ...', 'Megane IV faz 1' (no doubled model name when the label has it)."""
    label = (family.generation_label or family.generation or "").strip()
    if fold(label).startswith(fold(family.model)):
        return label
    return f"{family.model} {label}".strip()


_TIER_STRICTNESS = {Tier.P1: 1, Tier.P2: 2, Tier.P3: 3, Tier.P4: 4, Tier.X: 5}


@dataclass(frozen=True)
class _Alternative:
    """Another hypothesis for the generation: a catalog family or an X entry (other years)."""

    key: str
    label: str
    tier: Tier
    far: bool
    family: Family | None = None
    x_entry: XEntry | None = None
    engine_overlap: bool = True

    def covers(self, year: int) -> bool:
        if self.family is not None:
            return self.family.years.contains(year) or year in self.family.extension_years
        return self.x_entry is not None and self.x_entry.years.contains(year)


def _range_relation(low: int | None, high: int | None, year: int | None) -> str:
    if year is None:
        return "unknown"
    if (low is None or year >= low) and (high is None or year <= high):
        return "exact"
    if (low is not None and year == low - 1) or (high is not None and year == high + 1):
        return "near"
    return "out"


def _alternatives_for(
    listing: Listing,
    family: Family,
    candidates: Sequence[Family],
    others: Sequence[Family],
    x_alts: Sequence[tuple[XEntry, bool]],
) -> list[_Alternative]:
    year = listing.model_year
    out = [
        _Alternative(key=f.key, label=_generation_label(f), tier=f.tier, family=f,
                     far=_year_relation(f, year) == "out")
        for f in [*candidates, *others]
        if f.key != family.key
    ]
    out.extend(
        _Alternative(key=f"x:{e.id}", label=e.reason, tier=Tier.X, x_entry=e, engine_overlap=overlap,
                     far=_range_relation(e.years.min, e.years.max, year) == "out")
        for e, overlap in x_alts
    )
    return out


def decide_generation(
    listing: Listing,
    candidates: Sequence[Family],
    alternatives: Sequence[Family],
    *,
    fits: Mapping[str, _VariantFit],
    x_alternatives: Sequence[tuple[XEntry, bool]],
    years: YearCheck,
    availability: Mapping[str, bool | None] | None = None,
    extra_signals: Sequence[GenerationSignal] = (),
    current_year: int | None = None,
    min_agreeing: int = 2,
    trims_found: Mapping[str, frozenset[str]] | None = None,
    trims_known: Mapping[str, frozenset[str]] | None = None,
) -> GenerationDecision:
    """Pick the family among ``candidates`` (exact or +-1 year) using signals that refute the
    alternatives.

    ``alternatives`` are other generations of the same model outside the year window;
    ``x_alternatives`` are ``(entry, engine_overlap)`` X entries whose tokens fit the listing in
    other years (e.g. Clio 4 1.2 TCe EDC). The stated model year is one agreeing signal but
    refutes nothing - it is exactly what a typo corrupts (TSB availability neither: it cannot see
    a typo). Engine, gearbox and body refute alternatives that do not fit them (an X entry that
    matched only through a gearbox token is refuted by an engine it never had); independent year
    evidence (a plausible km for the stated year, a consistent first registration year) refutes
    far-year alternatives; extra signals (photo cues, user confirmation) refute all. Confirmed =
    >= 2 agreeing signals and every alternative refuted (or no alternative at all).

    Trim names (decision K4, models.yaml ``extensions.generation_hints``; ``trims_found`` = trims
    of each family seen in the title/version, ``trims_known`` = each family's configured trims):
    a trim only this generation has is one more agreeing signal and refutes the alternatives
    that never had it; a trim of another generation keeps that generation open - the first
    registration year and km never override it (golden 088/089: 'Touch Plus', 'Advance').
    """
    if not candidates:
        return GenerationDecision()
    availability = availability or {}
    found = trims_found or {}
    known = trims_known or {}
    del current_year  # kept for signature stability; km plausibility comes from ``years``
    scored: list[tuple[float, list[str], list[_Alternative], Family, list[str]]] = []
    for family in candidates:
        alts = _alternatives_for(listing, family, candidates, alternatives, x_alternatives)
        refuted: set[str] = set()
        year_refuted: set[str] = set()
        why: list[str] = []
        score = 0.0
        own_trims = found.get(family.key, frozenset())
        own_known = known.get(family.key, frozenset())
        # Alternatives named by a trim this family never had: years cannot refute them.
        trim_backed = {
            a.key: sorted(found.get(a.family.key, frozenset()) - own_known)
            for a in alts
            if a.family is not None and found.get(a.family.key, frozenset()) - own_known
        }
        if _year_relation(family, listing.model_year) == "exact":
            score += 1
            why.append("model yılı")
        fit = fits[family.key]
        if fit.engine_matched:
            score += 1
            why.append("motor")
            for alt in alts:
                if alt.family is not None and not fits[alt.family.key].engine_matched:
                    refuted.add(alt.key)
                elif alt.x_entry is not None and not alt.engine_overlap:
                    refuted.add(alt.key)
        gearbox = listing.gearbox_class
        if gearbox is not GearboxClass.UNKNOWN and gearbox in _options(family, fit, listing.model_year):
            score += 1
            why.append("şanzıman")
            for alt in alts:
                if alt.family is not None and gearbox not in _all_options(alt.family):
                    refuted.add(alt.key)
                elif alt.x_entry is not None and alt.x_entry.gearbox_classes and gearbox not in alt.x_entry.gearbox_classes:
                    refuted.add(alt.key)
        if _body_matches(listing.body, family.body) is True:
            score += 1
            why.append("kasa")
            refuted.update(
                a.key for a in alts if a.family is not None and _body_matches(listing.body, a.family.body) is False
            )
        if availability.get(family.key) is True:
            score += 1
            why.append("TSB")
        first_reg = listing.first_reg_year
        if (
            first_reg is not None
            and listing.model_year is not None
            and listing.model_year <= first_reg <= listing.model_year + 1
            and _year_relation(family, listing.model_year) == "exact"
        ):
            # A consistent first registration year confirms the model year: alternatives that
            # do not cover that year (incl. +-1 neighbours) are refuted.
            score += 1
            why.append("ilk tescil")
            year_refuted.update(a.key for a in alts if not a.covers(listing.model_year))
        if years.km_plausible is True and listing.km and listing.model_year is not None:
            score += 1
            why.append("km/yıl")
            year_refuted.update(a.key for a in alts if a.far)
        # A trim is distinctive against the OTHER generations among the alternatives: sibling
        # families of the same generation (Corolla E210 hybrid / 1.6 / 1.5) share its trims and
        # must not hide that 'Vision' refutes E170 (golden 127, 044).
        distinctive = {
            t for t in own_trims
            if not any(
                t in known.get(a.family.key, frozenset())
                for a in alts
                if a.family is not None and not _same(a.family.generation, family.generation)
            )
        }
        if distinctive:
            score += 1
            why.append("donanım")
            refuted.update(
                a.key for a in alts
                if a.family is not None and known.get(a.family.key) and not (own_trims & known[a.family.key])
            )
        for signal in extra_signals:
            if signal.family_key == family.key:
                score += signal.weight
                why.append(signal.source)
                refuted.update(a.key for a in alts)
        refuted |= year_refuted - set(trim_backed)
        unrefuted = [a for a in alts if a.key not in refuted]
        trim_notes = [f"{', '.join(trims)} → {a.label}" for a in unrefuted if (trims := trim_backed.get(a.key))]
        scored.append((score, why, unrefuted, family, trim_notes))

    # Ties: fewer open alternatives, then a family with a fitting variant (a family whose every
    # variant contradicts the listing's engine/fuel is a poor guess), then one whose table allows
    # the automatic the listing claims (a manual-only family is a poor guess for 'Otomatik'), then
    # the stricter tier.
    claims_auto = _claims_automatic(listing)

    def manual_only(family: Family) -> bool:
        options = _options(family, fits[family.key], listing.model_year)
        return claims_auto and bool(options) and all(o is GearboxClass.MANUAL for o in options)

    scored.sort(key=lambda s: (-s[0], len(s[2]), fits[s[3].key].all_excluded, manual_only(s[3]),
                               -_TIER_STRICTNESS[s[3].tier], s[3].years.min or 0))
    score, why, unrefuted, best, trim_notes = scored[0]
    has_alternatives = len(candidates) > 1 or bool(alternatives) or bool(x_alternatives)
    confirmed = not has_alternatives or (score >= min_agreeing and not unrefuted)
    decision = GenerationDecision(
        family_key=best.key,
        confirmed=confirmed,
        support=score,
        signals=why,
        candidates=[f.key for f in [*candidates, *alternatives] if f.key != best.key],
        unrefuted=[a.family.key for a in unrefuted if a.family is not None],
    )
    if confirmed:
        return decision
    decision.blocks_alinir = best.tier is Tier.X or any(a.tier is Tier.X or a.tier != best.tier for a in unrefuted)
    names = " / ".join(dict.fromkeys([_generation_label(best), *(a.label for a in unrefuted if a.family)]))
    message = f"Nesil teyit edilemedi ({names}); yeterli ayırt edici bilgi yok"
    if trim_notes:
        message += f" — ilandaki donanım adı başka nesle ait ({'; '.join(trim_notes)})"
    if any(a.x_entry is not None for a in unrefuted):
        message += " — aynı motor kapsam dışı (X) bir nesilde de var; model yılı yanlış yazılmış olabilir"
    decision.flags.append(
        Reason(code="generation_unconfirmed", message=message,
               severity=Severity.F2 if decision.blocks_alinir else Severity.F1, step=FilterStep.F5)
    )
    decision.questions.append(
        Question(code="generation", text=f"Araç hangi nesil/kasa? ({names}) Model yılı ve ilk tescil yılı nedir?",
                 priority=25)
    )
    return decision


# --------------------------------------------------------------------------- match


_DISPLACEMENT = re.compile(r"\d[.,]\d")


def _x_alternatives(
    listing: Listing, catalog: ModelsFile, make: str | None, streams: Sequence[Stream], title: Stream | None
) -> list[tuple[XEntry, bool]]:
    """X entries whose engine/gearbox tokens fit the listing in another year (the generation
    could be X if the year is mistyped). Token-less (years-only) entries are not alternatives.

    Returns ``(entry, engine_overlap)``: overlap is True when a matched token names an engine
    displacement ('1.2 tce'); an entry matched only by a gearbox token ('edc') is refuted by an
    identified engine it never had.
    """
    out: list[tuple[XEntry, bool]] = []
    for entry in _x_entries(catalog):
        if not entry.tokens or entry.years.is_open or entry.years.contains(listing.model_year):
            continue
        if _entry_matches(entry, listing, make, streams, title, ignore_years=True):
            matched = _present(streams, entry.tokens)
            out.append((entry, any(_DISPLACEMENT.search(t) for t in matched)))
    return out


def _dedupe_questions(questions: Sequence[Question]) -> list[Question]:
    seen: set[str] = set()
    out: list[Question] = []
    for question in questions:
        if question.code not in seen:
            seen.add(question.code)
            out.append(question)
    return out


# Marketing words that also appear as trim names: never a generation signal ('premium paket').
_GENERIC_TRIMS = frozenset({"premium"})


def family_trims(catalog: ModelsFile) -> dict[str, list[str]]:
    """Family key -> trim names from models.yaml ``extensions.generation_hints`` (decision K4).

    A hint key is ``<make>_<family key prefix>`` ('toyota_corolla_e170', 'renault_clio5'); it
    applies to every family of that make whose key starts with the prefix.
    """
    hints = catalog.extensions.get("generation_hints") if isinstance(catalog.extensions, Mapping) else None
    out: dict[str, list[str]] = {}
    if not isinstance(hints, Mapping):
        return out
    for hint_key, data in hints.items():
        trims = data.get("trims") if isinstance(data, Mapping) else None
        make, _sep, prefix = str(hint_key).partition("_")
        if not trims or not prefix:
            continue
        for family in catalog.families:
            if _same(make, family.make) and family.key.startswith(prefix):
                bucket = out.setdefault(family.key, [])
                bucket.extend(str(t) for t in trims if str(t) not in bucket)
    return out


def _trims_in_listing(
    streams: Sequence[Stream], families: Sequence[Family], catalog: ModelsFile
) -> tuple[dict[str, frozenset[str]], dict[str, frozenset[str]]]:
    """(trims seen per family, trims configured per family) as compact names. One pass over all
    trims of the model, so 'Touch Plus' wins over 'Touch' (longest match)."""
    configured = family_trims(catalog)
    known = {
        f.key: frozenset(compact(t) for t in configured.get(f.key, ()) if compact(t) not in _GENERIC_TRIMS)
        for f in families
    }
    labels = sorted({t for f in families for t in configured.get(f.key, ())})
    patterns = [
        p for p in (compact_pattern(t) for t in labels) if p is not None and p.compact not in _GENERIC_TRIMS
    ]
    seen: set[str] = set()
    if patterns:
        for stream in streams:
            for pattern, _i, _j in find_compact(stream, patterns):
                seen.add(pattern.compact)
    found = {key: frozenset(trims & seen) for key, trims in known.items() if trims & seen}
    return found, known


def match_model(
    listing: Listing,
    catalog: ModelsFile,
    *,
    tsb_years: Mapping[str, set[int]] | None = None,
    availability: AvailabilityFn | None = None,
    extra_signals: Sequence[GenerationSignal] = (),
    current_year: int | None = None,
) -> ModelMatch:
    """Match a normalised listing to a family/variant and decide its tier.

    ``tsb_years`` maps a TSB catalog key ('brand-type') to the model years with a value, used
    to confirm variant availability. Works on stored listings too (re-evaluation).
    ``availability`` (optional) answers the same question per family/variant/year from TSB data;
    ``extra_signals`` add generation evidence (AI photo cues, user confirmation).
    """
    texts = _listing_texts(listing)
    streams = _streams(texts)
    title_stream = _title_stream(listing)
    make = _infer_make(listing, catalog)
    x_reasons = _find_x(listing, catalog, make, streams, title_stream)
    data_errors = _find_data_errors(listing, catalog, make, streams, title_stream)
    years = check_years(listing.model_year, listing.first_reg_year, km=listing.km, current_year=current_year)
    flags: list[Reason] = list(years.flags)
    questions: list[Question] = list(years.questions)

    same_model = [
        f for f in catalog.families if _same(make, f.make) and _model_matches(listing, f, title_stream)
    ]
    if listing.body and same_model:
        by_body = [f for f in same_model if _body_matches(listing.body, f.body) is not False]
        if by_body:
            same_model = by_body
    elif same_model and len({tuple(sorted(f.body)) for f in same_model}) > 1:
        questions.append(BODY_QUESTION)

    unlisted_tier = Tier.X if x_reasons else catalog.defaults.unlisted_tier
    if not same_model:
        return ModelMatch(
            tier=unlisted_tier, make=make, model=listing.model, x_reasons=x_reasons, data_errors=data_errors,
            flags=flags, questions=_dedupe_questions(questions), confidence=Confidence.LOW,
        )

    relations = {f.key: _year_relation(f, listing.model_year) for f in same_model}
    candidates = [f for f in same_model if relations[f.key] in ("exact", "unknown", "near")]
    if not candidates:
        flags.append(
            Reason(code="generation_not_listed",
                   message=f"{make or ''} {listing.model or ''} {listing.model_year}: listedeki nesillerin yıl aralığı dışında"
                   .strip(),
                   severity=None, step=FilterStep.F1)
        )
        return ModelMatch(
            tier=unlisted_tier, make=make, model=listing.model, x_reasons=x_reasons, data_errors=data_errors,
            flags=flags, questions=_dedupe_questions(questions), confidence=Confidence.LOW,
            candidates=[f.key for f in same_model],
        )
    alternatives = [f for f in same_model if f not in candidates]
    fits = {f.key: _match_variant(f, listing, streams) for f in same_model}
    # Only an engine-matched variant asks TSB "did it exist that year": a single-variant family
    # picked without an engine match would get a free 'TSB' signal (a 2021 '1.3 TCe EDC' Clio
    # flipped to the 1.0 TCe X-Tronic family with a CVT).
    def tsb_variant(fit_: _VariantFit) -> str | None:
        return fit_.variant.key if fit_.variant is not None and fit_.engine_matched else None

    tsb = {
        f.key: variant_available(
            f.key, tsb_variant(fits[f.key]), listing.model_year,
            availability=availability, tsb_years=tsb_years, tsb_key=listing.tsb_key,
        )
        for f in candidates
    }
    trims_found, trims_known = _trims_in_listing(streams, same_model, catalog)
    decision = decide_generation(
        listing, candidates, alternatives, fits=fits,
        x_alternatives=_x_alternatives(listing, catalog, make, streams, title_stream),
        years=years, availability=tsb, extra_signals=extra_signals, current_year=current_year,
        trims_found=trims_found, trims_known=trims_known,
    )
    family = next(f for f in candidates if f.key == decision.family_key)
    fit = fits[family.key]
    if relations[family.key] == "near":
        flags.append(
            Reason(code="yil_teyit",
                   message=f"Model yılı {listing.model_year}, {_generation_label(family)} yıl aralığının bir yıl dışında;"
                   " yıl teyit edilmeli",
                   severity=Severity.F2, step=FilterStep.F5)
        )
        questions.append(YEAR_QUESTION)
    flags.extend(decision.flags)
    questions.extend(decision.questions)
    if tsb.get(family.key) is False:
        data_errors.append(
            Reason(code="tsb_unavailable",
                   message=f"TSB listesinde bu varyant için {listing.model_year} model yılı yok (yıl/paket hatalı olabilir)",
                   severity=Severity.F2, step=FilterStep.F1)
        )
    if fit.variant is None:
        questions.append(VARIANT_QUESTION)

    tier = Tier.X if x_reasons else _family_tier(family, fit, listing.gearbox_class, listing.model_year,
                                                  unlisted=catalog.defaults.unlisted_tier)
    if fit.all_excluded:
        flags.append(
            Reason(code="variant_not_listed",
                   message=f"{_generation_label(family)}: ilandaki motor listedeki varyantlardan değil; "
                           f"listede olmayan araç gibi değerlendirildi ({tier.value})",
                   severity=None, step=FilterStep.F1)
        )
    extension = listing.model_year is not None and (
        listing.model_year in family.extension_years
        or (fit.variant is not None and listing.model_year in fit.variant.extension_years)
    )
    if decision.confirmed and fit.variant is not None:
        confidence = Confidence.HIGH
    elif decision.confirmed or fit.variant is not None:
        confidence = Confidence.MEDIUM
    else:
        confidence = Confidence.LOW
    options = _options(family, fit, listing.model_year)
    if not decision.confirmed:
        # Generation open: the gearbox table of every still-possible generation applies, so one
        # guessed family's automatic-only table never overrides the listing's 'Manuel' (Egea 1.5
        # T4 Hybrid vs 1.6 Multijet, both 2022-2024).
        for key in decision.unrefuted:
            other = next((f for f in same_model if f.key == key), None)
            if other is None:
                continue
            for option in _options(other, fits[key], listing.model_year):
                if option not in options:
                    options.append(option)
    return ModelMatch(
        family_key=family.key,
        variant_key=fit.variant.key if fit.variant else None,
        tier=tier,
        make=family.make,
        model=family.model,
        generation=family.generation,
        gearbox_options=options,
        extension_year=extension,
        confidence=confidence,
        x_reasons=x_reasons,
        data_errors=data_errors,
        flags=flags,
        questions=_dedupe_questions(questions),
        candidates=decision.candidates or fit.candidates,
    )
