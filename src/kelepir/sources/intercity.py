"""Intercity 2.El (intercity2.com): the company's own ex-rental / ex-lease fleet. Owner: F (inputs).

docs/research/more_sources.json (``sources[intercity2]``, verified 2026-11-29; fixtures in
tests/fixtures/sources/new/): robots.txt holds only the Cloudflare content-signal comment (no
rules, no ai-input restriction). The public JSON search
``/api/search/?fiyatMin=..&fiyatMax=..&siralama=fiyat-artan&sayfa=N`` (15 rows per page,
``total_page``) lists the price band; ``/api/detail/?no=`` adds ``ekspertiz`` with 13 parts
(original / painted / local / changed / damaged / crushed). Every number is a string. The
user-facing page ``/arac/{no}/{slug}`` is an HTML shell that loads the same API: it is the listing
URL, but only the API is ever requested. A detail answer without data for a car that today's search
still lists keeps the search row (no ekspertiz, plus a note); for any other number it means sold.

Tramer is free text in ``ek_bilgiler``: 'HASAR KAYDI: YOK' / 'BULUNMUYOR' (declared none),
'HASAR KAYDI 0 TL' + 'KZ1: 18/03/2024 Carpma' (total 0, claim without amount noted),
'HASAR KAYDI: 37.984 TL', 'HASAR KAYDI: ÇARPMA 2 ADET' (count only -> unknown), '... SORGULAMA
YAPILMADI' (unknown). 'Düz' = manual. Every car is the company's fleet, so a ``fleet_rental`` fact
is set (config/rules.yaml decides its weight; F1 by default).
``ek_bilgiler`` without the contact block is the listing's ``description`` (the keyword engine
scans it). Photos (checked live 2026-11-30 in the page's own script: ``storeUrl +
'arac-resimleri/' + name.replace('_original', '_big')``): the search row's ``resim`` (front view)
first, then the detail's ``resimler``.
KVKK: everything from 'SATIŞ DEPARTMANI' on (staff names + mobiles) and any other line holding a
phone number, ``motor_no``, ``satici_telefonu``, ``satici_adi`` / ``satici_adresi`` are never copied;
``sasi_no`` keeps only its last 3 characters and the plate only its normalised form. The photo file
names start with the plate (research note); the plate is stored anyway (de-duplication), so the
user's request for photos (2026-11-30) adds no new personal data -- the photos show the car only.

U33 (2026-12-02, ``sources.intercity.makes``): with makes set the price band is not sent; for each
make the search ``?marka=<slug>&siralama=fiyat-artan&sayfa=N`` is read up to ``total_page`` (at most
:data:`MAX_PAGES_ALL`). The slug is the ``url`` value of the site's own ``/api/filter/`` brand list
('toyota', 'land-rover'; checked live 2026-12-02: ``marka=toyota`` -> 4 rows, ``marka=TOYOTA`` -> 0).
Rows of other makes are dropped client-side too (never stored). Every page of every make read =
a complete view of those makes, so a car that disappears from it was sold/removed
(:attr:`IntercitySource.discovery_complete`, :meth:`IntercitySource.in_discovery_scope`).
``yakit_turu`` 'Bel' / 'Del' (filter list: benzin-elektrik / dizel-elektrik) map to hybrid labels.
"""

from __future__ import annotations

import json
import re
from collections.abc import Mapping, Sequence
from typing import Any
from urllib.parse import parse_qsl, urlencode, urlsplit

import httpx

from kelepir.config.settings import CorporateSourceSection, make_key
from kelepir.core.enums import FactField, FactSource, ListingSource
from kelepir.core.hashing import short_hash
from kelepir.core.models import Fact, RawListing, TramerInfo, canonical_json
from kelepir.sources.base import CorporateSource, SitemapEntry, SourceError, _DetailOutcome, corporate_raw_listing
from kelepir.sources.fieldmap import (
    PartMark,
    cut_contact_block,
    dedupe_key,
    display_title,
    drop_phone_lines,
    fuel_label,
    gearbox_label,
    mask_vin,
    merge_damage,
    parse_kz_items,
    parse_tl,
    part_from_text,
    plate_key,
    tramer_from_items,
)
from kelepir.sources.photos import photo_list
from kelepir.sources.textutil import clean, fold, tr_lower

SOURCE_LABEL = "Intercity 2.El"
BASE_URL = "https://intercity2.com"
SEARCH_PATH = "/api/search/"
DETAIL_API_PATH = "/api/detail/"
FILTER_PATH = "/api/filter/"  # the site's brand list (U33: checked only when a make's search is empty)
PHOTO_BASE = f"{BASE_URL}/arac-resimleri/"
_PHOTO_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]*\.(?:jpe?g|png|webp)$", re.IGNORECASE)
DEFAULT_PRICE_MIN = 500_000  # settings.price.band_min (the registry passes the live band)
DEFAULT_PRICE_MAX = 2_000_000
MAX_PAGES = 6  # 15 rows per page; the band held 27 cars (2 pages) on 2026-11-29
# U33: the whole stock of the chosen makes (the full stock was 246 cars = 17 pages on 2026-12-02).
MAX_PAGES_ALL = 25
SORT = "fiyat-artan"  # 'akilli' mixes showcase cars into page 1 (research caveat)
_HOSTS = ("intercity2.com", "www.intercity2.com")
_LISTING_PATH = re.compile(r"^/arac/(?P<no>\d+)(?:/(?P<slug>[^/?#]*))?/?$")
_SEARCH_KEYS = frozenset({"fiyatMin", "fiyatMax", "marka", "siralama", "sayfa"})
# yakit_turu codes of the site's filter list (2026-12-02): 'Bel' benzin-elektrik, 'Del' dizel-elektrik.
_FUEL_CODES: dict[str, str] = {"bel": "Hibrit (Benzin)", "del": "Hibrit (Dizel)"}
_PARTS = ("on_tampon", "kaput", "tavan", "bagaj", "arka_tampon", "sol_on_camurluk", "sag_on_camurluk",
          "sol_arka_camurluk", "sag_arka_camurluk", "sol_on_kapi", "sag_on_kapi", "sol_arka_kapi", "sag_arka_kapi")
# Status codes -> the site's own labels (from the detail page JS, docs/research/more_sources.json).
STATUS_LABELS: dict[str, str] = {
    "original": "Orijinal", "painted": "Boyalı", "local": "Lokal Boyalı", "changed": "Değişmiş",
    "damaged": "Hasarlı", "crushed": "Ezik Parça",
}
_HEADER_AMOUNT = re.compile(r"(\d{1,3}(?:\.\d{3})+|\d+)(?:,\d{1,2})?\s*(?:tl|₺)")
_NONE_RE = re.compile(r"\b(?:yok|yoktur|bulunmuyor|bulunmamaktadir)\b")
_COUNT_RE = re.compile(r"(\d+)\s*adet", re.IGNORECASE)
_HEADER_PREFIX = re.compile(r"^.*?(?:hasar\s*kayd[ıiİI]|tramer(?:\s*kayd[ıiİI])?)\s*[:=]?\s*", re.IGNORECASE)
_VERSION_KEYS = ("tahmini_satis_fiyati", "km", "model", "model_yili", "sanziman", "yakit_turu")


def listing_slug(row: Mapping[str, Any]) -> str:
    """The site's slug: 'FIAT' + 'EGEA SEDAN EASY 1.6 M.JET 130 DCT' -> 'fiat-egea-sedan-easy-1-6-m-jet-130-dct'."""
    words = f"{row.get('marka') or ''} {row.get('model') or ''}"
    return re.sub(r"[^a-z0-9]+", "-", fold(words)).strip("-") or "arac"


def listing_url(row: Mapping[str, Any]) -> str:
    return f"{BASE_URL}/arac/{row.get('no')}/{listing_slug(row)}"


def listing_no(url: str) -> str | None:
    """'https://intercity2.com/arac/204808/fiat-egea-...' -> '204808'."""
    parts = urlsplit(url)
    if (parts.hostname or "").lower() not in _HOSTS:
        return None
    match = _LISTING_PATH.match(parts.path)
    return match.group("no") if match else None


def row_fingerprint(row: Mapping[str, Any]) -> str:
    """Version marker of the fields that matter (price, km, tramer note); staff lines excluded."""
    data = {key: row.get(key) for key in _VERSION_KEYS}
    data["ek_bilgiler"] = clean(cut_contact_block(str(row.get("ek_bilgiler") or "")))
    return "fp:" + short_hash(canonical_json(data), length=12)


def clean_note(text: object) -> str | None:
    """``ek_bilgiler`` without the contact block and without any line holding a phone number (KVKK:
    a staff name sits on the same line as the number)."""
    body = drop_phone_lines(cut_contact_block(str(text))) if text else None
    if not body:
        return None
    lines = [clean(line) for line in body.splitlines()]
    return "\n".join(line for line in lines if line) or None


def _is_tramer_header(line: str) -> bool:
    """'HASAR KAYDI: ...' / 'TRAMER KAYDI YOK' -- but not 'AĞIR HASAR KAYDI YOK' (heavy damage, F4)."""
    folded = fold(line)
    return ("hasar kayd" in folded or "tramer" in folded) and "agir hasar" not in folded


def parse_tramer_text(text: str | None) -> tuple[TramerInfo | None, list[str]]:
    """TramerInfo + Turkish notes from ``ek_bilgiler`` (contact block already irrelevant)."""
    body = cut_contact_block(text or "") or ""
    items = parse_kz_items(body)
    lines = [line for line in (clean(raw) for raw in body.splitlines()) if line]
    index = next((i for i, line in enumerate(lines) if _is_tramer_header(line)), None)
    if index is None:
        return tramer_from_items(items)
    header_text = lines[index]
    rest = _HEADER_PREFIX.sub("", header_text)  # text after 'HASAR KAYDI:' in its own spelling
    if not rest.strip(" :;.-") and index + 1 < len(lines) and not parse_kz_items(lines[index + 1]):
        rest = lines[index + 1]  # 'HASAR KAYDI:' with its value on the next line
    folded = fold(f"{header_text} {rest}")
    after = fold(rest)
    if "sorgulama yapilma" in folded or ("sorgu" in folded and "yapilmadi" in folded):
        notes = [f"'{header_text}': güncel tramer sorgusu yapılmamış, tutar bilinmiyor"]
        return None, notes + tramer_from_items(items)[1]
    amount = _HEADER_AMOUNT.search(after)
    if amount:
        return tramer_from_items(items, total_tl=parse_tl(amount.group(0)))
    if _NONE_RE.search(after):
        if items:
            info, notes = tramer_from_items(items)
            return info, [f"'{header_text}' yazıyor ama kayıt satırları var", *notes]
        return TramerInfo(declared_none=True), []
    count = _COUNT_RE.search(rest)
    if count:
        kind = clean(tr_lower(rest[: count.start()]).strip(" :;,.-")) or "kayıt"
        notes = [f"{count.group(1)} hasar kaydı ({kind}) var, tutarı belirtilmemiş"]
        return None, notes + tramer_from_items(items)[1]
    if items:  # a header without a value ('TRAMER KAYITLARI:'): the claim lines decide
        return tramer_from_items(items)
    return None, [f"tramer notu anlaşılamadı: '{header_text}'"]


def _split_model(row: Mapping[str, Any]) -> tuple[str | None, str | None]:
    """('EGEA', 'SEDAN EASY 1.6 M.JET 130 DCT') from model 'EGEA SEDAN ...' and model_filtre 'EGEA'."""
    full = clean(row.get("model"))
    family = clean(row.get("model_filtre"))
    if full and family and full.upper().startswith(family.upper()):
        return full[: len(family)], clean(full[len(family):])
    return family or full, full if family else None


def photo_urls(data: Mapping[str, Any]) -> list[str]:
    """'34ABC123_on_<hash>_original.jpg' -> 'https://intercity2.com/arac-resimleri/..._big.jpg'
    (``resim`` first, then ``resimler``; plain file names only)."""
    names: list[object] = [data.get("resim")]
    if isinstance(data.get("resimler"), list):
        names.extend(data["resimler"])
    urls = []
    for name in names:
        text = clean(name)
        if text and _PHOTO_NAME_RE.match(text):
            urls.append(PHOTO_BASE + text.replace("_original", "_big"))
    return photo_list(urls)


def damage_marks(ekspertiz: Mapping[str, Any]) -> list[PartMark]:
    marks: list[PartMark] = []
    for key in _PARTS:
        code = clean(ekspertiz.get(key))
        if code is None:
            continue
        label = STATUS_LABELS.get(code.lower(), code)
        part = part_from_text(key)
        marks.append(PartMark(part=part, part_text=part.label_tr if part else key, status_text=label))
    return marks


def to_raw_listing(data: Mapping[str, Any], url: str | None = None) -> RawListing | None:
    """Map an Intercity row / detail JSON to a RawListing (None without number or make)."""
    no = clean(data.get("no"))
    make_raw = clean(data.get("marka"))
    if not no or not make_raw:
        return None
    url = url or listing_url(data)
    make = display_title(make_raw)
    model, version = _split_model(data)
    km = parse_tl(data.get("km"))
    currency = (clean(data.get("tahmini_satis_para_kodu")) or "TL").upper()
    price = parse_tl(data.get("tahmini_satis_fiyati")) if currency in ("TL", "TRY") else None
    plate = plate_key(clean(data.get("plaka")))
    year = clean(data.get("model_yili"))
    raw_gearbox = clean(data.get("sanziman"))
    gearbox = gearbox_label(raw_gearbox, version)
    raw_fuel = clean(data.get("yakit_turu"))
    fuel = fuel_label(_FUEL_CODES.get(fold(raw_fuel).strip(), raw_fuel) if raw_fuel else None)
    note_text = clean_note(data.get("ek_bilgiler"))
    tramer, tramer_notes = parse_tramer_text(str(data.get("ek_bilgiler") or ""))
    facts: list[Fact] = [Fact(field=FactField.FLEET_RENTAL.value, value=True, source=FactSource.CORPORATE_JSON,
                              evidence=f"{SOURCE_LABEL}: şirketin kendi kiralık/filo aracı (kaynak tanımı)")]
    if tramer is not None:
        facts.append(Fact(field=FactField.TRAMER.value, value=tramer.to_jsonable(), source=FactSource.CORPORATE_JSON,
                          evidence=f"{SOURCE_LABEL} ek bilgiler: {(note_text or '')[:200]}"))
    ekspertiz = data.get("ekspertiz") if isinstance(data.get("ekspertiz"), Mapping) else {}
    damage, damage_notes = merge_damage(damage_marks(ekspertiz), source_label=SOURCE_LABEL)
    notes = [*(f"{SOURCE_LABEL} tramer: {n}" for n in tramer_notes), *damage_notes]
    facts.extend(Fact(field=FactField.NOTE.value, value=note, source=FactSource.CORPORATE_JSON,
                      evidence=f"{SOURCE_LABEL} ilan verisi") for note in notes)
    power, volume = parse_tl(data.get("motor_gucu")), parse_tl(data.get("motor_hacmi"))
    color, city = clean(data.get("renk")), clean(data.get("bolge"))
    fields = {
        "make": make,
        "model": model,
        "version": version,
        "year": year,
        "km": str(km) if km is not None else None,
        "gearbox": gearbox,
        "fuel": fuel,
        "color": display_title(color),
        "city": display_title(city),
        "plate": plate,
        "engine_power": f"{power} kW" if power else None,
        "engine_volume": f"{volume} cc" if volume else None,
        "seller": f"{SOURCE_LABEL} (kiralık/filo çıkışı, kurumsal)",
    }
    extra = {
        "vin_mask": mask_vin(clean(data.get("sasi_no"))),
        "kasko_degeri_tl": parse_tl(data.get("kasko_degeri")),
        "mtv_tl": parse_tl(data.get("donemlik_mtv_tutari")),
        "lokasyon": clean(data.get("arac_lokasyonu")),
        "ekspertiz_kodlari": {k: str(v) for k, v in ekspertiz.items() if k in _PARTS and clean(v)} or None,
        "gearbox_label": raw_gearbox if raw_gearbox and raw_gearbox != gearbox else None,
        "dedupe_key": dedupe_key(plate=plate, make=make, model=model, year=year, km=km, price=price),
        "fingerprint": row_fingerprint(data),
    }
    title = " ".join(v for v in (make, clean(data.get("model"))) if v)
    return corporate_raw_listing(source=ListingSource.INTERCITY, listing_id=no, url=url, title=title,
                                 price_tl=price or None, fields=fields, damage=damage, facts=facts, extra=extra,
                                 description=note_text, photos=photo_urls(data))


def parse_json(text: str) -> Any:
    try:
        return json.loads(text)
    except ValueError:
        return None


def make_slug(make: str | None) -> str:
    """The site's brand slug ('Toyota' -> 'toyota', 'Land Rover' -> 'land-rover'), as ``listing_slug``."""
    return re.sub(r"[^a-z0-9]+", "-", fold(make or "")).strip("-")


class IntercitySource(CorporateSource):
    """intercity2.com: JSON search (the F2 band, or with ``makes`` the whole stock of those makes) +
    JSON detail per new/changed car."""

    name = ListingSource.INTERCITY
    allowed_domains = ("intercity2.com",)
    photo_hosts = ("intercity2.com",)  # '/arac-resimleri/...' (pages: API only; robots.txt has no rules)
    complete_discovery = False  # the price band: a filtered view, leaving the band is not 'sold'

    def __init__(self, settings: CorporateSourceSection, *, price_min: int = DEFAULT_PRICE_MIN,
                 price_max: int = DEFAULT_PRICE_MAX, max_pages: int = MAX_PAGES,
                 makes: Sequence[str] | None = None, max_pages_all: int = MAX_PAGES_ALL, **kwargs: Any) -> None:
        super().__init__(settings, **kwargs)
        self.price_min = price_min
        self.price_max = price_max
        self.max_pages = max(1, max_pages)
        self.max_pages_all = max(1, max_pages_all)
        chosen = makes if makes is not None else getattr(settings, "makes", None) or ()
        # U33: makes with a usable slug, one per slug ('toyota' = 'TOYOTA'), in the given order
        unique: dict[str, str] = {}
        for make in (clean(x) for x in chosen):
            if make and make_slug(make):
                unique.setdefault(make_slug(make), make)
        self.makes: list[str] = list(unique.values())
        self._rows: dict[str, dict[str, Any]] = {}
        self._complete = False

    # ------------------------------------------------------------------ URLs

    def search_url(self, page: int, make: str | None = None) -> str:
        """The price-band search, or (``make``) every car of that make (U33: no price band)."""
        base = self.settings.sitemap_url.split("?", 1)[0] or f"{BASE_URL}{SEARCH_PATH}"
        if make:
            query = urlencode({"marka": make_slug(make), "siralama": SORT, "sayfa": page})
        else:
            query = urlencode({"fiyatMin": self.price_min, "fiyatMax": self.price_max, "siralama": SORT,
                               "sayfa": page})
        return f"{base}?{query}"

    def wants_row(self, row: Mapping[str, Any]) -> bool:
        """With ``makes`` only rows of those makes (other makes are never stored)."""
        if not self.makes:
            return True
        return make_key(clean(row.get("marka"))) in {make_key(m) for m in self.makes}

    @property
    def discovery_complete(self) -> bool:
        """U33: every page of every chosen make was read (the price band is never complete)."""
        return bool(self.makes) and self._complete

    def in_discovery_scope(self, url: str) -> bool:
        """With ``makes``: a listing URL whose slug starts with a chosen make ('/arac/1/toyota-...');
        only those can be 'removed' from the complete view (other makes stored earlier stay as they are)."""
        if not self.makes:
            return True
        match = _LISTING_PATH.match(urlsplit(url).path)
        slug = (match.group("slug") or "") if match else ""
        return any(slug == s or slug.startswith(s + "-") for s in (make_slug(m) for m in self.makes))

    def detail_api_url(self, no: str) -> str:
        return f"{BASE_URL}{DETAIL_API_PATH}?{urlencode({'no': no})}"

    def is_detail_url(self, url: str) -> bool:
        return listing_no(url) is not None

    def is_allowed_url(self, url: str, *, documents: bool = False) -> bool:
        """Only the search and detail API endpoints, with known parameters (hard-coded allowlist)."""
        if documents or not super().is_allowed_url(url):
            return False
        parts = urlsplit(url)
        if (parts.hostname or "").lower() not in _HOSTS or parts.fragment:
            return False
        query = parse_qsl(parts.query, keep_blank_values=True)
        if parts.path == SEARCH_PATH:
            return bool(query) and {key for key, _ in query} <= _SEARCH_KEYS
        if parts.path == DETAIL_API_PATH:
            return len(query) == 1 and query[0][0] == "no" and query[0][1].isdigit()
        if parts.path == FILTER_PATH:
            return not query and bool(self.makes)  # U33 only, without parameters
        return False

    # ------------------------------------------------------------------ requests

    async def _get_json(self, client: httpx.AsyncClient, url: str) -> Any:
        data = parse_json(await self._get_text(client, url))
        if data is None:
            raise SourceError(f"{self.name.value}: yanıt JSON değil (site değişmiş olabilir): {url}")
        return data

    async def discover(self, client: httpx.AsyncClient) -> list[SitemapEntry]:
        """Read every page of the price-filtered search (cheapest first); with ``makes`` every page
        of each make's search instead (U33)."""
        self._rows = {}
        self._complete = False
        entries: list[SitemapEntry] = []
        if not self.makes:
            await self._read_search(client, None, self.max_pages, entries)
            return entries
        complete = True
        empty: list[str] = []
        for make in self.makes:
            before = len(entries)
            complete = await self._read_search(client, make, self.max_pages_all, entries) and complete
            if len(entries) == before:
                empty.append(make)
        if empty:
            # No car of a chosen make: believed only when the site's own brand list agrees (a renamed
            # parameter must not make every stored car look sold).
            listed = await self._brand_counts(client)
            wrong = [m for m in empty if listed.get(make_slug(m), 0) > 0]
            if wrong:
                raise SourceError(f"{self.name.value}: '{', '.join(wrong)}' araması boş geldi ama sitenin marka "
                                  "listesinde araç var (site değişmiş olabilir); kayıtlar korunuyor")
        self._complete = complete
        return entries

    @property
    def empty_discovery_ok(self) -> bool:
        """U33: no car of the chosen makes is a valid (complete) answer once the brand list agreed."""
        return self.discovery_complete

    async def _brand_counts(self, client: httpx.AsyncClient) -> dict[str, int]:
        """{brand slug: cars} from ``/api/filter/`` (the site's own brand list)."""
        data = await self._get_json(client, f"{BASE_URL}{FILTER_PATH}")
        rows = data.get("results") if isinstance(data, Mapping) else None
        if not isinstance(rows, list):
            raise SourceError(f"{self.name.value}: marka listesi okunamadı (site değişmiş olabilir)")
        counts: dict[str, int] = {}
        for row in rows:
            if isinstance(row, Mapping) and row.get("tip") == "marka":
                slug = clean(row.get("url")) or make_slug(clean(row.get("deger")))
                if slug:
                    counts[slug] = parse_tl(row.get("sayi")) or 0
        return counts

    async def _read_search(self, client: httpx.AsyncClient, make: str | None, max_pages: int,
                           entries: list[SitemapEntry]) -> bool:
        """Pages of one search into ``entries``; True when the last page was reached (not the cap)."""
        page, total = 1, 1
        while page <= min(total, max_pages):
            data = await self._get_json(client, self.search_url(page, make))
            rows = data.get("results") if isinstance(data, Mapping) else None
            if not isinstance(rows, list):
                raise SourceError(f"{self.name.value}: arama yanıtında 'results' yok (site değişmiş olabilir)")
            total = parse_tl(data.get("total_page")) or 1
            for row in rows:
                if not isinstance(row, Mapping) or not clean(row.get("no")) or not self.wants_row(row):
                    continue
                url = listing_url(row)
                if url not in self._rows:
                    self._rows[url] = dict(row)
                    entries.append(SitemapEntry(url=url, fingerprint=row_fingerprint(row)))
            if not rows:
                return True
            page += 1
        return page > total

    def parse_detail(self, html: str, url: str) -> RawListing | None:
        """Detail JSON text (``/api/detail/``) -> RawListing; list-row fields fill gaps."""
        data = parse_json(html)
        if not isinstance(data, Mapping):
            return None
        row = self._rows.get(url, {})
        merged = {**row, **{k: v for k, v in data.items() if v not in (None, "")}}
        if clean(merged.get("no")) != (listing_no(url) or clean(merged.get("no"))):
            return None
        return to_raw_listing(merged, url)

    async def fetch_outcome(self, client: httpx.AsyncClient, url: str) -> _DetailOutcome:
        no = listing_no(url)
        if no is None:
            raise SourceError(f"{self.name.value}: ilan adresi tanınmadı: {url}")
        response = await self._request(client, self.detail_api_url(no))
        self.detail_requests += 1
        if response.status_code in (404, 410):
            return _DetailOutcome(status="gone")
        response.raise_for_status()
        data = parse_json(response.text)
        if not isinstance(data, Mapping):  # an error page: retried next run, never marked processed
            raise SourceError(f"{self.name.value}: detay yanıtı JSON değil (site değişmiş olabilir)")
        if not clean(data.get("no")):
            row = self._rows.get(url)
            if row is None:  # not in today's search (a user-sent link): sold / unknown number
                return _DetailOutcome(status="gone")
            # Still listed in today's search: keep the search row (no ekspertiz) rather than marking a
            # car on sale as processed and never seeing it again.
            listing = to_raw_listing(row, url)
            if listing is None:
                return _DetailOutcome(status="skip")
            note = Fact(field=FactField.NOTE.value, value=f"{SOURCE_LABEL}: ilan detayı (ekspertiz) alınamadı; "
                        "boya/değişen bilgisi yok, satıcıya sorulmalı", source=FactSource.CORPORATE_JSON,
                        evidence=f"{SOURCE_LABEL} detay servisi boş yanıt verdi")
            return _DetailOutcome(status="ok", listing=listing.model_copy(update={"facts": [*listing.facts, note]}))
        listing = self.parse_detail(response.text, url)
        return _DetailOutcome(status="ok" if listing is not None else "skip", listing=listing)
