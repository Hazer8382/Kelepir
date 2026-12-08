"""Chrome extension captures (extension/FORMAT.md 'kelepir-capture/1'): meta.json, sayfa.txt layout,
one RawInput per capture folder, and the page's paint diagram as listing part statuses in intake."""

from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path

from PIL import Image

from kelepir.config.settings import Settings
from kelepir.core.enums import Channel, FactSource, ListingSource, Part, PartStatus, Visibility
from kelepir.core.models import DamagePart, RawInput, RawListing
from kelepir.core.timeutil import tr_tz
from kelepir.ingest.capture import (
    CAPTURE_SCHEMA,
    MARK_DAMAGE,
    MARK_FIELDS,
    MARK_PAGE,
    analysis_files,
    capture_links,
    capture_raw_input,
    capture_warnings,
    is_capture_name,
    is_page_text,
    load_meta,
    looks_like_capture,
    merge_page_damage,
    parse_damage_lines,
    parse_page_text,
    site_source,
)
from kelepir.ingest.intake import apply_page_damage, prepare_input

URL = "https://www.sahibinden.com/ilan/vasita-otomobil-toyota-corolla-1-8-hybrid-dream-1310352887/detay"
REPORT = "https://image5.sahibinden.com/expertise/72/95/01/rapor.pdf"
T0 = datetime(2026, 11, 29, 21, 30, tzinfo=tr_tz())
DAMAGE_LINES = [
    "Ön Tampon: Orijinal", "Motor Kaputu: Orijinal", "Tavan: Orijinal", "Sağ Ön Çamurluk: Orijinal",
    "Sağ Ön Kapı: Boyalı", "Sağ Arka Kapı: Boyalı", "Sağ Arka Çamurluk: Orijinal", "Sol Ön Çamurluk: Lokal boyalı",
    "Sol Ön Kapı: Orijinal", "Sol Arka Kapı: Orijinal", "Sol Arka Çamurluk: Orijinal", "Bagaj Kapağı: Değişmiş",
    "Arka Tampon: Orijinal",
]


def page_text(*, body_extra: str = "", damage: list[str] | None = None) -> str:
    """A sayfa.txt as extension/lib/compose.js buildPageText writes it."""
    lines = [
        f"URL: {URL}",
        "Başlık: Toyota Corolla 1.8 Hybrid Dream 2020 Model - sahibinden.com'da - 1310352887",
        "Yakalama zamanı: 2026-11-29T21:30:05+03:00",
        "Kullanıcı notu: satıcı tramer 12 bin dedi",
        "Site: sahibinden",
        "İlan no: 1310352887",
        "",
        MARK_PAGE,
        "sahibinden.com",
        "Giriş Yap",
        "Toyota Corolla 1.8 Hybrid Dream",
        "1.199.000 TL",
        "Açıklama",
        "Aracım temizdir, bakımları yetkili serviste yapıldı." + body_extra,
        "",
        "--- GİZLİ BÖLÜMLER ---",
        "[1]",
        "Boya, Değişen ve Hasar Bilgisi Sağ Ön Kapı Boyalı",
        "",
        MARK_DAMAGE,
        *(DAMAGE_LINES if damage is None else damage),
        "",
        MARK_FIELDS,
        "İlan No: 1310352887",
        "Marka: Toyota",
        "Seri: Corolla",
        "Model: 1.8 Hybrid Dream",
        "Yıl: 2020",
        "KM: 148.000",
        "Ağır Hasar Kayıtlı: Hayır",
        "Kimden: Galeriden",
        "Satıcı: Ahmet Yılmaz",
        "",
        "--- RAPOR BAĞLANTILARI ---",
        REPORT,
    ]
    return "\n".join(lines) + "\n"


def meta(**overrides: object) -> dict[str, object]:
    data: dict[str, object] = {
        "schema": CAPTURE_SCHEMA, "capture_id": "20261129-213005_sahibinden_1310352887", "url": URL,
        "site": "sahibinden", "listing_id": "1310352887", "title": "Toyota Corolla",
        "note": "satıcı: kaput orijinal\nLPG yok",
        "captured_at": "2026-11-29T21:30:05+03:00",
        "files": [{"name": "sayfa.txt", "kind": "text", "bytes": 10}, {"name": "ekran-01.jpg", "kind": "screenshot"}],
        "report_links": [REPORT], "errors": ["ekspertiz-2.pdf indirilemedi: zaman aşımı (TIMEOUT)"],
        "extension_version": "1.0.0",
    }
    data.update(overrides)
    return data


def make_capture(root: Path, *, with_meta: dict[str, object] | None = None,
                 name: str = "20261129-213005_sahibinden_1310352887") -> Path:
    folder = root / name
    folder.mkdir(parents=True)
    (folder / "sayfa.txt").write_text(page_text(), encoding="utf-8")
    Image.new("RGB", (1200, 900), (40, 40, 40)).save(folder / "ekran-01.jpg", format="JPEG")
    Image.new("RGB", (1200, 900), (60, 60, 60)).save(folder / "ekran-02.jpg", format="JPEG")
    if with_meta is not None:
        (folder / "meta.json").write_text(json.dumps(with_meta, ensure_ascii=False), encoding="utf-8")
    return folder


# --------------------------------------------------------------------------- meta.json


def test_load_meta_states(tmp_path: Path) -> None:
    path = tmp_path / "meta.json"
    assert load_meta(path) == ("missing", None)
    path.write_text("{bozuk", encoding="utf-8")
    assert load_meta(path) == ("invalid", None)
    path.write_text(json.dumps({"schema": "kelepir-capture/2"}), encoding="utf-8")
    assert load_meta(path)[0] == "invalid"  # unknown schema version is never trusted
    path.write_text("﻿" + json.dumps(meta()), encoding="utf-8")
    state, data = load_meta(path)
    assert state == "ok" and data is not None and data["listing_id"] == "1310352887"


def test_site_source_mapping() -> None:
    assert site_source("sahibinden") is ListingSource.SAHIBINDEN
    assert site_source("ARABAM") is ListingSource.ARABAM
    assert site_source("renew") is ListingSource.RENEW and site_source("otokoc") is ListingSource.OTOKOC
    for tag in ("letgo", "vavacars", "yerel", "site", "user", "", None):
        assert site_source(tag) is ListingSource.OTHER, tag


def test_capture_name_and_detection(tmp_path: Path) -> None:
    assert is_capture_name("20261129-213005_sahibinden_1310352887")
    assert is_capture_name("20261129-213005_renew")
    assert not is_capture_name("corolla") and not is_capture_name("Ekran görüntüleri")
    folder = tmp_path / "ilanim"
    assert looks_like_capture(folder, [folder / "sayfa.txt"])
    assert looks_like_capture(folder, [folder / "ekran-03.jpg"])
    assert looks_like_capture(folder, [folder / "meta.json"])
    assert not looks_like_capture(folder, [folder / "Ekran görüntüsü (1).png", folder / "1.png"])


def test_capture_links_never_add_fetchable_marketplace_pages() -> None:
    links = capture_links(meta())
    assert links == [URL, "https://www.sahibinden.com/ilan/1310352887", REPORT]
    assert capture_links(meta(url="javascript:alert(1)", listing_id=None, report_links=["x", REPORT])) == [REPORT]
    renew = capture_links(meta(site="renew", url="https://renewturkiye.com/ilan/renault-clio-1.0-tce-365111",
                               listing_id="365111", report_links=[]))
    assert renew == ["https://renewturkiye.com/ilan/renault-clio-1.0-tce-365111"]


def test_capture_warnings() -> None:
    assert capture_warnings(meta(errors=[]), "ok") == []
    assert capture_warnings(meta(), "ok") == ["Eklenti uyarısı: ekspertiz-2.pdf indirilemedi: zaman aşımı (TIMEOUT)"]
    assert "meta.json yok" in capture_warnings(None, "missing")[0]
    assert "okunamadı" in capture_warnings(None, "invalid")[0]


def test_analysis_files_order_and_meta_excluded(tmp_path: Path) -> None:
    names = ["meta.json", "ekspertiz-1.pdf", "ekran-10.jpg", "ekran-02.jpg", "sayfa.txt", "not.txt", "ekran-01 (1).jpg"]
    files = [tmp_path / n for n in names]
    assert [p.name for p in analysis_files(files)] == [
        "sayfa.txt", "ekran-01 (1).jpg", "ekran-02.jpg", "ekran-10.jpg", "ekspertiz-1.pdf", "not.txt"]


def test_capture_raw_input_with_meta(tmp_path: Path) -> None:
    folder = make_capture(tmp_path, with_meta=meta())
    files = sorted(folder.iterdir())
    raw = capture_raw_input(folder, files, meta=meta(), received_at=T0)
    assert [p.name for p in raw.files] == ["sayfa.txt", "ekran-01.jpg", "ekran-02.jpg"]  # meta.json is no input
    assert raw.text is not None and raw.text.startswith("URL: ") and MARK_DAMAGE in raw.text
    assert raw.links == [URL, "https://www.sahibinden.com/ilan/1310352887", REPORT]
    assert raw.note == "satıcı: kaput orijinal\nLPG yok"  # multi-line note kept
    assert (raw.source, raw.channel, raw.received_at) == (ListingSource.SAHIBINDEN, Channel.WATCH_FOLDER, T0)


def test_capture_raw_input_fallback_reads_the_page_header(tmp_path: Path) -> None:
    folder = make_capture(tmp_path)
    raw = capture_raw_input(folder, sorted(folder.iterdir()), meta=None, received_at=T0)
    assert raw.links == [URL, REPORT]
    assert raw.note == "satıcı tramer 12 bin dedi"
    assert raw.source is ListingSource.SAHIBINDEN
    only_meta = tmp_path / "x"
    only_meta.mkdir()
    (only_meta / "meta.json").write_text("{}", encoding="utf-8")
    fallback = capture_raw_input(only_meta, [only_meta / "meta.json"], meta=None, received_at=T0)
    assert fallback.files == [only_meta / "meta.json"]  # nothing else usable: never raises


# --------------------------------------------------------------------------- sayfa.txt


def test_parse_page_text_sections() -> None:
    text = page_text()
    assert is_page_text(text) and not is_page_text("Marka: Toyota\nFiyat: 1.000.000 TL")
    page = parse_page_text(text)
    assert page is not None
    assert page.url == URL and page.site == "sahibinden" and page.listing_no == "1310352887"
    assert page.title == "Toyota Corolla 1.8 Hybrid Dream 2020 Model"
    assert page.note == "satıcı tramer 12 bin dedi"
    assert page.body.startswith("sahibinden.com") and "Aracım temizdir" in page.body
    assert page.hidden == ["Boya, Değişen ve Hasar Bilgisi Sağ Ön Kapı Boyalı"]
    assert page.damage_lines == DAMAGE_LINES
    assert ("Marka", "Toyota") in page.fields and page.report_links == [REPORT]
    assert ("Satıcı", "Ahmet Yılmaz") not in page.public_fields  # KVKK: people's data never copied
    assert parse_page_text("Bir ilan metni") is None and parse_page_text(None) is None


def test_page_damage_is_listing_sourced_and_skips_unknowns() -> None:
    damage = {d.part: d for d in parse_damage_lines(DAMAGE_LINES + ["Sol Marşpiyel: Boyalı", "Tavan: Belirtilmemiş"])}
    assert len(damage) == 13  # the 13 diagram parts; unknown parts/statuses are skipped
    assert damage[Part.HOOD].status is PartStatus.ORIGINAL and damage[Part.ROOF].status is PartStatus.ORIGINAL
    assert damage[Part.FRONT_RIGHT_DOOR].status is PartStatus.PAINTED
    assert damage[Part.FRONT_LEFT_FENDER].status is PartStatus.LOCAL_PAINTED
    assert damage[Part.TRUNK_LID].status is PartStatus.REPLACED
    assert all(d.source is FactSource.LISTING and d.confidence == 1.0 for d in damage.values())
    assert damage[Part.HOOD].evidence == "Sayfa boya şeması: Motor Kaputu: Orijinal"
    worst = parse_damage_lines(["Tavan: Orijinal", "Tavan: Boyalı"])
    assert [d.status for d in worst] == [PartStatus.PAINTED]  # the most severe reading wins


def test_marker_lines_inside_later_sections_stay_content() -> None:
    text = page_text().replace("Kimden: Galeriden", "Kimden: Galeriden\n--- HASAR ŞEMASI (sayfa kodundan) ---\n"
                                                      "Motor Kaputu: Orijinal")
    page = parse_page_text(text)
    assert page is not None and page.damage_lines == DAMAGE_LINES  # no reordering by page content


ARABAM_DAMAGE = [  # extension 1.6 page-damage.js readDamage on arabam's colour diagram
    "Ön Tampon: Orijinal", "Motor Kaputu: Değişmiş", "Tavan: Belirtilmemiş", "Sağ Ön Çamurluk: Orijinal",
    "Sağ Ön Kapı: Orijinal", "Sağ Arka Kapı: Orijinal", "Sağ Arka Çamurluk: Orijinal", "Sol Ön Çamurluk: Lokal boyalı",
    "Sol Ön Kapı: Orijinal", "Sol Arka Kapı: Orijinal", "Sol Arka Çamurluk: Orijinal", "Bagaj Kapağı: Orijinal",
    "Arka Tampon: Orijinal",
]


def test_opened_tabs_section_of_a_gozcu_detail_page() -> None:
    """Extension 1.6: AÇILAN SEKMELER after the page text ("[label]" + the text each opened tab brought);
    the description reaches EXTRACT / ANALYZE and the text parser; a phone placeholder line is no label."""
    tabs = [
        "--- AÇILAN SEKMELER ---",
        "[Açıklama]",
        "Aracımız 2024 model, bakımları yetkili serviste yapıldı.",
        "Kaput değişti, sol ön çamurlukta lokal boya var; tramer kaydı yok.",
        "[telefon silindi]",
        "[Boş sekme]",
        "[Boya, Değişen ve Tramer]",
        "Orijinal -", "Lokal boyalı -", "Motor Kaputu",
        "",
    ]
    text = page_text(damage=ARABAM_DAMAGE).replace("\n--- GİZLİ BÖLÜMLER ---", "\n" + "\n".join(tabs) + "--- GİZLİ BÖLÜMLER ---")
    page = parse_page_text(text)
    assert page is not None
    assert page.tabs == [
        ("Açıklama", "Aracımız 2024 model, bakımları yetkili serviste yapıldı.\n"
                     "Kaput değişti, sol ön çamurlukta lokal boya var; tramer kaydı yok.\n[telefon silindi]"),
        ("Boya, Değişen ve Tramer", "Orijinal -\nLokal boyalı -\nMotor Kaputu"),
    ]
    assert "Kaput değişti" not in page.body and page.hidden == ["Boya, Değişen ve Hasar Bilgisi Sağ Ön Kapı Boyalı"]
    damage = {d.part: d.status for d in page.damage}
    assert damage[Part.HOOD] is PartStatus.REPLACED and damage[Part.FRONT_LEFT_FENDER] is PartStatus.LOCAL_PAINTED
    assert Part.ROOF not in damage  # "Belirtilmemiş" stays unknown
    analysis = page.analysis_text()
    assert analysis.index(MARK_DAMAGE) < analysis.index("--- AÇILAN SEKMELER ---") < analysis.index(MARK_PAGE)
    assert "[Açıklama]\nAracımız 2024 model" in analysis
    assert "Kaput değişti" in page.parser_text()
    # an older sayfa.txt without the section: nothing changes
    plain = parse_page_text(page_text())
    assert plain is not None and plain.tabs == []


def test_analysis_text_puts_structured_sections_first() -> None:
    page = parse_page_text(page_text(body_extra=" " + "x" * 50_000))
    assert page is not None
    analysis = page.analysis_text()
    assert analysis.index(MARK_DAMAGE) < analysis.index(MARK_FIELDS) < analysis.index(MARK_PAGE)
    assert analysis.index(MARK_DAMAGE) < 400  # survives EXTRACT's 30 000-character text limit
    assert "Kullanıcı notu" not in analysis and "Yakalama zamanı" not in analysis  # the note travels separately
    assert "Ahmet Yılmaz" not in analysis


def test_merge_page_damage_replaces_listing_readings_only() -> None:
    extract = [
        DamagePart(part=Part.HOOD, status=PartStatus.PAINTED, source=FactSource.LISTING, confidence=0.6),
        DamagePart(part=Part.FRONT_LEFT_DOOR, status=PartStatus.REPLACED, source=FactSource.REPORT),
        DamagePart(part=Part.ROOF, status=PartStatus.PAINTED, source=FactSource.PHOTO, confidence=0.7),
        DamagePart(part=Part.PODYE_LEFT, status=PartStatus.ORIGINAL, source=FactSource.LISTING),
    ]
    page = parse_damage_lines(["Motor Kaputu: Orijinal", "Tavan: Orijinal", "Sol Ön Kapı: Orijinal"])
    merged = merge_page_damage(extract, page)
    by_source = {(d.part, d.source) for d in merged}
    assert (Part.HOOD, FactSource.LISTING) in by_source
    hood = next(d for d in merged if d.part is Part.HOOD)
    assert hood.status is PartStatus.ORIGINAL  # the page beats EXTRACT's reading of the diagram screenshot
    assert (Part.FRONT_LEFT_DOOR, FactSource.REPORT) in by_source  # report finding kept (merge: worst wins)
    assert (Part.ROOF, FactSource.PHOTO) in by_source  # photo finding kept
    assert (Part.PODYE_LEFT, FactSource.LISTING) in by_source  # not in the diagram: untouched


# --------------------------------------------------------------------------- intake


async def test_prepare_capture_input(tmp_path: Path, settings: Settings) -> None:
    folder = make_capture(tmp_path / "gelen", with_meta=meta())
    raw = capture_raw_input(folder, sorted(folder.iterdir()), meta=meta(), received_at=T0)
    work = tmp_path / "data" / "analiz" / "_gelen_x"
    prepared = await prepare_input(raw, workdir=work, settings=settings)

    assert len(prepared.texts) == 1  # sayfa.txt arrives as file and as text: read once
    assert prepared.texts[0].startswith(f"Sayfa: {URL}") and MARK_DAMAGE in prepared.texts[0]
    assert prepared.needs_extract and len(prepared.images) == 2
    assert [(ln.kind, ln.source, ln.listing_id) for ln in prepared.links] == [
        ("marketplace", ListingSource.SAHIBINDEN, "1310352887"), ("marketplace", ListingSource.SAHIBINDEN, None)]
    assert not prepared.fetchable_links  # marketplace links are never fetched
    damage = {d.part: d.status for d in prepared.page_damage}
    assert damage[Part.HOOD] is PartStatus.ORIGINAL and damage[Part.TRUNK_LID] is PartStatus.REPLACED
    assert any("boya/değişen şeması okundu (13 parça)" in m for m in prepared.messages)
    # Built even with screenshots, so the EXTRACT fallback keeps the page's diagram and fields.
    listing = prepared.raw_listing
    assert listing is not None
    assert (listing.source, listing.source_listing_id) == (ListingSource.SAHIBINDEN, "1310352887")
    assert listing.fields["make"] == "Toyota" and listing.fields["model"] == "Corolla"
    assert listing.fields["km"] == "148.000" and listing.price_text == "1.199.000 TL"
    assert listing.title == "Toyota Corolla 1.8 Hybrid Dream 2020 Model"
    assert {d.part: d.status for d in listing.damage} == damage
    assert all(d.source is FactSource.LISTING for d in listing.damage)
    assert "Ahmet Yılmaz" not in listing.model_dump_json()


async def test_prepare_pasted_page_text_without_files(tmp_path: Path, settings: Settings) -> None:
    raw = RawInput(text=page_text(), channel=Channel.PANEL)
    prepared = await prepare_input(raw, workdir=tmp_path / "w", settings=settings)
    assert not prepared.needs_extract and prepared.raw_listing is not None
    assert len(prepared.raw_listing.damage) == 13
    assert [ln.url for ln in prepared.links] == [URL, REPORT]  # links quoted in the page body are not inputs


async def test_prepare_capture_without_diagram(tmp_path: Path, settings: Settings) -> None:
    raw = RawInput(text=page_text(damage=[]), channel=Channel.CLI)
    prepared = await prepare_input(raw, workdir=tmp_path / "w", settings=settings)
    assert prepared.page_damage == []
    assert prepared.raw_listing is not None and prepared.raw_listing.damage == []


def test_apply_page_damage_to_an_extract_listing(tmp_path: Path) -> None:
    from kelepir.ingest.intake import PreparedInput

    extract_listing = RawListing(
        source=ListingSource.SAHIBINDEN, visibility=Visibility.USER_SUBMITTED, channel=Channel.WATCH_FOLDER,
        damage=[DamagePart(part=Part.HOOD, status=PartStatus.PAINTED, source=FactSource.LISTING, confidence=0.55),
                DamagePart(part=Part.FRONT_LEFT_DOOR, status=PartStatus.REPLACED, source=FactSource.REPORT)])
    prepared = PreparedInput(raw=RawInput(text="x", channel=Channel.CLI), workdir=tmp_path,
                             page_damage=parse_damage_lines(DAMAGE_LINES))
    merged = apply_page_damage(extract_listing, prepared)
    hood = [d for d in merged.damage if d.part is Part.HOOD]
    assert [(d.status, d.source) for d in hood] == [(PartStatus.ORIGINAL, FactSource.LISTING)]
    assert any(d.part is Part.FRONT_LEFT_DOOR and d.source is FactSource.REPORT for d in merged.damage)
    plain = PreparedInput(raw=RawInput(text="x", channel=Channel.CLI), workdir=tmp_path)
    assert apply_page_damage(extract_listing, plain) is extract_listing
