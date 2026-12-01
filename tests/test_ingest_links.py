"""Link classification (spec 4.1, 1.1): marketplace links are parsed offline and never fetched."""

from __future__ import annotations

import socket
from datetime import datetime

import httpx
import pytest

from kelepir.core.enums import Category, FilterStep, ListingSource, SellerType, Visibility
from kelepir.core.models import Evaluation, FilterResult, Listing, PriceInfo, Reason
from kelepir.core.timeutil import tr_tz
from kelepir.ingest.links import (
    LinkInfo,
    checklist_message,
    extract_links,
    format_tl,
    parse_link,
    parse_links,
    slug_words,
)
from kelepir.net.http import ForbiddenDomainError, check_url

SAHIBINDEN_DETAIL = (
    "https://www.sahibinden.com/ilan/vasita-otomobil-toyota-corolla-1.8-hybrid-dream-sahibinden-temiz-1310352887/detay"
)
ARABAM_DETAIL = (
    "https://www.arabam.com/ilan/sahibinden-satilik-toyota-corolla-1-8-hybrid-flame-x-pack/"
    "sahibinden-toyota-corolla-1-8-hybrid-flame-x-pack-e-cvt-2022-model/45710672"
)
RENEW_DETAIL = "https://renewturkiye.com/ilan/renault-megane-sedan-1.3-tce-touch-edc-365453"
TOYOTA_DETAIL = (
    "https://www.toyota.com.tr/ikinci-el/arac-detay.toyota-corolla-2019-sedan-otomatik-hibrit-"
    "b2b319cf-d672-4c5e-bd9e-3942fc058543"
)
OTOKOC_DETAIL = "https://www.otokocikinciel.com/ilan/vasita-sedan-fiat-egea-fiat-egea-16-mjet-120-hp-urban-dct-75261"


# --------------------------------------------------------------------------- extract_links


def test_extract_links_order_dedupe_and_punctuation() -> None:
    text = (
        f"Şuna bak: {SAHIBINDEN_DETAIL}. Bir de bu ({RENEW_DETAIL}) var, "
        f"tekrar {SAHIBINDEN_DETAIL}! www.toyota.com.tr/ikinci-el ve sahibinden.com/ilan/1310352888"
    )
    assert extract_links(text) == [
        SAHIBINDEN_DETAIL,
        RENEW_DETAIL,
        "https://www.toyota.com.tr/ikinci-el",
        "https://sahibinden.com/ilan/1310352888",
    ]


def test_extract_links_empty_and_plain_text() -> None:
    assert extract_links("") == []
    assert extract_links("fiyat 1.250.000 TL, km 148.000") == []
    assert extract_links("<https://example.com/a>") == ["https://example.com/a"]


# --------------------------------------------------------------------------- marketplace


@pytest.mark.parametrize(
    ("url", "listing_id"),
    [
        (SAHIBINDEN_DETAIL, "1310352887"),
        ("https://www.sahibinden.com/ilan/1310352887", "1310352887"),
        ("https://www.sahibinden.com/ilan/1310352887/detay", "1310352887"),
        ("http://m.sahibinden.com/ilan/vasita-otomobil-renault-clio-1-0-tce-x-tronic-1299876543/detay", "1299876543"),
        ("https://www.sahibinden.com/en/listing/vehicles-cars-toyota-corolla-1310352887/detail", "1310352887"),
        ("www.sahibinden.com/ilan/vasita-otomobil-fiat-egea-1301112223/detay?utm=x", "1301112223"),
        ("https://www.sahibinden.com/toyota-corolla?a6=32466&sorting=date_desc", None),
    ],
)
def test_sahibinden_links(url: str, listing_id: str | None) -> None:
    info = parse_link(url)
    assert info.kind == "marketplace"
    assert info.source is ListingSource.SAHIBINDEN
    assert info.listing_id == listing_id
    assert info.fetchable is False


def test_sahibinden_slug_words() -> None:
    info = parse_link(SAHIBINDEN_DETAIL)
    assert info.slug_words == ["toyota", "corolla", "1.8", "hybrid", "dream", "sahibinden", "temiz"]


def test_arabam_detail_link_with_seller_hint_and_words() -> None:
    info = parse_link(ARABAM_DETAIL)
    assert info.kind == "marketplace"
    assert info.source is ListingSource.ARABAM
    assert info.listing_id == "45710672"
    assert info.seller_hint is SellerType.PRIVATE
    assert info.slug_words[:6] == ["toyota", "corolla", "1.8", "hybrid", "flame", "x"]
    assert "satilik" not in info.slug_words
    assert info.fetchable is False


@pytest.mark.parametrize(
    ("url", "listing_id", "seller"),
    [
        ("https://www.arabam.com/ilan/45978009", "45978009", None),
        ("https://www.arabam.com/ilan/galeriden-satilik-renault-megane-1-5-dci-icon/temiz/45794833", "45794833",
         SellerType.GALLERY),
        ("https://www.arabam.com/ikinci-el/otomobil/toyota-corolla-benzin-otomatik", None, None),
    ],
)
def test_arabam_links(url: str, listing_id: str | None, seller: SellerType | None) -> None:
    info = parse_link(url)
    assert (info.source, info.listing_id, info.seller_hint, info.fetchable) == (
        ListingSource.ARABAM, listing_id, seller, False)


def test_sahibinden_cdn_is_marketplace_without_id() -> None:
    info = parse_link("https://i0.shbdn.com/photos/12/34/56/x_1310352887.jpg")
    assert info.kind == "marketplace" and info.source is ListingSource.SAHIBINDEN
    assert info.listing_id is None and not info.fetchable


@pytest.mark.parametrize(
    "url",
    [SAHIBINDEN_DETAIL, ARABAM_DETAIL, "https://www.sahibinden.com/ilan/1310352887", "https://i0.shbdn.com/x.jpg",
     "https://SAHIBINDEN.COM./ilan/1310352887"],
)
def test_marketplace_links_are_denied_by_http_guard(url: str) -> None:
    info = parse_link(url)
    assert info.kind == "marketplace" and info.fetchable is False
    with pytest.raises(ForbiddenDomainError):
        check_url(info.url)


def test_marketplace_handling_never_touches_the_network(monkeypatch: pytest.MonkeyPatch) -> None:
    """Parsing a link and building the checklist reply must not open any connection."""

    def _boom(*_args: object, **_kwargs: object) -> None:
        raise AssertionError("network access attempted")

    monkeypatch.setattr(socket, "create_connection", _boom)
    monkeypatch.setattr(socket.socket, "connect", _boom)
    monkeypatch.setattr(httpx.Client, "send", _boom)
    monkeypatch.setattr(httpx.AsyncClient, "send", _boom)
    for url in (SAHIBINDEN_DETAIL, ARABAM_DETAIL):
        info = parse_link(url)
        text = checklist_message(info, None, None)
        assert info.listing_id in text


# --------------------------------------------------------------------------- corporate / other


def test_corporate_detail_links_are_fetchable() -> None:
    renew = parse_link(RENEW_DETAIL)
    assert (renew.kind, renew.source, renew.listing_id, renew.fetchable) == (
        "corporate", ListingSource.RENEW, "365453", True)
    assert renew.slug_words[:3] == ["renault", "megane", "sedan"]
    toyota = parse_link(TOYOTA_DETAIL)
    assert (toyota.source, toyota.listing_id, toyota.fetchable) == (
        ListingSource.TOYOTA, "b2b319cf-d672-4c5e-bd9e-3942fc058543", True)
    otokoc = parse_link(OTOKOC_DETAIL)
    assert (otokoc.source, otokoc.listing_id, otokoc.fetchable) == (ListingSource.OTOKOC, "75261", True)


@pytest.mark.parametrize(
    "url",
    [
        "https://renewturkiye.com/otomobil/renault",
        "https://renewturkiye.com/favorites",
        "https://www.toyota.com.tr/api/used-cars?x=1",
        "https://www.toyota.com.tr/search?q=corolla",
        "https://ekspertiz.toyota.com.tr/ekspertiz.aspx?AracId=62155",
        "https://www.otokocikinciel.com/api/adverts/75261",
        "https://www.otokocikinciel.com/ikinci-el/toyota",
    ],
)
def test_corporate_non_detail_or_disallowed_links_are_not_fetchable(url: str) -> None:
    info = parse_link(url)
    assert info.kind == "corporate"
    assert info.fetchable is False


def test_corporate_allowlist_can_be_narrowed() -> None:
    info = parse_link(RENEW_DETAIL, corporate_domains=["toyota.com.tr"])
    assert info.kind == "other" and not info.fetchable


def test_other_sites_are_unsupported() -> None:
    # The removed Gözcü sites are denied hosts instead (tests/test_gozcu_capture.py, decisions.md U22).
    info = parse_link("https://www.vavacars.com.tr/ikinci-el/fiat/egea-123456")
    assert info == LinkInfo(url="https://www.vavacars.com.tr/ikinci-el/fiat/egea-123456", kind="other")


def test_parse_links_dedupes_by_listing_id() -> None:
    infos = parse_links([SAHIBINDEN_DETAIL, "https://www.sahibinden.com/ilan/1310352887", RENEW_DETAIL])
    assert [(i.source, i.listing_id) for i in infos] == [
        (ListingSource.SAHIBINDEN, "1310352887"), (ListingSource.RENEW, "365453")]


def test_slug_words_helper() -> None:
    assert slug_words("toyota-corolla-1-8-hybrid", "caml%C4%B1-van") == ["toyota", "corolla", "1.8", "hybrid", "camlı",
                                                                        "van"]


# --------------------------------------------------------------------------- checklist message


def _listing() -> Listing:
    return Listing(
        source=ListingSource.SAHIBINDEN,
        source_listing_id="1310352887",
        visibility=Visibility.ALERT_ONLY,
        model="Corolla",
        engine_text="1.8 Hybrid",
        model_year=2020,
        price=PriceInfo(raw="1.195.000 TL", amount=1_195_000, cash=1_195_000),
        first_seen=datetime(2026, 11, 29, 9, 12, tzinfo=tr_tz()),
    )


def test_checklist_for_unknown_marketplace_listing() -> None:
    text = checklist_message(parse_link(SAHIBINDEN_DETAIL), None, None)
    assert text.startswith("🔗 sahibinden.com ilanı · No 1310352887")
    assert "Bu ilan henüz kayıtlarımda yok." in text
    assert "DOSYA OLARAK" in text and "Boya/değişen şeması" in text and "Ekspertiz raporu" in text
    assert "açmıyorum" in text
    assert "\n\n\n" not in text


def test_checklist_for_known_listing_with_quick_verdict() -> None:
    evaluation = Evaluation(category=Category.ARA, reasons=[Reason(code="hood_unknown", message="kaput belirtilmemiş")])
    text = checklist_message(parse_link(SAHIBINDEN_DETAIL), _listing(), evaluation)
    assert "📌 Bu ilanı tanıyorum: Corolla 1.8 Hybrid 2020 · 1.195.000 TL" in text
    assert "İlk görülme: 29.11 09:12 (e-posta/bildirim satırı)" in text
    assert "Ön karar: 📞 ARA — kaput belirtilmemiş" in text


def test_checklist_for_filtered_listing() -> None:
    evaluation = Evaluation(filter_result=FilterResult.fail(FilterStep.F2, [Reason(code="price_band", message="fiyat bandı dışında")]))
    text = checklist_message(parse_link(SAHIBINDEN_DETAIL), _listing(), evaluation)
    assert "Ön karar: filtrede elendi (F2) — fiyat bandı dışında" in text


def test_checklist_for_marketplace_link_without_id() -> None:
    text = checklist_message(parse_link("https://www.sahibinden.com/toyota-corolla"), None, None)
    assert "ilan numarası bulamadım" in text
    assert "kayıtlarımda" not in text


def test_checklist_for_corporate_and_other_links() -> None:
    assert "çekip analiz" in checklist_message(parse_link(RENEW_DETAIL), None, None)
    assert "ilan sayfası değil" in checklist_message(parse_link("https://renewturkiye.com/otomobil"), None, None)
    assert "desteklemiyorum" in checklist_message(parse_link("https://example.com/x"), None, None)


def test_format_tl() -> None:
    assert format_tl(1_195_000) == "1.195.000 TL"
    assert format_tl(None) == "fiyat ?"
