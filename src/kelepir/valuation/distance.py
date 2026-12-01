"""Distance to the base city (profile; none = no distance term) and the threshold strictness in pp (spec 6.5). Owner: B.

Konya 0, <= 300 km +2, <= 600 km +4, > 600 km +6 (settings.distance); unknown city -> unknown_pp.

Road distances, not straight lines: ``config/cities.yaml`` stores, per province, the road
distance from the provincial centre to Konya taken from the official KGM table "İl Merkezleri
Arası Mesafe Cetveli" (ilmesafe.xlsx, 03.03.2026; e.g. Konya-İstanbul 676 km, where the old
great-circle x 1.2 estimate gave 553 km). A place without a table value (or a table made for
another base city, ``extensions.road_table.base``) falls back to the great-circle distance x a
road factor: the median KGM/great-circle ratio of the province's region
(``extensions.road_factors`` / ``regions``, e.g. Marmara 1.38, İç Anadolu 1.13), else
``extensions.road_factor_default`` (1.27, all provinces), else :data:`ROAD_FACTOR`.

Free-text locations ('Selçuklu, Konya', 'İstanbul / Kadıköy', 'Antep') resolve through names,
aliases and major district names (Turkish folding, no raw substrings).
"""

from __future__ import annotations

import math
import re
from collections.abc import Mapping
from typing import Any

from kelepir.config.schemas import CitiesFile, City
from kelepir.config.settings import Settings
from kelepir.valuation._text import fold

EARTH_RADIUS_KM = 6371.0088
# Default road / great-circle ratio: median over the 80 provinces of the KGM table vs haversine
# between the cities.yaml centroids (config/cities.yaml extensions.road_factor_default).
ROAD_FACTOR = 1.27
MIN_ROAD_FACTOR, MAX_ROAD_FACTOR = 1.0, 2.5
_SEPARATORS = re.compile(r"[/,;|()\-–—]+")


def haversine_km(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    """Great-circle distance in km."""
    phi1, phi2 = math.radians(lat1), math.radians(lat2)
    d_phi = phi2 - phi1
    d_lambda = math.radians(lon2 - lon1)
    a = math.sin(d_phi / 2) ** 2 + math.cos(phi1) * math.cos(phi2) * math.sin(d_lambda / 2) ** 2
    return 2 * EARTH_RADIUS_KM * math.asin(min(1.0, math.sqrt(a)))


def _valid_factor(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, int | float):
        return None
    factor = float(value)
    return factor if MIN_ROAD_FACTOR <= factor <= MAX_ROAD_FACTOR else None


def road_factor(city: City, cities: CitiesFile | None = None) -> float:
    """Road/great-circle factor for ``city``: its region's factor from ``cities.yaml``
    (``extensions.regions`` + ``extensions.road_factors``), else ``road_factor_default``, else
    :data:`ROAD_FACTOR`. Invalid or missing config values are ignored."""
    ext: Mapping[str, Any] = cities.extensions if cities is not None else {}
    regions = ext.get("regions")
    factors = ext.get("road_factors")
    if isinstance(regions, Mapping) and isinstance(factors, Mapping):
        for region, plates in regions.items():
            if isinstance(plates, list | tuple) and city.plate in plates:
                regional = _valid_factor(factors.get(region))
                if regional is not None:
                    return regional
                break
    default = _valid_factor(ext.get("road_factor_default"))
    return default if default is not None else ROAD_FACTOR


def road_km(city: City, base: City, factor: float = ROAD_FACTOR) -> float:
    """Estimated road distance between two provincial centres: great-circle x ``factor``
    (fallback when the KGM table has no value)."""
    if city.name == base.name:
        return 0.0
    return haversine_km(city.lat, city.lon, base.lat, base.lon) * factor


def _key(text: str) -> str:
    return " ".join(re.findall(r"[a-z0-9]+", fold(text)))


def _index(cities: CitiesFile) -> dict[str, City]:
    index: dict[str, City] = {}
    for city in cities.cities:
        for name in (city.name, *city.aliases):
            key = _key(name)
            if key:
                index.setdefault(key, city)
                index.setdefault(key.replace(" ", ""), city)
    return index


def find_city(name: str | None, cities: CitiesFile) -> City | None:
    """Province by name/alias (Turkish folding; district names may map to their province)."""
    if not name or not name.strip():
        return None
    index = _index(cities)
    whole = _key(name)
    if whole in index:
        return index[whole]
    parts = [_key(p) for p in _SEPARATORS.split(name)]
    for part in parts:
        if part in index:
            return index[part]
    for part in parts:
        words = part.split()
        for size in (3, 2, 1):
            for i in range(len(words) - size + 1):
                chunk = " ".join(words[i : i + size])
                if chunk in index:
                    return index[chunk]
    return None


def base_city(cities: CitiesFile) -> City | None:
    return cities.find(cities.base)


def table_applies(cities: CitiesFile) -> bool:
    """True when the stored ``distance_km`` values were measured to the configured base city
    (``extensions.road_table.base``; a file without that note is taken as made for its base)."""
    table = cities.extensions.get("road_table")
    table_base = table.get("base") if isinstance(table, Mapping) else None
    if not isinstance(table_base, str) or not table_base.strip():
        return True
    return _key(table_base) == _key(cities.base)


def distance_km(city: str | None, cities: CitiesFile) -> float | None:
    """Road distance from the province centre to the base city; ``None`` if the place is unknown.

    The KGM table value (``City.distance_km``) when present, else great-circle x the regional
    road factor (:func:`road_factor`)."""
    found = find_city(city, cities)
    if found is None:
        return None
    base = base_city(cities)
    if base is not None and found.name == base.name:
        return 0.0
    if found.distance_km is not None and table_applies(cities):
        return float(found.distance_km)
    if base is None:
        return None
    return round(road_km(found, base, road_factor(found, cities)), 1)


def is_base_city(city: str | None, cities: CitiesFile) -> bool:
    found = find_city(city, cities)
    base = base_city(cities)
    return found is not None and base is not None and found.name == base.name


def distance_pp(km: float | None, *, same_city: bool, settings: Settings) -> float:
    """Percentage points added to the strictness of the r threshold."""
    cfg = settings.distance
    if not cfg.base_city:  # no reference city chosen (profile/wizard): no distance term
        return 0.0
    if same_city or (km is not None and km <= 0):
        return float(cfg.same_city_pp)
    if km is None:
        return float(cfg.unknown_pp)
    for band in cfg.bands:
        if km <= band.max_km:
            return float(band.pp)
    return float(cfg.beyond_pp)


def city_distance(city: str | None, cities: CitiesFile, settings: Settings) -> tuple[float | None, float]:
    """(km, pp) for a free-text location, e.g. ('İstanbul') -> (676.0, 6.0)."""
    km = distance_km(city, cities)
    return km, distance_pp(km, same_city=is_base_city(city, cities), settings=settings)
