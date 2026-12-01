"""Tramer ratio bands with K, CPI fallback and unknown-year straddle (rules.tramer, spec 6.3)."""

from __future__ import annotations

import math

import pytest
from helpers_rules import real_rules

from kelepir.core.enums import Severity
from kelepir.core.models import TramerInfo, TramerRecord
from kelepir.rules.tramer import (
    QUESTION_NO_K,
    QUESTION_STRADDLE,
    QUESTION_UNKNOWN,
    assess_tramer,
    band_for,
    cpi_multiplier,
)

TRAMER = real_rules().tramer
K = 1_200_000


def _assess(info: TramerInfo | None, *, model_year: int | None = 2020, current_k: int | None = K,
            k_history: dict[int, int] | None = None):  # type: ignore[no-untyped-def]
    return assess_tramer(info, model_year=model_year, current_k=current_k, k_history=k_history, rules=TRAMER,
                         current_year=2026)


def _record(amount: int, year: int | None = 2026, month: int | None = None) -> TramerInfo:
    return TramerInfo(records=[TramerRecord(amount_tl=amount, year=year, month=month)])


@pytest.mark.parametrize(
    ("amount", "bolt_on", "ratio", "severity"),
    [
        (30_000, None, 0.025, Severity.A),       # < 3 %
        (36_000, None, 0.03, Severity.F1),       # 3 % is the first value of the 3-10 % band
        (60_000, None, 0.05, Severity.F1),
        (119_999, None, 0.099999, Severity.F1),
        (120_000, None, 0.10, Severity.F2),      # 10-25 %
        (180_000, True, 0.15, Severity.F2),      # F2 even with bolt-on only (question)
        (180_000, None, 0.15, Severity.F2),
        (299_999, None, 0.249999, Severity.F2),
        (300_000, True, 0.25, Severity.X),       # > 25 %: X if bolt-on only ...
        (300_000, None, 0.25, Severity.R),       # ... else R (unknown parts = not bolt-on)
        (360_000, False, 0.30, Severity.R),
    ],
)
def test_bands_with_current_k(amount: int, bolt_on: bool | None, ratio: float, severity: Severity) -> None:
    info = TramerInfo(records=[TramerRecord(amount_tl=amount, year=2026)], bolt_on_only=bolt_on)
    result = _assess(info)
    assert result.known and result.ratio_high == pytest.approx(ratio, abs=1e-6)
    assert result.severity is severity and not result.straddles


def test_f1_band_suggests_parca_query() -> None:
    result = _assess(_record(60_000))
    assert result.question is not None and "PARCA" in result.question.text and result.band_label == "%3–10"


def test_k_from_tsb_archive_beats_cpi() -> None:
    info = _record(20_000, 2020)
    with_archive = _assess(info, k_history={2020: 400_000})
    assert with_archive.ratio_high == pytest.approx(0.05) and with_archive.severity is Severity.F1
    cpi_only = _assess(info)
    assert cpi_only.ratio_high == pytest.approx(20_000 * 8.9 / K) and cpi_only.severity is Severity.F2


def test_k_lookup_callable_gets_claim_month() -> None:
    calls: list[tuple[int, int | None]] = []

    def k_lookup(year: int, month: int | None) -> int | None:
        calls.append((year, month))
        return 500_000 if (year, month) == (2022, 3) else None

    exact = _assess(_record(25_000, 2022, 3), k_history=k_lookup)
    assert exact.ratio_high == pytest.approx(0.05) and calls == [(2022, 3)]
    fallback = _assess(_record(25_000, 2021), k_history=k_lookup)  # lookup has no K -> CPI fallback
    assert fallback.ratio_high == pytest.approx(25_000 * 6.5 / K)


def test_cpi_month_interpolation() -> None:
    assert cpi_multiplier(2021, None, TRAMER, current_year=2026) == pytest.approx(6.5)
    mid = cpi_multiplier(2021, 6, TRAMER, current_year=2026)
    assert mid == pytest.approx(math.sqrt(8.9 * 6.5))
    assert cpi_multiplier(2021, 12, TRAMER, current_year=2026) == pytest.approx(6.5)
    assert cpi_multiplier(2015, None, TRAMER, current_year=2026) == pytest.approx(11.2)  # oldest known factor
    assert cpi_multiplier(2028, None, TRAMER, current_year=2026) == pytest.approx(1.0)


def test_unknown_year_straddle_asks() -> None:
    result = _assess(_record(50_000, None), model_year=2019, current_k=1_250_000)
    assert result.ratio_low == pytest.approx(0.04)                    # newest: 2026 TL
    assert result.ratio_high == pytest.approx(50_000 * 10.0 / 1_250_000)  # oldest: model year 2019
    assert result.straddles and result.severity is Severity.F2 and result.question == QUESTION_STRADDLE


def test_unknown_year_same_band_no_straddle() -> None:
    result = _assess(_record(10_000, None), model_year=2024, current_k=1_000_000)
    assert not result.straddles and result.severity is Severity.A and result.question is None


def test_unknown_year_straddle_between_a_and_f1_stays_f1() -> None:
    result = _assess(_record(20_000, None), model_year=2023, current_k=1_000_000)
    assert result.straddles and result.severity is Severity.F1 and result.question == QUESTION_STRADDLE


def test_declared_none_is_not_accident_free() -> None:
    result = _assess(TramerInfo(declared_none=True))
    assert result.known and result.ratio_high == 0 and result.severity is Severity.A
    assert any("kazasız" in n for n in result.notes)


def test_unknown_tramer_is_never_zero() -> None:
    for info in (None, TramerInfo()):
        result = _assess(info)
        assert not result.known and result.ratio_high is None and result.question == QUESTION_UNKNOWN


def test_tiny_records_are_ignored() -> None:
    result = _assess(_record(300))
    assert result.known and result.ratio_high == 0 and result.severity is Severity.A


def test_multiple_records_are_summed() -> None:
    info = TramerInfo(records=[TramerRecord(amount_tl=12_000, year=2023), TramerRecord(amount_tl=8_000, year=2025)])
    result = _assess(info, current_k=1_000_000)
    assert result.ratio_high == pytest.approx(12_000 * 2.4 / 1e6 + 8_000 * 1.26 / 1e6)
    assert result.severity is Severity.F1 and result.total_tl == 20_000


def test_total_without_records_is_an_unknown_year_claim() -> None:
    result = _assess(TramerInfo(total_tl=30_000), model_year=2021, current_k=1_000_000)
    assert result.ratio_low == pytest.approx(0.03) and result.ratio_high == pytest.approx(30_000 * 6.5 / 1e6)
    assert result.straddles


def test_no_k_means_unknown_ratio() -> None:
    result = _assess(_record(40_000, 2022), current_k=None)
    assert not result.known and result.question == QUESTION_NO_K and result.total_tl == 40_000


def test_band_lookup_open_last_band() -> None:
    assert band_for(5.0, TRAMER).max_ratio is None
    assert band_for(0.0, TRAMER).severity is Severity.A


def test_summary_text() -> None:
    assert _assess(_record(216_000)).summary_tr() == "tramer %18"
    assert _assess(_record(55_200)).summary_tr() == "tramer %4,6"
    assert _assess(None).summary_tr() == "tramer bilinmiyor"
