"""Fair value v1 (spec 6.5). Owner: B (valuation).

y = log(price_cash / K) per family x model-year cell + km spline (knots 50k/100k/150k/200k) +
seller type (corporate_fixed/gallery/private), shrunk toward config/kasko_ratio_prior.yaml.
Damage/tramer effects as fixed priors until >= 30 detail rows per family.
sigma = max(5 %, pooled shrunk MAD). Output p25/p50/p75 + n + confidence (low if n < 8 or
TSB-only). Comps: alert rows, corporate rows, user list screens; exclude single user submissions;
a fleet batch counts as one comp; row-level r uses the unconditional median.
r = price_cash / p50 - 1 (linear fraction).

How v1 works (residuals against the prior, then shrinkage):

1. The prior gives an expected ask/K ratio for any car: the family (or variant) ratio at
   ``reference_km`` (``by_model_year`` overrides), moved along a piecewise-linear km curve
   (``km_slope_per_10k`` in K units per 10k km, scaled per segment between ``valuation.km_knots``
   by ``extensions.km_segment_factors``) and multiplied by ``1 + seller_offsets[seller]``. Since
   2026-11-30 config/kasko_ratio_prior.yaml carries the calibration of 1,295 corporate listings
   (samples/market/calibration/CALIBRATION.md): ratios per family x model year, slopes about
   -1.1..-2.3 % of K per 10k km, segment factors (1.0, 1.0, 1.0, 0.8, 0.6) chosen by 5-fold CV,
   seller offsets 0 (the private-seller margin lives in ``settings.valuation.negotiation``).
2. Each comp's residual is ``e = log(p/K) - log(prior ratio for that comp)``; its own prior is
   resolved from its own text, so comps of other variants, adjacent model years, other km and
   seller types become comparable. Fleet batches collapse to one residual; IQR outliers drop out.
   With >= 10 comps spanning >= 40k km the km slope is re-estimated (Theil-Sen, shrunk).
3. The target's centre is ``log(prior ratio) + n/(n + prior_weight) * median(e)``; the spread is
   the pooled MAD of the residuals and the prior range (``ratio_low``-``ratio_high`` ~ p10-p90).
4. Detail evaluations subtract fixed damage priors (``damage_priors``; calibrated from the
   corporate listings: painted bolt-on -1..-2 %, replaced bolt-on -2.75..-4.25 %, painted rear
   quarter -1 %, roof work -15..-25 % (no data, research value); a known tramer total when no
   part is known); row-level evaluations use the unconditional value. Whenever a
   deduction is made, ``FairValue.p50_clean`` carries the clean (undamaged) p50 for decision
   row 4 ('r vs clean p50'); ``None`` means nothing was deducted.

Market ask (user decision U17, 2026-11-30): p50 is the typical ASKING price of comparable
listings (same family/generation, model year, km-adjusted) - what the user sees on sahibinden -
and is never lowered by a private-seller discount (seller offsets are 0; the bargaining margin
lives in the negotiation model). Cosmetic work (paint, local paint, PDR, refit) on up to
``COSMETIC_ALLOWANCE`` (3) bolt-on panels is the normal state of that stock and is not deducted;
replaced panels, rear-quarter work, roof work and further painted panels still are.

Priors are matched by key (``<family_key>.<variant_key>``, then ``extensions.match`` rules on
make/model/engine words, then ``<family_key>``, then - when the models catalog is passed - the
prior keys that ``models.yaml: extensions.family_key_aliases`` maps to the family, then
``default``), so they keep working even when models.yaml uses other family keys (a Toyota
hybrid written '1.8 Dream' with fuel 'Benzin' has no 'hybrid' word for the rules).

Confidence (spec 6.5 "low if n < 8 or TSB-only", spec 6.6 row 9): ``n`` counts the comps left
after fleet batches are collapsed (a batch = one comp) and IQR outliers are dropped. LOW when
n < ``settings.valuation.min_comps`` (8), so a TSB-only estimate (n = 0) is always LOW; MEDIUM
from 8 comps; HIGH (not needed by the decision list, whose gate is >= medium) with >= 20 comps,
K known and sigma <= 12 %. Comps = alert rows, corporate rows and user list screens of the same
family, model year +-1, last ``comps_window_days`` (45). The pipeline stores ``tsb_key`` only for
listings it evaluates and that pass F1-F4 (never for first-crawl baseline rows or asks outside
the price band, i.e. the bulk of a corporate crawl), so :func:`load_comps` finds the K of the
other comps with the TSB matcher instead of dropping them, which would keep n near 0 and bias the
market toward in-band (cheaper) cars.
"""

from __future__ import annotations

import logging
import math
import re
import statistics
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from kelepir.config.schemas import DamagePriors, KaskoRatioPriorFile, ModelsFile, RatioPrior, YearRange
from kelepir.config.settings import Settings
from kelepir.core.enums import (
    Channel,
    Confidence,
    GearboxClass,
    ListingSource,
    Part,
    PartStatus,
    SellerType,
    Tier,
    Visibility,
)
from kelepir.core.errors import ConfigError
from kelepir.core.models import FactSheet, FairValue, KModel, Listing
from kelepir.core.timeutil import from_db, now, to_db, to_tr
from kelepir.db.connection import Database
from kelepir.valuation import tsb as tsb_mod
from kelepir.valuation._text import format_pct, format_tl, fuel_field_class, tokens_of, vehicle_tokens
from kelepir.valuation.tsb_match import TsbKeyResolver

log = logging.getLogger(__name__)

Z_QUARTILE = 0.6745  # standard normal 75th percentile
Z_DECILE = 1.2816  # standard normal 90th percentile (prior range ~ p10-p90)
MAD_TO_SIGMA = 1.4826
RATIO_MIN, RATIO_MAX = 0.35, 2.5  # ask/K outside this is a data error or bait, never a comp
DEFAULT_KM_SEGMENT_FACTORS = (1.0, 1.0, 0.6, 0.4, 0.25)
DEFAULT_TYPICAL_KM_PER_YEAR = 17_000
SLOPE_PRIOR_WEIGHT = 20.0
MIN_COMPS_FOR_SLOPE = 10
MIN_KM_SPREAD_FOR_SLOPE = 40_000
# Comps without K: one model year ~ 5 % (valuation_market.json: priority-model TSB year step 5.0 %).
YEAR_STEP = 0.05
MAX_DAMAGE = -0.30
HIGH_CONFIDENCE_MIN_COMPS = 20
HIGH_CONFIDENCE_MAX_SIGMA = 0.12
_CLEAN_P50_NOTE = re.compile(r"temiz araç p50: ([\d.]+) TL")


class Comp(KModel):
    """One comparable observation."""

    listing_id: int
    family_key: str | None = None
    model_year: int | None = None
    km: int | None = None
    price_cash: int
    k: int | None = None
    seller_type: SellerType = SellerType.UNKNOWN
    channel: Channel | str = Channel.IMAP
    observed_at: datetime
    row_level: bool = False
    batch_key: str | None = None
    # Module-internal extras used to resolve the comp's own prior.
    variant_key: str | None = None
    make: str | None = None
    text: str | None = None
    fuel: str | None = None
    tsb_key: str | None = None


# =========================================================================== prior configuration


class PriorRule(BaseModel):
    """``extensions.match`` entry: which prior key applies to a listing (first match wins)."""

    model_config = ConfigDict(extra="forbid", populate_by_name=True)

    key: str
    make: list[str] = Field(default_factory=list)
    model: list[str] = Field(default_factory=list)
    all_words: list[str] = Field(default_factory=list, alias="all")
    any_words: list[str] = Field(default_factory=list, alias="any")
    none_words: list[str] = Field(default_factory=list, alias="none")
    years: YearRange = Field(default_factory=YearRange)


class PriorExtensions(BaseModel):
    """Validated ``kasko_ratio_prior.yaml: extensions`` (unknown keys are ignored)."""

    model_config = ConfigDict(extra="ignore")

    km_segment_factors: list[float] = Field(default_factory=lambda: list(DEFAULT_KM_SEGMENT_FACTORS))
    typical_km_per_year: int = Field(default=DEFAULT_TYPICAL_KM_PER_YEAR, gt=0)
    match: list[PriorRule] = Field(default_factory=list)


def prior_extensions(prior: KaskoRatioPriorFile) -> PriorExtensions:
    """Validate the owner-specific ``extensions`` block (raises :class:`ConfigError`)."""
    try:
        return PriorExtensions.model_validate(prior.extensions or {})
    except ValidationError as exc:
        fields = ", ".join(".".join(str(p) for p in e.get("loc", ())) for e in exc.errors())
        raise ConfigError(f"kasko_ratio_prior.yaml extensions geçersiz: {fields}") from None


@dataclass(frozen=True)
class Subject:
    """What prior resolution needs to know about a listing or a comp."""

    family_key: str | None
    variant_key: str | None
    make: str
    tokens: frozenset[str]
    model_year: int | None


def _fuel_tokens(fuel: str | None) -> list[str]:
    words = vehicle_tokens(fuel)
    cls = fuel_field_class(fuel)
    return [*words, cls] if cls else words


def subject_from_listing(listing: Listing, variant_key: str | None = None) -> Subject:
    extra_variant = listing.extra.get("variant_key") if isinstance(listing.extra, dict) else None
    words = tokens_of([listing.make, listing.model, listing.body, listing.package_text, listing.engine_text,
                       listing.title])
    return Subject(
        family_key=listing.family_key,
        variant_key=variant_key or (extra_variant if isinstance(extra_variant, str) else None),
        make=" ".join(vehicle_tokens(listing.make)),
        tokens=frozenset([*words, *_fuel_tokens(listing.fuel)]),
        model_year=listing.model_year,
    )


def subject_from_comp(comp: Comp) -> Subject:
    return Subject(
        family_key=comp.family_key,
        variant_key=comp.variant_key,
        make=" ".join(vehicle_tokens(comp.make)),
        tokens=frozenset([*vehicle_tokens(comp.text), *_fuel_tokens(comp.fuel)]),
        model_year=comp.model_year,
    )


def _words_present(entry: str, tokens: frozenset[str]) -> bool:
    words = vehicle_tokens(entry)
    return bool(words) and all(w in tokens for w in words)


def rule_matches(rule: PriorRule, subject: Subject) -> bool:
    if rule.make and subject.make not in {" ".join(vehicle_tokens(m)) for m in rule.make}:
        return False
    if rule.model and not any(_words_present(m, subject.tokens) for m in rule.model):
        return False
    if any(not _words_present(w, subject.tokens) for w in rule.all_words):
        return False
    if rule.any_words and not any(_words_present(w, subject.tokens) for w in rule.any_words):
        return False
    if any(_words_present(w, subject.tokens) for w in rule.none_words):
        return False
    if not rule.years.is_open and not rule.years.contains(subject.model_year):
        return False
    return True


def family_prior_aliases(catalog: ModelsFile | None) -> dict[str, tuple[str, ...]]:
    """models.yaml family key -> prior keys to try, from ``extensions.family_key_aliases`` (which
    maps a prior key to one family key, e.g. ``corolla_e210_sedan.hybrid_18 ->
    corolla_e210_sedan_hybrid``, or to a list of families for a 'variant unknown' mixture prior
    such as ``megane4_sedan``). One-to-one aliases come first, mixtures after them (file order)."""
    raw = catalog.extensions.get("family_key_aliases") if catalog is not None else None
    if not isinstance(raw, Mapping):
        return {}
    direct: dict[str, list[str]] = {}
    mixed: dict[str, list[str]] = {}
    for prior_key, target in raw.items():
        if isinstance(target, str):
            direct.setdefault(target, []).append(str(prior_key))
        elif isinstance(target, list | tuple):
            for family_key in target:
                if isinstance(family_key, str):
                    mixed.setdefault(family_key, []).append(str(prior_key))
    return {
        family_key: tuple(dict.fromkeys([*direct.get(family_key, []), *mixed.get(family_key, [])]))
        for family_key in {*direct, *mixed}
    }


def resolve_prior(
    prior: KaskoRatioPriorFile,
    subject: Subject,
    ext: PriorExtensions | None = None,
    *,
    aliases: Mapping[str, Sequence[str]] | None = None,
) -> tuple[RatioPrior, str]:
    """(prior, key used): '<family>.<variant>' -> first matching rule -> '<family>' -> the prior
    keys ``aliases`` (:func:`family_prior_aliases`) gives for the family -> 'default'."""
    ext = ext or prior_extensions(prior)
    fam, var = subject.family_key, subject.variant_key
    if fam and var and f"{fam}.{var}" in prior.families:
        return prior.families[f"{fam}.{var}"], f"{fam}.{var}"
    for rule in ext.match:
        if rule.key in prior.families and rule_matches(rule, subject):
            return prior.families[rule.key], rule.key
    if fam and fam in prior.families:
        return prior.families[fam], fam
    for key in (aliases or {}).get(fam or "", ()):
        if key in prior.families:
            return prior.families[key], key
    return prior.default, "default"


# =========================================================================== prior maths


def km_curve_units(
    km_from: float,
    km_to: float,
    knots: Sequence[int],
    factors: Sequence[float] = DEFAULT_KM_SEGMENT_FACTORS,
) -> float:
    """Signed distance in 10k-km units along the km curve, weighted per segment.

    Segments are ``[0, k1), [k1, k2), ..., [k_last, inf)``; ``factors[i]`` scales segment ``i``
    (the last factor repeats). Positive when ``km_to > km_from``.
    """
    if km_to == km_from:
        return 0.0
    sign = 1.0 if km_to > km_from else -1.0
    low, high = sorted((float(km_from), float(km_to)))
    edges = [0.0, *sorted(float(k) for k in knots), math.inf]
    total = 0.0
    for i in range(len(edges) - 1):
        overlap = min(high, edges[i + 1]) - max(low, edges[i])
        if overlap > 0:
            factor = factors[i] if i < len(factors) else (factors[-1] if factors else 1.0)
            total += overlap / 10_000.0 * factor
    return sign * total


def typical_km(model_year: int | None, as_of: datetime, per_year: int = DEFAULT_TYPICAL_KM_PER_YEAR) -> int:
    """Assumed km when unknown: age (years, mid-year) x yearly km, rounded to 1,000."""
    if model_year is None:
        return 100_000
    age = max(0.5, to_tr(as_of).year - model_year + 0.5)
    return _round_tl(age * per_year)


def prior_ratio(
    p: RatioPrior,
    *,
    model_year: int | None,
    km: float,
    seller: SellerType,
    prior_file: KaskoRatioPriorFile,
    knots: Sequence[int],
    factors: Sequence[float] = DEFAULT_KM_SEGMENT_FACTORS,
) -> float:
    """Expected ask/K ratio for a car (prior only)."""
    base = p.by_model_year.get(model_year, p.ratio_p50) if model_year is not None else p.ratio_p50
    ratio = base + p.km_slope_per_10k * km_curve_units(p.reference_km, km, knots, factors)
    ratio = max(ratio, 0.4 * base)
    return ratio * (1.0 + prior_file.seller_offsets.get(seller, 0.0))


def prior_sigma(p: RatioPrior, min_sigma: float) -> float:
    """Log spread of asks around the prior centre; ``ratio_low``-``ratio_high`` ~ p10-p90."""
    if p.ratio_low and p.ratio_high and p.ratio_high > p.ratio_low:
        return max(min_sigma, (math.log(p.ratio_high) - math.log(p.ratio_low)) / (2 * Z_DECILE))
    return max(min_sigma, 0.10)


# =========================================================================== damage priors

_IGNORED_PARTS = frozenset({Part.FRONT_BUMPER, Part.REAR_BUMPER, Part.HEADLIGHT_LEFT, Part.HEADLIGHT_RIGHT,
                            Part.WINDSHIELD})
_BOLT_ON = frozenset({Part.HOOD, Part.TRUNK_LID, Part.FRONT_LEFT_FENDER, Part.FRONT_RIGHT_FENDER,
                      Part.FRONT_LEFT_DOOR, Part.FRONT_RIGHT_DOOR, Part.REAR_LEFT_DOOR, Part.REAR_RIGHT_DOOR})
_REAR_QUARTERS = frozenset({Part.REAR_LEFT_FENDER, Part.REAR_RIGHT_FENDER})
_LIGHT_WORK = frozenset({PartStatus.PDR, PartStatus.REMOVED_REFITTED})
_PAINT_WORK = frozenset({PartStatus.PAINTED, PartStatus.PUTTY, PartStatus.STRAIGHTENED})
_REPLACE_WORK = frozenset({PartStatus.REPLACED, PartStatus.WELDED})
# U17 (2026-11-30): the market is the typical ask of comparable listings; cosmetic work on up to
# COSMETIC_ALLOWANCE bolt-on panels is the normal state of that stock and is not deducted.
_COSMETIC_WORK = frozenset({PartStatus.PDR, PartStatus.REMOVED_REFITTED, PartStatus.LOCAL_PAINTED, PartStatus.PAINTED})
COSMETIC_ALLOWANCE = 3


def _mid(pair: tuple[float, float]) -> float:
    return (pair[0] + pair[1]) / 2.0


def part_effect(part: Part, status: PartStatus, priors: DamagePriors) -> tuple[float, str | None]:
    """(value effect as a fraction, kind) of one part's status; kind in boyali/degisen/hafif."""
    if status in (PartStatus.ORIGINAL, PartStatus.UNKNOWN) or part in _IGNORED_PARTS:
        return 0.0, None
    painted = _mid(priors.painted_bolt_on)
    replaced = _mid(priors.replaced_bolt_on)
    if status in _LIGHT_WORK:
        return 0.2 * painted, "hafif"
    if part is Part.ROOF:
        return _mid(priors.roof_work), "degisen" if status in _REPLACE_WORK else "boyali"
    if part in _REAR_QUARTERS:
        if status is PartStatus.LOCAL_PAINTED:
            return 0.5 * priors.painted_rear_quarter, "boyali"
        if status in _PAINT_WORK:
            return priors.painted_rear_quarter, "boyali"
        return min(priors.replaced_bolt_on), "degisen"
    if status is PartStatus.LOCAL_PAINTED:
        return 0.5 * painted, "boyali"
    if status in _PAINT_WORK:
        return painted, "boyali"
    if status in _REPLACE_WORK:
        return replaced if part in _BOLT_ON else min(priors.replaced_bolt_on), "degisen"
    return 0.0, None


def damage_adjustment(
    facts: FactSheet,
    priors: DamagePriors,
    *,
    k: int | None = None,
    cosmetic_allowance: int = 0,
) -> tuple[float, list[str]]:
    """Fixed damage/tramer effect on value (fraction <= 0) and Turkish notes.

    Part statuses use ``damage_priors``; unknown parts count as 0 (not clean, not damaged).
    Without any part information a known tramer total costs half its share of K (max 5 %).
    ``cosmetic_allowance`` (U17 market ask): the largest cosmetic effects (paint, local paint,
    PDR, refit) of up to that many bolt-on panels are not deducted - the typical sahibinden car
    of the cohort carries that much paint, so its ask is the market for such a car.
    """
    total = 0.0
    counts = {"boyali": 0, "degisen": 0, "hafif": 0}
    effects: list[tuple[float, str, bool]] = []
    for part, dp in facts.damage.items():
        effect, kind = part_effect(Part(part), dp.status, priors)
        if kind is not None and effect < 0:
            cosmetic = Part(part) in _BOLT_ON and dp.status in _COSMETIC_WORK
            effects.append((effect, kind, cosmetic))
    cosmetic_effects = sorted((e for e in effects if e[2]), key=lambda e: e[0])  # most negative first
    allowed = cosmetic_effects[: max(0, cosmetic_allowance)]
    excused = 0
    for item in effects:
        if item in allowed:
            allowed.remove(item)
            excused += 1
            continue
        total += item[0]
        counts[item[1]] += 1
    notes: list[str] = []
    if excused:
        notes.append(
            f"{excused} civatalı parçadaki boya/lokal boya piyasa normali sayıldı (benzer ilanların çoğunda var)"
        )
    # 'Without any part information': panels excused by the U17 cosmetic allowance are part
    # information too (the tramer most likely paid for them), so they never trigger this fallback.
    if not any(counts.values()) and not excused and facts.tramer is not None and k:
        tramer_total = facts.tramer.known_total
        if tramer_total:
            effect = -min(0.05, 0.5 * tramer_total / k)
            if effect < -0.001:
                total += effect
                notes.append(f"Tramer ({format_tl(tramer_total)} TL) için %{format_pct(effect * 100)} düzeltme")
    total = max(MAX_DAMAGE, total)
    if any(counts.values()):
        parts = []
        if counts["boyali"]:
            parts.append(f"{counts['boyali']} boyalı")
        if counts["degisen"]:
            parts.append(f"{counts['degisen']} değişen")
        if counts["hafif"]:
            parts.append(f"{counts['hafif']} hafif işlemli")
        notes.append(f"Hasar düzeltmesi %{format_pct(total * 100)} ({', '.join(parts)} parça)")
    return total, notes


# =========================================================================== residual statistics


@dataclass(frozen=True)
class _Resid:
    e: float
    x: float  # km-curve position (10k units from the target's reference km)
    km: float
    batch: str | None = None
    count: int = 1


def _collapse_batches(items: list[_Resid]) -> tuple[list[_Resid], int]:
    """A fleet batch counts as one comp (median residual). Returns (items, batches collapsed)."""
    singles = [r for r in items if not r.batch]
    groups: dict[str, list[_Resid]] = {}
    for r in items:
        if r.batch:
            groups.setdefault(r.batch, []).append(r)
    merged = [
        _Resid(
            e=statistics.median(m.e for m in members),
            x=statistics.median(m.x for m in members),
            km=statistics.median(m.km for m in members),
            batch=key,
            count=len(members),
        )
        for key, members in groups.items()
    ]
    collapsed = sum(1 for members in groups.values() if len(members) > 1)
    return singles + merged, collapsed


def _drop_outliers(items: list[_Resid]) -> tuple[list[_Resid], int]:
    """IQR rule (Q1 - 1.5 IQR, Q3 + 1.5 IQR) when there are >= 5 comps (BETAM-style cleaning)."""
    if len(items) < 5:
        return items, 0
    q1, _, q3 = statistics.quantiles([r.e for r in items], n=4, method="inclusive")
    iqr = max(q3 - q1, 0.02)
    low, high = q1 - 1.5 * iqr, q3 + 1.5 * iqr
    kept = [r for r in items if low <= r.e <= high]
    return kept, len(items) - len(kept)


def _theil_sen(points: Sequence[tuple[float, float]]) -> float | None:
    slopes = [
        (y2 - y1) / (x2 - x1)
        for i, (x1, y1) in enumerate(points)
        for (x2, y2) in points[i + 1 :]
        if abs(x2 - x1) > 1e-9
    ]
    return statistics.median(slopes) if slopes else None


def _learn_km_beta(items: list[_Resid]) -> float:
    """Correction of the prior km slope (log units per curve unit), shrunk toward 0."""
    if len(items) < MIN_COMPS_FOR_SLOPE:
        return 0.0
    kms = [r.km for r in items]
    if max(kms) - min(kms) < MIN_KM_SPREAD_FOR_SLOPE:
        return 0.0
    beta = _theil_sen([(r.x, r.e) for r in items])
    if beta is None:
        return 0.0
    return beta * len(items) / (len(items) + SLOPE_PRIOR_WEIGHT)


def _mad_sigma(values: Sequence[float], centre: float) -> float:
    return MAD_TO_SIGMA * statistics.median(abs(v - centre) for v in values)


def _confidence(n: int, sigma: float, *, has_k: bool, min_comps: int) -> Confidence:
    if n < min_comps:
        return Confidence.LOW
    if has_k and n >= HIGH_CONFIDENCE_MIN_COMPS and sigma <= HIGH_CONFIDENCE_MAX_SIGMA:
        return Confidence.HIGH
    return Confidence.MEDIUM


def _round_tl(value: float) -> int:
    """Round half up to whole thousands (stable messages; < 0.1 pp effect on r)."""
    return int(math.floor(value / 1000.0 + 0.5)) * 1000


# =========================================================================== estimation


@dataclass(frozen=True)
class _Ctx:
    prior: KaskoRatioPriorFile
    ext: PriorExtensions
    knots: tuple[int, ...]
    min_sigma: float
    as_of: datetime
    aliases: Mapping[str, Sequence[str]] = field(default_factory=dict)

    def resolve(self, subject: Subject) -> tuple[RatioPrior, str]:
        return resolve_prior(self.prior, subject, self.ext, aliases=self.aliases)

    def ratio(self, p: RatioPrior, model_year: int | None, km: float, seller: SellerType) -> float:
        return prior_ratio(p, model_year=model_year, km=km, seller=seller, prior_file=self.prior,
                           knots=self.knots, factors=self.ext.km_segment_factors)

    def comp_km(self, comp: Comp) -> float:
        if comp.km is not None:
            return float(comp.km)
        return float(typical_km(comp.model_year, self.as_of, self.ext.typical_km_per_year))


def estimate_fair_value(
    listing: Listing,
    facts: FactSheet,
    comps: Sequence[Comp],
    *,
    k: int | None,
    prior: KaskoRatioPriorFile,
    settings: Settings,
    row_level: bool = False,
    variant_key: str | None = None,
    as_of: datetime | None = None,
    catalog: ModelsFile | None = None,
) -> FairValue | None:
    """Fair value band for the listing; ``None`` when neither K nor comps are available.

    ``catalog`` (optional) enables the models.yaml family-key alias fallback of
    :func:`resolve_prior` for the target and the comps.
    """
    vs = settings.valuation
    ctx = _Ctx(prior=prior, ext=prior_extensions(prior), knots=tuple(vs.km_knots), min_sigma=vs.min_sigma,
               as_of=as_of or now(), aliases=family_prior_aliases(catalog))
    subject = subject_from_listing(listing, variant_key)
    t_prior, t_key = ctx.resolve(subject)
    notes: list[str] = []
    if listing.km is not None:
        t_km = float(listing.km)
    else:
        t_km = float(typical_km(listing.model_year, ctx.as_of, ctx.ext.typical_km_per_year))
        notes.append(f"Kilometre bilinmiyor: {format_tl(t_km)} km varsayıldı")
    seller = listing.seller_type
    usable = [c for c in comps if c.price_cash > 0 and (listing.id is None or c.listing_id != listing.id)]

    if k is not None and k > 0:
        result = _estimate_with_k(listing, usable, k=k, t_prior=t_prior, t_key=t_key, t_km=t_km, seller=seller,
                                  ctx=ctx, settings=settings)
    else:
        result = _estimate_without_k(listing, usable, t_prior=t_prior, t_km=t_km, seller=seller, ctx=ctx,
                                     settings=settings)
    if result is None:
        return None
    clean, n, sigma, method, extra_notes = result
    notes.extend(extra_notes)
    offset = prior.seller_offsets.get(seller, 0.0)
    if offset:
        notes.append(f"Satıcı tipi ({seller.label_tr}) için önsel fark %{format_pct(offset * 100, digits=0)}")

    damage = 0.0
    p50_clean: int | None = None
    if not row_level:
        damage, damage_notes = damage_adjustment(
            facts, prior.damage_priors, k=k, cosmetic_allowance=COSMETIC_ALLOWANCE
        )
        if damage < 0:
            # Decision row 4 compares the price with the clean (undamaged) p50 (spec 6.6).
            p50_clean = _round_tl(clean[1])
            clean_note = f"temiz araç p50: {format_tl(p50_clean)} TL"
            if damage_notes:
                damage_notes[-1] += f" — {clean_note}"
            else:
                damage_notes.append(f"Hasar düzeltmesi %{format_pct(damage * 100)} — {clean_note}")
        notes.extend(damage_notes)
    factor = 1.0 + damage
    p25, p50, p75 = (_round_tl(v * factor) for v in clean)
    confidence = _confidence(n, sigma, has_k=bool(k), min_comps=vs.min_comps)
    if confidence is Confidence.LOW and n > 0:  # n == 0 already says 'Emsal yok ... fiyat güveni düşük'
        notes.append(f"Fiyat güveni düşük: {n} emsal var, en az {vs.min_comps} gerekir")
    return FairValue(
        p25=min(p25, p50),
        p50=p50,
        p75=max(p75, p50),
        n=n,
        confidence=confidence,
        method=method,
        k=k if k else None,
        ratio_p50=round(p50 / k, 4) if k else None,
        notes=notes,
        p50_clean=p50_clean,
    )


def _estimate_with_k(
    listing: Listing,
    comps: Sequence[Comp],
    *,
    k: int,
    t_prior: RatioPrior,
    t_key: str,
    t_km: float,
    seller: SellerType,
    ctx: _Ctx,
    settings: Settings,
) -> tuple[tuple[float, float, float], int, float, str, list[str]]:
    notes: list[str] = []
    mu0 = math.log(ctx.ratio(t_prior, listing.model_year, t_km, seller))
    x_t = km_curve_units(t_prior.reference_km, t_km, ctx.knots, ctx.ext.km_segment_factors)
    residuals: list[_Resid] = []
    no_k = 0
    for comp in comps:
        if not comp.k:
            no_k += 1
            continue
        ratio = comp.price_cash / comp.k
        if not RATIO_MIN <= ratio <= RATIO_MAX:
            continue
        c_prior, _ = ctx.resolve(subject_from_comp(comp))
        c_km = ctx.comp_km(comp)
        c_year = comp.model_year if comp.model_year is not None else listing.model_year
        expected = ctx.ratio(c_prior, c_year, c_km, comp.seller_type)
        residuals.append(
            _Resid(
                e=math.log(ratio) - math.log(expected),
                x=km_curve_units(t_prior.reference_km, c_km, ctx.knots, ctx.ext.km_segment_factors),
                km=c_km,
                batch=comp.batch_key,
            )
        )
    residuals, batches = _collapse_batches(residuals)
    residuals, outliers = _drop_outliers(residuals)
    n = len(residuals)
    n0 = t_prior.prior_weight
    beta = _learn_km_beta(residuals)
    adjusted = [r.e - beta * (r.x - x_t) for r in residuals]
    e_hat = statistics.median(adjusted) if adjusted else 0.0
    weight = n / (n + n0)
    mu = mu0 + weight * e_hat
    sigma0 = prior_sigma(t_prior, ctx.min_sigma)
    sigma_data = _mad_sigma(adjusted, e_hat) if n >= 2 else sigma0
    sigma = max(ctx.min_sigma, math.sqrt((n * sigma_data**2 + n0 * sigma0**2) / (n + n0)))
    clean = (k * math.exp(mu - Z_QUARTILE * sigma), k * math.exp(mu), k * math.exp(mu + Z_QUARTILE * sigma))

    base = t_prior.by_model_year.get(listing.model_year, t_prior.ratio_p50) if listing.model_year else t_prior.ratio_p50
    if n == 0:
        method = "tsb_prior"
        notes.append(
            f"Emsal yok: TSB kasko değeri ({format_tl(k)} TL) × önsel oran ({t_key}: "
            f"{base:.2f} @ {t_prior.reference_km // 1000} bin km) — fiyat güveni düşük"
        )
    else:
        method = "comps_tsb"
        window = settings.valuation.comps_window_days
        notes.append(
            f"{n} emsal (son {window} gün, model yılı ±1); piyasa önsel orana göre "
            f"%{format_pct((math.exp(e_hat) - 1) * 100)} (ağırlık %{round(weight * 100)})"
        )
    if no_k:
        notes.append(f"{no_k} emsalin kasko değeri bilinmediği için kullanılmadı")
    if batches:
        notes.append(f"{batches} filo partisi tek emsal sayıldı")
    if outliers:
        notes.append(f"{outliers} aykırı emsal çıkarıldı")
    if beta:
        notes.append("Kilometre eğimi emsallerle güncellendi")
    return clean, n, sigma, method, notes


def _estimate_without_k(
    listing: Listing,
    comps: Sequence[Comp],
    *,
    t_prior: RatioPrior,
    t_km: float,
    seller: SellerType,
    ctx: _Ctx,
    settings: Settings,
) -> tuple[tuple[float, float, float], int, float, str, list[str]] | None:
    """No K for the target: comps' prices moved to the target via prior ratios and year steps."""
    if not comps:
        return None
    t_ratio = ctx.ratio(t_prior, listing.model_year, t_km, seller)
    items: list[_Resid] = []
    for comp in comps:
        c_prior, _ = ctx.resolve(subject_from_comp(comp))
        c_km = ctx.comp_km(comp)
        c_year = comp.model_year if comp.model_year is not None else listing.model_year
        shift = math.log(t_ratio) - math.log(ctx.ratio(c_prior, c_year, c_km, comp.seller_type))
        if listing.model_year is not None and c_year is not None:
            shift += (listing.model_year - c_year) * math.log(1.0 + YEAR_STEP)
        items.append(_Resid(e=math.log(comp.price_cash) + shift, x=0.0, km=c_km, batch=comp.batch_key))
    items, batches = _collapse_batches(items)
    items, outliers = _drop_outliers(items)
    n = len(items)
    if n == 0:
        return None
    values = [r.e for r in items]
    mu = statistics.median(values)
    n0 = t_prior.prior_weight
    sigma0 = prior_sigma(t_prior, ctx.min_sigma)
    sigma_data = _mad_sigma(values, mu) if n >= 2 else sigma0
    sigma = max(ctx.min_sigma, math.sqrt((n * sigma_data**2 + n0 * sigma0**2) / (n + n0)))
    clean = (math.exp(mu - Z_QUARTILE * sigma), math.exp(mu), math.exp(mu + Z_QUARTILE * sigma))
    notes = [f"Kasko değeri yok: yalnız {n} emsalin fiyatı kullanıldı"]
    if batches:
        notes.append(f"{batches} filo partisi tek emsal sayıldı")
    if outliers:
        notes.append(f"{outliers} aykırı emsal çıkarıldı")
    return clean, n, sigma, "comps_only", notes


def relative_price(price_cash: int, fair_value: FairValue) -> float:
    """r = price_cash / p50 - 1 (fraction; negative = below fair value)."""
    if fair_value.p50 <= 0:
        raise ValueError("fair value p50 must be positive")
    return price_cash / fair_value.p50 - 1.0


def clean_p50(fair_value: FairValue) -> int:
    """p50 of the same car without damage deductions (decision row 4 'vs clean p50').

    Read from ``p50_clean`` once FairValue has that field (contract change request), else from
    the damage note written by :func:`estimate_fair_value`; equals p50 when nothing was deducted.
    """
    explicit = getattr(fair_value, "p50_clean", None)
    if isinstance(explicit, int) and explicit > 0:
        return explicit
    for note in fair_value.notes:
        m = _CLEAN_P50_NOTE.search(note)
        if m:
            return int(m.group(1).replace(".", ""))
    return fair_value.p50


def relative_price_clean(price_cash: int, fair_value: FairValue) -> float:
    """r against the clean (undamaged) p50."""
    base = clean_p50(fair_value)
    if base <= 0:
        raise ValueError("fair value p50 must be positive")
    return price_cash / base - 1.0


def effective_threshold(tier: Tier, *, row_level: bool, distance_pp: float, settings: Settings) -> float:
    """Tier threshold (detail or row table) made stricter by distance, as a fraction.

    Example: P1 detail -8 pp, 450 km (+4 pp) -> -0.12.
    """
    table = settings.thresholds.row if row_level else settings.thresholds.detail
    return (table.pp_for(tier) - distance_pp) / 100.0


# =========================================================================== database


def _batch_key(source: str, tsb_key: str | None, package: str | None, model_year: int | None,
               color: str | None) -> str:
    variant = tsb_key or " ".join(vehicle_tokens(package)) or "?"
    return f"{source}|{variant}|{model_year}|{' '.join(vehicle_tokens(color))}"


_COMPS_SQL = """
SELECT l.id, l.family_key, l.model_year, l.km AS listing_km, l.tsb_key, l.seller_type, l.source,
       l.visibility, l.make, l.model, l.body, l.package_text, l.engine_text, l.title, l.fuel, l.color,
       l.gearbox_raw, l.gearbox_class,
       o.price_cash, o.km AS obs_km, o.channel, o.observed_at
FROM listing l
JOIN observation o ON o.id = (
    SELECT o2.id FROM observation o2
    WHERE o2.listing_id = l.id AND o2.price_cash IS NOT NULL AND o2.price_cash > 0
      AND (o2.price_status IS NULL OR o2.price_status IN ('nakit', 'kdv_haric'))
    ORDER BY o2.observed_at DESC, o2.id DESC LIMIT 1)
WHERE l.family_key = ? AND l.model_year BETWEEN ? AND ?
  AND l.visibility IN ('full_inventory', 'alert_only')
  AND l.last_seen >= ?
  AND (? IS NULL OR l.id <> ?)
ORDER BY o.observed_at DESC
"""


def _enum_or(enum_cls: Any, value: Any, default: Any) -> Any:
    try:
        return enum_cls(value)
    except ValueError:
        return default


async def _comp_tsb_key(resolver: TsbKeyResolver, row: Mapping[str, Any]) -> str | None:
    """TSB key from a stored comp's own text when the pipeline never set one (never raises: a
    comp without K is skipped, it must not break the evaluation)."""
    if row["model_year"] is None:
        return None
    try:
        item = Listing(
            id=row["id"],
            source=_enum_or(ListingSource, row["source"], ListingSource.USER),
            source_listing_id=str(row["id"]),
            visibility=_enum_or(Visibility, row["visibility"], Visibility.ALERT_ONLY),
            make=row["make"],
            model=row["model"],
            body=row["body"],
            package_text=row["package_text"],
            engine_text=row["engine_text"],
            title=row["title"],
            fuel=row["fuel"],
            gearbox_raw=row["gearbox_raw"],
            gearbox_class=_enum_or(GearboxClass, row["gearbox_class"], GearboxClass.UNKNOWN),
            model_year=row["model_year"],
            family_key=row["family_key"],
        )
        return await resolver.tsb_key(item)
    except Exception:  # noqa: BLE001 - optional valuation data
        log.debug("TSB key lookup failed for comp listing %s", row["id"], exc_info=True)
        return None


async def load_comps(
    db: Database,
    family_key: str,
    model_year: int,
    *,
    window_days: int,
    exclude_listing_id: int | None = None,
    as_of: datetime | None = None,
    catalog: ModelsFile | None = None,
) -> list[Comp]:
    """Comparable observations of the family, model year +-1, within the window.

    Includes alert rows, corporate rows and user list screens (visibility alert_only /
    full_inventory) at their latest cash price, removed listings too while last seen inside the
    window; single user submissions (visibility user_submitted) are excluded. K comes from the
    listing's ``tsb_key`` (newest TSB revision, year-smoothed); a listing without one (the
    pipeline stores it only after F1-F4 pass, so e.g. asks outside the price band have none) gets
    its key from the TSB matcher on its own text (:class:`TsbKeyResolver`; family brand codes and
    patterns when ``catalog`` is given). Corporate rows get a batch key (fleet batches).
    """
    cutoff = to_db((as_of or now()) - timedelta(days=window_days))
    rows = await db.fetchall(
        _COMPS_SQL, (family_key, model_year - 1, model_year + 1, cutoff, exclude_listing_id, exclude_listing_id)
    )
    resolver = TsbKeyResolver(db, catalog=catalog)
    k_cache: dict[tuple[str | None, int | None], int | None] = {}
    comps: list[Comp] = []
    for r in rows:
        tsb_key = r["tsb_key"] or await _comp_tsb_key(resolver, r)
        key = (tsb_key, r["model_year"])
        if key not in k_cache:
            k_cache[key] = await tsb_mod.get_k_by_key(db, tsb_key, r["model_year"], smooth=True)
        try:
            seller = SellerType(r["seller_type"])
        except ValueError:
            seller = SellerType.UNKNOWN
        try:
            channel: Channel | str = Channel(r["channel"])
        except ValueError:
            channel = str(r["channel"])
        text = " ".join(
            str(v) for v in (r["make"], r["model"], r["body"], r["package_text"], r["engine_text"], r["title"]) if v
        )
        comps.append(
            Comp(
                listing_id=r["id"],
                family_key=r["family_key"],
                model_year=r["model_year"],
                km=r["obs_km"] if r["obs_km"] is not None else r["listing_km"],
                price_cash=r["price_cash"],
                k=k_cache[key],
                seller_type=seller,
                channel=channel,
                observed_at=from_db(r["observed_at"]) or now(),
                row_level=channel in (Channel.IMAP, Channel.USER_SCREEN),
                batch_key=(
                    _batch_key(r["source"], tsb_key, r["package_text"], r["model_year"], r["color"])
                    if seller is SellerType.CORPORATE_FIXED
                    else None
                ),
                make=r["make"],
                text=text,
                fuel=r["fuel"],
                tsb_key=tsb_key,
            )
        )
    return comps


async def fair_value_for_listing(
    db: Database,
    listing: Listing,
    facts: FactSheet,
    *,
    k: int | None,
    prior: KaskoRatioPriorFile,
    settings: Settings,
    row_level: bool = False,
    variant_key: str | None = None,
    as_of: datetime | None = None,
    catalog: ModelsFile | None = None,
) -> FairValue | None:
    """Pipeline helper: :func:`load_comps` (when family and model year are known) +
    :func:`estimate_fair_value`. Pass ``catalog`` (the loaded models.yaml) so comps get their
    family's TSB brand codes/patterns and priors fall back to the family-key aliases."""
    comps: list[Comp] = []
    if listing.family_key and listing.model_year is not None:
        comps = await load_comps(
            db,
            listing.family_key,
            listing.model_year,
            window_days=settings.valuation.comps_window_days,
            exclude_listing_id=listing.id,
            as_of=as_of,
            catalog=catalog,
        )
    return estimate_fair_value(
        listing, facts, comps, k=k, prior=prior, settings=settings, row_level=row_level,
        variant_key=variant_key, as_of=as_of, catalog=catalog,
    )


def with_variant(listing: Listing, variant_key: str | None) -> Listing:
    """Copy of the listing carrying ``variant_key`` in ``extra`` (used by prior resolution)."""
    if not variant_key:
        return listing
    return listing.model_copy(update={"extra": {**listing.extra, "variant_key": variant_key}})


__all__ = [
    "Comp",
    "PriorExtensions",
    "PriorRule",
    "Subject",
    "clean_p50",
    "damage_adjustment",
    "effective_threshold",
    "estimate_fair_value",
    "fair_value_for_listing",
    "family_prior_aliases",
    "km_curve_units",
    "load_comps",
    "prior_extensions",
    "prior_ratio",
    "prior_sigma",
    "relative_price",
    "relative_price_clean",
    "resolve_prior",
    "rule_matches",
    "subject_from_comp",
    "subject_from_listing",
    "typical_km",
    "with_variant",
]
