"""Intake (spec 4.1): file classification, 90 s grouping, prepare_input, Telegram sessions."""

from __future__ import annotations

import io
from datetime import datetime, timedelta
from pathlib import Path

import pymupdf
import pytest
from PIL import Image

from kelepir.config.settings import Settings
from kelepir.core.enums import Channel, ListingSource, Visibility
from kelepir.core.models import RawInput, RawListing
from kelepir.core.timeutil import tr_tz
from kelepir.db.connection import Database
from kelepir.ingest import intake
from kelepir.ingest.intake import (
    FileKind,
    IntakeSessionManager,
    classify_file,
    group_by_time,
    prepare_input,
    read_shortcut,
    recent_sessions,
    record_session,
    set_session_listing,
)

T0 = datetime(2026, 11, 29, 10, 0, tzinfo=tr_tz())
SAHIBINDEN = "https://www.sahibinden.com/ilan/vasita-otomobil-toyota-corolla-1.8-hybrid-dream-1310352887/detay"


def _png(path: Path, width: int, height: int, colour: tuple[int, int, int] = (10, 20, 30)) -> Path:
    Image.new("RGB", (width, height), colour).save(path, format="PNG")
    return path


def _text_pdf(path: Path, text: str) -> Path:
    doc = pymupdf.open()
    doc.new_page().insert_textbox(pymupdf.Rect(40, 40, 560, 800), text, fontname="helv", fontsize=11)
    doc.save(path)
    doc.close()
    return path


def _scanned_pdf(path: Path) -> Path:
    buf = io.BytesIO()
    Image.new("RGB", (100, 140), (250, 250, 250)).save(buf, format="PNG")
    doc = pymupdf.open()
    page = doc.new_page()
    page.insert_image(page.rect, stream=buf.getvalue())
    doc.save(path)
    doc.close()
    return path


# --------------------------------------------------------------------------- classification


def test_classify_by_magic_bytes_and_suffix(tmp_path: Path) -> None:
    png_as_txt = _png(tmp_path / "ekran.txt", 10, 10)
    assert classify_file(png_as_txt) is FileKind.IMAGE
    pdf_as_bin = _text_pdf(tmp_path / "rapor.bin", "Ekspertiz")
    assert classify_file(pdf_as_bin) is FileKind.PDF
    heic = tmp_path / "IMG_0001.HEIC"
    heic.write_bytes(b"\x00\x00\x00\x18ftypheic\x00\x00\x00\x00mif1heic")
    assert classify_file(heic) is FileKind.UNSUPPORTED
    cases = {
        "not.txt": (b"Marka Toyota", FileKind.TEXT),
        "sayfa.html": (b"<html><body>x</body></html>", FileKind.HTML),
        "veri.json": (b'{"a": 1}', FileKind.JSON),
        "uyari.eml": (b"Subject: x\r\n\r\nbody", FileKind.EMAIL),
        "ilan.url": (b"[InternetShortcut]\r\nURL=https://example.com\r\n", FileKind.SHORTCUT),
        "tsb.xlsx": (b"PK\x03\x04rest", FileKind.SPREADSHEET),
        "video.mp4": (b"\x00\x00\x00\x18ftypisom", FileKind.UNSUPPORTED),
        "a.png.crdownload": (b"partial", FileKind.IGNORED),
        "desktop.ini": (b"[.ShellClassInfo]", FileKind.IGNORED),
        "~$belge.docx": (b"x", FileKind.IGNORED),
    }
    for name, (content, kind) in cases.items():
        path = tmp_path / name
        path.write_bytes(content)
        assert classify_file(path) is kind, name


def test_read_shortcut_formats(tmp_path: Path) -> None:
    url_file = tmp_path / "ilan.url"
    url_file.write_text("[InternetShortcut]\nURL=https://renewturkiye.com/ilan/x-365453\n", encoding="utf-8")
    webloc = tmp_path / "ilan.webloc"
    webloc.write_text("<plist><dict><key>URL</key><string>https://www.sahibinden.com/ilan/1310352887</string>"
                      "</dict></plist>", encoding="utf-8")
    assert read_shortcut(url_file) == ["https://renewturkiye.com/ilan/x-365453"]
    assert read_shortcut(webloc) == ["https://www.sahibinden.com/ilan/1310352887"]


# --------------------------------------------------------------------------- grouping


def test_group_by_time_window_boundaries() -> None:
    a, b, c, d = (Path(n) for n in ("a.png", "b.png", "c.png", "d.png"))
    items = [
        (c, T0 + timedelta(seconds=180)),
        (a, T0),
        (b, T0 + timedelta(seconds=90)),  # exactly 90 s after a -> joins
        (d, T0 + timedelta(seconds=271)),  # 91 s after c -> new group
    ]
    assert group_by_time(items) == [[a, b, c], [d]]
    assert group_by_time(items, window_s=60) == [[a], [b], [c], [d]]
    assert group_by_time([]) == []


# --------------------------------------------------------------------------- prepare_input


async def test_prepare_mixed_material(tmp_path: Path, settings: Settings) -> None:
    src = tmp_path / "src"
    src.mkdir()
    tall = _png(src / "uzun ekran.png", 400, 4000)
    photo = _png(src / "foto.jpg.png", 1600, 1200, (90, 90, 90))  # landscape photo: kept whole
    duplicate = src / "kopya.png"
    duplicate.write_bytes(tall.read_bytes())
    report = _text_pdf(src / "ekspertiz.pdf", "Ekspertiz Raporu Rapor No 99 Parca Adi Tespit Kaporta Orijinal "
                                             "Degisen Boya Kalinligi mikron Motor Performans")
    scan = _scanned_pdf(src / "tarama.pdf")
    note = src / "aciklama.txt"
    note.write_text("Aracım hatasız, boyasız. Takas olmaz.", encoding="cp1254")
    shortcut = src / "link.url"
    shortcut.write_text("[InternetShortcut]\nURL=https://renewturkiye.com/ilan/renault-clio-1.0-tce-365111\n",
                        encoding="utf-8")
    empty = src / "bos.png"
    empty.write_bytes(b"")
    raw = RawInput(files=[tall, photo, duplicate, report, scan, note, shortcut, empty, src / "yok.png"],
                   text=f"Şu ilan: {SAHIBINDEN}", channel=Channel.PANEL)
    work = tmp_path / "analiz" / "1"
    prepared = await prepare_input(raw, workdir=work, settings=settings)

    names = [p.name for p in prepared.images]
    assert names[:3] == ["01_uzun-ekran_parca01.png", "01_uzun-ekran_parca02.png", "01_uzun-ekran_parca03.png"]
    assert "02_foto-jpg.png" in names
    assert "05_tarama_s01.png" in names  # scanned PDF rendered for EXTRACT
    assert all(p.parent == work for p in prepared.images)
    # KVKK (spec 1.6/9): originals are raw documents under data/raw (14 days), not in data/analiz
    raw_copies = tmp_path / "raw" / "girdi" / "1"
    assert (raw_copies / "01_uzun-ekran.png").exists() and not (work / "kaynak").exists()
    assert prepared.raw_dir == raw_copies
    assert all(p.path is not None and p.path.parent == raw_copies for p in prepared.pdfs)
    assert prepared.needs_extract
    assert [p.role for p in prepared.pdfs] == ["ekspertiz", None]
    assert prepared.report_pdfs and prepared.report_pdfs[0].has_text_layer
    assert prepared.texts[0].startswith("Şu ilan:")
    assert "Aracım hatasız" in prepared.texts[1]  # cp1254 text file decoded
    assert [(ln.source, ln.listing_id, ln.fetchable) for ln in prepared.links] == [
        (ListingSource.SAHIBINDEN, "1310352887", False), (ListingSource.RENEW, "365111", True)]
    assert prepared.marketplace_link is not None and prepared.marketplace_link.listing_id == "1310352887"
    assert prepared.listing_identity() == (ListingSource.SAHIBINDEN, "1310352887")
    assert [ln.listing_id for ln in prepared.fetchable_links] == ["365111"]
    assert prepared.raw_listing is None  # images present -> EXTRACT decides
    joined = "\n".join(prepared.messages)
    assert joined.startswith("Alındı: 2 görsel, 2 PDF, 1 metin dosyası, 1 uzun ekran görüntüsü parçalara bölündü, "
                             "2 bağlantı.")
    assert "kopya.png: aynı dosya ikinci kez geldi" in joined
    assert "bos.png: boş dosya" in joined
    assert "yok.png: dosya bulunamadı" in joined
    assert "ilan no 1310352887" in joined
    bundle = prepared.text_bundle()
    assert "[Metin 1]" in bundle and "(ekspertiz raporu)" in bundle


async def test_prepare_text_only_uses_normalizer(tmp_path: Path, settings: Settings,
                                                 monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[dict[str, object]] = []

    def fake_raw_from_text(text: str, *, channel: Channel, source: ListingSource, url: str | None,
                           observed_at: datetime | None) -> RawListing:
        calls.append({"text": text, "channel": channel, "source": source, "url": url})
        return RawListing(source=source, visibility=Visibility.USER_SUBMITTED, channel=channel, description=text)

    monkeypatch.setattr(intake, "raw_from_text", fake_raw_from_text)
    raw = RawInput(text=f"Toyota Corolla 1.8 Hybrid 2020, 1.195.000 TL\n{SAHIBINDEN}", channel=Channel.TELEGRAM)
    prepared = await prepare_input(raw, workdir=tmp_path / "w", settings=settings)
    assert not prepared.needs_extract
    assert prepared.raw_listing is not None
    assert prepared.raw_listing.source is ListingSource.SAHIBINDEN
    assert prepared.raw_listing.source_listing_id == "1310352887"
    assert calls[0]["url"] == SAHIBINDEN and calls[0]["channel"] is Channel.TELEGRAM


async def test_prepare_text_only_before_normalizer_exists(tmp_path: Path, settings: Settings,
                                                          monkeypatch: pytest.MonkeyPatch) -> None:
    def not_ready(*_a: object, **_k: object) -> RawListing:
        raise NotImplementedError

    monkeypatch.setattr(intake, "raw_from_text", not_ready)
    prepared = await prepare_input(RawInput(text="Marka Toyota", channel=Channel.CLI), workdir=tmp_path / "w",
                                   settings=settings)
    assert prepared.raw_listing is None and prepared.texts == ["Marka Toyota"]


async def test_prepare_listing_pdf_text_goes_to_normalizer(tmp_path: Path, settings: Settings,
                                                           monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[str] = []

    def fake(text: str, **kwargs: object) -> RawListing:
        seen.append(text)
        return RawListing(source=ListingSource.USER, visibility=Visibility.USER_SUBMITTED, channel=Channel.CLI)

    monkeypatch.setattr(intake, "raw_from_text", fake)
    pdf = _text_pdf(tmp_path / "ilan.pdf", "Ilan No 1310352887 Ilan Tarihi 18 Kasim 2026 Marka Toyota Seri Corolla "
                                           "Kasa Tipi Sedan Vites Otomatik Kimden Sahibinden")
    prepared = await prepare_input(RawInput(files=[pdf], channel=Channel.CLI), workdir=tmp_path / "w",
                                   settings=settings)
    assert prepared.pdfs[0].role == "ilan"
    assert not prepared.needs_extract
    assert prepared.raw_listing is not None and "Corolla" in seen[0]


async def test_prepare_other_files(tmp_path: Path, settings: Settings) -> None:
    html = tmp_path / "sayfa.html"
    html.write_text("<html><head><title>Corolla ilanı</title><script>x=1</script></head>"
                    "<body><h1>Toyota Corolla</h1><p>Fiyat 1.195.000 TL</p></body></html>", encoding="utf-8")
    payload = tmp_path / "eklenti.json"
    payload.write_text('{"url": "https://www.sahibinden.com/ilan/1310352887", "fields": {"Marka": "Toyota"}}',
                       encoding="utf-8")
    xlsx = tmp_path / "tsb.xlsx"
    xlsx.write_bytes(b"PK\x03\x04data")
    heic = tmp_path / "IMG.HEIC"
    heic.write_bytes(b"\x00\x00\x00\x18ftypheic....")
    prepared = await prepare_input(RawInput(files=[html, payload, xlsx, heic], channel=Channel.WATCH_FOLDER),
                                   workdir=tmp_path / "w", settings=settings)
    assert "Toyota Corolla" in prepared.texts[0] and "x=1" not in prepared.texts[0]
    assert prepared.structured == {"url": "https://www.sahibinden.com/ilan/1310352887", "fields": {"Marka": "Toyota"}}
    assert {p.suffix for p in prepared.other_files} == {".html", ".json", ".xlsx"}
    joined = "\n".join(prepared.messages)
    assert "tsb-import" in joined and "HEIC" in joined
    assert not prepared.needs_extract


async def test_prepare_warns_about_too_many_images(tmp_path: Path, settings: Settings) -> None:
    files = [_png(tmp_path / f"{i}.png", 20, 20, (i, i, i)) for i in range(settings.claude.max_images_per_call + 1)]
    prepared = await prepare_input(RawInput(files=files, channel=Channel.PANEL), workdir=tmp_path / "w",
                                   settings=settings)
    assert len(prepared.images) == len(files)
    assert any("parti halinde" in m for m in prepared.messages)


# --------------------------------------------------------------------------- Telegram sessions


def test_session_collects_items_within_window(tmp_path: Path) -> None:
    mgr = IntakeSessionManager()
    a, b = tmp_path / "a.jpg", tmp_path / "b.jpg"
    mgr.add("42", SAHIBINDEN, at=T0)
    mgr.add("42", a, at=T0 + timedelta(seconds=20), media_group_id="album1")
    mgr.add("42", b, at=T0 + timedelta(seconds=21), media_group_id="album1")
    mgr.add("42", "kaput orijinalmiş", at=T0 + timedelta(seconds=60))
    assert mgr.close_due(at=T0 + timedelta(seconds=149)) == []  # 89 s idle
    [raw] = mgr.close_due(at=T0 + timedelta(seconds=150))
    assert raw.files == [a, b]
    assert raw.links == [SAHIBINDEN]
    assert raw.note == "kaput orijinalmiş" and raw.text is None
    assert raw.channel is Channel.TELEGRAM and raw.chat_id == "42"
    assert raw.received_at == T0
    assert not mgr.is_open("42")


def test_session_expires_and_new_one_opens(tmp_path: Path) -> None:
    mgr = IntakeSessionManager()
    mgr.add("42", tmp_path / "a.jpg", at=T0)
    mgr.add("42", tmp_path / "b.jpg", at=T0 + timedelta(seconds=95))  # old session expired before this
    session = mgr.session("42")
    assert session is not None and session.files == [tmp_path / "b.jpg"]
    [old] = mgr.close_due(at=T0 + timedelta(seconds=100))
    assert old.files == [tmp_path / "a.jpg"]


def test_late_album_part_joins_its_session(tmp_path: Path) -> None:
    mgr = IntakeSessionManager()
    mgr.add("7", tmp_path / "1.jpg", at=T0, media_group_id="g")
    mgr.add("7", tmp_path / "2.jpg", at=T0 + timedelta(seconds=120), media_group_id="g")
    raw = mgr.close("7")
    assert raw is not None and raw.files == [tmp_path / "1.jpg", tmp_path / "2.jpg"]


def test_long_text_is_listing_text_and_close_without_session() -> None:
    mgr = IntakeSessionManager()
    long_text = "Marka: Toyota\nSeri: Corolla\nModel: 1.8 Hybrid Dream\nYıl: 2020\nKM: 148.000\nFiyat: 1.195.000 TL"
    mgr.add("1", long_text, at=T0)
    raw = mgr.close("1")
    assert raw is not None and raw.text == long_text and raw.note is None
    assert mgr.close("1") is None
    assert mgr.close("unknown") is None


def test_sessions_are_per_chat(tmp_path: Path) -> None:
    mgr = IntakeSessionManager(window_s=30)
    mgr.add("a", tmp_path / "1.jpg", at=T0)
    mgr.add("b", tmp_path / "2.jpg", at=T0 + timedelta(seconds=20))
    assert mgr.open_count == 2
    due = mgr.close_due(at=T0 + timedelta(seconds=40))
    assert [r.chat_id for r in due] == ["a"]
    assert mgr.is_open("b")


async def test_record_session_roundtrip(db: Database, tmp_path: Path) -> None:
    raw = RawInput(files=[tmp_path / "a.jpg"], links=[SAHIBINDEN], note="tel: 0555 111 22 33", channel=Channel.TELEGRAM,
                   chat_id="42", received_at=T0)
    session_id = await record_session(db, raw, closed_at=T0 + timedelta(seconds=90))
    rows = await recent_sessions(db)
    assert rows[0]["id"] == session_id and rows[0]["chat_id"] == "42" and rows[0]["channel"] == "telegram"
    assert "0555" not in rows[0]["items_json"]  # only lengths of free text are stored
    assert '"a.jpg"' in rows[0]["items_json"]
    await db.execute("INSERT INTO listing (source, source_listing_id, visibility, first_seen, last_seen) "
                     "VALUES ('user', 'x', 'user_submitted', '2026-11-29', '2026-11-29')")
    await set_session_listing(db, session_id, 1)
    assert (await recent_sessions(db))[0]["listing_id"] == 1
