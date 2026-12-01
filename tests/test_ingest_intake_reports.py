"""Intake for stage-1 report reading and capture photos (decisions 2026-11-30, samples/eval/REPORT.md):

- every ekspertiz report PDF with a text layer is routed to EXTRACT (needs_extract), with only its
  visual pages rendered (PdfText.page_images) and its layout text scrubbed of personal data;
- extension 'foto-NN.*' files are the car's own photos (PreparedInput.photos), never screenshots;
  pictures smaller than a listing photo are dropped (KVKK: photos only of cars).
"""

from __future__ import annotations

import io
import shutil
from pathlib import Path

import pymupdf
import pytest
from PIL import Image

from kelepir.config.settings import Settings
from kelepir.core.enums import Channel
from kelepir.core.models import RawInput
from kelepir.ingest.intake import (
    FileKind,
    PreparedInput,
    classify_file,
    prepare_input,
    report_extract_text,
    scrub_report_text,
)
from kelepir.ingest.pdf import PdfText

GOLDEN = Path(__file__).resolve().parents[1] / "samples" / "golden" / "artifacts"
LISTING_TEXT = """SAHİBİNDEN 2022 COROLLA 1.8 HYBRID DREAM
1.190.000 TL
Konya / Selçuklu
Marka: Toyota
Seri: Corolla
Model: 1.8 Hybrid Dream
Yıl: 2022
KM: 110.000
Kimden: Sahibinden"""


def _golden_copy(case: str, dest: Path) -> Path:
    src = GOLDEN / case / "ekspertiz.pdf"
    if not src.is_file():
        pytest.skip(f"golden artifact {case} missing")
    dest.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(src, dest)
    return dest


def _png(path: Path, width: int, height: int, colour: tuple[int, int, int] = (90, 90, 90)) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    Image.new("RGB", (width, height), colour).save(path, format="PNG" if path.suffix == ".png" else "JPEG")
    return path


def _report_with_diagram(path: Path) -> Path:
    """Two-page synthetic report: an X table page and a legend + body-diagram picture page."""
    buf = io.BytesIO()
    Image.new("RGB", (300, 200), (200, 30, 30)).save(buf, format="PNG")
    doc = pymupdf.open()
    first = doc.new_page()
    first.insert_textbox(pymupdf.Rect(40, 40, 560, 800), "Ekspertiz Raporu Rapor No 77 Parca Adi Tespit Kaporta "
                         "Orijinal Degisen Boya Kalinligi mikron Motor Performans Musteri", fontname="helv", fontsize=11)
    diagram = doc.new_page()
    diagram.insert_text((40, 50), "GOVDE SEMASI", fontname="helv", fontsize=12)
    diagram.insert_text((40, 80), "B: Boyali   B/2: Lokal Boyali   D: Degisen", fontname="helv", fontsize=10)
    diagram.insert_image(pymupdf.Rect(60, 120, 520, 520), stream=buf.getvalue())
    path.parent.mkdir(parents=True, exist_ok=True)
    doc.save(path)
    doc.close()
    return path


# --------------------------------------------------------------------------- report routing


async def test_text_report_next_to_listing_text_goes_to_extract(tmp_path: Path, settings: Settings) -> None:
    report = _golden_copy("030", tmp_path / "in" / "ekspertiz.pdf")
    raw = RawInput(files=[report], text=LISTING_TEXT, channel=Channel.PANEL)
    prepared = await prepare_input(raw, workdir=tmp_path / "analiz" / "_gelen_1", settings=settings)
    assert [p.role for p in prepared.pdfs] == ["ekspertiz"]
    assert prepared.needs_extract  # stage 1 reads the report (it used to be read only by ANALYZE)
    assert prepared.images == [] and prepared.listing_images == []  # no picture diagram: text only
    assert prepared.report_pdfs[0].page_images == []
    assert prepared.raw_listing is not None and prepared.raw_listing.fields.get("make") == "Toyota"
    assert any("ekspertiz raporu ilk aşamada okunacak (rapor metni)" in m for m in prepared.messages)
    text = report_extract_text(prepared.report_pdfs[0])
    assert "Bagaj kapağı: Değişen" in text  # the X column survives
    assert "XXXXXXXXXXXXX0030" not in text and "42 XXX 000" not in text  # chassis / plate never sent


async def test_diagram_page_is_rendered_for_its_report_only(tmp_path: Path, settings: Settings) -> None:
    report = _report_with_diagram(tmp_path / "in" / "rapor.pdf")
    shot = _png(tmp_path / "in" / "ekran.png", 900, 700)
    raw = RawInput(files=[shot, report], channel=Channel.PANEL)
    prepared = await prepare_input(raw, workdir=tmp_path / "analiz" / "_gelen_2", settings=settings)
    pdf = prepared.report_pdfs[0]
    assert pdf.visual_pages == [1] and [p.name for p in pdf.page_images] == ["02_rapor_s02.png"]
    assert [p.name for p in prepared.images] == ["01_ekran.png", "02_rapor_s02.png"]
    assert [p.name for p in prepared.listing_images] == ["01_ekran.png"]  # the report page is the report's
    assert prepared.needs_extract
    assert any("1 şema/görsel sayfa" in m for m in prepared.messages)


async def test_report_alone_needs_no_extract(tmp_path: Path, settings: Settings) -> None:
    report = _golden_copy("034", tmp_path / "in" / "ekspertiz.pdf")
    prepared = await prepare_input(RawInput(files=[report], channel=Channel.TELEGRAM), workdir=tmp_path / "w",
                                   settings=settings)
    assert prepared.report_pdfs and not prepared.needs_extract  # no price, no listing: ask for the listing
    assert prepared.raw_listing is None


async def test_scanned_report_pages_stay_with_the_listing_extract(tmp_path: Path, settings: Settings) -> None:
    scan = _golden_copy("027", tmp_path / "in" / "tarama.pdf")
    prepared = await prepare_input(RawInput(files=[scan], text=LISTING_TEXT, channel=Channel.CLI),
                                   workdir=tmp_path / "w", settings=settings)
    assert prepared.pdfs[0].role is None and prepared.report_pdfs == []  # no text layer: no layout text
    assert [p.name for p in prepared.listing_images] == ["01_tarama_s01.png"]
    assert prepared.needs_extract and prepared.raw_listing is None  # EXTRACT reads text + scan together


async def test_text_bundle_uses_scrubbed_layout_text(tmp_path: Path, settings: Settings) -> None:
    report = _golden_copy("030", tmp_path / "in" / "ekspertiz.pdf")
    prepared = await prepare_input(RawInput(files=[report], text=LISTING_TEXT, channel=Channel.CLI),
                                   workdir=tmp_path / "w", settings=settings)
    bundle = prepared.text_bundle()
    assert "(ekspertiz raporu)" in bundle and "Bagaj kapağı: Değişen" in bundle  # ANALYZE reads the X column too
    assert "XXXXXXXXXXXXX0030" not in bundle


def test_scrub_report_text_removes_people_and_ids() -> None:
    text = "\n".join([
        "Müşteri", "Ahmet Yılmaz", "Ad Soyad / Ticaret Ünvanı:", "Mehmet Demir Otomotiv",
        "Plaka: 42 ABC 123", "Şasi No: NMTBA3BE10R123456", "Motor No: 1NR-FKE 778899",
        "Telefon: 0532 111 22 33", "Ekspertiz Yapan", "Ayşe Kaya", "Satıcı (veya vekili)", "Ali Veli",
        "Rapor No: SNT-2611-030", "Bagaj kapağı: Değişen", "Kilometre:", "110.000",
        "Kontrol: VF1RJA00X64512345 yazılı etiket",
    ])
    out = scrub_report_text(text)
    for secret in ("Ahmet Yılmaz", "Mehmet Demir", "42 ABC 123", "123456", "778899", "0532 111 22 33",
                   "Ayşe Kaya", "Ali Veli", "64512345"):
        assert secret not in out, secret
    for kept in ("Rapor No: SNT-2611-030", "Bagaj kapağı: Değişen", "Kilometre:\n110.000", "Müşteri\n[gizlendi]",
                 "*************2345"):  # round 5 KVKK: at most the last 4 VIN characters stay
        assert kept in out, kept
    assert "VF1RJA00X64" not in out
    assert scrub_report_text("") == ""


def test_report_extract_text_falls_back_to_plain_text() -> None:
    pdf = PdfText(pages=["Müşteri: Ahmet Yılmaz\nTavan: Orijinal"], has_text_layer=True, role="ekspertiz")
    assert report_extract_text(pdf) == "Müşteri: [gizlendi]\nTavan: Orijinal"


# --------------------------------------------------------------------------- capture photos


async def test_capture_photos_are_their_own_group(tmp_path: Path, settings: Settings) -> None:
    src = tmp_path / "20261129-213005_sahibinden_1310352887"
    shot = _png(src / "ekran-01.jpg", 1200, 900)
    photos = [_png(src / f"foto-0{i}.jpg", 1024, 768, (20 * i, 50, 50)) for i in range(1, 4)]
    avatar = _png(src / "foto-04.png", 120, 120)  # a seller avatar slipped through: never kept
    raw = RawInput(files=[shot, *photos, avatar], channel=Channel.WATCH_FOLDER)
    prepared = await prepare_input(raw, workdir=tmp_path / "data" / "analiz" / "_gelen_p", settings=settings)
    assert [p.name for p in prepared.images] == ["01_ekran-01.jpg"]  # screenshots only
    assert [p.name for p in prepared.photos] == ["02_foto-01.jpg", "03_foto-02.jpg", "04_foto-03.jpg"]
    assert all(p.parent == tmp_path / "data" / "analiz" / "_gelen_p" for p in prepared.photos)
    assert prepared.needs_extract and prepared.listing_images == prepared.images
    joined = "\n".join(prepared.messages)
    assert "foto-04.png: araç fotoğrafı için çok küçük" in joined
    assert joined.startswith("Alındı: 1 görsel, 3 fotoğraf")


async def test_photos_alone_do_not_trigger_extract(tmp_path: Path, settings: Settings) -> None:
    photo = _png(tmp_path / "foto-01.jpg", 1024, 768)
    prepared = await prepare_input(RawInput(files=[photo], text=LISTING_TEXT, channel=Channel.WATCH_FOLDER),
                                   workdir=tmp_path / "w", settings=settings)
    assert prepared.photos and not prepared.images
    assert not prepared.needs_extract and prepared.raw_listing is not None  # text listing; photos for ANALYZE


def test_avif_photo_is_read_when_pillow_supports_it(tmp_path: Path) -> None:
    from PIL import features

    if not features.check("avif"):
        pytest.skip("this Pillow build has no AVIF codec")
    path = tmp_path / "foto-01.avif"
    Image.new("RGB", (800, 600), (10, 120, 200)).save(path, format="AVIF")
    assert classify_file(path) is FileKind.IMAGE


async def test_avif_photo_becomes_png_for_claude(tmp_path: Path, settings: Settings) -> None:
    from PIL import features

    if not features.check("avif"):
        pytest.skip("this Pillow build has no AVIF codec")
    path = tmp_path / "foto-01.avif"
    Image.new("RGB", (800, 600), (10, 120, 200)).save(path, format="AVIF")
    prepared = await prepare_input(RawInput(files=[path], channel=Channel.WATCH_FOLDER), workdir=tmp_path / "w",
                                   settings=settings)
    assert [p.suffix for p in prepared.photos] == [".png"]


def test_prepared_input_defaults_keep_old_callers_working(tmp_path: Path) -> None:
    prepared = PreparedInput(raw=RawInput(text="x", channel=Channel.CLI), workdir=tmp_path)
    assert prepared.photos == [] and prepared.list_rows == [] and prepared.page_kind is None
    assert prepared.listing_images == [] and not prepared.is_list_capture
