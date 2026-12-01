"""Layout reading of ekspertiz PDFs (samples/eval/REPORT.md, pdf_py.diff): X-mark tables become
'Parça: Durum' lines, picture diagram pages are flagged as visual pages, find_tables stays off.

Inputs: the synthetic golden report PDFs (samples/golden/artifacts 030/034/027, no personal data)
and small synthetic PDFs built here. The real Renew reports are never used (they carry plates).
"""

from __future__ import annotations

import io
from pathlib import Path
from typing import Any

import pymupdf
import pytest
from PIL import Image

from kelepir.ingest import pdf as pdf_mod
from kelepir.ingest.pdf import (
    PdfText,
    drop_repeated_lines,
    layout_page_text,
    mark_table_lines,
    read_pdf_text,
    visual_page_indexes,
)

GOLDEN = Path(__file__).resolve().parents[1] / "samples" / "golden" / "artifacts"


def _golden(case: str) -> Path:
    path = GOLDEN / case / "ekspertiz.pdf"
    if not path.is_file():
        pytest.skip(f"golden artifact {case} missing")
    return path


def _png_bytes(width: int = 300, height: int = 200, colour: tuple[int, int, int] = (200, 30, 30)) -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (width, height), colour).save(buf, format="PNG")
    return buf.getvalue()


def _x_table_page(doc: Any, rows: list[tuple[str, str]], *, note: tuple[str, str] | None = None) -> None:
    """A ruled-looking X-mark table drawn at word coordinates (like reportlab/Chrome reports).

    ASCII spellings ('Boyali', 'Degisen'): the built-in Helvetica has no Turkish glyphs, and the
    reader compares folded words anyway (the golden PDFs cover the Turkish spellings)."""
    page = doc.new_page()
    page.insert_text((40, 50), "KAPORTA - PARCA DURUMU", fontname="helv", fontsize=12)
    columns = {"Orijinal": 220, "Lokal Boyali": 300, "Boyali": 400, "Degisen": 470}
    page.insert_text((40, 90), "Parça", fontname="helv", fontsize=10)
    for label, x in columns.items():
        page.insert_text((x, 90), label, fontname="helv", fontsize=10)
    y = 110
    for part, status in rows:
        page.insert_text((40, y), part, fontname="helv", fontsize=10)
        page.insert_text((columns[status] + 10, y), "X", fontname="helv", fontsize=10)
        if note and note[0] == part:
            page.insert_text((520, y), note[1], fontname="helv", fontsize=8)
        y += 18


# --------------------------------------------------------------------------- golden reports


def test_golden_030_x_table_keeps_the_replaced_column() -> None:
    result = read_pdf_text(_golden("030"))
    assert result.role == "ekspertiz" and result.has_text_layer
    layout = result.layout_text
    assert "--- sayfa 1 ---" in layout
    assert "[İşaretli tablo" in layout
    assert "Bagaj kapağı: Değişen" in layout and "Arka tampon: Değişen" in layout
    assert "Motor kaputu: Orijinal" in layout and "Tavan: Orijinal" in layout
    # The old sort=True text loses the X column (the eval read 'Değişen' parts as 'Boyalı').
    assert "Bagaj kapağı: Değişen" not in result.text
    assert result.visual_pages == []  # no picture diagram: text only for EXTRACT


def test_golden_034_x_table_painted_rear_door() -> None:
    result = read_pdf_text(_golden("034"))
    assert result.page_count == 2 and result.role == "ekspertiz"
    assert "Sol arka kapı: Boyalı" in result.layout_text
    assert "Sağ arka kapı: Orijinal" in result.layout_text
    assert result.layout_text.count("--- sayfa ") == 2
    assert result.visual_pages == []


def test_golden_scanned_report_is_all_visual() -> None:
    result = read_pdf_text(_golden("027"))
    assert not result.has_text_layer and result.image_pages == [0]
    assert result.visual_pages == [0]  # rendered for EXTRACT
    assert result.layout_pages == [] and result.layout_text == result.text


# --------------------------------------------------------------------------- synthetic pages


def test_mark_table_reader_maps_marks_to_the_nearest_column(tmp_path: Path) -> None:
    doc = pymupdf.open()
    _x_table_page(doc, [("Motor kaputu", "Orijinal"), ("Bagaj kapagi", "Degisen"), ("Sol arka kapi", "Boyali"),
                        ("Sag on kapi", "Lokal Boyali")], note=("Bagaj kapagi", "civatali"))
    path = tmp_path / "x.pdf"
    doc.save(path)
    doc.close()
    with pymupdf.open(path) as reopened:
        regions = mark_table_lines(reopened[0])
        assert len(regions) == 1
        lines = regions[0][1]
        assert lines[0].startswith("[İşaretli tablo — sütunlar: Orijinal / Lokal Boyalı / Boyalı / Değişen")
        assert "Motor kaputu: Orijinal" in lines and "Sol arka kapi: Boyalı" in lines
        assert "Sag on kapi: Lokal Boyalı" in lines
        assert "Bagaj kapagi: Değişen (not: civatali)" in lines
        text = layout_page_text(reopened[0])
        assert text.index("KAPORTA") < text.index("Motor kaputu: Orijinal")
        assert "Bagaj kapagi: Değişen" not in reopened[0].get_text("text", sort=True)  # the plain text loses it


def test_find_tables_is_off_by_default() -> None:
    class Page:
        rect = pymupdf.Rect(0, 0, 595, 842)

        def get_text(self, kind: str, sort: bool = False) -> list[Any]:
            return []

        def find_tables(self) -> Any:  # ~1 s per page on real reports: must not run by default
            raise AssertionError("find_tables called")

    assert layout_page_text(Page()) == ""
    with pytest.raises(AssertionError):
        Page().find_tables()


def test_legend_page_with_diagram_picture_is_a_visual_page(tmp_path: Path) -> None:
    doc = pymupdf.open()
    _x_table_page(doc, [("Motor kaputu", "Orijinal"), ("Tavan", "Orijinal"), ("Bagaj kapagi", "Orijinal")])
    diagram = doc.new_page()
    diagram.insert_text((40, 50), "GOVDE SEMASI - boya ve degisen parcalar", fontname="helv", fontsize=12)
    diagram.insert_text((40, 80), "B: Boyali   B/2: Lokal Boyali   D: Degisen", fontname="helv", fontsize=10)
    diagram.insert_image(pymupdf.Rect(60, 120, 520, 520), stream=_png_bytes())  # the car outline
    photo_page = doc.new_page()  # a big photo, but its page lists every part status in text
    photo_page.insert_text((40, 50), "Kaporta: Orijinal Orijinal Orijinal Boyali Degisen Orijinal Orijinal",
                           fontname="helv", fontsize=9)
    photo_page.insert_image(pymupdf.Rect(60, 120, 520, 520), stream=_png_bytes(colour=(20, 80, 20)))
    path = tmp_path / "rapor.pdf"
    doc.save(path)
    doc.close()
    with pymupdf.open(path) as reopened:
        assert visual_page_indexes(reopened) == [1]
    result = read_pdf_text(path)
    assert result.visual_pages == [1] and result.image_pages == []
    assert "(metin yok" not in result.layout_text  # every page has text


def test_text_less_page_inside_a_text_report_is_visual(tmp_path: Path) -> None:
    doc = pymupdf.open()
    _x_table_page(doc, [("Motor kaputu", "Orijinal"), ("Tavan", "Orijinal"), ("Bagaj kapagi", "Degisen")])
    scan = doc.new_page()
    scan.insert_image(scan.rect, stream=_png_bytes(400, 560, (240, 240, 240)))
    path = tmp_path / "karma.pdf"
    doc.save(path)
    doc.close()
    result = read_pdf_text(path)
    assert result.image_pages == [1] and result.visual_pages == [1]
    assert "--- sayfa 2 ---\n(metin yok: sayfa görsel olarak eklendi)" in result.layout_text


def test_repeated_headers_are_kept_once() -> None:
    pages = [f"ACME EKSPERTİZ\nRapor No 9\nsayfa {i} içerik" for i in range(1, 5)]
    out = drop_repeated_lines(pages)
    assert out[0].startswith("ACME EKSPERTİZ\nRapor No 9")
    assert all("ACME EKSPERTİZ" not in page for page in out[1:])
    assert [page.splitlines()[-1] for page in out] == [f"sayfa {i} içerik" for i in range(1, 5)]
    assert drop_repeated_lines(pages[:2]) == pages[:2]  # too few pages to call anything a header


def test_layout_text_falls_back_and_private_use_glyphs_are_dropped() -> None:
    assert PdfText(pages=["düz metin"]).layout_text == "düz metin"
    assert pdf_mod._clean_word(" Orijinal ") == "Orijinal"


def test_unreadable_or_encrypted_pdfs_still_never_raise(tmp_path: Path) -> None:
    bad = tmp_path / "bozuk.pdf"
    bad.write_bytes(b"%PDF-1.4 not really")
    assert read_pdf_text(bad).error
    doc = pymupdf.open()
    doc.new_page().insert_text((40, 50), "Ekspertiz raporu gizli", fontname="helv", fontsize=10)
    locked = tmp_path / "sifreli.pdf"
    doc.save(locked, encryption=pymupdf.PDF_ENCRYPT_AES_256, owner_pw="o", user_pw="u")
    doc.close()
    result = read_pdf_text(locked)
    assert result.encrypted and result.layout_pages == [] and result.visual_pages == []
