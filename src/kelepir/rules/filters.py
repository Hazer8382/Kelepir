"""F1-F4 hard filters (spec 0). Owner: C (rules). Failures are NOT shown (counted, Elenenler).

- F1: tier X (models.yaml X list, excluded brand, problem engine/gearbox) -> fail. Unlisted
  automatic -> P4 (pass). Data errors never fail F1 (they become flags/questions).
- F2: cash price known and outside 950k-1.3M -> fail. Bait/placeholder/unknown price -> pass
  (decision row 2 handles it). Only a confidently read, plausible price fails (listing 3394, decision
  2026-11-30: a single uncertain number never eliminates a car): a weak read (an unlabelled amount
  from free text, ``Listing.extra['price_source']``) or an amount no car costs passes with an F2
  flag and the price question. A fail names the price read and where it was read.
- F3: gearbox amt/manual -> fail; unknown -> pass + question.
- F4: heavy damage record (Ağır Hasar Kayıtlı: Evet, pert/çekme/hurda), LPG of any kind
  (removed -> fail when rules.f4.lpg_removed_rejects), taxi/commercial history, MA plate,
  ÖTV-exempt < 5 years, sale by proxy (vekaletle). Only R-level evidence fails F4; ambiguous
  keyword hits become F2 questions. Flood/fire is NOT an F4 item (spec 0 F4 list); it is an F5
  record (spec 6.1 'Records' row: R, shown as ALINMAZ with the reason; decision D4) handled in
  rules.decision.

Conventions for callers (decision.evaluate, notify):
- ``FilterResult.flags`` carry a ``severity``: ``F2`` flags are open questions that block ALINIR
  (decision row 7, e.g. ambiguous gearbox, unconfirmed ÖTV age, F1 data errors); ``F1`` flags are
  notes (unlisted model, KDV-hariç price, fleet history).
- ``check_f1`` evaluates ``ModelMatch`` (normalize.generation) and, when ``listing`` and
  ``catalog`` are given, also runs its own X-list matcher over config/models.yaml (brands,
  engine/gearbox/model entries, family/variant/gearbox-option tier X) as a safety net. Matching
  is phrase-based on token boundaries over make, model, package, engine, title and gearbox text
  (never the free description: "önceki aracım THP idi" must not reject).
- An X entry whose year/fuel/gearbox constraint cannot be checked (value unknown) does not fail
  F1; it adds an F2 flag + question instead (no silent drop, no false reject).
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass

from kelepir.config.profile import profile_catalog_data
from kelepir.config.schemas import ModelsFile, RulesFile, XEntry
from kelepir.config.settings import Settings
from kelepir.core.enums import FilterStep, GearboxClass, KeywordGroup, LpgState, PriceStatus, Severity, Tier
from kelepir.core.models import (
    FactSheet,
    FilterResult,
    KeywordHit,
    Listing,
    ModelMatch,
    PriceInfo,
    Question,
    Reason,
)
from kelepir.core.timeutil import now
from kelepir.normalize.generation import brand_reason
from kelepir.normalize.price_status import MIN_ASKING_PRICE_TL, WEAK_PRICE_SOURCES, price_source_text
from kelepir.rules._text import contains_phrase, same_name
from kelepir.rules.focus import focus_member, focus_reject
from kelepir.rules.labels import tl_text

# --------------------------------------------------------------------------- helpers


def dedupe_questions(questions: Sequence[Question]) -> list[Question]:
    """Unique by code (lowest priority wins), sorted by priority then code."""
    best: dict[str, Question] = {}
    for q in questions:
        current = best.get(q.code)
        if current is None or q.priority < current.priority:
            best[q.code] = q
    return sorted(best.values(), key=lambda q: (q.priority, q.code))


def dedupe_reasons(reasons: Sequence[Reason]) -> list[Reason]:
    """Unique by (code, message), first occurrence kept."""
    seen: set[tuple[str, str]] = set()
    out: list[Reason] = []
    for r in reasons:
        key = (r.code, r.message)
        if key not in seen:
            seen.add(key)
            out.append(r)
    return out


def _with(reason: Reason, *, step: FilterStep, severity: Severity) -> Reason:
    return reason.model_copy(update={"step": reason.step or step, "severity": reason.severity or severity})


# --------------------------------------------------------------------------- F1


def _search_text(listing: Listing) -> str:
    fields = (
        listing.make,
        listing.model,
        listing.package_text,
        listing.engine_text,
        listing.title,
        listing.gearbox_raw,
    )
    return " | ".join(f for f in fields if f)


# Engine/fuel tokens that prove the power train (canonical fuel): a listing with one of these is
# not an EV even without a fuel field (review M5). Hybrid tokens first ('1.8 Hybrid' is a
# petrol hybrid). 'e-tech' is ambiguous (Renault E-Tech hybrid vs E-Tech Electric) and missing.
_ENGINE_FUEL_TOKENS: tuple[tuple[str, str], ...] = (
    *((t, "hibrit") for t in ("hybrid", "hibrit", "e:hev")),
    *((t, "dizel") for t in ("dci", "blue dci", "bluedci", "tdi", "multijet", "m.jet", "mjet", "crdi", "bluehdi",
                             "hdi", "ecoblue", "tdci", "cdti", "d-4d", "dizel", "diesel")),
    *((t, "benzin") for t in ("tce", "tsi", "tfsi", "e-torq", "etorq", "vvt-i", "vvti", "dual vvt-i", "valvematic",
                              "mpi", "gdi", "t-gdi", "puretech", "thp", "ecoboost", "i-vtec", "vtec", "skyactiv",
                              "ecotec", "boosterjet", "dualjet", "sce", "benzinli", "benzin")),
)


@dataclass(frozen=True)
class FuelEvidence:
    """What is known about the fuel: an explicit value or the variant's possible fuels."""

    values: tuple[str, ...]
    explicit: bool
    source: str


def resolve_fuel(
    listing: Listing,
    facts: FactSheet | None = None,
    match: ModelMatch | None = None,
    catalog: ModelsFile | None = None,
) -> FuelEvidence | None:
    """Fuel for X-list checks: listing field, then a fuel fact (note/EXTRACT), then the matched
    variant's fuel list (models.yaml), then ICE/hybrid engine tokens; ``None`` = unknown."""
    if listing.fuel and listing.fuel.strip():
        return FuelEvidence((listing.fuel,), True, "ilan")
    stated = facts.values.get("fuel") if facts is not None else None
    if isinstance(stated, str) and stated.strip():
        return FuelEvidence((stated,), True, "olgu")
    if match is not None and catalog is not None and match.family_key and match.variant_key:
        family = catalog.family(match.family_key)
        variant = family.variant(match.variant_key) if family is not None else None
        if variant is not None and variant.fuel:
            return FuelEvidence(tuple(variant.fuel), False, "model listesi")
    text = " | ".join(f for f in (listing.engine_text, listing.package_text, listing.model, listing.title) if f)
    fuel = next((f for t, f in _ENGINE_FUEL_TOKENS if contains_phrase(text, t)), None)
    if fuel is not None:
        return FuelEvidence((fuel,), True, "motor adı")
    return None


def _fuel_status(entry: XEntry, fuel: FuelEvidence | None) -> str:
    """``match`` / ``no`` / ``unknown`` for an X entry's fuel constraint."""
    if fuel is None:
        return "unknown"
    hits = [any(contains_phrase(value, f) for f in entry.fuel) for value in fuel.values]
    if fuel.explicit:
        return "match" if any(hits) else "no"
    if not any(hits):
        return "no"  # none of the variant's fuels is excluded
    return "match" if all(hits) else "unknown"


def _x_entry_status(
    entry: XEntry, listing: Listing, text: str, fuel: FuelEvidence | None = None
) -> tuple[str, list[str]]:
    """``("match"|"maybe"|"no", unknown_fields)`` for one X entry (all given constraints AND)."""
    constrained = bool(
        entry.makes
        or entry.models
        or entry.tokens
        or entry.fuel
        or entry.gearbox_classes
        or not entry.years.is_open
    )
    if not constrained:
        return "no", []
    if entry.makes:
        if listing.make:
            if not any(same_name(m, listing.make) for m in entry.makes):
                return "no", []
        elif not any(contains_phrase(text, m) for m in entry.makes):
            return "no", []
    if entry.models:
        model_text = " | ".join(f for f in (listing.model, listing.title, listing.package_text) if f)
        if not any(same_name(m, listing.model) or contains_phrase(model_text, m) for m in entry.models):
            return "no", []
    if entry.tokens and not any(contains_phrase(text, t) for t in entry.tokens):
        return "no", []
    unknown: list[str] = []
    if not entry.years.is_open:
        if listing.model_year is None:
            unknown.append("model yılı")
        elif not entry.years.contains(listing.model_year):
            return "no", []
    if entry.fuel:
        fuel_state = _fuel_status(entry, fuel if fuel is not None else resolve_fuel(listing))
        if fuel_state == "unknown":
            unknown.append("yakıt")
        elif fuel_state == "no":
            return "no", []
    if entry.gearbox_classes:
        if listing.gearbox_class in entry.gearbox_classes:
            pass  # includes an explicit 'unknown' in the entry (unknown gearbox counts as a match)
        elif listing.gearbox_class is GearboxClass.UNKNOWN:
            unknown.append("şanzıman")
        else:
            return "no", []
    return ("maybe" if unknown else "match"), unknown


def find_x_reasons(
    listing: Listing,
    catalog: ModelsFile,
    *,
    facts: FactSheet | None = None,
    match: ModelMatch | None = None,
) -> tuple[list[Reason], list[Reason], list[Question]]:
    """X-list check over config/models.yaml: ``(x_reasons, f2_flags, questions)``.

    Fuel constraints use :func:`resolve_fuel` (listing field, fuel fact, variant fuel list,
    engine tokens), so a Clio 1.0 TCe without a fuel field is not asked 'is it electric?'.
    """
    reasons: list[Reason] = []
    flags: list[Reason] = []
    questions: list[Question] = []
    x = catalog.x
    if listing.make and any(same_name(b, listing.make) for b in x.brands):
        reasons.append(
            Reason(
                code="x_marka",
                message=f"{listing.make}: {brand_reason(listing.make, catalog)}",
                severity=Severity.R,
                step=FilterStep.F1,
            )
        )
    text = _search_text(listing)
    fuel = resolve_fuel(listing, facts, match, catalog)
    for entry in (*x.engines, *x.gearboxes, *x.models):
        status, unknown = _x_entry_status(entry, listing, text, fuel)
        if status == "match":
            reasons.append(
                Reason(code=f"x_{entry.id}", message=entry.reason, severity=Severity.R, step=FilterStep.F1)
            )
        elif status == "maybe":
            flags.append(
                Reason(
                    code=f"x_olasi_{entry.id}",
                    message=f"kapsam dışı olabilir: {entry.reason} ({', '.join(unknown)} teyit edilmeli)",
                    severity=Severity.F2,
                    step=FilterStep.F1,
                )
            )
            questions.append(
                Question(
                    code=f"soru_x_{entry.id}",
                    text=f"{', '.join(unknown).capitalize()} nedir? ({entry.reason})",
                    priority=14,
                )
            )
    return reasons, flags, questions


def _catalog_tier_x(match: ModelMatch | None, listing: Listing, catalog: ModelsFile) -> list[Reason]:
    """Tier X declared on the matched family, variant or the listing's gearbox option."""
    if match is None or match.family_key is None:
        return []
    family = catalog.family(match.family_key)
    if family is None:
        return []
    label = f"{family.make} {family.model} ({family.generation})"
    reasons: list[Reason] = []
    if family.tier is Tier.X:
        reasons.append(
            Reason(code=f"x_aile_{family.key}", message=f"{label}: listede kapsam dışı", severity=Severity.R,
                   step=FilterStep.F1)
        )
    variant = family.variant(match.variant_key) if match.variant_key else None
    if variant is not None:
        if variant.tier is Tier.X:
            reasons.append(
                Reason(code=f"x_varyant_{variant.key}", message=f"{label} {variant.engine}: kapsam dışı",
                       severity=Severity.R, step=FilterStep.F1)
            )
        if listing.gearbox_class is not GearboxClass.UNKNOWN:
            year_options = variant.options_for_year(listing.model_year)
            options = [o for o in year_options if o.gearbox is listing.gearbox_class]
            if options and all(o.tier is Tier.X for o in options):
                reasons.append(
                    Reason(
                        code=f"x_sanziman_{variant.key}_{listing.gearbox_class.value}",
                        message=f"{label} {variant.engine} {listing.gearbox_class.label_tr}: kapsam dışı",
                        severity=Severity.R,
                        step=FilterStep.F1,
                    )
                )
    return reasons


def profile_scope(
    listing: Listing,
    catalog: ModelsFile,
    *,
    match: ModelMatch | None = None,
    facts: FactSheet | None = None,
) -> tuple[list[Reason], list[Reason]]:
    """Profile filters on the catalog (``kelepir.config.profile``): ``(fail_reasons, risky_flags)``.

    - ``makes`` allowlist: a known make outside the list fails F1 (an unknown make passes).
    - ``show_risky``: an X entry the user still wants to see (removed from the X list by the
      profile) gives an F1 warning flag with its reason; so does a lifted tier-X family.
    No profile = nothing (today's behaviour)."""
    data = profile_catalog_data(catalog)
    if data is None:
        return [], []
    fails: list[Reason] = []
    if not data.make_allowed(listing.make):
        fails.append(Reason(code="x_marka_secim", message=f"{listing.make}: Ayarlar'da seçilen markalar arasında değil",
                            severity=Severity.R, step=FilterStep.F1))
    risky: list[Reason] = []
    if data.risky:
        text = _search_text(listing)
        fuel = resolve_fuel(listing, facts, match, catalog)
        for entry in data.risky:
            status, _unknown = _x_entry_status(entry, listing, text, fuel)
            if status != "no":
                maybe = " (olabilir)" if status == "maybe" else ""
                risky.append(Reason(code=f"riskli_{entry.id}", message=f"⚠️ riskli{maybe}: {entry.reason}",
                                    severity=Severity.F1, step=FilterStep.F1))
    family_key = match.family_key if match is not None else None
    if family_key and family_key in data.risky_families:
        risky.append(Reason(code=f"riskli_aile_{family_key}", message=f"⚠️ riskli: {data.risky_families[family_key]}",
                            severity=Severity.F1, step=FilterStep.F1))
    return fails, dedupe_reasons(risky)


def check_year(listing: Listing, settings: Settings) -> FilterResult:
    """Profile model-year range (settings ``filters.year_min`` / ``year_max``; none = no rule).
    Only a known model year outside the range fails (F1, hidden); an unknown year passes."""
    rng = settings.filters
    year = listing.model_year
    if year is None or (rng.year_min is None and rng.year_max is None):
        return FilterResult.ok()
    if (rng.year_min is not None and year < rng.year_min) or (rng.year_max is not None and year > rng.year_max):
        span = f"{rng.year_min or ''}–{rng.year_max or ''}"
        return FilterResult.fail(
            FilterStep.F1,
            [Reason(code="f1_yil_araligi", message=f"model yılı {year}: Ayarlar'daki yıl aralığı dışında ({span})",
                    severity=Severity.R, step=FilterStep.F1)],
        )
    return FilterResult.ok()


def check_f1(
    match: ModelMatch | None,
    *,
    listing: Listing | None = None,
    catalog: ModelsFile | None = None,
    facts: FactSheet | None = None,
) -> FilterResult:
    """F1 model list check (tier X fails; result carries the tier)."""
    reasons: list[Reason] = []
    flags: list[Reason] = []
    questions: list[Question] = []
    if match is not None:
        reasons.extend(match.x_reasons)
        if match.tier is Tier.X and not match.x_reasons:
            reasons.append(Reason(code="x_model", message="model listesinde kapsam dışı (X)"))
    if listing is not None and catalog is not None:
        x_reasons, x_flags, x_questions = find_x_reasons(listing, catalog, facts=facts, match=match)
        reasons.extend(x_reasons)
        flags.extend(x_flags)
        questions.extend(x_questions)
        reasons.extend(_catalog_tier_x(match, listing, catalog))
    risky: list[Reason] = []
    if listing is not None and catalog is not None:
        make_reasons, risky = profile_scope(listing, catalog, match=match, facts=facts)
        reasons.extend(make_reasons)
    reasons = dedupe_reasons([_with(r, step=FilterStep.F1, severity=Severity.R) for r in reasons])
    if reasons:
        return FilterResult.fail(
            FilterStep.F1, reasons, tier=Tier.X, flags=flags, questions=dedupe_questions(questions)
        )

    if match is not None:
        tier = match.tier
    else:
        tier = catalog.defaults.unlisted_tier if catalog is not None else Tier.P4
    if tier is Tier.X:  # unlisted_tier misconfigured as X: treat as the strictest shown tier
        tier = Tier.P4
    if risky:  # profile show_risky: shown as P3 (never better) with the X reason as a warning
        flags.extend(risky)
        if tier in (Tier.P1, Tier.P2):
            tier = Tier.P3
    if match is None or not match.is_listed:
        flags.append(
            Reason(
                code="f1_listede_yok",
                message=f"model listede yok ({tier.value}): en sıkı fiyat eşiği uygulanır",
                severity=Severity.F1,
                step=FilterStep.F1,
            )
        )
    if match is not None:
        for error in match.data_errors:
            flags.append(_with(error, step=FilterStep.F1, severity=Severity.F2))
            questions.append(
                Question(
                    code=f"soru_veri_{error.code}",
                    text=f"Model yılı / motor / şanzıman bilgisi doğru mu? ({error.message})",
                    priority=13,
                )
            )
        flags.extend(_with(f, step=FilterStep.F1, severity=Severity.F1) for f in match.flags)
        questions.extend(match.questions)
        if match.extension_year:
            year = f" {listing.model_year}" if listing is not None and listing.model_year else ""
            flags.append(
                Reason(
                    code="f1_uzatma_yili",
                    message=f"uzatma yılı{year}: bu model yılı çoğunlukla bütçenin üstünde; "
                    "normal kademe eşiği uygulandı",
                    severity=Severity.F1,
                    step=FilterStep.F1,
                )
            )
    return FilterResult.ok(tier=tier, flags=dedupe_reasons(flags), questions=dedupe_questions(questions))


# --------------------------------------------------------------------------- F2


QUESTION_CASH_PRICE = Question(code="soru_nakit_fiyat", text="Nakit (peşin) fiyatı nedir?", priority=40)


def check_f2(price: PriceInfo | None, settings: Settings, *, source: str | None = None) -> FilterResult:
    """F2 cash price band check.

    ``source`` is where the price was read (``Listing.extra['price_source']``, normalize.price_status
    ``PRICE_SOURCE_*``; None = unknown, a confident read as before). Only a confident, plausible
    cash price can fail F2: a weak read (``WEAK_PRICE_SOURCES``) or an amount below
    ``MIN_ASKING_PRICE_TL`` passes with an F2 flag (no ALINIR) and the price question - a single
    uncertain number never eliminates a car (listing 3394). A fail names the price read and its
    source, so a user's own listing is never dropped silently ('Elendi' line, panel card)."""
    band = settings.price
    if price is None or price.cash is None or not price.status.enters_band:
        questions = []
        if price is None or price.status is PriceStatus.BELIRSIZ:
            questions.append(QUESTION_CASH_PRICE)
        return FilterResult.ok(questions=questions)
    cash = price.cash
    where = price_source_text(source)
    read = f"{tl_text(cash)} ({where})" if where else tl_text(cash)
    if source in WEAK_PRICE_SOURCES or cash < MIN_ASKING_PRICE_TL:
        why = "bir otomobil fiyatı olamaz" if cash < MIN_ASKING_PRICE_TL else "kesin değil"
        return FilterResult.ok(
            flags=[Reason(code="f2_fiyat_teyitsiz",
                          message=f"okunan fiyat {read} {why}: fiyat bandıyla elenmedi, fiyat sorulmalı",
                          severity=Severity.F2, step=FilterStep.F2)],
            questions=[QUESTION_CASH_PRICE],
        )
    flags: list[Reason] = []
    if price.status is PriceStatus.KDV_HARIC:
        flags.append(
            Reason(
                code="f2_kdv_haric",
                message=f"KDV hariç fiyat: nakit karşılığı {tl_text(cash)}",
                severity=Severity.F1,
                step=FilterStep.F2,
            )
        )
    band_text = f"{tl_text(band.band_min)}–{tl_text(band.band_max)}"
    if cash < band.band_min:
        return FilterResult.fail(
            FilterStep.F2,
            [Reason(code="f2_bant_alti", message=f"nakit fiyat {read}: bant altında ({band_text})",
                    severity=Severity.R, step=FilterStep.F2)],
            flags=flags,
        )
    if cash > band.band_max:
        return FilterResult.fail(
            FilterStep.F2,
            [Reason(code="f2_bant_ustu", message=f"nakit fiyat {read}: bant üstünde ({band_text})",
                    severity=Severity.R, step=FilterStep.F2)],
            flags=flags,
        )
    return FilterResult.ok(flags=flags)


# --------------------------------------------------------------------------- F3

QUESTION_GEARBOX = Question(
    code="soru_sanziman",
    text="Şanzıman tam otomatik mi (tork konvertörlü / CVT / çift kavrama), yoksa robotize mi?",
    priority=16,
)


def check_f3(
    gearbox_class: GearboxClass, options: Sequence[GearboxClass] = (), *, automatic_only: bool = True
) -> FilterResult:
    """F3 real-automatic check. ``automatic_only=False`` (profile): a manual or single-clutch
    gearbox passes with a note instead of failing."""
    if not automatic_only:
        known = [o for o in dict.fromkeys(options) if o is not GearboxClass.UNKNOWN]
        only_manual = gearbox_class is GearboxClass.UNKNOWN and bool(known) and all(o.fails_f3 for o in known)
        if gearbox_class.fails_f3 or only_manual:
            label = gearbox_class.label_tr.lower() if gearbox_class.fails_f3 else "manuel/robotize"
            return FilterResult.ok(flags=[Reason(code="f3_manuel_izinli",
                                                 message=f"{label} şanzıman (Ayarlar: manuel araçlar da gösterilir)",
                                                 severity=Severity.F1, step=FilterStep.F3)])
        return FilterResult.ok()  # any gearbox is fine: no 'robotize mi?' question either
    if gearbox_class is GearboxClass.AMT:
        return FilterResult.fail(
            FilterStep.F3,
            [Reason(code="f3_robotize", message="robotize (tek kavramalı) şanzıman — manuel sayılır",
                    severity=Severity.R, step=FilterStep.F3)],
        )
    if gearbox_class is GearboxClass.MANUAL:
        return FilterResult.fail(
            FilterStep.F3,
            [Reason(code="f3_manuel", message="manuel şanzıman", severity=Severity.R, step=FilterStep.F3)],
        )
    if gearbox_class.is_real_automatic:
        return FilterResult.ok()
    known = [o for o in dict.fromkeys(options) if o is not GearboxClass.UNKNOWN]
    if known and all(o.fails_f3 for o in known):
        labels = ", ".join(o.label_tr.lower() for o in known)
        return FilterResult.fail(
            FilterStep.F3,
            [Reason(code="f3_yalniz_robotize", message=f"bu motor/yıl için yalnız {labels} şanzıman var",
                    severity=Severity.R, step=FilterStep.F3)],
        )
    if known and all(o.is_real_automatic for o in known):
        return FilterResult.ok()
    return FilterResult.ok(
        flags=[Reason(code="f3_sanziman_belirsiz", message="şanzıman tipi belirsiz (robotize olabilir)",
                      severity=Severity.F2, step=FilterStep.F3)],
        questions=[QUESTION_GEARBOX],
    )


# --------------------------------------------------------------------------- F4

# group -> (reason code, Turkish reason, default question); severity of the hit decides.
_F4_GROUPS: dict[str, tuple[str, str, str]] = {
    KeywordGroup.HEAVY_DAMAGE: ("f4_agir_hasar", "ağır hasar / pert / çekme / hurda kaydı",
                                "Ağır hasar (pert, çekme belgeli, hurda) kaydı var mı?"),
    KeywordGroup.LPG: ("f4_lpg", "LPG'li", "Araçta LPG var mı, hiç takıldı mı?"),
    KeywordGroup.LPG_REMOVED: (
        "f4_lpg_sokulmus", "LPG sökülmüş", "LPG takılıp sökülmüş mü? Ruhsatta iptal yazıyor mu?"
    ),
    KeywordGroup.TAXI_COMMERCIAL: ("f4_taksi_ticari", "taksi / ticari geçmişi",
                                   "Araç taksi ya da ticari olarak kullanıldı mı?"),
    KeywordGroup.MA_PLATE: ("f4_ma_plaka", "MA (yabancı) plaka", "Araç MA (yabancı) plakalı mı?"),
    KeywordGroup.OTV_EXEMPT: ("f4_otv_muaf", "ÖTV muafiyetli (engelli) araç",
                              "Engelli/ÖTV muafiyetli araç mı? İlk tescil tarihi nedir (5 yıl doldu mu)?"),
    KeywordGroup.PROXY_SALE: ("f4_vekaletle", "vekaletle satış",
                              "Satışı ruhsat sahibi mi yapacak (vekaletle değil)?"),
}
_LPG_FUEL_TOKENS = ("lpg", "otogaz", "autogas")


def fuel_has_lpg(fuel: str | None) -> bool:
    """Fuel field such as 'Benzin & LPG' / 'LPG-Benzin'."""
    return any(contains_phrase(fuel, token) for token in _LPG_FUEL_TOKENS)


def _otv_age_state(listing: Listing, *, current_year: int, years_limit: int) -> str:
    """'recent' | 'old' | 'unknown' for the ÖTV 5-year rule (year granularity)."""
    if listing.first_reg_year is not None:
        age = current_year - listing.first_reg_year
        if age < years_limit:
            return "recent"
        if age > years_limit:
            return "old"
        return "unknown"
    if listing.model_year is not None:  # first registration may be model_year-1 .. later
        age = current_year - listing.model_year
        if age <= years_limit - 2:
            return "recent"
        if age >= years_limit + 1:
            return "old"
    return "unknown"


def check_f4(
    listing: Listing,
    facts: FactSheet,
    keyword_hits: Sequence[KeywordHit],
    rules: RulesFile,
    *,
    current_year: int | None = None,
) -> FilterResult:
    """F4 heavy damage / LPG / taxi / MA plate / ÖTV / proxy-sale check (flood/fire is F5)."""
    f4 = rules.f4
    year = current_year if current_year is not None else now().year
    fails: list[Reason] = []
    flags: list[Reason] = []
    questions: list[Question] = []

    def fail(code: str, message: str) -> None:
        fails.append(Reason(code=code, message=message, severity=Severity.R, step=FilterStep.F4))

    def ask(
        code: str, message: str, question: str, *, severity: Severity = Severity.F2, priority: int = 8
    ) -> None:
        flags.append(Reason(code=code, message=message, severity=severity, step=FilterStep.F4))
        if severity.rank >= Severity.F2.rank:
            questions.append(Question(code=f"soru_{code}", text=question, priority=priority))

    if facts.heavy_damage is True:
        fail("f4_agir_hasar", "ağır hasar kayıtlı")
    if facts.lpg is LpgState.PRESENT:
        fail("f4_lpg", "LPG'li (her türlü LPG elenir)")
    elif facts.lpg is LpgState.REMOVED:
        if f4.lpg_removed_rejects:
            fail("f4_lpg_sokulmus", "LPG sökülmüş")
        else:
            ask("f4_lpg_sokulmus", "LPG sökülmüş (ayara göre elenmedi)", "", severity=Severity.F1)
    fuel = listing.fuel or facts.values.get("fuel")
    if isinstance(fuel, str) and fuel_has_lpg(fuel):
        fail("f4_lpg_yakit", f"yakıt: {fuel}")
    if facts.taxi_commercial is True:
        if f4.taxi_commercial_rejects:
            fail("f4_taksi_ticari", "taksi / ticari geçmişi")
        else:
            ask("f4_taksi_ticari", "taksi / ticari geçmişi", _F4_GROUPS[KeywordGroup.TAXI_COMMERCIAL][2])
    if facts.ma_plate is True:
        fail("f4_ma_plaka", "MA (yabancı) plaka")
    if facts.otv_exempt_recent is True:
        fail("f4_otv_muaf", "ÖTV muafiyetli (engelli) araç, 5 yıl dolmamış")
    if facts.proxy_sale is True:
        fail("f4_vekaletle", "vekaletle satış")
    if facts.fleet_rental is True:
        severity = f4.fleet_rental_severity
        if severity is Severity.R:
            fail("f4_filo", "filo / kiralık geçmişi")
        else:
            ask(
                "f4_filo",
                "filo / kiralık geçmişi",
                "Araç filo/kiralık olarak mı kullanıldı? Bakım kayıtları var mı?",
                severity=severity,
                priority=35,
            )

    for hit in keyword_hits:
        if not hit.active or hit.group not in _F4_GROUPS:
            continue
        code, message, default_question = _F4_GROUPS[hit.group]
        question = hit.question or default_question
        quoted = f"{message} (ilan metni: “{hit.matched_text}”)"
        if hit.group == KeywordGroup.OTV_EXEMPT:
            state = _otv_age_state(listing, current_year=year, years_limit=f4.otv_exempt_years)
            if state == "old":
                continue  # the 5-year ÖTV rule no longer applies
            if state == "recent" and hit.severity is Severity.R:
                fail(code, f"{quoted}, {f4.otv_exempt_years} yıl dolmamış")
            elif state == "recent":
                ask(f"{code}_soru", f"{message}? (ilan metni: “{hit.matched_text}”)", question)
            else:
                ask(f"{code}_yas", f"{quoted}: ilk tescil tarihi teyit edilmeli", question)
            continue
        if hit.group == KeywordGroup.LPG_REMOVED and not f4.lpg_removed_rejects:
            ask(code, f"{quoted} (ayara göre elenmedi)", question, severity=Severity.F1)
            continue
        if hit.group == KeywordGroup.TAXI_COMMERCIAL and not f4.taxi_commercial_rejects:
            ask(code, quoted, question)
            continue
        if hit.severity is Severity.R:
            fail(code, quoted)
        elif hit.severity is Severity.F1:
            ask(f"{code}_not", quoted, question, severity=Severity.F1)
        else:  # keyword alone -> F2 flag + question (spec 5.5)
            ask(f"{code}_soru", f"{message}? (ilan metni: “{hit.matched_text}”)", question)

    flags = dedupe_reasons(flags)
    questions = dedupe_questions(questions)
    if fails:
        return FilterResult.fail(FilterStep.F4, dedupe_reasons(fails), flags=flags, questions=questions)
    return FilterResult.ok(flags=flags, questions=questions)


# --------------------------------------------------------------------------- F1-F4


# U33 show_all: the first three steps of run_filters (F1 model list, F1 year range, F2 price band).
_SHOW_ALL_NOTE_STEPS = 3
SHOW_ALL_NOTE_PREFIX = "tümü gösteriliyor"


def _as_notes(result: FilterResult) -> FilterResult:
    """A failed F1/year/F2 step as a pass with its reasons as F1 notes (U33 show_all); a model-list
    reject is judged as P4 (the strictest shown tier)."""
    notes = [r.model_copy(update={"severity": Severity.F1, "message": f"{r.message} ({SHOW_ALL_NOTE_PREFIX})"})
             for r in result.reasons]
    tier = Tier.P4 if result.tier is Tier.X else result.tier
    return FilterResult.ok(tier=tier, flags=dedupe_reasons([*result.flags, *notes]),
                           questions=list(result.questions))


def _price_source(listing: Listing) -> str | None:
    value = listing.extra.get("price_source") if isinstance(listing.extra, dict) else None
    return value if isinstance(value, str) else None


def run_filters(
    listing: Listing,
    facts: FactSheet,
    match: ModelMatch | None,
    keyword_hits: Sequence[KeywordHit],
    *,
    settings: Settings,
    rules: RulesFile,
    catalog: ModelsFile | None = None,
    current_year: int | None = None,
    show_all: bool = False,
) -> FilterResult:
    """Run F1-F4 in order; stop at the first failure. Flags/questions of passed steps are kept.

    Pass ``catalog`` (config/models.yaml) to enable the rules-side X-list safety net in F1.
    ``show_all`` (decisions.md U33, a source whose every listing is shown): the model list, the
    year range (F1) and the price band (F2) never reject; their reasons become F1 notes and an
    excluded model is judged with the strictest shown tier (P4). F3/F4 still fail (the caller
    shows such a car as a visible ❌ with the reason).
    ``settings.focus.only`` (decisions.md U34): a listing outside the focus families fails F1 first
    ("yalnız Corolla Hybrid aranıyor"), also with ``show_all`` (never a note); a listing the user sent
    himself (a link he asks about) is judged as usual.
    """
    user_sent = bool(isinstance(listing.extra, dict) and listing.extra.get("user_sent"))
    if settings.focus.only_active and not user_sent and not focus_member(listing, match, settings, catalog, facts):
        return FilterResult.fail(FilterStep.F1, [focus_reject(settings)],
                                 tier=match.tier if match is not None else None)
    flags: list[Reason] = []
    questions: list[Question] = []
    tier: Tier | None = None
    steps = (
        lambda: check_f1(match, listing=listing, catalog=catalog, facts=facts),
        lambda: check_year(listing, settings),
        lambda: check_f2(listing.price, settings, source=_price_source(listing)),
        lambda: check_f3(listing.gearbox_class, match.gearbox_options if match is not None else (),
                         automatic_only=settings.filters.automatic_only),
        lambda: check_f4(listing, facts, keyword_hits, rules, current_year=current_year),
    )
    for index, step in enumerate(steps):
        result = step()
        if show_all and not result.passed and index < _SHOW_ALL_NOTE_STEPS:
            result = _as_notes(result)
        if result.tier is not None:
            tier = result.tier
        flags.extend(result.flags)
        questions.extend(result.questions)
        if not result.passed:
            assert result.failed_step is not None
            return FilterResult.fail(
                result.failed_step,
                result.reasons,
                tier=tier,
                flags=dedupe_reasons(flags),
                questions=dedupe_questions(questions),
            )
    return FilterResult.ok(tier=tier, flags=dedupe_reasons(flags), questions=dedupe_questions(questions))
