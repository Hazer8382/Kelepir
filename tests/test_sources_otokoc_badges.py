"""Otokoç gallery badges: 'Rezerve Edildi' is stored as a flag (samples/market/2026-11-29/verify_log.md)."""

from __future__ import annotations

from pathlib import Path

from kelepir.config.settings import CorporateSourceSection
from kelepir.sources.otokoc import OtokocSource, is_reserved, parse_badges

FIXTURES = Path(__file__).resolve().parent / "fixtures" / "sources"
URL = "https://www.otokocikinciel.com/ilan/vasita-sedan-fiat-egea-fiat-egea-16-mjet-120-hp-urban-dct-75261"
SETTINGS = CorporateSourceSection(sitemap_url="https://example.invalid/sitemap.xml")
STYLE = 'style="color:#323746;background-image:linear-gradient(#ffffff, #ffffff);border:1px solid #E1E1E1"'
BUTTON = ('<div class="bmPgNq_ctaRow"><button type="button" class="bmPgNq_callMeButton">Beni Ara</button>'
          '<button type="button" class="bmPgNq_primaryButton">Online Rezerve Et</button></div>')
HEADER = '<button class="kXhrTq_button"><span class="kXhrTq_badge">0</span></button>'  # notification count


def _badges_div(*labels: str) -> str:
    spans = "".join(f'<span class="bmPgNq_badge" {STYLE}>{label}</span>' for label in labels)
    return f'<div class="bmPgNq_badges" data-testid="advert-gallery-badges">{spans}</div>'


def _page(*labels: str) -> str:
    html = (FIXTURES / "otokoc_detail.html").read_text(encoding="utf-8")
    return html.replace("<body>", "<body>" + HEADER + _badges_div(*labels) + BUTTON, 1) if "<body>" in html else \
        HEADER + _badges_div(*labels) + BUTTON + html


def test_reserved_badge_is_a_flag() -> None:
    listing = OtokocSource(SETTINGS).parse_detail(_page("Kampanya", "Rezerve Edildi"), URL)
    assert listing is not None
    assert listing.extra["badges"] == ["Kampanya", "Rezerve Edildi"]
    assert listing.extra["reserved"] is True


def test_reserve_button_and_other_badges_are_not_a_reservation() -> None:
    listing = OtokocSource(SETTINGS).parse_detail(_page("Kampanya", "Yeni Eklendi"), URL)
    assert listing is not None and listing.extra["reserved"] is False
    assert "0" not in listing.extra["badges"]  # the header's notification count is not a badge


def test_reserved_is_always_written() -> None:
    # The stored listing.extra is merged on every crawl: False must overwrite an earlier True.
    listing = OtokocSource(SETTINGS).parse_detail((FIXTURES / "otokoc_detail.html").read_text(encoding="utf-8"), URL)
    assert listing is not None and listing.extra["reserved"] is False


def test_badges_from_flight_data() -> None:
    flight = ('7a:["$","div",null,{"className":"bmPgNq_badges","data-testid":"advert-gallery-badges","children":'
              '[["$","span","Koçailem Kampanyası:Kampanya",{"className":"bmPgNq_badge","children":"Kampanya"}],'
              '["$","span","Rezerve:Rezerve Edildi",{"className":"bmPgNq_badge","children":"Rezerve Edildi"}]]}]\n'
              'ce:["$","span",null,{"className":"kXhrTq_badge","children":0}]')
    assert parse_badges("", flight) == ["Kampanya", "Rezerve Edildi"]


def test_is_reserved_wording() -> None:
    assert is_reserved(["Rezerve Edildi"]) and is_reserved(["REZERVE EDİLDİ"]) and is_reserved(["Opsiyonlu"])
    assert is_reserved(["Rezerve"]) and is_reserved(["Rezervede"])
    assert not is_reserved(["Online Rezerve Et"]) and not is_reserved(["Kampanya", "Yeni Eklendi"])
    assert not is_reserved([])
