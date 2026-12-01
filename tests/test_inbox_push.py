"""MacroDroid push mails (spec 4.2, decision D6, docs/kurulum/04-macrodroid.md).

Routed by the subject tag only ('[PUSH]' / '[KELEPIR-PUSH]', any case, also behind Fwd:/İlt:/TR:),
never by sender; the time line is optional; unresolved placeholders count as missing; pushes that
are not saved-search/favourite alerts (chat messages carry names) are ignored without keeping text.
"""

from __future__ import annotations

from datetime import datetime
from email.message import EmailMessage

import pytest

from kelepir.core.enums import ListingSource
from kelepir.core.timeutil import tr_tz
from kelepir.inbox.passthrough import is_alert_push, parse_mail, parse_push, parse_push_mail
from kelepir.inbox.router import MailKind, is_push_subject, push_app_name, route

NOW = datetime(2026, 11, 30, 9, 5, tzinfo=tr_tz())
OWN_GMAIL = "kelepir.kullanici@example.com"


def _mail(subject: str, body: str, *, sender: str = OWN_GMAIL, html: bool = False) -> EmailMessage:
    msg = EmailMessage()
    msg["Subject"] = subject
    msg["From"] = sender
    msg["To"] = OWN_GMAIL
    msg.set_content(body, subtype="html" if html else "plain")
    return msg


@pytest.mark.parametrize(
    "subject",
    ["[PUSH] sahibinden.com", "[push] sahibinden.com", "[Push]sahibinden", "[KELEPIR-PUSH] sahibinden",
     "[kelepir-push] arabam.com", "[KELEPIR PUSH] arabam", "Fwd: [PUSH] sahibinden.com", "İlt: [PUSH] arabam.com",
     "TR: [KELEPIR-PUSH] sahibinden", "FW: RE: [PUSH] sahibinden.com", "  [ PUSH ] sahibinden"],
)
def test_push_subjects(subject: str) -> None:
    assert is_push_subject(subject)
    assert route(_mail(subject, "Favori aramanızda yeni ilan\nToyota Corolla 1.150.000 TL")) is MailKind.PUSH


@pytest.mark.parametrize("subject", ["Push bildirimi", "Yeni ilan [PUSH]", "[PUSHED] x", "[KELEPIR] push", ""])
def test_not_push_subjects(subject: str) -> None:
    assert not is_push_subject(subject)


def test_routing_never_uses_the_sender() -> None:
    # The user's own Gmail sends the push mails; that address must not make a mail a push...
    assert route(_mail("Bugünkü notlarım", "alışveriş listesi")) is MailKind.UNKNOWN
    # ...and a push keeps its kind whoever appears as sender.
    assert route(_mail("[PUSH] sahibinden.com", "x", sender="noreply@sahibinden.com")) is MailKind.PUSH


def test_push_app_name() -> None:
    assert push_app_name("Fwd: [KELEPIR-PUSH] sahibinden.com") == "sahibinden.com"
    assert push_app_name("[PUSH] {not_app_name}") == "{not_app_name}"


def test_two_line_body_from_the_setup_guide() -> None:
    # docs/kurulum/04-macrodroid.md: Message = '{not_title}\n{notification}' (no time line)
    body = "Favori Aramanızda Yeni İlan\nToyota Corolla 1.8 Hybrid 2020 - 1.150.000 TL"
    info = parse_push("[PUSH] sahibinden.com", body)
    assert info.is_alert and info.source is ListingSource.SAHIBINDEN and info.time_text is None
    assert info.title == "Favori Aramanızda Yeni İlan" and info.price_text == "1.150.000 TL"
    row = parse_push_mail("[PUSH] sahibinden.com", "Favori Aramanızda Yeni İlan\nToyota Corolla 1.8 Hybrid 2020 - "
                          "1.150.000 TL", observed_at=NOW)
    assert row is not None and row.title == "Toyota Corolla 1.8 Hybrid 2020" and row.fields == {"year": "2020"}


def test_optional_time_line_and_forwarded_subject() -> None:
    info = parse_push("Fwd: [PUSH] arabam.com", "arabam.com\nKayıtlı aramanızda 3 yeni ilan var\n09:05")
    assert (info.source, info.new_count, info.time_text) == (ListingSource.ARABAM, 3, "09:05")
    assert parse_push_mail("Fwd: [PUSH] arabam.com", "arabam.com\nKayıtlı aramanızda 3 yeni ilan var",
                           observed_at=NOW) is None  # a count alone makes no row


def test_unresolved_placeholders_count_as_missing() -> None:
    # MacroDroid 'Test actions' sends the magic text unreplaced.
    info = parse_push("[PUSH] {not_app_name}", "{not_title}\n{notification}\n{hour}:{minute}")
    assert (info.app, info.title, info.text, info.time_text, info.is_alert) == ("", None, None, None, False)
    assert parse_push_mail("[PUSH] {not_app_name}", "{not_title}\n{notification}", observed_at=NOW) is None
    assert parse_mail(_mail("[PUSH] {not_app_name}", "{not_title}\n{notification}"), observed_at=NOW).rows == []
    # Title unresolved, text present: the text still counts; the site can come from the text.
    partly = parse_push("[PUSH] {not_app_name}", "{not_title}\nsahibinden.com: favori aramanıza uygun yeni ilan, "
                                                 "Renault Clio 1.0 TCe 2022 999.000 TL")
    assert partly.title is None and partly.is_alert and partly.source is ListingSource.SAHIBINDEN
    square = parse_push("[PUSH] sahibinden.com", "[not_title]\nFavori aramanızda yeni ilan Toyota Corolla 1.100.000 TL")
    assert square.title is None and square.price_text == "1.100.000 TL"
    keep = parse_push("[PUSH] sahibinden.com", "[Fırsat] Favori aramanızda yeni ilan\nClio 990.000 TL")
    assert keep.title == "[Fırsat] Favori aramanızda yeni ilan"  # ordinary brackets are text


def test_labelled_body_of_the_older_macro() -> None:
    body = ("uygulama: sahibinden\nzaman: 2026-12-1 9:05\nbaslik: Yeni ilan\n"
            "metin: Toyota Corolla 1.8 Hybrid 2020 1.150.000 TL")
    row = parse_push_mail("[KELEPIR-PUSH] sahibinden", body, observed_at=NOW)
    assert row is not None and row.source is ListingSource.SAHIBINDEN
    assert row.price_text == "1.150.000 TL" and row.extra["push_time"] == "2026-12-1 9:05"


def test_chat_messages_are_ignored_without_keeping_text() -> None:
    chat = "Mehmet Yılmaz\nMerhaba, araç hâlâ satılık, son fiyat 1.050.000 TL olur\n10:12"
    info = parse_push("[PUSH] sahibinden.com", chat)
    assert not info.is_alert and info.title is None and info.text is None and info.refs == []
    assert parse_push_mail("[PUSH] sahibinden.com", chat, observed_at=NOW) is None
    result = parse_mail(_mail("[PUSH] sahibinden.com", chat), observed_at=NOW)
    assert result.kind is MailKind.PUSH and result.rows == [] and result.refs == []
    assert "Mehmet" not in result.model_dump_json()
    seller = "Ayşe K.\nAraç satıldı, kusura bakmayın 0532 111 22 33"
    assert not parse_push("[PUSH] arabam.com", seller).is_alert  # 'satıldı' alone is a chat reply


def test_alert_detection() -> None:
    assert is_alert_push("Favori aramanızda yeni ilan", "Corolla")
    assert is_alert_push("Takip ettiğin ilanın fiyatı düştü", "Clio 999.000 TL")
    assert is_alert_push("arabam.com", "Kayıtlı aramanızda 5 yeni ilan var")
    assert is_alert_push("Fiyatı düştü", "Clio 999.000 TL", has_listing_link=True)
    assert not is_alert_push("Fiyatı düştü", "Clio 999.000 TL")
    assert not is_alert_push("Yeni mesajınız var", "Ahmet: araba duruyor mu?")
    assert not is_alert_push("Kampanya", "Bugüne özel doping indirimi")


def test_push_text_is_phone_scrubbed() -> None:
    body = "Favori ilanınızın fiyatı düştü\nCorolla 1.100.000 TL bilgi 0532 111 22 33"
    row = parse_push_mail("[PUSH] sahibinden.com", body, observed_at=NOW)
    assert row is not None and "0532" not in row.model_dump_json()


def test_html_only_push_mail_is_read_as_text() -> None:
    msg = _mail("[PUSH] sahibinden.com", "<html><body><p>Favori aramanızda yeni ilan</p>"
                "<p>Toyota Corolla 2020 - 1.120.000 TL</p></body></html>", html=True)
    result = parse_mail(msg, observed_at=NOW)
    assert len(result.rows) == 1 and result.rows[0].price_text == "1.120.000 TL"
    assert "<p>" not in (result.rows[0].extra.get("push_text") or "")
