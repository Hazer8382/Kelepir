"""normalize.tramer_text: tramer amounts, claim years and 'tramer yok' from free text and fields."""

from __future__ import annotations

import pytest

from kelepir.core.models import TramerInfo
from kelepir.normalize.tramer_text import parse_tramer, parse_tramer_field


def amounts(info: TramerInfo | None) -> list[tuple[int, int | None]]:
    assert info is not None
    return [(r.amount_tl, r.year) for r in info.records]


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("Tramer: 18.500 TL", [(18_500, None)]),
        ("18.5 bin tramer kaydı var", [(18_500, None)]),
        ("18500₺ hasar kaydı", [(18_500, None)]),
        ("kaput orijinal, tramer 2023 12k, LPG yok", [(12_000, 2023)]),
        ("2019 yılında 25.000 TL tramer kaydı vardır", [(25_000, 2019)]),
        ("Tramer 2023 yılında 12.000 TL.", [(12_000, 2023)]),
        ("12.000 TL'lik tramer var", [(12_000, None)]),
        ("Tramer kaydı 2.413 TL'dir, 2019 model araç", [(2_413, None)]),
        ("Fiyat 1.150.000 TL, tramer 7.250 TL", [(7_250, None)]),
    ],
)
def test_amounts_and_years(text: str, expected: list[tuple[int, int | None]]) -> None:
    assert amounts(parse_tramer(text, current_year=2026)) == expected


def test_multiple_records_and_total() -> None:
    info = parse_tramer("Tramer 12.000 TL ve 8.500 TL", current_year=2026)
    assert info is not None and [r.amount_tl for r in info.records] == [12_000, 8_500] and info.total_tl == 20_500
    total = parse_tramer("tramer kaydı 2 adet toplam 35.000 TL", current_year=2026)
    assert total is not None and total.records == [] and total.total_tl == 35_000


@pytest.mark.parametrize("text", ["tramersiz", "Hasar kaydı yok.", "Tramer kaydı: Yok", "tramer 0", "Tramer yok, 148.000 km"])
def test_declared_none(text: str) -> None:
    info = parse_tramer(text, current_year=2026)
    assert info is not None and info.declared_none and info.records == [] and info.known_total == 0


@pytest.mark.parametrize("text", ["Ağır hasar kaydı yoktur.", "Temiz araç, 148.000 km.", "", None])
def test_nothing_found(text: str | None) -> None:
    assert parse_tramer(text, current_year=2026) is None


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("2.413 TL", TramerInfo(total_tl=2_413)),
        ("12 bin TL", TramerInfo(total_tl=12_000)),
        ("Tramer tutarı yok", TramerInfo(declared_none=True)),
        ("Yok", TramerInfo(declared_none=True)),
        ("Belirtilmemiş", None),
        ("Var", None),
        (None, None),
    ],
)
def test_field(value: str | None, expected: TramerInfo | None) -> None:
    assert parse_tramer_field(value, current_year=2026) == expected
