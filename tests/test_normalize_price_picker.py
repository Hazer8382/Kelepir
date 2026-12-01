"""Label-aware asking-price picker and label/value guards of the pasted-text parser (listing 3394,
2026-11-30): an amount labelled as a damage record / tramer / SBM / insurance / instalment / fee is
never the asking price, an implausible amount never becomes cash, a weak free-text amount is only
shown, and buttons or labels are never taken as values."""

from __future__ import annotations

import pytest

from kelepir.config.loader import load_settings
from kelepir.core.enums import Channel, PriceStatus
from kelepir.core.models import PriceInfo
from kelepir.normalize.listing import normalize_listing, raw_from_text, url_slug_words
from kelepir.normalize.price_status import (
    MIN_ASKING_PRICE_TL,
    PRICE_SOURCE_LABEL,
    PRICE_SOURCE_PAGE,
    PRICE_SOURCE_ROW,
    PRICE_SOURCE_TEXT,
    classify_price,
    is_non_price_label,
    keeps_stored_price,
)

from helpers_normalize import real_engine, sample_catalog

SETTINGS = load_settings()
TITLE = "Toyota Corolla 1.8 Hybrid Dream 2019"
PROSE = "Aracımız bakımlıdır, görmeye bekleriz.\nTakas olur."


def _raw(text: str, **kwargs: object):  # type: ignore[no-untyped-def]
    return raw_from_text(text, channel=Channel.PANEL, **kwargs)  # type: ignore[arg-type]


def _norm(text: str):  # type: ignore[no-untyped-def]
    return normalize_listing(_raw(text), catalog=sample_catalog(), engine=real_engine(), settings=SETTINGS,
                             current_year=2026)


# =========================================================================== labels of other amounts


@pytest.mark.parametrize(
    "label",
    [
        "Hasar kaydı (SBM)", "Hasar kaydı", "Hasar tutarı", "HASAR KAYDI:", "Tramer", "Tramer tutarı", "TRAMER KAYDI",
        "SBM", "Kasko Değeri", "Kasko değeri (TL)", "Kasko fiyatı", "Trafik sigortası", "Aylık Taksit", "Aylık",
        "Aylık ödeme", "Taksit tutarı", "36 ay taksit", "Peşinat", "Peşinatı", "Kredi Tutarı", "Kullanılabilir kredi",
        "Ekspertiz ücreti", "Ekspertiz", "Noter masrafı", "Masraflar", "MTV", "Kapora", "Sıfır fiyatı", "Liste fiyatı",
    ],
)
def test_labels_of_other_amounts(label: str) -> None:
    assert is_non_price_label(label)


@pytest.mark.parametrize(
    "label",
    [
        "Fiyat", "Fiyatı", "Satış fiyatı", "Nakit fiyat", "Peşin fiyatı", "İlan fiyatı", "Tramer yok",
        "Tramer kaydı yoktur", "Hasar kaydı: yok", "HATASIZ TRAMERSİZ COROLLA", "TRAMERLİ AMA TEMİZ COROLLA", "Krediye uygun",
        "Taksitle satış", TITLE, "Konya / Selçuklu", "", None,
    ],
)
def test_labels_that_name_no_other_amount(label: str | None) -> None:
    assert not is_non_price_label(label)


# =========================================================================== picking the price


def test_damage_record_tramer_kasko_and_instalment_amounts_are_ignored() -> None:
    raw = _raw(f"{TITLE}\nKonya / Selçuklu\nHasar kaydı (SBM)\n44.340,47 TL\nTramer tutarı\n180.000 TL\n"
               "Kasko Değeri\n1.450.000 TL\nAylık Taksit\n25.000 TL\nPeşinat\n400.000 TL")
    assert raw.price_text is None and "price_source" not in raw.extra
    assert raw.description is not None and "44.340,47 TL" in raw.description  # kept as text


def test_a_fiyat_line_is_still_picked() -> None:
    raw = _raw(f"{TITLE}\nHasar kaydı\n44.000 TL\nFiyat 1.185.000 TL")
    assert raw.price_text == "1.185.000 TL" and raw.extra["price_source"] == PRICE_SOURCE_LABEL
    alone = _raw(f"{TITLE}\nFiyat\n1.185.000 TL")
    assert alone.price_text == "1.185.000 TL" and alone.extra["price_source"] == PRICE_SOURCE_LABEL


def test_an_amount_alone_at_the_listing_title_is_still_picked() -> None:
    raw = _raw(f"{TITLE}\n1.185.000 TL\nKonya / Selçuklu\nİlan No\t1287654399")
    assert raw.title == TITLE and raw.price_text == "1.185.000 TL" and raw.extra["price_source"] == PRICE_SOURCE_PAGE
    first = _raw(f"1.185.000 TL\n{TITLE}")
    assert first.price_text == "1.185.000 TL" and first.extra["price_source"] == PRICE_SOURCE_PAGE
    norm = _norm(f"{TITLE}\n1.185.000 TL\nKonya / Selçuklu")
    assert norm.listing.price.status is PriceStatus.NAKIT and norm.listing.price.cash == 1_185_000
    assert norm.listing.extra["price_source"] == PRICE_SOURCE_PAGE


def test_the_price_box_above_the_location_of_a_full_page_copy() -> None:
    """Ctrl+A copy: navigation first (taken as the title), then the listing title, the price box,
    the location and the info table."""
    raw = _raw("Ana Sayfa\nVasıta > Otomobil > Toyota\nTOYOTA COROLLA 1.8 HYBRID DREAM\nFavorilere ekle\n"
               "1.185.000 TL\nKonya / Selçuklu / Yazır Mh.\nİlan No 1287654399\nMarka Toyota")
    assert raw.price_text == "1.185.000 TL" and raw.extra["price_source"] == PRICE_SOURCE_PAGE


def test_an_amount_in_free_text_is_weak_and_never_cash() -> None:
    raw = _raw(f"{PROSE}\n1.185.000 TL\nGörmeden kapora istemiyoruz.")
    assert raw.price_text == "1.185.000 TL" and raw.extra["price_source"] == PRICE_SOURCE_TEXT
    price = _norm(f"{PROSE}\n1.185.000 TL\nGörmeden kapora istemiyoruz.").listing.price
    assert price.status is PriceStatus.BELIRSIZ and price.amount == 1_185_000 and price.cash is None


def test_the_price_box_of_a_page_capture_is_a_confident_read() -> None:
    """Round 5 (Gözcü detail capture of listing 1152): buttons and gallery lines sit between the title
    and the price box, and 'Kredi Teklifleri' follows it - pasted text keeps that amount weak, but the
    extension's capture of a listing page reads it as the page's price box."""
    text = (f"{TITLE}\nMarka: Toyota\nKM: 85.000\n\nVasıta\nFavorilerime Ekle\n1/18\nBüyük Fotoğraf\n"
            "1.300.000 TL\nKredi Teklifleri\nİlan No\t1310355152\nAçıklama\nBakımlı.\nBenzer İlanlar\n1.150.000 TL")
    pasted = _raw(text)
    assert pasted.price_text == "1.300.000 TL" and pasted.extra["price_source"] == PRICE_SOURCE_TEXT
    captured = _raw(text, page_capture=True)
    assert captured.price_text == "1.300.000 TL" and captured.extra["price_source"] == PRICE_SOURCE_PAGE
    norm = normalize_listing(captured, catalog=sample_catalog(), engine=real_engine(), settings=SETTINGS,
                             current_year=2026)
    assert norm.listing.price.status is PriceStatus.NAKIT and norm.listing.price.cash == 1_300_000
    # an amount a damage / credit label names is still no price, even in a page capture
    labelled = _raw(f"{TITLE}\nGaleri\nHasar kaydı\n180.000 TL\nAylık Taksit\n250.000 TL\nAçıklama\nx",
                    page_capture=True)
    assert labelled.price_text is None


@pytest.mark.parametrize(
    ("new", "new_source", "kept"),
    [
        (None, None, True),  # no price read at all (M6)
        (PriceInfo(raw="1.300.000 TL", status=PriceStatus.BELIRSIZ, amount=1_300_000), PRICE_SOURCE_TEXT, True),
        (PriceInfo(raw="1.250.000 TL", status=PriceStatus.BELIRSIZ, amount=1_250_000), PRICE_SOURCE_TEXT, True),
        (PriceInfo(raw="1.300.000", status=PriceStatus.BELIRSIZ), PRICE_SOURCE_PAGE, True),  # unclear status
        (PriceInfo(raw="1.250.000 TL", status=PriceStatus.NAKIT, amount=1_250_000, cash=1_250_000),
         PRICE_SOURCE_PAGE, False),  # a confident new amount: a real price change
        (PriceInfo(raw="1.300.000 TL", status=PriceStatus.KREDILI, amount=1_300_000), PRICE_SOURCE_LABEL, False),
    ],
)
def test_a_weaker_reading_never_replaces_a_confident_price(new: PriceInfo | None, new_source: str | None,
                                                          kept: bool) -> None:
    stored = PriceInfo(raw="1.300.000 TL", status=PriceStatus.NAKIT, amount=1_300_000, cash=1_300_000)
    assert keeps_stored_price(new, new_source, stored, PRICE_SOURCE_ROW) is kept
    # nothing to protect: a stored weak / unknown price is replaced as before
    weak = PriceInfo(raw="1.300.000 TL", status=PriceStatus.BELIRSIZ, amount=1_300_000)
    assert keeps_stored_price(new, new_source, weak, PRICE_SOURCE_TEXT) is False
    assert keeps_stored_price(new, new_source, None, None) is False


def test_a_labelled_price_beats_an_earlier_weak_amount() -> None:
    raw = _raw(f"{PROSE}\n850.000 TL\nAçıklamalar bitti\nFiyat: 1.185.000 TL")
    assert raw.price_text == "1.185.000 TL" and raw.extra["price_source"] == PRICE_SOURCE_LABEL


def test_an_implausible_amount_in_free_text_is_no_price() -> None:
    raw = _raw(f"{PROSE}\n45.000 TL")
    assert raw.price_text is None


@pytest.mark.parametrize("text", ["44.340,47 TL", "Fiyat: 44.340 TL", "120.000 TL"])
def test_an_implausible_amount_never_becomes_cash(text: str) -> None:
    info = classify_price(text, settings=SETTINGS.price)
    assert info.status is PriceStatus.PLACEHOLDER and info.cash is None and info.amount is not None
    assert info.amount < MIN_ASKING_PRICE_TL


def test_text_price_fallback_skips_other_prices() -> None:
    assert classify_price(None, context="Kasko fiyatı 25.000 TL", settings=SETTINGS.price).amount is None
    info = classify_price(None, context="Kasko fiyatı 25.000 TL\nSıfır fiyatı 2.100.000 TL\nSatış fiyatı: 1.185.000 TL",
                          settings=SETTINGS.price)
    assert info.status is PriceStatus.NAKIT and info.cash == 1_185_000


def test_no_price_note_says_it_was_not_found() -> None:
    norm = _norm(f"{TITLE}\nKonya / Selçuklu\nHasar kaydı\n44.000 TL")
    assert norm.listing.price.status is PriceStatus.BELIRSIZ and norm.listing.price.amount is None
    assert [f.message for f in norm.flags] == ["Fiyat ilanda bulunamadı; nakit fiyatı sorulmalı"]
    assert norm.listing.extra["price_source"] is None


# =========================================================================== label / value guards


def test_page_buttons_are_never_a_title_city_or_value() -> None:
    """Listing 3394: 'Yazdır / PDF kaydet' was the city. Buttons are dropped before parsing, so a
    button between a label and its value is skipped too."""
    raw = _raw(f"Yazdır / PDF kaydet\nPaylaş\nFavorilere ekle\nŞikayet et\n{TITLE}\nRenk\nPaylaş\nGri\n"
               "Kablosuz şarj, geri görüş kamerası")
    assert raw.title == TITLE
    assert "city" not in raw.fields and "district" not in raw.fields
    assert raw.fields["color"] == "Gri"
    assert raw.description == "Kablosuz şarj, geri görüş kamerası"


@pytest.mark.parametrize(
    ("lines", "absent"),
    [
        ("Marka / model\nToyota Corolla", ("make", "model")),
        ("Paket içeriği\nKaporta / boyaMotor ekspertiz", ("package",)),
        ("Şanzıman kontrol İyi\nŞanzıman yağ kaçakları İyi", ("gearbox",)),
        ("Yakıt durumu\n0 (raporda böyle)\nYakıt sistemi sızdırmazlık kontrolüİyi", ("fuel",)),
        ("Marka bağımsız servis bakımlı", ("make",)),
    ],
)
def test_labels_never_take_another_label_as_value(lines: str, absent: tuple[str, ...]) -> None:
    raw = _raw(f"{TITLE}\n{lines}")
    assert not any(key in raw.fields for key in absent), raw.fields


@pytest.mark.parametrize(
    ("lines", "expected"),
    [
        # round 5: a report's compound labels are split into their own fields (each part checked)
        ("Yakıt / şanzıman\nBenzin - Elektrik / Otomatik", {"fuel": "Benzin - Elektrik", "gearbox": "Otomatik"}),
        ("Yakıt / Şanzıman: Benzin / Otomatik", {"fuel": "Benzin", "gearbox": "Otomatik"}),
        ("Motor hacmi / gücü\n1798 cc / 72 kW", {"engine_volume": "1798 cc", "engine_power": "72 kW"}),
        ("Tescil / İlk tescil\n12.03.2024 / 2020", {"first_reg_year": "2020"}),
        ("Yakıt / şanzıman\nİyi / İyi", {}),  # a part that does not fit its label stays empty
    ],
)
def test_compound_report_labels_are_split(lines: str, expected: dict[str, str]) -> None:
    raw = _raw(f"{TITLE}\n{lines}")
    got = {k: raw.fields[k] for k in ("fuel", "gearbox", "engine_volume", "engine_power", "first_reg_year")
           if k in raw.fields}
    assert got == expected


def test_drive_type_label_and_typed_values_still_read() -> None:
    raw = _raw(f"{TITLE}\nÇekiş tipi\nÖnden çekiş\nYakıt Tipi\nHibrit\nVites\nOtomatik\nPlaka no 34 QXW 001")
    assert raw.fields["drive"] == "Önden çekiş" and raw.fields["fuel"] == "Hibrit"
    assert raw.fields["gearbox"] == "Otomatik" and raw.fields["plate"] == "34 QXW 001"


@pytest.mark.parametrize("line", ["Ezik / çizik notu var", "Motor / şanzıman takozları İyi", "Marka / model",
                                  "Park sensörü / park asistanı İyi"])
def test_a_location_line_starts_with_a_province(line: str) -> None:
    raw = _raw(f"{TITLE}\n{line}")
    assert "city" not in raw.fields
    assert _raw(f"{TITLE}\nKonya / Selçuklu / Yazır Mh.").fields["city"] == "Konya"


def test_url_slug_words_are_parsed_from_the_string_only() -> None:
    url = "https://www.sahibinden.com/ilan/vasita-otomobil-toyota-corolla-1-8-hybrid-dream-1300000001/detay"
    assert url_slug_words(url) == ["toyota", "corolla", "1.8", "hybrid", "dream"]
    assert url_slug_words("https://storage.googleapis.com/x/raporlar/2026_10/100001_00.html") == []
