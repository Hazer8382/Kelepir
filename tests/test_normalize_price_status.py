"""normalize.price_status (spec 5.1): TL amounts and the price status / cash equivalent."""

from __future__ import annotations

import pytest

from kelepir.config.settings import PriceSection
from kelepir.core.enums import PriceStatus
from kelepir.normalize.price_status import classify_price, is_placeholder, parse_tl_amount

SETTINGS = PriceSection()


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("1.150.000 TL", 1_150_000),
        ("1,15 milyon", 1_150_000),
        ("950 bin", 950_000),
        ("1 milyon 150 bin", 1_150_000),
        ("₺1.235.000", 1_235_000),
        ("1.235.000,00 TL", 1_235_000),
        ("1 235 000 TL", 1_235_000),
        ("1.2M", 1_200_000),
        ("1.150 bin TL", 1_150_000),
        ("Fiyat: 1.120.000 TL (son fiyat)", 1_120_000),
        ("150 m", None),
        ("Fiyat sorunuz", None),
        (None, None),
    ],
)
def test_parse_tl_amount(text: str | None, expected: int | None) -> None:
    assert parse_tl_amount(text) == expected


def test_spec_kdv_example() -> None:
    info = classify_price("+KDV 1.050.000", settings=SETTINGS)
    assert info.status is PriceStatus.KDV_HARIC and info.amount == 1_050_000 and info.cash == 1_260_000


def test_takas_olur_is_not_a_flag() -> None:
    info = classify_price("1.050.000 TL", context="Takas olur, kredi imkanı vardır, takasa açığız.", settings=SETTINGS)
    assert info.status is PriceStatus.NAKIT and info.cash == 1_050_000


@pytest.mark.parametrize(
    ("price", "context", "status"),
    [
        ("1.150.000 TL", "Fiyat takasla geçerlidir.", PriceStatus.TAKASLI),
        ("1.300.000 TL", "Takaslı fiyattır.", PriceStatus.TAKASLI),
        ("950.000 TL takaslı", None, PriceStatus.TAKASLI),
        ("1.250.000 TL", "Kredili fiyattır.", PriceStatus.KREDILI),
        ("1.250.000 TL (kredili)", None, PriceStatus.KREDILI),
        ("150.000 TL", "150.000 TL peşinatla sizin olsun, kalanı senetle.", PriceStatus.PESINAT),
        ("150.000 TL peşinat", None, PriceStatus.PESINAT),
        ("1.050.000 TL", "Fiyatımız peşinat fiyatıdır.", PriceStatus.PESINAT),
    ],
)
def test_conditional_prices_have_no_cash(price: str, context: str | None, status: PriceStatus) -> None:
    info = classify_price(price, context=context, settings=SETTINGS)
    assert info.status is status
    assert info.cash is None and info.amount is not None
    assert info.status.is_bait


@pytest.mark.parametrize(
    "context",
    ["%30 peşinatla 24 ay kredi imkanı.", "Kredi kartına 12 taksit.", "Peşin fiyatına satılık.", "Takasa açığız."],
)
def test_generic_mentions_stay_cash(context: str) -> None:
    info = classify_price("1.050.000 TL", context=context, settings=SETTINGS)
    assert info.status is PriceStatus.NAKIT and info.cash == 1_050_000


@pytest.mark.parametrize("price", ["1.111.111 TL", "1.234.567 TL", "999.999 TL", "1 TL", "2.222.222 TL", "5.000 TL"])
def test_placeholders(price: str) -> None:
    info = classify_price(price, settings=SETTINGS)
    assert info.status is PriceStatus.PLACEHOLDER and info.cash is None


def test_is_placeholder_respects_settings() -> None:
    custom = PriceSection(placeholder_prices=[1_000_000])
    assert is_placeholder(1_000_000, custom)
    assert not is_placeholder(1_000_000, SETTINGS)


def test_explicit_cash_price_wins() -> None:
    info = classify_price("1.250.000 TL", context="Kredili fiyattır, nakit fiyatı 1.150.000 TL.", settings=SETTINGS)
    assert info.status is PriceStatus.NAKIT and info.cash == 1_150_000 and info.raw == "1.250.000 TL"


def test_kdv_variants() -> None:
    excluded = classify_price("1.050.000 TL", context="Fiyatlarımıza KDV dahil değildir.", settings=SETTINGS)
    assert excluded.status is PriceStatus.KDV_HARIC and excluded.cash == 1_260_000
    included = classify_price("1.050.000 TL", context="KDV dahildir, faturalı satış.", settings=SETTINGS)
    assert included.status is PriceStatus.NAKIT
    no_vat = classify_price("1.000.000 TL", context="Fiyat KDV'siz.", settings=SETTINGS)
    assert no_vat.status is PriceStatus.KDV_HARIC and no_vat.cash == 1_200_000


def test_unknown_and_context_prices() -> None:
    assert classify_price("Fiyat sorunuz", settings=SETTINGS).status is PriceStatus.BELIRSIZ
    assert classify_price(None, settings=SETTINGS).status is PriceStatus.BELIRSIZ
    from_text = classify_price(None, context="Fiyat: 1.120.000 TL, son fiyat.", settings=SETTINGS)
    assert from_text.status is PriceStatus.NAKIT and from_text.cash == 1_120_000
    differs = classify_price("1.050.000 TL", context="Nakit fiyatı farklıdır.", settings=SETTINGS)
    assert differs.status is PriceStatus.BELIRSIZ and differs.cash is None and differs.amount == 1_050_000
