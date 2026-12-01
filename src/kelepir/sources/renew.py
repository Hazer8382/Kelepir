"""Renew Türkiye (spec 4.3). Owner: F (inputs).

Spec: diff ``https://renewturkiye.com/sitemap.xml`` (lastmod) for ``/ilan/`` URLs; parse
``window.__remixContext`` JSON: plaka, masked sasi, km, vites, satisfiyati, hasaradedi,
hasartutari (= tramer), ekspertizdosya PDF, eksper* panel codes, rehin/haciz; drop personelgsm
etc. (docs/research/arabam_and_others.json).

Observed 2026-11-29 (tests/fixtures/sources/, samples/market/2026-11-29/renew/notes.md):
- the sitemap holds only 4 ``/ilan/`` pages (the rest are filter pages, all with today's lastmod),
  so it cannot find new listings. The list pages ``/otomobil?sort=priceasc&page=N`` (21 cars a
  page, ~43 pages, no repeats in a sorted crawl) embed ``routeData['routes/otomobil'].results
  .carList`` with the *full* car JSON (plaka, masked sasi, km, price, tramer, eksper codes, PDF
  link, rehin/haciz, photos), so listings are built without detail requests:
  - a **full pass** reads every list page (~43 requests, 2.5 s apart) during the initial phase
    (the whole current stock: in-band candidates plus comparables above the band) and then once
    a day; it is a complete discovery, so sold cars are reported as removed;
  - the other runs read the cheapest-first list only up to the price band's upper limit, which
    sees new listings and price drops into the band; cars it no longer shows are re-checked
    daily when they matter (``base.run_source``).
  The first crawl is the baseline (``run_source``). There is no listing date on Renew
  (``notertarihi`` is the dealer's purchase date, not the publication date).
- eksper codes, from the site's own JS enum (``/build/_shared/chunk-*.js``) and checked against
  three report PDFs: panels 5 (unmarked) / 2 (çizik) -> orijinal, 1 -> boyalı, 8 -> lokal boyalı,
  3 -> değişen, 4 (ezik, also 'HASARSIZ') / 6 (vuruk) -> belirtilmemiş (asked, never original);
  lamps 1 -> orijinal, 6 -> değişen.
- ``hasartutari`` can be a decimal string ('52522.67'); detail pages show an unknown tramer and
  claim count as "0" (the list row has null), so a detail page's zeros are unknown;
  ``satisfiyatimin`` (a hidden lower price, not shown on the site) is never copied.
- Turkish 'İ' arrives decomposed ('I' + U+0307): every copied text is NFC-normalised (``clean``).
Detail pages (``routes/ilan/$carId`` -> ``carDetailResponse.car`` with ``arac`` / ``lokasyon`` /
``ekspertiz``) are still parsed for user-sent links.

KVKK: only allowlisted fields are copied; ``personelgsm``, ``lokasyontelefon``, ``lokasyonadres``,
coordinates, ``motorno`` and ``yetkinumarasi`` never leave the parser.
"""

from __future__ import annotations

import json
import logging
import re
from collections.abc import Mapping, Sequence
from datetime import datetime, timedelta
from typing import Any
from urllib.parse import urlsplit

import httpx

from kelepir.config.settings import CorporateSourceSection, PriceSection
from kelepir.core.enums import FactField, FactSource, ListingSource, Part, PartStatus
from kelepir.core.hashing import short_hash
from kelepir.core.models import DamagePart, EkspertizInfo, Fact, RawListing, TramerInfo, canonical_json
from kelepir.sources.base import (
    CorporateSource,
    SitemapEntry,
    SourceError,
    _DetailOutcome,
    corporate_raw_listing,
    trailing_number,
)
from kelepir.sources.photos import photo_list
from kelepir.sources.textutil import clean, fold, slugify, to_bool, to_int

log = logging.getLogger(__name__)

BASE_URL = "https://renewturkiye.com"
LIST_URL = f"{BASE_URL}/otomobil"
SORT_PRICE_ASC = "priceasc"
SORT_NEWEST = "newarrivals"
MAX_LIST_PAGES = 60  # 43 pages (884 cars) on 2026-11-29; a safety cap, pagination decides
DEFAULT_PRICE_CEILING = PriceSection().band_max  # stop paging once the list is above the F2 band
FULL_PASS_INTERVAL = timedelta(hours=24)  # whole list (all prices) once a day: comps + removals

_DETAIL_PATH = re.compile(r"^/ilan/[^/]+-\d+/?$", re.IGNORECASE)
_REMIX_RE = re.compile(r"window\.__remixContext\s*=\s*")
_DETAIL_MARK = "_detay_sayfasi"  # internal flag on cars read from a detail page

# eksper* keys -> Turkish part names / Part.
EKSPER_LABELS: dict[str, str] = {
    "eksperOncamurluksol": "Sol ön çamurluk", "eksperOnkapisol": "Sol ön kapı", "eksperArkakapisol": "Sol arka kapı",
    "eksperArkacamurluksol": "Sol arka çamurluk", "eksperMarspiyelsol": "Sol marşpiyel",
    "eksperMarspiyelsag": "Sağ marşpiyel", "eksperOncamurluksag": "Sağ ön çamurluk", "eksperOnkapisag": "Sağ ön kapı",
    "eksperArkakapisag": "Sağ arka kapı", "eksperArkacamurluksag": "Sağ arka çamurluk",
    "eksperOnkaputdiger": "Motor kaputu", "eksperArkakaputdiger": "Bagaj kapağı", "eksperOntampondiger": "Ön tampon",
    "eksperArkatampondiger": "Arka tampon", "eksperTavandiger": "Tavan", "eksperSolfar": "Sol far",
    "eksperSagfar": "Sağ far", "eksperSolstop": "Sol stop", "eksperSagstop": "Sağ stop",
}
EKSPER_PARTS: dict[str, Part] = {
    "eksperOncamurluksol": Part.FRONT_LEFT_FENDER, "eksperOnkapisol": Part.FRONT_LEFT_DOOR,
    "eksperArkakapisol": Part.REAR_LEFT_DOOR, "eksperArkacamurluksol": Part.REAR_LEFT_FENDER,
    "eksperMarspiyelsol": Part.SILL_LEFT, "eksperMarspiyelsag": Part.SILL_RIGHT,
    "eksperOncamurluksag": Part.FRONT_RIGHT_FENDER, "eksperOnkapisag": Part.FRONT_RIGHT_DOOR,
    "eksperArkakapisag": Part.REAR_RIGHT_DOOR, "eksperArkacamurluksag": Part.REAR_RIGHT_FENDER,
    "eksperOnkaputdiger": Part.HOOD, "eksperArkakaputdiger": Part.TRUNK_LID,
    "eksperOntampondiger": Part.FRONT_BUMPER, "eksperArkatampondiger": Part.REAR_BUMPER,
    "eksperTavandiger": Part.ROOF, "eksperSolfar": Part.HEADLIGHT_LEFT, "eksperSagfar": Part.HEADLIGHT_RIGHT,
}
# Site JS enum (renew/notes.md "Eksper kodları"): panel list {BOYALI:1, CIZIK:2, DEGISEN:3, EZIK:4,
# HASARSIZ:4, VURUK:6, LOKAL_BOYA:8}; 5 is in no list and drawn unmarked (= 'Orijinal' in the legend).
PANEL_CODES: dict[str, tuple[PartStatus, str]] = {
    "5": (PartStatus.ORIGINAL, "işaretsiz (orijinal)"),
    "2": (PartStatus.ORIGINAL, "çizik (boya/değişim yok)"),
    "1": (PartStatus.PAINTED, "boyalı"),
    "8": (PartStatus.LOCAL_PAINTED, "lokal boyalı"),
    "3": (PartStatus.REPLACED, "değişen"),
}
PANEL_UNKNOWN_CODES: dict[str, str] = {"4": "ezik", "6": "vuruk"}  # status not stated -> asked
LAMP_CODES: dict[str, tuple[PartStatus, str]] = {  # lamp list {DEGISEN:6}; 1 = unmarked
    "1": (PartStatus.ORIGINAL, "işaretsiz (orijinal)"),
    "6": (PartStatus.REPLACED, "değişen"),
}
_LAMP_KEYS = frozenset(k for k in EKSPER_LABELS if k.endswith(("far", "stop")))
_VERSION_KEYS = ("satisfiyati", "km", "hasaradedi", "hasartutari", "ekspertizdosya", "rehin", "haciz",
                 *EKSPER_LABELS)
_RENTAL_RE = re.compile(r"\bkirala|\bkiralik|\bfilo\b|\brent\b|\brent ?a ?car\b")


def parse_remix_context(html: str) -> dict[str, Any] | None:
    """Extract and decode the ``window.__remixContext`` JSON object (None if absent)."""
    match = _REMIX_RE.search(html)
    if not match:
        return None
    try:
        obj, _end = json.JSONDecoder().raw_decode(html, match.end())
    except ValueError:
        return None
    return obj if isinstance(obj, dict) else None


def _route_data(ctx: Mapping[str, Any]) -> Mapping[str, Any]:
    data = ctx.get("routeData")
    if not isinstance(data, Mapping):  # Remix v2 layout
        state = ctx.get("state")
        data = state.get("loaderData") if isinstance(state, Mapping) else None
    return data if isinstance(data, Mapping) else {}


def flatten_car(car: Mapping[str, Any]) -> dict[str, Any]:
    """Detail-page car (``arac`` + ``lokasyon`` + ``ekspertiz``) -> the flat list-item shape."""
    if not isinstance(car.get("arac"), Mapping):
        return dict(car)
    flat: dict[str, Any] = dict(car["arac"])
    location = car.get("lokasyon") if isinstance(car.get("lokasyon"), Mapping) else {}
    for key in ("sehir", "ilce", "lokasyon", "lokasyonkisa"):
        flat.setdefault(key, location.get(key))
    report = car.get("ekspertiz") if isinstance(car.get("ekspertiz"), Mapping) else {}
    flat.setdefault("ekspertizdosya", report.get("raporurl"))
    for group in ("kaportaPart", "farPart"):
        if isinstance(report.get(group), Mapping):
            flat.update(report[group])
    flat.setdefault("photos", car.get("photos"))
    flat.setdefault("id", car.get("id"))
    flat[_DETAIL_MARK] = True  # detail pages show an unknown tramer / claim count as "0"
    return flat


def cars_from_context(ctx: Mapping[str, Any]) -> list[dict[str, Any]]:
    """All car objects of a page (list items and the detail car), in flat shape."""
    cars: list[dict[str, Any]] = []
    for route in _route_data(ctx).values():
        if not isinstance(route, Mapping):
            continue
        results = route.get("results")
        if isinstance(results, Mapping) and isinstance(results.get("carList"), list):
            cars.extend(dict(c) for c in results["carList"] if isinstance(c, Mapping))
        detail = route.get("carDetailResponse")
        if isinstance(detail, Mapping) and isinstance(detail.get("car"), Mapping):
            cars.append(flatten_car(detail["car"]))
    return cars


def pagination(ctx: Mapping[str, Any]) -> tuple[int, int] | None:
    """(active page, page count) of a list page."""
    for route in _route_data(ctx).values():
        results = route.get("results") if isinstance(route, Mapping) else None
        if isinstance(results, Mapping) and isinstance(results.get("pagination"), Mapping):
            pages = results["pagination"]
            active, count = to_int(pages.get("activepage")), to_int(pages.get("pagecount"))
            if active and count:
                return active, count
    return None


def detail_url(car: Mapping[str, Any]) -> str:
    """Canonical detail URL as the site builds it ('/ilan/renault-megane-sedan-1.3-tce-joy-365345')."""
    words = " ".join(str(car.get(k) or "") for k in ("marka", "model", "versiyon"))
    slug = slugify(words) or "arac"
    return f"{BASE_URL}/ilan/{slug}-{car.get('id')}"


def car_fingerprint(car: Mapping[str, Any]) -> str:
    """Version marker of the fields that matter (price, km, damage data)."""
    return "fp:" + short_hash(canonical_json({k: car.get(k) for k in _VERSION_KEYS}), length=12)


def parse_money(value: object) -> int | None:
    """TL amount from Renew JSON: 81330, '81330', '52522.67' (decimal point), '52.522,67',
    '1.310.000'. Stripping the non-digits of '52522.67' would make it 100 times too large."""
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        return int(round(value))
    text = (clean(value) or "").replace("TL", "").replace("₺", "").replace(" ", "")
    if not text or text.lower() in ("null", "none", "undefined", "nan"):
        return None
    if re.fullmatch(r"\d+", text):
        return int(text)
    if re.fullmatch(r"\d+[.,]\d{1,2}", text):  # decimal fraction
        return int(round(float(text.replace(",", "."))))
    if re.fullmatch(r"\d{1,3}(?:\.\d{3})+(?:,\d{1,2})?", text):  # Turkish thousands
        return int(round(float(text.replace(".", "").replace(",", "."))))
    if re.fullmatch(r"\d{1,3}(?:,\d{3})+(?:\.\d{1,2})?", text):  # English thousands
        return int(round(float(text.replace(",", ""))))
    return None


def eksper_damage(car: Mapping[str, Any]) -> tuple[list[DamagePart], list[str]]:
    """eksper* codes -> part statuses (source corporate_json) + Turkish notes for unstated ones.

    Codes 4 (ezik) / 6 (vuruk) and unknown codes give no status (belirtilmemiş = unknown, never
    original, spec 6.1); a marked sill also asks about the podye (spec 6.6 row 7).
    """
    damage: list[DamagePart] = []
    notes: list[str] = []
    for key, label in EKSPER_LABELS.items():
        code = clean(car.get(key))
        if code is None:
            continue
        lamp = key in _LAMP_KEYS
        mapped = (LAMP_CODES if lamp else PANEL_CODES).get(code)
        part = EKSPER_PARTS.get(key)
        if mapped is not None:
            status, meaning = mapped
            if part is not None:
                damage.append(DamagePart(part=part, status=status, source=FactSource.CORPORATE_JSON,
                                         evidence=f"Renew eksper kodu: {label}={code} ({meaning})"))
            elif status is PartStatus.REPLACED:  # stop lamps have no Part
                notes.append(f"Renew ekspertiz: {label.lower()} lambası değişmiş (kod {code}).")
            continue
        kind = PANEL_UNKNOWN_CODES.get(code) if not lamp else None
        what = f"{kind}/hasar işareti" if kind else "tanınmayan işaret"
        note = f"Renew ekspertiz: {label} {what} (kod {code}); boya/değişim durumu belirtilmemiş."
        if part in (Part.SILL_LEFT, Part.SILL_RIGHT):
            note += " Podye/taban hasarı ya da işlemi var mı?"
        notes.append(note)
    return damage, notes


def _tramer_facts(car: Mapping[str, Any]) -> list[Fact]:
    count = to_int(car.get("hasaradedi"))
    amount = parse_money(car.get("hasartutari"))
    evidence = (f"Renew: hasar adedi={clean(car.get('hasaradedi')) or 'boş'}, "
                f"hasar tutarı={clean(car.get('hasartutari')) or 'boş'}")
    if car.get(_DETAIL_MARK) and not count and not amount:
        return []  # detail pages print an unknown tramer as "0": unknown, never 'no tramer'
    if amount:
        info = TramerInfo(total_tl=amount)
        return [Fact(field=FactField.TRAMER.value, value=info.to_jsonable(), source=FactSource.CORPORATE_JSON,
                     evidence=evidence)]
    if count == 0:
        info = TramerInfo(declared_none=True)
        return [Fact(field=FactField.TRAMER.value, value=info.to_jsonable(), source=FactSource.CORPORATE_JSON,
                     evidence=evidence)]
    if count:
        # Observed: 4 claims with hasartutari "0"/null -> the amount is unknown, not zero.
        return [Fact(field=FactField.NOTE.value, value=f"Renew: {count} hasar kaydı var, tutarı belirtilmemiş",
                     source=FactSource.CORPORATE_JSON, evidence=evidence)]
    return []


def _purchase_facts(car: Mapping[str, Any]) -> list[Fact]:
    """``alissekli`` (how the dealer bought the car): ex-rental is a flag, never a reject (U1/D8)."""
    text = clean(car.get("alissekli"))
    if not text:
        return []
    folded = fold(text)
    evidence = f"Renew alış şekli: {text}"
    if _RENTAL_RE.search(folded):
        return [Fact(field=FactField.FLEET_RENTAL.value, value=True, source=FactSource.CORPORATE_JSON,
                     evidence=evidence)]
    if "ihale" in folded:
        note = "Renew: bayi aracı ihaleden almış; ağır hasar/pert kaydı sorulmalı."
        return [Fact(field=FactField.NOTE.value, value=note, source=FactSource.CORPORATE_JSON, evidence=evidence)]
    return []


def _photo_urls(car: Mapping[str, Any]) -> list[str]:
    """Main photo (``photo``) first, then the list-row / detail ``photos`` and ``photosv2`` (large
    image of each); at most 8 (``photos.photo_list``)."""
    found: list[object] = [car.get("photo"), car.get("listimage")]
    raw_photos = car.get("photos") if isinstance(car.get("photos"), list) else []
    found.extend(p for p in raw_photos if isinstance(p, str))
    for item in car.get("photosv2") if isinstance(car.get("photosv2"), list) else []:
        if isinstance(item, Mapping):
            found.append(clean(item.get("aracdetaybuyuk")) or clean(item.get("listemobil")))
    return photo_list(found, base=BASE_URL)


def to_raw_listing(data: dict[str, Any], url: str) -> RawListing | None:
    """Map the Renew car JSON to a RawListing (+ tramer/damage facts, source corporate_json)."""
    car = flatten_car(data)
    listing_id = clean(car.get("id"))
    make = clean(car.get("marka"))
    if not listing_id or not make:
        return None
    facts = _tramer_facts(car)
    for key, label in (("rehin", "rehinli"), ("haciz", "hacizli")):
        if to_bool(car.get(key)):
            facts.append(Fact(field=FactField.LEGAL.value, value=f"{label} (Renew kaydı)",
                              source=FactSource.CORPORATE_JSON, evidence=f"Renew: {key}={car.get(key)}"))
    report_url = clean(car.get("ekspertizdosya"))
    if report_url:
        facts.append(Fact(field=FactField.EKSPERTIZ.value, value=EkspertizInfo(present=True).to_jsonable(),
                          source=FactSource.CORPORATE_JSON, evidence=report_url))
    damage, notes = eksper_damage(car)
    facts.extend(Fact(field=FactField.NOTE.value, value=note, source=FactSource.CORPORATE_JSON,
                      evidence="Renew eksper kodları") for note in notes)
    facts.extend(_purchase_facts(car))
    warranty_months = to_int(car.get("satisgarantisuresi"))
    fields = {
        "make": make,
        "model": car.get("model"),
        "version": car.get("versiyon"),
        "year": car.get("modelyili"),
        "km": car.get("km"),
        "gearbox": car.get("vites"),
        "fuel": car.get("yakit"),
        "body": car.get("kasatipi"),
        "color": car.get("renk"),
        "city": car.get("sehir"),
        "district": car.get("ilce"),
        "plate": car.get("plaka"),
        "engine_power": car.get("beygir"),
        "engine_volume": car.get("silindir"),
        "seller": "Renew (yetkili satıcı)",
        "warranty": f"{warranty_months} ay" if warranty_months else None,
    }
    extra = {
        "ekspertiz_url": report_url,
        "eksper_kodlari": {k: str(car[k]) for k in EKSPER_LABELS if clean(car.get(k)) is not None},
        "vin_mask": mask_vin(car.get("sasi")),
        "dealer": clean(car.get("lokasyon")) if isinstance(car.get("lokasyon"), str) else None,
        "alis_sekli": clean(car.get("alissekli")),
        "noter_tarihi": clean(car.get("notertarihi")),
        "garantili": to_bool(car.get("garantili")),
        "binek_ticari": clean(car.get("binekticari")),
        "fingerprint": car_fingerprint(car),
    }
    title = " ".join(str(v) for v in (make, car.get("model"), car.get("versiyon")) if clean(v))
    return corporate_raw_listing(source=ListingSource.RENEW, listing_id=listing_id, url=url, title=title,
                                 price_tl=parse_money(car.get("satisfiyati")), fields=fields, damage=damage,
                                 facts=facts, extra=extra, photos=_photo_urls(car))


def mask_vin(value: object) -> str | None:
    """Chassis number with its serial part hidden (KVKK): Renew already masks the last 3
    characters; at most the first 11 (maker, model, year, plant) stay visible."""
    text = re.sub(r"\s+", "", clean(value) or "")
    if len(text) < 6:
        return None
    visible = min(11, len(text) - 6)
    return text[:visible] + "*" * (len(text) - visible)


def is_commercial(car: Mapping[str, Any]) -> bool:
    """'Hafif Ticari' / 'Ticari' (light commercial vehicles: not passenger cars)."""
    return "ticari" in fold(clean(car.get("binekticari")) or "")


class RenewSource(CorporateSource):
    name = ListingSource.RENEW
    allowed_domains = ("renewturkiye.com",)
    disallowed_paths = ("/login", "/favorites", "/profile", "/car/compare")  # robots.txt
    extra_document_hosts = ("zugo.live",)  # ekspertizdosya PDFs (cdn.zugo.live)
    photo_hosts = ("gpp.mncdn.com",)  # photo CDN; robots.txt 'Allow: /' (2026-11-30)
    complete_discovery = False  # default: the list is read up to the price ceiling only (no removals)

    def __init__(self, settings: CorporateSourceSection, *, list_pages: int = MAX_LIST_PAGES,
                 list_url: str = LIST_URL, sort: str = SORT_PRICE_ASC,
                 price_ceiling: int | None = DEFAULT_PRICE_CEILING, **kwargs: Any) -> None:
        super().__init__(settings, **kwargs)
        self.list_pages = max(1, list_pages)
        self.list_url = list_url
        self.sort = sort
        self.price_ceiling = price_ceiling
        self._cache: dict[str, dict[str, Any]] = {}
        self.full_pass = False  # this run reads every list page (set by plan_run)
        self._complete = False  # the last discover() reached the last list page

    def plan_run(self, *, initial: bool, last_complete: datetime | None, at: datetime) -> None:
        """Full pass in the initial phase and once a day; otherwise up to the price ceiling."""
        super().plan_run(initial=initial, last_complete=last_complete, at=at)
        self.full_pass = initial or last_complete is None or at - last_complete >= FULL_PASS_INTERVAL

    @property
    def discovery_complete(self) -> bool:
        return self._complete

    def is_detail_url(self, url: str) -> bool:
        parts = urlsplit(url)
        return self.host_allowed(parts.hostname or "") and bool(_DETAIL_PATH.match(parts.path))

    def parse_detail(self, html: str, url: str) -> RawListing | None:
        ctx = parse_remix_context(html)
        if ctx is None:
            return None
        cars = cars_from_context(ctx)
        wanted = str(trailing_number(url) or "")
        car = next((c for c in cars if str(c.get("id")) == wanted), None)
        if car is None and wanted:
            return None
        return to_raw_listing(car or (cars[0] if cars else {}), url)

    def list_page_url(self, page: int) -> str:
        return f"{self.list_url}?sort={self.sort}" + (f"&page={page}" if page > 1 else "")

    def _past_ceiling(self, cars: Sequence[Mapping[str, Any]]) -> bool:
        """Cheapest-first list: once a page reaches above the ceiling, later pages are all above.
        Never during a full pass (it reads every page)."""
        if self.full_pass or self.sort != SORT_PRICE_ASC or self.price_ceiling is None:
            return False
        prices = [p for p in (parse_money(c.get("satisfiyati")) for c in cars) if p]
        return bool(prices) and max(prices) > self.price_ceiling

    async def discover(self, client: httpx.AsyncClient) -> list[SitemapEntry]:
        """Read the list pages (all of them in a full pass, else cheapest-first up to the price
        ceiling); their carList holds every field we need (no detail requests)."""
        self._cache = {}
        self._complete = False
        entries: list[SitemapEntry] = []
        for page in range(1, self.list_pages + 1):
            try:
                html = await self._get_text(client, self.list_page_url(page))
            except httpx.HTTPError as exc:  # a bot challenge (SourceBlockedError) is not caught here
                if page == 1:
                    raise
                # Rate limit / network trouble on a later page: stop paging, keep what was read.
                log.warning("renew: list page %d failed (%s); %d listings read so far are kept",
                            page, type(exc).__name__, len(entries))
                break
            ctx = parse_remix_context(html)
            if ctx is None:
                if page == 1:
                    raise SourceError("Renew sayfa verisi (__remixContext) bulunamadı; site değişmiş olabilir")
                break
            cars = cars_from_context(ctx)
            for car in cars:
                if not clean(car.get("id")):
                    continue
                url = detail_url(car)
                if url not in self._cache:
                    self._cache[url] = car
                    entries.append(SitemapEntry(url=url, fingerprint=car_fingerprint(car)))
            pages = pagination(ctx)
            last_page = pages is not None and pages[0] >= pages[1]
            if last_page:  # every page of the whole list was read: a complete inventory
                self._complete = bool(entries)
            if not cars or last_page or self._past_ceiling(cars):
                break
        return entries

    def prefilter(self, entry: SitemapEntry) -> bool:
        """Skip light commercial vehicles (list data, no request)."""
        car = self._cache.get(entry.url)
        return car is None or not is_commercial(car)

    def has_cached(self, url: str) -> bool:
        return url in self._cache

    async def fetch_outcome(self, client: httpx.AsyncClient, url: str) -> _DetailOutcome:
        car = self._cache.get(url)
        if car is None:
            return await super().fetch_outcome(client, url)
        listing = to_raw_listing(car, url)
        return _DetailOutcome(status="ok" if listing is not None else "skip", listing=listing)
