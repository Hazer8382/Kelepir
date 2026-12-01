"""Toyota Xchange (spec 4.3). Owner: F (inputs).

Diff ``https://www.toyota.com.tr/sitemap-cars.xml``; parse schema.org JSON-LD on
``/ikinci-el/arac-detay.*`` pages (offers.price, mileageFromOdometer, ...). Never touch ``/api/``
or ``/search``.

Observed 2026-11-29 (fixture tests/fixtures/sources/toyota_detail.html): the detail pages carry no
JSON-LD; the server-rendered state sits HTML-escaped in a hidden ``<div id="tor-...-data">`` whose
``vehicle.result`` holds price (``sellingPriceInclVAT``), mileage, plate, masked VIN, version name
(with the gearbox, e.g. 'E-CVT'), registration date, warranty, the ekspertiz document link and
``isPledgedSale``. That object is parsed first; JSON-LD stays as a fallback. The sitemap has a
lastmod per car and a URL slug with year/gearbox/fuel ('...-2019-sedan-otomatik-hibrit-<uuid>'),
so manual cars are skipped without a request. KVKK: the engine number is never copied.

Quirks seen in the full crawl (samples/market/2026-11-29/toyota/notes.md):
- ~4 % of pages come back with JSON-LD only and one without any car data; asked once more they
  were complete, so such a page is requested a second time (``fetch_outcome``);
- the model name may repeat the brand ('Toyota C-HR') and versions may read '2026 Toyota C-HR …
  (5 K)' ('5 K' = doors); 'Corolla' + 'Cross 1.8 …' is a Corolla Cross;
- the engine block can be wrong (a 1.5 Multidrive S Corolla with '1.8 L Hybrid'): for Toyota and
  Lexus the katashiki prefix decides hybrid or not, and the conflict is kept in ``extra``;
- hybrids listed with the fuel 'Basınçlı Doğalgaz' (data error) are taken from the version name;
- dealer cities may be abbreviated ('K.MARAŞ');
- ``vehicleStatus`` other than 'Satışta' (reserved / sold) is kept as a flag.
Photos: ``vehicle.result.images`` in ``sequence`` order (``extra['photos']``, max 8). The page has
no publication date (the sitemap lastmod is a modification date), so ``listing_date`` stays empty.
"""

from __future__ import annotations

import html as htmlmod
import json
import re
from collections.abc import Mapping
from typing import Any
from urllib.parse import unquote, urlsplit

import httpx

from kelepir.core.enums import FactField, FactSource, ListingSource
from kelepir.core.models import EkspertizInfo, Fact, RawListing
from kelepir.sources.base import (
    CorporateSource,
    SitemapEntry,
    SourceError,
    _DetailOutcome,
    corporate_raw_listing,
    fields_from_car_ld,
    find_car_ld,
    ld_offer_price,
    parse_json_ld_blocks,
)
from kelepir.sources.photos import photo_list
from kelepir.sources.textutil import clean, fold, to_int, tr_title

# Katashiki prefixes (notes.md 'Motor bloğu yanlış olabiliyor'): the most reliable hybrid signal.
_HYBRID_KATASHIKI = ("ZWE", "ZYX", "ZVG", "MXPH", "MXPJ", "NHP", "TALH", "UVF")
_NON_HYBRID_KATASHIKI = ("MZEA", "ZRE", "NGX", "MXPB", "NSP", "NDE", "AGL")
_HYBRID_WORDS = re.compile(r"\bhybrid\b|\bhibrit\b|\be-?power\b|\bshvs\b|\b\d{3}h\b|\be:?hev\b", re.IGNORECASE)
_DIESEL_WORDS = re.compile(r"\bd-?4d\b|\bdizel\b|\bdiesel\b|\bd-?cat\b", re.IGNORECASE)
_DOORS_SUFFIX = re.compile(r"\s*\(\s*\d\s*K\s*\)\s*$", re.IGNORECASE)
# Abbreviated dealer cities (folded, letters only) -> province name used in config/cities.yaml.
_CITY_ALIASES = {"kmaras": "Kahramanmaraş", "surfa": "Şanlıurfa", "afyon": "Afyonkarahisar", "icel": "Mersin"}

_DETAIL_PATH = re.compile(
    r"^/ikinci-el/arac-detay\.(?P<slug>.+)-(?P<id>[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})/?$",
    re.IGNORECASE,
)
_DATA_DIV = re.compile(r"<div\b[^>]*\bid=\"([^\"]*-data)\"[^>]*>\s*(\{.*?\})\s*</div>", re.S)


def parse_json_ld(html: str) -> list[dict[str, Any]]:
    """All JSON-LD objects of a page."""
    return parse_json_ld_blocks(html)


def parse_data_divs(html: str) -> list[dict[str, Any]]:
    """Decoded JSON states of hidden ``<div id="...-data">`` elements."""
    out: list[dict[str, Any]] = []
    for _div_id, body in _DATA_DIV.findall(html):
        try:
            data = json.loads(htmlmod.unescape(body))
        except ValueError:
            continue
        if isinstance(data, dict):
            out.append(data)
    return out


def find_vehicle(states: list[dict[str, Any]]) -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
    """(vehicle.result, dealer.dealer) from the page states."""
    for state in states:
        vehicle = state.get("vehicle")
        result = vehicle.get("result") if isinstance(vehicle, Mapping) else None
        if isinstance(result, Mapping) and (result.get("price") or result.get("product")):
            dealer_box = state.get("dealer")
            dealer = dealer_box.get("dealer") if isinstance(dealer_box, Mapping) else None
            return dict(result), dict(dealer) if isinstance(dealer, Mapping) else None
    return None, None


def _desc(value: Any) -> str | None:
    if isinstance(value, Mapping):
        return clean(value.get("description") or value.get("name"))
    return clean(value)


def _quantity(value: Any) -> int | None:
    if isinstance(value, Mapping):
        return to_int(value.get("value"))
    return to_int(value)


def _price(vehicle: Mapping[str, Any]) -> int | None:
    """Selling price incl. VAT; a running promotion price wins when it is lower."""
    promotion = vehicle.get("promotion")
    boxes = [vehicle.get("price"), promotion.get("promotionPrice") if isinstance(promotion, Mapping) else None]
    prices = [amount for box in boxes if isinstance(box, Mapping)
              if (amount := to_int(box.get("sellingPriceInclVAT")))]
    return min(prices) if prices else None


def _drop_leading(words: list[str], name: str | None) -> list[str]:
    """Remove ``name``'s words from the start of ``words`` (folded comparison)."""
    target = [fold(w) for w in (name or "").split()]
    if target and [fold(w) for w in words[: len(target)]] == target:
        return words[len(target):]
    return words


def clean_model(make: str | None, model: str | None) -> str | None:
    """'Toyota C-HR' -> 'C-HR' (the model name repeats the brand on some cars)."""
    if not model:
        return None
    words = _drop_leading(model.split(), make)
    return " ".join(words) or model


def clean_version(version: str | None, make: str | None, model: str | None) -> str | None:
    """'2026 Toyota C-HR 1.8 Hybrid Flame (5 K)' -> '1.8 Hybrid Flame'."""
    if not version:
        return None
    words = _DOORS_SUFFIX.sub("", version).split()
    if words and re.fullmatch(r"(?:19|20)\d\d", words[0]):
        words = words[1:]
    words = _drop_leading(words, make)
    words = _drop_leading(words, model)
    return " ".join(words) or version


def city_name(value: str | None) -> str | None:
    """Dealer city in title case; abbreviations ('K.MARAŞ') -> the province name."""
    if not value:
        return None
    alias = _CITY_ALIASES.get(re.sub(r"[^a-z]", "", fold(value)))
    return alias or tr_title(value)


def katashiki_hybrid(katashiki: str | None) -> bool | None:
    """True / False from a Toyota-Lexus katashiki prefix, None when the prefix is not known."""
    code = (katashiki or "").strip().upper()
    if code.startswith(_HYBRID_KATASHIKI):
        return True
    if code.startswith(_NON_HYBRID_KATASHIKI):
        return False
    return None


def resolve_fuel(fuel: str | None, *, make: str | None, katashiki: str | None, version: str | None
                 ) -> tuple[str | None, str | None]:
    """(fuel, conflict note): katashiki beats a wrong engine block for Toyota/Lexus; a hybrid listed
    as 'Basınçlı Doğalgaz' (CNG) is corrected from its version name."""
    folded = fold(fuel or "")
    fuel_hybrid = "hibrit" in folded or "hybrid" in folded
    if fold(make or "") in ("toyota", "lexus"):
        hybrid = katashiki_hybrid(katashiki)
        if hybrid is not None and fuel and hybrid != fuel_hybrid:
            note = f"yakıt alanı '{fuel}', katashiki {katashiki} {'hibrit' if hybrid else 'hibrit değil'}"
            if hybrid:
                return "Hibrit Benzin", note
            return ("Dizel" if _DIESEL_WORDS.search(version or "") else "Benzin"), note
    if "dogalgaz" in folded and _HYBRID_WORDS.search(version or ""):
        return "Hibrit Benzin", f"yakıt alanı '{fuel}', sürüm adı hibrit"
    return fuel, None


def _status_flags(status: str | None) -> tuple[bool, bool]:
    """(reserved, sold) from ``vehicleStatus.description`` ('Satışta' = neither)."""
    folded = fold(status or "")
    return bool(re.search(r"rezerv|opsiyon", folded)), bool(re.search(r"\bsatildi\b|\bsatilmis\b", folded))


def _report_url(vehicle: Mapping[str, Any]) -> str | None:
    """URL of the 'DAMAGE_HISTORY' (ekspertiz) document, if listed."""
    documents = vehicle.get("documents") if isinstance(vehicle.get("documents"), list) else []
    for document in documents:
        if not isinstance(document, Mapping) or not (url := clean(document.get("url"))):
            continue
        label = document.get("label")
        code = label.get("code") if isinstance(label, Mapping) else label
        if "DAMAGE" in str(code or "").upper():
            return url
    return None


def vehicle_to_raw_listing(vehicle: Mapping[str, Any], url: str, *, dealer: Mapping[str, Any] | None = None
                           ) -> RawListing | None:
    """Map Toyota's ``vehicle.result`` to a RawListing."""
    product = vehicle.get("product") if isinstance(vehicle.get("product"), Mapping) else {}
    match = _DETAIL_PATH.match(urlsplit(url).path)
    listing_id = clean(vehicle.get("id")) or (match.group("id").lower() if match else None)
    make = _desc(product.get("brand"))
    if not listing_id or not make:
        return None
    engine = product.get("engine") if isinstance(product.get("engine"), Mapping) else {}
    transmission = product.get("transmission") if isinstance(product.get("transmission"), Mapping) else {}
    history = vehicle.get("history") if isinstance(vehicle.get("history"), Mapping) else {}
    address = dealer.get("address") if dealer and isinstance(dealer.get("address"), Mapping) else {}
    registration = clean(history.get("registrationDate"))
    katashiki = product.get("katashiki") if isinstance(product.get("katashiki"), Mapping) else {}
    model = clean_model(make, _desc(product.get("model")))
    version = clean_version(clean(product.get("versionName")), make, model)
    if model and version and fold(model) == "corolla" and fold(version).startswith("cross "):
        model, version = "Corolla Cross", version.split(" ", 1)[1]
    fuel, fuel_conflict = resolve_fuel(
        clean(engine.get("displayFuelType")) or _desc(engine.get("marketingFuelType")) or _desc(engine.get("fuelType")),
        make=make, katashiki=clean(katashiki.get("fullKatashiki")), version=version)
    power = _quantity(engine.get("powerOutputHorsepower"))
    displacement = _quantity(engine.get("displacement"))
    city = clean(address.get("city"))
    fields = {
        "make": make,
        "model": model,
        "version": version,
        "year": clean(product.get("modelYear")),
        "first_reg_year": registration[:4] if registration and registration[:4].isdigit() else None,
        "km": _quantity(vehicle.get("mileage")),
        "gearbox": clean(transmission.get("name")) or _desc(transmission.get("transmissionType")),
        "fuel": fuel,
        "body": clean(product.get("bodyType")),
        "color": clean(vehicle.get("exteriorColour")),
        "plate": clean(vehicle.get("licensePlate")),
        "city": city_name(city),
        "engine_power": f"{power} hp" if power else None,
        "engine_volume": f"{displacement} cc" if displacement else None,
        "warranty": _desc(vehicle.get("warranty")),
        "seller": "Toyota Plaza (Xchange by Toyota)",
    }
    facts: list[Fact] = []
    report_url = _report_url(vehicle)
    if report_url:
        facts.append(Fact(field=FactField.EKSPERTIZ.value, value=EkspertizInfo(present=True).to_jsonable(),
                          source=FactSource.CORPORATE_JSON, evidence=report_url))
    if vehicle.get("isPledgedSale") is True:
        facts.append(Fact(field=FactField.LEGAL.value, value="rehinli satış (Toyota kaydı)",
                          source=FactSource.CORPORATE_JSON, evidence="Toyota: isPledgedSale=true"))
    photos = vehicle_photos(vehicle)
    gearbox_type = transmission.get("transmissionType") if isinstance(transmission.get("transmissionType"),
                                                                       Mapping) else {}
    status = _desc(vehicle.get("vehicleStatus"))
    reserved, sold = _status_flags(status)
    extra = {
        "ekspertiz_url": report_url,
        "vin_mask": _mask_vin(vehicle.get("vin")),
        "dealer": clean(dealer.get("name")) if dealer else None,
        "status": status,
        # Always written (the stored extra is merged): 'Satışta' clears an earlier reservation.
        "reserved": reserved,
        "sold": sold,
        "program": _desc(vehicle.get("ucProgram")),
        "katashiki": clean(katashiki.get("fullKatashiki")),
        "gearbox_code": clean(gearbox_type.get("code")),  # 'AT' (Toyota's own class, still verify by version)
        "hybrid": engine.get("hybrid") if isinstance(engine.get("hybrid"), bool) else None,
        "data_conflict": fuel_conflict,
        "next_inspection": clean(vehicle.get("nextInspectionDate")),
    }
    title = " ".join(v for v in (make, fields["model"], fields["version"]) if v)
    return corporate_raw_listing(source=ListingSource.TOYOTA, listing_id=listing_id, url=url, title=title,
                                 price_tl=_price(vehicle), fields=fields, facts=facts, extra=extra, photos=photos)


def vehicle_photos(vehicle: Mapping[str, Any]) -> list[str]:
    """``vehicle.result.images`` in ``sequence`` order ('//used-car-publisher...' -> https), max 8."""
    images = [image for image in vehicle.get("images") or [] if isinstance(image, Mapping)] \
        if isinstance(vehicle.get("images"), list) else []
    ordered = sorted(enumerate(images), key=lambda item: (to_int(item[1].get("sequence")) or 10_000 + item[0]))
    return photo_list((clean(image.get("url")) for _index, image in ordered), base="https://www.toyota.com.tr")


def _mask_vin(value: object) -> str | None:
    """VIN with its serial part hidden (Toyota's state already masks it): at most 11 visible."""
    text = re.sub(r"\s+", "", clean(value) or "")
    if len(text) < 6:
        return None
    visible = min(11, len(text) - 6)
    return text[:visible] + "*" * (len(text) - visible)


def ld_to_raw_listing(obj: Mapping[str, Any], url: str) -> RawListing | None:
    """Fallback: schema.org Car JSON-LD -> RawListing (an incomplete page: no plate, report link,
    status; marked ``eksik_sayfa`` so the page is asked once more)."""
    match = _DETAIL_PATH.match(urlsplit(url).path)
    fields = fields_from_car_ld(obj)
    if not match or not fields.get("make"):
        return None
    fields["seller"] = "Toyota Plaza (Xchange by Toyota)"
    if fields.get("model"):
        fields["model"] = clean_model(fields.get("make"), fields["model"]) or fields["model"]
    images = obj.get("image")
    photos = photo_list(images if isinstance(images, list) else [images], base="https://www.toyota.com.tr")
    return corporate_raw_listing(source=ListingSource.TOYOTA, listing_id=match.group("id").lower(), url=url,
                                 title=clean(obj.get("name")), price_tl=ld_offer_price(obj), fields=fields,
                                 extra={"eksik_sayfa": True}, photos=photos)


class ToyotaSource(CorporateSource):
    name = ListingSource.TOYOTA
    allowed_domains = ("toyota.com.tr",)
    disallowed_paths = ("/api/", "/search")  # robots.txt (verify_arabam_and_others.json)
    photo_hosts = ("used-car-publisher.toyota-europe.com",)  # photo CDN; robots.txt 4xx = no rules (2026-11-30)

    def is_detail_url(self, url: str) -> bool:
        parts = urlsplit(url)
        host = (parts.hostname or "").lower()
        return host in ("www.toyota.com.tr", "toyota.com.tr") and bool(_DETAIL_PATH.match(parts.path))

    def prefilter(self, entry: SitemapEntry) -> bool:
        """Skip cars whose URL slug says manual gearbox (they fail F3 anyway)."""
        match = _DETAIL_PATH.match(urlsplit(entry.url).path)
        words = fold(unquote(match.group("slug"))).split("-") if match else []
        return "manuel" not in words

    def parse_detail(self, html: str, url: str) -> RawListing | None:
        vehicle, dealer = find_vehicle(parse_data_divs(html))
        if vehicle is not None:
            return vehicle_to_raw_listing(vehicle, url, dealer=dealer)
        car = find_car_ld(parse_json_ld(html))
        return ld_to_raw_listing(car, url) if car else None

    async def fetch_outcome(self, client: httpx.AsyncClient, url: str) -> _DetailOutcome:
        """A page that came back without the vehicle state (JSON-LD only, or no car data at all)
        is requested once more: in the 2026-11-29 crawl such pages were complete the second time.

        Still incomplete after that (seen live 2026-11-30): the JSON-LD listing is delivered but
        the URL stays in the backlog (``retry``), and a page without any car data raises, so the
        next run asks again instead of marking the car processed and never reading it."""
        outcome = await self._fetch(client, url)
        incomplete = outcome.status == "skip" or (
            outcome.listing is not None and bool(outcome.listing.extra.get("eksik_sayfa")))
        if not incomplete:
            return outcome
        second = await self._fetch(client, url)
        if second.status == "gone" or (second.listing is not None and not second.listing.extra.get("eksik_sayfa")):
            return second
        partial = outcome if outcome.listing is not None else second
        if partial.listing is None:
            raise SourceError(f"{self.name.value}: ilan sayfası araç verisi olmadan geldi; sonraki taramada "
                              "yeniden denenecek")
        return partial.model_copy(update={"retry": True})
