"""Intercity 2.El (sources/intercity.py): JSON search + JSON detail, tramer text, KVKK, budgets.

Fixtures: tests/fixtures/sources/new/intercity_*.json, fetched once on 2026-11-29 through
kelepir.net.http (search page 1 of the 950k-1.3M band, details 204808 and 204858). Plates, VINs,
engine numbers, staff names/phones, addresses and image names were replaced by fake values; a fake
contact block ('TEST PERSONEL : 0555 000 11 22') is planted after 'SATIŞ DEPARTMANI' to check the drop.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import httpx
import pytest

from kelepir.config.settings import CorporateSourceSection, Settings
from kelepir.core.enums import FactField, FactSource, ListingSource, Part, PartStatus
from kelepir.db import repo
from kelepir.db.connection import Database
from kelepir.ingest.links import parse_link
from kelepir.net.http import make_async_client
from kelepir.sources.base import SourceError, run_source
from kelepir.sources.intercity import (
    IntercitySource,
    clean_note,
    listing_no,
    listing_url,
    parse_tramer_text,
    row_fingerprint,
    to_raw_listing,
)
from kelepir.sources.registry import build_source

NEW = Path(__file__).resolve().parent / "fixtures" / "sources" / "new"
SEARCH = "https://intercity2.com/api/search/"
SETTINGS = CorporateSourceSection(sitemap_url=SEARCH, max_details_per_run=30, delay_s=0)
# Photo file names (they start with the plate, which is stored anyway) are kept since the user asked
# for photos on 2026-11-30; they appear only as 'arac-resimleri/<name>_big.jpg' photo URLs.
SECRETS = ("TEST PERSONEL", "ÖRNEK KİŞİ", "0555 000", "05550001122", "TESTMOTOR", "TESTVINXXXXXX", "_on_test_original",
           "Örnek Mah.", "INTERCITY2 SHOWROOM, ANKARA", "Çalışma Saatleri")


def _json(name: str) -> dict:
    return json.loads((NEW / name).read_text(encoding="utf-8"))


def _facts(listing, field: FactField) -> list:  # noqa: ANN001
    return [f for f in listing.facts if f.field == field.value]


def _assert_kvkk(listing) -> None:  # noqa: ANN001
    dump = listing.model_dump_json()
    for secret in SECRETS:
        assert secret not in dump, secret


# --------------------------------------------------------------------------- mapping


def test_search_rows_map_to_listings() -> None:
    rows = _json("intercity_search_page1.json")["results"]
    assert len(rows) == 15
    listings = [to_raw_listing(row) for row in rows]
    first = listings[0]
    assert (first.source, first.source_listing_id) == (ListingSource.INTERCITY, "205006")
    assert first.url == "https://intercity2.com/arac/205006/fiat-egea-sedan-easy-1-3-m-jet-95-e6d"
    assert first.title == "Fiat EGEA SEDAN EASY 1.3 M.JET 95 E6D" and first.price_text == "970.000 TL"
    assert first.fields == {
        "make": "Fiat", "model": "EGEA", "version": "SEDAN EASY 1.3 M.JET 95 E6D", "year": "2023", "km": "81795",
        "gearbox": "Manuel", "fuel": "Dizel", "color": "Beyaz", "city": "Bursa", "plate": "34TST100",
        "engine_power": "70 kW", "engine_volume": "1248 cc", "seller": "Intercity 2.El (kiralık/filo çıkışı, kurumsal)",
    }
    assert first.extra["gearbox_label"] == "Düz"  # 'Düz' = manual
    assert first.extra["vin_mask"] == "**************100" and first.extra["dedupe_key"] == "plaka:34TST100"
    assert first.extra["kasko_degeri_tl"] == 999673 and first.extra["mtv_tl"] == 3160
    assert _facts(first, FactField.TRAMER)[0].value["declared_none"] is True  # 'HASAR KAYDI: YOK'
    fleet = _facts(first, FactField.FLEET_RENTAL)
    assert fleet[0].value is True and fleet[0].source is FactSource.CORPORATE_JSON
    assert first.damage == []  # the list rows carry no ekspertiz
    assert [l.fields["gearbox"] for l in listings].count("Manuel") == 1
    i20 = next(l for l in listings if l.source_listing_id == "204465")
    assert (i20.fields["model"], i20.fields["version"]) == ("i20", "1.4 MPI 100 JUMP 6AT")
    for listing in listings:
        _assert_kvkk(listing)


def test_detail_204808_all_original_and_zero_tl_claim() -> None:
    url = "https://intercity2.com/arac/204808/fiat-egea-sedan-easy-1-6-m-jet-130-dct"
    listing = IntercitySource(SETTINGS).parse_detail(json.dumps(_json("intercity_detail_204808.json")), url)
    assert listing is not None and listing.url == url and listing.price_text == "1.080.000 TL"
    assert listing.fields["version"] == "SEDAN EASY 1.6 M.JET 130 DCT" and listing.fields["gearbox"] == "Otomatik"
    statuses = {d.part: d.status for d in listing.damage}
    assert len(statuses) == 13 and set(statuses.values()) == {PartStatus.ORIGINAL}
    tramer = _facts(listing, FactField.TRAMER)[0].value
    assert tramer["total_tl"] == 0 and tramer["records"] == [] and tramer["declared_none"] is False
    assert [f.value for f in _facts(listing, FactField.NOTE)] == [
        "Intercity 2.El tramer: KZ1 18.03.2024 Carpma: tutar yazılmamış"]
    # ek_bilgiler without the staff block is the description the keyword engine scans.
    assert listing.description == ("HASAR KAYDI 0 TL\nKZ1: 18/03/2024 Carpma\n"
                                   "KREDİ KARTI İLE ARAÇ SATIŞINDA TUTAR SINIRI BULUNMAMAKTADIR")
    assert "ek_bilgiler" not in listing.extra
    assert listing.extra["ekspertiz_kodlari"]["kaput"] == "original"
    assert listing.extra["photos"] == [
        "https://intercity2.com/arac-resimleri/34TST808_on_test_big.jpg",
        "https://intercity2.com/arac-resimleri/34TST808_test_0.jpg",
        "https://intercity2.com/arac-resimleri/34TST808_test_1.jpg",
    ]  # the page's own script: storeUrl + 'arac-resimleri/' + name.replace('_original', '_big')
    _assert_kvkk(listing)


def test_detail_204858_replaced_hood_and_count_only_tramer() -> None:
    url = "https://intercity2.com/arac/204858/renault-megane-sedan-joy-1-3-tce-edc-140-faz2"
    listing = IntercitySource(SETTINGS).parse_detail(json.dumps(_json("intercity_detail_204858.json")), url)
    statuses = {d.part: d.status for d in listing.damage}
    assert statuses[Part.HOOD] is PartStatus.REPLACED and statuses[Part.FRONT_LEFT_FENDER] is PartStatus.REPLACED
    assert sum(s is PartStatus.ORIGINAL for s in statuses.values()) == 11
    assert any("Değişmiş" in d.evidence for d in listing.damage if d.part is Part.HOOD)
    assert _facts(listing, FactField.TRAMER) == []  # 'ÇARPMA 2 ADET': amount unknown, never zero
    assert "2 hasar kaydı (çarpma) var, tutarı belirtilmemiş" in _facts(listing, FactField.NOTE)[0].value
    assert (listing.fields["make"], listing.fields["model"]) == ("Renault", "MEGANE")
    _assert_kvkk(listing)


def test_detail_wins_over_list_row_and_ignores_similar_cars() -> None:
    source = IntercitySource(SETTINGS)
    detail = _json("intercity_detail_204808.json")
    url = listing_url(detail)
    source._rows[url] = {**detail, "tahmini_satis_fiyati": "999999", "renk": "SIYAH"}
    listing = source.parse_detail(json.dumps({**detail, "renk": ""}), url)
    assert listing.price_text == "1.080.000 TL"  # detail value wins
    assert listing.fields["color"] == "Siyah"  # empty detail value falls back to the list row
    assert source.parse_detail(json.dumps(detail), "https://intercity2.com/arac/111111/x") is None  # wrong number
    assert source.parse_detail("not json", url) is None
    assert detail["benzer"][0]["no"] != detail["no"]  # 'benzer' (similar cars) is never mapped


@pytest.mark.parametrize(
    ("text", "expected", "note"),
    [
        ("HASAR KAYDI: YOK", {"declared_none": True}, None),
        ("HASAR KAYDI : YOK\n\nKREDİ KARTI İLE ARAÇ SATIŞINDA TUTAR SINIRI BULUNMAMAKTADIR.", {"declared_none": True},
         None),
        ("HASAR KAYDI:  YOK", {"declared_none": True}, None),
        ("HASAR KAYDI BULUNMUYOR", {"declared_none": True}, None),
        ("HASAR KAYDI: 37.984 TL", {"total_tl": 37984, "records": []}, None),
        ("HASAR KAYDI 4.400 TL\n\nKZ1: 19/09/2023 Carpisma 4400TL", {"total_tl": 4400, "records": [
            {"amount_tl": 4400, "year": 2023, "month": 9, "note": "Carpisma"}]}, None),
        ("HASAR KAYDI 0 TL ÇARPMA\nKZ1: 15/12/2025 Carpisma", {"total_tl": 0}, "KZ1 15.12.2025 Carpisma: tutar yazılmamış"),
        ("HASAR KAYDI: ÇARPMA 2 ADET", None, "2 hasar kaydı (çarpma) var, tutarı belirtilmemiş"),
        ("HASAR KAYDI : 5200 TL( SORGULAMA YAPILMADI)", None, "güncel tramer sorgusu yapılmamış"),
        ("KZ1: 18/03/2024 Carpma\nKZ2: 19/02/2024 ERP-Carpma 51343TL", None, "KZ1 18.03.2024 Carpma: tutar yazılmamış"),
        ("KZ2: 19/02/2024 ERP-Carpma 51343TL", {"total_tl": 51343}, None),
        ("HASAR KAYDI: YOK\nKZ1: 01/02/2024 Carpma 1.000 TL", {"total_tl": 1000}, "yazıyor ama kayıt satırları var"),
        ("HASAR KAYDI: belirsiz", None, "tramer notu anlaşılamadı"),
        ("KREDİ KARTI İLE ARAÇ SATIŞINDA TUTAR SINIRI BULUNMAMAKTADIR", None, None),
        ("", None, None),
        # 'AĞIR HASAR KAYDI YOK' is the heavy-damage line, never the tramer header
        ("AĞIR HASAR KAYDI YOK\nHASAR KAYDI: 12.000 TL", {"total_tl": 12000, "declared_none": False}, None),
        ("HASAR KAYDI:\n37.984 TL", {"total_tl": 37984}, None),  # value on the next line
        ("HASAR KAYDI:\nKZ1: 01/02/2024 Carpma 1.000 TL", {"total_tl": 1000}, None),  # a claim line is no value
        ("TRAMER KAYDI YOK", {"declared_none": True}, None),
        ("TRAMER KAYITLARI:\nKZ1: 01/02/2024 Carpma 1.000 TL\nKZ2: 03/04/2024 2.000 TL", {"total_tl": 3000}, None),
        ("TRAMER SORGUSU YAPILMADI", None, "güncel tramer sorgusu yapılmamış"),
    ],
)
def test_tramer_text_variants(text: str, expected: dict | None, note: str | None) -> None:
    info, notes = parse_tramer_text(text + "\n\nSATIŞ DEPARTMANI İLETİŞİM\nHASAR KAYDI: 99.999 TL (personel notu)")
    if expected is None:
        assert info is None
    else:
        data = info.to_jsonable()
        assert {k: data[k] for k in expected} == expected
    if note is None:
        assert notes == []
    else:
        assert any(note in n for n in notes), notes


def test_clean_note_and_fingerprint() -> None:
    row = _json("intercity_search_page1.json")["results"][1]
    assert clean_note(row["ek_bilgiler"]) == ("HASAR KAYDI 0 TL\nKZ1: 18/03/2024 Carpma\nKREDİ KARTI İLE ARAÇ SATIŞINDA TUTAR "
                                              "SINIRI BULUNMAMAKTADIR")
    assert clean_note("Ara: 0530 000 00 01, olur") is None and clean_note(None) is None  # phone line dropped
    # Staff lines outside a 'SATIŞ DEPARTMANI' block go with their name (KVKK), other lines stay.
    other_block = ("HASAR KAYDI: YOK\nSATIŞ DANIŞMANI\nÖRNEK KİŞİ : 0555 000 33 44\nKREDİ KARTI GEÇERLİ")
    assert clean_note(other_block) == "HASAR KAYDI: YOK"
    assert clean_note("HASAR KAYDI: YOK\nTEST PERSONEL 05550001122\nKREDİ KARTI GEÇERLİ") == (
        "HASAR KAYDI: YOK\nKREDİ KARTI GEÇERLİ")
    staff_changed = {**row, "ek_bilgiler": row["ek_bilgiler"].replace("TEST PERSONEL", "BAŞKA PERSONEL")}
    assert row_fingerprint(row) == row_fingerprint(staff_changed)  # staff lines never trigger a refetch
    assert row_fingerprint(row) != row_fingerprint({**row, "tahmini_satis_fiyati": "1050000"})


def test_url_rules() -> None:
    source = IntercitySource(SETTINGS)
    assert source.search_url(1) == f"{SEARCH}?fiyatMin=500000&fiyatMax=2000000&siralama=fiyat-artan&sayfa=1"
    assert source.detail_api_url("204808") == "https://intercity2.com/api/detail/?no=204808"
    assert listing_no("https://intercity2.com/arac/204808/fiat-egea") == "204808"
    assert listing_no("https://www.intercity2.com/arac/204808") == "204808"
    assert listing_no("https://intercity2.com/araclar") is None and listing_no("https://evil.example/arac/1/x") is None
    assert source.is_detail_url("https://intercity2.com/arac/204808/x")
    assert source.is_allowed_url(source.search_url(2)) and source.is_allowed_url(source.detail_api_url("1"))
    for url in ("https://intercity2.com/api/detail/?no=abc", "https://intercity2.com/api/detail/?no=1&x=2",
                "https://intercity2.com/api/filter/", "https://intercity2.com/api/search/?evil=1",
                "https://intercity2.com/api/search/", "https://intercity2.com/arac/204808/x",
                "https://intercity2.com/", "https://intercityportal.com/api/search/?sayfa=1",
                "https://www.sahibinden.com/api/search/?sayfa=1"):
        assert not source.is_allowed_url(url), url
    assert not source.is_allowed_url(source.detail_api_url("1"), documents=True)


# --------------------------------------------------------------------------- runs (MockTransport)


class Site:
    def __init__(self) -> None:
        self.routes: dict[str, Callable[[httpx.Request], httpx.Response]] = {}
        self.fallback: Callable[[httpx.Request], httpx.Response] | None = None
        self.requests: list[str] = []

    def handler(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(str(request.url))
        route = self.routes.get(str(request.url))
        if route is not None:
            return route(request)
        return self.fallback(request) if self.fallback else httpx.Response(404)


async def _no_sleep(_seconds: float) -> None:
    return None


def _client(site: Site) -> httpx.AsyncClient:
    return make_async_client(transport_inner=httpx.MockTransport(site.handler), min_interval_s=0)


def _site(page2_rows: int = 2) -> Site:
    site = Site()
    page1 = _json("intercity_search_page1.json")
    page1["total_page"] = 2
    page2 = {**page1, "current_page": 2, "results": []}
    for i, row in enumerate(page1["results"][:page2_rows]):
        page2["results"].append({**row, "no": str(300000 + i), "tahmini_satis_fiyati": "1295000"})
    source = IntercitySource(SETTINGS)
    site.routes[source.search_url(1)] = lambda _r: httpx.Response(200, json=page1)
    site.routes[source.search_url(2)] = lambda _r: httpx.Response(200, json=page2)
    details = {no: _json(f"intercity_detail_{no}.json") for no in ("204808", "204858")}

    def detail(request: httpx.Request) -> httpx.Response:
        query = parse_qs(urlsplit(str(request.url)).query)
        no = query.get("no", [""])[0]
        if urlsplit(str(request.url)).path != "/api/detail/":
            return httpx.Response(404)
        if no in details:
            return httpx.Response(200, json=details[no])
        return httpx.Response(404)  # gone (an empty JSON answer is tested separately)

    site.fallback = detail
    return site


async def test_run_reads_all_pages_and_fetches_details(db: Database) -> None:
    site = _site()
    async with _client(site) as client:
        source = IntercitySource(SETTINGS, sleep=_no_sleep)
        result = await run_source(source, db=db, client=client)
    assert result.baseline and result.discovered == 17 and result.errors == []
    assert site.requests[:2] == [source.search_url(1), source.search_url(2)]
    assert {listing.source_listing_id for listing in result.listings} == {"204808"}  # 204858 is on page 2 only
    assert len(result.gone) == 16 and result.requests == 2 + 17
    assert all("/api/" in url for url in site.requests)  # the HTML pages are never requested
    health = await repo.get_source_health(db, "intercity")
    assert health["state"] == "ok" and health["expected_gap_s"] == 7200


async def test_budget_changed_prices_and_partial_view(db: Database) -> None:
    site = _site(page2_rows=0)
    async with _client(site) as client:
        first = await run_source(IntercitySource(SETTINGS.model_copy(update={"max_details_per_run": 3}),
                                                 sleep=_no_sleep, first_run_budget=0), db=db, client=client)
        assert first.budget_exhausted and first.backlog == 12 and first.requests == 2 + 3
        second = await run_source(IntercitySource(SETTINGS, sleep=_no_sleep), db=db, client=client)
        assert second.removed == []  # a price-filtered view never reports removals
        page1 = _json("intercity_search_page1.json")
        page1["results"][1]["tahmini_satis_fiyati"] = "1050000"  # 204808 got cheaper
        site.routes[IntercitySource(SETTINGS).search_url(1)] = lambda _r: httpx.Response(200, json=page1)
        cheaper = {**_json("intercity_detail_204808.json"), "tahmini_satis_fiyati": "1050000"}
        site.routes["https://intercity2.com/api/detail/?no=204808"] = lambda _r: httpx.Response(200, json=cheaper)
        third = await run_source(IntercitySource(SETTINGS, sleep=_no_sleep), db=db, client=client)
    assert third.changed_urls == 1 and [l.source_listing_id for l in third.listings] == ["204808"]
    assert third.listings[0].extra["discovery"] == "changed" and third.listings[0].price_text == "1.050.000 TL"


async def test_gone_error_page_and_schema_change(db: Database) -> None:
    site = _site()
    source = IntercitySource(SETTINGS, sleep=_no_sleep)
    async with _client(site) as client:
        site.routes[source.detail_api_url("123")] = lambda _r: httpx.Response(200, json={})
        assert (await source.fetch_outcome(client, "https://intercity2.com/arac/123/x")).status == "gone"  # not listed
        site.routes[source.detail_api_url("124")] = lambda _r: httpx.Response(404)
        assert (await source.fetch_outcome(client, "https://intercity2.com/arac/124/x")).status == "gone"
        site.routes[source.detail_api_url("125")] = lambda _r: httpx.Response(200, text="<html>bakım</html>")
        with pytest.raises(SourceError, match="JSON değil"):  # retried next run, never marked processed
            await source.fetch_outcome(client, "https://intercity2.com/arac/125/x")
        with pytest.raises(SourceError, match="tanınmadı"):
            await source.fetch_outcome(client, "https://intercity2.com/araclar")
        site.routes[source.search_url(1)] = lambda _r: httpx.Response(200, json={"count": 1, "items": []})
        result = await run_source(IntercitySource(SETTINGS, sleep=_no_sleep), db=db, client=client)
    assert "liste alınamadı" in result.errors[0] and "results" in result.errors[0]
    assert (await repo.get_source_health(db, "intercity"))["state"] == "error"


async def test_empty_detail_for_a_listed_car_keeps_the_search_row(db: Database) -> None:
    site = _site(page2_rows=0)
    source = IntercitySource(SETTINGS, sleep=_no_sleep)
    row = _json("intercity_search_page1.json")["results"][0]  # 205006: no detail fixture
    site.routes[source.detail_api_url("205006")] = lambda _r: httpx.Response(200, json={})
    async with _client(site) as client:
        result = await run_source(source, db=db, client=client)
        kept = next(listing for listing in result.listings if listing.source_listing_id == "205006")
        assert kept.url == listing_url(row) and kept.price_text == "970.000 TL" and kept.damage == []
        assert kept.fields["plate"] == "34TST100" and _facts(kept, FactField.TRAMER)[0].value["declared_none"]
        assert any("ekspertiz) alınamadı" in f.value for f in _facts(kept, FactField.NOTE))
        assert listing_url(row) not in result.gone
        _assert_kvkk(kept)
        # The same empty answer for a number outside today's search (a user-sent link) = sold.
        fresh = IntercitySource(SETTINGS, sleep=_no_sleep)
        assert (await fresh.fetch_outcome(client, listing_url(row))).status == "gone"


async def test_user_sent_link_is_fetched_through_the_api() -> None:
    link = parse_link("https://intercity2.com/arac/204808/fiat-egea-sedan-easy-1-6-m-jet-130-dct?utm=x")
    assert (link.kind, link.source, link.listing_id, link.fetchable) == ("corporate", ListingSource.INTERCITY, "204808",
                                                                         True)
    assert "?" not in link.url
    assert parse_link("https://intercity2.com/araclar").fetchable is False
    site = _site()
    async with _client(site) as client:
        listing = await IntercitySource(SETTINGS, sleep=_no_sleep).fetch_detail(client, link.url)
    assert listing is not None and listing.source_listing_id == "204808" and listing.url == link.url
    assert site.requests == ["https://intercity2.com/api/detail/?no=204808"]


def test_registry_uses_the_price_band(settings: Settings) -> None:
    source = build_source("intercity", settings)
    assert isinstance(source, IntercitySource)
    assert (source.price_min, source.price_max) == (settings.price.band_min, settings.price.band_max)
    # research: 3 h; U33 (Toyota only, show all): every 15 min
    assert source.settings.interval_min == 15 and source.settings.max_details_per_run == 10
    assert source.makes == ["Toyota"] and source.settings.show_all is True
    assert "marka=toyota" in source.search_url(1, "Toyota") and "fiyatMin" not in source.search_url(1, "Toyota")
    settings.price.band_min = 900_000
    assert "fiyatMin=900000" in build_source(ListingSource.INTERCITY, settings).search_url(1)
    assert "intercity2.com" in settings.http.corporate_domains
