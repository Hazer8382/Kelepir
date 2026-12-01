"""Shared pydantic v2 models: the data contract between modules (docs/contracts.md).

Units and naming conventions:
- Money is whole TL as ``int``; km is ``int``.
- Ratios are fractions unless the field name says otherwise: ``r = -0.10`` means 10 % below
  fair value. Fields ending in ``_pct`` are percent (``6.0`` = 6 %); ``_pp`` = percentage points.
- Probabilities are 0..1. Datetimes are timezone-aware (Europe/Istanbul, see core.timeutil).
- User-facing strings (``Reason.message``, ``Question.text``, ``Verdict`` texts) are Turkish.

All models reject unknown fields (``extra="forbid"``). Add new fields only with defaults so
JSON stored in the database keeps loading.
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from datetime import date, datetime
from enum import Enum
from pathlib import Path, PurePath
from typing import Any, Literal, Self

from pydantic import BaseModel, ConfigDict, Field, model_validator

from kelepir.core.enums import (
    DAMAGE_FIELD_PREFIX,
    Category,
    Channel,
    Confidence,
    Delivery,
    FactSource,
    FilterStep,
    GearboxClass,
    JobKind,
    JobLane,
    JobState,
    KmRollback,
    ListingSource,
    LpgState,
    OutboxState,
    Part,
    PartStatus,
    PriceStatus,
    SellerType,
    Severity,
    Stage,
    Tier,
    Visibility,
)
from kelepir.core.timeutil import now, to_db

# --------------------------------------------------------------------------- JSON helpers


def json_default(obj: Any) -> Any:
    """``json.dumps`` fallback for models, enums, datetimes, dates, paths and sets."""
    if isinstance(obj, BaseModel):
        return obj.model_dump(mode="json")
    if isinstance(obj, Enum):
        return obj.value
    if isinstance(obj, datetime):
        return to_db(obj)
    if isinstance(obj, date):
        return obj.isoformat()
    if isinstance(obj, PurePath):
        return str(obj)
    if isinstance(obj, (set, frozenset)):
        return sorted(obj, key=str)
    raise TypeError(f"{type(obj).__name__} is not JSON serializable")


def dumps(value: Any, *, canonical: bool = False) -> str:
    """Compact UTF-8 JSON (``ensure_ascii=False``). ``canonical`` sorts keys (for dedupe)."""
    return json.dumps(
        value,
        ensure_ascii=False,
        default=json_default,
        sort_keys=canonical,
        separators=(",", ":"),
    )


def canonical_json(value: Any) -> str:
    """Deterministic JSON text: equal values give equal strings (used for fact dedupe)."""
    return dumps(value, canonical=True)


def loads(text: str | bytes | None) -> Any:
    """Parse JSON text; ``None`` or empty input returns ``None``."""
    if text is None or text == "" or text == b"":
        return None
    return json.loads(text)


def damage_field(part: Part) -> str:
    """Fact field name for a part, e.g. ``damage.hood``."""
    return f"{DAMAGE_FIELD_PREFIX}{Part(part).value}"


def parse_damage_field(field: str) -> Part | None:
    """Inverse of :func:`damage_field`; ``None`` for non-damage or unknown parts."""
    if not field.startswith(DAMAGE_FIELD_PREFIX):
        return None
    try:
        return Part(field[len(DAMAGE_FIELD_PREFIX) :])
    except ValueError:
        return None


class KModel(BaseModel):
    """Base for all shared models: strict fields plus JSON helpers."""

    model_config = ConfigDict(extra="forbid", populate_by_name=True)

    def to_json(self) -> str:
        """Compact JSON text (UTF-8, non-ASCII kept)."""
        return self.model_dump_json()

    def to_jsonable(self) -> dict[str, Any]:
        """Plain JSON-compatible dict (enums as values, datetimes as ISO strings)."""
        return self.model_dump(mode="json")

    @classmethod
    def from_json(cls, data: str | bytes) -> Self:
        return cls.model_validate_json(data)

    @classmethod
    def from_jsonable(cls, data: Mapping[str, Any]) -> Self:
        return cls.model_validate(data)


# --------------------------------------------------------------------------- small parts


class Reason(KModel):
    """One machine-readable reason with its Turkish message (e.g. ``kaput boyalı``)."""

    code: str = Field(min_length=1)
    message: str
    severity: Severity | None = None
    step: FilterStep | None = None
    part: Part | None = None
    source: FactSource | None = None


class Question(KModel):
    """A question for the seller (Turkish). Lower ``priority`` = ask first (elimination order)."""

    code: str = Field(min_length=1)
    text: str
    priority: int = 50


class PriceInfo(KModel):
    """Asking price as written plus its normalised cash equivalent (spec 5.1).

    ``cash`` is set only for ``nakit`` (= amount) and ``kdv_haric`` (= amount x KDV multiplier);
    only ``cash`` enters F2 and valuation.
    """

    raw: str | None = None
    status: PriceStatus = PriceStatus.BELIRSIZ
    amount: int | None = Field(default=None, ge=0)
    cash: int | None = Field(default=None, ge=0)


class DamagePart(KModel):
    """Status of one part (spec 6.1) with optional micron reading and provenance."""

    part: Part
    status: PartStatus = PartStatus.UNKNOWN
    microns: int | None = Field(default=None, ge=0)
    source: FactSource | None = None
    confidence: float = Field(default=1.0, ge=0.0, le=1.0)
    evidence: str | None = None


class Fact(KModel):
    """A claim about a listing with provenance (DB table ``fact``).

    ``field`` is a :class:`kelepir.core.enums.FactField` value or ``damage.<Part>``;
    ``value`` is JSON-compatible (see FactField for shapes).
    """

    id: int | None = None
    field: str = Field(min_length=1)
    value: Any = None
    source: FactSource
    evidence: str | None = None
    confidence: float = Field(default=1.0, ge=0.0, le=1.0)
    created_at: datetime | None = None

    @property
    def part(self) -> Part | None:
        return parse_damage_field(self.field)

    @classmethod
    def damage(
        cls,
        part: Part,
        status: PartStatus,
        *,
        source: FactSource,
        microns: int | None = None,
        evidence: str | None = None,
        confidence: float = 1.0,
    ) -> Fact:
        """Build a ``damage.<part>`` fact with value ``{"status": ..., "microns": ...}``."""
        return cls(
            field=damage_field(part),
            value={"status": PartStatus(status).value, "microns": microns},
            source=source,
            evidence=evidence,
            confidence=confidence,
        )

    def as_damage_part(self) -> DamagePart | None:
        """Convert a damage fact to a :class:`DamagePart` (``None`` for other facts)."""
        part = self.part
        if part is None or not isinstance(self.value, Mapping):
            return None
        return DamagePart(
            part=part,
            status=PartStatus(self.value.get("status", PartStatus.UNKNOWN.value)),
            microns=self.value.get("microns"),
            source=self.source,
            confidence=self.confidence,
            evidence=self.evidence,
        )


class TramerRecord(KModel):
    """One insurance claim (tramer) amount with its claim year/month when known."""

    amount_tl: int = Field(ge=0)
    year: int | None = None
    month: int | None = Field(default=None, ge=1, le=12)
    note: str | None = None


class TramerInfo(KModel):
    """Tramer knowledge. ``declared_none`` ('tramer yok') does NOT mean accident-free."""

    declared_none: bool = False
    records: list[TramerRecord] = Field(default_factory=list)
    total_tl: int | None = Field(default=None, ge=0)
    bolt_on_only: bool | None = None

    @property
    def known_total(self) -> int | None:
        """Sum of records, else the stated total, else 0 if declared none, else unknown."""
        if self.records:
            return sum(r.amount_tl for r in self.records)
        if self.total_tl is not None:
            return self.total_tl
        if self.declared_none:
            return 0
        return None


class EkspertizInfo(KModel):
    """Inspection report metadata (firm, number, date, 'kontrol edilemedi' count)."""

    present: bool = True
    firm: str | None = None
    report_no: str | None = None
    report_date: date | None = None
    not_checked_count: int | None = Field(default=None, ge=0)
    verified: bool | None = None


class FactSheet(KModel):
    """Merged view of all facts of a listing (output of ``kelepir.ai.facts.merge_facts``).

    Unknown is ``None`` (or ``LpgState.UNKNOWN`` / ``PartStatus.UNKNOWN``), never 'clean'.
    """

    damage: dict[Part, DamagePart] = Field(default_factory=dict)
    heavy_damage: bool | None = None
    flood_fire: bool | None = None
    airbag_deployed: bool | None = None
    lpg: LpgState = LpgState.UNKNOWN
    taxi_commercial: bool | None = None
    fleet_rental: bool | None = None
    ma_plate: bool | None = None
    otv_exempt_recent: bool | None = None
    proxy_sale: bool | None = None
    km_rollback: KmRollback | None = None
    full_repaint: bool | None = None
    film_ppf: bool | None = None
    tramer: TramerInfo | None = None
    ekspertiz: EkspertizInfo | None = None
    mechanical: list[str] = Field(default_factory=list)
    legal: list[str] = Field(default_factory=list)
    scam_signals: list[str] = Field(default_factory=list)
    motivated_signals: list[str] = Field(default_factory=list)
    notes: list[str] = Field(default_factory=list)
    values: dict[str, Any] = Field(default_factory=dict)
    provenance: dict[str, list[Fact]] = Field(default_factory=dict)
    conflicts: list[str] = Field(default_factory=list)

    def part_status(self, part: Part) -> PartStatus:
        dp = self.damage.get(part)
        return dp.status if dp is not None else PartStatus.UNKNOWN


# --------------------------------------------------------------------------- listings


class Listing(KModel):
    """Normalised listing (DB table ``listing`` + latest price + provenance).

    ``plate_norm`` is persisted through the ``vehicle`` table; ``price`` comes from the latest
    observation. ``provenance`` maps a field name to the source that set it.
    """

    id: int | None = None
    source: ListingSource
    source_listing_id: str = Field(min_length=1)
    url: str | None = None
    visibility: Visibility
    vehicle_id: int | None = None
    plate_norm: str | None = None
    title: str | None = None
    description: str | None = None
    make: str | None = None
    model: str | None = None
    body: str | None = None
    package_text: str | None = None
    engine_text: str | None = None
    fuel: str | None = None
    gearbox_raw: str | None = None
    gearbox_class: GearboxClass = GearboxClass.UNKNOWN
    model_year: int | None = Field(default=None, ge=1950, le=2100)
    first_reg_year: int | None = Field(default=None, ge=1950, le=2100)
    km: int | None = Field(default=None, ge=0)
    color: str | None = None
    city: str | None = None
    district: str | None = None
    seller_type: SellerType = SellerType.UNKNOWN
    listing_date: date | None = None
    price: PriceInfo | None = None
    family_key: str | None = None
    tsb_key: str | None = None
    provenance: dict[str, FactSource] = Field(default_factory=dict)
    extra: dict[str, Any] = Field(default_factory=dict)
    first_seen: datetime | None = None
    last_seen: datetime | None = None

    @property
    def car_label(self) -> str:
        """Short label such as ``Corolla 1.8 Hybrid 2020`` (falls back to make or 'Araç')."""
        parts = [self.model or self.make or "Araç", self.engine_text, self.model_year]
        return " ".join(str(p) for p in parts if p not in (None, ""))


class RawInput(KModel):
    """What a channel delivered, before any parsing (spec 4).

    ``listing_id`` attaches the input to an existing listing (reply to a notification,
    'Yeniden analiz', 'Not ekle'). ``structured`` carries pre-structured payloads
    (Chrome extension JSON).
    """

    files: list[Path] = Field(default_factory=list)
    text: str | None = None
    links: list[str] = Field(default_factory=list)
    source: ListingSource | None = None
    channel: Channel
    received_at: datetime = Field(default_factory=now)
    chat_id: str | None = None
    note: str | None = None
    listing_id: int | None = None
    structured: dict[str, Any] | None = None

    @property
    def user_submitted(self) -> bool:
        return self.channel.is_user_channel

    @model_validator(mode="after")
    def _not_empty(self) -> Self:
        if not (
            self.files
            or (self.text and self.text.strip())
            or self.links
            or self.structured
            or (self.note and self.note.strip())
            or self.listing_id is not None
        ):
            raise ValueError("RawInput needs files, text, links, structured data, a note or listing_id")
        return self


class RawListing(KModel):
    """Source-agnostic, not-yet-normalised listing data (input of ``normalize_listing``).

    Producers: corporate sources, mail pass-through rows, the pasted-text parser, the EXTRACT
    converter and the extension. ``fields`` uses :class:`kelepir.core.enums.RawField` keys.
    ``source_listing_id=None`` lets the normaliser derive a stable hash ID.
    """

    source: ListingSource
    source_listing_id: str | None = None
    url: str | None = None
    visibility: Visibility
    channel: Channel
    observed_at: datetime = Field(default_factory=now)
    title: str | None = None
    description: str | None = None
    price_text: str | None = None
    fields: dict[str, str] = Field(default_factory=dict)
    damage: list[DamagePart] = Field(default_factory=list)
    facts: list[Fact] = Field(default_factory=list)
    seller_type: SellerType = SellerType.UNKNOWN
    attachments: list[Path] = Field(default_factory=list)
    row_level: bool = False
    extra: dict[str, Any] = Field(default_factory=dict)


class KeywordHit(KModel):
    """A phrase match from the keyword engine (spec 1.4, 5.5).

    Negated hits (``negated=True``) are kept for transparency but must never trigger a rule.
    ``severity=R`` only for unambiguous positive phrases ('pert kayıtlı').
    """

    keyword_id: str = Field(min_length=1)
    group: str = Field(min_length=1)
    severity: Severity | None = None
    matched_text: str
    field: Literal["title", "description", "note", "other"] = "description"
    start: int = Field(default=0, ge=0)
    end: int = Field(default=0, ge=0)
    negated: bool = False
    question: str | None = None

    @property
    def active(self) -> bool:
        return not self.negated


class ModelMatch(KModel):
    """Result of matching a listing against config/models.yaml (normalize.generation).

    ``family_key=None`` means not listed (tier from ``defaults.unlisted_tier``, usually P4).
    ``data_errors`` (impossible combinations, e.g. 2021 automatic Egea) never drop silently.
    """

    family_key: str | None = None
    variant_key: str | None = None
    tier: Tier = Tier.P4
    make: str | None = None
    model: str | None = None
    generation: str | None = None
    gearbox_options: list[GearboxClass] = Field(default_factory=list)
    extension_year: bool = False
    confidence: Confidence = Confidence.LOW
    x_reasons: list[Reason] = Field(default_factory=list)
    data_errors: list[Reason] = Field(default_factory=list)
    flags: list[Reason] = Field(default_factory=list)
    questions: list[Question] = Field(default_factory=list)
    candidates: list[str] = Field(default_factory=list)

    @property
    def is_listed(self) -> bool:
        return self.family_key is not None


class NormalizedListing(KModel):
    """Output of ``kelepir.normalize.listing.normalize_listing``."""

    listing: Listing
    facts: list[Fact] = Field(default_factory=list)
    keyword_hits: list[KeywordHit] = Field(default_factory=list)
    model_match: ModelMatch | None = None
    flags: list[Reason] = Field(default_factory=list)
    questions: list[Question] = Field(default_factory=list)
    row_level: bool = False
    warnings: list[str] = Field(default_factory=list)


class Observation(KModel):
    """A price/km observation (DB table ``observation``; appended only when changed)."""

    id: int | None = None
    listing_id: int
    observed_at: datetime
    price_raw: str | None = None
    price_status: PriceStatus | None = None
    price_cash: int | None = None
    km: int | None = None
    channel: str


# --------------------------------------------------------------------------- evaluation


class FilterResult(KModel):
    """Outcome of F1-F4 (rules.filters). ``passed`` is False iff ``failed_step`` is set."""

    passed: bool = True
    failed_step: FilterStep | None = None
    reasons: list[Reason] = Field(default_factory=list)
    tier: Tier | None = None
    flags: list[Reason] = Field(default_factory=list)
    questions: list[Question] = Field(default_factory=list)

    @model_validator(mode="after")
    def _consistent(self) -> Self:
        if self.passed and self.failed_step is not None:
            raise ValueError("passed FilterResult must not have failed_step")
        if not self.passed:
            if self.failed_step is None:
                raise ValueError("failed FilterResult needs failed_step")
            if self.failed_step not in (FilterStep.F1, FilterStep.F2, FilterStep.F3, FilterStep.F4):
                raise ValueError("failed_step must be one of F1..F4")
        return self

    @classmethod
    def ok(cls, **kwargs: Any) -> FilterResult:
        return cls(passed=True, **kwargs)

    @classmethod
    def fail(cls, step: FilterStep, reasons: list[Reason], **kwargs: Any) -> FilterResult:
        return cls(passed=False, failed_step=step, reasons=reasons, **kwargs)


class FairValue(KModel):
    """Fair price band in TL (spec 6.5). ``confidence`` is low if n < 8 or TSB-only.

    ``p50_clean`` is the same car's p50 without damage deductions (decision row 4 compares
    'r vs clean p50'); ``None`` means no deduction was made (clean p50 = p50).
    """

    p25: int = Field(ge=0)
    p50: int = Field(ge=0)
    p75: int = Field(ge=0)
    n: int = Field(default=0, ge=0)
    confidence: Confidence = Confidence.LOW
    method: str = "prior"
    k: int | None = Field(default=None, ge=0)
    ratio_p50: float | None = None
    notes: list[str] = Field(default_factory=list)
    p50_clean: int | None = Field(default=None, ge=0)

    @model_validator(mode="after")
    def _ordered(self) -> Self:
        if not (self.p25 <= self.p50 <= self.p75):
            raise ValueError("FairValue requires p25 <= p50 <= p75")
        return self


class Scenario(KModel):
    """Budget scenario (iyi / olası / kötü) with the expected final price."""

    name: Literal["iyi", "olasi", "kotu"]
    final_price: int = Field(ge=0)
    probability: float | None = Field(default=None, ge=0.0, le=1.0)
    note: str | None = None


class Negotiation(KModel):
    """Negotiation model output (spec 6.5); separate from r. Percent fields are percent."""

    prior_pct: float = Field(ge=0.0, le=100.0)
    prior_range_pct: tuple[float, float] | None = None
    floor_pct: float = Field(default=0.0, ge=0.0, le=100.0)
    expected_final: int | None = Field(default=None, ge=0)
    required_discount_pct: float | None = None
    p_final_le_budget: float | None = Field(default=None, ge=0.0, le=1.0)
    budget: int | None = Field(default=None, ge=0)
    scenarios: list[Scenario] = Field(default_factory=list)
    levers: list[str] = Field(default_factory=list)
    notes: list[str] = Field(default_factory=list)


class Scores(KModel):
    """Numeric results of F5. ``r`` and ``r_threshold`` are fractions (negative = cheaper)."""

    r: float | None = None
    r_threshold: float | None = None
    row_level: bool = False
    distance_km: float | None = None
    distance_pp: float | None = None
    scam_score: float | None = None
    scam_level: Literal["low", "medium", "high"] | None = None
    motivated_score: float | None = None
    resale: Literal["kolay", "orta", "zor"] | None = None
    resale_blockers: list[str] = Field(default_factory=list)
    tramer_ratio: float | None = None
    price_confidence: Confidence | None = None
    extra: dict[str, Any] = Field(default_factory=dict)


class Evaluation(KModel):
    """A quick (Stage 1) or deep (Stage 2) evaluation (DB table ``evaluation``).

    ``category=None`` means the listing failed F1-F4 and is not shown. ``facts`` are the new
    facts produced by this evaluation (e.g. AI facts); ``repo.save_evaluation`` stores them too.
    """

    id: int | None = None
    listing_id: int | None = None
    stage: Stage = Stage.QUICK
    category: Category | None = None
    tier: Tier | None = None
    delivery: Delivery = Delivery.SILENT
    rule_row: int | None = Field(default=None, ge=1, le=10)
    reasons: list[Reason] = Field(default_factory=list)
    filter_result: FilterResult = Field(default_factory=FilterResult)
    fair_value: FairValue | None = None
    negotiation: Negotiation | None = None
    scores: Scores = Field(default_factory=Scores)
    questions: list[Question] = Field(default_factory=list)
    facts: list[Fact] = Field(default_factory=list)
    report: dict[str, Any] | None = None
    ai_category: Category | None = None
    created_at: datetime = Field(default_factory=now)

    @model_validator(mode="after")
    def _filter_category(self) -> Self:
        if not self.filter_result.passed and self.category is not None:
            raise ValueError("an evaluation that failed F1-F4 has no category")
        return self

    @property
    def shown(self) -> bool:
        return self.category is not None


class EvaluationContext(KModel):
    """Everything F5 needs (input of ``kelepir.rules.decision.evaluate``)."""

    listing: Listing
    facts: FactSheet = Field(default_factory=FactSheet)
    keyword_hits: list[KeywordHit] = Field(default_factory=list)
    model_match: ModelMatch | None = None
    filter_result: FilterResult = Field(default_factory=FilterResult)
    fair_value: FairValue | None = None
    negotiation: Negotiation | None = None
    distance_km: float | None = None
    row_level: bool = False
    user_sent: bool = False
    tracked: bool = False
    stage: Stage = Stage.QUICK
    ai_category: Category | None = None
    ai_reasons: list[Reason] = Field(default_factory=list)
    # U24 (decisions.md): the AI's own decision for a car the hard rules did not decide
    # ({verdict, short_reason, strong, details}; built by kelepir.ai.facts.ai_decision_from_analyze)
    # and whether the AI cannot run now (usage limit, login, the listing's job failed).
    ai_decision: dict[str, Any] | None = None
    ai_outage: bool = False
    # Release 1.1: the profile switched the AI off (ai.provider: none): the rules decide ('yapay zekâ
    # kapalı'); an AI decision already in force stays.
    ai_disabled: bool = False
    history: list[Observation] = Field(default_factory=list)
    flags: list[Reason] = Field(default_factory=list)
    questions: list[Question] = Field(default_factory=list)
    as_of: datetime = Field(default_factory=now)


class Verdict(KModel):
    """Presentation-ready verdict for the panel and Telegram (built by notify.templates)."""

    listing_id: int | None = None
    stage: Stage = Stage.QUICK
    category: Category
    delivery: Delivery = Delivery.SILENT
    headline: str
    car_label: str
    price_cash: int | None = None
    price_text: str | None = None
    city: str | None = None
    distance_km: float | None = None
    action: str | None = None
    reasons: list[str] = Field(default_factory=list)
    questions: list[str] = Field(default_factory=list)
    sections: dict[str, str] = Field(default_factory=dict)
    seller_message: str | None = None
    cost_line: str | None = None
    resale_line: str | None = None
    deep_pending: bool = False
    url: str | None = None
    created_at: datetime = Field(default_factory=now)


class ProcessResult(KModel):
    """Result of ``Pipeline.process_input`` (messages are Turkish feedback for the user)."""

    listing_ids: list[int] = Field(default_factory=list)
    evaluations: list[Evaluation] = Field(default_factory=list)
    job_ids: list[int] = Field(default_factory=list)
    messages: list[str] = Field(default_factory=list)
    errors: list[str] = Field(default_factory=list)


# --------------------------------------------------------------------------- queue / outbox


class Job(KModel):
    """A persistent Claude job (DB table ``job``). Lower ``priority`` runs first."""

    id: int
    listing_id: int | None = None
    lane: JobLane
    kind: JobKind
    priority: int = 50
    state: JobState = JobState.PENDING
    idem_key: str
    attempts: int = 0
    park_until: datetime | None = None
    error: str | None = None
    payload: dict[str, Any] = Field(default_factory=dict)
    result: dict[str, Any] | None = None
    created_at: datetime
    updated_at: datetime
    started_at: datetime | None = None
    finished_at: datetime | None = None


class OutboxItem(KModel):
    """A pending/sent notification (DB table ``outbox``)."""

    id: int
    dedupe_key: str
    channel: str = "telegram"
    chat_id: str | None = None
    kind: str
    listing_id: int | None = None
    payload: dict[str, Any] = Field(default_factory=dict)
    state: OutboxState = OutboxState.PENDING
    attempts: int = 0
    error: str | None = None
    message_ids: list[int] = Field(default_factory=list)
    created_at: datetime
    sent_at: datetime | None = None
