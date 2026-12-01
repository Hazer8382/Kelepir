"""Distance table (81 provinces, KGM road distances) and the distance strictness in pp."""

from __future__ import annotations

import re

import pytest

from kelepir.config.loader import load_cities
from kelepir.config.schemas import CitiesFile
from kelepir.config.settings import Settings
from kelepir.valuation._text import fold
from kelepir.valuation.distance import (
    ROAD_FACTOR,
    city_distance,
    distance_km,
    distance_pp,
    find_city,
    haversine_km,
    road_factor,
    road_km,
    table_applies,
)


@pytest.fixture(scope="module")
def cities() -> CitiesFile:
    return load_cities()


def _without_value(cities: CitiesFile, name: str) -> CitiesFile:
    return cities.model_copy(update={"cities": [
        c.model_copy(update={"distance_km": None}) if c.name == name else c for c in cities.cities
    ]})


def test_table_has_all_81_provinces_with_road_distances(cities: CitiesFile) -> None:
    assert len(cities.cities) == 81
    assert sorted(c.plate for c in cities.cities) == list(range(1, 82))
    assert cities.base == "Konya"
    konya = cities.find("Konya")
    assert konya is not None and konya.plate == 42 and konya.distance_km == 0
    for city in cities.cities:
        assert city.distance_km is not None and city.distance_km >= 0
        if city is konya:
            continue
        straight = haversine_km(city.lat, city.lon, konya.lat, konya.lon)
        # a road is never (much) shorter than the straight line and never absurdly longer
        assert 0.98 * straight <= city.distance_km <= 1.7 * straight, city.name
    assert table_applies(cities)


@pytest.mark.parametrize(
    ("name", "km"),
    [  # KGM "İl Merkezleri Arası Mesafe Cetveli" (ilmesafe.xlsx, 03.03.2026), Konya row
        ("İstanbul", 676), ("Ankara", 259), ("Antalya", 271), ("İzmir", 557), ("Mersin", 350),
        ("Kocaeli", 566), ("Bursa", 504), ("Eskişehir", 337), ("Kayseri", 302), ("Karaman", 118),
        ("Aksaray", 147), ("Samsun", 590), ("Trabzon", 911), ("Van", 1201), ("Gaziantep", 574),
    ],
)
def test_main_cities_use_the_kgm_road_table(cities: CitiesFile, name: str, km: int) -> None:
    assert distance_km(name, cities) == float(km)


def test_istanbul_is_no_longer_under_estimated(cities: CitiesFile, settings: Settings) -> None:
    # The old great-circle x 1.2 value (553 km, +4 pp) put İstanbul in the <= 600 km band.
    km, pp = city_distance("İstanbul / Kadıköy", cities, settings)
    assert km is not None and km > 600 and pp == 6.0
    konya, ist = cities.find("Konya"), cities.find("İstanbul")
    assert konya is not None and ist is not None
    assert haversine_km(ist.lat, ist.lon, konya.lat, konya.lon) * 1.2 < 560 < km


def test_aliases_are_unambiguous(cities: CitiesFile) -> None:
    seen: dict[str, str] = {}
    for city in cities.cities:
        for label in (city.name, *city.aliases):
            key = " ".join(re.findall(r"[a-z0-9]+", fold(label)))
            assert key not in seen, f"{label}: {seen.get(key)} / {city.name}"
            seen[key] = city.name
    assert "eregli" not in seen  # Konya Ereğli vs Karadeniz Ereğli


def test_haversine() -> None:
    assert haversine_km(37.8746, 32.4932, 37.8746, 32.4932) == 0.0
    assert haversine_km(37.8746, 32.4932, 39.9208, 32.8541) == pytest.approx(230, abs=5)  # Konya-Ankara


@pytest.mark.parametrize(
    ("text", "province"),
    [
        ("Konya", "Konya"),
        ("KONYA", "Konya"),
        ("Selçuklu, Konya", "Konya"),
        ("Meram / Konya", "Konya"),
        ("İstanbul / Kadıköy", "İstanbul"),
        ("ISTANBUL", "İstanbul"),
        ("İstanbul (Avrupa)", "İstanbul"),
        ("Antep", "Gaziantep"),
        ("Urfa", "Şanlıurfa"),
        ("İçel", "Mersin"),
        ("izmit", "Kocaeli"),
        ("K.Maraş", "Kahramanmaraş"),
        ("Afyon", "Afyonkarahisar"),
        ("Kdz. Ereğli", "Zonguldak"),
        ("Çorlu - Tekirdağ", "Tekirdağ"),
    ],
)
def test_find_city(cities: CitiesFile, text: str, province: str) -> None:
    found = find_city(text, cities)
    assert found is not None and found.name == province


@pytest.mark.parametrize("text", [None, "", "   ", "Ereğli", "Atlantis", "Merkez"])
def test_find_city_unknown(cities: CitiesFile, text: str | None) -> None:
    assert find_city(text, cities) is None
    assert distance_km(text, cities) is None


@pytest.mark.parametrize(
    ("km", "same_city", "pp"),
    [
        (0, True, 0.0),
        (0, False, 0.0),
        (120, False, 2.0),
        (300, False, 2.0),
        (301, False, 4.0),
        (600, False, 4.0),
        (601, False, 6.0),
        (1_200, False, 6.0),
        (None, False, 4.0),
    ],
)
def test_distance_pp(settings: Settings, km: float | None, same_city: bool, pp: float) -> None:
    assert distance_pp(km, same_city=same_city, settings=settings) == pp


@pytest.mark.parametrize(
    ("text", "km", "pp"),
    [("Konya", 0.0, 0.0), ("Selçuklu", 0.0, 0.0), ("Ankara", 259.0, 2.0), ("Karaman", 118.0, 2.0),
     ("Antalya", 271.0, 2.0), ("Kayseri", 302.0, 4.0), ("İzmir", 557.0, 4.0), ("Kocaeli", 566.0, 4.0),
     ("İstanbul", 676.0, 6.0), ("Van", 1201.0, 6.0), ("bilinmiyor", None, 4.0)],
)
def test_city_distance(cities: CitiesFile, settings: Settings, text: str, km: float | None, pp: float) -> None:
    assert city_distance(text, cities, settings) == (km, pp)


# --------------------------------------------------------------------------- fallback (no table value)


def test_regional_road_factors(cities: CitiesFile) -> None:
    by_name = {c.name: c for c in cities.cities}
    assert road_factor(by_name["İstanbul"], cities) == pytest.approx(1.38)  # Marmara
    assert road_factor(by_name["Ankara"], cities) == pytest.approx(1.13)  # İç Anadolu
    assert road_factor(by_name["Antalya"], cities) == pytest.approx(1.45)  # Akdeniz
    assert road_factor(by_name["Van"], cities) == pytest.approx(1.24)  # Doğu Anadolu
    regions = cities.extensions["regions"]
    assert sorted(p for plates in regions.values() for p in plates) == list(range(1, 82))
    assert set(regions) == set(cities.extensions["road_factors"])
    # without any config the module default applies
    assert road_factor(by_name["Ankara"], None) == ROAD_FACTOR == pytest.approx(1.27)


def test_invalid_factor_config_is_ignored(cities: CitiesFile) -> None:
    ankara = cities.find("Ankara")
    assert ankara is not None
    broken = cities.model_copy(update={"extensions": {
        "regions": {"ic_anadolu": [6]}, "road_factors": {"ic_anadolu": "çok"}, "road_factor_default": 9.0}})
    assert road_factor(ankara, broken) == ROAD_FACTOR
    default_only = cities.model_copy(update={"extensions": {"road_factor_default": 1.3}})
    assert road_factor(ankara, default_only) == pytest.approx(1.3)


def test_distance_falls_back_to_great_circle_times_regional_factor(cities: CitiesFile) -> None:
    konya, ankara, ist = cities.find("Konya"), cities.find("Ankara"), cities.find("İstanbul")
    assert konya is not None and ankara is not None and ist is not None
    trimmed = _without_value(_without_value(cities, "Ankara"), "İstanbul")
    expected_ankara = haversine_km(ankara.lat, ankara.lon, konya.lat, konya.lon) * 1.13
    assert distance_km("Ankara", trimmed) == pytest.approx(expected_ankara, abs=0.1)
    assert distance_km("Ankara", trimmed) == pytest.approx(259, abs=3)  # close to the KGM value
    assert distance_km("İstanbul", trimmed) == pytest.approx(road_km(ist, konya, 1.38), abs=0.1)
    assert distance_km("İstanbul", trimmed) > 600  # the regional factor keeps it in the > 600 km band


def test_table_made_for_another_base_is_not_used(cities: CitiesFile) -> None:
    moved = cities.model_copy(update={"base": "Ankara"})
    assert not table_applies(moved)
    assert distance_km("Ankara", moved) == 0.0
    konya, ankara = cities.find("Konya"), cities.find("Ankara")
    assert konya is not None and ankara is not None
    expected = haversine_km(konya.lat, konya.lon, ankara.lat, ankara.lon) * 1.13  # Konya is İç Anadolu
    assert distance_km("Konya", moved) == pytest.approx(expected, abs=0.1)
    # a file without a road_table note is taken as made for its own base
    plain = cities.model_copy(update={"extensions": {}})
    assert table_applies(plain) and distance_km("İstanbul", plain) == 676.0
