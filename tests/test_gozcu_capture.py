"""Gözcü (decisions.md U12, extension 1.2): browser-only links, capture headers, status and row files.

Pure parsing only: no network (the browser-only sites are never requested), no data dir.
"""

from __future__ import annotations

import json
from datetime import datetime, time
from pathlib import Path

import httpx
import pytest
from pydantic import ValidationError

from kelepir.config.loader import load_settings
from kelepir.config.settings import GozcuSection, Settings, parse_hours
from kelepir.core.enums import ListingSource, SellerType
from kelepir.core.models import RawListing
from kelepir.core.timeutil import tr_tz
from kelepir.ingest import gozcu
from kelepir.ingest.capture import (
    gozcu_photo_id,
    is_gozcu_rows_name,
    is_gozcu_status_name,
    list_raw_listings,
    looks_like_capture,
    parse_page_text,
    row_identity,
    site_source,
)
from kelepir.ingest.gozcu import (
    KIND_DETAIL,
    KIND_LIST,
    KIND_STATUS,
    TabState,
    active_window_start,
    gozcu_kind,
    normalize_state,
    parse_status,
    read_json_file,
    read_rows,
    row_detail_queued,
    row_key,
    row_photos,
    rows_json_lines,
    site_key,
)
from kelepir.ingest.links import (
    BROWSER_ONLY_FETCH_DENYLIST,
    checklist_message,
    extract_links,
    is_browser_only_url,
    parse_link,
)
from kelepir.net.http import ForbiddenDomainError, make_async_client

AT = datetime(2026, 11, 30, 21, 30, 5, tzinfo=tr_tz())
SAHIBINDEN_ROW = ("https://www.sahibinden.com/ilan/vasita-otomobil-toyota-corolla-1-8-hybrid-dream-1310352801/detay"
                  " | Toyota Corolla 1.8 Hybrid Dream - TEMİZ | 990.000 TL | 2020 | 85.000 km | Beyaz | "
                  "Konya / Selçuklu | Bugün | Sahibinden")
ARABAM_URL = "https://www.arabam.com/ilan/galeriden-satilik-renault-megane-1-3-tce-touch/temiz/45794801"
# Links of the Gözcü sites the user removed (U20, and U22: the Gözcü keeps only sahibinden and arabam).
BORUSAN_URL = "https://www.borusannext.com/tr/ikinci-el/renault-megane-1-3-tce-touch-sedan-2020?id=541499"
SPOTICAR_URL = "https://www.spoticar.com.tr/ikinci-el-araclar/peugeot-3008-1-5-bluehdi-eat8-allure-istanbul-123456"
REMOVED_URL = "https://carvak.com/tr/ikinci-el/renault-megane-1-3-tce-touch-sedan-2020?id=541499"  # U20: removed
REMOVED_URLS = (REMOVED_URL, BORUSAN_URL, SPOTICAR_URL)


def gozcu_page(rows: list[str], *, initial: bool = False, gozcu_flag: str = "evet", site: str = "sahibinden") -> str:
    header = ["URL: https://www.sahibinden.com/toyota-corolla?sorting=date_desc", "Başlık: Corolla",
              "Yakalama zamanı: 2026-11-30T21:30:05+03:00", "Kullanıcı notu: -", f"Site: {site}", "İlan no: -",
              "Sayfa türü: liste", f"Gözcü: {gozcu_flag}"]
    if initial:
        header.append("Gözcü ilk tarama: evet")
    return ("\n".join(header) + "\n\n--- SAYFA METNİ ---\nsonuç\n\n--- LİSTE SATIRLARI ---\n"
            "# url | başlık | fiyat | yıl | km | renk | il / ilçe | ilan tarihi | kimden\n" + "\n".join(rows) + "\n")


# --------------------------------------------------------------------------- browser-only links


@pytest.mark.parametrize("url", [
    *REMOVED_URLS, "https://m.borusannext.com/x",
    "https://www.borusannext.com/ikinci-el/bmw/3-serisi/320i-edition-m-sport-2021/10048211",
    "https://www.spoticar.com.tr/arac/volkswagen-passat-1-5-tsi-business-dsg-2021?ilanNo=77412",
])
def test_links_of_the_removed_gozcu_sites_are_never_a_source(url: str) -> None:
    """U20, U22: a link to a removed Gözcü site is a denied 'marketplace' link of source other: never
    fetched (kelepir.net.http keeps refusing the host), no listing id, no row listing of its own."""
    info = parse_link(url)
    assert info.kind == "marketplace" and info.source is ListingSource.OTHER and info.listing_id is None
    assert info.fetchable is False and is_browser_only_url(url)
    assert row_identity(url) is None


def test_browser_only_sources_are_the_two_gozcu_sites() -> None:
    """U22: the Gözcü watches sahibinden and arabam only; the removed sites (U20, U22) are no source
    at all any more (no ListingSource value; old raw strings are only filtered)."""
    browser_only = {s.value for s in ListingSource if s.is_browser_only}
    assert browser_only == {"sahibinden", "arabam"}
    for removed in ("dod", "carvak", "kavak", "borusannext", "borusan", "borusan-next", "spoticar"):
        assert site_source(removed) is ListingSource.OTHER
        assert removed not in {s.value for s in ListingSource}
    assert parse_link(REMOVED_URL).fetchable is False  # still never requested (kelepir.net.http)
    assert parse_link(REMOVED_URL).source is ListingSource.OTHER


def test_bare_links_of_the_removed_sites_are_not_picked_up() -> None:
    assert extract_links("bak: spoticar.com.tr/ikinci-el-araclar/a-123456 ve borusannext.com/tr/x?id=12345") == []
    assert extract_links(f"bak: {SPOTICAR_URL}") == [SPOTICAR_URL]  # a full link still is (never fetched)


def test_checklist_for_a_removed_site_link_never_promises_a_fetch() -> None:
    text = checklist_message(parse_link(SPOTICAR_URL), None, None)
    assert text.startswith("🔗 spoticar.com.tr ilanı\n")
    assert "yalnız senin tarayıcında okunur" in text and "hiç istek göndermez" in text
    assert "ilan numarası bulamadım" in text and "DOSYA OLARAK" in text


async def test_the_app_http_client_refuses_the_removed_gozcu_sites(tmp_env: dict[str, str]) -> None:
    from kelepir.app.main import build_context, close_context

    assert {"borusannext.com", "spoticar.com.tr"} <= set(BROWSER_ONLY_FETCH_DENYLIST)
    ctx = await build_context()
    try:
        for url in (*REMOVED_URLS, "https://m.borusannext.com/x", "https://www.sahibinden.com/ilan/1310352887"):
            with pytest.raises(ForbiddenDomainError):
                await ctx.http.get(url)
    finally:
        await close_context(ctx)


async def test_a_redirect_to_a_gozcu_site_is_refused_too() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(302, headers={"location": "https://www.spoticar.com.tr/ikinci-el-araclar"})

    async with make_async_client(None, transport_inner=httpx.MockTransport(handler), min_interval_s=0,
                                 extra_denylist=BROWSER_ONLY_FETCH_DENYLIST) as client:
        with pytest.raises(ForbiddenDomainError):
            await client.get("https://renewturkiye.com/ilan/x-1")


# --------------------------------------------------------------------------- capture headers / names


def test_gozcu_headers_on_a_result_page() -> None:
    page = parse_page_text(gozcu_page([SAHIBINDEN_ROW], initial=True))
    assert page is not None and page.is_list and page.is_gozcu and page.gozcu_initial
    plain = parse_page_text(gozcu_page([SAHIBINDEN_ROW], gozcu_flag="hayır"))
    assert plain is not None and not plain.is_gozcu and not plain.gozcu_initial
    assert gozcu_kind([], gozcu_page([SAHIBINDEN_ROW])) == KIND_LIST
    assert gozcu_kind([], gozcu_page([SAHIBINDEN_ROW], gozcu_flag="-")) is None  # a user's own list capture


def gozcu_detail_page(*, flag: str = "evet", kind: str = "ilan", row_url: str | None = None) -> str:
    """A listing page the Gözcü opened by itself (extension 1.3 writeDetailCapture, decisions.md U20)."""
    header = ["URL: https://www.sahibinden.com/ilan/vasita-otomobil-toyota-corolla-1-8-hybrid-dream-1310352801/detay",
              "Başlık: Toyota Corolla 1.8 Hybrid Dream", "Yakalama zamanı: 2026-11-30T21:31:10+03:00",
              "Kullanıcı notu: -", "Site: sahibinden", "İlan no: 1310352801", f"Sayfa türü: {kind}",
              f"Gözcü detay: {flag}"]
    if row_url:
        header.append(f"Satır URL: {row_url}")
    return "\n".join(header) + "\n\n--- SAYFA METNİ ---\nToyota Corolla 1.8 Hybrid Dream\n990.000 TL\n"


def test_gozcu_detail_headers() -> None:
    page = parse_page_text(gozcu_detail_page())
    assert page is not None and page.is_gozcu_detail and not page.is_list and not page.is_gozcu
    assert page.row_url is None and page.captured_at == datetime(2026, 11, 30, 21, 31, 10, tzinfo=tr_tz())
    assert gozcu_kind([], gozcu_detail_page()) == KIND_DETAIL
    assert gozcu_kind([], gozcu_detail_page(flag="hayır")) is None  # the user's own listing capture
    assert gozcu_kind([], gozcu_detail_page(kind="liste")) is None  # a result page is never a detail
    linked = parse_page_text(gozcu_detail_page(row_url=ARABAM_URL))
    assert linked is not None and linked.row_url == ARABAM_URL
    broken = parse_page_text(gozcu_detail_page(row_url="javascript:alert(1)"))
    assert broken is not None and broken.row_url is None


def test_row_identity_is_the_key_a_result_row_gets() -> None:
    """A detail capture merges into the listing its result row created: the same (source, id) key."""
    page = parse_page_text(gozcu_page([SAHIBINDEN_ROW, f"{ARABAM_URL} | Renault Megane | 1.050.000 TL | 2020 | "
                                                         "90.000 km | Gri | İstanbul | - | -"]))
    assert page is not None
    rows = list_raw_listings(page, observed_at=AT)
    assert len(rows) == 2
    for row in rows:
        assert row_identity(row.url) == (row.source, row.source_listing_id)
    assert row_identity(SAHIBINDEN_ROW.split(" | ")[0]) == (ListingSource.SAHIBINDEN, "1310352801")
    assert row_identity(ARABAM_URL) == (ListingSource.ARABAM, "45794801")
    for nothing in (None, "", "kelepir", "ftp://www.sahibinden.com/ilan/1310352801", *REMOVED_URLS):
        assert row_identity(nothing) is None, nothing


def test_gozcu_file_names() -> None:
    for name in ("gozcu-durum.json", "Gözcü-durum.json", "gozcu-durum (1).json", "gozcu-durum-20261130-213005.json"):
        assert is_gozcu_status_name(name), name
    assert not is_gozcu_status_name("durum.json") and not is_gozcu_status_name("gozcu-durum.json.crdownload")
    assert is_gozcu_rows_name("rows.json") and is_gozcu_rows_name("rows (1).json") and not is_gozcu_rows_name("x.json")
    assert gozcu_photo_id("foto-1310352801.jpg") == "1310352801"
    assert gozcu_photo_id("foto-1310352801 (1).webp") == "1310352801"
    assert gozcu_photo_id("foto-01.jpg") is None  # a format-1.1 gallery photo, not a row photo
    assert gozcu_photo_id("ekran-01.jpg") is None
    assert gozcu_kind([Path("x/gozcu-durum.json")]) == KIND_STATUS
    assert looks_like_capture(Path("gozcu"), [Path("gozcu/gozcu-durum.json")])


def test_gozcu_rows_get_their_source_from_the_row_url() -> None:
    arabam = f"{ARABAM_URL} | Renault Megane 1.3 TCe Touch EDC | 1.095.000 TL | 2020 | 92.400 km | Beyaz | Ankara | Dün | -"
    removed = [f"{url} | Renault Megane 1.3 TCe Touch EDC | 1.050.000 TL | 2020 | 90.000 km | Gri | İstanbul | - | -"
               for url in (*REMOVED_URLS, "https://www.spoticar.com.tr/arac/volkswagen-passat-business-dsg")]
    page = parse_page_text(gozcu_page([SAHIBINDEN_ROW, arabam, *removed]))
    assert page is not None
    rows = list_raw_listings(page, observed_at=AT)
    assert [(r.source, r.source_listing_id) for r in rows] == [
        (ListingSource.SAHIBINDEN, "1310352801"), (ListingSource.ARABAM, "45794801")]  # removed sites: no row
    assert rows[1].seller_type is SellerType.GALLERY  # arabam's 'galeriden-satilik' slug
    assert all(r.row_level and r.visibility.value == "alert_only" for r in rows)


# --------------------------------------------------------------------------- status file


def test_status_with_a_tab_list_is_parsed_and_merged_per_site() -> None:
    data = {
        "schema": "kelepir-gozcu-durum/1", "zaman": "2026-11-30T21:30:05+03:00", "surum": "1.2.0",
        "bilinmeyen": {"x": 1},
        "sekmeler": [
            {"site": "sahibinden", "durum": "izleniyor", "url": "https://www.sahibinden.com/toyota-corolla",
             "son_tarama": "2026-11-30T21:28:00+03:00", "satir": 20},
            {"site": "sahibinden", "durum": "doğrulama bekliyor", "url": "https://www.sahibinden.com/renault-megane",
             "mesaj": "Robot olmadığınızı doğrulayın 0532 111 22 33"},
            {"site": "arabam", "durum": "hata", "hata": "Sayfa yüklenemedi"},
            {"url": "https://www.spoticar.com.tr/arac", "durum": "izleniyor"},  # removed (U22): ignored
            {"site": "dod", "durum": "izleniyor"},  # a site the user removed (U20): ignored
            {"durum": "izleniyor"},  # no site at all: ignored
        ],
    }
    status = parse_status(data, received_at=AT)
    assert status is not None and status.version == "1.2.0"
    assert status.reported_at == datetime(2026, 11, 30, 21, 30, 5, tzinfo=tr_tz())
    sites = status.sites()
    assert set(sites) == {"sahibinden", "arabam"}
    assert sites["sahibinden"].state is TabState.VERIFICATION and sites["sahibinden"].tabs == 2
    assert "0532" not in (sites["sahibinden"].detail or "")  # KVKK: phone numbers scrubbed
    assert len(sites["sahibinden"].urls) == 2 and sites["sahibinden"].rows == 20
    assert sites["arabam"].state is TabState.ERROR and sites["arabam"].detail == "Sayfa yüklenemedi"
    assert "doğrulama bekliyor" in status.summary_tr()


def test_the_extension_1_2_status_file_is_read() -> None:
    """The shape extension/lib/gozcu-core.js buildStatus writes (schema kelepir-gozcu/1)."""
    data = {
        "schema": "kelepir-gozcu/1", "captured_at": "2026-11-30T21:30:05+03:00", "reason": "heartbeat",
        "active": True, "in_active_hours": True, "interval_min": 12,
        "active_hours": {"start": "07:00", "end": "24:00"}, "heartbeat_min": 30,
        "tabs": [
            {"site": "sahibinden", "url": "https://www.sahibinden.com/toyota-corolla?sorting=date_desc",
             "state": "izleniyor", "last_refresh": "2026-11-30T21:24:00+03:00", "new_rows_24h": 3, "error": None,
             "rows": 20, "state_since": "2026-11-30T07:00:10+03:00"},
            {"site": "arabam", "url": "https://www.arabam.com/ikinci-el/otomobil/renault-megane",
             "state": "dogrulama_bekliyor", "last_refresh": "2026-11-30T21:18:00+03:00", "new_rows_24h": 0,
             "error": 'Cloudflare doğrulama sayfası ("Bir dakika lütfen")', "rows": 0,
             "state_since": "2026-11-30T21:18:02+03:00"},
            {"site": "spoticar", "url": "https://www.spoticar.com.tr/ikinci-el-araclar", "state": "duraklatildi",
             "last_refresh": None, "new_rows_24h": 0, "error": None, "rows": 0, "state_since": None},
            {"site": "carvak", "url": "https://carvak.com/tr/satilik-arac/otomatik", "state": "izleniyor",
             "last_refresh": None, "new_rows_24h": 0, "error": None, "rows": 0, "state_since": None},
        ],
        "extension_version": "1.2.0",
    }
    status = parse_status(data, received_at=AT)
    assert status is not None and status.complete and status.active is True and status.in_active_hours is True
    assert (status.active_hours, status.heartbeat_min, status.interval_min) == ("07:00-24:00", 30, 12)
    assert status.version == "1.2.0" and status.reason == "heartbeat"
    sites = status.sites()
    assert sites["sahibinden"].state is TabState.WATCHING and sites["sahibinden"].rows == 20
    assert sites["sahibinden"].last_scan_at == datetime(2026, 11, 30, 21, 24, tzinfo=tr_tz())
    assert sites["arabam"].state is TabState.VERIFICATION and "Cloudflare" in (sites["arabam"].detail or "")
    assert sites["arabam"].state_since == datetime(2026, 11, 30, 21, 18, 2, tzinfo=tr_tz())
    assert set(sites) == {"sahibinden", "arabam"}  # spoticar (U22) and carvak (U20): removed by the user
    no_tabs = parse_status({**data, "active": False, "tabs": []}, received_at=AT)
    assert no_tabs is not None and no_tabs.complete and no_tabs.tabs == [] and no_tabs.active is False


def test_status_with_a_site_mapping_or_a_single_tab() -> None:
    mapping = parse_status({"siteler": {"sahibinden": {"state": "watching"}, "arabam": "durduruldu",
                                        "borusannext": "izleniyor", "spoticar": "izleniyor", "dod": "izleniyor"}},
                           received_at=AT)
    assert mapping is not None
    assert {k: v.state for k, v in mapping.sites().items()} == {
        "sahibinden": TabState.WATCHING, "arabam": TabState.STOPPED}  # the removed sites are ignored
    single = parse_status({"site": "www.arabam.com", "status": "challenge"}, received_at=AT)
    assert single is not None and single.sites()["arabam"].state is TabState.VERIFICATION
    assert parse_status(["liste"], received_at=AT) is None
    empty = parse_status({"zaman": 1764527405000}, received_at=AT)  # epoch ms, no tabs
    assert empty is not None and empty.tabs == [] and empty.reported_at is not None


@pytest.mark.parametrize(
    ("text", "state"),
    [
        ("izleniyor", TabState.WATCHING), ("İzleniyor", TabState.WATCHING),
        ("doğrulama bekliyor", TabState.VERIFICATION), ("DOĞRULAMA_BEKLİYOR", TabState.VERIFICATION),
        ("giriş gerekiyor", TabState.VERIFICATION), ("hata", TabState.ERROR), ("error", TabState.ERROR),
        ("durduruldu", TabState.STOPPED), ("beklemede", TabState.IDLE), ("bekliyor", TabState.IDLE),
        ("aktif saat dışı", TabState.IDLE), ("izleniyor (aktif)", TabState.WATCHING),
        ("", TabState.UNKNOWN), (None, TabState.UNKNOWN),
        ("garip", TabState.UNKNOWN),
    ],
)
def test_state_texts(text: str | None, state: TabState) -> None:
    assert normalize_state(text) is state


def test_a_stopped_tab_that_waits_for_a_verification_is_a_verification() -> None:
    status = parse_status({"sekmeler": [{"site": "arabam", "durum": "durduruldu",
                                         "neden": "doğrulama sayfası çıktı"}]}, received_at=AT)
    assert status is not None and status.sites()["arabam"].state is TabState.VERIFICATION


def test_site_keys() -> None:
    assert site_key("sahibinden") == "sahibinden" and site_key("Sahibinden.com") == "sahibinden"
    assert site_key("www.arabam.com") == "arabam" and site_key("Yeni Site") == "yeni-site"
    # the removed Gözcü sites keep a stable key, so their tabs and captures are ignored (U20, U22)
    assert site_key("https://www.borusannext.com/arac") == "borusannext"
    assert site_key(None, "https://www.spoticar.com.tr/ikinci-el-araclar") == "spoticar"
    assert {site_key("Borusan Next"), site_key("borusan"), site_key("spoticar.com.tr"), site_key("dod")} <= (
        gozcu.IGNORED_SITES)
    assert site_key("", None) is None


def test_read_json_file_tolerates_bom_and_rejects_partial(tmp_path: Path) -> None:
    good = tmp_path / "gozcu-durum.json"
    good.write_bytes("﻿".encode() + json.dumps({"durum": "izleniyor"}).encode())
    assert read_json_file(good) == {"durum": "izleniyor"}
    partial = tmp_path / "yarim.json"
    partial.write_text('{"sekmeler": [', encoding="utf-8")
    assert read_json_file(partial) is None and read_json_file(tmp_path / "yok.json") is None


# --------------------------------------------------------------------------- rows.json and row photos


def _row(listing_id: str, url: str, source: ListingSource = ListingSource.SAHIBINDEN) -> RawListing:
    return RawListing(source=source, source_listing_id=listing_id, url=url, visibility="alert_only",
                      channel="user_screen", title="x", row_level=True)


def test_row_photos_from_rows_json_and_from_photo_names(tmp_path: Path) -> None:
    a = _row("1310352801", "https://www.sahibinden.com/ilan/a-1310352801/detay")
    b = _row("1310352802", "https://www.sahibinden.com/ilan/b-1310352802/detay")
    c = _row("45794801", ARABAM_URL, ListingSource.ARABAM)
    for name in ("resim-a.jpg", "foto-1310352802.jpg", "foto-45794801.png", "../kacak.jpg"):
        if "/" not in name:
            (tmp_path / name).write_bytes(b"x")
    (tmp_path / "rows.json").write_text(json.dumps({"rows": [
        {"url": "https://sahibinden.com/ilan/a-1310352801/detay/", "foto": "resim-a.jpg"},
        {"url": "https://www.sahibinden.com/ilan/zzz-1/detay", "foto": "../../etc/kacak.jpg"},
    ]}), encoding="utf-8")
    files = sorted(tmp_path.iterdir())
    items = read_rows(files)
    assert len(items) == 2
    photos = row_photos([a, b, c], files, items)
    assert photos[row_key(a)].name == "resim-a.jpg"  # rows.json, matched by URL (www./slash ignored)
    assert photos[row_key(b)].name == "foto-1310352802.jpg"  # named after the listing id
    assert photos[row_key(c)].name == "foto-45794801.png"
    assert all(p.parent == tmp_path for p in photos.values())


def test_rows_json_says_which_rows_wait_for_their_listing_page() -> None:
    """Extension 1.3 rows.json ``detail_queued``: True / False per row (by URL, else listing id); a row
    whose entry lacks the field is unknown (absent)."""
    a = _row("1310352801", "https://www.sahibinden.com/ilan/a-1310352801/detay")
    b = _row("1310352802", "https://www.sahibinden.com/ilan/b-1310352802/detay")
    c = _row("1310352803", "https://www.sahibinden.com/ilan/c-1310352803/detay")
    d = _row("45794801", ARABAM_URL, ListingSource.ARABAM)
    items = [
        {"url": "https://sahibinden.com/ilan/a-1310352801/detay/", "listing_id": "1310352801", "photo": None,
         "detail_queued": True},
        {"url": "https://www.sahibinden.com/ilan/b-1310352802/detay", "detail_queued": False},
        {"url": "https://www.sahibinden.com/ilan/c-1310352803/detay", "photo": "foto-1310352803.jpg"},  # no field
        {"listing_id": "45794801", "detail_queued": "evet"},  # matched by the listing id
        {"url": "https://www.sahibinden.com/ilan/z-1310359999/detay", "detail_queued": True},  # no such row
        {"url": "https://www.sahibinden.com/ilan/b-1310352802/detay", "detail_queued": True},  # a later duplicate
    ]
    assert row_detail_queued([a, b, c, d], items) == {row_key(a): True, row_key(b): False, row_key(d): True}
    assert row_detail_queued([a, b], []) == {}


def test_rows_json_can_carry_the_rows_themselves() -> None:
    items = [{"url": ARABAM_URL, "baslik": "Renault Megane | Touch", "fiyat": "1.050.000 TL", "yil": 2020,
              "km": "90.000 km", "il": "İstanbul", "ilce": "Kadıköy"}, {"baslik": "url yok"}]
    lines = rows_json_lines(items)
    assert len(lines) == 1 and lines[0].count(" | ") == 8
    page = parse_page_text(gozcu_page([]))
    assert page is not None
    import dataclasses

    rows = list_raw_listings(dataclasses.replace(page, list_lines=lines), observed_at=AT)
    assert rows[0].source is ListingSource.ARABAM and rows[0].title == "Renault Megane / Touch"
    assert rows[0].fields["city"] == "İstanbul" and rows[0].fields["district"] == "Kadıköy"


# --------------------------------------------------------------------------- settings


def test_gozcu_settings_defaults_and_validation() -> None:
    cfg = Settings().gozcu
    assert cfg.enabled is True and cfg.silence_alert_min == 45 and cfg.notify_baseline is False
    assert cfg.sites == ["sahibinden", "arabam"]  # U22: the Gözcü keeps only these two
    assert load_settings(Path(__file__).resolve().parents[1] / "tests" / "fixtures" / "config_ref" / "settings.yaml").gozcu.sites == [
        "sahibinden", "arabam"]
    assert cfg.is_active(time(7, 0)) and cfg.is_active(time(23, 59)) and not cfg.is_active(time(6, 59))
    assert parse_hours("07:00-24:00") == (time(7, 0), time(0, 0))
    assert GozcuSection(active_hours="00:00-24:00").is_active(time(3, 0))  # whole day
    assert GozcuSection(active_hours="22:00-06:00").is_active(time(2, 0))
    for bad in ({"active_hours": "7-24"}, {"active_hours": "25:00-26:00"}, {"sites": ["letgo"]},
                {"sites": ["sahibinden", "spoticar"]}, {"silence_alert_min": 5}):
        with pytest.raises(ValidationError):
            GozcuSection.model_validate(bad)


def test_active_window_start_never_counts_the_night() -> None:
    start, end = parse_hours("07:00-24:00")
    assert active_window_start(start, end, datetime(2026, 12, 1, 7, 10, tzinfo=tr_tz())) == datetime(
        2026, 12, 1, 7, 0, tzinfo=tr_tz())
    start, end = parse_hours("22:00-06:00")
    assert active_window_start(start, end, datetime(2026, 12, 2, 1, 0, tzinfo=tr_tz())) == datetime(
        2026, 12, 1, 22, 0, tzinfo=tr_tz())
    assert active_window_start(time(0, 0), time(0, 0), AT) is None
    assert gozcu.STATE_SITES == "gozcu.sites" and gozcu.STATE_ALERTS == "gozcu.alerts"
