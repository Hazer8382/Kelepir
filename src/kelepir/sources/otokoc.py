"""Otokoç 2. El (spec 4.3). Owner: F (inputs).

Diff ``https://www.otokocikinciel.com/sitemap/adverts.xml``; fetch new detail pages (Plaka No,
km, İlan Tarihi, Boya/Değişim Özeti JSON parts with partNameTR/damageNameTR); ``/api/`` is
disallowed. No tramer amounts on this source.

Observed 2026-11-29 (fixture tests/fixtures/sources/otokoc_detail.html), Next.js App Router page:
- JSON-LD ``Car`` (brand, model, modelDate, mileage, fuel, 'Otomatik', offers.price);
- React flight data (``self.__next_f.push``) with ``gtmPayload`` = summary (title with engine and
  gearbox such as '1.6 MJET 120 HP URBAN DCT', advertDate, retailPrice, location) + ``info``
  (Marka, Model, Donanım, Model Yılı, Kilometre, Plaka No, ...) and ``appearances`` (ekspertiz
  entries: partNameTR, damageNameTR, ``microDamage``);
- the paint diagram as SVG paths with ``aria-label="Motor Kaputu: Belirtilmemiş"``. Unmarked parts
  say 'Belirtilmemiş', so a part missing from ``appearances`` is unknown, never original.
- gallery badges (``data-testid="advert-gallery-badges"``; flight keys '<title>:<label>' with a
  ``*_badge`` class): 'Kampanya', 'Yeni Eklendi' and 'Rezerve Edildi' (3 listings on 2026-11-29,
  samples/market/2026-11-29/verify_log.md). A reserved car is stored with ``extra['reserved']``
  (always written, so a dropped reservation clears it); the 'Online Rezerve Et' button is not a
  badge. The pipeline blocks ALINIR for it and asks first whether the car is still for sale.
Checked live 2026-11-30: photos = JSON-LD ``image`` (2el-cdn.otokoc.com.tr, 450x webp, main
first); ``summary.advertDate`` is the listing date (the similar-car cards carry the placeholder
'0001-01-01T00:00:00', never used); the advert's free text is ``additionalNote`` (empty on most
corporate adverts) -> ``description`` (lines with a phone number dropped). The sitemap has no
lastmod, so price changes of interesting listings are seen by the daily re-check
(``recheck_unversioned``).
KVKK: ``adverter.firstName`` (sales advisor) and the advisor card are never read.
"""

from __future__ import annotations

import html as htmlmod
import json
import re
from collections.abc import Iterable, Mapping
from typing import Any
from urllib.parse import urlsplit

from kelepir.core.enums import FactField, FactSource, ListingSource, Part
from kelepir.core.models import DamagePart, Fact, RawListing
from kelepir.sources.base import (
    CorporateSource,
    SitemapEntry,
    corporate_raw_listing,
    fields_from_car_ld,
    find_car_ld,
    iso_date,
    ld_offer_price,
    parse_json_ld_blocks,
)
from kelepir.sources.parts import is_micro_damage, part_from_label, status_from_label
from kelepir.sources.photos import photo_list
from kelepir.sources.textutil import clean, fold, tr_title, to_int

_DETAIL_PATH = re.compile(r"^/ilan/(?P<slug>[^/]+)-(?P<id>\d+)/?$", re.IGNORECASE)
_PUSH_RE = re.compile(r"self\.__next_f\.push\((\[.*?\])\)\s*</script>", re.S)
_BADGES_DIV_RE = re.compile(r"<div\b[^>]*data-testid=\"advert-gallery-badges\"[^>]*>(.*?)</div>", re.S)
_BADGE_SPAN_RE = re.compile(r"<span\b[^>]*>([^<]{1,80})</span>")
_FLIGHT_BADGE_RE = re.compile(r'\["\$","span","([^"]{1,120})",\{"className":"[^"]*_badge[^"]*"')
_RESERVED_RE = re.compile(r"\brezerve(?:\s+edil\w*)?\b|\brezervede\b|\bopsiyon\w*")
_ARIA_RE = re.compile(r"aria-label=\"([^\":]+):\s*([^\"]+)\"")
_ROW_RE = re.compile(r"_detailKey\">([^<]+)</span>\s*<span class=\"[^\"]*_detailValue\">([^<]*)</span>")
_TIME_RE = re.compile(r"<time[^>]*dateTime=\"(\d{4}-\d{2}-\d{2})")
_PRICE_RE = re.compile(r"_price\">([^<]+)<")
# Commercial body types in the URL slug ('vasita-kombi-...', 'vasita-camlivan-...'): not passenger cars.
COMMERCIAL_SLUG_PREFIXES = ("vasita-kombi-", "vasita-camlivan-", "vasita-panelvan-", "vasita-minibus-",
                            "vasita-kamyonet-", "vasita-kamyon-", "vasita-yandan-yuklemeli-", "vasita-kasa-",
                            "vasita-van-", "vasita-pick-up-", "vasita-pickup-", "vasita-otobus-", "vasita-cekici-")
BASE_URL = "https://www.otokocikinciel.com"


def parse_flight_data(html: str) -> str:
    """Concatenated React flight payload of ``self.__next_f.push([1, "..."])`` chunks."""
    chunks: list[str] = []
    for match in _PUSH_RE.finditer(html):
        try:
            array = json.loads(match.group(1))
        except ValueError:
            continue
        if isinstance(array, list) and len(array) > 1 and isinstance(array[1], str):
            chunks.append(array[1])
    return "".join(chunks)


def extract_json_after(text: str, key: str) -> Any:
    """First JSON value that follows ``key`` (e.g. '"appearances":') and decodes cleanly."""
    decoder = json.JSONDecoder()
    start = 0
    while (index := text.find(key, start)) >= 0:
        position = index + len(key)
        while position < len(text) and text[position] in " \t\r\n":
            position += 1
        try:
            value, _end = decoder.raw_decode(text, position)
        except ValueError:
            start = index + 1
            continue
        return value
    return None


def _pretty(label: str) -> str:
    """'SolTavanSütunu' -> 'Sol Tavan Sütunu' (labels arrive with or without spaces)."""
    return re.sub(r"(?<=[a-zçğıöşü])(?=[A-ZÇĞİÖŞÜ])", " ", label).strip()


def _part_of(item: Mapping[str, Any]) -> Part | None:
    for key in ("partNameTR", "partName", "partNameEN"):
        if (part := part_from_label(clean(item.get(key)))) is not None:
            return part
    return None


def _label_of(item: Mapping[str, Any]) -> str:
    return _pretty(clean(item.get("partNameTR")) or clean(item.get("partName")) or clean(item.get("partNameEN")) or "?")


def _damage_label(item: Mapping[str, Any]) -> str | None:
    return clean(item.get("damageNameTR")) or clean(item.get("damageName")) or clean(item.get("damageNameEN"))


def _keep_worst(found: dict[Part, DamagePart], candidate: DamagePart) -> None:
    current = found.get(candidate.part)
    if current is None or (candidate.status.rank or 0) > (current.status.rank or 0):
        found[candidate.part] = candidate


def parse_damage_summary(data: list[dict[str, Any]]) -> list[DamagePart]:
    """Map 'Boya/Değişim Özeti' entries (partNameTR, damageNameTR) to DamagePart values.

    Mini damages (``microDamage``: göçük, çizik, kırık, dolu hasarı) are not paint/replacement work
    and are skipped (see :func:`micro_damage_notes`); 'Belirtilmemiş' stays unknown (skipped). The
    most severe status per part wins.
    """
    found: dict[Part, DamagePart] = {}
    for item in data or []:
        if not isinstance(item, Mapping) or item.get("microDamage") is True:
            continue
        label = _damage_label(item)
        if is_micro_damage(label):
            continue
        part, status = _part_of(item), status_from_label(label)
        if part is None or status is None or status.rank is None:
            continue
        _keep_worst(found, DamagePart(part=part, status=status, source=FactSource.CORPORATE_JSON,
                                      evidence=f"Otokoç ekspertiz: {_label_of(item)}: {label}"))
    return [found[p] for p in Part if p in found]


def micro_damage_notes(data: Iterable[Mapping[str, Any]]) -> list[str]:
    """'Tavan: göçük, dolu hasarı' lines for the mini-damage entries (one per part, de-duplicated)."""
    per_part: dict[str, list[str]] = {}
    for item in data or []:
        if not isinstance(item, Mapping):
            continue
        label = _damage_label(item)
        if not (item.get("microDamage") is True or is_micro_damage(label)) or not label:
            continue
        part = _part_of(item)
        name = part.label_tr if part is not None else _label_of(item)
        damages = per_part.setdefault(name, [])
        if label.lower() not in damages:
            damages.append(label.lower())
    return [f"{name}: {', '.join(damages)}" for name, damages in per_part.items()]


def unmapped_work_notes(data: Iterable[Mapping[str, Any]]) -> list[str]:
    """Paint/replacement entries on parts we cannot map (e.g. a 'tavan sütunu')."""
    notes: list[str] = []
    for item in data or []:
        if not isinstance(item, Mapping) or item.get("microDamage") is True:
            continue
        label = _damage_label(item)
        status = status_from_label(label)
        if status is None or status.rank is None or _part_of(item) is not None:
            continue
        note = f"Otokoç ekspertiz: {_label_of(item)} {label.lower() if label else ''} (parça eşlenemedi)".strip()
        if note not in notes:
            notes.append(note)
    return notes


def parse_diagram_labels(html: str) -> list[DamagePart]:
    """Statuses written on the paint diagram (``aria-label="Tavan: Boyalı"``), unknown ones skipped."""
    found: dict[Part, DamagePart] = {}
    for part_label, status_label in _ARIA_RE.findall(html):
        part_text, status_text = htmlmod.unescape(part_label).strip(), htmlmod.unescape(status_label).strip()
        part, status = part_from_label(part_text), status_from_label(status_text)
        if part is None or status is None or status.rank is None:
            continue
        _keep_worst(found, DamagePart(part=part, status=status, source=FactSource.CORPORATE_JSON,
                                      evidence=f"Otokoç boya/değişim şeması: {part_text}: {status_text}"))
    return [found[p] for p in Part if p in found]


def parse_badges(html: str, flight: str = "") -> list[str]:
    """Gallery badge labels ('Kampanya', 'Yeni Eklendi', 'Rezerve Edildi'), de-duplicated."""
    labels: list[str] = []
    for block in _BADGES_DIV_RE.findall(html or ""):
        labels.extend(htmlmod.unescape(text).strip() for text in _BADGE_SPAN_RE.findall(block))
    for key in _FLIGHT_BADGE_RE.findall(flight or ""):
        labels.append(key.split(":", 1)[-1].strip())
    out: list[str] = []
    for label in labels:
        if label and label not in out:
            out.append(label)
    return out


def is_reserved(badges: Iterable[str]) -> bool:
    """True when a badge says the car is reserved / optioned ('Rezerve Edildi'), not 'Rezerve Et'."""
    for badge in badges:
        folded = fold(badge)
        if re.search(r"\brezerve\s+et\b", folded) and "edil" not in folded:
            continue  # call-to-action wording, not a state
        if _RESERVED_RE.search(folded):
            return True
    return False


def _version(summary_title: str | None, make: str | None, model: str | None) -> str | None:
    """'FIAT-EGEA-1.6 MJET 120 HP URBAN DCT' -> '1.6 MJET 120 HP URBAN DCT'."""
    title = clean(summary_title)
    if not title:
        return None
    parts = title.split("-", 2)
    if len(parts) == 3 and make and model and parts[0].strip().lower() == make.lower() \
            and parts[1].strip().lower() == model.lower():
        return parts[2].strip()
    return title


def advert_note(flight: str) -> str | None:
    """The advert's own free text (``additionalNote``), only from the advert itself: an occurrence
    after ``similarVehicles`` would belong to another car."""
    index = flight.find('"additionalNote":')
    similar = flight.find('"similarVehicles":')
    if index < 0 or (0 <= similar < index):
        return None
    value = extract_json_after(flight[index:], '"additionalNote":')
    return value if isinstance(value, str) and value.strip() else None


def _breadcrumb_version(objects: list[dict[str, Any]]) -> str | None:
    for obj in objects:
        if "breadcrumblist" in str(obj.get("@type", "")).lower():
            items = obj.get("itemListElement") or []
            if items and isinstance(items[-1], Mapping):
                name = clean(items[-1].get("name"))
                return name.split(" - ")[-1].strip() if name else None
    return None


def to_raw_listing(html: str, url: str) -> RawListing | None:
    """Parse an Otokoç detail page into a RawListing."""
    match = _DETAIL_PATH.match(urlsplit(url).path)
    ld_objects = parse_json_ld_blocks(html)
    ld = find_car_ld(ld_objects) or {}
    flight = parse_flight_data(html)
    gtm = extract_json_after(flight, '"gtmPayload":') if flight else None
    gtm = gtm if isinstance(gtm, Mapping) else {}
    summary = gtm.get("summary") if isinstance(gtm.get("summary"), Mapping) else {}
    icons = summary.get("iconProperties") if isinstance(summary.get("iconProperties"), Mapping) else {}
    info = gtm.get("info") if isinstance(gtm.get("info"), Mapping) else {}
    if not info:
        info = {key.strip(): value.strip() for key, value in _ROW_RE.findall(html)}
    ld_fields = fields_from_car_ld(ld) if ld else {}
    listing_id = str(match.group("id")) if match else clean(gtm.get("advertNo") or summary.get("advertNo"))
    make = clean(info.get("Marka")) or ld_fields.get("make")
    model = clean(info.get("Model")) or ld_fields.get("model")
    if not listing_id or not make:
        return None
    location = clean(icons.get("location"))
    city, _, district = (location or "").partition("/")
    appearances = extract_json_after(flight, '"appearances":') if flight else None
    appearances = [a for a in appearances if isinstance(a, Mapping)] if isinstance(appearances, list) else []
    damage: dict[Part, DamagePart] = {}
    for item in [*parse_diagram_labels(html), *parse_damage_summary(appearances)]:
        _keep_worst(damage, item)
    facts: list[Fact] = []
    mini = micro_damage_notes(appearances)
    if mini:
        facts.append(Fact(field=FactField.NOTE.value, value="Otokoç ekspertiz mini hasarlar: " + "; ".join(mini),
                          source=FactSource.CORPORATE_JSON, evidence="Otokoç ekspertiz (Mini Hasarlar)"))
    facts.extend(Fact(field=FactField.NOTE.value, value=note, source=FactSource.CORPORATE_JSON,
                      evidence="Otokoç ekspertiz") for note in unmapped_work_notes(appearances))
    prices = summary.get("prices") if isinstance(summary.get("prices"), Mapping) else {}
    price = to_int(prices.get("retailPrice")) or ld_offer_price(ld)
    if price is None and (html_price := _PRICE_RE.search(html)):
        price = to_int(html_price.group(1).replace("TL", ""))
    date_match = _TIME_RE.search(html)
    listing_date = iso_date(summary.get("advertDate")) or (iso_date(date_match.group(1)) if date_match else None)
    version = _version(summary.get("title"), make, model) or _breadcrumb_version(ld_objects)
    fields = {
        "make": make,
        "model": model,
        "version": version,
        "package": clean(info.get("Donanım")) or ld_fields.get("package"),
        "year": clean(info.get("Model Yılı")) or ld_fields.get("year"),
        "km": clean(info.get("Kilometre")) or clean(icons.get("kilometer")) or ld_fields.get("km"),
        "gearbox": clean(icons.get("transmissionType")) or ld_fields.get("gearbox"),
        "fuel": clean(icons.get("fuelType")) or ld_fields.get("fuel"),
        "body": clean(info.get("Gövde/Kasa Tipi")) or ld_fields.get("body"),
        "color": clean(info.get("Renk")) or ld_fields.get("color"),
        "plate": clean(info.get("Plaka No")),
        "engine_power": clean(info.get("Motor Gücü")),
        "engine_volume": clean(info.get("Motor Hacmi")),
        "city": tr_title(city.strip()) if city.strip() else None,
        "district": tr_title(district.strip()) if district.strip() else None,
        "listing_date": listing_date,
        "seller": "Otokoç 2. El (kurumsal)",
    }
    adverter = gtm.get("adverter") if isinstance(gtm.get("adverter"), Mapping) else {}
    images = ld.get("image")
    badges = parse_badges(html, flight)
    extra = {
        "branch": clean(adverter.get("branchName")),  # business branch only, never the advisor's name
        "ruhsat_tipi": clean(info.get("Ruhsat Tipi")),
        "mini_hasarlar": mini,
        "badges": badges,
        # Always written: the listing's stored extra is merged, so a dropped reservation must
        # overwrite an earlier True. The pipeline blocks ALINIR and asks first (availability_notes).
        "reserved": is_reserved(badges),
    }
    title = " ".join(v for v in (make, model, version) if v)
    return corporate_raw_listing(source=ListingSource.OTOKOC, listing_id=listing_id, url=url, title=title,
                                 price_tl=price, fields=fields, damage=list(damage.values()), facts=facts,
                                 extra=extra, description=advert_note(flight) if flight else None,
                                 photos=photo_list(images if isinstance(images, list) else [images], base=BASE_URL))


class OtokocSource(CorporateSource):
    name = ListingSource.OTOKOC
    allowed_domains = ("otokocikinciel.com",)
    disallowed_paths = ("/api/", "/ilan-olustur")  # robots.txt
    photo_hosts = ("2el-cdn.otokoc.com.tr",)  # photo CDN; robots.txt 4xx = no rules (2026-11-30)
    recheck_unversioned = True  # the sitemap has no lastmod: daily re-check of interesting listings

    def is_detail_url(self, url: str) -> bool:
        parts = urlsplit(url)
        host = (parts.hostname or "").lower()
        return host in ("www.otokocikinciel.com", "otokocikinciel.com") and bool(_DETAIL_PATH.match(parts.path))

    def prefilter(self, entry: SitemapEntry) -> bool:
        """Skip commercial vehicles by the body type at the start of the slug."""
        match = _DETAIL_PATH.match(urlsplit(entry.url).path)
        slug = (match.group("slug").lower() + "-") if match else ""
        return not slug.startswith(COMMERCIAL_SLUG_PREFIXES)

    def parse_detail(self, html: str, url: str) -> RawListing | None:
        return to_raw_listing(html, url)
