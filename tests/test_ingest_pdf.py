"""PDF intake (spec 4.1): text layer first with Turkish glyph repair, render pages without one."""

from __future__ import annotations

import io
from pathlib import Path

import pymupdf
import pytest
from PIL import Image

from kelepir.ingest.pdf import PdfText, classify_pdf_text, fix_split_glyphs, read_pdf_text, render_pages

LISTING_TEXT = (
    "Ilan No 1310352887 Ilan Tarihi 18 Kasim 2026 Marka Toyota Seri Corolla Model 1.8 Hybrid Dream "
    "Kasa Tipi Sedan Vites Otomatik Kimden Sahibinden Takas Hayir sahibinden.com"
)
REPORT_TEXT = (
    "Ekspertiz Raporu Rapor No 12345 Parca Adi Tespit Aciklama Kaporta Boya Kalinligi mikron "
    "Motor Performans Test Sonucu Orijinal Degisen"
)


# --------------------------------------------------------------------------- glyph repair


@pytest.mark.parametrize(
    ("raw", "fixed"),
    [
        ("Mü ş teri Adı", "Müşteri Adı"),  # docs/research/verify_damage_expert.json
        ("De ğ i ş mi ş", "Değişmiş"),
        ("Sa ğ Ön Çamurluk", "Sağ Ön Çamurluk"),
        ("SağÖn Çamurluk", "Sağ Ön Çamurluk"),  # run-together words (same source)
        ("SolArkaÇamurluk", "Sol Arka Çamurluk"),
        ("Sol Ç amurluk Boyal ı.", "Sol Çamurluk Boyalı."),
        ("İ şlemli parça", "İşlemli parça"),
        ("De˘gis¸en", "Değişen"),  # spacing breve before, cedilla after
        ("o¨n", "ön"),
        ("˙Istanbul", "İstanbul"),
        ("şasi", "şasi"),  # combining cedilla -> NFC
        ("ﬁyat", "fiyat"),
        ("ka­put", "kaput"),
        ("1.250.000 TL", "1.250.000 TL"),
    ],
)
def test_fix_split_glyphs(raw: str, fixed: str) -> None:
    assert fix_split_glyphs(raw) == fixed


@pytest.mark.parametrize(
    "text",
    ["Motor Kaputu: Orijinal", "1.5 dCi EDC", "MultiJet", "Sağlam araç", "Ortalama", "TÜVTÜRK raporu", "ışık",
     "c, ç, d", "Arkadaş", "", "Tramer 12.500 TL"],
)
def test_fix_split_glyphs_leaves_normal_text_alone(text: str) -> None:
    assert fix_split_glyphs(text) == text


def test_classify_pdf_text() -> None:
    assert classify_pdf_text(LISTING_TEXT) == "ilan"
    assert classify_pdf_text(REPORT_TEXT) == "ekspertiz"
    assert classify_pdf_text("Fatura toplam tutar") == "bilinmiyor"


# --------------------------------------------------------------------------- reading


def _text_pdf(path: Path, pages: list[str]) -> Path:
    doc = pymupdf.open()
    for text in pages:
        page = doc.new_page()
        if text:
            page.insert_textbox(pymupdf.Rect(40, 40, 560, 800), text, fontname="helv", fontsize=11)
    doc.save(path)
    doc.close()
    return path


def _scanned_pdf(path: Path, count: int = 2) -> Path:
    buf = io.BytesIO()
    Image.new("RGB", (300, 400), (200, 210, 220)).save(buf, format="PNG")
    doc = pymupdf.open()
    for _ in range(count):
        page = doc.new_page()
        page.insert_image(page.rect, stream=buf.getvalue())
    doc.save(path)
    doc.close()
    return path


def test_text_layer_pdf(tmp_path: Path) -> None:
    pdf = read_pdf_text(_text_pdf(tmp_path / "ilan.pdf", [LISTING_TEXT, ""]))
    assert pdf.has_text_layer
    assert pdf.page_count == 2
    assert pdf.image_pages == [1]  # the blank second page needs vision
    assert "Corolla" in pdf.pages[0]
    assert pdf.role == "ilan"
    assert pdf.error is None and not pdf.encrypted
    assert "Corolla" in pdf.text


def test_report_pdf_role(tmp_path: Path) -> None:
    pdf = read_pdf_text(_text_pdf(tmp_path / "rapor.pdf", [REPORT_TEXT]))
    assert pdf.has_text_layer and pdf.role == "ekspertiz"


def test_scanned_pdf_has_no_text_layer_and_renders(tmp_path: Path) -> None:
    path = _scanned_pdf(tmp_path / "tarama.pdf", count=3)
    pdf = read_pdf_text(path)
    assert not pdf.has_text_layer
    assert pdf.image_pages == [0, 1, 2]
    assert pdf.role is None
    out = render_pages(path, tmp_path / "png", dpi=72)
    assert [p.name for p in out] == ["tarama_s01.png", "tarama_s02.png", "tarama_s03.png"]
    with Image.open(out[0]) as image:
        assert image.size == (595, 842)  # A4 (PyMuPDF default page) at 72 dpi
    assert [p.name for p in render_pages(path, tmp_path / "sub", dpi=72, pages=[2, 0, 9])] == [
        "tarama_s01.png", "tarama_s03.png"]
    assert len(render_pages(path, tmp_path / "max", dpi=72, max_pages=1)) == 1


def test_encrypted_pdf_reports_error(tmp_path: Path) -> None:
    doc = pymupdf.open()
    doc.new_page().insert_text((72, 72), "gizli", fontname="helv")
    path = tmp_path / "sifreli.pdf"
    doc.save(path, encryption=pymupdf.PDF_ENCRYPT_AES_256, user_pw="u", owner_pw="o")
    doc.close()
    pdf = read_pdf_text(path)
    assert pdf.encrypted and not pdf.has_text_layer
    assert pdf.error and "şifreli" in pdf.error
    assert render_pages(path, tmp_path / "png") == []


@pytest.mark.parametrize("content", [b"%PDF-1.4 garbage", b"", b"not a pdf at all"])
def test_broken_pdf_never_raises(tmp_path: Path, content: bytes) -> None:
    path = tmp_path / "bozuk.pdf"
    path.write_bytes(content)
    pdf = read_pdf_text(path)
    assert isinstance(pdf, PdfText)
    assert not pdf.has_text_layer and pdf.error
    assert render_pages(path, tmp_path / "png") == []
