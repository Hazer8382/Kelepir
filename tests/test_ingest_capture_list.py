"""Extension capture format 1.1 (extension/FORMAT.md): 'Sayfa türü' header, 'LİSTE SATIRLARI'
rows of search-result pages (one alert-row-level listing per row, keyed by the row URL), the car's
own photos ('foto-NN.*') as their own group, and result-page folders '<stamp>_<site>'.

No network: row and photo URLs are parsed as strings only.
"""

from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path

from PIL import Image

from kelepir.config.settings import Settings
from kelepir.core.enums import Channel, FactField, FactSource, ListingSource, SellerType, Visibility
from kelepir.core.models import ProcessResult, RawInput
from kelepir.core.timeutil import tr_tz
from kelepir.ingest.capture import (
    CAPTURE_SCHEMA,
    MARK_LIST,
    MARK_PAGE,
    PAGE_KIND_LIST,
    analysis_files,
    capture_page_kind,
    capture_raw_input,
    capture_stamp_site,
    is_capture_name,
    is_photo_name,
    list_raw_listings,
    looks_like_capture,
    parse_list_line,
    parse_page_text,
    resolve_listing_date,
    split_location,
)
from kelepir.ingest.intake import prepare_input
from kelepir.ingest.watch_folder import FolderWatcher, ProcessedInfo

T0 = datetime(2026, 11, 29, 21, 30, 5, tzinfo=tr_tz())
LIST_URL = "https://www.sahibinden.com/otomobil-toyota-corolla?date=15days&pagingOffset=20"
SAHI_ROW = ("https://www.sahibinden.com/ilan/vasita-otomobil-toyota-corolla-1-8-hybrid-1310352801/detay | "
            "1.8 Hybrid Flame X-Pack - HATASIZ COROLLA HYBRID | 1.150.000 TL | 2020 | 85.000 km | Beyaz | "
            "Konya / Selçuklu | 29 Kasım 2026 | -")
ARABAM_ROW = ("https://www.arabam.com/ilan/galeriden-satilik-renault-megane-1-3-tce-touch/temiz-megane-edc/45794801"
              " | Renault Megane 1.3 TCe Touch EDC | 1.095.000 TL | 2020 | 92.400 km | Beyaz | İstanbul, Kadıköy | "
              "Dün | Galeriden")


def list_page(rows: list[str], *, kind: str = "liste", url: str = LIST_URL) -> str:
    """A result page's sayfa.txt as extension/lib/compose.js buildPageText writes it."""
    lines = [
        f"URL: {url}",
        "Başlık: Toyota Corolla Fiyatları & Modelleri sahibinden.com'da - 2/5",
        "Yakalama zamanı: 2026-11-29T21:30:05+03:00",
        "Kullanıcı notu: -",
        "Site: sahibinden",
        "İlan no: -",
        f"Sayfa türü: {kind}",
        "",
        MARK_PAGE,
        "Toyota Corolla 1.8 Hybrid Flame X-Pack 1.150.000 TL Konya",
        "Sayfa 2 / 5",
        "",
        MARK_LIST,
        "# url | başlık | fiyat | yıl | km | renk | il / ilçe | ilan tarihi | kimden",
        *rows,
    ]
    return "\n".join(lines) + "\n"


# --------------------------------------------------------------------------- sayfa.txt / rows


def test_page_kind_header_and_one_point_zero_default() -> None:
    page = parse_page_text(list_page([SAHI_ROW]))
    assert page is not None and page.kind == PAGE_KIND_LIST and page.is_list
    assert page.captured_at == T0
    assert page.links() == []  # the results page URL is never a listing link
    old = parse_page_text("URL: https://www.sahibinden.com/ilan/1310352887\nSite: sahibinden\n\n"
                          f"{MARK_PAGE}\nmetin\n")
    assert old is not None and old.kind == "ilan" and not old.is_list  # 1.0 capture: no 'Sayfa türü'
    assert capture_page_kind(list_page([])) == "liste" and capture_page_kind("düz metin") is None


def test_list_marker_is_only_honoured_on_result_pages() -> None:
    listing_text = list_page([SAHI_ROW], kind="ilan")
    page = parse_page_text(listing_text)
    assert page is not None and page.list_lines == [] and SAHI_ROW in page.body


def test_parse_list_line_rules() -> None:
    row = parse_list_line(SAHI_ROW)
    assert row is not None
    assert row.url.endswith("1310352801/detay") and row.title.startswith("1.8 Hybrid Flame")
    assert (row.price, row.year, row.km, row.color) == ("1.150.000 TL", "2020", "85.000 km", "Beyaz")
    assert (row.city, row.district, row.listing_date, row.seller) == ("Konya", "Selçuklu", "29 Kasım 2026", None)
    assert parse_list_line("# url | başlık | fiyat | yıl | km | renk | il / ilçe | ilan tarihi | kimden") is None
    assert parse_list_line(SAHI_ROW.rsplit(" | ", 1)[0]) is None  # 8 columns: malformed
    assert parse_list_line("javascript:alert(1) | a | b | c | d | e | f | g | h") is None


def test_split_location_and_relative_dates() -> None:
    assert split_location("Konya / Selçuklu") == ("Konya", "Selçuklu")
    assert split_location("İstanbul, Kadıköy") == ("İstanbul", "Kadıköy")
    assert split_location("Ankara") == ("Ankara", None) and split_location(None) == (None, None)
    for shown, expected in (("Bugün", "2026-11-29"), ("Bugün 13:45", "2026-11-29"), ("Dün", "2026-11-28"),
                            ("3 gün önce", "2026-11-26"), ("2 hafta önce", "2026-11-15"),
                            ("5 saat önce", "2026-11-29"), ("29 Kasım 2026", "2026-11-29"),
                            ("28.11.2026", "2026-11-28"), ("27 Kasım", "2026-11-27"), ("2026-11-20", "2026-11-20")):
        assert resolve_listing_date(shown, T0) == expected, shown
    january = datetime(2027, 1, 2, 10, 0, tzinfo=tr_tz())
    assert resolve_listing_date("30 Aralık", january) == "2026-12-30"  # never a date in the future
    assert resolve_listing_date("yakında", T0) is None and resolve_listing_date(None, T0) is None


def test_list_rows_become_row_level_listings_keyed_by_their_urls() -> None:
    rent = ("https://www.sahibinden.com/ilan/vasita-otomobil-renault-clio-1310350000/detay | Clio 1.0 TCe X-Tronic | "
            "985.000 TL | 2022 | 61.000 km | Gri | Ankara / Çankaya | 3 gün önce | Rent a Car'dan")
    no_id = "https://www.sahibinden.com/otomobil-toyota | Vitrin | 1.000.000 TL | - | - | - | - | - | -"
    other = ("https://www.letgo.com/item/corolla-hybrid-iid-1234567 | Corolla Hybrid | 1.120.000 TL | 2019 | - | - | "
             "Konya | Bugün | Sahibinden")
    renew = ("https://renewturkiye.com/ilan/renault-clio-1.0-tce-365111 | Clio 1.0 TCe | 1.010.000 TL | 2022 | "
             "45.000 km | Beyaz | Konya | Bugün | -")
    page = parse_page_text(list_page([SAHI_ROW, ARABAM_ROW, rent, SAHI_ROW, no_id, other, renew]))
    assert page is not None
    rows = list_raw_listings(page)
    keys = [(r.source, r.source_listing_id) for r in rows]
    assert keys == [(ListingSource.SAHIBINDEN, "1310352801"), (ListingSource.ARABAM, "45794801"),
                    (ListingSource.SAHIBINDEN, "1310350000"), (ListingSource.OTHER, "www.letgo.com:1234567"),
                    (ListingSource.RENEW, "365111")]  # duplicate row once, id-less marketplace row skipped
    first, arabam, clio = rows[0], rows[1], rows[2]
    assert all(r.visibility is Visibility.ALERT_ONLY and r.row_level and r.channel is Channel.USER_SCREEN
               for r in rows)
    assert all(r.observed_at == T0 for r in rows)  # the capture time, not the processing time
    assert first.url == SAHI_ROW.split(" | ")[0]
    assert first.title.startswith("1.8 Hybrid Flame") and first.price_text == "1.150.000 TL"
    assert first.fields == {"year": "2020", "km": "85.000 km", "color": "Beyaz", "city": "Konya",
                            "district": "Selçuklu", "listing_date": "2026-11-29"}
    assert first.seller_type is SellerType.UNKNOWN and first.extra["liste_satiri"] is True
    assert arabam.seller_type is SellerType.GALLERY and arabam.fields["listing_date"] == "2026-11-28"
    assert (arabam.fields["city"], arabam.fields["district"]) == ("İstanbul", "Kadıköy")
    assert clio.seller_type is SellerType.GALLERY and clio.fields["listing_date"] == "2026-11-26"
    fleet = [f for f in clio.facts if f.field == FactField.FLEET_RENTAL.value]
    assert fleet and fleet[0].value is True and fleet[0].source is FactSource.LISTING  # U1: a warning, not a reject
    assert rows[3].seller_type is SellerType.PRIVATE


def test_list_rows_need_a_result_page() -> None:
    listing_page = parse_page_text(list_page([SAHI_ROW], kind="ilan"))
    assert listing_page is not None and list_raw_listings(listing_page) == []


# --------------------------------------------------------------------------- folders and files


def test_result_page_folder_names_and_photo_files(tmp_path: Path) -> None:
    assert is_capture_name("20261129-213005_sahibinden")  # result page: no listing id
    assert capture_stamp_site("20261129-213005_sahibinden") == ("20261129-213005", "sahibinden")
    assert capture_stamp_site("20261129-213005_arabam_45794801") == ("20261129-213005", "arabam")
    assert capture_stamp_site("Ekran görüntüleri") is None
    for name in ("foto-01.jpg", "foto-12.webp", "foto-03 (1).png", "FOTO-04.AVIF"):
        assert is_photo_name(name), name
    for name in ("foto.jpg", "ekran-01.jpg", "foto-01.pdf", "fotograf-01.jpg"):
        assert not is_photo_name(name), name
    folder = tmp_path / "ilanim"
    assert looks_like_capture(folder, [folder / "foto-02.jpg"])
    files = [tmp_path / n for n in ("meta.json", "foto-02.jpg", "ekspertiz-1.pdf", "foto-01.webp", "ekran-01.jpg",
                                    "sayfa.txt", "not.txt")]
    assert [p.name for p in analysis_files(files)] == [
        "sayfa.txt", "ekran-01.jpg", "ekspertiz-1.pdf", "foto-01.webp", "foto-02.jpg", "not.txt"]


def _write_list_capture(root: Path, rows: list[str], *, shots: int = 2) -> Path:
    folder = root / "20261129-213005_sahibinden"
    folder.mkdir(parents=True)
    (folder / "sayfa.txt").write_text(list_page(rows), encoding="utf-8")
    for i in range(1, shots + 1):
        Image.new("RGB", (1200, 900), (30 * i, 30, 30)).save(folder / f"ekran-{i:02d}.jpg", format="JPEG")
    meta = {"schema": CAPTURE_SCHEMA, "capture_id": folder.name, "url": LIST_URL, "site": "sahibinden",
            "listing_id": None, "title": "Toyota Corolla", "captured_at": "2026-11-29T21:30:05+03:00", "note": "",
            "files": [{"name": "sayfa.txt", "kind": "text", "bytes": 1}], "report_links": [], "json_ld": [],
            "og": {}, "errors": [], "extension_version": "1.1.0"}
    (folder / "meta.json").write_text(json.dumps(meta, ensure_ascii=False), encoding="utf-8")
    return folder


def test_capture_raw_input_of_a_result_page_has_no_links(tmp_path: Path) -> None:
    folder = _write_list_capture(tmp_path, [SAHI_ROW])
    meta = json.loads((folder / "meta.json").read_text(encoding="utf-8"))
    raw = capture_raw_input(folder, sorted(folder.iterdir()), meta=meta, received_at=T0)
    assert raw.links == []  # meta.url is the results page: never a listing link
    fallback = capture_raw_input(folder, sorted(folder.iterdir()), meta=None, received_at=T0)
    assert fallback.links == []


async def test_prepare_result_page_capture(tmp_path: Path, settings: Settings) -> None:
    folder = _write_list_capture(tmp_path / "gelen", [SAHI_ROW, ARABAM_ROW])
    meta = json.loads((folder / "meta.json").read_text(encoding="utf-8"))
    raw = capture_raw_input(folder, sorted(folder.iterdir()), meta=meta, received_at=T0)
    prepared = await prepare_input(raw, workdir=tmp_path / "data" / "analiz" / "_gelen_l", settings=settings)
    assert prepared.page_kind == "liste" and prepared.is_list_capture
    assert [r.source_listing_id for r in prepared.list_rows] == ["1310352801", "45794801"]
    assert prepared.raw_listing is None  # a results page is never one listing
    assert not prepared.needs_extract and prepared.links == []  # rows parsed: screenshots are evidence only
    assert len(prepared.images) == 2
    assert any("2 ilan satırı okundu" in m for m in prepared.messages)


async def test_result_page_without_readable_rows_falls_back_to_extract(tmp_path: Path, settings: Settings) -> None:
    folder = _write_list_capture(tmp_path / "gelen", ["https://www.sahibinden.com/x | bozuk satır"])
    raw = capture_raw_input(folder, sorted(folder.iterdir()), meta=None, received_at=T0)
    prepared = await prepare_input(raw, workdir=tmp_path / "w", settings=settings)
    assert prepared.list_rows == [] and prepared.needs_extract  # EXTRACT reads the screenshots instead
    assert any("satırı okunamadı; ekran görüntüleri okunacak" in m for m in prepared.messages)


async def test_watch_folder_names_a_result_page_after_the_capture(tmp_path: Path) -> None:
    watch, done = tmp_path / "gelen", tmp_path / "islenen"
    _write_list_capture(watch, [SAHI_ROW])
    received: list[RawInput] = []
    reports: list[RawInput] = []

    async def handler(raw: RawInput) -> ProcessResult:
        received.append(raw)
        return ProcessResult(listing_ids=[7, 8], messages=["Bu ekrandaki 2 ilandan 1 tanesine bak: ..."])

    async def report(raw: RawInput, result: ProcessResult) -> ProcessedInfo:
        reports.append(raw)
        return ProcessedInfo(label="corolla-2020", listing_id="1310352801", report_html="<html></html>")

    clock = [1_000_000.0]
    watcher = FolderWatcher(watch, done, handler, report_provider=report, clock=lambda: clock[0])
    assert watcher.scan_once() == []  # first sighting
    clock[0] += 20
    raws = watcher.scan_once()
    assert len(raws) == 1 and raws[0].links == []
    dest = await watcher.process(raws[0])
    assert dest is not None and dest.name.endswith("_liste-sahibinden_20261129-213005")
    assert reports == []  # one result page = many listings: no single-listing report
    assert not (dest / "rapor.html").exists()
    assert "1 tanesine bak" in (dest / "sonuc.txt").read_text(encoding="utf-8")
    assert (dest / "sayfa.txt").exists() and (dest / "meta.json").exists()
