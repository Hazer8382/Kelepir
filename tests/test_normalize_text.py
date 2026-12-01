"""normalize.text: folding, fixes with offset maps, tokens, numbers, KVKK scrubbing."""

from __future__ import annotations

import pytest

from kelepir.config.schemas import TextFix
from kelepir.normalize.text import (
    apply_fixes,
    apply_fixes_mapped,
    compact,
    contains_word,
    fold,
    fold_mapped,
    match_tokens,
    parse_int,
    parse_number,
    parse_year,
    scrub_pii,
    tokenize,
)


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("AĞIR HASAR KAYITLI", "agir hasar kayitli"),
        ("İSTANBUL Işık ılık", "istanbul isik ilik"),
        ("Çamurluk ÖN Üst Şasi", "camurluk on ust sasi"),
        ("LPG’li – Benzin", "lpg'li - benzin"),
        ("Citroën Škoda", "citroen skoda"),
        ("", ""),
        (None, ""),
    ],
)
def test_fold(text: str | None, expected: str) -> None:
    assert fold(text) == expected


def test_fold_mapped_keeps_original_offsets() -> None:
    original = "Kaput İ̇yi BOYALI"  # combining dot above is dropped
    mapped = fold_mapped(original)
    assert mapped.text == "kaput iyi boyali"
    start = mapped.text.index("boyali")
    s, e = mapped.span(start, start + len("boyali"))
    assert original[s:e] == "BOYALI"


def test_apply_fixes_plain_and_mapped() -> None:
    fixes = [TextFix(pattern=r"\bmultidrives\b", replace="multidrive s"), TextFix(pattern=r"(?<=\d),(?=\d)", replace=".")]
    assert apply_fixes("COROLLA MULTIDRIVES 1,6", fixes) == "COROLLA multidrive s 1.6"
    original = "Corolla MULTIDRIVES 1,6 Dream"
    mapped = apply_fixes_mapped(fold_mapped(original), fixes)
    assert mapped.text == "corolla multidrive s 1.6 dream"
    toks = match_tokens(mapped)
    assert [t.norm for t in toks] == ["corolla", "multidrive", "s", "1.6", "dream"]
    # Tokens of a replaced span point at the whole original match; others stay exact.
    assert toks[1].token.text == "MULTIDRIVES"
    assert toks[4].token.text == "Dream"
    assert original[toks[3].token.start : toks[3].token.end] == "1,6"


def test_tokenize_shapes() -> None:
    toks = tokenize("LPG'li 1,5 e-CVT A/T 1.235.000 TL'dir Selçuklu'da")
    assert [t.folded for t in toks] == ["lpgli", "1.5", "e", "cvt", "a", "t", "1.235.000", "tldir", "selcukluda"]
    assert toks[0].text == "LPG'li" and (toks[0].start, toks[0].end) == (0, 6)


@pytest.mark.parametrize(
    ("text", "word", "expected"),
    [
        ("STATION WAGON", "AT", False),
        ("RENAULT LAUREATE", "AT", False),
        ("COROLLA 1.6 AT", "AT", True),
        ("ekspertiz raporu", "pert", False),
        ("Selçuklu bireysel", "sel", False),
        ("direksiyon direkt", "direk", False),
        ("6 ileri düz vites", "düz vites", True),
    ],
)
def test_contains_word(text: str, word: str, expected: bool) -> None:
    assert contains_word(text, word) is expected


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("1.250.000", 1_250_000),
        ("148 bin", 148_000),
        ("148.000 km", 148_000),
        ("148,000", 148_000),
        ("1,5 milyon", 1_500_000),
        ("1 milyon 150 bin", 1_150_000),
        ("950bin", 950_000),
        ("1.250 bin", 1_250_000),
        ("12,5 bin", 12_500),
        ("1.235.000,50 TL", 1_235_000),
        ("148k", 148_000),
        ("yok", None),
        (None, None),
    ],
)
def test_parse_int(text: str | None, expected: int | None) -> None:
    assert parse_int(text) == expected


@pytest.mark.parametrize(
    ("token", "multiplier", "expected"),
    [
        ("1.235.000", 1, 1_235_000.0),
        ("1,5", 1, 1.5),
        ("1.150", 1_000_000, 1.15),
        ("1,250,000.50", 1, 1_250_000.5),
        ("1.2.3", 1, None),
        ("abc", 1, None),
    ],
)
def test_parse_number(token: str, multiplier: int, expected: float | None) -> None:
    assert parse_number(token, multiplier=multiplier) == expected


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("2019 model", 2019),
        ("Model Yılı: 2018", 2018),
        ("1.200.000 TL", None),
        ("20000 km", None),
        ("2019,5", None),
        ("1975 klasik", None),
        (None, None),
    ],
)
def test_parse_year(text: str | None, expected: int | None) -> None:
    assert parse_year(text) == expected


def test_compact() -> None:
    assert compact("e-CVT") == "ecvt"
    assert compact("Multidrive S") == "multidrives"
    assert compact("M/M") == "mm"
    assert compact("1.6 TDI") == "1.6tdi"
    assert compact("1,6") == "1.6"
    assert compact("1.6") != compact("16")


def test_scrub_pii_removes_contacts_keeps_numbers() -> None:
    text = (
        "Tel: 0532 123 45 67, ofis (0332) 350 12 34, +90 505 111 22 33, yurt dışı +44 7911 123456, "
        "mail ali.veli@example.com, IBAN TR12 0006 1005 1978 6457 8413 26, Motor No: Z13DTJ1234567. "
        "Fiyat 1.150.000 TL + 150.000 TL takas farkı, 148.000 km, tramer 12.500 TL, 2019 model."
    )
    out = scrub_pii(text)
    for leaked in ("0532", "350 12 34", "505 111", "7911", "ali.veli", "TR12", "Z13DTJ"):
        assert leaked not in out
    assert out.count("[telefon]") == 3 and "[yabancı telefon]" in out
    assert "[e-posta]" in out and "[IBAN]" in out and "Motor No: [motor no]" in out
    for kept in ("1.150.000 TL", "+ 150.000 TL", "148.000 km", "12.500 TL", "2019 model"):
        assert kept in out


def test_scrub_pii_leaves_words_alone() -> None:
    text = "Motor no ile sorgulayabilirsiniz, +1 ay garanti, +20 bin km."
    assert scrub_pii(text) == text
    assert scrub_pii("") == ""
