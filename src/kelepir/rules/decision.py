"""Category decision list (spec 6.6, user decisions U15-U19 of 2026-11-30) and the full F5
evaluation. Owner: C (rules).

Price perception (U17): ``r = cash / market ask - 1``, the market being the typical asking price
of comparable listings (valuation p50; never lowered by a private-seller discount). Bands
(config/rules.yaml ``extensions.bands``): ⭐ FIRSAT ``r <= -8 %`` (confidence >= medium) · ✅
ALINIR ``-8 % < r <= -3 %`` · 📞 ARA ``-3 % < r <= +5 %`` ('ara, teklif ver') · 📞 ARA (low
priority) ``+5 % < r <= +10 %`` only for P1/P2 · ❌ above, or the budget unreachable even with
negotiation. P3/P4 (not the user's list) move every edge 12 points down (decision P10: ✅ only at
-15 %). The distance term makes r look at most 2 points dearer and is never shown (U21). A low
price confidence never gives ✅/⭐ on price alone (📞 'fiyatı teyit et') and widens the upper edges
by 2.5 points; a listing within 1 point above an edge takes the better band only when everything
else is clean.

Calibration (docs/kullanici-kalibrasyon.md, rules.yaml ``extensions.calibration``): r is taken
against the user's value = market ask x the family's appeal (models.yaml ``extensions.appeal``:
Egea 1.6 MJ DCT 0.91, C-HR Hybrid 0.97; ``r_market`` keeps the plain market ratio); ✅/⭐ need the
asking price within the budget (a favourite's ceiling), above it at most 📞 'ara, teklif ver'
(decision P7); tramer ratios are nominal (amount / current kasko, decision 'tramer_nominal: all');
a favourite above its km limit is ❌; a family marked ``report_required`` (Megane 1.5 dCi) needs the
report for ✅ and gets its clutch cost as a negotiation note. U26: a confidently read km above
200,000 is an R (hidden) for every model except the Corolla 1.8 Hybrid families (their favourite
ceiling applies); a km from free text or an implausible km is only asked (:func:`km_reading`).
U25: a replaced rear fender alone is an F1 note (rules.yaml patterns), never a hide.

First match wins (a grid test asserts exactly one category per input combination; rows 1-10 are
stored in ``evaluation.rule_row``):
 1 any R -> ALINMAZ, hidden (U15: Elenenler with its reason, never main lists / Telegram)
 2 detail listing, price_status bait/placeholder -> ALINMAZ quiet, or ARA 'nakit fiyatı sor' if
   user-sent
 3 scam high -> DOLANDIRICILIK, hidden (U15)
 4 only X and r vs clean market <= -15 % -> RISKLI_UCUZ (U15: small local paint on a C/D pillar
   and very cheap; silent card)
 5 row-level only (result row, damage unknown) -> ARA + ``pending_detail`` = '⏳ İnceleniyor'
   (U16: never ALINMAZ for price or unknown damage; no card; objective rejections are F1-F4;
   round 5: only counted on the panel, never listed); a row whose detail page will not be read
   (``listing.extra['detail_queued'] is False``: not in the Gözcü queue, or no detail within
   ~24 h) or a model off the user's list / of the 'Dikkat' group (P4/P3) -> ALINMAZ, hidden
   (decision P12; round 5: a listing that was not opened and read is never shown)
 6 detail + gate ok + band FIRSAT/ALINIR + confidence >= medium + affordable (the asking price
   within the budget, decision P7; P(final <= budget) >= 0.5 when that check is off)
   -> ALINIR (``firsat`` in the FIRSAT band)
 7 band FIRSAT/ALINIR + confidence >= medium + affordable but a gate item is unknown/F2
   -> ARA with exact questions
 8 band ARA / ARA (low priority) with the budget reachable (P >= 0.2), or band FIRSAT/ALINIR not
   affordable but reachable -> ARA 'teklif ver' / 'ara, teklif ver' (asking price over the budget)
 9 low price confidence and band FIRSAT/ALINIR (or no market value for a P1/P2 car) with the
   budget reachable -> ARA 'fiyatı teyit et'
10 otherwise -> ALINMAZ ('pahalı', 'bütçe dışı', ...)

U24 (decisions.md, user decision 2026-11-30 evening, 'AI karar verir'): the rows above are the
rules' own view (``rule_row``, ``scores.extra['rule_category']``). Only the hard rules are final
(rows 1 and 3 hidden, row 5 ⏳, a favourite's km ceiling ❌, and a P3/P4 model that is not very
cheap is hidden); U25 İnceleme triggers hand the car to the user; for every other car the AI's
verdict is the category and, until it comes, the car is '📞 ARA · 🤖 AI değerlendiriyor' - never
❌ for price/value (:func:`_u24_verdict`). The AI never sees a hidden car and can never un-hide one.

Gate (row 6) and its additions: hood and roof original/PDR, heavy damage = Hayır, no LPG cue for
petrol, no F2 item; report evidence (K12) or - U18 - hood, roof and pillars known clean from the
listing (then the first action is '📄 Ekspertiz raporu iste'); no reserved/sold badge (D11);
generation/model year not in doubt (K3). Favourites (U19, models.yaml ``extensions.favourites``)
use their own budget ceiling, tolerate up to 3 painted bolt-on panels and a documented bolt-on
tramer up to 10 % of K, have no km penalty up to their limit and get the 'olur ihtimali' score and
a maintenance reserve. Every ✅/⭐/📞/⚠️ carries an offer line (valuation.negotiation).
The flags live in ``scores.extra`` (keys and readers: :mod:`kelepir.rules.verdict`).
"""

from __future__ import annotations

import re
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

from pydantic import Field

from kelepir.config.schemas import GateRules, ModelsFile, PanelMaterialFile, RulesFile
from kelepir.config.settings import Settings
from kelepir.core.enums import (
    DIAGRAM_PARTS,
    Category,
    Confidence,
    Delivery,
    FactField,
    FactSource,
    FilterStep,
    GearboxClass,
    KeywordGroup,
    LpgState,
    Part,
    PartStatus,
    SellerType,
    Severity,
    Tier,
    stricter_category,
)
from kelepir.core.models import (
    EvaluationContext,
    Evaluation,
    Fact,
    FactSheet,
    KeywordHit,
    KModel,
    Listing,
    ModelMatch,
    Negotiation,
    Question,
    Reason,
    Scores,
    damage_field,
    parse_damage_field,
)
from kelepir.rules._config import BandOptions, GateOptions, GenerationOptions, rules_extensions
from kelepir.rules._text import contains_phrase, fold, same_name
from kelepir.rules.damage import DamageAssessment, assess_damage
from kelepir.rules.favourites import (
    FavouriteSpec,
    appeal_factor,
    favourite_extra,
    favourite_for,
    maintenance_reserve,
)
from kelepir.rules.filters import check_f4, dedupe_questions, dedupe_reasons
from kelepir.rules.inceleme import inceleme_reasons
from kelepir.rules.labels import pct_text, tl_text
from kelepir.rules.motivated import MotivatedAssessment, assess_motivated
from kelepir.rules.olur import OlurScore, olur_score
from kelepir.rules.resale import ResaleAssessment, assess_resale
from kelepir.rules.scam import ScamAssessment, assess_scam
from kelepir.rules.tramer import KHistory, TramerAssessment, assess_tramer
from kelepir.rules.verdict import (
    AI_DISABLED_TEXT,
    AI_OUTAGE_TEXT,
    AI_PENDING_TEXT,
    AI_VERDICT_INCELE,
    AI_VERDICTS,
    ARA_BANDS,
    AUTHORITY_AI,
    AUTHORITY_INCELEME,
    AUTHORITY_RULES,
    BAND_ALINIR,
    BAND_ALINMAZ,
    BAND_ARA,
    BAND_ARA_LOW,
    BAND_FIRSAT,
    EXTRA_AI,
    EXTRA_AI_OUTAGE,
    EXTRA_AI_PENDING,
    EXTRA_AUTHORITY,
    EXTRA_INCELEME,
    LABEL_INCELEME,
    EXTRA_APPEAL,
    EXTRA_BUDGET,
    EXTRA_FAVOURITE,
    EXTRA_FIRSAT,
    EXTRA_FIRST_ACTION,
    EXTRA_HIDDEN,
    EXTRA_HIDDEN_REASON,
    EXTRA_MAINTENANCE,
    EXTRA_MARKET,
    EXTRA_OFFER,
    EXTRA_OLUR,
    EXTRA_PENDING_DETAIL,
    EXTRA_PRICE_BAND,
    EXTRA_R_MARKET,
    EXTRA_VERDICT_LABEL,
    FIRST_ACTION_REPORT,
    GOOD_BANDS,
    LABEL_FIRSAT,
    LABEL_PENDING,
)
from kelepir.valuation.negotiation import offer_plan, with_budget


class DecisionInputs(KModel):
    """Flat inputs of the decision list (built by :func:`build_inputs`; used by the grid test)."""

    any_r: bool = False
    price_bait: bool = False
    user_sent: bool = False
    tracked: bool = False
    scam_high: bool = False
    only_x: bool = False
    r: float | None = None  # U17: cash / market ask - 1 (raw; the distance term is added inside)
    r_clean: float | None = None  # vs the clean (undamaged) market, row 4
    r_threshold: float | None = None  # informational: the ✅ edge after tier and distance shifts
    row_level: bool = False
    detail_known: bool = True
    gate_ok: bool = False
    gate_open_items: bool = False
    p_final_le_budget: float | None = None
    price_confidence: Confidence | None = None
    distance_km: float | None = None
    seller_type: SellerType = SellerType.UNKNOWN
    # module-internal additions
    distance_pp: float | None = None  # raw distance pp; capped by bands.max_distance_pp inside
    tier: Tier | None = None
    extension_year: int | None = None
    clean_profile: bool = False  # U17: everything but the price is clean (edge tolerance)
    favourite: bool = False  # U19
    budget: int | None = None  # after-negotiation budget behind p_final_le_budget (texts)
    # Decision P7 (calibration principle 1): asking price <= budget; None = use P(final <= budget).
    ask_in_budget: bool | None = None
    # U16/U20: a result row waits as ⏳ only while its detail page is expected (Gözcü queue;
    # listing.extra['detail_queued'] False = not queued or expired after ~24 h).
    detail_expected: bool = True
    # U19 + user calibration 2026-11-30 (#6): a favourite's km limit is a hard verdict limit.
    km: int | None = None
    km_limit: int | None = None

    @property
    def km_over_limit(self) -> bool:
        return self.km is not None and self.km_limit is not None and self.km_limit > 0 and self.km > self.km_limit


class Decision(KModel):
    category: Category
    delivery: Delivery
    row: int = Field(ge=1, le=10)
    reasons: list[Reason] = Field(default_factory=list)
    questions: list[Question] = Field(default_factory=list)
    band: str | None = None  # U17 price band (None without a market value)


# =========================================================================== price bands (U17)

_EPS = 1e-9
_DEFAULT_BANDS = BandOptions()
RowPredicate = Callable[..., bool]


def _le(value: float | None, limit: float | None) -> bool:
    return value is not None and limit is not None and value <= limit + _EPS


def _conf_ok(inputs: DecisionInputs, minimum: Confidence) -> bool:
    return inputs.price_confidence is not None and inputs.price_confidence.rank >= minimum.rank


def capped_distance_pp(inputs: DecisionInputs, bands: BandOptions = _DEFAULT_BANDS) -> float:
    """Distance points actually applied (U17/U21: at most ``bands.max_distance_pp``)."""
    return min(max(inputs.distance_pp or 0.0, 0.0), bands.max_distance_pp)


def effective_r(inputs: DecisionInputs, bands: BandOptions = _DEFAULT_BANDS) -> float | None:
    """r as compared with the bands: the distance term makes a far car look dearer."""
    if inputs.r is None:
        return None
    return inputs.r + capped_distance_pp(inputs, bands) / 100.0


def band_edges(
    inputs: DecisionInputs, bands: BandOptions = _DEFAULT_BANDS, minimum: Confidence = Confidence.MEDIUM
) -> tuple[float, float, float, float | None]:
    """(FIRSAT, ALINIR, ARA, ARA-low or None) upper edges for this tier and price confidence."""
    shift = bands.shift_for(inputs.tier)
    widen = 0.0 if _conf_ok(inputs, minimum) else bands.low_confidence_widen
    low_ok = inputs.tier in bands.ara_low_tiers or inputs.favourite
    ara_low = bands.ara_low_max + shift + widen if low_ok else None
    return bands.firsat_max + shift, bands.alinir_max + shift, bands.ara_max + shift + widen, ara_low


def _band_of(value: float, edges: tuple[float, float, float, float | None]) -> str:
    firsat, alinir, ara, ara_low = edges
    if value <= firsat + _EPS:
        return BAND_FIRSAT
    if value <= alinir + _EPS:
        return BAND_ALINIR
    if value <= ara + _EPS:
        return BAND_ARA
    if ara_low is not None and value <= ara_low + _EPS:
        return BAND_ARA_LOW
    return BAND_ALINMAZ


def price_band(
    inputs: DecisionInputs, bands: BandOptions = _DEFAULT_BANDS, minimum: Confidence = Confidence.MEDIUM
) -> str | None:
    """U17 band of the listing (``None`` without a market value). Within ``edge_tolerance`` above
    an edge the better band applies only when everything else is clean and the price confident."""
    value = effective_r(inputs, bands)
    if value is None:
        return None
    tolerance = bands.edge_tolerance if inputs.clean_profile and _conf_ok(inputs, minimum) else 0.0
    return _band_of(value - tolerance, band_edges(inputs, bands, minimum))


def edge_lifted(
    inputs: DecisionInputs, bands: BandOptions = _DEFAULT_BANDS, minimum: Confidence = Confidence.MEDIUM
) -> bool:
    """True when the edge tolerance moved the listing into a better band."""
    value = effective_r(inputs, bands)
    if value is None:
        return False
    return price_band(inputs, bands, minimum) != _band_of(value, band_edges(inputs, bands, minimum))


def risky_threshold(inputs: DecisionInputs, settings: Settings, bands: BandOptions = _DEFAULT_BANDS) -> float:
    """Row 4 threshold vs the clean market (U15: >= 15 % under), made stricter by distance."""
    del settings  # the U15 value lives in config/rules.yaml extensions.bands.risky_cheap_r
    return bands.risky_cheap_r - capped_distance_pp(inputs, bands) / 100.0


def low_confidence_threshold(inputs: DecisionInputs, settings: Settings, bands: BandOptions = _DEFAULT_BANDS) -> float:
    """Upper edge of the price bands that row 9 ('fiyatı teyit et') covers: the ✅ edge of the
    tier, minus the capped distance (r above it is 'teklif ver' or ❌, never ✅ on price alone)."""
    del settings
    return bands.alinir_max + bands.shift_for(inputs.tier) - capped_distance_pp(inputs, bands) / 100.0


def _detail(inputs: DecisionInputs) -> bool:
    return inputs.detail_known and not inputs.row_level


def _row_only(inputs: DecisionInputs) -> bool:
    return inputs.row_level or not inputs.detail_known


def _affordable(inputs: DecisionInputs, settings: Settings) -> bool:
    """Within the budget for ✅: the asking price itself when the calibration asks for it
    (decision P7), else P(final <= budget) >= p_budget_alinir (spec 6.6)."""
    if inputs.ask_in_budget is not None:
        return inputs.ask_in_budget
    p = inputs.p_final_le_budget
    return p is not None and p >= settings.thresholds.p_budget_alinir - _EPS


def _reachable(inputs: DecisionInputs, settings: Settings) -> bool:
    p = inputs.p_final_le_budget
    return p is not None and p >= settings.thresholds.p_budget_ara_min - _EPS


def _reachable_or_unknown(inputs: DecisionInputs, settings: Settings) -> bool:
    return inputs.p_final_le_budget is None or _reachable(inputs, settings)


def _gate_clear(inputs: DecisionInputs) -> bool:
    return inputs.gate_ok and not inputs.gate_open_items


def _good(i: DecisionInputs, b: BandOptions, c: Confidence) -> bool:
    return price_band(i, b, c) in GOOD_BANDS


def _row1(i: DecisionInputs, s: Settings, c: Confidence, b: BandOptions = _DEFAULT_BANDS) -> bool:
    return i.any_r


def _row2(i: DecisionInputs, s: Settings, c: Confidence, b: BandOptions = _DEFAULT_BANDS) -> bool:
    # U16: a result row with a placeholder price is not judged before its page is read (row 5).
    return i.price_bait and not _row_only(i)


def _row3(i: DecisionInputs, s: Settings, c: Confidence, b: BandOptions = _DEFAULT_BANDS) -> bool:
    return i.scam_high


def _row4(i: DecisionInputs, s: Settings, c: Confidence, b: BandOptions = _DEFAULT_BANDS) -> bool:
    r_clean = i.r_clean if i.r_clean is not None else i.r
    return i.only_x and _le(r_clean, risky_threshold(i, s, b)) and _reachable_or_unknown(i, s)


def _row5(i: DecisionInputs, s: Settings, c: Confidence, b: BandOptions = _DEFAULT_BANDS) -> bool:
    return _row_only(i) and not i.only_x


def _open(inputs: DecisionInputs) -> bool:
    """Detail known and not over a favourite's km limit (that car goes to row 10, U19 calibration)."""
    return _detail(inputs) and not inputs.km_over_limit


def _row6(i: DecisionInputs, s: Settings, c: Confidence, b: BandOptions = _DEFAULT_BANDS) -> bool:
    return (
        _open(i) and not i.only_x and _gate_clear(i) and _good(i, b, c) and _conf_ok(i, c) and _affordable(i, s)
    )


def _row7(i: DecisionInputs, s: Settings, c: Confidence, b: BandOptions = _DEFAULT_BANDS) -> bool:
    return (
        _open(i)
        and not i.only_x
        and not _gate_clear(i)
        and _good(i, b, c)
        and _conf_ok(i, c)
        and _affordable(i, s)
    )


def _row8(i: DecisionInputs, s: Settings, c: Confidence, b: BandOptions = _DEFAULT_BANDS) -> bool:
    if not _open(i) or i.only_x or not _reachable(i, s):
        return False
    band = price_band(i, b, c)
    return band in ARA_BANDS or (band in GOOD_BANDS and _conf_ok(i, c) and not _affordable(i, s))


def _row9(i: DecisionInputs, s: Settings, c: Confidence, b: BandOptions = _DEFAULT_BANDS) -> bool:
    if not _open(i) or i.only_x or _conf_ok(i, c):
        return False
    if i.r is None:  # no market value: a car of the user's list is asked, never rejected for it
        return i.tier in (Tier.P1, Tier.P2) and _reachable_or_unknown(i, s)
    return _good(i, b, c) and _reachable(i, s)


def _row10(i: DecisionInputs, s: Settings, c: Confidence, b: BandOptions = _DEFAULT_BANDS) -> bool:
    return True


ROW_PREDICATES: tuple[tuple[int, RowPredicate], ...] = (
    (1, _row1),
    (2, _row2),
    (3, _row3),
    (4, _row4),
    (5, _row5),
    (6, _row6),
    (7, _row7),
    (8, _row8),
    (9, _row9),
    (10, _row10),
)


def _r_text(r: float) -> str:
    if abs(r) < 0.005:
        return "piyasa fiyatında"
    return f"piyasanın {pct_text(r)} {'altında' if r < 0 else 'üstünde'}"


def _edge_text(edge: float) -> str:
    if abs(edge) < 0.0005:
        return "piyasa fiyatı"
    return f"piyasanın {pct_text(edge)} {'altı' if edge < 0 else 'üstü'}"


def loud_ara(inputs: DecisionInputs, settings: Settings) -> bool:
    """Rows 7-9 loud rule: <= 300 km & seller type & r <= -10 % & confidence >= medium
    (advisory; the pipeline/outbox apply the Telegram policy)."""
    rule = settings.thresholds.loud_ara
    return (
        inputs.distance_km is not None
        and inputs.distance_km <= rule.max_km
        and inputs.seller_type in rule.seller_types
        and _le(inputs.r, rule.max_r_pp / 100.0)
        and inputs.price_confidence is not None
        and inputs.price_confidence.rank >= rule.min_confidence.rank
    )


def delivery_for(category: Category, inputs: DecisionInputs, settings: Settings) -> Delivery:
    """Delivery of a category (used for rule rows and AI downgrades; advisory - the pipeline and
    outbox decide the Telegram card). ⚠️ RİSKLİ AMA UCUZ is a silent card (2026-11-30 policy)."""
    if category is Category.ALINIR:
        return Delivery.LOUD
    if category is Category.DOLANDIRICILIK:
        return Delivery.LOUD if inputs.user_sent or inputs.tracked else Delivery.SILENT
    if category is Category.ARA:
        return Delivery.LOUD if loud_ara(inputs, settings) else Delivery.BUNDLE
    return Delivery.SILENT


def _reason(code: str, message: str, severity: Severity | None = None) -> Reason:
    return Reason(code=code, message=message, severity=severity, step=FilterStep.F5)


_TIER_CAUSES: dict[Tier, str] = {
    Tier.P3: "P3: 'Dikkat' grubu, yalnız çok ucuzsa",
    Tier.P4: "P4: listede olmayan model, yalnız çok ucuzsa",
}


def _band_causes(i: DecisionInputs) -> str:
    """'(P3: 'Dikkat' grubu, yalnız çok ucuzsa; uzatma yılı 2022)' - never the distance (U21)."""
    causes: list[str] = []
    if i.tier in _TIER_CAUSES:
        causes.append(_TIER_CAUSES[i.tier])  # type: ignore[index]
    if i.extension_year is not None:
        causes.append(f"uzatma yılı {i.extension_year}: genelde bütçe üstü")
    return f" ({'; '.join(causes)})" if causes else ""


def _budget_text(i: DecisionInputs, s: Settings) -> str:
    return tl_text(i.budget or s.price.budget_after_negotiation)


def _row10_reason(i: DecisionInputs, s: Settings, c: Confidence, b: BandOptions) -> Reason:
    if i.only_x:
        return _reason(
            "x_yeterince_ucuz_degil",
            f"istisna kusur var; yalnız temiz araca göre en az {pct_text(risky_threshold(i, s, b))} ucuzsa "
            "gösterilir",
        )
    if _detail(i) and i.km_over_limit:
        return _reason(
            "km_cok_yuksek",
            f"km çok yüksek: {tl_text(i.km or 0).removesuffix(' TL')} km (bu favori model için sınır "
            f"{tl_text(i.km_limit or 0).removesuffix(' TL')} km)",
        )
    if i.r is None:
        return _reason(
            "adil_deger_yok", "piyasa değeri hesaplanamadı (karşılaştırılacak fiyat yok)" + _band_causes(i)
        )
    band = price_band(i, b, c)
    if band == BAND_ALINMAZ:
        _, _, ara, ara_low = band_edges(i, b, c)
        limit = ara_low if ara_low is not None else ara
        if i.r > 0:
            return _reason("pahali", f"pahalı ({_r_text(i.r)}); 📞 için en fazla {_edge_text(limit)}{_band_causes(i)}")
        return _reason(
            "piyasa_fiyatinda",
            f"yeterince ucuz değil ({_r_text(i.r)}); en az {_edge_text(limit)} olmalıydı{_band_causes(i)}",
        )
    if i.p_final_le_budget is None:
        return _reason(
            "butce_bilinmiyor", f"pazarlık sonrası {_budget_text(i, s)} bütçesine girip girmeyeceği hesaplanamadı"
        )
    return _reason(
        "butce_disi",
        f"pazarlıkla bile {_budget_text(i, s)} bütçesine girmesi zor (olasılık {pct_text(i.p_final_le_budget)})",
    )


ROW_UNLISTED_TEXT = "listede olmayan model (P4): sonuç satırından bakılmaz, ilan detayı gelirse değerlendirilir"
ROW_CAUTION_TEXT = "dikkat grubundaki model (P3): sonuç satırından bakılmaz, ilan detayı gelirse değerlendirilir"
ROW_NOT_READ_TEXT = ("ilan açılıp okunmadı (yalnız arama satırı, Gözcü bu ilanı açmayacak): listede gösterilmez; "
                     "ilgileniyorsan ilanı açıp gönder")

QUESTION_DETAIL = Question(
    code="soru_ilan_detayi",
    text="İlanı açıp bilgi tablosu, boya/değişen şeması, açıklama ve ekspertizin ekran görüntülerini gönderir "
    "misiniz?",
    priority=1,
)


def _build(row: int, i: DecisionInputs, s: Settings, c: Confidence, b: BandOptions) -> Decision:
    band = price_band(i, b, c)
    r_text = _r_text(i.r) if i.r is not None else "fiyat hesaplanamadı"
    if row == 1:
        return Decision(
            category=Category.ALINMAZ,
            delivery=Delivery.SILENT,
            row=1,
            reasons=[_reason("kesin_kural", "kesin kurala aykırı", Severity.R)],
            band=band,
        )
    if row == 2:
        reason = _reason(
            "fiyat_nakit_degil", "ilan fiyatı nakit değil veya belirsiz (peşinat/kredili/takaslı/yer tutucu)"
        )
        if i.user_sent:
            return Decision(
                category=Category.ARA,
                delivery=Delivery.SILENT,
                row=2,
                reasons=[reason],
                questions=[Question(code="soru_nakit_fiyat", text="Nakit (peşin) fiyatı nedir?", priority=1)],
                band=band,
            )
        return Decision(category=Category.ALINMAZ, delivery=Delivery.SILENT, row=2, reasons=[reason], band=band)
    if row == 3:
        return Decision(
            category=Category.DOLANDIRICILIK,
            delivery=delivery_for(Category.DOLANDIRICILIK, i, s),
            row=3,
            reasons=[
                _reason("dolandiricilik_suphesi", "dolandırıcılık şüphesi: kapora / ön ödeme göndermeyin")
            ],
            band=band,
        )
    if row == 4:
        r_clean = i.r_clean if i.r_clean is not None else i.r
        return Decision(
            category=Category.RISKLI_UCUZ,
            delivery=Delivery.SILENT,
            row=4,
            reasons=[
                _reason(
                    "riskli_ucuz",
                    f"istisna kusur var ama fiyat temiz araca göre {pct_text(r_clean or 0.0)} ucuz",
                )
            ],
            band=band,
        )
    if row == 5:
        if i.tier in (Tier.P3, Tier.P4):
            # decision P12 + round 5: a model off the user's list / of the 'Dikkat' group is never kept
            # waiting as ⏳ (the Gözcü does not open such rows): hidden
            text = ROW_UNLISTED_TEXT if i.tier is Tier.P4 else ROW_CAUTION_TEXT
            return Decision(
                category=Category.ALINMAZ,
                delivery=Delivery.SILENT,
                row=5,
                reasons=[_reason("satir_listede_yok", text)],
                band=band,
            )
        hint = ""
        if i.r is not None:
            hint = f"; liste fiyatı {r_text} görünüyor"
        elif i.price_bait:
            hint = "; liste fiyatı nakit değil veya belirsiz"
        if not i.detail_expected:
            # round 5 (user, 2026-11-30): a listing that was not opened and read is never shown - a row
            # whose page will not be read (not queued, or the wait is over) is hidden, never a 📞 / ❌
            return Decision(
                category=Category.ALINMAZ,
                delivery=Delivery.SILENT,
                row=5,
                reasons=[_reason("satir_detay_yok", f"{ROW_NOT_READ_TEXT}{hint}")],
                questions=[QUESTION_DETAIL],
                band=band,
            )
        return Decision(
            category=Category.ARA,
            delivery=Delivery.SILENT,
            row=5,
            reasons=[
                _reason(
                    "inceleniyor",
                    f"⏳ İnceleniyor: ilan detayı henüz okunmadı (hasar bilinmiyor){hint}",
                )
            ],
            questions=[QUESTION_DETAIL],
            band=band,
        )
    if row == 6:
        if band == BAND_FIRSAT:
            reason = _reason("firsat", f"⭐ FIRSAT: {r_text}; kesin kurallar sağlanıyor")
        else:
            reason = _reason("alinir", f"{r_text}; kesin kurallar sağlanıyor")
        return Decision(category=Category.ALINIR, delivery=Delivery.LOUD, row=6, reasons=[reason], band=band)
    delivery = delivery_for(Category.ARA, i, s)
    if row == 7:
        lead = f"fiyat çok iyi (⭐ fırsat bandı, {r_text})" if band == BAND_FIRSAT else f"fiyat uygun ({r_text})"
        return Decision(
            category=Category.ARA,
            delivery=delivery,
            row=7,
            reasons=[_reason("ara_eksik_bilgi", f"{lead} ama teyit edilmesi gereken bilgi var")],
            band=band,
        )
    if row == 8:
        p = i.p_final_le_budget or 0.0
        unsure = "" if _conf_ok(i, c) else " (fiyat güveni düşük: piyasa teyit edilmeli)"
        if band in GOOD_BANDS and i.ask_in_budget is False:
            reason = _reason(
                "ara_pazarlik",
                f"fiyat iyi ({r_text}) ama ilan fiyatı {_budget_text(i, s)} sınırının üstünde: ara, teklif ver "
                f"(pazarlıkla inme olasılığı {pct_text(p)})",
            )
        elif band in GOOD_BANDS:
            reason = _reason(
                "ara_pazarlik",
                f"pazarlıkla {_budget_text(i, s)} bütçesine girebilir (olasılık {pct_text(p)}; {r_text})",
            )
        elif band == BAND_ARA_LOW:
            reason = _reason(
                "ara_dusuk_oncelik", f"fiyat {r_text}: düşük öncelik — ara, teklif ver{unsure}"
            )
        elif i.tier in _TIER_CAUSES and b.shift_for(i.tier) < 0:
            # Decision P10: the stricter tier edge moved the band; say so instead of 'piyasa düzeyinde'.
            alinir_edge = band_edges(i, b, c)[1]
            reason = _reason(
                "ara_teklif",
                f"{_TIER_CAUSES[i.tier]}: ALINIR için en az {_edge_text(alinir_edge)} gerekir ({r_text}); "
                f"ara, teklif ver{unsure}",
            )
        else:
            reason = _reason("ara_teklif", f"fiyat piyasa düzeyinde ({r_text}): ara, teklif ver{unsure}")
        reasons = [reason]
        if band not in GOOD_BANDS and not _affordable(i, s):
            reasons.append(
                _reason(
                    "ara_pazarlik",
                    f"pazarlıkla {_budget_text(i, s)} bütçesine girebilir (olasılık {pct_text(p)})",
                )
            )
        return Decision(category=Category.ARA, delivery=delivery, row=8, reasons=reasons, band=band)
    if row == 9:
        if i.r is None:
            reason = _reason("ara_fiyat_teyidi", "piyasa değeri hesaplanamadı: fiyatı benzer ilanlarla teyit et")
        else:
            reason = _reason(
                "ara_fiyat_teyidi", f"fiyat teyidi gerekli: fiyat güveni düşük, {r_text} görünüyor — fiyatı teyit et"
            )
        return Decision(category=Category.ARA, delivery=delivery, row=9, reasons=[reason], band=band)
    return Decision(
        category=Category.ALINMAZ,
        delivery=Delivery.SILENT,
        row=10,
        reasons=[_row10_reason(i, s, c, b)],
        band=band,
    )


def decide(
    inputs: DecisionInputs,
    settings: Settings,
    *,
    min_price_confidence: Confidence = Confidence.MEDIUM,
    bands: BandOptions | None = None,
) -> Decision:
    """Pure decision list (spec 6.6 with U15-U17; first match wins)."""
    opts = bands or _DEFAULT_BANDS
    for row, predicate in ROW_PREDICATES:
        if predicate(inputs, settings, min_price_confidence, opts):
            return _build(row, inputs, settings, min_price_confidence, opts)
    raise AssertionError("unreachable: row 10 always matches")  # pragma: no cover


def combine_with_ai(rule_category: Category, ai_category: Category | None) -> Category:
    """Final category = stricter of rule and AI verdicts (the AI can only downgrade)."""
    return stricter_category(rule_category, ai_category)


def combine(rule_category: Category, ai_category: Category | None) -> Category:
    """Alias of :func:`combine_with_ai` (final = stricter of rule and AI category)."""
    return combine_with_ai(rule_category, ai_category)


def final_with_ai(rule_category: Category, ai_category: Category | None) -> Category:
    """Stricter of rule and AI category, except that an AI ALINMAZ never replaces a rule
    DOLANDIRICILIK: the scam warning stays the label and its delivery (review minor 4)."""
    final = combine_with_ai(rule_category, ai_category)
    if rule_category is Category.DOLANDIRICILIK and final is Category.ALINMAZ:
        return Category.DOLANDIRICILIK
    return final


_LOUDNESS = {Delivery.SILENT: 0, Delivery.BUNDLE: 1, Delivery.LOUD: 2}


def _quieter(a: Delivery, b: Delivery) -> Delivery:
    """The quieter delivery: an AI downgrade never makes a verdict louder (review minor 4)."""
    return a if _LOUDNESS[a] <= _LOUDNESS[b] else b


# Severity of the AI's own reasons when its category is the binding one: the headline lists the
# most severe reasons first, so '❌ ALINMAZ — çünkü …' shows the AI's real reasons (review M7).
_AI_REASON_SEVERITY: dict[Category, Severity] = {
    Category.ALINMAZ: Severity.R,
    Category.RISKLI_UCUZ: Severity.X,
    Category.ARA: Severity.F2,
}
# Row reasons that describe the overridden rule category ('fiyat uygun ... ama ...').
_ROW_REASON_CODES = frozenset(
    {
        "alinir",
        "firsat",
        "ara_eksik_bilgi",
        "ara_pazarlik",
        "ara_teklif",
        "ara_dusuk_oncelik",
        "ara_fiyat_teyidi",
        "riskli_ucuz",
        "inceleniyor",
        "satir_detay_yok",
        "bant_siniri",
    }
)


def _ai_binding_reasons(
    final: Category, rule_category: Category, reasons: Sequence[Reason], ai_reasons: Sequence[Reason]
) -> list[Reason]:
    """Reasons when the AI verdict is stricter than the rule verdict: AI reasons first with the
    final category's severity, then a note with the rule result, then the rule's own findings.
    For ALINMAZ the open questions (F2) and 'teyit edilecek' items are dropped (as are the
    questions themselves)."""
    severity = _AI_REASON_SEVERITY.get(final)
    ai = [r.model_copy(update={"severity": severity}) if severity is not None else r for r in ai_reasons]
    kept = [r for r in reasons if r.code not in _ROW_REASON_CODES]
    if final is Category.ALINMAZ:
        kept = [r for r in kept if r.severity is not Severity.F2 and not r.code.startswith("teyit_")]
    note = _reason(
        "yz_karari",
        f"yapay zekâ değerlendirmesi: {final.label_tr} (kural sonucu: {rule_category.label_tr})",
        None if ai else severity,
    )
    return dedupe_reasons([*ai, note, *kept])


# =========================================================================== F5 evaluation

# Keyword groups consumed elsewhere (F4 via check_f4, scam, motivated, negotiation, price).
# Flood/fire is an F5 record (R; decision D4) and goes through _keyword_issues.
_HANDLED_GROUPS = frozenset(
    {
        KeywordGroup.HEAVY_DAMAGE,
        KeywordGroup.LPG,
        KeywordGroup.LPG_REMOVED,
        KeywordGroup.TAXI_COMMERCIAL,
        KeywordGroup.MA_PLATE,
        KeywordGroup.OTV_EXEMPT,
        KeywordGroup.PROXY_SALE,
        KeywordGroup.SCAM_DECISIVE,
        KeywordGroup.SCAM_SOFT,
        KeywordGroup.MOTIVATED,
        KeywordGroup.NEGOTIATION_FIRM,
        KeywordGroup.SELLER_CLAIM,
        KeywordGroup.PRICE_BAIT,
    }
)
# Default severity of an active hit without its own severity, and its Turkish topic.
_GROUP_DEFAULTS: dict[str, tuple[Severity | None, str, str]] = {
    KeywordGroup.STRUCTURAL: (
        Severity.F2, "yapısal işlem şüphesi", "Şasi, podye, direk veya taban işlemi var mı?"
    ),
    KeywordGroup.HOOD: (Severity.F2, "kaput işlemi şüphesi", "Motor kaputu orijinal mi?"),
    KeywordGroup.ROOF: (Severity.F2, "tavan işlemi şüphesi", "Tavan orijinal mi?"),
    KeywordGroup.AIRBAG: (Severity.F2, "hava yastığı", "Hava yastıkları hiç açıldı mı / değişti mi?"),
    KeywordGroup.KM_ROLLBACK: (
        Severity.F2, "km şüphesi", "TÜVTÜRK muayene km geçmişi ilandaki km ile uyumlu mu?"
    ),
    KeywordGroup.FULL_REPAINT: (Severity.F2, "komple boya", "Araç komple boyalı mı? Kaput orijinal mi?"),
    KeywordGroup.LEGAL: (
        Severity.F2, "hukuki durum (haciz/rehin)", "Araçta haciz, rehin veya yediemin kaydı var mı?"
    ),
    KeywordGroup.MECHANICAL: (Severity.F1, "yakın masraf", ""),
    KeywordGroup.FILM_PPF: (None, "PPF/kaplama", ""),
    KeywordGroup.FLOOD_FIRE: (Severity.F2, "sel / yangın hasarı", "Araç sel veya yangın hasarı gördü mü?"),
}
# Topic of individual rules whose group topic would mislead (body-panel safety net, review B2).
_RULE_TOPICS: dict[str, str] = {
    "panel_degisen_belirsiz": "gövde panelinde işlem (parça/taraf belirtilmemiş)",
    "parca_degisen_belirsiz": "değişen parça var (hangisi belirtilmemiş)",
    "cok_parca_boyali": "çok sayıda boyalı parça",
    "parca_boyali_sayi": "boyalı parça var (hangileri belirtilmemiş)",
    "dolu_mention": "dolu hasarı (parça belirtilmemiş)",
    "kaput_dolu": "kaputta dolu izi",
    "tavan_rayi_islemli": "tavan rayında işlem",
    "tavan_pdr": "tavanda boyasız göçük/dolu düzeltmesi (boya yok, tavan işlemi sayılmaz)",
    "kesme_ekleme": "kesme / ekleme / sac değişimi",
    "arka_direk_lokal": "arka (C/D) direkte lokal boya (tek istisna: yalnız çok ucuzsa)",
    "direk_agir_islem": "direkte değişim/kaynak/boya",
}
# Topic of a group when the hit is an R (a firm statement, not a suspicion).
_R_TOPICS: dict[str, str] = {
    KeywordGroup.STRUCTURAL: "yapısal işlem (şasi/podye/direk/taban)",
    KeywordGroup.HOOD: "kaputta boya/işlem",
    KeywordGroup.ROOF: "tavanda boya/işlem",
    KeywordGroup.AIRBAG: "hava yastığı açılmış/değişmiş",
    KeywordGroup.FLOOD_FIRE: "sel / yangın hasarlı",
}

_NON_PETROL_TOKENS = (
    "dizel", "diesel", "hibrit", "hybrid", "elektrik", "electric", "e-tech", "dci", "tdi", "hdi", "bluehdi",
    "crdi", "d-4d", "multijet", "m.jet", "mjet", "ecoblue", "tdci", "cdi", "e:hev", "hev",
)

QUESTION_HEAVY_DAMAGE = Question(
    code="soru_agir_hasar",
    text="Ağır hasar kaydı var mı? (Ağır Hasar Kayıtlı: Evet/Hayır, pert/çekme belgesi)",
    priority=5,
)
QUESTION_LPG = Question(code="soru_lpg", text="Araçta LPG var mı, hiç takılıp söküldü mü?", priority=9)
QUESTION_LEGAL = Question(
    code="soru_hukuki",
    text="Araçta haciz, rehin veya yediemin kaydı var mı? Noterde devre engel var mı?",
    priority=17,
)
# K12 (plan: 'ekspertiz yoksa 📞 ARA'): asked early, a report answers most other questions.
QUESTION_EKSPERTIZ = Question(
    code="soru_ekspertiz",
    text="Ekspertiz raporu var mı? Yoksa bağımsız ekspertize izin verir misiniz?",
    priority=6,
)
# U18: the report is the first thing to ask for when ✅ is given on the listing's own data.
QUESTION_EKSPERTIZ_FIRST = Question(
    code="soru_ekspertiz",
    text="Ekspertiz raporunu gönderir misiniz? Yoksa bağımsız ekspertize izin verir misiniz?",
    priority=2,
)
# Reserved/sold badge of a corporate source (decision 2026-11-30): asked first.
QUESTION_RESERVED = Question(
    code="soru_rezerve",
    text="Araç hâlâ satışta mı? (İlanda 'Rezerve'/'Satıldı' işareti var: opsiyon düştü mü?)",
    priority=1,
)
# A normalize price note that repeats a filter note (KDV: 'price_kdv_haric' + 'f2_kdv_haric').
_DUPLICATE_NOTES: dict[str, str] = {"price_kdv_haric": "f2_kdv_haric"}
_PILLARS = frozenset(
    {
        Part.A_PILLAR_LEFT,
        Part.A_PILLAR_RIGHT,
        Part.B_PILLAR_LEFT,
        Part.B_PILLAR_RIGHT,
        Part.C_PILLAR_LEFT,
        Part.C_PILLAR_RIGHT,
        Part.D_PILLAR_LEFT,
        Part.D_PILLAR_RIGHT,
    }
)
_CLEAN_HOOD_ROOF = frozenset({PartStatus.ORIGINAL, PartStatus.PDR})


@dataclass
class _Issues:
    """Reasons grouped by severity plus the questions of non-reject items."""

    r: list[Reason] = field(default_factory=list)
    x: list[Reason] = field(default_factory=list)
    f2: list[Reason] = field(default_factory=list)
    notes: list[Reason] = field(default_factory=list)
    teyit: list[Reason] = field(default_factory=list)
    questions: list[Question] = field(default_factory=list)

    def add(self, reason: Reason, question: Question | None = None) -> None:
        severity = reason.severity
        if severity is Severity.R:
            self.r.append(reason)
            return
        if severity is Severity.X:
            self.x.append(reason)
        elif severity is Severity.F2:
            self.f2.append(reason)
        else:
            self.notes.append(reason)
        if question is not None:
            self.questions.append(question)


@dataclass
class Analysis:
    """Everything evaluate() derived from the context (exposed for the panel and tests)."""

    tier: Tier
    cash: int | None
    r: float | None
    r_threshold: float | None
    distance_pp: float
    p_final_le_budget: float | None
    price_confidence: Confidence | None
    damage: DamageAssessment
    tramer: TramerAssessment
    scam: ScamAssessment
    motivated: MotivatedAssessment
    resale: ResaleAssessment
    issues: _Issues
    lpg_open: bool
    inputs: DecisionInputs
    report_evidence: str | None = None
    # U15-U19 additions
    bands: BandOptions = field(default_factory=BandOptions)
    favourite: FavouriteSpec | None = None
    budget: int | None = None
    negotiation: Negotiation | None = None
    market_ask: int | None = None
    first_action: str | None = None
    listing_clean: bool = False
    tramer_ok: bool = False
    r_market: float | None = None  # cash / market ask - 1 without the family's appeal
    appeal: float = 1.0
    low_confidence: float = 0.6  # rules.yaml extensions.damage.low_confidence


def distance_pp(km: float | None, *, same_city: bool, settings: Settings) -> float:
    """Percentage points added to the strictness of the r threshold (spec 6.5); the decision
    caps them at ``bands.max_distance_pp`` (U17) and never prints them (U21)."""
    d = settings.distance
    if same_city:
        return d.same_city_pp
    if km is None:
        return d.unknown_pp
    if km <= 0:
        return d.same_city_pp
    for band in d.bands:
        if km <= band.max_km:
            return band.pp
    return d.beyond_pp


def threshold_fraction(
    tier: Tier,
    *,
    row_level: bool,
    dist_pp: float,
    settings: Settings,
    extension_year: bool = False,
) -> float:
    """Old spec 6.5 tier threshold (detail/row table) minus distance pp, as a fraction
    (contracts §5.2). Kept for API compatibility; the decision list uses the U17 bands."""
    table = settings.thresholds.row if row_level else settings.thresholds.detail
    pp = table.pp_for(tier if tier is not Tier.X else Tier.P4)
    del extension_year  # D1 (user decision): an extension year keeps the normal tier threshold
    return (pp - dist_pp) / 100.0


def weak_lpg_cues(facts: FactSheet) -> list[Fact]:
    """LPG present/removed claims the merge could not use (low confidence) - they still count
    as an LPG cue (spec 5.4 'no LPG cue (text or photo)'; review M2)."""
    return [
        f for f in facts.provenance.get(FactField.LPG.value, ())
        if f.value in (LpgState.PRESENT.value, LpgState.REMOVED.value)
    ]


def lpg_gate_open(
    listing: Listing, facts: FactSheet, keyword_hits: Sequence[KeywordHit], gate: GateRules
) -> bool:
    """Spec 5.4: a petrol non-hybrid car needs fuel exactly 'Benzin' and no LPG cue for ALINIR.

    Any LPG cue left open (an active LPG keyword, or a present/removed claim the merge could not
    use because its confidence was low) keeps the question open for every fuel type.
    """
    if not gate.require_benzin_for_petrol or facts.lpg is not LpgState.UNKNOWN:
        return False
    if any(h.active and h.group in (KeywordGroup.LPG, KeywordGroup.LPG_REMOVED) for h in keyword_hits):
        return True
    if weak_lpg_cues(facts):
        return True
    fuel = listing.fuel or facts.values.get("fuel")
    candidates = (fuel, listing.engine_text, listing.package_text, listing.title)
    texts = " | ".join(t for t in candidates if isinstance(t, str))
    if any(contains_phrase(texts, token) for token in _NON_PETROL_TOKENS):
        return False
    if not isinstance(fuel, str) or not fuel.strip():
        return True
    return not same_name(fuel, "Benzin")


def _filter_flags(flags: Sequence[Reason], issues: _Issues) -> None:
    for flag in flags:
        severity = flag.severity
        if severity in (Severity.R, Severity.X):  # flags never reject: they block ALINIR
            severity = Severity.F2
        issues.add(flag.model_copy(update={"severity": severity}))


# Body-panel safety net (keywords.yaml, review B2): an unsided/count-only damage phrase blocks
# ALINIR only while the panels it may refer to are still unknown. Once a diagram, report, note or
# the free-text parser names them, the damage table judges them instead (golden 029+):
# - every panel the phrase may mean has a known status, or
# - a panel of that type is known with the phrase's kind of work ('KAPI DEĞİŞEN' + a door known
#   as replaced: the phrase names that door), or
# - an ekspertiz report gives body-panel statuses (it supersedes the listing's vague text).
# Count phrases ('6 parça boyalı', '2 parça lokal boya') are covered only when at least that many
# painted panels are known; a count of 1-4 is also covered by an explicit 'kaput ve tavan
# orijinal' in the text (K5: then only bolt-on panels can be meant, golden 097).
_PANEL_NET_IDS = frozenset(
    {"panel_degisen_belirsiz", "parca_degisen_belirsiz", "cok_parca_boyali", "parca_boyali_sayi"}
)
_COUNT_NET_IDS = frozenset({"cok_parca_boyali", "parca_boyali_sayi"})
_FENDERS = (Part.FRONT_LEFT_FENDER, Part.FRONT_RIGHT_FENDER, Part.REAR_LEFT_FENDER, Part.REAR_RIGHT_FENDER)
_DOORS = (Part.FRONT_LEFT_DOOR, Part.FRONT_RIGHT_DOOR, Part.REAR_LEFT_DOOR, Part.REAR_RIGHT_DOOR)
_PAINT_STATUSES = frozenset({PartStatus.LOCAL_PAINTED, PartStatus.PAINTED, PartStatus.PUTTY})
_REPLACE_STATUSES = frozenset({PartStatus.REPLACED, PartStatus.WELDED})
_COUNT_WORDS: dict[str, int] = {
    "tek": 1, "bir": 1, "iki": 2, "uc": 3, "dort": 4, "bes": 5, "alti": 6, "yedi": 7, "sekiz": 8, "dokuz": 9,
    "on": 10, "onbir": 11, "oniki": 12, "onuc": 13,
}
_COUNT_RE = re.compile(r"(?<![a-z0-9])(\d{1,2}|tek|bir|iki|uc|dort|bes|alti|yedi|sekiz|dokuz)(?![a-z0-9])")


def panel_net_candidates(hit: KeywordHit) -> frozenset[Part]:
    """Panels an unsided/count-only damage phrase may refer to ('arka çamurluk' -> both rear)."""
    if hit.keyword_id != "panel_degisen_belirsiz":
        return DIAGRAM_PARTS
    text = hit.matched_text
    pools: list[Part] = []
    if contains_phrase(text, "çamurluk") or any(contains_phrase(text, w) for w in ("çamurluğu", "çamurluklar",
                                                                                   "çamurlukları", "çamurlukta")):
        pools.extend(_FENDERS)
    if any(contains_phrase(text, w) for w in ("kapı", "kapısı", "kapılar", "kapıları")):
        pools.extend(_DOORS)
    if not pools:
        return DIAGRAM_PARTS
    if contains_phrase(text, "arka"):
        pools = [p for p in pools if p.value.startswith("rear_")]
    elif contains_phrase(text, "ön"):
        pools = [p for p in pools if p.value.startswith("front_")]
    return frozenset(pools)


def _phrase_work(text: str) -> frozenset[PartStatus]:
    """Statuses a vague damage phrase may stand for ('değişen' -> replaced/welded)."""
    folded = fold(text)
    if "macun" in folded:
        return _PAINT_STATUSES | _REPLACE_STATUSES
    return _REPLACE_STATUSES


def phrase_count(text: str) -> int | None:
    """The number of a count phrase ('2 parça lokal boya' -> 2, 'altı parça boyalı' -> 6)."""
    match = _COUNT_RE.search(fold(text))
    if match is None:
        return None
    word = match.group(1)
    return int(word) if word.isdigit() else _COUNT_WORDS.get(word)


def _report_covers_panels(facts: FactSheet, low_confidence: float) -> bool:
    """An ekspertiz report (source report) gives known statuses for body panels."""
    for part in DIAGRAM_PARTS:
        for fact in facts.provenance.get(damage_field(part), ()):
            if fact.source is FactSource.REPORT and fact.confidence >= low_confidence:
                dp = fact.as_damage_part()
                if dp is not None and dp.status is not PartStatus.UNKNOWN:
                    return True
    return False


def _hood_roof_declared_original(hits: Sequence[KeywordHit]) -> bool:
    """The free text itself says hood and roof are original (K5 exemption)."""
    active = {h.keyword_id for h in hits if h.active}
    return "kaput_tavan_orijinal" in active or {"kaput_orijinal", "tavan_orijinal"} <= active


def panel_net_covered(
    hit: KeywordHit,
    facts: FactSheet,
    hits: Sequence[KeywordHit] = (),
    *,
    low_confidence: float = 0.6,
) -> bool:
    """True when the safety-net phrase no longer hides an unknown panel (see above)."""
    if _report_covers_panels(facts, low_confidence):
        return True
    if hit.keyword_id in _COUNT_NET_IDS:
        wanted = phrase_count(hit.matched_text)
        painted = sum(1 for part in DIAGRAM_PARTS if facts.part_status(part) in _PAINT_STATUSES)
        if wanted is not None and painted >= wanted:
            return True
        return hit.keyword_id == "parca_boyali_sayi" and _hood_roof_declared_original(hits)
    # The phrase names work on a panel of this type: covered once such a panel is known with that
    # work. Every candidate known but none with that work is a listing-internal conflict (the
    # text says 'kapı değişen', the diagram shows no replaced door): the question stays.
    work = _phrase_work(hit.matched_text)
    return any(facts.part_status(part) in work for part in panel_net_candidates(hit))


def _keyword_issues(
    hits: Sequence[KeywordHit],
    issues: _Issues,
    rules: RulesFile,
    facts: FactSheet | None = None,
    *,
    low_confidence: float = 0.6,
) -> None:
    for hit in hits:
        if not hit.active or hit.group in _HANDLED_GROUPS:
            continue
        if hit.keyword_id in _PANEL_NET_IDS and facts is not None and panel_net_covered(
            hit, facts, hits, low_confidence=low_confidence
        ):
            continue
        default, topic, default_question = _GROUP_DEFAULTS.get(hit.group, (None, "ilan metni", ""))
        if hit.severity is Severity.R:
            topic = _R_TOPICS.get(hit.group, topic)
        topic = _RULE_TOPICS.get(hit.keyword_id, topic)
        if hit.group == KeywordGroup.FLEET_RENTAL:
            default, topic = rules.f4.fleet_rental_severity, "filo / kiralık geçmişi"
            default_question = "Araç filo/kiralık olarak mı kullanıldı?"
        severity = hit.severity or default
        question = None
        text = hit.question or default_question
        if text and severity is not None and severity.rank >= Severity.F2.rank:
            question = Question(code=f"soru_kw_{hit.keyword_id}", text=text, priority=20)
        issues.add(
            _reason(f"kw_{hit.keyword_id}", f"{topic} (ilan metni: “{hit.matched_text}”)", severity),
            question,
        )


def _tramer_issues(tramer: TramerAssessment, issues: _Issues) -> None:
    summary = tramer.summary_tr()
    severity = tramer.severity
    if not tramer.known:
        issues.teyit.append(_reason("teyit_tramer", "tramer: teyit edilecek (SBM sorgusu)"))
        if tramer.question is not None:
            issues.questions.append(tramer.question)
        return
    texts = {
        Severity.R: ("tramer_yuksek", f"{summary} (yalnız civatalı parça olduğu belgelenmedi)"),
        Severity.X: ("tramer_istisna", f"{summary} (yalnız civatalı parçalar) — istisna"),
        Severity.F2: ("tramer_soru", f"{summary}: hangi parçalar için ödendi?"),
        Severity.F1: ("tramer_not", f"{summary}: PARCA sorgusu önerilir"),
    }
    if severity in texts:
        code, message = texts[severity]
        issues.add(_reason(code, message, severity), tramer.question)
    elif tramer.ratio_high:
        issues.add(_reason("tramer_dusuk", summary))


def favourite_tramer_ok(tramer: TramerAssessment, facts: FactSheet, spec: FavouriteSpec | None) -> bool:
    """U19: a favourite's documented bolt-on-only tramer up to ``tramer_ok_ratio`` of K is fine."""
    return (
        spec is not None
        and tramer.known
        and not tramer.straddles
        and tramer.ratio_high is not None
        and 0 < tramer.ratio_high <= spec.tramer_ok_ratio + _EPS
        and tramer.severity in (Severity.A, Severity.F1)
        and facts.tramer is not None
        and facts.tramer.bolt_on_only is True
    )


# U26 (2026-11-30): km sources read from a labelled field / row column / corporate data / report
# are confident; a km taken from free text (alert mails, notes) or a photo guess is only asked.
_CONFIDENT_KM_SOURCES = frozenset({FactSource.LISTING, FactSource.CORPORATE_JSON, FactSource.REPORT})
KM_PER_YEAR_IMPLAUSIBLE = 60_000  # same as normalize.generation.KM_PER_YEAR_HIGH
KM_MAX_PLAUSIBLE = 1_000_000
QUESTION_KM = Question(
    code="soru_km",
    text="Aracın kilometresi kaç? (Gösterge fotoğrafı ya da ekspertiz raporundaki km; 200.000 km üstü araçlara bakılmıyor.)",
    priority=8,
)


def _km_plausible(km: int, model_year: int | None, current_year: int) -> bool:
    if km > KM_MAX_PLAUSIBLE:
        return False
    if model_year is None:
        return True
    age = max(current_year - model_year + 0.5, 0.5)
    return km / age <= KM_PER_YEAR_IMPLAUSIBLE


def km_reading(
    listing: Listing, facts: FactSheet, *, current_year: int, low_confidence: float = 0.6
) -> tuple[int | None, int | None]:
    """U26: ``(confident km, unconfirmed km)``. Confident = the listing's km field from a listing /
    corporate / report source (no provenance = a structured field) and plausible for the model
    year, or an ekspertiz report's km; the highest confident reading counts. Anything else
    (alert-mail text, photo, an implausible value) is only 'unconfirmed' and never eliminates."""
    confident: list[int] = []
    unconfirmed: list[int] = []
    if listing.km is not None and listing.km > 0:
        source = listing.provenance.get("km")
        trusted = source is None or source in _CONFIDENT_KM_SOURCES
        plausible = _km_plausible(listing.km, listing.model_year, current_year)
        (confident if trusted and plausible else unconfirmed).append(listing.km)
    for fact in facts.provenance.get(FactField.KM.value, ()):
        value = fact.value
        if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
            continue
        if fact.source is FactSource.REPORT and fact.confidence >= low_confidence and value <= KM_MAX_PLAUSIBLE:
            confident.append(value)
        else:
            unconfirmed.append(value)
    return (max(confident) if confident else None), (max(unconfirmed) if unconfirmed else None)


def _km_text(km: int) -> str:
    return tl_text(km).removesuffix(" TL")


def report_required(catalog: ModelsFile | None, family_key: str | None) -> bool:
    """models.yaml ``extensions.knowledge.<family>.report_required`` (user calibration 2026-11-30 #6:
    Megane 4 1.5 dCi 110 EDC - no ALINIR without an ekspertiz report, U18 does not apply)."""
    if catalog is None or not family_key:
        return False
    knowledge = catalog.extensions.get("knowledge") if isinstance(catalog.extensions, Mapping) else None
    entry = knowledge.get(family_key) if isinstance(knowledge, Mapping) else None
    return isinstance(entry, Mapping) and entry.get("report_required") is True


def knowledge_text(catalog: ModelsFile | None, family_key: str | None, key: str) -> str | None:
    knowledge = catalog.extensions.get("knowledge") if catalog is not None and isinstance(catalog.extensions, Mapping) else None
    entry = knowledge.get(family_key) if isinstance(knowledge, Mapping) and family_key else None
    value = entry.get(key) if isinstance(entry, Mapping) else None
    return value.strip() if isinstance(value, str) and value.strip() else None


# --------------------------------------------------------------------------- gate additions


def _ekspertiz_present(value: Any) -> bool:
    if value is True:
        return True
    return isinstance(value, Mapping) and value.get("present", True) is not False


def _known_status(fact: Fact) -> PartStatus | None:
    dp = fact.as_damage_part()
    return dp.status if dp is not None and dp.status is not PartStatus.UNKNOWN else None


def report_evidence(
    listing: Listing, facts: FactSheet, opts: GateOptions, *, low_confidence: float = 0.6
) -> str | None:
    """What backs the damage picture (decision K12): ``'belge'`` (an ekspertiz document: a report
    PDF / report images, a corporate platform's report document, or facts read from a report),
    ``'kurumsal'`` (a corporate platform's structured inspection that covers ``structured_parts``,
    i.e. hood, roof and the A/B pillars) or ``None`` (nothing: no ALINIR, ask for the report).
    Seller or user statements are not documents."""
    if listing.extra.get("has_report") is True:
        return "belge"
    ekspertiz_facts = facts.provenance.get(FactField.EKSPERTIZ.value, ())
    if any(f.source in opts.document_sources and _ekspertiz_present(f.value) for f in ekspertiz_facts):
        return "belge"
    if not ekspertiz_facts and facts.ekspertiz is not None and facts.ekspertiz.present:
        return "belge"  # a sheet built without provenance (direct callers)
    for key, items in facts.provenance.items():
        if parse_damage_field(key) is None:
            continue
        if any(
            f.source is FactSource.REPORT and f.confidence >= low_confidence and _known_status(f) for f in items
        ):
            return "belge"

    def structured(part: Part) -> bool:
        items = facts.provenance.get(damage_field(part), ())
        if items:
            return any(
                f.source in opts.structured_sources and f.confidence >= low_confidence and _known_status(f)
                for f in items
            )
        dp = facts.damage.get(part)
        return (
            dp is not None and dp.status is not PartStatus.UNKNOWN and dp.source in opts.structured_sources
            and dp.confidence >= low_confidence
        )

    if opts.structured_parts and all(structured(p) for p in opts.structured_parts):
        return "kurumsal"
    return None


def listing_clean_hood_roof_pillars(damage: DamageAssessment, issues_f2: Sequence[Reason] = ()) -> bool:
    """U18: hood and roof known original/PDR from the listing (diagram or text) and no pillar
    left unknown or under question (a pillar no source mentions is not a finding: marketplace
    diagrams never show pillars). Structural keyword questions ('direk işlemli') count as open."""
    if any(damage.statuses.get(p) not in _CLEAN_HOOD_ROOF for p in (Part.HOOD, Part.ROOF)):
        return False
    if any(p in _PILLARS for p in (*damage.gate_unknown, *damage.gate_f2)):
        return False
    if any(f.part in _PILLARS and f.severity.rank >= Severity.F2.rank for f in damage.findings):
        return False
    structural_codes = ("kw_direk", "kw_ab_direk", "kw_arka_direk", "kw_sasi", "kw_podye", "kw_taban",
                        "kw_tavan_rayi", "kw_kesme")
    return not any(r.code.startswith(structural_codes) for r in issues_f2)


def reservation_reason(listing: Listing) -> Reason | None:
    """Stored corporate badge: reserved (Otokoç 'Rezerve Edildi', Toyota 'Rezerve') or sold
    (Toyota 'Satıldı'). The sources rewrite the flags on every crawl."""
    extra = listing.extra or {}
    if extra.get("reserved") is True:
        message = "ilan 'Rezerve' olarak işaretli: aracın hâlâ satışta olduğu teyit edilmeli"
    elif extra.get("sold") is True:
        message = "ilan 'Satıldı' olarak işaretli: aracın hâlâ satışta olduğu teyit edilmeli"
    else:
        return None
    return _reason("rezerve", message, Severity.F2)


def _generation_name(family: Any) -> str:
    """'Clio VI' (generation already names the model) / 'Corolla E210'."""
    generation = str(family.generation or "").strip()
    if fold(generation).startswith(fold(family.model)):
        return generation
    return f"{family.model} {generation}".strip()


def _generation_label(family: Any) -> str:
    years = family.years
    span = f"{years.min}–{years.max}" if years.min and years.max else f"{years.min or ''}+"
    return f"{_generation_name(family)} ({span})"


def generation_price_issue(
    listing: Listing,
    match: ModelMatch | None,
    r: float | None,
    catalog: ModelsFile | None,
    opts: GenerationOptions,
) -> tuple[Reason, Question] | None:
    """K3: a price far under the stated generation's market (r <= -20 %) while another generation
    or an X entry of the same model exists within +-1 model year: the year or the generation may
    be wrong (or bait) -> F2 'nesil/model yılı teyit' (spec 10 'CLIO 1.2 TCE EDC 2025 @ 950k')."""
    if catalog is None or match is None or not match.family_key or r is None or listing.model_year is None:
        return None
    if r > opts.price_refute_r + _EPS:
        return None
    family = catalog.family(match.family_key)
    if family is None:
        return None
    window = range(listing.model_year - opts.year_window, listing.model_year + opts.year_window + 1)
    labels: list[str] = []
    for other in catalog.families:
        if other.key == family.key or not same_name(other.make, family.make):
            continue
        if not same_name(other.model, family.model) or same_name(other.generation, family.generation):
            continue
        # A manual-only engine group (models.yaml 'egea_manual_engines') is not a generation an
        # automatic listing could be.
        if not any(o.gearbox is not GearboxClass.MANUAL for v in other.variants for o in v.gearbox_options):
            continue
        if any(other.years.contains(y) or y in other.extension_years for y in window):
            labels.append(_generation_label(other))
    x = catalog.x
    for entry in (*x.models, *x.engines, *x.gearboxes):
        if not entry.models or entry.years.is_open:
            continue
        if entry.makes and not any(same_name(m, family.make) for m in entry.makes):
            continue
        if not any(same_name(m, family.model) for m in entry.models):
            continue
        if any(entry.years.contains(y) for y in window):
            labels.append(f"kapsam dışı: {entry.reason}")
    if not labels:
        return None
    names = "; ".join(dict.fromkeys(labels))
    current = _generation_name(family)
    reason = _reason(
        "nesil_fiyat_teyit",
        f"fiyat {current} için çok düşük (piyasanın {pct_text(r)} altında): nesil / model yılı teyit "
        f"edilmeli; yakın yıllarda {names} da var",
        Severity.F2,
    )
    question = Question(
        code="soru_nesil_fiyat",
        text=f"Model yılı ve ilk tescil yılı nedir, araç hangi nesil ({current} mi)? Ruhsat fotoğrafı "
             "paylaşabilir misiniz?",
        priority=24,
    )
    return reason, question


def _analyze(
    ctx: EvaluationContext,
    *,
    settings: Settings,
    rules: RulesFile,
    materials: PanelMaterialFile,
    k_history: KHistory | None,
    catalog: ModelsFile | None,
) -> Analysis:
    listing, facts, match = ctx.listing, ctx.facts, ctx.model_match
    fr = ctx.filter_result
    ext = rules_extensions(rules)
    bands = ext.bands
    tier = fr.tier or (match.tier if match is not None else Tier.P4)
    if tier is Tier.X:
        tier = Tier.P4
    price = listing.price
    cash = price.cash if price is not None and price.status.enters_band else None
    fv = ctx.fair_value
    calib = ext.calibration
    family_key = match.family_key if match is not None else None
    # U17: the market is the typical asking price of comparable listings (valuation p50); the
    # calibration compares the price with the user's value = market x the family's appeal.
    appeal = appeal_factor(catalog, family_key)
    market = fv.p50 if fv is not None and fv.p50 > 0 else None
    r_market = (cash / market - 1.0) if cash is not None and market else None
    r = (cash / (market * appeal) - 1.0) if cash is not None and market else None
    # Row 4 compares with the clean (undamaged) market when valuation deducted damage priors.
    clean_p50 = fv.p50_clean if fv is not None and fv.p50_clean else None
    r_clean = (cash / (clean_p50 * appeal) - 1.0) if cash is not None and clean_p50 else r
    dist_pp = distance_pp(
        ctx.distance_km, same_city=same_name(listing.city, settings.distance.base_city), settings=settings
    )
    applied_pp = min(dist_pp, bands.max_distance_pp)  # U17/U21: at most +2 points, never shown
    threshold = bands.alinir_max + bands.shift_for(tier) - applied_pp / 100.0
    # U19 favourites only for a listed match (an unlisted variant of a favourite family is P4).
    favourite = favourite_for(catalog, family_key) if tier in (Tier.P1, Tier.P2) else None
    budget = favourite.budget_ceiling if favourite is not None else settings.price.budget_after_negotiation
    neg = ctx.negotiation
    if neg is not None and favourite is not None and cash:
        neg = with_budget(neg, cash, budget)  # U19: the favourite's own ceiling
    if neg is not None and neg.p_final_le_budget is not None:
        p_budget: float | None = neg.p_final_le_budget
    elif cash is not None and cash <= budget:
        p_budget = 1.0
    else:
        p_budget = None
    confidence = fv.confidence if fv is not None else None
    year = ctx.as_of.year

    issues = _Issues()
    f4 = check_f4(listing, facts, ctx.keyword_hits, rules, current_year=year)
    for reason in f4.reasons:
        issues.add(reason.model_copy(update={"severity": Severity.R}))
    _filter_flags(f4.flags, issues)
    # Spec 6.1 'Records' row: flood/fire is R at F5 (shown as ALINMAZ with the reason; D4).
    flood_hit = any(
        h.active and h.group == KeywordGroup.FLOOD_FIRE and h.severity is Severity.R for h in ctx.keyword_hits
    )
    if facts.flood_fire is True and not flood_hit:
        issues.add(_reason("sel_yangin", "sel / yangın hasarlı", Severity.R))
    issues.questions.extend(f4.questions)
    _filter_flags(fr.flags, issues)
    issues.questions.extend(fr.questions)
    # Reserved/sold badge (decision 2026-11-30): rules own the reason and the question; a copy
    # passed in by the caller (pipeline availability_notes) is replaced, not repeated.
    reserved = reservation_reason(listing) if ext.gate.reserved_blocks_alinir else None
    if reserved is not None:
        issues.add(reserved, QUESTION_RESERVED)
    fr_codes = {f.code for f in fr.flags}
    ctx_flags = [
        f for f in ctx.flags
        if _DUPLICATE_NOTES.get(f.code) not in fr_codes and not (reserved is not None and f.code == reserved.code)
    ]
    _filter_flags(ctx_flags, issues)
    issues.questions.extend(
        q for q in ctx.questions if not (reserved is not None and q.code == QUESTION_RESERVED.code)
    )
    if not ctx.row_level:
        k3 = generation_price_issue(listing, match, r, catalog, ext.generation)
        if k3 is not None:
            issues.add(*k3)
    # U26: a confidently read km above 200,000 hides the car (the Corolla 1.8 Hybrid families keep
    # their favourite ceiling instead); an unconfirmed km above a limit is asked, never eliminates.
    km_ok, km_unsure = km_reading(listing, facts, current_year=year, low_confidence=ext.damage.low_confidence)
    hide_cap = None if family_key in calib.km_hide_exempt_families else calib.km_hide_above
    if hide_cap is not None and km_ok is not None and km_ok > hide_cap:
        issues.add(_reason("km_200_ustu", f"km {_km_text(hide_cap)} üstü ({_km_text(km_ok)} km)", Severity.R))
    else:
        fav_cap = favourite.km_no_penalty_max if favourite is not None and favourite.km_no_penalty_max else None
        caps = [cap for cap in (hide_cap, fav_cap) if cap]
        limit = min(caps) if caps else None
        if km_unsure is not None and limit is not None and km_unsure > limit and (km_ok is None or km_ok <= limit):
            issues.add(
                _reason(
                    "km_teyit",
                    f"km {_km_text(km_unsure)} görünüyor ama güvenilir okunmadı: teyit edilmeli "
                    f"({_km_text(limit)} km üstü elenir)",
                    Severity.F2,
                ),
                QUESTION_KM,
            )

    damage = assess_damage(
        facts,
        make=listing.make,
        model=listing.model,
        generation=match.generation if match is not None else None,
        model_year=listing.model_year,
        rules=rules,
        materials=materials,
        paint_allowance=favourite.max_painted_bolt_on if favourite is not None else 0,
    )
    for finding in damage.findings:
        issues.add(finding.reason, finding.question)
    for text in damage.teyit:
        issues.teyit.append(_reason("teyit_yapisal", text))

    current_k = fv.k if fv is not None and fv.k else (fv.p50 if fv is not None else None)
    tramer = assess_tramer(
        facts.tramer,
        model_year=listing.model_year,
        current_k=current_k,
        k_history=k_history,
        rules=rules.tramer,
        current_year=year,
        nominal=calib.tramer_nominal == "all" or (calib.tramer_nominal == "favourites" and favourite is not None),
    )
    if fv is not None and not fv.k and tramer.known and tramer.ratio_high:
        tramer.notes.append("kasko değeri yok: oran adil değere göre yaklaşık hesaplandı")
    tramer_ok = favourite_tramer_ok(tramer, facts, favourite)
    if tramer_ok:
        tramer = tramer.model_copy(
            update={
                "severity": Severity.A,
                "question": None,
                "notes": [*tramer.notes, "favori model: %10'a kadar civatalı tramer normal sayıldı"],
            }
        )
    _tramer_issues(tramer, issues)

    low_confidence = ext.damage.low_confidence
    _keyword_issues(ctx.keyword_hits, issues, rules, facts, low_confidence=low_confidence)
    for item in facts.mechanical:
        issues.add(_reason("yakin_masraf", f"yakın masraf: {item}"))
    for item in facts.legal:
        issues.add(_reason("hukuki", f"hukuki durum: {item}", Severity.F2), QUESTION_LEGAL)
    # K12 + U18: no ALINIR without report evidence, unless hood, roof and pillars are known clean
    # from the listing itself - then the first action is to ask for the report.
    evidence = None if ctx.row_level else report_evidence(listing, facts, ext.gate, low_confidence=low_confidence)
    listing_clean = not ctx.row_level and listing_clean_hood_roof_pillars(damage, issues.f2)
    must_report = report_required(catalog, family_key)  # user calibration #6: U18 does not apply
    lever = knowledge_text(catalog, family_key, "negotiation_lever")
    if lever and not ctx.row_level:
        issues.notes.append(_reason("pazarlik_kozu", f"pazarlık kozu: {lever}"))
    first_action: str | None = None
    if not ctx.row_level and ext.gate.require_report and evidence is None:
        if ext.gate.report_optional_when_listing_clean and listing_clean and not must_report:
            first_action = FIRST_ACTION_REPORT
            issues.teyit.append(
                _reason(
                    "teyit_ekspertiz",
                    "ekspertiz raporu yok: kaput, tavan ve direkler ilan bilgisine göre temiz — ilk iş raporu iste",
                )
            )
            issues.questions.append(QUESTION_EKSPERTIZ_FIRST)
        elif must_report:
            question_text = knowledge_text(catalog, family_key, "report_question") or QUESTION_EKSPERTIZ.text
            issues.add(
                _reason("ekspertiz_sart", "bu model için ekspertiz raporu şart: rapor gelmeden ✅ verilmez", Severity.F2),
                Question(code="soru_ekspertiz_sart", text=question_text, priority=QUESTION_EKSPERTIZ.priority),
            )
        else:
            issues.add(
                _reason(
                    "ekspertiz_yok",
                    "ekspertiz raporu yok: kaput, tavan ve direkler belgeyle teyit edilmedi",
                    Severity.F2,
                ),
                QUESTION_EKSPERTIZ,
            )
    elif evidence != "belge" and (facts.ekspertiz is None or not facts.ekspertiz.present):
        issues.teyit.append(_reason("teyit_ekspertiz", "ekspertiz: teyit edilecek (bağımsız ekspertiz şart)"))

    if not ctx.row_level and facts.heavy_damage is None:
        issues.add(_reason("agir_hasar_bilinmiyor", "ağır hasar kaydı belirtilmemiş", Severity.F2),
                   QUESTION_HEAVY_DAMAGE)
    open_lpg = not ctx.row_level and lpg_gate_open(listing, facts, ctx.keyword_hits, rules.gate)
    if open_lpg:
        fuel = listing.fuel or facts.values.get("fuel") or "belirtilmemiş"
        cues = weak_lpg_cues(facts)
        if cues:
            cue = cues[-1]
            message = f"LPG ipucu var, teyit edilmeli: {cue.evidence or 'düşük güvenli okuma'} (yakıt: {fuel})"
        else:
            message = f"LPG durumu teyit edilmeli (yakıt: {fuel})"
        issues.add(_reason("lpg_teyit", message, Severity.F2), QUESTION_LPG)

    scam = assess_scam(
        listing,
        facts,
        ctx.keyword_hits,
        r=r_market,  # suspicious cheapness is judged against the plain market, not the appeal
        very_cheap_r=settings.thresholds.very_cheap_banner_pp / 100.0,
        rules=rules.scam,
    )
    motivated = assess_motivated(
        listing,
        facts,
        ctx.keyword_hits,
        ctx.history,
        rules=rules.motivated,
        options=ext.motivated,
        as_of=ctx.as_of,
    )
    liquidity = None
    if catalog is not None and match is not None and match.family_key:
        family = catalog.family(match.family_key)
        liquidity = family.liquidity if family is not None else None
    resale = assess_resale(
        listing, facts, damage, tramer, match, liquidity=liquidity, rules=rules.resale, options=ext.resale
    )

    issues.r = dedupe_reasons(issues.r)
    issues.x = dedupe_reasons(issues.x)
    issues.f2 = dedupe_reasons(issues.f2)
    issues.notes = dedupe_reasons(issues.notes)
    issues.teyit = dedupe_reasons(issues.teyit)
    gate_ok = (
        damage.gate_ok and facts.heavy_damage is False and not open_lpg and not issues.f2
        and not issues.x and not issues.r
    )
    # U17 edge tolerance: 'everything else is clean' = gate clear, no damage or tramer note.
    clean_profile = (
        gate_ok
        and not ctx.row_level
        and not any(f.severity is Severity.F1 for f in damage.findings)
        and tramer.known
        and tramer.severity is Severity.A
    )
    inputs = DecisionInputs(
        any_r=bool(issues.r),
        price_bait=price is None or price.status.is_bait or cash is None,
        user_sent=ctx.user_sent,
        tracked=ctx.tracked,
        scam_high=scam.level == "high",
        only_x=bool(issues.x) and not issues.r,
        r=r,
        r_clean=r_clean,
        r_threshold=threshold,
        row_level=ctx.row_level,
        detail_known=not ctx.row_level,
        gate_ok=gate_ok,
        gate_open_items=bool(issues.f2),
        p_final_le_budget=p_budget,
        price_confidence=confidence,
        distance_km=ctx.distance_km,
        seller_type=listing.seller_type,
        distance_pp=dist_pp,
        tier=tier,
        extension_year=listing.model_year if match is not None and match.extension_year else None,
        clean_profile=clean_profile,
        favourite=favourite is not None,
        budget=budget,
        ask_in_budget=(cash <= budget) if calib.alinir_needs_ask_in_budget and cash is not None else None,
        detail_expected=(listing.extra or {}).get("detail_queued") is not False,
        km=km_ok,  # U26: only a confidently read km makes a favourite's limit a hard ❌
        km_limit=favourite.km_no_penalty_max if favourite is not None and favourite.km_no_penalty_max else None,
    )
    return Analysis(
        tier=tier,
        cash=cash,
        r=r,
        r_threshold=threshold,
        distance_pp=applied_pp,
        p_final_le_budget=p_budget,
        price_confidence=confidence,
        damage=damage,
        tramer=tramer,
        scam=scam,
        motivated=motivated,
        resale=resale,
        issues=issues,
        lpg_open=open_lpg,
        inputs=inputs,
        report_evidence=evidence,
        bands=bands,
        favourite=favourite,
        budget=budget,
        negotiation=neg,
        market_ask=market,
        first_action=first_action,
        listing_clean=listing_clean,
        tramer_ok=tramer_ok,
        r_market=r_market,
        appeal=appeal,
        low_confidence=low_confidence,
    )


def build_inputs(
    ctx: EvaluationContext,
    *,
    settings: Settings,
    rules: RulesFile,
    materials: PanelMaterialFile,
    k_history: KHistory | None = None,
    catalog: ModelsFile | None = None,
) -> DecisionInputs:
    """The flat decision inputs evaluate() would use for this context."""
    return _analyze(
        ctx, settings=settings, rules=rules, materials=materials, k_history=k_history, catalog=catalog
    ).inputs


def _assemble_reasons(decision: Decision, a: Analysis, settings: Settings, minimum: Confidence) -> list[Reason]:
    issues = a.issues
    row = decision.row
    reasons: list[Reason] = []
    if row == 1:
        reasons += issues.r + decision.reasons
    elif row == 3:
        reasons += decision.reasons + [_reason("dolandiricilik_isaret", s) for s in a.scam.signals_tr()]
    elif row == 4:
        reasons += decision.reasons + issues.x + issues.f2 + issues.notes + issues.teyit
    elif row in (6, 7, 8, 9):
        reasons += decision.reasons + issues.f2 + issues.notes + issues.teyit
        if edge_lifted(a.inputs, a.bands, minimum):
            reasons.append(
                _reason("bant_siniri", "fiyat bant sınırında; kondisyon temiz olduğu için üst banda alındı")
            )
    elif row == 10:
        reasons += decision.reasons + (issues.x if a.inputs.only_x else [])
    else:
        reasons += decision.reasons
    if a.scam.banner and row in (4, 5, 6, 7, 8, 9):
        reasons.append(_reason("cok_ucuz", a.scam.banner))
    if a.scam.level == "medium" and row in (4, 5, 6, 7, 8, 9):
        reasons.append(_reason("dolandiricilik_dikkat", "dikkat: " + ", ".join(a.scam.signals_tr())))
    return dedupe_reasons(reasons)


def _assemble_questions(decision: Decision, a: Analysis) -> list[Question]:
    if decision.row in (4, 6, 7, 8, 9):
        return dedupe_questions([*decision.questions, *a.issues.questions])
    return dedupe_questions(decision.questions)


def _hidden_reason(decision: Decision, a: Analysis) -> str | None:
    """U15: the Elenenler line of a hidden verdict (None = shown)."""
    if decision.row == 1:
        first = a.issues.r[0].message if a.issues.r else "kesin kurala aykırı"
        return f"kesin kural: {first}"
    if decision.row == 3:
        signals = ", ".join(a.scam.signals_tr()) or "kapora / ön ödeme"
        return f"dolandırıcılık şüphesi: {signals}"
    if decision.row == 5 and decision.category is Category.ALINMAZ:
        # decision P12 / round 5: a P3/P4 row, or a row whose page will not be read, is never shown
        return decision.reasons[0].message if decision.reasons else ROW_UNLISTED_TEXT
    # U24: an only-X car that is not very cheap is no longer hidden for its price (the X items are
    # U25 İnceleme or a fact the AI weighs).
    return None


# =========================================================================== U24 / U25 authority

TIER_NOT_CHEAP_TEXT = "listende olmayan/dikkat grubundaki model, fiyatı çok ucuz değil"
QUESTION_CASH = Question(code="soru_nakit_fiyat", text="Nakit (peşin) fiyatı nedir?", priority=1)
_LOW_TIERS = (Tier.P3, Tier.P4)


def km_hard_limit(i: DecisionInputs) -> bool:
    """U19 calibration: a favourite above its km ceiling is a visible ❌ (rules, no AI; U24 point 4)."""
    return _detail(i) and i.km_over_limit


def tier_not_cheap(decision: Decision, i: DecisionInputs) -> bool:
    """Round 5 rule of the user (2026-11-30, the server's 'Opel Grandland X → ALINMAZ P4'): a P3/P4
    model ('Dikkat' group / not on the user's list) is shown only when its price reaches the stricter
    P3/P4 ✅ edge (rules.yaml bands.tier_shift); otherwise it is hidden and never sent to the AI. A
    row-level listing without a row price keeps waiting (⏳) for its page."""
    if i.tier not in _LOW_TIERS or decision.row == 5:  # a P3/P4 result row is hidden by row 5 itself
        return False
    return decision.band not in GOOD_BANDS


def ai_decision_of(ctx: EvaluationContext) -> dict[str, Any] | None:
    """The AI decision of the context: ``ctx.ai_decision`` (U24), else one built from an older
    ``ai_category`` + F6 reasons (deep evaluations stored before U24)."""
    decision = ctx.ai_decision
    if isinstance(decision, Mapping) and str(decision.get("verdict") or "") in AI_VERDICTS:
        return dict(decision)
    if ctx.ai_category is None:
        return None
    reason = next((r.message for r in ctx.ai_reasons if r.message.strip()), None)
    return {"verdict": ctx.ai_category.value, "short_reason": reason, "strong": False, "details": None}


_AI_REASON_SEVERITY_U24: dict[Category, Severity | None] = {
    Category.ALINMAZ: Severity.R,
    Category.DOLANDIRICILIK: Severity.R,
    Category.RISKLI_UCUZ: Severity.X,
}
# Reason codes that state the rule's own price verdict (U24: never a ❌ for price/value).
_PRICE_VERDICT_CODES = frozenset(
    {"pahali", "piyasa_fiyatinda", "butce_bilinmiyor", "butce_disi", "adil_deger_yok", "x_yeterince_ucuz_degil",
     "fiyat_nakit_degil"}
)


def _price_fact_reason(decision: Decision, i: DecisionInputs) -> Reason | None:
    """The rules' price numbers as a neutral fact for a car the AI decides (no ❌ wording)."""
    if decision.row == 2:
        return _reason("fiyat_nakit_degil", "ilan fiyatı nakit değil veya belirsiz (peşinat/kredili/takaslı/yer tutucu): "
                                            "nakit fiyatı sorulmalı")
    if i.r is None:
        return _reason("fiyat_bilgi", "piyasa değeri hesaplanamadı (karşılaştırılacak fiyat yok)")
    text = f"fiyat {_r_text(i.r)}"
    if i.p_final_le_budget is not None and i.p_final_le_budget < 0.5:
        text += f"; pazarlıkla {tl_text(i.budget) if i.budget else 'bütçeye'} sınırına inme olasılığı {pct_text(i.p_final_le_budget)}"
    return _reason("fiyat_bilgi", text)


def _ai_questions(details: Mapping[str, Any] | None) -> list[Question]:
    questions = details.get("questions") if isinstance(details, Mapping) else None
    out: list[Question] = []
    for index, text in enumerate(questions or []):
        if isinstance(text, str) and text.strip():
            out.append(Question(code=f"soru_yz_{index + 1}", text=" ".join(text.split()), priority=3 + index))
    return out


def _ai_offer(details: Mapping[str, Any] | None, rule_offer: dict[str, Any] | None) -> dict[str, Any] | None:
    """The AI's açılış / hedef / son sınır as the offer shown (U24), else the rules' offer."""
    if not isinstance(details, Mapping):
        return rule_offer
    opening = details.get("opening")
    if not isinstance(opening, int) or isinstance(opening, bool) or opening <= 0:
        return rule_offer
    target = details.get("target") if isinstance(details.get("target"), int) else None
    ceiling = details.get("ceiling") if isinstance(details.get("ceiling"), int) else None
    line = f"🤝 Teklif: {tl_text(opening)}"
    parts = [f"açılış {tl_text(opening)}"]
    if target:
        parts.append(f"hedef {tl_text(target)}")
    if ceiling:
        parts.append(f"son sınır {tl_text(ceiling)}")
    return {"opening": opening, "target": target, "ceiling": ceiling, "line": line,
            "detail": "🤝 " + " · ".join(parts), "source": "yz"}


@dataclass
class U24Verdict:
    """The shown verdict after the U24/U25 authority split (see :func:`_u24_verdict`)."""

    category: Category
    delivery: Delivery
    reasons: list[Reason]
    questions: list[Question]
    authority: str
    hidden_reason: str | None = None
    ai_pending: bool = False
    ai: dict[str, Any] | None = None
    ai_category: Category | None = None
    outage_fallback: bool = False
    inceleme: dict[str, Any] | None = None


def _ai_category(ai: Mapping[str, Any] | None) -> Category | None:
    if not ai:
        return None
    verdict = str(ai.get("verdict") or "")
    if verdict == AI_VERDICT_INCELE:
        return Category.ARA
    try:
        return Category(verdict)
    except ValueError:
        return None


def _fact_reasons(a: Analysis) -> list[Reason]:
    """The rules' facts for a car the AI or the user decides: X, F2 items, notes, items to confirm and
    the scam banner (never a price verdict)."""
    issues = a.issues
    reasons = [*issues.x, *issues.f2, *issues.notes, *issues.teyit]
    if a.scam.banner:
        reasons.append(_reason("cok_ucuz", a.scam.banner))
    if a.scam.level == "medium":
        reasons.append(_reason("dolandiricilik_dikkat", "dikkat: " + ", ".join(a.scam.signals_tr())))
    return reasons


def _tier_hide_text(i: DecisionInputs, bands: BandOptions, minimum: Confidence) -> str:
    if i.r is None:
        return f"{TIER_NOT_CHEAP_TEXT} (piyasa değeri hesaplanamadı)"
    alinir_edge = band_edges(i, bands, minimum)[1]
    return f"{TIER_NOT_CHEAP_TEXT} ({_r_text(i.r)}; gösterilmesi için en az {_edge_text(alinir_edge)})"


def _u24_verdict(
    ctx: EvaluationContext, decision: Decision, a: Analysis, settings: Settings, minimum: Confidence
) -> U24Verdict:
    """U24 'AI karar verir' + U25 İnceleme (decisions.md, user decisions 2026-11-30 evening).

    1. Hard rules stay deterministic and final (no AI): any R (hood/roof work, pillars, podye,
       chassis, cutting/welding, >= 5 worked or >= 3 replaced panels, full repaint, heavy damage,
       LPG, km 200,000+ ...), a scam suspicion, a row-level listing (⏳, U16), a favourite above its
       km ceiling (visible ❌) and - round 5 - a P3/P4 model that is not very cheap (hidden).
    2. U25 İnceleme triggers (:mod:`kelepir.rules.inceleme`): the user decides (category ARA, no card).
    3. Everything else: the AI's verdict is the category (ALINIR / ARA / ALINMAZ / RISKLI_UCUZ,
       INCELE = İnceleme). Before it decides the car is '📞 ARA · 🤖 AI değerlendiriyor' - never ❌
       for its price; while the AI cannot run (outage) a rule-clear ✅ (decision row 6) is ✅.
    """
    i = a.inputs
    rule_reasons = _assemble_reasons(decision, a, settings, minimum)
    rule_questions = _assemble_questions(decision, a)
    ai = ai_decision_of(ctx)
    ai_category = _ai_category(ai)
    hidden = _hidden_reason(decision, a)
    if hidden is not None:
        return U24Verdict(decision.category, decision.delivery, rule_reasons, rule_questions, AUTHORITY_RULES,
                          hidden_reason=hidden, ai_category=ai_category)
    if tier_not_cheap(decision, i):
        text = _tier_hide_text(i, a.bands, minimum)
        return U24Verdict(Category.ALINMAZ, Delivery.SILENT, [_reason("model_ucuz_degil", text)], [],
                          AUTHORITY_RULES, hidden_reason=text)
    if (decision.row == 5 and not ctx.ai_disabled) or km_hard_limit(i):
        return U24Verdict(decision.category, decision.delivery, rule_reasons, rule_questions, AUTHORITY_RULES)
    cash_question = [QUESTION_CASH] if decision.row == 2 else []  # U24: a non-cash price is asked, never ❌
    questions = dedupe_questions([*cash_question, *decision.questions, *a.issues.questions])
    price_fact = _price_fact_reason(decision, i)
    if decision.row in (2, 10):
        # the rules' ❌ wording ('pahalı', 'bütçe dışı', 'nakit değil') becomes a neutral price fact
        facts = [*([price_fact] if price_fact else []), *_fact_reasons(a)]
    else:
        facts = list(rule_reasons)  # rows 4, 6-9: the rules' numbers and findings, as information
    price_fact = None
    triggers = inceleme_reasons(a.damage, ctx.facts, ctx.keyword_hits,
                                low_confidence=rules_low_confidence(a))
    if triggers:
        line = "; ".join(triggers[:2]) + (f" (+{len(triggers) - 2})" if len(triggers) > 2 else "")
        lead = _reason("inceleme", f"🔍 İnceleme: {line} — kararı sen ver")
        reasons = dedupe_reasons([lead, *([price_fact] if price_fact else []), *facts])
        return U24Verdict(Category.ARA, Delivery.SILENT, reasons, questions, AUTHORITY_INCELEME,
                          ai=ai, ai_category=ai_category,
                          inceleme={"reason": line, "reasons": triggers, "source": AUTHORITY_RULES})
    if ai is not None and ai_category is not None:
        short = ai.get("short_reason") if isinstance(ai.get("short_reason"), str) else None
        if ai.get("verdict") == AI_VERDICT_INCELE:
            text = short or "yapay zekâ emin olamadı"
            lead = _reason("yz_inceleme", f"🔍 İnceleme (yapay zekâ): {text}")
            reasons = dedupe_reasons([lead, *([price_fact] if price_fact else []), *facts])
            return U24Verdict(Category.ARA, Delivery.SILENT, reasons, questions, AUTHORITY_INCELEME, ai=ai,
                              ai_category=Category.ARA, inceleme={"reason": text, "source": AUTHORITY_AI})
        lead = Reason(code="yz_karari", message=short or f"yapay zekâ kararı: {ai_category.label_tr}",
                      severity=_AI_REASON_SEVERITY_U24.get(ai_category), step=FilterStep.F6)
        ai_reasons = [lead, *(r for r in ctx.ai_reasons if r.message.strip() and r.message != short)]
        if ai_category in (Category.ALINMAZ, Category.DOLANDIRICILIK):
            # U24: 'alınmaması için 2 cümlelik sebep varsa yaz geç' - the AI's reason only, no questions.
            return U24Verdict(ai_category, Delivery.SILENT, dedupe_reasons([lead]), [], AUTHORITY_AI, ai=ai,
                              ai_category=ai_category)
        details = ai.get("details") if isinstance(ai.get("details"), Mapping) else None
        reasons = dedupe_reasons([*ai_reasons, *([price_fact] if price_fact else []), *facts])
        delivery = Delivery.LOUD if ai_category is Category.ALINIR else Delivery.SILENT
        return U24Verdict(ai_category, delivery, reasons, dedupe_questions([*_ai_questions(details), *questions]),
                          AUTHORITY_AI, ai=ai, ai_category=ai_category)
    if ctx.ai_disabled:
        # 'ai.provider: none': no AI will decide, so the rules decide. U24 still holds (2026-12-08, owner):
        # only a hard rule (hidden above) is ❌; a soft ❌ of the old decision table (price, budget, non-cash
        # price, page not read) becomes 📞 ARA with the rules' findings as information.
        lead = _reason("yz_kapali", f"{AI_DISABLED_TEXT}: karar kurallara göre")
        if decision.category is Category.ALINMAZ:
            return U24Verdict(Category.ARA, Delivery.SILENT, dedupe_reasons([lead, *facts]), questions,
                              AUTHORITY_RULES)
        return U24Verdict(decision.category, decision.delivery, dedupe_reasons([lead, *rule_reasons]),
                          rule_questions, AUTHORITY_RULES)
    if ctx.ai_outage and decision.row == 6 and decision.category is Category.ALINIR:
        lead = _reason("yz_yapilamadi_kural",
                       f"{AI_OUTAGE_TEXT}: kurallara göre ✅ (fiyat değerinin altında, kaput/tavan/direkler temiz)")
        return U24Verdict(Category.ALINIR, Delivery.LOUD, dedupe_reasons([lead, *rule_reasons]), rule_questions,
                          AUTHORITY_AI, outage_fallback=True)
    lead = _reason("yz_bekleniyor",
                   f"{AI_OUTAGE_TEXT if ctx.ai_outage else AI_PENDING_TEXT}: son kararı yapay zekâ verecek")
    reasons = dedupe_reasons([lead, *([price_fact] if price_fact else []), *facts])
    return U24Verdict(Category.ARA, Delivery.SILENT, reasons, questions, AUTHORITY_AI, ai_pending=True)


def rules_low_confidence(a: Analysis) -> float:
    """The damage module's low-confidence threshold (rules.yaml extensions.damage.low_confidence)."""
    return a.low_confidence


def _olur(decision_band: str | None, a: Analysis, rules: RulesFile, minimum: Confidence, listing: Listing) -> OlurScore:
    opts = rules_extensions(rules).olur
    hood_roof_unknown = any(a.damage.statuses.get(p) in (None, PartStatus.UNKNOWN) for p in (Part.HOOD, Part.ROOF))
    return olur_score(
        band=decision_band,
        low_confidence=not _conf_ok(a.inputs, minimum),
        favourite=a.favourite is not None,
        km_no_penalty_max=a.favourite.km_no_penalty_max if a.favourite is not None else 0,
        painted=a.damage.painted_count,
        replaced=a.damage.replaced_count,
        open_items=len(a.issues.f2),
        hood_roof_unknown=hood_roof_unknown,
        tramer=a.tramer,
        tramer_ok=a.tramer_ok,
        p_budget=a.p_final_le_budget,
        km=listing.km,
        opts=opts,
    )


def evaluate(
    ctx: EvaluationContext,
    *,
    settings: Settings,
    rules: RulesFile,
    materials: PanelMaterialFile,
    k_history: KHistory | None = None,
    catalog: ModelsFile | None = None,
    rules_only: bool = False,
) -> Evaluation:
    """Full F5: damage + microns + tramer + scam + motivated + resale + decision list.

    ``rules_only=True`` returns the decision list's own verdict (rows 1-10 without the U24/U25
    authority split and without the AI): the deterministic layer for tests and diagnostics.

    Requires ``ctx.filter_result.passed``. Uses ``ctx.fair_value``/``ctx.negotiation`` from
    valuation; ``ctx.ai_decision`` (or an older ``ctx.ai_category``) is the AI's verdict that decides
    every car the hard rules do not (U24, :func:`_u24_verdict`). Returns an Evaluation with
    category, delivery, rule_row, reasons, questions (elimination order) and scores; the U15-U19
    flags are in ``scores.extra`` (:mod:`kelepir.rules.verdict`).

    Pure and deterministic (``ctx.as_of`` is the clock). A failed filter result gives an
    Evaluation without category (hidden, Elenenler). ``k_history`` = {claim year: K of this TSB
    type/model year} or a ``(year, month) -> K`` lookup callable; ``catalog``
    (config/models.yaml) adds family liquidity, favourites (U19) and the maintenance reserve. The
    F4 checks run again here, so facts learned later (deep stage, user notes) still reject
    deterministically.
    """
    fr = ctx.filter_result
    if not fr.passed:
        reason = fr.reasons[0].message if fr.reasons else "filtre"
        return Evaluation(
            listing_id=ctx.listing.id,
            stage=ctx.stage,
            category=None,
            tier=fr.tier,
            filter_result=fr,
            reasons=list(fr.reasons),
            questions=list(fr.questions),
            ai_category=ctx.ai_category,
            scores=Scores(extra={EXTRA_HIDDEN: True, EXTRA_HIDDEN_REASON: reason}),
            created_at=ctx.as_of,
        )
    a = _analyze(
        ctx, settings=settings, rules=rules, materials=materials, k_history=k_history, catalog=catalog
    )
    minimum = rules.gate.min_price_confidence
    decision = decide(a.inputs, settings, min_price_confidence=minimum, bands=a.bands)
    if km_hard_limit(a.inputs) and decision.row not in (1, 3, 5):
        # U24 point 4: a favourite above its km ceiling stays a visible ❌ with one sentence (no AI).
        decision = Decision(category=Category.ALINMAZ, delivery=Delivery.SILENT, row=10,
                            reasons=[_row10_reason(a.inputs, settings, minimum, a.bands)], band=decision.band)
    if rules_only:
        # The decision list's own verdict (rows 1-10, no U24/U25 authority, no AI): the deterministic
        # layer the decision-list tests check; the app always shows the U24 verdict.
        u24 = U24Verdict(decision.category, decision.delivery, _assemble_reasons(decision, a, settings, minimum),
                         _assemble_questions(decision, a), AUTHORITY_RULES, hidden_reason=_hidden_reason(decision, a))
    else:
        u24 = _u24_verdict(ctx, decision, a, settings, minimum)
    category, delivery = u24.category, u24.delivery
    reasons, questions = u24.reasons, u24.questions

    hidden_reason = u24.hidden_reason
    hidden = hidden_reason is not None
    pending = decision.row == 5 and category is Category.ARA and a.inputs.detail_expected and not hidden
    firsat = (
        category is Category.ALINIR and not hidden and decision.band == BAND_FIRSAT and _conf_ok(a.inputs, minimum)
    )
    shown = not hidden and not pending
    offer = None
    if shown and a.cash and category in (Category.ALINIR, Category.ARA, Category.RISKLI_UCUZ):
        expected = a.negotiation.expected_final if a.negotiation is not None else None
        offer = offer_plan(a.cash, expected_final=expected)
    offer_extra = offer.to_extra() if offer is not None else None
    if offer_extra is not None and u24.authority == AUTHORITY_AI and u24.ai is not None:
        details = u24.ai.get("details") if u24.ai.get("verdict") in ("ALINIR", "ARA") else None
        offer_extra = _ai_offer(details, offer_extra)
    olur = _olur(decision.band, a, rules, minimum, ctx.listing) if shown and category is not None else None
    reserve = None
    if a.favourite is not None and shown and ctx.model_match is not None:
        reserve = maintenance_reserve(
            catalog, ctx.model_match.family_key, km=ctx.listing.km, model_year=ctx.listing.model_year,
            current_year=ctx.as_of.year,
        )
    if firsat:
        label = LABEL_FIRSAT
    elif pending:
        label = LABEL_PENDING
    elif u24.inceleme is not None and not hidden:
        label = LABEL_INCELEME
    else:
        label = category.label_tr

    damage, tramer = a.damage, a.tramer
    scores = Scores(
        r=a.r,
        r_threshold=a.r_threshold,
        row_level=ctx.row_level,
        distance_km=ctx.distance_km,
        distance_pp=a.distance_pp,
        scam_score=a.scam.score,
        scam_level=a.scam.level,
        motivated_score=a.motivated.score,
        resale=a.resale.level,
        resale_blockers=a.resale.blockers,
        tramer_ratio=tramer.ratio_high,
        price_confidence=a.price_confidence,
        extra={
            "rule_category": decision.category.value,
            "decision_row": decision.row,
            # U24 / U25 (keys: kelepir.rules.verdict)
            EXTRA_AUTHORITY: u24.authority,
            EXTRA_AI_PENDING: u24.ai_pending,
            EXTRA_AI: u24.ai,
            EXTRA_AI_OUTAGE: u24.outage_fallback,
            EXTRA_INCELEME: u24.inceleme if not hidden else None,
            "tier": a.tier.value,
            "p_final_le_budget": a.p_final_le_budget,
            "gate_ok": a.inputs.gate_ok,
            "gate_open": [r.code for r in a.issues.f2],
            "hard_rule_reject": decision.row == 1,
            "damage_summary": damage.summary_tr,
            "painted_count": damage.painted_count,
            "replaced_count": damage.replaced_count,
            "micron_baseline": damage.baseline.model_dump() if damage.baseline is not None else None,
            "tramer_summary": tramer.summary_tr(),
            "tramer_band": tramer.band_label,
            "tramer_ratio_low": tramer.ratio_low,
            "tramer_notes": tramer.notes,
            "resale_line": a.resale.line,
            "scam_signals": a.scam.signals_tr(),
            "scam_banner": a.scam.banner,
            "motivated_signals": a.motivated.signals_tr(),
            "firm_price": a.motivated.firm_price,
            "price_cuts": a.motivated.price_cuts,
            "teyit": [r.message for r in a.issues.teyit],
            "lpg_open": a.lpg_open,
            "report_evidence": a.report_evidence,
            # U15-U19 (keys: kelepir.rules.verdict)
            EXTRA_HIDDEN: hidden,
            EXTRA_HIDDEN_REASON: hidden_reason,
            EXTRA_PENDING_DETAIL: pending,
            EXTRA_FIRSAT: firsat,
            EXTRA_PRICE_BAND: decision.band,
            EXTRA_MARKET: a.market_ask,
            EXTRA_OFFER: offer_extra,
            EXTRA_FAVOURITE: favourite_extra(a.favourite) if a.favourite is not None else None,
            EXTRA_OLUR: olur.to_extra() if olur is not None else None,
            EXTRA_MAINTENANCE: reserve.to_extra() if reserve is not None else None,
            EXTRA_FIRST_ACTION: a.first_action if shown and category is not Category.ALINMAZ else None,
            EXTRA_BUDGET: a.budget,
            EXTRA_VERDICT_LABEL: label,
            EXTRA_R_MARKET: a.r_market,
            EXTRA_APPEAL: a.appeal,
        },
    )
    return Evaluation(
        listing_id=ctx.listing.id,
        stage=ctx.stage,
        category=category,
        tier=a.tier,
        delivery=delivery,
        rule_row=decision.row,
        reasons=reasons,
        filter_result=fr,
        fair_value=ctx.fair_value,
        negotiation=a.negotiation,
        scores=scores,
        questions=questions,
        ai_category=u24.ai_category,
        created_at=ctx.as_of,
    )
