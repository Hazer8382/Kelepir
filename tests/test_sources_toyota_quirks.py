"""Toyota Xchange quirks from the 2026-11-29 crawl (samples/market/2026-11-29/toyota/notes.md)."""

from __future__ import annotations

import copy
from pathlib import Path
from typing import Any

import httpx
import pytest

from kelepir.config.settings import CorporateSourceSection
from kelepir.net.http import make_async_client
from kelepir.sources.toyota import (
    ToyotaSource,
    city_name,
    clean_model,
    clean_version,
    find_vehicle,
    katashiki_hybrid,
    parse_data_divs,
    resolve_fuel,
    vehicle_to_raw_listing,
)

FIXTURES = Path(__file__).resolve().parent / "fixtures" / "sources"
URL = ("https://www.toyota.com.tr/ikinci-el/arac-detay.toyota-corolla-2019-sedan-otomatik-hibrit-"
       "b2b319cf-d672-4c5e-bd9e-3942fc058543")
LD_ONLY = ('<script type="application/ld+json">{"@context":"https://schema.org","@type":"Car","name":"Toyota C-HR",'
           '"brand":{"@type":"Brand","name":"Toyota"},"model":"Toyota C-HR","vehicleModelDate":"2021",'
           '"mileageFromOdometer":{"@type":"QuantitativeValue","value":34000,"unitCode":"KMT"},'
           '"offers":{"@type":"Offer","price":"1235000","priceCurrency":"TRY"}}</script>')


def _full() -> str:
    return (FIXTURES / "toyota_detail.html").read_text(encoding="utf-8")


def _vehicle() -> tuple[dict[str, Any], dict[str, Any] | None]:
    vehicle, dealer = find_vehicle(parse_data_divs(_full()))
    assert vehicle is not None
    return copy.deepcopy(vehicle), dealer


class Sleeper:
    async def __call__(self, seconds: float) -> None:
        return None


async def _fetch(*bodies: tuple[int, str]) -> tuple[Any, list[str]]:
    answers = list(bodies)
    seen: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(str(request.url))
        status, body = answers.pop(0)
        return httpx.Response(status, text=body)

    source = ToyotaSource(CorporateSourceSection(sitemap_url="https://www.toyota.com.tr/sitemap-cars.xml"),
                          sleep=Sleeper())
    async with make_async_client(transport_inner=httpx.MockTransport(handler), min_interval_s=0) as client:
        outcome = await source.fetch_outcome(client, URL)
    return outcome, seen


# --------------------------------------------------------------------------- incomplete pages


async def test_json_ld_only_page_is_asked_once_more() -> None:
    outcome, seen = await _fetch((200, LD_ONLY), (200, _full()))
    assert len(seen) == 2 and outcome.status == "ok"
    assert outcome.listing.fields["plate"] == "23TST123" and not outcome.listing.extra.get("eksik_sayfa")


async def test_page_without_car_data_is_asked_once_more() -> None:
    outcome, seen = await _fetch((200, "<html><head><meta property='og:description' content='x'></head></html>"),
                                 (200, _full()))
    assert len(seen) == 2 and outcome.listing is not None


async def test_still_incomplete_keeps_the_json_ld_listing() -> None:
    outcome, seen = await _fetch((200, LD_ONLY), (200, LD_ONLY))
    assert len(seen) == 2 and outcome.listing is not None and outcome.listing.extra["eksik_sayfa"] is True
    assert outcome.listing.fields["model"] == "C-HR"  # the brand repeated in the model name is dropped


async def test_complete_page_needs_one_request_and_gone_stays_gone() -> None:
    outcome, seen = await _fetch((200, _full()))
    assert len(seen) == 1 and outcome.status == "ok"
    gone, seen = await _fetch((200, LD_ONLY), (404, ""))
    assert gone.status == "gone" and len(seen) == 2


# --------------------------------------------------------------------------- names, fuel, city, status


def test_model_and_version_cleanup() -> None:
    assert clean_model("Toyota", "Toyota C-HR") == "C-HR" and clean_model("Toyota", "Corolla") == "Corolla"
    assert clean_version("2026 Toyota C-HR 1.8 Hybrid Flame (5 K)", "Toyota", "C-HR") == "1.8 Hybrid Flame"
    assert clean_version("1.8 Hybrid Passion X-Pack E-CVT 122HP", "Toyota", "Corolla") == \
        "1.8 Hybrid Passion X-Pack E-CVT 122HP"
    vehicle, dealer = _vehicle()
    vehicle["product"]["model"]["description"] = "Toyota Corolla"
    vehicle["product"]["versionName"] = "2024 Toyota Corolla Cross 1.8 Hybrid Flame (5 K)"
    listing = vehicle_to_raw_listing(vehicle, URL, dealer=dealer)
    assert (listing.fields["model"], listing.fields["version"]) == ("Corolla Cross", "1.8 Hybrid Flame")


@pytest.mark.parametrize(
    ("katashiki", "hybrid"),
    [("ZWE211L-DEXGBW", True), ("MXPH10L", True), ("MZEA11L-BEXNBW", False), ("NDE180L", False), ("XYZ1", None),
     (None, None)],
)
def test_katashiki_prefixes(katashiki: str | None, hybrid: bool | None) -> None:
    assert katashiki_hybrid(katashiki) is hybrid


def test_engine_block_conflict_is_settled_by_katashiki() -> None:
    vehicle, dealer = _vehicle()
    vehicle["product"]["katashiki"]["fullKatashiki"] = "MZEA11L-BEXNBW"  # a 1.5 petrol Corolla...
    vehicle["product"]["versionName"] = "1.5 Dream Multidrive S 125HP"  # ...listed with a hybrid engine block
    listing = vehicle_to_raw_listing(vehicle, URL, dealer=dealer)
    assert listing.fields["fuel"] == "Benzin"
    assert "MZEA11L" in listing.extra["data_conflict"]
    assert resolve_fuel("Hibrit Benzin", make="Toyota", katashiki="ZWE211L", version="1.8 Hybrid") == (
        "Hibrit Benzin", None)
    assert resolve_fuel("Hibrit Benzin", make="Toyota", katashiki="NDE180L", version="1.4 D-4D")[0] == "Dizel"
    assert resolve_fuel("Benzin", make="Toyota", katashiki="ZWE211L", version="1.8")[0] == "Hibrit Benzin"
    assert resolve_fuel("Hibrit", make="Renault", katashiki="MZEA11L", version="E-Tech")[0] == "Hibrit"


def test_cng_data_error_on_hybrids() -> None:
    assert resolve_fuel("Basınçlı Doğalgaz", make="Lexus", katashiki=None, version="ES 300h Executive")[0] == \
        "Hibrit Benzin"
    assert resolve_fuel("Basınçlı Doğalgaz", make="Nissan", katashiki=None, version="Qashqai 1.5 e-Power")[0] == \
        "Hibrit Benzin"
    assert resolve_fuel("Basınçlı Doğalgaz", make="Fiat", katashiki=None, version="Doblo 1.4 Fire")[0] == \
        "Basınçlı Doğalgaz"  # a real CNG car stays as it is


def test_city_names() -> None:
    assert city_name("K.MARAŞ") == "Kahramanmaraş" and city_name("Ş.URFA") == "Şanlıurfa"
    assert city_name("ELAZIĞ") == "Elazığ" and city_name("İSTANBUL") == "İstanbul" and city_name(None) is None


def test_status_flags_are_always_written() -> None:
    vehicle, dealer = _vehicle()
    listing = vehicle_to_raw_listing(vehicle, URL, dealer=dealer)
    assert (listing.extra["reserved"], listing.extra["sold"]) == (False, False)  # 'Satışta'
    vehicle["vehicleStatus"]["description"] = "Rezerve"
    assert vehicle_to_raw_listing(vehicle, URL, dealer=dealer).extra["reserved"] is True
    vehicle["vehicleStatus"]["description"] = "Satıldı"
    assert vehicle_to_raw_listing(vehicle, URL, dealer=dealer).extra["sold"] is True


def test_vin_stays_masked_and_engine_number_is_dropped() -> None:
    vehicle, dealer = _vehicle()
    vehicle["vin"] = "NMTBZ3BE30R123456"  # an unmasked VIN would keep only its first 11 characters
    listing = vehicle_to_raw_listing(vehicle, URL, dealer=dealer)
    assert listing.extra["vin_mask"] == "NMTBZ3BE30R******"
    assert "*****00000" not in listing.model_dump_json()
