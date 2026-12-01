"""Ford 2.El (fordikinciel.com, B2EL platform). Owner: F (inputs).

docs/research/more_sources.json (``sources[ford2el]``, verified 2026-11-29; fixtures in
tests/fixtures/sources/new/): ``sitemap.xml`` lists ~1,200 detail URLs
``/{make}-{model}-{version}-{year}-{body}-{fuel}-araba-{id}`` without lastmod or ETag, so the diff
only finds new stock ids. The slug names body and fuel: light commercial bodies (panel van, combi,
pick-up), EVs, non-car makes and old model years are skipped without a request (all outside
config/models.yaml). JSON-LD ``offers.url`` uses a second shape ``...-{year}-ikinci-el-araba-{id}``;
listings are keyed on the numeric id. robots.txt: '/arama', '/*-yazdir-*', '/arac-karsilastir?*'
and the km/garanti query parameters are disallowed -- only the sitemap and query-less detail pages
are requested.

Detail page: JSON-LD ``Car`` (offers.price '1.480.000', km '111.564'), the 'Model Tipi' label table,
the plate, a VIN masked by the site ('VF1R*************') and ``#EkspertizTable`` with 13 regions
(``data-bolgeid`` / ``data-bolgeadi`` / ``data-durumadi``); one region may carry a paint status
plus minor marks ('Çizik', 'Hasarlı'). There is no tramer block (tramer stays unknown). EDC cars are
labelled 'Yarı Otomatik' (see ``fieldmap.gearbox_label``).
Checked live 2026-11-30: the gallery photos (``b2el.gallery_photos``); the only free text is the
'Ekspertiz Açıklama' block ('0' when empty, e.g. '1 ADET BEDELSİZ TRAMER') -> ``description``; the
page shows no listing date and no reservation badge.
KVKK: the dealer e-mail, the credit iframe URL (it echoes the visitor's IP address and the plate)
and phone numbers are never read; the plate is stored only in normalised form.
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
    ld_km,
    ld_price,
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
    parse_tl,
    part_from_text,
    plate_key,
)
from kelepir.sources.textutil import clean, fold

SOURCE_LABEL = "Ford 2.El"
DETAIL_PATH = re.compile(
    r"^/(?P<slug>[a-z0-9_-]+)-(?P<year>(?:19|20)\d\d)-(?:ikinci-el|(?P<body>[a-z0-9_]+)-(?P<fuel>[a-z_]+))"
    r"-araba-(?P<id>\d+)/?$"
)
# Slug body values seen in the sitemap on 2026-11-29 that are light commercial vehicles
# (config/models.yaml X-list 'Hafif ticari araçlar kapsam dışı').
COMMERCIAL_BODIES = frozenset({
    "panel_van", "combi_van", "combi_camli", "tek_kabin_pick_up", "cift_kabin_pick_up", "pick_up", "kamyonet",
    "kamyon", "minibus", "midibus", "otobus", "van", "cekici", "sasi_kabin",
})
NON_CAR_MAKES = frozenset({
    "traktor", "massey_ferguson", "new_holland", "iveco", "karsan", "gaz", "isuzu", "otokar", "bmc", "temsa",
    "man", "daf", "scania",
})
OUT_OF_SCOPE_FUELS = frozenset({"elektrik"})  # config/models.yaml X-list 'Elektrikli araçlar kapsam dışı'

_DESC_RE = re.compile(r'<span class="">\s*([^<]*?)\s*:\s*</span>\s*<span[^>]*class="valeur"[^>]*>(.*?)</span>\s*</div>',
                      re.S)
_OZET_RE = re.compile(r'<div class="aracBilgiOzet">\s*<span>([^<]*)</span>\s*<label>(.*?)</label>', re.S)
_HIDDEN_RE = re.compile(r'<input id="(\w+)" name="[\w.]+" type="hidden" value="([^"]*)"')
_HIDDEN_KEYS = frozenset({"stokId", "bayiAdi", "aracKm", "aracPlaka", "markaAdi", "modelAdi", "modelTipAdi", "modelYil"})
_BOLGE_TAG_RE = re.compile(r'<div class="ekpertizBolgeId[^"]*"([^>]*)>([^<]*)</div>')
_ATTR_RE = re.compile(r'([\w-]+)="([^"]*)"')
_KAPORTA_RE = re.compile(r'<span class="kaportaBolge">([^<]*)</span>\s*<span class="kaportaDurum">([^<]*)</span>')
_PRIX_RE = re.compile(r'<div class="prix[^"]*">(.*?)</div>', re.S)
_H1_RE = re.compile(r"<h1[^>]*>(.*?)</h1>", re.S)
_MAIN_IMAGE_RE = re.compile(r'<input id="aracResim" name="[\w.]+" type="hidden" value="([^"]*)"')
_EKSPERTIZ_NOTE_RE = re.compile(r'class="ekspertiz-sabit-metin">\s*Ekspertiz A\S*klama\s*</h5>(.*?)</div>', re.S)
_EMPTY_NOTES = frozenset({"0", "-", ".", "yok bilgi", "bilgi yok"})
BASE_URL = "https://www.fordikinciel.com"


def ekspertiz_note(html: str) -> str | None:
    """The 'Ekspertiz Açıklama' free text ('0' = empty)."""
    match = _EKSPERTIZ_NOTE_RE.search(html)
    text = html_text(match.group(1)) if match else None
    if not text or fold(text) in _EMPTY_NOTES:
        return None
    return text


def _pairs(regex: re.Pattern[str], html: str) -> dict[str, str]:
    """First value per label ('Model Tipi' -> '1.5 Blue DCI Icon')."""
    out: dict[str, str] = {}
    for label, value in regex.findall(html):
        key, text = clean(label), html_text(value)
        if key and text and key not in out:
            out[key] = text
    return out


def hidden_inputs(html: str) -> dict[str, str]:
    """Allowlisted hidden inputs only (never ``bayiEmail`` or ``kocfinansIframeUrl``)."""
    return {key: value for key, value in _HIDDEN_RE.findall(html) if key in _HIDDEN_KEYS and value}


def parse_marks(html: str) -> list[PartMark]:
    """Damage marks from ``#EkspertizTable`` (fallback: the visible 'kaporta-aciklama' list)."""
    marks: list[PartMark] = []
    for attrs_text, image in _BOLGE_TAG_RE.findall(html):
        attrs = {k: html_text(v) or "" for k, v in _ATTR_RE.findall(attrs_text)}
        region = attrs.get("data-bolgeid", "")
        name = attrs.get("data-bolgeadi") or ""
        part = part_from_text(name) or (BOLGE_PARTS.get(int(region)) if region.isdigit() else None)
        status = attrs.get("data-durumadi") or status_label_from_image(image) or ""
        marks.append(PartMark(part=part, part_text=display_title(name) or f"Bölge {region}", status_text=status))
    if marks:
        return marks
    for name, status in _KAPORTA_RE.findall(html):
        part_text, status_text = html_text(name) or "", html_text(status) or ""
        marks.append(PartMark(part=part_from_text(part_text), part_text=part_text, status_text=status_text))
    return marks


def _title(html: str, make: str | None, model: str | None, version: str | None) -> str | None:
    """'RENAULT MEGANE 1.5 Blue DCI Icon , 114Hp, Sedan' -> 'RENAULT MEGANE 1.5 Blue DCI Icon'."""
    match = _H1_RE.search(html)
    heading = html_text(match.group(1)) if match else None
    if heading:
        return clean(re.split(r"\s,", heading)[0])
    return " ".join(v for v in (make, model, version) if v) or None


def _unit(value: str | None, unit: str) -> str | None:
    amount = parse_tl(value)
    return f"{amount} {unit}" if amount else None


def to_raw_listing(html: str, url: str) -> RawListing | None:
    """Parse a Ford 2.El detail page into a RawListing (None when it shows no car)."""
    match = DETAIL_PATH.match(urlsplit(url).path)
    ld: Mapping[str, Any] = find_car_ld(parse_json_ld_blocks(html)) or {}
    desc = _pairs(_DESC_RE, html)
    summary = _pairs(_OZET_RE, html)
    hidden = hidden_inputs(html)
    brand = ld.get("brand")
    make = desc.get("Marka") or hidden.get("markaAdi") or (clean(brand.get("name")) if isinstance(brand, Mapping)
                                                            else clean(brand))
    listing_id = (match.group("id") if match else None) or desc.get("İlan No") or hidden.get("stokId")
    if not listing_id or not make:
        return None
    model = desc.get("Model") or hidden.get("modelAdi") or clean(ld.get("model"))
    version = desc.get("Model Tipi") or hidden.get("modelTipAdi")
    title = _title(html, make, model, version)
    year = desc.get("Model Yılı") or summary.get("Model Yıl") or clean(ld.get("vehicleModelDate")) or (
        match.group("year") if match else None)
    km = parse_tl(desc.get("Kilometre")) or parse_tl(summary.get("Km")) or ld_km(ld) or parse_tl(hidden.get("aracKm"))
    raw_gearbox = desc.get("Vites") or summary.get("Vites") or clean(ld.get("vehicleTransmission"))
    gearbox = gearbox_label(raw_gearbox, version, title)
    slug_fuel = match.group("fuel") if match else None
    raw_fuel = desc.get("Yakıt Türü") or summary.get("Yakıt") or clean(ld.get("fuelType"))
    fuel = fuel_label(raw_fuel, slug_fuel)
    plate = plate_key(desc.get("Plaka") or summary.get("Plaka") or hidden.get("aracPlaka"))
    price = ld_price(ld)
    if price is None and (prix := _PRIX_RE.search(html)):
        price = parse_tl(html_text(prix.group(1)))
    dealer = clean(hidden.get("bayiAdi"))
    city = summary.get("Lokasyon")
    damage, notes = merge_damage(parse_marks(html), source_label=SOURCE_LABEL)
    facts = [Fact(field=FactField.NOTE.value, value=note, source=FactSource.CORPORATE_JSON,
                  evidence=f"{SOURCE_LABEL} ekspertiz tablosu") for note in notes]
    usage = desc.get("Araç Tip")
    if usage and fold(usage) not in ("binek", "otomobil"):
        facts.append(Fact(field=FactField.NOTE.value, value=f"{SOURCE_LABEL}: araç tipi '{usage}' (ticari kullanım "
                          "geçmişi olabilir, sorulmalı)", source=FactSource.CORPORATE_JSON,
                          evidence=f"{SOURCE_LABEL}: Araç Tip = {usage}"))
    fields = {
        "make": make,
        "model": model,
        "version": version,
        "year": year,
        "km": str(km) if km is not None else None,
        "gearbox": gearbox,
        "fuel": fuel,
        "body": desc.get("Kasa Cins Tipi") or clean(ld.get("bodyType")),
        "color": desc.get("Araç Rengi") or clean(ld.get("color")),
        "plate": plate,
        "city": display_title(city),
        "engine_power": _unit(desc.get("Motor Gücü"), "hp"),
        "engine_volume": _unit(desc.get("Silindir Hacmi"), "cc"),
        "warranty": summary.get("Garanti"),
        "seller": f"{dealer} ({SOURCE_LABEL} yetkili satıcı)" if dealer else f"{SOURCE_LABEL} (yetkili satıcı)",
    }
    extra = {
        "dealer": dealer,
        "vin_mask": mask_vin(desc.get("Şasi (Şase) No") or clean(ld.get("vehicleIdentificationNumber"))),
        "arac_cins": desc.get("Araç Cins"),
        "arac_tip": usage,
        "kredi": summary.get("Kredi"),
        "gearbox_label": raw_gearbox if raw_gearbox and raw_gearbox != gearbox else None,
        "fuel_label": raw_fuel if raw_fuel and raw_fuel != fuel else None,
        "slug_body": match.group("body") if match else None,
        "slug_fuel": slug_fuel,
        "dedupe_key": dedupe_key(plate=plate, make=make, model=model, year=year, km=km, price=price),
    }
    main_image = _MAIN_IMAGE_RE.search(html)
    photos = gallery_photos(html, str(listing_id), base=BASE_URL,
                            fallbacks=[ld.get("image"), main_image.group(1) if main_image else None])
    return corporate_raw_listing(source=ListingSource.FORD2EL, listing_id=str(listing_id), url=url, title=title,
                                 price_tl=price or None, fields=fields, damage=damage, facts=facts, extra=extra,
                                 description=ekspertiz_note(html), photos=photos)


class Ford2ElSource(B2elSource):
    """fordikinciel.com: sitemap diff, slug prefilter, B2EL detail pages."""

    name = ListingSource.FORD2EL
    allowed_domains = ("fordikinciel.com",)
    hosts = ("www.fordikinciel.com", "fordikinciel.com")
    disallowed_paths = ("/arama", "/arac-karsilastir")  # robots.txt (prefixes; wildcards in b2el)
    photo_hosts = ("fordikinciel.com",)  # gallery '/B2ELResim/AracResim2El/...' (robots.txt allows it)
    detail_re = DETAIL_PATH
    skip_bodies = COMMERCIAL_BODIES
    skip_makes = NON_CAR_MAKES
    skip_fuels = OUT_OF_SCOPE_FUELS

    def parse_detail(self, html: str, url: str) -> RawListing | None:
        return to_raw_listing(html, url)
