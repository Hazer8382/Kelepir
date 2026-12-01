"""B2EL dealer platform shared by Ford 2.El and Otoshops (2plan runs on it too). Owner: F (inputs).

Both sites are made by B2 Yazılım ('B2EL', docs/research/more_sources.json): sitemaps without
lastmod, server-rendered detail pages with JSON-LD, a 13-region paint map and status images from
``images/ekspertiz/EkspertizDurum/`` (iyi/orjinal, boyali, yarim_boyali, degismis, cizik, hasarli).

Region order (``data-bolgeid``) verified on 2026-11-29: Ford 2.El names every region
(``data-bolgeadi``) in exactly this order; on Otoshops the regions of a sedan (KasaTipi 12) and of a
hatchback (KasaTipi 11, regions 3/4 carry the part images ``Sag_on_camurluk`` / ``On_kaput``) agree,
as do the diagram positions. So the table holds for both bodies seen (research open question).

robots.txt wildcard rules (Ford '*?kmBaslangic=*', Otoshops '*?*') are not left to
``urllib.robotparser``: only the sitemaps and query-less detail pages are ever requested. That also
holds for redirects: the shared client never follows one by itself here; a hop is taken only when
its target passes :meth:`B2elSource.is_allowed_url` (e.g. the second detail slug shape), otherwise
the target is never requested and the detail page counts as gone.

Photos (checked live 2026-11-30): the royalSlider gallery links each photo with
``data-rsbigimg`` (Ford ``/B2ELResim/AracResim2El/<stokId>/<uuid>_Buyuk.jpg``, Otoshops
``file.otoshops.net/Documents//VehicleAdvertImage/<stokId>/..._Buyuk.jpg``); only images whose path
holds the car's own id are kept ('Benzer araçlar' cards show other cars). The sitemaps carry no
lastmod, so the sources use the daily re-check of interesting listings (``recheck_unversioned``).
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping
from html import unescape
from typing import Any
from urllib.parse import urljoin, urlsplit

import httpx

from kelepir.core.enums import Part
from kelepir.core.models import KModel
from kelepir.sources.base import CorporateSource, SitemapEntry
from kelepir.sources.fieldmap import parse_tl, part_from_text
from kelepir.sources.photos import absolute_photo_url, photo_list

BOLGE_PARTS: dict[int, Part] = {
    1: Part.FRONT_BUMPER, 2: Part.FRONT_LEFT_FENDER, 3: Part.FRONT_RIGHT_FENDER, 4: Part.HOOD,
    5: Part.FRONT_LEFT_DOOR, 6: Part.FRONT_RIGHT_DOOR, 7: Part.ROOF, 8: Part.REAR_LEFT_DOOR,
    9: Part.REAR_RIGHT_DOOR, 10: Part.REAR_LEFT_FENDER, 11: Part.REAR_RIGHT_FENDER, 12: Part.TRUNK_LID,
    13: Part.REAR_BUMPER,
}

# Status images (images/ekspertiz/EkspertizDurum/<name>.png) -> the sites' own labels.
IMAGE_STATUS_LABELS: dict[str, str] = {
    "iyi": "Orjinal", "orjinal": "Orjinal", "boyali": "Boyalı", "yarim_boyali": "Yarım Boyalı",
    "lokal_boyali": "Lokal Boyalı", "degismis": "Değişen", "degisen": "Değişen", "cizik": "Çizik",
    "hasarli": "Hasarlı", "ezik": "Ezik", "gocuk": "Göçük",
}
_STATUS_IMAGE_RE = re.compile(r"EkspertizDurum/([a-z_]+)\.png", re.IGNORECASE)
_PART_IMAGE_RE = re.compile(r"AracEkspertizBolge/\d+/([A-Za-z_]+?)(?:_\d+)+\.png", re.IGNORECASE)
# Paths the robots.txt files disallow by wildcard (Ford '/*-yazdir-*', '/arama', '/arac-karsilastir';
# Otoshops '/*yazdir*', '/*makale*', '/arabam-ne-kadar-eder-test').
_DISALLOWED_WORDS = ("yazdir", "makale", "/arama", "karsilastir", "arabam-ne-kadar")

MIN_SLUG_YEAR = 2010  # the oldest family in config/models.yaml starts in 2011 (prius_xw30_hybrid)
MAX_REDIRECTS = 3
_GALLERY_RE = re.compile(r'data-rsbigimg="([^"]+)"')
_RSIMG_HREF_RE = re.compile(r'<a\b(?=[^>]*\bclass="rsImg[^"]*")[^>]*\bhref="([^"]+)"')


def gallery_photos(html: str, listing_id: str | None, *, base: str, fallbacks: Iterable[object] = ()) -> list[str]:
    """The car's own gallery photos (main first, max 8): ``data-rsbigimg`` / ``rsImg`` links whose
    path holds ``/<listing_id>/``, then ``fallbacks`` (JSON-LD image, og:image) with the same rule."""
    marker = f"/{listing_id}/" if listing_id else None
    candidates: list[object] = [unescape(u) for u in _GALLERY_RE.findall(html or "")]
    candidates.extend(unescape(u) for u in _RSIMG_HREF_RE.findall(html or ""))
    for fallback in fallbacks:  # JSON-LD 'image' may be a string or a list
        candidates.extend(fallback if isinstance(fallback, (list, tuple)) else [fallback])
    own: list[str] = []
    for candidate in candidates:
        url = absolute_photo_url(candidate, base=base)
        if url is not None and (marker is None or marker in urlsplit(url).path):
            own.append(url)
    return photo_list(own, base=base)


def status_label_from_image(src: str | None) -> str | None:
    """'images/ekspertiz/EkspertizDurum/yarim_boyali.png?id=1' -> 'Yarım Boyalı'."""
    match = _STATUS_IMAGE_RE.search(src or "")
    return IMAGE_STATUS_LABELS.get(match.group(1).lower()) if match else None


def part_from_image(src: str | None) -> Part | None:
    """'.../AracEkspertizBolge/3/Sag_on_camurluk_405_90_64_110.png' -> Part.FRONT_RIGHT_FENDER."""
    match = _PART_IMAGE_RE.search(src or "")
    return part_from_text(match.group(1)) if match else None


def ld_price(obj: Mapping[str, Any]) -> int | None:
    """JSON-LD ``offers.price`` or ``offers.priceSpecification.price`` in TL ('1.480.000', '0,00')."""
    offers = obj.get("offers")
    if isinstance(offers, list):
        offers = offers[0] if offers else None
    if not isinstance(offers, Mapping):
        return None
    spec = offers.get("priceSpecification") if isinstance(offers.get("priceSpecification"), Mapping) else {}
    currency = str(offers.get("priceCurrency") or spec.get("priceCurrency") or "TRY").upper()
    if currency not in ("TRY", "TL"):
        return None
    for value in (offers.get("price"), spec.get("price")):
        amount = parse_tl(value)
        if amount is not None:
            return amount
    return None


def ld_km(obj: Mapping[str, Any]) -> int | None:
    """JSON-LD ``mileageFromOdometer.value`` ('111.564' = 111,564 km on Ford 2.El)."""
    mileage = obj.get("mileageFromOdometer")
    value = mileage.get("value") if isinstance(mileage, Mapping) else mileage
    return parse_tl(value)


class SlugInfo(KModel):
    """What a B2EL detail URL tells before any request."""

    listing_id: str
    slug: str
    year: int | None = None
    make: str | None = None  # first slug word ('renault', 'mercedes_benz')
    body: str | None = None  # Ford 2.El only ('sedan', 'panel_van', 'hatchback_5_kapi')
    fuel: str | None = None  # Ford 2.El only ('dizel', 'benzin_lpg', 'elektrik')


class B2elSource(CorporateSource):
    """Sitemap-driven B2EL site: query-less detail pages, slug prefilter (year, body, make, fuel)."""

    hosts: tuple[str, ...] = ()
    detail_re: re.Pattern[str] = re.compile(r"(?!)")
    extra_path_res: tuple[re.Pattern[str], ...] = (re.compile(r"/sitemap[\w-]*\.xml"),)
    min_year: int = MIN_SLUG_YEAR
    skip_makes: frozenset[str] = frozenset()
    skip_bodies: frozenset[str] = frozenset()
    skip_fuels: frozenset[str] = frozenset()
    follow_redirects = False  # redirects only through _request below (robots.txt wildcards)
    recheck_unversioned = True  # sitemaps without lastmod: daily re-check of interesting listings

    async def _request(self, client: httpx.AsyncClient, url: str, *, headers: Mapping[str, str] | None = None,
                       documents: bool = False) -> httpx.Response:
        """One request; a redirect is followed only to a URL this source allows (paced, counted, and
        block-checked like any request). A refused target is never requested: the 3xx is returned."""
        response = await super()._request(client, url, headers=headers, documents=documents)
        for _hop in range(MAX_REDIRECTS):
            if not response.is_redirect:
                break
            target = urljoin(url, response.headers.get("location", ""))
            if not self.is_allowed_url(target, documents=documents):
                break
            url = target
            response = await super()._request(client, url, headers=headers, documents=documents)
        return response

    # ------------------------------------------------------------------ URLs

    def slug_info(self, url: str) -> SlugInfo | None:
        """Parse a detail URL (None for other URLs)."""
        parts = urlsplit(url)
        match = self.detail_re.match(parts.path)
        if not match:
            return None
        groups = match.groupdict()
        slug = groups.get("slug") or ""
        year = groups.get("year")
        return SlugInfo(listing_id=groups["id"], slug=slug, year=int(year) if year else None,
                        make=slug.split("-", 1)[0] or None, body=groups.get("body"), fuel=groups.get("fuel"))

    def is_detail_url(self, url: str) -> bool:
        parts = urlsplit(url)
        return ((parts.hostname or "").lower() in self.hosts and not parts.query
                and bool(self.detail_re.match(parts.path)))

    def is_allowed_url(self, url: str, *, documents: bool = False) -> bool:
        """Hard-coded allowlist: the sitemaps and query-less detail pages of the site itself."""
        if not super().is_allowed_url(url, documents=documents):
            return False
        parts = urlsplit(url)
        path = parts.path or "/"
        if (parts.hostname or "").lower() not in self.hosts or parts.query or parts.fragment:
            return False
        if any(word in path.lower() for word in _DISALLOWED_WORDS):
            return False
        return bool(self.detail_re.match(path)) or any(p.fullmatch(path) for p in self.extra_path_res)

    # ------------------------------------------------------------------ prefilter

    def skip_reason(self, info: SlugInfo) -> str | None:
        """Why a detail URL is not worth a request (None = fetch it)."""
        if info.year is not None and info.year < self.min_year:
            return "eski model yılı"
        if info.make in self.skip_makes:
            return "binek dışı marka"
        if info.body in self.skip_bodies:
            return "hafif ticari / binek dışı kasa"
        if info.fuel in self.skip_fuels:
            return "kapsam dışı yakıt"
        return None

    def prefilter(self, entry: SitemapEntry) -> bool:
        info = self.slug_info(entry.url)
        return info is None or self.skip_reason(info) is None
