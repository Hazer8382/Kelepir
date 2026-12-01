"""Tramer ratio (spec 6.3). Owner: C (rules).

ratio = sum(tramer_i) / K(same TSB type, model year, claim month) using the TSB archive; CPI
fallback multipliers (rules.tramer.cpi_multipliers) convert old claims to Nov 2026 TL against the
current K. Unknown claim year -> compute for the oldest (model year) and newest; if the two
straddle a band -> ARA 'tramer yılı / PARCA sorgusu?'. Bands: < 3 % A; 3-10 % F1 + PARCA; 10-25 %
F2 (question unless bolt-on only is documented); > 25 % X if bolt-on only, else R.
'Tramer yok' != accident-free.

Interpretation details:
- ``k_history`` maps a claim year to K of *this* car (same TSB type and model year) in that
  year's TSB list, or is a lookup callable ``(year, month) -> K`` for claim-month precision; a
  claim's ratio is ``amount / K(year[, month])``. Without a K for that claim the CPI
  fallback is used: ``amount * cpi(year) / current_k`` (year-end multipliers; a known claim month
  interpolates geometrically between the previous and the current year-end factor, as suggested
  in docs/research/tramer_legal_scams.json "Interpreting TRAMER amounts").
- Per-claim ratios are summed. A claim without a year contributes a range: newest (current
  year, smallest ratio) .. oldest (model year, largest ratio).
- Band severity: ``severity`` when ``bolt_on_only`` is documented True, otherwise
  ``severity_if_not_bolt_on`` (falls back to ``severity``). Unknown parts count as "not bolt-on".
- A straddle whose worst band is at least F2 becomes F2 + question (ask instead of reject); a
  straddle between A and F1 keeps F1 and still prints the question.
- Records below ``min_amount_tl`` are ignored (parsing noise); no usable amount -> unknown,
  never zero.
- ``nominal=True`` (rules.yaml ``extensions.calibration.tramer_nominal``; main session decision
  2026-11-30, the user reads tramer amounts nominally): ratio = total / current K, no CPI uplift,
  no K history and no claim-year straddle.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping

from pydantic import Field

from kelepir.config.schemas import TramerBand, TramerRules
from kelepir.core.enums import Severity, max_severity
from kelepir.core.models import KModel, Question, TramerInfo, TramerRecord
from kelepir.rules.labels import ratio_pct_text, tl_text

# K of this car (same TSB type and model year) in a claim year: a mapping {year: K} or a lookup
# callable ``(year, month or None) -> K or None`` (e.g. backed by valuation.tsb.get_k per file rev).
KLookup = Callable[[int, int | None], int | None]
KHistory = Mapping[int, int] | KLookup


class TramerAssessment(KModel):
    ratio_low: float | None = None
    ratio_high: float | None = None
    severity: Severity = Severity.A
    band_label: str | None = None
    known: bool = False
    question: Question | None = None
    notes: list[str] = Field(default_factory=list)
    # module-internal additions
    total_tl: int | None = None
    straddles: bool = False

    @property
    def ratio(self) -> float | None:
        """Worst-case ratio (``ratio_high``)."""
        return self.ratio_high

    def summary_tr(self) -> str:
        """Short Turkish text such as ``"tramer %18"`` or ``"tramer %4,6–%12"``."""
        if not self.known or self.ratio_high is None:
            return "tramer bilinmiyor"
        if self.ratio_high == 0:
            return "tramer kaydı yok (beyan)"
        if self.ratio_low is not None and self.straddles:
            return f"tramer {ratio_pct_text(self.ratio_low)}–{ratio_pct_text(self.ratio_high)}"
        return f"tramer {ratio_pct_text(self.ratio_high)}"


QUESTION_UNKNOWN = Question(
    code="soru_tramer",
    text="Tramer (hasar kaydı) var mı, toplam tutarı ve yılı nedir?",
    priority=45,
)
QUESTION_STRADDLE = Question(
    code="soru_tramer_yili",
    text="Tramer hangi yıl ödendi? PARCA sorgusu ile ödenen parçaları kontrol edin.",
    priority=30,
)
QUESTION_NO_K = Question(
    code="soru_tramer_oran",
    text="Tramer oranı hesaplanamadı (kasko değeri yok): ödenen parçaları PARCA sorgusuyla kontrol edin.",
    priority=40,
)
NOTE_DECLARED_NONE = "'Tramer yok' kazasız anlamına gelmez (sigortasız onarımlar kayda geçmez)"


def cpi_multiplier(year: int, month: int | None, rules: TramerRules, *, current_year: int) -> float:
    """Multiplier converting a claim amount of ``year``/``month`` into Nov-2026 TL (spec 6.3)."""
    table = rules.cpi_multipliers
    if not table:
        return 1.0
    year = min(year, current_year)

    def year_end(y: int) -> float:
        if y in table:
            return table[y]
        if y > max(table):
            return 1.0
        return table[min(table)]

    end = year_end(year)
    if month is None or (year - 1) not in table:
        return end
    start = year_end(year - 1)
    weight = month / 12.0
    return start ** (1.0 - weight) * end**weight


def k_at(k_history: KHistory | None, year: int, month: int | None) -> int | None:
    """K of this car in the claim year (and month, if the lookup is a callable)."""
    if k_history is None:
        return None
    if isinstance(k_history, Mapping):
        value = k_history.get(year)
    else:
        value = k_history(year, month)
    return value if value and value > 0 else None


def _claim_ratio(
    amount: int,
    year: int,
    month: int | None,
    *,
    current_k: int | None,
    k_history: KHistory | None,
    rules: TramerRules,
    current_year: int,
) -> tuple[float, str] | None:
    """Ratio of one claim and a Turkish note on how it was normalised (``None`` = no K)."""
    k = k_at(k_history, year, month)
    if k is not None:
        return amount / k, f"{tl_text(amount)} ({year}) / TSB {year} kasko {tl_text(k)}"
    if current_k:
        multiplier = cpi_multiplier(year, month, rules, current_year=current_year)
        multiplier_text = f"{multiplier:.2f}".replace(".", ",")
        return (
            amount * multiplier / current_k,
            f"{tl_text(amount)} ({year}) × TÜFE {multiplier_text} / güncel kasko {tl_text(current_k)}",
        )
    return None


def band_for(ratio: float, rules: TramerRules) -> TramerBand:
    """Band containing ``ratio`` (upper bounds exclusive; the last band is open)."""
    for band in rules.bands:
        if band.max_ratio is None or ratio < band.max_ratio:
            return band
    return rules.bands[-1]


def band_severity(band: TramerBand, bolt_on_only: bool | None) -> Severity:
    if bolt_on_only is True:
        return band.severity
    return band.severity_if_not_bolt_on or band.severity


def _usable_records(tramer: TramerInfo, rules: TramerRules) -> list[TramerRecord]:
    records = [r for r in tramer.records if r.amount_tl >= rules.min_amount_tl]
    if not tramer.records and tramer.total_tl is not None and tramer.total_tl >= rules.min_amount_tl:
        records = [TramerRecord(amount_tl=tramer.total_tl)]
    return records


def _nominal_assessment(
    tramer: TramerInfo, total: int, *, current_k: int | None, rules: TramerRules
) -> TramerAssessment:
    """Band of ``total / current K`` (no CPI uplift, no K history, no claim-year straddle)."""
    if not current_k:
        return TramerAssessment(
            known=False,
            question=QUESTION_NO_K,
            notes=[f"tramer toplam {tl_text(total)}; kasko değeri yok, oran hesaplanamadı"],
            total_tl=total,
        )
    ratio = total / current_k
    band = band_for(ratio, rules)
    severity = band_severity(band, tramer.bolt_on_only)
    question = None
    if band.question and severity is not Severity.A:
        question = Question(
            code="soru_tramer_parca", text=band.question, priority=30 if severity.rank >= Severity.F2.rank else 50
        )
    notes = [f"{tl_text(total)} / güncel kasko {tl_text(current_k)} (nominal oran, TÜFE düzeltmesi yok)"]
    if tramer.declared_none:
        notes.append("ilan 'tramer yok' diyor ama kayıt bulundu")
    if tramer.bolt_on_only is True:
        notes.append("yalnız civatalı parçalar (belgeli)")
    return TramerAssessment(
        ratio_low=ratio,
        ratio_high=ratio,
        severity=severity,
        band_label=band.label,
        known=True,
        question=question,
        notes=notes,
        total_tl=total,
        straddles=False,
    )


def assess_tramer(
    tramer: TramerInfo | None,
    *,
    model_year: int | None,
    current_k: int | None,
    k_history: KHistory | None,
    rules: TramerRules,
    current_year: int = 2026,
    nominal: bool = False,
) -> TramerAssessment:
    """Ratio band of the known tramer amount(s); unknown amount -> ``known=False`` (never zero).

    ``k_history`` may be a ``{year: K}`` mapping or a ``(year, month) -> K`` lookup callable.
    ``nominal``: the plain total over the current kasko value (see the module docstring).
    """
    if tramer is None:
        return TramerAssessment(known=False, question=QUESTION_UNKNOWN, notes=["tramer bilgisi yok"])
    records = _usable_records(tramer, rules)
    if not records:
        stated_zero = tramer.declared_none or bool(tramer.records) or tramer.total_tl is not None
        if stated_zero:
            first = rules.bands[0]
            notes = [NOTE_DECLARED_NONE] if tramer.declared_none else ["tramer tutarı ihmal edilebilir"]
            return TramerAssessment(
                ratio_low=0.0,
                ratio_high=0.0,
                severity=band_severity(first, tramer.bolt_on_only),
                band_label=first.label,
                known=True,
                notes=notes,
                total_tl=tramer.known_total,
            )
        return TramerAssessment(known=False, question=QUESTION_UNKNOWN, notes=["tramer bilgisi yok"])

    total = sum(r.amount_tl for r in records)
    if nominal:
        return _nominal_assessment(tramer, total, current_k=current_k, rules=rules)
    low = high = 0.0
    notes: list[str] = []
    oldest_year = model_year if model_year is not None else min(rules.cpi_multipliers or {current_year: 1.0})
    for record in records:
        if record.year is not None:
            years = [record.year]
        else:
            years = sorted({current_year, min(oldest_year, current_year)})
            span = f"{years[0]}–{years[-1]}"
            notes.append(f"{tl_text(record.amount_tl)}: yılı bilinmiyor, {span} aralığı hesaplandı")
        ratios: list[float] = []
        for year in years:
            result = _claim_ratio(
                record.amount_tl,
                year,
                record.month,
                current_k=current_k,
                k_history=k_history,
                rules=rules,
                current_year=current_year,
            )
            if result is None:
                return TramerAssessment(
                    known=False,
                    question=QUESTION_NO_K,
                    notes=[f"tramer toplam {tl_text(total)}; kasko değeri yok, oran hesaplanamadı"],
                    total_tl=total,
                )
            ratios.append(result[0])
            if record.year is not None:
                notes.append(result[1])
        low += min(ratios)
        high += max(ratios)

    band_low, band_high = band_for(low, rules), band_for(high, rules)
    severity_low = band_severity(band_low, tramer.bolt_on_only)
    severity_high = band_severity(band_high, tramer.bolt_on_only)
    straddles = band_low is not band_high
    if not straddles:
        severity = severity_high
        question = None
        if band_high.question and severity is not Severity.A:
            question = Question(
                code="soru_tramer_parca",
                text=band_high.question,
                priority=30 if severity.rank >= Severity.F2.rank else 50,
            )
        label = band_high.label
    else:
        worst = max_severity(severity_low, severity_high)
        severity = Severity.F2 if worst.rank >= Severity.F2.rank else worst
        question = QUESTION_STRADDLE
        label = f"{band_low.label} / {band_high.label}"
    if tramer.declared_none:
        notes.append("ilan 'tramer yok' diyor ama kayıt bulundu")
    if tramer.bolt_on_only is True:
        notes.append("yalnız civatalı parçalar (belgeli)")
    return TramerAssessment(
        ratio_low=low,
        ratio_high=high,
        severity=severity,
        band_label=label,
        known=True,
        question=question,
        notes=notes,
        total_tl=total,
        straddles=straddles,
    )
