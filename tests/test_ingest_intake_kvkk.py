"""Intake text decoding (UTF-16 BOM, NUL rejection) and raw copies under the raw folder (KVKK,
spec 1.6 / 9 and decision D7: raw documents at most 14 days, only derived material in analiz)."""

from __future__ import annotations

import codecs
import os
import time
from pathlib import Path

import pymupdf
from PIL import Image

from kelepir.config.settings import Settings
from kelepir.core.enums import Channel
from kelepir.core.models import RawInput
from kelepir.ingest.intake import decode_text, prepare_input, raw_copy_dir, read_text_file

HEAVY = "Ağır Hasar Kayıtlı: Evet\nLPG yok, kaput orijinal."


# --------------------------------------------------------------------------- decoding


def test_utf16_with_bom_is_decoded(tmp_path: Path) -> None:
    # Notepad 'Unicode' and PowerShell 5.1 Out-File write UTF-16 LE with a BOM.
    le = tmp_path / "le.txt"
    le.write_bytes(codecs.BOM_UTF16_LE + HEAVY.encode("utf-16-le"))
    be = tmp_path / "be.txt"
    be.write_bytes(codecs.BOM_UTF16_BE + HEAVY.encode("utf-16-be"))
    u32 = tmp_path / "u32.txt"
    u32.write_bytes(codecs.BOM_UTF32_LE + HEAVY.encode("utf-32-le"))
    for path in (le, be, u32):
        text = read_text_file(path)
        assert text == HEAVY, path.name
        assert "\x00" not in text


def test_bomless_utf16_and_cp1254_and_utf8() -> None:
    assert decode_text(HEAVY.encode("utf-16-le")) == HEAVY
    assert decode_text(HEAVY.encode("utf-16-be")) == HEAVY
    assert decode_text(HEAVY.encode("cp1254")) == HEAVY
    assert decode_text(codecs.BOM_UTF8 + HEAVY.encode("utf-8")) == HEAVY


def test_decodes_with_nul_are_rejected() -> None:
    assert decode_text(b"\x00\x01\x02binary\x00\xff") == ""  # binary: nothing, never 'ÿşA\x00…'
    assert decode_text(b"") == ""


def test_truncated_utf8_keeps_turkish_letters() -> None:
    data = ("ş" * 10).encode("utf-8")[:-1]  # cut inside the last character
    assert decode_text(data, truncated=True) == "ş" * 9


async def test_binary_text_file_is_skipped_with_a_note(tmp_path: Path, settings: Settings) -> None:
    junk = tmp_path / "bozuk.txt"
    junk.write_bytes(b"\x00\x00\x00\x00\x10\x00\x00")
    good = tmp_path / "ilan.txt"
    good.write_bytes(codecs.BOM_UTF16_LE + HEAVY.encode("utf-16-le"))
    prepared = await prepare_input(RawInput(files=[junk, good], channel=Channel.WATCH_FOLDER),
                                   workdir=tmp_path / "w", settings=settings)
    assert prepared.texts == [HEAVY]  # the F4 phrase survives
    assert any("bozuk.txt: metin olarak okunamadı" in m for m in prepared.messages)


# --------------------------------------------------------------------------- raw copies (D7)


def test_raw_copy_dir_layout(tmp_path: Path) -> None:
    data = tmp_path / "data"
    assert raw_copy_dir(data / "analiz" / "_gelen_20261129_ab") == data / "raw" / "girdi" / "_gelen_20261129_ab"
    followup = data / "analiz" / "42" / "20261129-2130_ek"
    assert raw_copy_dir(followup) == data / "raw" / "girdi" / "42" / "20261129-2130_ek"
    assert raw_copy_dir(tmp_path / "w") == tmp_path / "w" / "kaynak"  # ad-hoc work folder
    assert raw_copy_dir(data / "analiz" / "x", tmp_path / "elle") == tmp_path / "elle"


def _pdf(path: Path, text: str) -> Path:
    doc = pymupdf.open()
    doc.new_page().insert_textbox(pymupdf.Rect(40, 40, 560, 800), text, fontname="helv", fontsize=11)
    doc.save(path)
    doc.close()
    return path


async def test_originals_and_page_copies_go_to_the_raw_folder(tmp_path: Path, settings: Settings) -> None:
    src = tmp_path / "src"
    src.mkdir()
    shot = src / "ekran.png"
    Image.new("RGB", (800, 600), (5, 5, 5)).save(shot, format="PNG")
    page_pdf = _pdf(src / "ilan.pdf", "Ilan No 1310352887 Marka Toyota Seri Corolla Satici Ahmet Yilmaz 0532 111 22 33")
    html = src / "sayfa.html"
    html.write_text("<html><body><h1>Toyota Corolla</h1><p>Satıcı: Ahmet Yılmaz</p></body></html>", encoding="utf-8")
    payload = src / "veri.json"
    payload.write_text('{"satici": "Ahmet Yılmaz"}', encoding="utf-8")
    old = time.time() - 40 * 86400
    for path in (shot, page_pdf, html, payload):
        os.utime(path, (old, old))  # downloaded weeks ago

    data = tmp_path / "data"
    work = data / "analiz" / "_gelen_20261129_ab"
    raw = RawInput(files=[shot, page_pdf, html, payload], channel=Channel.WATCH_FOLDER)
    prepared = await prepare_input(raw, workdir=work, settings=settings)

    raw_dir = data / "raw" / "girdi" / "_gelen_20261129_ab"
    assert prepared.raw_dir == raw_dir
    assert sorted(p.name for p in raw_dir.iterdir()) == ["01_ekran.png", "02_ilan.pdf", "03_sayfa.html", "04_veri.json"]
    # Only derived material in the work folder: the image copy Claude reads, nothing else.
    assert sorted(p.name for p in work.iterdir()) == ["01_ekran.png"]
    assert not (work / "kaynak").exists()
    assert prepared.pdfs[0].path == raw_dir / "02_ilan.pdf"
    assert {p.parent for p in prepared.other_files} == {raw_dir}
    # The 14-day retention counts from intake, not from the original's old modification time.
    assert all(p.stat().st_mtime > time.time() - 3600 for p in raw_dir.iterdir())


async def test_followup_material_is_filed_under_the_listing(tmp_path: Path, settings: Settings) -> None:
    report = _pdf(tmp_path / "ekspertiz.pdf", "Ekspertiz Raporu Kaporta Orijinal Boya mikron")
    work = tmp_path / "data" / "analiz" / "42" / "20261130-0900_ek"
    prepared = await prepare_input(RawInput(files=[report], channel=Channel.TELEGRAM), workdir=work,
                                   settings=settings)
    assert prepared.pdfs[0].path == tmp_path / "data" / "raw" / "girdi" / "42" / "20261130-0900_ek" / "01_ekspertiz.pdf"
