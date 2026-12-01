"""TSB kasko list: parsing (both XLSX encodings), import into tsb_file/tsb_value, revisions,
freshness and the GetMonthList -> GetInsuranceDataArchiveFile -> XLSX flow (mocked; one live
test marked ``network`` talks to tsb.org.tr only)."""

from __future__ import annotations

import zipfile
from datetime import datetime
from pathlib import Path

import httpx
import openpyxl
import pytest
from helpers_valuation import SAMPLE_ROWS, TITLE, write_inline_xlsx, write_shared_xlsx

from kelepir.config.settings import Settings
from kelepir.core.errors import NotReadyError
from kelepir.core.timeutil import tr_tz
from kelepir.db.connection import Database
from kelepir.net.http import make_async_client
from kelepir.valuation import tsb
from kelepir.valuation.tsb import (
    TsbError,
    availability_from_rows,
    month_label_tr,
    parse_month_label,
    parse_rows,
    parse_xlsx,
    rev_from_name,
    smooth_k,
)

EXPECTED_VALUES = sum(len(r[4]) for r in SAMPLE_ROWS)


def _at(y: int, m: int, d: int) -> datetime:
    return datetime(y, m, d, 12, 0, tzinfo=tr_tz())


# --------------------------------------------------------------------------- parsing


def test_parse_inline_encoding(tmp_path: Path) -> None:
    path = write_inline_xlsx(tmp_path / "202611R3.xlsx")
    with zipfile.ZipFile(path) as zf:
        assert "xl/sharedStrings.xml" not in zf.namelist()
        assert 't="inlineStr"' in zf.read("xl/worksheets/sheet1.xml").decode("utf-8")
    title, rows = parse_xlsx(path)
    assert title == TITLE
    assert len(rows) == len(SAMPLE_ROWS)
    by_key = {(r.brand_code, r.type_code): r for r in rows}
    dream = by_key[(144, 1282)]
    assert dream.brand_name == "TOYOTA"
    assert dream.type_name == "COROLLA 1.8 HYBRID DREAM E-CVT"
    assert dream.values == {2019: 1481372, 2020: 1499955, 2021: 1573924, 2022: 1721407}
    assert by_key[(53, 2228)].values == {}  # zero cells dropped
    assert by_key[(3, 210)].values == {2012: 528128}
    assert sum(len(r.values) for r in rows) == EXPECTED_VALUES


def test_parse_shared_strings_encoding_gives_same_rows(tmp_path: Path) -> None:
    shared = write_shared_xlsx(tmp_path / "202512R5.xlsx")
    with zipfile.ZipFile(shared) as zf:
        assert "xl/sharedStrings.xml" in zf.namelist()
        sheet_xml = zf.read("xl/worksheets/sheet1.xml").decode("utf-8")
        assert 't="s"' in sheet_xml and "inlineStr" not in sheet_xml
    inline = write_inline_xlsx(tmp_path / "202611R3.xlsx")
    title_s, rows_s = parse_xlsx(shared)
    title_i, rows_i = parse_xlsx(inline)
    assert title_s == title_i == TITLE
    assert rows_s == rows_i


def test_parse_finds_sheet_by_name_and_header_anywhere_in_first_rows(tmp_path: Path) -> None:
    wb = openpyxl.Workbook()
    wb.active.title = "Kapak"
    wb.active.append(["başka sayfa"])
    ws = wb.create_sheet("SMARKA")
    ws.append([])
    ws.append(["Aralık 2025"])
    ws.append(["marka kodu", "TİP KODU", "Marka Adı", "Tip Adı", 2025.0, "2024"])
    ws.append(["144", 1282.0, "TOYOTA", "COROLLA 1.8 HYBRID DREAM E-CVT", "1.421.454", 0])
    ws.append([None, None, None, None, None, None])
    path = tmp_path / "x.xlsx"
    wb.save(path)
    title, rows = parse_xlsx(path)
    assert title == "Aralık 2025"
    assert len(rows) == 1
    assert (rows[0].brand_code, rows[0].type_code, rows[0].values) == (144, 1282, {2025: 1421454})


def test_parse_rows_without_title_row() -> None:
    title, rows = parse_rows(
        [("Marka Kodu", "Tip Kodu", "Marka Adı", "Tip Adı", "2026"), ("100", "1449", "TOFAS-FIAT", "EGEA", 1000)]
    )
    assert title == ""
    assert rows[0].values == {2026: 1000}


def test_parse_without_header_raises(tmp_path: Path) -> None:
    wb = openpyxl.Workbook()
    wb.active.append(["sadece", "veri"])
    path = tmp_path / "bad.xlsx"
    wb.save(path)
    with pytest.raises(TsbError):
        parse_xlsx(path)


def test_parse_non_xlsx_raises(tmp_path: Path) -> None:
    path = tmp_path / "202611R3.xlsx"
    path.write_bytes(b"<html>not a workbook</html>")
    with pytest.raises(TsbError):
        parse_xlsx(path)


@pytest.mark.parametrize(
    ("label", "expected"),
    [
        ("Kasım 2026", (2026, 11)),
        ("KASIM 2026", (2026, 11)),
        ("Aralık 2025", (2025, 12)),
        ("Ocak  2027", (2027, 1)),
        ("2026-11", (2026, 11)),
        ("11/2026", (2026, 11)),
        ("Smarka", None),
        ("", None),
        (None, None),
    ],
)
def test_parse_month_label(label: str | None, expected: tuple[int, int] | None) -> None:
    assert parse_month_label(label) == expected


@pytest.mark.parametrize(
    ("name", "expected"),
    [
        ("/content/InsuranceExcelFiles/202611R3.xlsx", "202611R3"),
        ("202611R3_20261129.xlsx", "202611R3"),
        ("202512r6.xlsx", "202512R6"),
        ("kasko_listesi.xlsx", None),
        ("202613R1.xlsx", None),
        (None, None),
    ],
)
def test_rev_from_name(name: str | None, expected: str | None) -> None:
    assert rev_from_name(name) == expected


def test_smooth_k_clips_isolated_spikes_only() -> None:
    spike = {2019: 1_000_000, 2020: 1_400_000, 2021: 1_100_000}
    value, changed = smooth_k(spike, 2020)
    assert changed and value == pytest.approx((1_000_000 * 1_100_000) ** 0.5 * 2.718281828459045 ** 0.12, abs=1)
    assert smooth_k(spike, 2019) == (1_000_000, False)  # its neighbours' step is implausible (-24 %)
    hb_dream = {2020: 1_375_785, 2021: 1_861_045, 2022: 2_035_000}  # 202611R3, one-sided spike
    value, changed = smooth_k(hb_dream, 2020)
    assert changed and 1_480_000 < value < 1_540_000
    assert smooth_k(hb_dream, 2021) == (1_861_045, False)
    dream = {2019: 1_481_372, 2020: 1_499_955, 2021: 1_573_924, 2022: 1_721_407}
    assert all(smooth_k(dream, y) == (dream[y], False) for y in dream)
    chr_flame = {2019: 1_131_000, 2020: 1_477_000}  # two cells: cannot tell which one is noisy
    assert smooth_k(chr_flame, 2019) == (1_131_000, False)
    assert smooth_k(chr_flame, 2018) == (None, False)


def test_month_label_tr_and_availability_from_rows(tmp_path: Path) -> None:
    assert month_label_tr("2026-11") == "Kasım 2026"
    _, rows = parse_xlsx(write_inline_xlsx(tmp_path / "202611R3.xlsx"))
    matrix = availability_from_rows(rows)
    assert matrix["144-1282"] == {2019, 2020, 2021, 2022}
    assert matrix["100-1383"] == {2021}
    assert "53-2228" not in matrix  # no values -> no availability


# --------------------------------------------------------------------------- database


async def test_import_and_queries(db: Database, tmp_path: Path) -> None:
    path = write_inline_xlsx(tmp_path / "202611R3_20261129.xlsx")
    result = await tsb.import_xlsx(db, path)
    assert (result.rev, result.month, result.rows, result.values) == ("202611R3", "2026-11", len(SAMPLE_ROWS),
                                                                        EXPECTED_VALUES)
    assert not result.already_imported
    assert len(result.sha256) == 64
    assert await tsb.latest_rev(db) == "202611R3"
    assert await tsb.get_k(db, 144, 1282, 2022) == 1721407
    assert await tsb.get_k(db, 144, 1282, 2022, rev="202611R3") == 1721407
    assert await tsb.get_k(db, 144, 1282, 2018) is None
    assert await tsb.get_k_by_key(db, "122-1243", 2021) == 1250812
    assert await tsb.get_k_by_key(db, "bogus", 2021) is None
    assert await tsb.brand_codes_for_make(db, "Renault") == [122, 123]
    assert await tsb.brand_codes_for_make(db, "FIAT") == [100]
    assert await tsb.brand_codes_for_make(db, "Toyota") == [144]
    assert await tsb.brand_codes_for_make(db, "Tesla") == []
    matrix = await tsb.availability(db, brand_codes=[144])
    assert matrix["144-1282"] == {2019, 2020, 2021, 2022}
    assert all(key.startswith("144-") for key in matrix)

    again = await tsb.import_xlsx(db, path)
    assert again.already_imported and again.values == EXPECTED_VALUES
    assert await db.fetchval("SELECT COUNT(*) FROM tsb_value") == EXPECTED_VALUES


async def test_newer_revision_of_same_month_prunes_older_values(db: Database, tmp_path: Path) -> None:
    r2_rows = [(144, 1282, "TOYOTA", "COROLLA 1.8 HYBRID DREAM E-CVT", {2022: 1_700_000}),
               (144, 1999, "TOYOTA", "ONLY IN R2", {2022: 1_000_000})]
    r3_rows = [(144, 1282, "TOYOTA", "COROLLA 1.8 HYBRID DREAM E-CVT", {2022: 1_721_407})]
    oct_rows = [(144, 1282, "TOYOTA", "COROLLA 1.8 HYBRID DREAM E-CVT", {2022: 1_650_000, 2012: 400_000})]
    await tsb.import_xlsx(db, write_inline_xlsx(tmp_path / "202611R2.xlsx", r2_rows))
    assert await tsb.get_k(db, 144, 1282, 2022) == 1_700_000
    await tsb.import_xlsx(db, write_inline_xlsx(tmp_path / "202611R3.xlsx", r3_rows))
    assert await tsb.latest_rev(db) == "202611R3"
    assert await tsb.get_k(db, 144, 1282, 2022) == 1_721_407
    assert await db.fetchval("SELECT COUNT(*) FROM tsb_value WHERE file_rev = '202611R2'") == 0
    assert await db.fetchval("SELECT COUNT(*) FROM tsb_file") == 2  # file history kept
    # an older month never becomes 'latest' but fills gaps (e.g. a model year dropped later)
    await tsb.import_xlsx(db, write_inline_xlsx(tmp_path / "202610R2.xlsx", oct_rows, title="Ekim 2026"))
    assert await tsb.latest_rev(db) == "202611R3"
    assert await tsb.get_k(db, 144, 1282, 2022) == 1_721_407
    assert await tsb.get_k(db, 144, 1282, 2012) == 400_000
    assert await tsb.k_history(db, 144, 1282, 2022) == {2026: 1_721_407}


async def test_k_history_uses_newest_file_per_year(db: Database, tmp_path: Path) -> None:
    rows_2025 = [(144, 1282, "TOYOTA", "COROLLA 1.8 HYBRID DREAM E-CVT", {2022: 1_631_315})]
    rows_2026 = [(144, 1282, "TOYOTA", "COROLLA 1.8 HYBRID DREAM E-CVT", {2022: 1_721_407})]
    await tsb.import_xlsx(db, write_inline_xlsx(tmp_path / "202512R6.xlsx", rows_2025, title="Aralık 2025"))
    await tsb.import_xlsx(db, write_inline_xlsx(tmp_path / "202611R3.xlsx", rows_2026))
    assert await tsb.k_history(db, 144, 1282, 2022) == {2025: 1_631_315, 2026: 1_721_407}


async def test_user_file_without_revision_gets_synthetic_rev(db: Database, tmp_path: Path) -> None:
    result = await tsb.import_xlsx(db, write_shared_xlsx(tmp_path / "kasko_listesi.xlsx"))
    assert result.rev.startswith("202611U") and len(result.rev) == len("202611U") + 8
    assert result.month == "2026-11"
    # an official revision of the same month wins over the user file
    await tsb.import_xlsx(db, write_inline_xlsx(tmp_path / "202611R1.xlsx"))
    assert await tsb.latest_rev(db) == "202611R1"
    assert await db.fetchval("SELECT COUNT(*) FROM tsb_value WHERE file_rev = ?", (result.rev,)) == 0


async def test_import_refuses_empty_list(db: Database, tmp_path: Path) -> None:
    path = write_inline_xlsx(tmp_path / "202611R9.xlsx", [(53, 2228, "FORD", "ECOSPORT", {})])
    with pytest.raises(TsbError):
        await tsb.import_xlsx(db, path)
    assert await tsb.latest_rev(db) is None


async def test_freshness(db: Database, tmp_path: Path, settings: Settings) -> None:
    empty = await tsb.freshness(db, settings=settings)
    assert empty.stale and empty.rev is None
    await tsb.import_xlsx(db, write_inline_xlsx(tmp_path / "202611R3.xlsx"))
    fresh = await tsb.freshness(db, settings=settings, at=_at(2026, 11, 29))
    assert (fresh.rev, fresh.month, fresh.age_days, fresh.stale) == ("202611R3", "2026-11", 14, False)
    assert "Kasım 2026" in fresh.message
    stale = await tsb.freshness(db, settings=settings, at=_at(2027, 1, 10))
    assert stale.stale and stale.age_days == 56
    assert "gündür yeni liste yok" in stale.message


# --------------------------------------------------------------------------- network flow (mocked)

MONTH_LIST = [
    {"MonthOrder": 1, "Name": "Ocak", "Id": 2}, {"MonthOrder": 2, "Name": "Şubat", "Id": 3},
    {"MonthOrder": 3, "Name": "Mart", "Id": 4}, {"MonthOrder": 4, "Name": "Nisan", "Id": 5},
    {"MonthOrder": 5, "Name": "Mayıs", "Id": 6}, {"MonthOrder": 6, "Name": "Haziran", "Id": 7},
    {"MonthOrder": 7, "Name": "Temmuz", "Id": 8}, {"MonthOrder": 8, "Name": "Ağustos", "Id": 9},
    {"MonthOrder": 9, "Name": "Eylül", "Id": 10}, {"MonthOrder": 10, "Name": "Ekim", "Id": 1},
    {"MonthOrder": 11, "Name": "Kasım", "Id": 11}, {"MonthOrder": 12, "Name": "Aralık", "Id": 12},
]  # fmt: skip


class FakeTsb:
    """Mimics the three TSB endpoints (shapes verified 2026-11-29)."""

    def __init__(self, xlsx: bytes, published: dict[tuple[int, int], str]) -> None:
        self.xlsx = xlsx
        self.published = published  # (Year, MonthId) -> path
        self.seen: list[httpx.Request] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.seen.append(request)
        path = request.url.path
        if path == "/InsuranceData/GetMonthList":
            return httpx.Response(200, json=MONTH_LIST)
        if path == "/InsuranceData/GetInsuranceDataArchiveFile":
            key = (int(request.url.params["Year"]), int(request.url.params["MonthId"]))
            published = self.published.get(key)
            if published is None:  # TSB answers the literal JSON null
                return httpx.Response(200, content=b"null", headers={"content-type": "application/json"})
            return httpx.Response(200, json=published)
        if path.startswith("/content/InsuranceExcelFiles/"):
            return httpx.Response(200, content=self.xlsx)
        return httpx.Response(404)

    def downloads(self) -> int:
        return sum(1 for r in self.seen if r.url.path.endswith(".xlsx"))


async def test_fetch_month_list_and_archive_path(tmp_path: Path) -> None:
    fake = FakeTsb(b"", {(2026, 11): "/content/InsuranceExcelFiles/202611R3.xlsx"})
    async with make_async_client(transport_inner=httpx.MockTransport(fake), min_interval_s=0) as client:
        months = await tsb.fetch_month_list(client, base_url="https://www.tsb.org.tr", year=2026)
        by_name = {m.label: m for m in months}
        assert len(months) == 12
        assert (by_name["Kasım"].month_id, by_name["Kasım"].calendar_month) == (11, 11)
        assert (by_name["Ekim"].month_id, by_name["Ekim"].calendar_month) == (1, 10)  # Id is not the month
        assert (by_name["Ocak"].month_id, by_name["Ocak"].calendar_month, by_name["Ocak"].year) == (2, 1, 2026)
        path = await tsb.fetch_archive_path(client, base_url="https://www.tsb.org.tr", year=2026, month_id=11)
        assert path == "/content/InsuranceExcelFiles/202611R3.xlsx"
        with pytest.raises(NotReadyError):
            await tsb.fetch_archive_path(client, base_url="https://www.tsb.org.tr", year=2026, month_id=12)
    assert {r.url.host for r in fake.seen} == {"www.tsb.org.tr"}


async def test_check_for_updates_falls_back_to_previous_month_and_is_idempotent(
    db: Database, tmp_path: Path, settings: Settings
) -> None:
    xlsx = write_inline_xlsx(tmp_path / "src.xlsx").read_bytes()
    fake = FakeTsb(xlsx, {(2026, 11): "/content/InsuranceExcelFiles/202611R3.xlsx"})  # December: null
    dest = tmp_path / "tsb"
    async with make_async_client(transport_inner=httpx.MockTransport(fake), min_interval_s=0) as client:
        results = await tsb.check_for_updates(db, client, settings=settings, dest_dir=dest, at=_at(2026, 12, 5))
        assert [r.rev for r in results] == ["202611R3"]
        assert (dest / "202611R3_20261205.xlsx").exists()
        assert await tsb.get_k(db, 144, 1282, 2020) == 1499955
        again = await tsb.check_for_updates(db, client, settings=settings, dest_dir=dest, at=_at(2026, 12, 12))
        assert again == []
    assert fake.downloads() == 1
    asked = [(r.url.params.get("Year"), r.url.params.get("MonthId")) for r in fake.seen
             if r.url.path.endswith("GetInsuranceDataArchiveFile")]
    assert asked == [("2026", "12"), ("2026", "11"), ("2026", "12"), ("2026", "11")]


async def test_check_for_updates_current_month_known_skips_previous(
    db: Database, tmp_path: Path, settings: Settings
) -> None:
    xlsx = write_inline_xlsx(tmp_path / "src.xlsx").read_bytes()
    fake = FakeTsb(xlsx, {(2026, 11): "/content/InsuranceExcelFiles/202611R3.xlsx",
                          (2026, 1): "/content/InsuranceExcelFiles/202610R2.xlsx"})
    async with make_async_client(transport_inner=httpx.MockTransport(fake), min_interval_s=0) as client:
        await tsb.check_for_updates(db, client, settings=settings, dest_dir=tmp_path / "tsb", at=_at(2026, 11, 29))
    asked = [r.url.params.get("MonthId") for r in fake.seen if r.url.path.endswith("GetInsuranceDataArchiveFile")]
    assert asked == ["11"]  # October (Id 1) is never requested once November exists


async def test_download_rejects_non_xlsx(tmp_path: Path) -> None:
    fake = FakeTsb(b"<html>error</html>", {})
    async with make_async_client(transport_inner=httpx.MockTransport(fake), min_interval_s=0) as client:
        with pytest.raises(TsbError):
            await tsb.download_xlsx(client, base_url="https://www.tsb.org.tr",
                                    path="/content/InsuranceExcelFiles/202611R3.xlsx", dest_dir=tmp_path)
        with pytest.raises(TsbError):
            await tsb.download_xlsx(client, base_url="https://www.tsb.org.tr", path="/etc/passwd", dest_dir=tmp_path)


# --------------------------------------------------------------------------- live (opt-in)


@pytest.mark.network
async def test_live_download_current_tsb_month(db: Database, tmp_path: Path, settings: Settings) -> None:
    """Downloads the newest TSB list from tsb.org.tr (never sahibinden/arabam) and finds the
    'COROLLA 1.8 HYBRID' rows."""
    results = await tsb.update_from_tsb(db, settings=settings, dest_dir=tmp_path / "tsb")
    assert len(results) == 1 and results[0].values > 50_000
    rows = await db.fetchall(
        "SELECT type_code, type_name, model_year, amount FROM tsb_value "
        "WHERE brand_code = 144 AND type_name LIKE 'COROLLA 1.8 HYBRID%'"
    )
    assert rows, "COROLLA 1.8 HYBRID rows missing"
    dream_2020 = [r["amount"] for r in rows if r["type_name"] == "COROLLA 1.8 HYBRID DREAM E-CVT"
                  and r["model_year"] == 2020]
    assert dream_2020 and 1_000_000 < dream_2020[0] < 3_000_000
