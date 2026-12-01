"""Round 5 small fixes found by the extraction-fix agent: KVKK scrub of staff names and chassis numbers
for every text intake (at most the last 4 VIN characters stay), and only a marketplace / corporate
listing URL may become the listing URL ('İlana git'); any other link of a paste is a report link.
Synthetic texts only (no real names or numbers)."""

from __future__ import annotations

import pytest

from kelepir.core.enums import Channel
from kelepir.normalize.listing import is_listing_url, raw_from_text
from kelepir.normalize.text import PII_NAME, mask_vins, scrub_pii

REPORT_URL = "https://storage.googleapis.com/arabam-oto-ekspertiz/eft/raporlar/2026_10/100001_00000000.html"
LISTING_URL = "https://www.sahibinden.com/ilan/vasita-otomobil-toyota-corolla-1-8-hybrid-dream-1300000001/detay"


@pytest.mark.parametrize(
    ("text", "secret"),
    [
        ("İş yeri yetkilisi: Ahmet Yılmaz\nTavan: Orijinal", "Ahmet Yılmaz"),
        ("Eksper: Mehmet Demir\nKaput: Orijinal", "Mehmet Demir"),
        ("Ekspertiz Yapan\nAyşe Kaya\nKaput: Orijinal", "Ayşe Kaya"),
        ("Müşteri Adı Soyadı: Ali Veli", "Ali Veli"),
    ],
)
def test_staff_names_are_scrubbed_from_every_text(text: str, secret: str) -> None:
    out = scrub_pii(text)
    assert secret not in out and PII_NAME in out
    assert "Orijinal" in out or "Müşteri" in out  # the rest stays for the parsers


def test_seller_labels_keep_their_value() -> None:
    assert scrub_pii("Kimden: Galeriden\nSatıcı: Sahibinden") == "Kimden: Galeriden\nSatıcı: Sahibinden"


def test_chassis_numbers_keep_at_most_their_last_four_characters() -> None:
    out = scrub_pii("Şasi No: VF1RJA00X64512345\nKontrol: VF1RJA00X64512345 yazılı etiket")
    assert "VF1RJA00X645" not in out and out.count("*************2345") == 2
    assert mask_vins("plaka yok, 1.199.000 TL, 148.000 km") == "plaka yok, 1.199.000 TL, 148.000 km"
    assert mask_vins("ABCDEFGHJKLMNPRST") == "ABCDEFGHJKLMNPRST"  # letters only: no VIN


def test_a_paste_keeps_the_staff_name_and_vin_out_of_the_listing() -> None:
    text = ("Toyota Corolla 1.8 Hybrid Dream 2019\nFiyat: 1.150.000 TL\nAçıklama\nEkspertiz raporu ektedir.\n"
            "İş yeri yetkilisi: Ahmet Yılmaz\nŞasi No: NMTBA3BE10R123456\n")
    from kelepir.config.loader import load_settings
    from kelepir.normalize.listing import normalize_listing

    from helpers_normalize import real_engine, sample_catalog

    norm = normalize_listing(raw_from_text(text, channel=Channel.PANEL), catalog=sample_catalog(),
                             engine=real_engine(), settings=load_settings(), current_year=2026)
    description = norm.listing.description or ""
    assert "Ahmet Yılmaz" not in description and "NMTBA3BE10R12" not in description
    assert "*************3456" in description


def test_only_a_listing_url_becomes_the_listing_url() -> None:
    assert is_listing_url(LISTING_URL) and not is_listing_url(REPORT_URL)
    report_only = raw_from_text(f"Toyota Corolla 1.8 Hybrid Dream 2019\nRapor: {REPORT_URL}\nFiyat: 1.150.000 TL",
                                channel=Channel.PANEL)
    assert report_only.url is None and report_only.extra["report_links"] == [REPORT_URL]
    both = raw_from_text(f"Toyota Corolla 1.8 Hybrid Dream 2019\n{REPORT_URL}\n{LISTING_URL}", channel=Channel.PANEL)
    assert both.url == LISTING_URL and both.extra["report_links"] == [REPORT_URL]
