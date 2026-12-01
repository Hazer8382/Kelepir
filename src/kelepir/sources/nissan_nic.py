"""Nissan Intelligent Choice ('İkinci el Nissan', ikinciel.nissan.com.tr). Owner: F (inputs).

docs/research/more_sources.json (``sources[nissan_nic]``, verified 2026-11-29; fixtures in
tests/fixtures/sources/new/): no robots.txt (404); the legal notice allows personal,
non-commercial downloads. The Konya dealer (Çelik, Karatay) lists its cars on one server-rendered
page ``/ikinci-el/konya`` ('10 Adet Araç Listelendi'). Cards carry the title ('Renault Taliant
Sedan' = make, model, body), version, year, km, fuel, gearbox and price; detail pages
``/ikinci-el-detay/{slug}-{id}`` add the 15-part damage map: spans 'FK<Part> KaportaHasar-<code>'
whose codes were decoded from the site's CSS sprites (main.css?ver=71): 0 none, 1 Boya,
2 Çizik, 3 Değişen, 4 Ezik, 6 Vuruk, 8 Lokal Boya; FKMarspiye* are the sills. No plate, VIN or
tramer: tramer stays unknown and the de-dup key falls back to make/model/year/km/price.

The list page keeps its filter state in a 'NissanSelect' cookie, so requests are sent cookie-less:
the shared client's cookie jar is cleared for this host before and after every request.
Photos: the detail gallery links (``data-rel="lightcase:detaygorsel"``, gpp.mncdn.com full size);
the card thumbnail is the fallback; the og:image is the Nissan logo and is never used. No listing
date and no free text on these pages.
KVKK: the dealer phone is never read.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from html import unescape
from typing import Any
from urllib.parse import urljoin, urlsplit

import httpx

from kelepir.config.settings import CorporateSourceSection
from kelepir.core.enums import FactField, FactSource, ListingSource, Part
from kelepir.core.hashing import short_hash
from kelepir.core.models import Fact, KModel, RawListing, canonical_json
from kelepir.sources.base import CorporateSource, SitemapEntry, SourceError, corporate_raw_listing
from kelepir.sources.fieldmap import (
    PartMark,
    dedupe_key,
    display_title,
    fuel_label,
    gearbox_label,
    html_text,
    merge_damage,
    parse_tl,
)
from kelepir.sources.photos import photo_list
from kelepir.sources.textutil import clean, fold

SOURCE_LABEL = "Nissan NIC"
BASE_URL = "https://ikinciel.nissan.com.tr"
COOKIE_DOMAIN = "nissan.com.tr"
_HOSTS = ("ikinciel.nissan.com.tr",)
_LIST_PATH = re.compile(r"^/ikinci-el/[a-z0-9-]+/?$")
_DETAIL_PATH = re.compile(r"^/ikinci-el-detay/(?P<slug>[^/?#]+)-(?P<id>\d+)/?$")

# 'FK<Part>' span classes -> Part (docs/research/more_sources.json, nissan_nic.data_exposed).
FK_PARTS: dict[str, Part] = {
    "FKOnTamponDiger": Part.FRONT_BUMPER, "FKOnKaputDiger": Part.HOOD, "FKTavanDiger": Part.ROOF,
    "FKArkaKaputDiger": Part.TRUNK_LID, "FKArkaTamponDiger": Part.REAR_BUMPER,
    "FKOnCamurlukSol": Part.FRONT_LEFT_FENDER, "FKOnCamurlukSag": Part.FRONT_RIGHT_FENDER,
    "FKArkaCamurlukSol": Part.REAR_LEFT_FENDER, "FKArkaCamurlukSag": Part.REAR_RIGHT_FENDER,
    "FKOnKapiSol": Part.FRONT_LEFT_DOOR, "FKOnKapiSag": Part.FRONT_RIGHT_DOOR,
    "FKArkaKapiSol": Part.REAR_LEFT_DOOR, "FKArkaKapiSag": Part.REAR_RIGHT_DOOR,
    "FKMarspiyeSol": Part.SILL_LEFT, "FKMarspiyeSag": Part.SILL_RIGHT,
}
# 'KaportaHasar-<code>' -> the legend label (ekspertizAraba.png); 0 = no mark on the part.
DAMAGE_CODES: dict[str, str] = {
    "0": "Orijinal", "1": "Boyalı", "2": "Çizik", "3": "Değişen", "4": "Ezik", "6": "Vuruk", "8": "Lokal Boyalı",
}
# Card title suffixes (last word) -> body; commercial ones are skipped before any detail request
# (config/models.yaml X-list 'Hafif ticari araçlar kapsam dışı').
BODY_WORDS = ("sedan", "suv", "crossover", "hatchback/5", "hatchback/3", "hatchback", "camlivan", "panelvan",
              "minivan", "mpv", "coupe", "cabrio", "station", "pick-up", "pickup", "van", "kamyonet", "minibus")
COMMERCIAL_BODIES = frozenset({"camlivan", "panelvan", "kamyonet", "minibus", "pick-up", "pickup", "van"})

_CARD_SPLIT_RE = re.compile(r'<div class="item favorite-item[^"]*" id="(\d+)">')
_CARD_TITLE_RE = re.compile(r'<span class="vehicleTitle">(.*?)</span>', re.S)
_CARD_VERSION_RE = re.compile(r'<span class="vehicleVersion">(.*?)</span>', re.S)
_CARD_INFO_RE = re.compile(r'<li><span class="icon (\w+)"></span>(.*?)</li>', re.S)
_CARD_PRICE_RE = re.compile(r'<span class="vehiclePrice">(.*?)</span>\s*<span', re.S)
_CARD_LINK_RE = re.compile(r'href="(/ikinci-el-detay/[^"]+)"')
_CARD_TOOLTIP_RE = re.compile(r'<div class="hToolTip">(.*?)</div>', re.S)
_COUNT_RE = re.compile(r'<span[^>]*>\s*(\d+)\s*</span>\s*Adet Araç Listelendi')
_FK_RE = re.compile(r'class="(FK[A-Za-z]+) KaportaHasar-(\d+)"')
_HEADING_RE = re.compile(r'class="title masterHeading">([^<]*)<')
_PRICE_RE = re.compile(r'<span class="vehiclePrice">([^<]*)</span>')
_FEATURE_RE = re.compile(r'<div class="featureItem">\s*<div class="info">(.*?)</div>\s*</div>', re.S)
_OG_TITLE_RE = re.compile(r'property="og:title" content="([^"]*)"')
_DEALER_RE = re.compile(r'<div class="company-area[^"]*"[^>]*>.*?<h3>([^<]*)</h3>\s*<p class="address">([^<]*)</p>', re.S)
_DATA_DEALER_RE = re.compile(r'data-dealer="([^"]*)"')
_GALLERY_RE = re.compile(r'<a\b(?=[^>]*\bdata-rel="lightcase:detaygorsel")[^>]*\bhref="([^"]+)"')
_CARD_IMAGE_RE = re.compile(r'\b(?:src|srcset)="([^"\s]+)')  # <picture> sources (300/600/900) + <img>


class NicCard(KModel):
    """One car of the city list page."""

    listing_id: str
    url: str
    title: str | None = None  # 'Hyundai i20 Active Hatchback/5'
    version: str | None = None
    year: str | None = None
    km: int | None = None
    fuel: str | None = None
    gearbox: str | None = None
    price: int | None = None
    warranty: str | None = None
    image: str | None = None  # card thumbnail (photo fallback)

    def fingerprint(self) -> str:
        data = self.model_dump(include={"title", "version", "year", "km", "fuel", "gearbox", "price"})
        return "fp:" + short_hash(canonical_json(data), length=12)


def split_title(title: str | None) -> tuple[str | None, str | None, str | None]:
    """'Fiat Egea Cross Crossover' -> ('Fiat', 'Egea Cross', 'Crossover')."""
    words = (clean(title) or "").split()
    if not words:
        return None, None, None
    make, rest = words[0], words[1:]
    body = None
    if rest and fold(rest[-1]) in BODY_WORDS:
        body = rest.pop()
    elif len(rest) >= 2 and fold(" ".join(rest[-2:])) in ("station wagon",):
        body = " ".join(rest[-2:])
        rest = rest[:-2]
    return make, (" ".join(rest) or None), body


def parse_cards(html: str) -> list[NicCard]:
    """Cards of a city list page (``/ikinci-el/konya``)."""
    cards: list[NicCard] = []
    parts = _CARD_SPLIT_RE.split(html)
    for index in range(1, len(parts) - 1, 2):
        listing_id, chunk = parts[index], parts[index + 1]
        link = _CARD_LINK_RE.search(chunk)
        if not link:
            continue
        info = {kind: html_text(value) for kind, value in _CARD_INFO_RE.findall(chunk)}
        title, version = _CARD_TITLE_RE.search(chunk), _CARD_VERSION_RE.search(chunk)
        price = _CARD_PRICE_RE.search(chunk)
        tooltip = _CARD_TOOLTIP_RE.search(chunk)
        warranty = None
        for item in re.findall(r"<li>(.*?)</li>", tooltip.group(1) if tooltip else "", re.S):
            text = html_text(item)
            if text and "garanti" in fold(text):
                warranty = text
        images = photo_list(_CARD_IMAGE_RE.findall(chunk), base=BASE_URL, limit=1)  # largest size wins
        cards.append(NicCard(
            listing_id=listing_id, url=urljoin(BASE_URL, link.group(1)),
            title=html_text(title.group(1)) if title else None,
            version=html_text(version.group(1)) if version else None,
            year=info.get("year"), km=parse_tl(info.get("km")), fuel=info.get("fuel"), gearbox=info.get("gear"),
            price=parse_tl(html_text(price.group(1))) if price else None, warranty=warranty,
            image=images[0] if images else None,
        ))
    return cards


def detail_photos(html: str, card: NicCard | None = None) -> list[str]:
    """Gallery photos of a detail page (main first, max 8); the card thumbnail as a fallback."""
    candidates: list[object] = [unescape(u) for u in _GALLERY_RE.findall(html or "")]
    if card is not None and card.image:
        candidates.append(card.image)
    return photo_list(candidates, base=BASE_URL)


def listed_count(html: str) -> int | None:
    """'10 Adet Araç Listelendi' -> 10."""
    match = _COUNT_RE.search(html)
    return int(match.group(1)) if match else None


def damage_marks(html: str) -> list[PartMark]:
    """'FK<Part> KaportaHasar-<code>' spans -> marks (unknown codes stay as text, never 'original')."""
    marks: list[PartMark] = []
    for css_part, code in _FK_RE.findall(html):
        part = FK_PARTS.get(css_part)
        label = DAMAGE_CODES.get(code, f"kod {code}")
        marks.append(PartMark(part=part, part_text=part.label_tr if part else css_part, status_text=label))
    return marks


def _og_title_parts(html: str) -> list[str]:
    """'2.El Renault Taliant 1.0 Turbo Joy | Otomatik & Benzin | Gri | Konya.2el' -> its parts."""
    match = _OG_TITLE_RE.search(html)
    text = html_text(match.group(1)) if match else None
    return [p.strip() for p in text.split("|")] if text else []


def to_raw_listing(html: str, url: str, card: NicCard | None = None) -> RawListing | None:
    """Detail page (+ the list card when known) -> RawListing; None when it shows no car."""
    match = _DETAIL_PATH.match(urlsplit(url).path)
    listing_id = match.group("id") if match else (card.listing_id if card else None)
    heading_match = _HEADING_RE.search(html)
    heading = html_text(heading_match.group(1)) if heading_match else None
    og = _og_title_parts(html)
    if not listing_id or not (heading or card):
        return None
    if card and card.title:
        make, model, body = split_title(card.title)
        version = card.version
    else:
        words = (heading or "").split()
        make, model, body = (words[0] if words else None), (words[1] if len(words) > 1 else None), None
        version = clean(" ".join(words[2:]))
    if not make:
        return None
    gear_fuel = og[1] if len(og) > 1 else ""
    og_gear, _, og_fuel = gear_fuel.partition("&")
    features = [html_text(f) or "" for f in _FEATURE_RE.findall(html)]
    color = next((f.split(":", 1)[1].strip() for f in features if f.lower().startswith("renk") and ":" in f), None)
    if not color and len(og) > 2:
        color = og[2]
    km = (card.km if card else None) or next((parse_tl(f) for f in features if f.upper().endswith(" KM")), None)
    year = (card.year if card else None) or next((f for f in features if re.fullmatch(r"(?:19|20)\d\d", f)), None)
    price_match = _PRICE_RE.search(html)
    price = (card.price if card else None) or (parse_tl(price_match.group(1)) if price_match else None)
    raw_fuel = (card.fuel if card else None) or clean(og_fuel)
    raw_gearbox = (card.gearbox if card else None) or clean(og_gear)
    dealer_match = _DEALER_RE.search(html)
    dealer = html_text(dealer_match.group(1)) if dealer_match else None
    if not dealer and (data_dealer := _DATA_DEALER_RE.search(html)):
        dealer = html_text(data_dealer.group(1))
    address = html_text(dealer_match.group(2)) if dealer_match else None
    district = city = None
    if address and "/" in address:
        district, _, city = address.split()[-1].rpartition("/")
    if not city and og and og[-1].lower().endswith(".2el"):
        city = og[-1][:-4]
    damage, notes = merge_damage(damage_marks(html), source_label=SOURCE_LABEL)
    facts = [Fact(field=FactField.NOTE.value, value=note, source=FactSource.CORPORATE_JSON,
                  evidence=f"{SOURCE_LABEL} ekspertiz şeması") for note in notes]
    fuel = fuel_label(raw_fuel)
    gearbox = gearbox_label(raw_gearbox, version)
    fields = {
        "make": make,
        "model": model,
        "version": version,
        "year": year,
        "km": str(km) if km is not None else None,
        "gearbox": gearbox,
        "fuel": fuel,
        "body": body,
        "color": color,
        "city": display_title(city),
        "district": display_title(district),
        "warranty": card.warranty if card else None,
        "seller": f"Nissan {dealer} ({SOURCE_LABEL} yetkili satıcı)" if dealer else f"{SOURCE_LABEL} (yetkili satıcı)",
    }
    extra = {
        "dealer": dealer,
        "ekspertiz_kodlari": {css: code for css, code in _FK_RE.findall(html)} or None,
        "fuel_label": raw_fuel if raw_fuel and raw_fuel != fuel else None,
        "dedupe_key": dedupe_key(make=make, model=model, year=year, km=km, price=price),
        "card_fingerprint": card.fingerprint() if card else None,
    }
    title = " ".join(v for v in (make, model, version) if v) or heading
    return corporate_raw_listing(source=ListingSource.NISSAN_NIC, listing_id=listing_id, url=url, title=title,
                                 price_tl=price or None, fields=fields, damage=damage, facts=facts, extra=extra,
                                 photos=detail_photos(html, card))


def drop_cookies(client: httpx.AsyncClient, domain: str = COOKIE_DOMAIN) -> None:
    """Forget every cookie of ``domain`` (and its subdomains) in the shared client's jar."""
    jar = client.cookies.jar
    for cookie in list(jar):
        host = cookie.domain.lstrip(".").lower()
        if host == domain or host.endswith("." + domain):
            jar.clear(cookie.domain, cookie.path, cookie.name)


class NissanNicSource(CorporateSource):
    """ikinciel.nissan.com.tr: one city list page per poll, detail pages for the damage map."""

    name = ListingSource.NISSAN_NIC
    allowed_domains = ("ikinciel.nissan.com.tr",)
    photo_hosts = ("gpp.mncdn.com",)  # photo CDN; robots.txt 'Allow: /' (2026-11-30)

    def __init__(self, settings: CorporateSourceSection, **kwargs: Any) -> None:
        super().__init__(settings, **kwargs)
        self._cards: dict[str, NicCard] = {}
        self._cookie_client: httpx.AsyncClient | None = None

    # ------------------------------------------------------------------ URLs

    def is_detail_url(self, url: str) -> bool:
        parts = urlsplit(url)
        return (parts.hostname or "").lower() in _HOSTS and not parts.query and bool(_DETAIL_PATH.match(parts.path))

    def is_allowed_url(self, url: str, *, documents: bool = False) -> bool:
        """Hard-coded allowlist: city list pages and detail pages, never a query string."""
        if documents or not super().is_allowed_url(url):
            return False
        parts = urlsplit(url)
        if (parts.hostname or "").lower() not in _HOSTS or parts.query or parts.fragment:
            return False
        return bool(_LIST_PATH.match(parts.path) or _DETAIL_PATH.match(parts.path))

    # ------------------------------------------------------------------ requests

    async def _request(self, client: httpx.AsyncClient, url: str, *, headers: Mapping[str, str] | None = None,
                       documents: bool = False) -> httpx.Response:
        drop_cookies(client)  # cookie-less: the 'NissanSelect' filter state must never carry over
        self._cookie_client = client
        try:
            return await super()._request(client, url, headers=headers, documents=documents)
        finally:
            self._cookie_client = None
            drop_cookies(client)

    async def _pace(self) -> None:
        await super()._pace()
        if self._cookie_client is not None:
            # Again right before the request is built (no await in between): the shared client may
            # have stored a 'NissanSelect' cookie for another task while this one was waiting.
            drop_cookies(self._cookie_client)

    async def discover(self, client: httpx.AsyncClient) -> list[SitemapEntry]:
        """Cards of the configured city page (``sources.nissan_nic.sitemap_url``)."""
        html = await self._get_text(client, self.settings.sitemap_url)
        cards = parse_cards(html)
        count = listed_count(html)
        if not cards and count is None:
            raise SourceError(f"{self.name.value}: liste sayfasında araç kartı bulunamadı (site değişmiş olabilir)")
        # Only page 1 can be read without the filter cookie; a longer list is a partial view.
        self.complete_discovery = count is None or count <= len(cards)
        self._cards = {card.url: card for card in cards}
        return [SitemapEntry(url=card.url, fingerprint=card.fingerprint()) for card in cards]

    def prefilter(self, entry: SitemapEntry) -> bool:
        """Skip light commercial bodies ('Renault Trafic Camlıvan') without a detail request."""
        card = self._cards.get(entry.url)
        if card is None:
            return True
        _make, _model, body = split_title(card.title)
        return not body or fold(body) not in COMMERCIAL_BODIES

    def parse_detail(self, html: str, url: str) -> RawListing | None:
        return to_raw_listing(html, url, card=self._cards.get(url))
