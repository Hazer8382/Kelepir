"""Mail routing (spec 4.2) on synthetic fixtures (tests/fixtures/inbox/, formats unknown yet)."""

from __future__ import annotations

from email import message_from_bytes, policy
from email.message import EmailMessage
from pathlib import Path

import pytest

from kelepir.core.enums import ListingSource
from kelepir.inbox.router import (
    MARKETPLACE_KINDS,
    MailKind,
    mail_site,
    original_sender,
    original_subject,
    route,
    strip_subject_prefixes,
)

FIXTURES = Path(__file__).resolve().parent / "fixtures" / "inbox"


def _load(name: str) -> EmailMessage:
    msg = message_from_bytes((FIXTURES / name).read_bytes(), policy=policy.default)
    assert isinstance(msg, EmailMessage)
    return msg


@pytest.mark.parametrize(
    ("name", "kind"),
    [
        ("sahibinden_alert.eml", MailKind.SAHIBINDEN_ALERT),
        ("arabam_alert.eml", MailKind.ARABAM_ALERT),
        ("sahibinden_price_drop.eml", MailKind.FAVOURITE_PRICE_DROP),
        ("arabam_removed.eml", MailKind.FAVOURITE_REMOVED),
        ("forwarded_gmail_tr.eml", MailKind.SAHIBINDEN_ALERT),
        ("forwarded_gmail_en_html.eml", MailKind.ARABAM_ALERT),
        ("forwarded_attachment.eml", MailKind.ARABAM_ALERT),
        ("push_sahibinden.eml", MailKind.PUSH),
        ("push_arabam_count.eml", MailKind.PUSH),
        ("sahibinden_marketing.eml", MailKind.UNKNOWN),  # marketplace sender, no listing -> not an alert
        ("unknown_newsletter.eml", MailKind.UNKNOWN),
    ],
)
def test_route_fixtures(name: str, kind: MailKind) -> None:
    assert route(_load(name)) is kind


@pytest.mark.parametrize(
    ("name", "sender", "subject"),
    [
        ("sahibinden_alert.eml", "noreply@sahibinden.com", "Favori Aramanız: 3 yeni ilan"),
        ("forwarded_gmail_tr.eml", "noreply@sahibinden.com", "Favori Aramanız: 2 yeni ilan"),
        ("forwarded_gmail_en_html.eml", "bildirim@arabam.com", "Aramanıza uygun yeni ilanlar var"),
        ("forwarded_attachment.eml", "bildirim@arabam.com", "Aramanıza uygun yeni ilanlar var"),
        ("push_sahibinden.eml", "kelepir.test@example.com", "[PUSH] sahibinden.com"),
    ],
)
def test_original_sender_and_subject_unwrap_forwards(name: str, sender: str, subject: str) -> None:
    msg = _load(name)
    assert original_sender(msg) == sender
    assert original_subject(msg) == subject


def test_mail_site() -> None:
    assert mail_site(_load("sahibinden_alert.eml")) is ListingSource.SAHIBINDEN
    assert mail_site(_load("forwarded_attachment.eml")) is ListingSource.ARABAM
    assert mail_site(_load("unknown_newsletter.eml")) is None


def _mail(subject: str, sender: str, body: str, *, html: bool = False) -> EmailMessage:
    msg = EmailMessage()
    msg["Subject"] = subject
    msg["From"] = sender
    msg["To"] = "me@example.com"
    msg.set_content(body, subtype="html" if html else "plain")
    return msg


def test_unknown_sender_with_one_marketplace_links_is_routed_by_links() -> None:
    msg = _mail("Bilgi", "Bir Arkadaş <arkadas@example.com>",
                "Şuna bak: https://www.sahibinden.com/ilan/vasita-otomobil-x-1310352887/detay")
    assert route(msg) is MailKind.SAHIBINDEN_ALERT
    mixed = _mail("Bilgi", "arkadas@example.com", "https://www.sahibinden.com/ilan/1310352887 "
                  "https://www.arabam.com/ilan/45710672")
    assert route(mixed) is MailKind.UNKNOWN  # two sites, no sender: cannot tell


def test_subject_and_body_phrases() -> None:
    url = "https://www.arabam.com/ilan/galeriden-satilik-x/y/45794833"
    assert route(_mail("Bildirim", "bildirim@arabam.com", f"İlanın fiyatı düştü!\n{url}")) is \
        MailKind.FAVOURITE_PRICE_DROP
    assert route(_mail("Bildirim", "bildirim@arabam.com", f"İlan satıldı.\n{url}")) is MailKind.FAVOURITE_REMOVED
    assert route(_mail("ARABAM.COM: YENİ İLANLAR", "Arabam <no-reply@mail.arabam.com>", "x")) is MailKind.ARABAM_ALERT
    assert route(_mail("Fwd: [PUSH] arabam.com", "me@example.com", "t\nx\n10:00")) is MailKind.PUSH


@pytest.mark.parametrize(
    ("raw", "clean"),
    [("Fwd: Fw: Yeni ilanlar", "Yeni ilanlar"), ("İlt: Favori Aramanız", "Favori Aramanız"),
     ("RE: TR: Konu", "Konu"), ("Yeni ilan: Fwd test", "Yeni ilan: Fwd test")],
)
def test_strip_subject_prefixes(raw: str, clean: str) -> None:
    assert strip_subject_prefixes(raw) == clean


def test_marketplace_kinds() -> None:
    assert MailKind.PUSH not in MARKETPLACE_KINDS and MailKind.UNKNOWN not in MARKETPLACE_KINDS
    assert MailKind.SAHIBINDEN_ALERT in MARKETPLACE_KINDS
