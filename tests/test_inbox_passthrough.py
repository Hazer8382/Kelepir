"""Pass-through parser (spec 4.2): listing IDs from URL strings + nearest title/price, never fetched."""

from __future__ import annotations

import socket
from datetime import datetime
from email import message_from_bytes, policy
from email.message import EmailMessage
from pathlib import Path
from urllib.parse import quote

import httpx
import pytest

from kelepir.core.enums import Channel, ListingSource, Visibility
from kelepir.core.timeutil import tr_tz
from kelepir.inbox.passthrough import (
    ListingRef,
    canonical_url,
    declared_new_count,
    extract_listing_refs,
    parse_mail,
    parse_marketplace_url,
    parse_push,
    parse_push_mail,
    refs_to_raw_listings,
)
from kelepir.inbox.router import MailKind
from kelepir.ingest.links import parse_link

FIXTURES = Path(__file__).resolve().parent / "fixtures" / "inbox"
NOW = datetime(2026, 11, 29, 15, 0, tzinfo=tr_tz())
S1 = "https://www.sahibinden.com/ilan/vasita-otomobil-toyota-corolla-1.8-hybrid-dream-1310352887/detay"


def _load(name: str) -> EmailMessage:
    msg = message_from_bytes((FIXTURES / name).read_bytes(), policy=policy.default)
    assert isinstance(msg, EmailMessage)
    return msg


def _rows(refs: list[ListingRef]) -> list[tuple[str, str | None, str | None, dict[str, str]]]:
    return [(r.listing_id, r.title, r.price_text, r.extra) for r in refs]


# --------------------------------------------------------------------------- URL parsing


@pytest.mark.parametrize(
    "url",
    [
        S1,
        "https://www.sahibinden.com/ilan/1310352887",
        "https://m.sahibinden.com/ilan/1310352887/detay",
        "https://www.sahibinden.com/en/listing/vehicles-cars-toyota-corolla-1310352887/detail",
        "https://www.sahibinden.com/toyota-corolla?sorting=date_desc",
        "https://www.arabam.com/ilan/sahibinden-satilik-toyota-corolla-1-8-hybrid/temiz/45710672",
        "https://www.arabam.com/ilan/45978009",
        "https://www.arabam.com/ikinci-el/otomobil/toyota-corolla",
    ],
)
def test_url_parsing_agrees_with_ingest_links(url: str) -> None:
    parsed = parse_marketplace_url(url)
    info = parse_link(url)
    assert parsed is not None
    assert (parsed[0], parsed[1]) == (info.source, info.listing_id)


def test_non_marketplace_urls() -> None:
    assert parse_marketplace_url("https://renewturkiye.com/ilan/x-365453") is None
    assert parse_marketplace_url("https://www.sahibinden.com.evil.example/ilan/1310352887") is None
    assert canonical_url(ListingSource.ARABAM, "45710672") == "https://www.arabam.com/ilan/45710672"


# --------------------------------------------------------------------------- fixtures


def test_sahibinden_alert_rows_html() -> None:
    result = parse_mail(_load("sahibinden_alert.eml"), observed_at=NOW)
    assert result.kind is MailKind.SAHIBINDEN_ALERT and result.declared == 3 and result.warning is None
    assert _rows(result.refs) == [
        ("1310352887", "Toyota Corolla 1.8 Hybrid Dream", "1.195.000 TL", {"km_text": "148.000 km", "year_text": "2020"}),
        ("1310352999", "Renault Clio 1.0 TCe X-Tronic Joy", "1.045.000 TL", {"km_text": "61.000 km", "year_text": "2022"}),
        ("1309876543", "Fiat Egea 1.6 Multijet Urban DCT", "985.000 TL", {"km_text": "98.500 km", "year_text": "2021"}),
    ]
    # the second card only had percent-encoded tracking links: the ID was decoded from the string
    assert result.refs[1].url.startswith("https://www.sahibinden.com/ilan/")


def test_arabam_alert_price_before_title_and_truncation_warning() -> None:
    result = parse_mail(_load("arabam_alert.eml"), observed_at=NOW)
    assert _rows(result.refs) == [
        ("45710672", "Sahibinden Toyota Corolla 1.8 Hybrid Flame X-Pack", "1.320.000 TL",
         {"km_text": "64.000 km", "year_text": "2022"}),
        ("45794833", "Galeriden Renault Megane 1.3 TCe Touch EDC", "1.150.000 TL",
         {"km_text": "88.000 km", "year_text": "2021"}),
    ]
    assert result.declared == 5
    assert result.warning == ("E-postada 5 yeni ilan yazıyor ama 2 ilan bağlantısı bulundu "
                              "(e-posta kısaltılmış olabilir).")


def test_rows_are_row_level_alert_listings() -> None:
    result = parse_mail(_load("sahibinden_alert.eml"), observed_at=NOW)
    row = result.rows[0]
    assert (row.source, row.source_listing_id, row.visibility, row.channel, row.row_level) == (
        ListingSource.SAHIBINDEN, "1310352887", Visibility.ALERT_ONLY, Channel.IMAP, True)
    assert row.fields == {"km": "148.000 km", "year": "2020"}
    assert row.price_text == "1.195.000 TL" and row.observed_at == NOW
    assert row.extra == {"mail_kind": "sahibinden_alert"}


@pytest.mark.parametrize(
    ("name", "expected"),
    [
        ("forwarded_gmail_tr.eml", [("1310352887", "Toyota Corolla 1.8 Hybrid Dream", "1.195.000 TL", {}),
                                    ("1309876543", "Fiat Egea 1.6 Multijet Urban DCT", "985.000 TL", {})]),
        ("forwarded_gmail_en_html.eml", [("45710672", "Toyota Corolla 1.8 Hybrid Flame X-Pack", "1.320.000 TL",
                                          {"km_text": "64.000 km", "year_text": "2022"})]),
        ("sahibinden_price_drop.eml", [("1310352999", "Renault Clio 1.0 TCe X-Tronic Joy", "999.000 TL", {})]),
        ("arabam_removed.eml", [("45794833", "Renault Megane 1.3 TCe Touch EDC", None, {})]),
    ],
)
def test_other_fixtures(name: str, expected: list[tuple[str, str | None, str | None, dict[str, str]]]) -> None:
    assert _rows(parse_mail(_load(name), observed_at=NOW).refs) == expected


def test_forwarded_attachment_uses_inner_mail() -> None:
    result = parse_mail(_load("forwarded_attachment.eml"), observed_at=NOW)
    assert [r.listing_id for r in result.refs] == ["45710672", "45794833"]


def test_unknown_mail_has_no_rows() -> None:
    result = parse_mail(_load("unknown_newsletter.eml"), observed_at=NOW)
    assert result.kind is MailKind.UNKNOWN and result.rows == []


# --------------------------------------------------------------------------- format-agnostic details


def test_plain_text_and_bare_listing_numbers() -> None:
    text = ("Yeni ilanlar:\n\nToyota Corolla 1.8 Hybrid 2020 - 1.150.000 TL - İlan No: 1310352000\n\n"
            "Fiat Egea Cross 2021 985.000 TL\nwww.sahibinden.com/ilan/1310352111\n")
    refs = extract_listing_refs(text, default_source=ListingSource.SAHIBINDEN)
    assert _rows(refs) == [
        ("1310352000", "Toyota Corolla 1.8 Hybrid 2020", "1.150.000 TL", {"year_text": "2020"}),
        ("1310352111", "Fiat Egea Cross 2021", "985.000 TL", {"year_text": "2021"}),
    ]
    assert refs[0].url == "https://www.sahibinden.com/ilan/1310352000"
    assert refs[1].url == "https://www.sahibinden.com/ilan/1310352111"


def test_tracking_redirect_and_dedupe() -> None:
    wrapped = "https://t.example/c?u=" + quote(quote(S1, safe=""), safe="")  # double-encoded
    html = (f'<table><tr><td><a href="{wrapped}"><img alt="Corolla"></a></td>'
            f'<td><a href="{S1}">Toyota Corolla 1.8 Hybrid Dream</a> 1.195.000 TL</td></tr></table>')
    refs = extract_listing_refs(html)
    assert len(refs) == 1
    assert refs[0].title == "Toyota Corolla 1.8 Hybrid Dream" and refs[0].price_text == "1.195.000 TL"


def test_prices_are_not_confused_with_km_or_years() -> None:
    html = (f'<div><a href="{S1}">Toyota Corolla</a><p>2020 · 148.000 km</p><p>₺1.195.000</p></div>')
    [ref] = extract_listing_refs(html)
    assert ref.price_text == "1.195.000 TL" and ref.extra == {"km_text": "148.000 km", "year_text": "2020"}


def test_nothing_found() -> None:
    assert extract_listing_refs("") == []
    assert extract_listing_refs("<p>Kampanya: https://www.sahibinden.com/doping</p>") == []


def test_links_are_never_followed(monkeypatch: pytest.MonkeyPatch) -> None:
    def _boom(*_a: object, **_k: object) -> None:
        raise AssertionError("network access attempted")

    monkeypatch.setattr(socket, "create_connection", _boom)
    monkeypatch.setattr(httpx.Client, "send", _boom)
    monkeypatch.setattr(httpx.AsyncClient, "send", _boom)
    for name in ("sahibinden_alert.eml", "arabam_alert.eml", "forwarded_attachment.eml"):
        assert parse_mail(_load(name), observed_at=NOW).refs


@pytest.mark.parametrize(
    ("text", "count"),
    [("Kayıtlı aramanızda 5 yeni ilan var", 5), ("3 adet yeni ilan", 3), ("Yeni ilanlar (12)", 12),
     ("YENİ İLAN: 2", 2), ("2 new listings", 2), ("Bu ilan yeni", None), ("1.195.000 TL", None)],
)
def test_declared_new_count(text: str, count: int | None) -> None:
    assert declared_new_count(text) == count


def test_refs_to_raw_listings_without_extras() -> None:
    [row] = refs_to_raw_listings([ListingRef(source=ListingSource.ARABAM, listing_id="45710672",
                                             url="https://www.arabam.com/ilan/45710672")], observed_at=NOW)
    assert row.fields == {} and row.title is None and row.row_level


# --------------------------------------------------------------------------- push mails


def test_push_mail_with_listing_details() -> None:
    msg = _load("push_sahibinden.eml")
    body = msg.get_body(preferencelist=("plain",)).get_content()
    info = parse_push(str(msg["subject"]), body)
    assert (info.app, info.source, info.time_text) == ("sahibinden.com", ListingSource.SAHIBINDEN, "29.11.2026 14:32")
    assert info.title == "Favori Aramanızda Yeni İlan" and info.price_text == "1.195.000 TL"
    row = parse_push_mail(str(msg["subject"]), body, observed_at=NOW)
    assert row is not None
    assert (row.source, row.source_listing_id, row.row_level, row.visibility) == (
        ListingSource.SAHIBINDEN, None, True, Visibility.ALERT_ONLY)
    assert row.title == "Toyota Corolla 1.8 Hybrid Dream 2020"
    assert row.price_text == "1.195.000 TL" and row.fields == {"year": "2020"}
    assert row.extra["push_app"] == "sahibinden.com"
    result = parse_mail(msg, observed_at=NOW)
    assert result.kind is MailKind.PUSH and len(result.rows) == 1


def test_push_mail_with_only_a_count() -> None:
    msg = _load("push_arabam_count.eml")
    body = msg.get_body(preferencelist=("plain",)).get_content()
    assert parse_push_mail(str(msg["subject"]), body, observed_at=NOW) is None
    info = parse_push(str(msg["subject"]), body)
    assert info.source is ListingSource.ARABAM and info.new_count == 3 and info.time_text == "14:05"
    result = parse_mail(msg, observed_at=NOW)
    assert result.rows == [] and result.declared == 3


def test_push_mail_with_link_and_unknown_app() -> None:
    body = "Fiyatı düştü\nRenault Clio 999.000 TL\nhttps://www.arabam.com/ilan/45794833\n10:01"
    row = parse_push_mail("[PUSH] com.dogan.arabam", body, observed_at=NOW)
    assert row is not None and row.source is ListingSource.ARABAM and row.source_listing_id == "45794833"
    assert row.price_text == "999.000 TL" and row.title == "Renault Clio"
    assert parse_push_mail("[PUSH] WhatsApp", "Ahmet\nAraba 1.000.000 TL\n10:00", observed_at=NOW) is None
