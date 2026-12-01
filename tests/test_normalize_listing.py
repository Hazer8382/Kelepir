"""normalize.listing: pasted text parsing, stable IDs and the RawListing -> NormalizedListing flow."""

from __future__ import annotations

from datetime import date
from pathlib import Path

import pytest

from helpers_normalize import real_engine, sample_catalog
from kelepir.config.settings import Settings
from kelepir.core.enums import (
    Channel,
    FactSource,
    ListingSource,
    LpgState,
    Part,
    PartStatus,
    PriceStatus,
    SellerType,
    Severity,
    Visibility,
)
from kelepir.core.enums import GearboxClass as G
from kelepir.core.models import DamagePart, RawListing
from kelepir.normalize.listing import (
    engine_from_text,
    marketplace_id,
    normalize_listing,
    parse_listing_date,
    plate_norm,
    raw_from_text,
    stable_listing_id,
)

SAHIBINDEN_PASTE = """SAHİBİNDEN TEMİZ COROLLA 1.6 VISION MULTIDRIVE S
1.195.000 TL
Konya / Selçuklu / Yazır Mh.
İlan No\t1234567890
İlan Tarihi\t18 Kasım 2026
Marka\tToyota
Seri\tCorolla
Model\t1.6 Vision Multidrive S
Yıl\t2020
Yakıt Tipi\tBenzin
Vites\tOtomatik
KM\t148.000
Kasa Tipi\tSedan
Renk\tBeyaz
Ağır Hasar Kayıtlı\tHayır
Plaka / Uyruk\tTürkiye (TR) Plakalı
Kimden\tSahibinden
Açıklama
Aracım hatasız boyasız. Kaput ve tavan orijinal. Tramer 2023 yılında 12.000 TL.
LPG yoktur. Takas olur. İletişim: 0532 123 45 67, ali@example.com
"""


def normalize(raw: RawListing, **kwargs: object):
    return normalize_listing(raw, catalog=sample_catalog(), engine=real_engine(), settings=Settings(),
                             current_year=2026, **kwargs)


# --------------------------------------------------------------------------- raw_from_text


def test_raw_from_sahibinden_paste() -> None:
    raw = raw_from_text(SAHIBINDEN_PASTE, channel=Channel.PANEL)
    assert (raw.source, raw.source_listing_id) == (ListingSource.SAHIBINDEN, "1234567890")
    assert raw.title == "SAHİBİNDEN TEMİZ COROLLA 1.6 VISION MULTIDRIVE S"
    assert raw.price_text == "1.195.000 TL"
    assert raw.visibility is Visibility.USER_SUBMITTED and raw.seller_type is SellerType.PRIVATE
    assert raw.fields == {
        "city": "Konya", "district": "Selçuklu", "listing_date": "18 Kasım 2026", "make": "Toyota",
        "model": "Corolla", "version": "1.6 Vision Multidrive S", "year": "2020", "fuel": "Benzin",
        "gearbox": "Otomatik", "km": "148.000", "body": "Sedan", "color": "Beyaz", "heavy_damage": "Hayır",
        "plate": "Türkiye (TR) Plakalı", "seller": "Sahibinden",
    }
    assert raw.description is not None and raw.description.startswith("Aracım hatasız")


def test_raw_from_colon_and_two_line_formats() -> None:
    text = "Marka: Renault\nSeri: Clio\nKilometre\n85.000\nVites Tipi: Otomatik\nTakasa Uygun: Evet\nİlan No: 45935697"
    raw = raw_from_text(text, channel=Channel.TELEGRAM)
    assert raw.fields["make"] == "Renault" and raw.fields["km"] == "85.000" and raw.fields["swap"] == "Evet"
    assert (raw.source, raw.source_listing_id) == (ListingSource.ARABAM, "45935697")


def test_raw_from_single_space_table_keeps_title() -> None:
    text = "Yıl sonu kampanyası Corolla 1.6\n1.150.000 TL\nMarka Toyota\nYıl 2020\nKM 95.000\nYıl sonu fırsatı"
    raw = raw_from_text(text, channel=Channel.PANEL)
    assert raw.title == "Yıl sonu kampanyası Corolla 1.6"
    assert raw.fields == {"make": "Toyota", "year": "2020", "km": "95.000"}
    assert raw.description == "Yıl sonu fırsatı"


def test_raw_from_text_url_id_never_fetched() -> None:
    url = "https://www.arabam.com/ilan/sahibinden-satilik-toyota-corolla-1-6-vision/temiz/40030547"
    raw = raw_from_text("Corolla 1.6 Vision temiz\n1.100.000 TL", channel=Channel.CLI, url=url)
    assert (raw.source, raw.source_listing_id, raw.url) == (ListingSource.ARABAM, "40030547", url)
    assert raw.description is None or "1.100.000" not in (raw.description or "")


def test_marketplace_id() -> None:
    assert marketplace_id("https://www.sahibinden.com/ilan/vasita-otomobil-toyota-corolla-1234567890/detay") == (
        ListingSource.SAHIBINDEN, "1234567890")
    assert marketplace_id("bkz sahibinden.com/ilan/1122334455") == (ListingSource.SAHIBINDEN, "1122334455")
    assert marketplace_id("https://renewturkiye.com/ilan/x-123") is None


# --------------------------------------------------------------------------- helpers


def test_stable_listing_id() -> None:
    def raw(title: str, price: str) -> RawListing:
        return RawListing(source=ListingSource.USER, visibility=Visibility.USER_SUBMITTED, channel=Channel.PANEL,
                          title=title, price_text=price, fields={"make": "Toyota", "km": "148.000"})

    first = stable_listing_id(raw("Corolla 1.6 Vision", "1.195.000 TL"))
    assert first == stable_listing_id(raw("  COROLLA   1.6 VISION ", "1.195.000 TL"))
    assert first != stable_listing_id(raw("Corolla 1.6 Vision", "1.150.000 TL"))
    assert len(first) == 16


@pytest.mark.parametrize(
    ("text", "expected"),
    [("1.6 Multijet Urban Plus", "1.6 Multijet"), ("Corolla 1.6 Vision", "1.6"), ("1.4 D-4D Elegant", "1.4 D-4D"),
     ("Egea 1.6 E-Torq Urban", "1.6 E-Torq"), ("Corolla Hybrid", None), (None, None)],
)
def test_engine_from_text(text: str | None, expected: str | None) -> None:
    assert engine_from_text(text) == expected


def test_date_and_plate_helpers() -> None:
    assert parse_listing_date("18 Kasım 2026") == date(2026, 11, 18)
    assert parse_listing_date("18.11.2026") == date(2026, 11, 18)
    assert parse_listing_date("2026-11-18") == date(2026, 11, 18)
    assert parse_listing_date("31 Şubat 2026") is None
    assert plate_norm("42 abc 123") == "42ABC123"
    assert plate_norm("Türkiye (TR) Plakalı") is None


# --------------------------------------------------------------------------- normalize_listing


def test_normalize_end_to_end() -> None:
    norm = normalize(raw_from_text(SAHIBINDEN_PASTE, channel=Channel.PANEL))
    listing = norm.listing
    assert (listing.make, listing.model, listing.package_text, listing.engine_text) == (
        "Toyota", "Corolla", "1.6 Vision Multidrive S", "1.6")
    assert (listing.model_year, listing.km, listing.city, listing.district) == (2020, 148_000, "Konya", "Selçuklu")
    assert listing.gearbox_class is G.CVT and listing.seller_type is SellerType.PRIVATE
    assert listing.listing_date == date(2026, 11, 18)
    assert listing.price is not None and listing.price.status is PriceStatus.NAKIT and listing.price.cash == 1_195_000
    assert listing.family_key == "corolla_e210_sedan" and norm.model_match is not None
    # KVKK: contacts scrubbed from the stored description.
    assert listing.description is not None
    assert "0532" not in listing.description and "ali@example.com" not in listing.description
    facts = {(f.field, str(f.value)) for f in norm.facts}
    assert ("heavy_damage", "False") in facts
    assert ("lpg", "none") in facts
    assert ("damage.hood", str({"status": "original", "microns": None})) in facts
    assert ("damage.roof", str({"status": "original", "microns": None})) in facts
    tramer = next(f for f in norm.facts if f.field == "tramer")
    assert tramer.value["records"] == [{"amount_tl": 12_000, "year": 2023, "month": None, "note": None}]
    assert all(f.source is FactSource.LISTING for f in norm.facts)
    assert not any(h.active and h.severity is Severity.R for h in norm.keyword_hits)
    assert listing.extra["candidate_model_years"] == [2020, 2019]


def test_normalize_keeps_model_flags_in_model_match_only() -> None:
    norm = normalize(raw_from_text(SAHIBINDEN_PASTE, channel=Channel.PANEL))
    assert norm.model_match is not None
    model_codes = {f.code for f in norm.model_match.flags}
    assert not model_codes & {f.code for f in norm.flags}
    assert not {q.code for q in norm.model_match.questions} & {q.code for q in norm.questions}


def _raw(**kwargs: object) -> RawListing:
    base: dict[str, object] = dict(source=ListingSource.USER, visibility=Visibility.USER_SUBMITTED, channel=Channel.PANEL)
    base.update(kwargs)
    return RawListing(**base)  # type: ignore[arg-type]


def test_damage_parts_and_sources() -> None:
    raw = _raw(
        channel=Channel.IMAP, visibility=Visibility.ALERT_ONLY, row_level=True,
        title="Corolla 1.8 Hybrid", price_text="1.200.000 TL", fields={"make": "Toyota", "model": "Corolla"},
        damage=[DamagePart(part=Part.HOOD, status=PartStatus.PAINTED)],
    )
    norm = normalize(raw)
    assert norm.row_level and norm.listing.source_listing_id
    hood = next(f for f in norm.facts if f.field == "damage.hood")
    assert hood.source is FactSource.ALERT_MAIL and hood.value["status"] == "painted"
    corporate = normalize(_raw(source=ListingSource.RENEW, source_listing_id="r1", channel=Channel.CORPORATE,
                               visibility=Visibility.FULL_INVENTORY, fields={"heavy_damage": "Evet"}))
    assert corporate.facts[0].source is FactSource.CORPORATE_JSON and corporate.facts[0].value is True


def test_keyword_r_and_foreign_plate_facts() -> None:
    norm = normalize(_raw(title="Megane 1.5 dCi", description="Araç pert kayıtlıdır, LPG'li.",
                          fields={"plate": "Mavi (MA) Plakalı", "fuel": "Benzin"}))
    fields = {f.field: f.value for f in norm.facts}
    assert fields["heavy_damage"] is True and fields["ma_plate"] is True and fields["lpg"] == LpgState.PRESENT.value


def test_price_status_note_and_title_year() -> None:
    norm = normalize(_raw(title="2019 Egea 1.6 Multijet DCT", price_text="+KDV 1.000.000", fields={"make": "Fiat"}))
    assert norm.listing.model_year == 2019
    assert norm.listing.price is not None and norm.listing.price.cash == 1_200_000
    assert [f.code for f in norm.flags] == ["price_kdv_haric"]


def test_warnings_for_missing_basics() -> None:
    norm = normalize(_raw(description="Temiz araç"))
    assert set(norm.warnings) >= {"Model yılı okunamadı", "Fiyat okunamadı"}


def test_attachment_names_feed_the_stable_id() -> None:
    one = _raw(attachments=[Path("a.png")], title="X")
    two = _raw(attachments=[Path("b.png")], title="X")
    assert stable_listing_id(one) != stable_listing_id(two)


def test_sahibinden_footer_warning_is_not_the_sellers_text() -> None:
    """2026-11-30: sahibinden's footer 'kapora ödememeye özen gösteriniz' became a scam signal."""
    text = "\n".join([
        "Toyota Corolla 1.8 Hybrid Flame X-Pack",
        "Fiyat: 1.250.000 TL",
        "Açıklama",
        "Aracım temizdir, bakımları yetkili serviste yapıldı.",
        "Vasıta alırken/kiralarken bunlara dikkat edin!",
        "sahibinden.com, tüm kullanıcılar için tam bir güvenlik sağlamayı amaç edinmiştir. Siz de kendi "
        "güvenliğiniz ve diğer kullanıcılar için, satın almak ya da kiralamak istediğiniz vasıta ile ilgili "
        "kesin karar vermeden ön ödeme yapmamaya, avans ya da kapora ödememeye özen gösteriniz.",
        "Sponsorlu Bağlantı",
        "S - Param Güvende",
    ])
    raw = raw_from_text(text, channel=Channel.EXTENSION, page_capture=True)
    assert raw.description == "Aracım temizdir, bakımları yetkili serviste yapıldı."


def test_site_warning_sentence_dropped_but_seller_deposit_request_kept() -> None:
    from kelepir.normalize.listing import strip_site_chrome

    lines = ["Kapora göndermeyiniz, aracı görmeden ödeme yapmayınız.", "Önce kapora yatırın, sonra gösteririm."]
    assert strip_site_chrome(lines) == ["Önce kapora yatırın, sonra gösteririm."]
