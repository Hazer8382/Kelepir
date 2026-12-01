"""Otoshops (otoshops.com, ALJ / Toyota group, B2EL platform). Owner: F (inputs).

docs/research/more_sources.json (``sources[otoshops]``, verified 2026-11-29; fixtures in
tests/fixtures/sources/new/): ``sitemap-araclar.xml`` lists ~300 detail URLs
``/{make}-{model}-{version}-{year}-ikinci-el-araba-{id}`` without lastmod (the server can take more
than 30 s to answer, hence the longer request timeout). robots.txt disallows ``*?*`` (only '?p='
paging is allowed): no query-string URL is ever requested.

Detail page: the hidden ``#carDetail1_seoAracBilgi`` div (data-price, version, km, fuel, gearbox,
year, data-situation STOKTA/REZERVE), the INFO TABLE (Plaka, Marka, Model, Model Tipi, ...), a
masked VIN, 'Rehin / Haciz Durumu' and 'TRAMER Kayıtları' (query date + 'KZn: dd.mm.yyyy <amount>
TL' / 'BEDELSİZ' lines or 'HASAR KAYDI YOKTUR.') and the 13-region paint map (``data-bolgeid`` +
``data-tooltip`` 'Orjinal' | 'Boyalı' | 'Yarım Boyalı' | 'Değişen'; painted regions also carry a part
image such as ``AracEkspertizBolge/3/Sag_on_camurluk_...png``). A price of 0 means hidden: the price
status stays unknown (F2 asks), never an F2 reject.
Checked live 2026-11-30: gallery photos (``b2el.gallery_photos``; og:image / JSON-LD carry a
doubled prefix 'https://www.otoshops.com/https://file.otoshops.net/...', repaired by
``photos.absolute_photo_url``); ``data-situation`` 'REZERVE' (the 'REZERV' ribbon) sets
``extra['reserved']`` (always written, so a dropped reservation clears it) -- the pipeline blocks
ALINIR and asks first whether the car is still for sale; 'SATILDI' sets ``extra['sold']``. The
'AÇIKLAMA' tab (``id="tab-2"``) is rendered only when the dealer wrote a text -> ``description``
(not seen live yet; parsed defensively). No listing date on the page.
KVKK: dealer phones and the masked engine number are never read; the VIN keeps only its last 3
characters and the plate only its normalised form.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from typing import Any
from urllib.parse import urlsplit

from kelepir.core.enums import FactField, FactSource, ListingSource
from kelepir.core.models import Fact, RawListing
from kelepir.sources.b2el import (
    BOLGE_PARTS,
    B2elSource,
    gallery_photos,
    ld_price,
    part_from_image,
    status_label_from_image,
)
from kelepir.sources.base import corporate_raw_listing, find_car_ld, parse_json_ld_blocks
from kelepir.sources.fieldmap import (
    PartMark,
    dedupe_key,
    display_title,
    fuel_label,
    gearbox_label,
    html_text,
    mask_vin,
    merge_damage,
    parse_kz_items,
    parse_tl,
    plate_key,
    tramer_from_items,
)
from kelepir.sources.textutil import clean, fold

SOURCE_LABEL = "Otoshops"
DETAIL_PATH = re.compile(r"^/(?P<slug>[a-z0-9_-]+)-(?P<year>(?:19|20)\d\d)-ikinci-el-araba-(?P<id>\d+)/?$")
SITEMAP_TIMEOUT_S = 90.0  # sitemap-araclar.xml took > 30 s on 2026-11-29

_SEO_RE = re.compile(r'<div id="carDetail1_seoAracBilgi"([^>]*)>')
_ATTR_RE = re.compile(r'([\w-]+)="([^"]*)"')
_ROW_RE = re.compile(r"<tr>\s*<td>([^<]*)</td>\s*<td[^>]*>(.*?)</td>\s*</tr>", re.S)
_META_RE = re.compile(r'<span class="meta">([^<]*)</span>\s*<span class="title">(.*?)</span>', re.S)
_REGION_RE = re.compile(r'data-bolgeid="(\d+)"[^>]*>')
_TOOLTIP_RE = re.compile(r'data-tooltip="([^"]*)"')
_KASA_RE = re.compile(r"KasaTipi/(\d+)\.png")
_PROFILE_RE = re.compile(r'<li class="profile"[^>]*>(.*?)</li>', re.S)
_ADDRESS_RE = re.compile(r'<li class="rating"[^>]*>(.*?)</li>', re.S)
_CELL_RE = re.compile(r"<(th|td)[^>]*>(.*?)</\1>", re.S)
_DATE_RE = re.compile(r"^\d{2}\.\d{2}\.\d{4}$")
_OG_DESC_RE = re.compile(r'property="og:description" content="([^"]*)"')
_OG_IMAGE_RE = re.compile(r'property="og:image" content="([^"]*)"')
_DESC_TAB_RE = re.compile(r'<div\b[^>]*\bid="tab-2"[^>]*>(.*?)(?=<div\b[^>]*\bid="tab-\d+")', re.S)
_TAB_HEADING_RE = re.compile(r"<h2[^>]*>.*?</h2>", re.S)
BASE_URL = "https://www.otoshops.com"
# Matched on folded text, whole words only ('Rehin yok', 'HASAR KAYDI YOKTUR.', 'bulunmamaktadır').
_NONE_RE = re.compile(r"\b(?:yok|yoktur|bulunmuyor|bulunmamakta|bulunmamaktadir|mevcut degil(?:dir)?)\b")
_LIEN_RE = re.compile(r"\b(?:rehin\w*|haciz\w*|hacz\w*)\b")
# A stated lien wins over a negated other word ('rehin bulunmaktadır, haciz yoktur').
_LIEN_POSITIVE_RE = re.compile(r"\b(?:bulunmaktadir|bulunuyor|var|vardir|mevcuttur|mevcut(?!\s*degil))\b")


def seo_attributes(html: str) -> dict[str, str]:
    """``data-*`` attributes of the car's own hidden div (not the 'Benzer Araçlar' cards)."""
    match = _SEO_RE.search(html)
    if not match:
        return {}
    return {key: html_text(value) or "" for key, value in _ATTR_RE.findall(match.group(1))}


def _pairs(regex: re.Pattern[str], html: str) -> dict[str, str]:
    out: dict[str, str] = {}
    for label, value in regex.findall(html):
        key, text = clean(label), html_text(value)
        if key and text and key not in out:
            out[key] = text
    return out


def parse_marks(html: str) -> list[PartMark]:
    """Paint-map regions: part image name (direct evidence) or the region table, plus the status."""
    marks: list[PartMark] = []
    matches = list(_REGION_RE.finditer(html))
    for index, match in enumerate(matches):
        end = matches[index + 1].start() if index + 1 < len(matches) else match.end() + 1500
        window = html[match.end(): min(end, match.end() + 1500)]
        region = int(match.group(1))
        part = part_from_image(window) or BOLGE_PARTS.get(region)
        tooltip = _TOOLTIP_RE.search(window)
        status = (html_text(tooltip.group(1)) if tooltip else None) or status_label_from_image(window) or ""
        part_text = f"Bölge {region} ({part.label_tr})" if part is not None else f"Bölge {region}"
        marks.append(PartMark(part=part, part_text=part_text, status_text=status))
    return marks


def _cell_text(fragment: str) -> str:
    """Cell text with line breaks kept (tramer lines), tags dropped."""
    text = re.sub(r"<br\s*/?>", "\n", fragment)
    text = html_text(text.replace("\n", " \x00 ")) or ""
    return "\n".join(part.strip() for part in text.split("\x00") if part.strip())


def record_sections(html: str) -> dict[str, tuple[str | None, str]]:
    """{'rehin': (date, text), 'tramer': (date, text)} from the 'Rehin / Haciz' + 'TRAMER' table."""
    anchor = html.find("Rehin / Haciz")
    if anchor < 0:
        anchor = html.find("TRAMER Kay")
    if anchor < 0:
        return {}
    start = html.rfind("<table", 0, anchor)
    end = html.find("</table>", anchor)
    sections: dict[str, list[str]] = {}
    current: str | None = None
    for tag, content in _CELL_RE.findall(html[start if start >= 0 else anchor: end if end >= 0 else None]):
        text = _cell_text(content)
        if tag == "th":
            folded = fold(text)
            current = "rehin" if "rehin" in folded or "haciz" in folded else "tramer" if "tramer" in folded else None
            if current:
                sections.setdefault(current, [])
        elif current and text:
            sections[current].append(text)
    out: dict[str, tuple[str | None, str]] = {}
    for key, cells in sections.items():
        date = next((c for c in cells if _DATE_RE.match(c)), None)
        body = "\n".join(c for c in cells if c != date)
        out[key] = (date, body)
    return out


def tramer_facts(date: str | None, text: str) -> tuple[list[Fact], list[str]]:
    """TRAMER fact (corporate_json) + notes from the 'TRAMER Kayıtları' cells."""
    evidence = f"{SOURCE_LABEL} TRAMER Kayıtları" + (f" (sorgu {date})" if date else "") + f": {text[:300]}"
    folded = fold(text)
    items = parse_kz_items(text)
    declared_none = not items and bool(_NONE_RE.search(folded))
    info, notes = tramer_from_items(items, declared_none=declared_none)
    if info is None and not items and not declared_none and text:
        notes.append(f"bilgi anlaşılamadı: {text[:160]}")  # returned as 'Otoshops tramer: bilgi ...'
    facts = []
    if info is not None:
        facts.append(Fact(field=FactField.TRAMER.value, value=info.to_jsonable(), source=FactSource.CORPORATE_JSON,
                          evidence=evidence))
    return facts, [f"{SOURCE_LABEL} tramer: {note}" for note in notes]


def legal_facts(date: str | None, text: str) -> list[Fact]:
    """LEGAL fact unless the site states that there is no lien / seizure.

    Text without the words rehin/haciz (e.g. 'Sorgulanamadı') says nothing: no fact (unknown). A
    stated lien wins over a negated other word ('rehin bulunmaktadır, haciz yoktur' -> fact).
    """
    folded = fold(text or "")
    if not _LIEN_RE.search(folded):
        return []
    if _NONE_RE.search(folded) and not _LIEN_POSITIVE_RE.search(folded):
        return []
    when = f", sorgu {date}" if date else ""
    return [Fact(field=FactField.LEGAL.value, value=f"{text[:200]} ({SOURCE_LABEL} kaydı{when})",
                 source=FactSource.CORPORATE_JSON, evidence=f"{SOURCE_LABEL} Rehin / Haciz Durumu: {text[:200]}")]


def dealer_info(html: str) -> tuple[str | None, str | None, str | None]:
    """(dealer name, city, district) from 'Otoshops dede otomotiv - Kocaeli' and the address line."""
    profile = _PROFILE_RE.search(html)
    text = html_text(profile.group(1)) if profile else None
    if not text:
        return None, None, None
    name, _, city = text.rpartition(" - ")
    if not name:
        name, city = text, ""
    district = None
    address = _ADDRESS_RE.search(html)
    address_text = html_text(address.group(1)) if address else None
    if address_text and city and " - " in address_text:
        head = address_text.rpartition(" - ")[0].split()
        district = head[-1] if head else None
    return display_title(name), display_title(city), display_title(district)


def description_text(html: str) -> str | None:
    """The 'AÇIKLAMA' tab text (``id="tab-2"``), headings and markup dropped; line breaks kept."""
    match = _DESC_TAB_RE.search(html)
    if not match:
        return None
    body = _TAB_HEADING_RE.sub(" ", match.group(1)[:20_000])
    body = re.sub(r"<br\s*/?>|</p>|</li>|</div>", "\n", body, flags=re.I)
    lines = [html_text(line) for line in body.split("\n")]
    text = "\n".join(line for line in lines if line)
    return text or None


def availability(situation: str | None) -> tuple[bool | None, bool | None]:
    """(reserved, sold) from ``data-situation`` (STOKTA / REZERVE / SATILDI); None when unknown."""
    if not situation:
        return None, None
    folded = fold(situation)
    return folded.startswith("rezerv"), bool(re.search(r"\bsatil", folded))


def _price(seo: Mapping[str, str], ld: Mapping[str, Any], html: str) -> int | None:
    """data-price, else JSON-LD, else og:description 'Fiyatı: 1.165.000 TL' (0 = hidden)."""
    for value in (seo.get("data-price"), ld_price(ld)):
        amount = parse_tl(value)
        if amount is not None:
            return amount
    og = _OG_DESC_RE.search(html)
    if og and "fiyat" in fold(og.group(1)):
        return parse_tl(og.group(1).split("Fiyat", 1)[-1])
    return None


def to_raw_listing(html: str, url: str) -> RawListing | None:
    """Parse an Otoshops detail page into a RawListing (None when it shows no car)."""
    match = DETAIL_PATH.match(urlsplit(url).path)
    seo = seo_attributes(html)
    rows = _pairs(_ROW_RE, html)
    meta = _pairs(_META_RE, html)
    ld: Mapping[str, Any] = find_car_ld(parse_json_ld_blocks(html)) or {}
    listing_id = (match.group("id") if match else None) or seo.get("data-stokId")
    make = rows.get("Marka") or seo.get("data-brand") or clean(ld.get("brand"))
    if not listing_id or not make:
        return None
    model = rows.get("Model")
    if not model and seo.get("data-item-name", "").lower().startswith(make.lower()):
        model = clean(seo["data-item-name"][len(make):])
    version = rows.get("Model Tipi") or seo.get("data-item-category")
    year = rows.get("Model Yılı") or seo.get("data-item-category2") or clean(ld.get("vehicleModelDate")) or (
        match.group("year") if match else None)
    km = parse_tl(rows.get("KM")) or parse_tl(seo.get("data-item-category5")) or parse_tl(meta.get("Kilometre"))
    raw_gearbox = rows.get("Vites Tipi") or seo.get("data-item-category3") or clean(ld.get("vehicleTransmission"))
    gearbox = gearbox_label(raw_gearbox, version)
    raw_fuel = rows.get("Yakıt Tipi") or seo.get("data-item-category4")
    fuel = fuel_label(raw_fuel)
    plate = plate_key(rows.get("Plaka"))
    price = _price(seo, ld, html)
    hidden_price = price == 0
    dealer, city, district = dealer_info(html)
    sections = record_sections(html)
    damage, damage_notes = merge_damage(parse_marks(html), source_label=SOURCE_LABEL)
    facts: list[Fact] = []
    notes = list(damage_notes)
    tramer_date: str | None = None
    if "tramer" in sections:
        tramer_date, tramer_text = sections["tramer"]
        tramer, tramer_notes = tramer_facts(tramer_date, tramer_text)
        facts.extend(tramer)
        notes.extend(tramer_notes)
    lien_date, lien_text = sections.get("rehin", (None, ""))
    facts.extend(legal_facts(lien_date, lien_text))
    situation = clean(seo.get("data-situation"))
    reserved, sold = availability(situation)
    if situation and fold(situation) != "stokta" and not reserved and not sold:
        notes.append(f"{SOURCE_LABEL}: ilan durumu '{situation}' (satılmak üzere olabilir)")
    facts.extend(Fact(field=FactField.NOTE.value, value=note, source=FactSource.CORPORATE_JSON,
                      evidence=f"{SOURCE_LABEL} ilan sayfası") for note in notes)
    kasa = _KASA_RE.search(html)
    fields = {
        "make": make,
        "model": model,
        "version": version,
        "year": year,
        "km": str(km) if km is not None else None,
        "gearbox": gearbox,
        "fuel": fuel,
        "body": rows.get("Kasa Tipi") or meta.get("Kasa Tipi") or clean(ld.get("bodyType")),
        "plate": plate,
        "city": city,
        "district": district,
        "engine_power": rows.get("Motor Gücü"),
        "engine_volume": rows.get("Motor Hacmi"),
        "drive": rows.get("Çekiş"),
        "warranty": meta.get("Garanti"),
        "seller": f"{dealer} ({SOURCE_LABEL} yetkili satıcı)" if dealer else f"{SOURCE_LABEL} (yetkili satıcı)",
    }
    extra = {
        "dealer": dealer,
        "vin_mask": mask_vin(meta.get("Şase No")),
        "stock_status": situation,
        "price_hidden": hidden_price or None,
        "tramer_sorgu_tarihi": tramer_date,
        "rehin_haciz": lien_text or None,
        "rehin_haciz_sorgu_tarihi": lien_date,
        "garanti_bitis": meta.get("Garanti Bitiş"),
        "kasa_tipi_id": kasa.group(1) if kasa else None,
        "gearbox_label": raw_gearbox if raw_gearbox and raw_gearbox != gearbox else None,
        "fuel_label": raw_fuel if raw_fuel and raw_fuel != fuel else None,
        "dedupe_key": dedupe_key(plate=plate, make=make, model=model, year=year, km=km, price=price),
        # Always written while the page states a situation: a dropped reservation clears the flag.
        "reserved": reserved,
        "sold": sold,
    }
    title = " ".join(v for v in (make, model, version) if v)
    og_image = _OG_IMAGE_RE.search(html)
    photos = gallery_photos(html, str(listing_id), base=BASE_URL,
                            fallbacks=[og_image.group(1) if og_image else None, ld.get("image")])
    listing = corporate_raw_listing(source=ListingSource.OTOSHOPS, listing_id=str(listing_id), url=url, title=title,
                                    price_tl=None if hidden_price else price, fields=fields, damage=damage,
                                    facts=facts, extra=extra, description=description_text(html), photos=photos)
    if hidden_price:
        listing = listing.model_copy(update={"price_text": "Fiyat gizli"})
    return listing


class OtoshopsSource(B2elSource):
    """otoshops.com: sitemap diff, year prefilter, B2EL detail pages; never a query string; daily
    re-check of interesting listings (no lastmod)."""

    name = ListingSource.OTOSHOPS
    allowed_domains = ("otoshops.com",)
    hosts = ("www.otoshops.com", "otoshops.com")
    photo_hosts = ("file.otoshops.net",)  # gallery CDN; robots.txt 404 = no rules (2026-11-30)
    disallowed_paths = ("/tum-arabalar", "/arabam-ne-kadar-eder-test")  # robots.txt prefixes
    detail_re = DETAIL_PATH
    request_timeout_s = SITEMAP_TIMEOUT_S

    def parse_detail(self, html: str, url: str) -> RawListing | None:
        return to_raw_listing(html, url)
