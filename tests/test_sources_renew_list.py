"""Renew adapter vs the 2026-11-29 crawl notes (samples/market/2026-11-29/renew/notes.md).

Cheapest-first list discovery up to the F2 band ceiling, eksper codes from the site's JS enum,
decimal tramer amounts, unknown tramer shown as "0" on detail pages, satisfiyatimin never shown,
decomposed 'İ', ex-rental as a flag (U1/D8), light commercial vehicles skipped.
"""

from __future__ import annotations

import json
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

import httpx
import pytest

from kelepir.config.settings import CorporateSourceSection
from kelepir.core.enums import FactField, FactSource, Part, PartStatus
from kelepir.core.timeutil import tr_tz
from kelepir.db.connection import Database
from kelepir.net.http import make_async_client
from kelepir.sources.base import run_source
from kelepir.sources.renew import (
    DEFAULT_PRICE_CEILING,
    RenewSource,
    cars_from_context,
    eksper_damage,
    is_commercial,
    mask_vin,
    parse_money,
    parse_remix_context,
    to_raw_listing,
)

FIXTURES = Path(__file__).resolve().parent / "fixtures" / "sources"
LIST = "https://renewturkiye.com/otomobil?sort=priceasc"
ALL_ORIGINAL = {key: "5" for key in (
    "eksperOncamurluksol", "eksperOnkapisol", "eksperArkakapisol", "eksperArkacamurluksol", "eksperMarspiyelsol",
    "eksperMarspiyelsag", "eksperOncamurluksag", "eksperOnkapisag", "eksperArkakapisag", "eksperArkacamurluksag",
    "eksperOnkaputdiger", "eksperArkakaputdiger", "eksperOntampondiger", "eksperArkatampondiger", "eksperTavandiger")}
LAMPS = {"eksperSolfar": "1", "eksperSagfar": "1", "eksperSolstop": "1", "eksperSagstop": "1"}


def _car(car_id: int, price: object, **overrides: Any) -> dict[str, Any]:
    car: dict[str, Any] = {
        "id": str(car_id), "marka": "Renault", "model": "Clio", "versiyon": "1.0 TCe Joy X-Tronic", "modelyili": "2022",
        "km": 80000, "vites": "Otomatik", "yakit": "Benzin", "kasatipi": "Hatchback", "binekticari": "Binek",
        "sehir": "İstanbul", "ilce": "Pendik", "satisfiyati": price, "satisfiyatimin": 777777,
        "plaka": "34TST001", "sasi": "VF1TEST0000009***", "hasaradedi": None, "hasartutari": None,
        "personelgsm": "05550001122", "motorno": "undefined***", "alissekli": "Takas", **ALL_ORIGINAL, **LAMPS,
    }
    car.update(overrides)
    return car


def _page(cars: list[dict[str, Any]], page: int, count: int) -> str:
    ctx = {"routeData": {"routes/otomobil": {"results": {"carList": cars,
                                                          "pagination": {"activepage": page, "pagecount": count}}}}}
    return f"<html><script>window.__remixContext = {json.dumps(ctx, ensure_ascii=False)};</script></html>"


class Site:
    def __init__(self) -> None:
        self.pages: dict[str, str] = {}
        self.requests: list[str] = []

    def handler(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(str(request.url))
        body = self.pages.get(str(request.url))
        return httpx.Response(200, text=body) if body is not None else httpx.Response(404)


class Sleeper:
    async def __call__(self, seconds: float) -> None:
        return None


def _settings(budget: int = 0) -> CorporateSourceSection:
    return CorporateSourceSection(sitemap_url="https://renewturkiye.com/sitemap.xml", max_details_per_run=budget,
                                  delay_s=2.5)


# --------------------------------------------------------------------------- discovery


async def test_full_pass_first_then_cheapest_first_up_to_the_band(db: Database) -> None:
    site = Site()
    site.pages[LIST] = _page([_car(1, 600_000), _car(2, 820_000)], 1, 4)
    site.pages[f"{LIST}&page=2"] = _page([_car(3, 990_000), _car(4, 1_150_000)], 2, 4)
    site.pages[f"{LIST}&page=3"] = _page([_car(5, 1_290_000), _car(6, 1_350_000)], 3, 4)
    site.pages[f"{LIST}&page=4"] = _page([_car(7, 1_500_000)], 4, 4)
    start = datetime(2026, 11, 30, 22, 0, tzinfo=tr_tz())
    async with make_async_client(transport_inner=httpx.MockTransport(site.handler), min_interval_s=0) as client:
        source = RenewSource(_settings(), price_ceiling=1_300_000, sleep=Sleeper())
        first = await run_source(source, db=db, client=client, at=start)
        # Initial phase: the whole current stock, comparables above the band included (~45 requests live).
        assert source.full_pass and site.requests == [LIST, f"{LIST}&page=2", f"{LIST}&page=3", f"{LIST}&page=4"]
        assert first.baseline and first.initial and first.initial_done and first.complete
        assert sorted(int(r.source_listing_id) for r in first.listings) == [1, 2, 3, 4, 5, 6, 7]
        assert source.detail_requests == 0 and not first.budget_exhausted  # list rows hold everything
        site.requests.clear()
        source = RenewSource(_settings(), price_ceiling=1_300_000, sleep=Sleeper())
        second = await run_source(source, db=db, client=client, at=start + timedelta(hours=2))
        assert not source.full_pass and not second.initial and not second.complete
        assert site.requests == [LIST, f"{LIST}&page=2", f"{LIST}&page=3"]  # page 4 is above the ceiling
        assert second.removed == []  # a partial listing never reports removals
        site.requests.clear()
        del site.pages[f"{LIST}&page=4"]
        site.pages[f"{LIST}&page=3"] = _page([_car(5, 1_290_000), _car(6, 1_350_000)], 3, 3)
        third = await run_source(RenewSource(_settings(), price_ceiling=1_300_000, sleep=Sleeper()), db=db, client=client,
                                 at=start + timedelta(hours=25))  # the daily full pass
    assert site.requests == [LIST, f"{LIST}&page=2", f"{LIST}&page=3"] and third.complete
    assert third.removed == ["https://renewturkiye.com/ilan/renault-clio-1.0-tce-joy-x-tronic-7"]  # sold
    assert DEFAULT_PRICE_CEILING == 2_000_000  # public default band; the runs below use the reference band


async def test_price_drop_into_the_band_is_seen(db: Database) -> None:
    site = Site()
    site.pages[LIST] = _page([_car(1, 1_100_000), _car(2, 1_340_000)], 1, 2)
    site.pages[f"{LIST}&page=2"] = _page([_car(3, 1_600_000)], 2, 2)
    async with make_async_client(transport_inner=httpx.MockTransport(site.handler), min_interval_s=0) as client:
        await run_source(RenewSource(_settings(), price_ceiling=1_300_000, sleep=Sleeper()), db=db, client=client)  # baseline
        site.pages[LIST] = _page([_car(1, 1_100_000), _car(2, 1_250_000)], 1, 2)
        second = await run_source(RenewSource(_settings(), price_ceiling=1_300_000, sleep=Sleeper()), db=db, client=client)
    assert "2" in [r.source_listing_id for r in second.listings]
    dropped = next(r for r in second.listings if r.source_listing_id == "2")
    assert dropped.extra["discovery"] == "changed" and dropped.extra["baseline"] is False
    assert dropped.price_text == "1.250.000 TL"


async def test_a_failing_later_page_keeps_the_pages_already_read(db: Database) -> None:
    site = Site()
    site.pages[LIST] = _page([_car(1, 990_000), _car(2, 1_050_000)], 1, 5)  # page 2 answers 404
    async with make_async_client(transport_inner=httpx.MockTransport(site.handler), min_interval_s=0) as client:
        result = await run_source(RenewSource(_settings(), price_ceiling=1_300_000, sleep=Sleeper()), db=db, client=client)
    assert sorted(r.source_listing_id for r in result.listings) == ["1", "2"] and result.errors == []
    assert site.requests == [LIST, f"{LIST}&page=2"]  # no further pages after the failure


async def test_light_commercial_vehicles_are_skipped(db: Database) -> None:
    site = Site()
    site.pages[LIST] = _page([_car(1, 900_000, binekticari="Hafif Ticari", model="Kangoo"), _car(2, 950_000)], 1, 1)
    async with make_async_client(transport_inner=httpx.MockTransport(site.handler), min_interval_s=0) as client:
        result = await run_source(RenewSource(_settings(), price_ceiling=1_300_000, sleep=Sleeper()), db=db, client=client)
    assert [r.source_listing_id for r in result.listings] == ["2"] and result.skipped == 1
    assert is_commercial({"binekticari": "Ticari"}) and not is_commercial({"binekticari": "Binek"})


async def test_a_bot_challenge_on_a_later_page_is_never_swallowed(monkeypatch: pytest.MonkeyPatch) -> None:
    from kelepir.sources.blocking import BlockSignal, SourceBlockedError

    pages = iter([_page([_car(1, 990_000)], 1, 5)])

    async def get_text(client: object, url: str) -> str:
        try:
            return next(pages)
        except StopIteration:
            raise SourceBlockedError("renew", url, BlockSignal(kind="just_a_moment", status=403)) from None

    source = RenewSource(_settings(), price_ceiling=1_300_000, sleep=Sleeper())
    monkeypatch.setattr(source, "_get_text", get_text)
    with pytest.raises(SourceBlockedError):  # run_source turns it into the 24 h back-off (blocking.py)
        await source.discover(None)  # type: ignore[arg-type]


def test_newest_first_sort_can_still_be_chosen() -> None:
    source = RenewSource(_settings(), sort="newarrivals")
    assert source.list_page_url(2) == "https://renewturkiye.com/otomobil?sort=newarrivals&page=2"
    assert not source._past_ceiling([_car(1, 5_000_000)])  # the ceiling only applies to the cheapest-first list


# --------------------------------------------------------------------------- eksper codes


@pytest.mark.parametrize(
    ("code", "status"),
    [("5", PartStatus.ORIGINAL), ("2", PartStatus.ORIGINAL), ("1", PartStatus.PAINTED),
     ("8", PartStatus.LOCAL_PAINTED), ("3", PartStatus.REPLACED), ("4", None), ("6", None), ("9", None)],
)
def test_panel_codes_follow_the_site_enum(code: str, status: PartStatus | None) -> None:
    damage, notes = eksper_damage({"eksperOnkaputdiger": code})
    if status is None:
        assert damage == [] and len(notes) == 1  # belirtilmemiş: unknown, never original
        assert "belirtilmemiş" in notes[0]
    else:
        assert [(d.part, d.status, d.source) for d in damage] == [(Part.HOOD, status, FactSource.CORPORATE_JSON)]
        assert f"Motor kaputu={code}" in (damage[0].evidence or "")


def test_lamp_codes_and_marked_sill() -> None:
    damage, notes = eksper_damage({"eksperSolfar": "1", "eksperSagfar": "6", "eksperSagstop": "6",
                                   "eksperMarspiyelsag": "4"})
    statuses = {d.part: d.status for d in damage}
    assert statuses == {Part.HEADLIGHT_LEFT: PartStatus.ORIGINAL, Part.HEADLIGHT_RIGHT: PartStatus.REPLACED}
    assert any("sağ stop lambası değişmiş" in n for n in notes)
    sill = next(n for n in notes if "marşpiyel" in n)
    assert "ezik" in sill and "Podye" in sill  # spec 6.6 row 7: ask about the podye


def test_full_listing_damage_from_the_fixture() -> None:
    cars = cars_from_context(parse_remix_context((FIXTURES / "renew_list.html").read_text(encoding="utf-8")))
    listing = to_raw_listing(cars[1], "https://renewturkiye.com/ilan/renault-megane-sedan-1.3-tce-touch-edc-365453")
    assert listing is not None
    statuses = {d.part: d.status for d in listing.damage}
    assert statuses[Part.FRONT_LEFT_FENDER] is PartStatus.REPLACED
    assert statuses[Part.FRONT_RIGHT_FENDER] is PartStatus.REPLACED
    assert statuses[Part.REAR_LEFT_FENDER] is PartStatus.LOCAL_PAINTED
    assert statuses[Part.HOOD] is PartStatus.ORIGINAL and statuses[Part.ROOF] is PartStatus.ORIGINAL
    assert statuses[Part.SILL_LEFT] is PartStatus.ORIGINAL and len(statuses) == 17


# --------------------------------------------------------------------------- money, tramer, KVKK


@pytest.mark.parametrize(
    ("value", "amount"),
    [(81330, 81330), ("81330", 81330), ("52522.67", 52523), ("52.522,67", 52523), ("1.310.000", 1310000),
     ("1310000.00", 1310000), (12500.5, 12500), (None, None), ("", None), ("undefined", None), ("abc", None)],
)
def test_parse_money(value: object, amount: int | None) -> None:
    assert parse_money(value) == amount


def test_decimal_tramer_is_not_multiplied() -> None:
    listing = to_raw_listing(_car(1, 1_000_000, hasaradedi="2", hasartutari="52522.67"),
                             "https://renewturkiye.com/ilan/x-1")
    [tramer] = [f for f in listing.facts if f.field == FactField.TRAMER.value]
    assert tramer.value["total_tl"] == 52523  # not 5 252 267


def test_detail_page_zero_tramer_is_unknown() -> None:
    detail = {"arac": _car(1, 1_000_000, hasaradedi="0", hasartutari="0"), "lokasyon": {}, "ekspertiz": {}}
    listing = to_raw_listing(detail, "https://renewturkiye.com/ilan/x-1")
    assert [f for f in listing.facts if f.field == FactField.TRAMER.value] == []  # "0" on detail pages = unknown
    from_list = to_raw_listing(_car(1, 1_000_000, hasaradedi="0", hasartutari="0"), "https://renewturkiye.com/ilan/x-1")
    [declared] = [f for f in from_list.facts if f.field == FactField.TRAMER.value]
    assert declared.value["declared_none"] is True  # the list row's 0 is the dealer's declaration
    claims = {"arac": _car(1, 1_000_000, hasaradedi="3", hasartutari="0"), "lokasyon": {}, "ekspertiz": {}}
    notes = [f.value for f in to_raw_listing(claims, "https://renewturkiye.com/ilan/x-1").facts
             if f.field == FactField.NOTE.value]
    assert "Renew: 3 hasar kaydı var, tutarı belirtilmemiş" in notes


def test_hidden_lower_price_and_personal_data_never_leave_the_parser() -> None:
    listing = to_raw_listing(_car(1, 1_129_750), "https://renewturkiye.com/ilan/x-1")
    dump = listing.model_dump_json()
    for secret in ("777777", "777.777", "satisfiyatimin", "05550001122", "undefined***"):
        assert secret not in dump, secret
    assert listing.price_text == "1.129.750 TL"
    assert listing.extra["vin_mask"] == "VF1TEST0000******"
    assert mask_vin("NM4TST0000U000460") == "NM4TST0000U******" and mask_vin("x") is None


def test_decomposed_dotted_i_is_composed() -> None:
    listing = to_raw_listing(_car(1, 1_000_000, alissekli="KİRALAMA(x)"), "https://renewturkiye.com/ilan/x-1")
    assert listing.fields["city"] == "İstanbul" and "̇" not in listing.model_dump_json()
    assert listing.extra["alis_sekli"] == "KİRALAMA(x)"


def test_ex_rental_is_a_flag_not_a_reject() -> None:
    rental = to_raw_listing(_car(1, 1_000_000, alissekli="Kiralama"), "https://renewturkiye.com/ilan/x-1")
    [flag] = [f for f in rental.facts if f.field == FactField.FLEET_RENTAL.value]
    assert flag.value is True and flag.source is FactSource.CORPORATE_JSON and "Kiralama" in (flag.evidence or "")
    auction = to_raw_listing(_car(2, 1_000_000, alissekli="İhale"), "https://renewturkiye.com/ilan/x-2")
    assert any("ihaleden" in f.value for f in auction.facts if f.field == FactField.NOTE.value)
    swap = to_raw_listing(_car(3, 1_000_000, alissekli="SIFIR TAKAS"), "https://renewturkiye.com/ilan/x-3")
    assert not [f for f in swap.facts if f.field == FactField.FLEET_RENTAL.value]


def test_list_row_photos() -> None:
    car = _car(1, 1_000_000, photosv2=[{"listemobil": "https://cdn.example.invalid/1s.jpg",
                                        "aracdetaybuyuk": "https://cdn.example.invalid/1b.jpg"}])
    assert to_raw_listing(car, "https://renewturkiye.com/ilan/x-1").extra["photos"] == [
        "https://cdn.example.invalid/1b.jpg"]


def test_photos_main_first_at_most_eight_and_one_per_size() -> None:
    base = "https://gpp.mncdn.com/mnresize/480/-/File/AracHavuzDosya/1/AA/"
    car = _car(1, 1_000_000, photo=base + "MAIN.jpg", listimage=base + "MAIN.jpg",
               photos=[base + f"P{i}.jpg" for i in range(12)],
               photosv2=[{"aracdetaybuyuk": base.replace("/480/", "/1024/") + "P0.jpg"}])
    photos = to_raw_listing(car, "https://renewturkiye.com/ilan/x-1").extra["photos"]
    assert len(photos) == 8 and photos[0] == base + "MAIN.jpg"
    assert photos[1] == base.replace("/480/", "/1024/") + "P0.jpg"  # the larger size of the same photo wins
    assert all(p.startswith("https://") for p in photos)


def test_listing_link_is_the_canonical_detail_url() -> None:
    cars = cars_from_context(parse_remix_context((FIXTURES / "renew_list.html").read_text(encoding="utf-8")))
    source = RenewSource(_settings())
    from kelepir.sources.renew import detail_url
    url = detail_url(cars[0])
    assert url == "https://renewturkiye.com/ilan/toyota-corolla-1.8-hybrid-dream-x-pack-e-cvt-365454"
    assert source.is_detail_url(url) and to_raw_listing(cars[0], url).url == url
    assert to_raw_listing(cars[0], url).fields.get("listing_date") is None  # Renew shows no publication date
