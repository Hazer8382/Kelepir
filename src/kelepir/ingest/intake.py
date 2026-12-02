"""Intake: turn a RawInput into analysable material (spec 4.1). Owner: F (inputs).

Groups items (album / files within 90 s / replies) into one listing, tiles long screenshots,
reads PDF text layers, classifies links, and decides whether EXTRACT (Claude) is needed.
Text-layer PDFs and corporate JSON skip EXTRACT.

``prepare_input`` puts the analysis material into ``workdir`` (the listing's analysis folder:
image copies and tiles, rendered PDF pages) so Claude's ``Read`` tool only sees files inside its
cwd. Originals, printed listing PDFs, saved HTML pages and JSON payloads are raw documents
(KVKK, spec 1.6 / 9: kept at most 14 days): they are copied under the raw folder
(``data/raw/girdi/<session or listing>/<stamp>/``), never into the analysis folder.
Marketplace links are only parsed (never fetched); corporate detail links are left to the
pipeline, which fetches them through ``kelepir.sources``. Chrome extension page texts
(``sayfa.txt``) are recognised and their paint-diagram lines become listing part statuses
(:attr:`PreparedInput.page_damage`).

Ekspertiz reports (samples/eval/REPORT.md, decision 2026-11-30): every report PDF with a text
layer goes to EXTRACT at stage 1 - its layout text (X-mark tables kept, personal data scrubbed:
:func:`scrub_report_text`) as a data block plus only its visual pages (body diagrams, text-less
pages) as images (:attr:`PdfText.page_images`); one EXTRACT per report. Extension captures
(format 1.1): ``foto-NN.*`` files are the car's own photos (:attr:`PreparedInput.photos`, not
screenshots), and a search-result page (``Sayfa türü: liste``) becomes alert-row-level listings
(:attr:`PreparedInput.list_rows`) instead of one listing.
"""

from __future__ import annotations

import asyncio
import codecs
import functools
import json
import logging
import re
import shutil
import unicodedata
from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import datetime
from email import policy
from email.parser import BytesParser
from enum import StrEnum
from pathlib import Path
from typing import Any

from PIL import Image, UnidentifiedImageError
from pydantic import Field

from kelepir.config.settings import Settings
from kelepir.core.enums import Channel, ListingSource, Part
from kelepir.core.hashing import sha256_file
from kelepir.core.models import DamagePart, KModel, RawInput, RawListing, dumps
from kelepir.core.timeutil import now, to_db
from kelepir.db.connection import Database
from kelepir.ingest.capture import (
    PAGE_KIND_LIST,
    CapturePage,
    is_photo_name,
    list_raw_listings,
    merge_page_damage,
    parse_page_text,
    site_source,
)
from kelepir.ingest.links import LinkInfo, extract_links, parse_links
from kelepir.ingest.pdf import PdfText, read_pdf_text, render_pages
from kelepir.ingest.textutil import fold, html_to_text, slugify
from kelepir.ingest.tiling import MAX_TILE_HEIGHT, image_size, tile_image, unique_path
from kelepir.normalize.listing import raw_from_text
from kelepir.normalize.text import scrub_pii

log = logging.getLogger(__name__)

GROUP_WINDOW_S = 90
# Only tall, narrow images are scrolling screenshots worth slicing; photos (4:3, 3:2) stay whole.
TILE_MIN_ASPECT = 1.5
MAX_TEXT_FILE_BYTES = 2_000_000
MAX_LINKS_FROM_EMAIL = 20
SOURCE_SUBDIR = "kaynak"  # raw copies next to the work folder when no data layout is known
RAW_INTAKE_SUBDIR = "girdi"  # data/raw/girdi/<session or listing>/<stamp>/
# A listing photo is at least 400x300 in either orientation (the extension's own rule,
# extension/FORMAT.md 'Which pictures are listing photos'): smaller pictures are avatars/logos and
# are never kept (KVKK: photos only of cars).
PHOTO_MIN_SIDE = (400, 300)

_CLAUDE_IMAGE_SUFFIXES = frozenset({".png", ".jpg", ".jpeg", ".webp", ".gif"})
_IMAGE_SUFFIXES = _CLAUDE_IMAGE_SUFFIXES | {".bmp", ".tif", ".tiff"}
_UNSUPPORTED_IMAGE_SUFFIXES = frozenset({".heic", ".heif", ".avif"})
_TEXT_SUFFIXES = frozenset({".txt", ".text", ".md", ".log"})
_HTML_SUFFIXES = frozenset({".html", ".htm", ".xhtml"})
_SPREADSHEET_SUFFIXES = frozenset({".xlsx", ".xlsm", ".xls", ".csv", ".ods"})
_SHORTCUT_SUFFIXES = frozenset({".url", ".webloc"})
_PARTIAL_SUFFIXES = frozenset({".crdownload", ".part", ".partial", ".tmp", ".download", ".opdownload"})
_IGNORED_NAMES = frozenset({"desktop.ini", "thumbs.db", ".ds_store"})


class FileKind(StrEnum):
    """What kind of input a file is (by magic bytes first, then by suffix)."""

    IMAGE = "image"
    PDF = "pdf"
    TEXT = "text"
    HTML = "html"
    JSON = "json"
    EMAIL = "email"
    SHORTCUT = "shortcut"
    SPREADSHEET = "spreadsheet"
    UNSUPPORTED = "unsupported"
    IGNORED = "ignored"


def is_ignored_name(name: str) -> bool:
    """Temp/partial downloads and OS metadata files (never analysed)."""
    lowered = name.lower()
    return (
        lowered in _IGNORED_NAMES
        or lowered.startswith("~$")
        or lowered.startswith(".")
        or Path(lowered).suffix in _PARTIAL_SUFFIXES
    )


@functools.cache
def _avif_readable() -> bool:
    """Whether this Pillow build decodes AVIF (checked once, lazily: no work at import)."""
    try:
        from PIL import features

        return bool(features.check("avif"))
    except Exception:  # noqa: BLE001 - an old Pillow without the feature registry
        return False


def classify_file(path: Path) -> FileKind:
    """Classify an input file by its magic bytes, falling back to the suffix."""
    path = Path(path)
    if is_ignored_name(path.name):
        return FileKind.IGNORED
    suffix = path.suffix.lower()
    try:
        with path.open("rb") as fh:
            head = fh.read(32)
    except OSError:
        return FileKind.UNSUPPORTED
    if head.startswith(b"%PDF"):
        return FileKind.PDF
    if (
        head.startswith(b"\x89PNG\r\n\x1a\n")
        or head.startswith(b"\xff\xd8\xff")
        or head[:6] in (b"GIF87a", b"GIF89a")
        or (head[:4] == b"RIFF" and head[8:12] == b"WEBP")
        or head[:2] == b"BM"
        or head[:4] in (b"II*\x00", b"MM\x00*")
    ):
        return FileKind.IMAGE
    if head[4:8] == b"ftyp" and head[8:12] in (b"avif", b"avis"):
        # AVIF (extension photos from some sites): converted to PNG when Pillow can read it.
        return FileKind.IMAGE if _avif_readable() else FileKind.UNSUPPORTED
    if head[4:8] == b"ftyp" and head[8:12] in (b"heic", b"heix", b"hevc", b"heif", b"mif1", b"msf1"):
        return FileKind.UNSUPPORTED
    if suffix in _UNSUPPORTED_IMAGE_SUFFIXES:
        return FileKind.UNSUPPORTED
    if suffix in _IMAGE_SUFFIXES:
        return FileKind.IMAGE
    if suffix == ".pdf":
        return FileKind.PDF
    if suffix in _TEXT_SUFFIXES:
        return FileKind.TEXT
    if suffix in _HTML_SUFFIXES:
        return FileKind.HTML
    if suffix == ".json":
        return FileKind.JSON
    if suffix == ".eml":
        return FileKind.EMAIL
    if suffix in _SHORTCUT_SUFFIXES:
        return FileKind.SHORTCUT
    if suffix in _SPREADSHEET_SUFFIXES or head.startswith(b"PK\x03\x04"):
        return FileKind.SPREADSHEET
    return FileKind.UNSUPPORTED


class PreparedInput(KModel):
    """Material ready for normalisation / EXTRACT."""

    raw: RawInput
    workdir: Path
    texts: list[str] = Field(default_factory=list)  # listing text: pasted text, .txt/.html/.eml bodies
    # Files for EXTRACT: screenshots/tiles, other images, rendered PDF pages (a text report's
    # visual pages are in its ``PdfText.page_images`` too). The car's own photos are in ``photos``.
    images: list[Path] = Field(default_factory=list)
    pdfs: list[PdfText] = Field(default_factory=list)
    links: list[LinkInfo] = Field(default_factory=list)
    # EXTRACT (claude) is needed: listing images, or a text report next to other listing material.
    needs_extract: bool = False
    raw_listing: RawListing | None = None
    messages: list[str] = Field(default_factory=list)
    other_files: list[Path] = Field(default_factory=list)  # raw copies, not analysed (xlsx, json, html)
    structured: dict[str, Any] | None = None  # JSON payload file (extension export)
    # Part statuses read from an extension page's paint diagram (sayfa.txt 'HASAR ŞEMASI'),
    # source listing; merge them into an EXTRACT result with :func:`apply_page_damage`.
    page_damage: list[DamagePart] = Field(default_factory=list)
    raw_dir: Path | None = None  # where the raw copies of this input went
    # The car's own photos (extension 'foto-NN.*', format 1.1): their own group, fact source
    # 'photo'; EXTRACT reads at most a few of them after the screenshots. Never in ``images``.
    photos: list[Path] = Field(default_factory=list)
    # A search-result page capture ('Sayfa türü: liste'): one alert-row-level listing per
    # 'LİSTE SATIRLARI' line (keyed by the row URL; the pipeline processes them like mail rows).
    list_rows: list[RawListing] = Field(default_factory=list)
    page_kind: str | None = None  # 'ilan' / 'liste' for extension captures, else None

    @property
    def marketplace_link(self) -> LinkInfo | None:
        """First sahibinden/arabam link with a listing ID (identity for screenshots of that listing)."""
        return next((ln for ln in self.links if ln.kind == "marketplace" and ln.listing_id), None)

    @property
    def fetchable_links(self) -> list[LinkInfo]:
        """Corporate detail links the pipeline should fetch through ``kelepir.sources``."""
        return [ln for ln in self.links if ln.fetchable]

    @property
    def report_pdfs(self) -> list[PdfText]:
        """Ekspertiz reports with a text layer (each one gets its own EXTRACT)."""
        return [p for p in self.pdfs if p.role == "ekspertiz"]

    @property
    def is_list_capture(self) -> bool:
        return self.page_kind == PAGE_KIND_LIST

    @property
    def listing_images(self) -> list[Path]:
        """Images of the listing itself (screenshots, scans): ``images`` without the rendered
        pages of text reports, which go to their report's own EXTRACT."""
        report_pages = {Path(p) for pdf in self.report_pdfs for p in pdf.page_images}
        return [p for p in self.images if Path(p) not in report_pages]

    def listing_identity(self) -> tuple[ListingSource, str] | None:
        link = self.marketplace_link or next((ln for ln in self.links if ln.kind == "corporate" and ln.listing_id), None)
        return (link.source, link.listing_id) if link and link.listing_id else None

    def text_bundle(self) -> str:
        """All text material with Turkish section headers (for ANALYZE prompts).

        Reports come as their layout text (X-mark tables kept) with personal data scrubbed.
        """
        sections: list[str] = []
        for index, text in enumerate(self.texts, start=1):
            sections.append(f"[Metin {index}]\n{text}")
        for pdf in self.pdfs:
            if pdf.has_text_layer:
                name = pdf.path.name if pdf.path else "PDF"
                role = {"ekspertiz": "ekspertiz raporu", "ilan": "ilan sayfası"}.get(pdf.role or "", "belge")
                body = report_extract_text(pdf) if pdf.role == "ekspertiz" else pdf.text
                sections.append(f"[PDF: {name} ({role})]\n{body}")
        return "\n\n".join(sections)


# --------------------------------------------------------------------------- report text (KVKK)

# Report labels whose value is personal data (KVKK, spec 1.6): customer/buyer/seller/expert
# names, signatures, phones, addresses, ID numbers, plate, chassis and engine numbers. Folded,
# parentheses removed ('Alıcı (veya vekili)' -> 'alici').
_PERSONAL_REPORT_LABELS = frozenset({
    "musteri", "musteri adi", "musteri adi soyadi", "musteri ad soyad", "ad soyad", "adi soyadi", "ad soyadi",
    "isim", "alici", "satici", "alici ad soyad", "satici ad soyad", "eksper", "eksper adi", "eksper ad soyad",
    "ekspertiz yapan", "ekspertiz talep eden", "talep eden", "yetkili", "yetkili imza", "imza", "imzasi",
    "kontrol eden", "onaylayan", "hazirlayan", "teslim eden", "teslim alan", "telefon", "tel", "gsm", "cep",
    "cep telefonu", "e-mail", "e-posta", "eposta", "email", "mail", "adres", "vergi / tc numarasi", "tc",
    "tc no", "tc kimlik", "tc kimlik no", "t.c. kimlik no", "vergi no", "vergi numarasi", "ticaret unvani",
    "unvan", "unvani", "plaka", "plaka no", "sasi no", "sase no", "sasi numarasi", "sase numarasi", "vin",
    "motor no", "motor numarasi", "motor seri no",
})
_PERSONAL_LABEL_SUFFIXES = (" ad soyad", " adi soyadi", " yetkili", " imza", " imzasi")
# Common vehicle/report labels: never a person's value, so never redacted as one (two-column
# layouts put the next label right under a personal label, e.g. Garanti 'Ekspertiz Talep Eden' / 'KM').
_COMMON_REPORT_LABELS = frozenset({
    "km", "kilometre", "kilometresi", "arac kilometresi", "km bilgisi", "yakit", "yakit tipi", "vites",
    "vites tipi", "yakit tip/vites tip", "marka", "model", "marka/model/tip", "marka/model", "tip", "renk",
    "model yili", "yil", "rapor no", "rapor tarihi", "tarih", "paket", "talep edilen paket", "yedek anahtar",
    "motor", "motor hacmi", "kasa tipi", "sase", "sasi", "ruhsat", "muayene", "garanti", "arac bilgileri",
})
_REDACTED = "[gizlendi]"
# VIN: 17 characters without I/O/Q; the serial part (last 6) is hidden like the corporate sources do.
_VIN_RE = re.compile(r"(?<![A-Z0-9])([A-HJ-NPR-Z0-9]{11})([A-HJ-NPR-Z0-9]{6})(?![A-Z0-9])")
# Turkish plates outside a 'Plaka' label (report headers, photo captions): province 01-81 and the
# legal letter/digit splits (1 letter + 4-5 digits, 2 + 3-4, 3 + 2-3), so '16 V 140' is no plate.
_PLATE_RE = re.compile(r"(?<![A-Za-z0-9])(?:0[1-9]|[1-7]\d|8[01]) ?(?:[A-Z] ?\d{4,5}|[A-Z]{2} ?\d{3,4}|"
                       r"[A-Z]{3} ?\d{2,3})(?![A-Za-z0-9])")
_PLATE = "[plaka]"


def _report_label_key(text: str) -> str:
    key = re.sub(r"\([^)]*\)", " ", fold(text))
    return " ".join(key.replace(":", " ").split()).strip(" /.-")


def _is_personal_label(text: str) -> bool:
    key = _report_label_key(text)
    if not key or len(key) > 40:
        return False
    if key in _PERSONAL_REPORT_LABELS or key.endswith(_PERSONAL_LABEL_SUFFIXES):
        return True
    return any(part.strip() in _PERSONAL_REPORT_LABELS for part in key.split("/") if part.strip())


def _mask_vin(match: re.Match[str]) -> str:
    """A VIN keeps at most its last 4 characters (round 5, same as ``normalize.text.mask_vins``)."""
    vin = match.group(0)
    if not (any(c.isdigit() for c in vin) and any(c.isalpha() for c in vin)):
        return vin
    return "*" * (len(vin) - 4) + vin[-4:]


def scrub_report_text(text: str) -> str:
    """Report text without personal data before it reaches claude, a prompt or a file (KVKK).

    Values of personal labels are replaced by '[gizlendi]' - on the same line ('Müşteri: X') or
    on the next line, as layout text prints them ('Müşteri' / 'X'); VINs keep at most their last 4
    characters; plates anywhere become '[plaka]'; phones, e-mail, IBAN and engine numbers go
    through ``scrub_pii``. Free-text names inside remarks cannot be found reliably (same level as
    pasted listing text).
    """
    if not text:
        return text
    lines = text.splitlines()
    out = list(lines)
    for index, line in enumerate(lines):
        stripped = line.strip()
        label, sep, value = stripped.partition(":")
        if sep and label.strip() and _is_personal_label(label):
            if value.strip():
                out[index] = f"{label.strip()}: {_REDACTED}"
                continue
        elif not (stripped and _is_personal_label(stripped)):
            continue
        target = _value_line_after(lines, index)  # label alone: its value is on a later line
        if target is not None:
            out[target] = f": {_REDACTED}" if lines[target].strip().startswith(":") else _REDACTED
    return scrub_pii(_PLATE_RE.sub(_PLATE, _VIN_RE.sub(_mask_vin, "\n".join(out))))


def _next_filled(lines: Sequence[str], index: int) -> int | None:
    for candidate in range(index + 1, len(lines)):
        if lines[candidate].strip():
            return candidate
    return None


def _value_line_after(lines: Sequence[str], index: int) -> int | None:
    """Index of the value line of a personal label printed alone on line ``index``, or None when
    the next line is another label (two-column layouts: 'Label' / 'Label' / ': value')."""
    nxt = _next_filled(lines, index)
    if nxt is None:
        return None
    candidate = lines[nxt].strip()
    if candidate.startswith(":"):
        return nxt
    key = _report_label_key(candidate)
    if candidate.endswith(":") or _is_personal_label(candidate) or key in _COMMON_REPORT_LABELS:
        return None
    after = _next_filled(lines, nxt)
    if after is not None and lines[after].strip().startswith(":"):
        return None  # 'Label' / ': value' pairs: the next line is a label of its own
    return nxt


def report_extract_text(pdf: PdfText) -> str:
    """The text a report sends to EXTRACT / ANALYZE: layout text, personal data scrubbed."""
    return scrub_report_text(pdf.layout_text)


def group_by_time(items: Sequence[tuple[Path, datetime]], *, window_s: int = GROUP_WINDOW_S) -> list[list[Path]]:
    """Group loose files: a file within ``window_s`` of the previous one joins its group."""
    ordered = sorted(items, key=lambda item: (item[1], str(item[0])))
    groups: list[list[Path]] = []
    last: datetime | None = None
    for path, at in ordered:
        if last is None or (at - last).total_seconds() > window_s:
            groups.append([])
        groups[-1].append(path)
        last = at
    return groups


# --------------------------------------------------------------------------- file readers


_UTF16_BOMS = ((codecs.BOM_UTF32_LE, "utf-32"), (codecs.BOM_UTF32_BE, "utf-32"),
               (codecs.BOM_UTF16_LE, "utf-16"), (codecs.BOM_UTF16_BE, "utf-16"))


def _bomless_utf16(data: bytes) -> str | None:
    """'utf-16-le'/'utf-16-be' for BOM-less UTF-16 text (NUL in every other byte), else None."""
    sample = data[:4096]
    if len(sample) < 4:
        return None
    even, odd = sample[0::2], sample[1::2]
    if odd.count(0) >= 0.4 * len(odd) and even.count(0) <= 0.05 * len(even):
        return "utf-16-le"
    if even.count(0) >= 0.4 * len(even) and odd.count(0) <= 0.05 * len(odd):
        return "utf-16-be"
    return None


def decode_text(data: bytes, *, truncated: bool = False) -> str:
    """Decode text bytes: UTF-32/UTF-16 by BOM (Notepad 'Unicode', PowerShell 5.1 ``Out-File``),
    BOM-less UTF-16, UTF-8, Turkish cp1254, Latin-1. A decode that contains NUL characters is
    rejected (it means the encoding was wrong); returns '' when nothing fits (binary data).
    ``truncated`` allows a cut multi-byte character at the end.
    """
    candidates: list[tuple[str, bytes]] = []
    for bom, encoding in _UTF16_BOMS:
        if data.startswith(bom):
            unit = 4 if encoding == "utf-32" else 2
            candidates.append((encoding, data[: len(data) - (len(data) % unit)]))
            break
    else:
        bomless = _bomless_utf16(data)
        if bomless:
            candidates.append((bomless, data[: len(data) - (len(data) % 2)]))
        candidates.append(("utf-8-sig", data))
        if truncated:
            candidates.extend(("utf-8-sig", data[:-cut]) for cut in (1, 2, 3) if len(data) > cut)
        candidates += [("cp1254", data), ("latin-1", data)]
    for encoding, chunk in candidates:
        try:
            text = chunk.decode(encoding)
        except UnicodeDecodeError:
            continue
        if "\x00" in text:
            continue
        return unicodedata.normalize("NFC", text)
    return ""


def read_text_file(path: Path) -> str:
    """Text file contents (see :func:`decode_text`), NFC-normalised; '' for binary content."""
    with Path(path).open("rb") as fh:
        data = fh.read(MAX_TEXT_FILE_BYTES + 1)
    truncated = len(data) > MAX_TEXT_FILE_BYTES
    return decode_text(data[:MAX_TEXT_FILE_BYTES], truncated=truncated)


def read_shortcut(path: Path) -> list[str]:
    """URL of a Windows ``.url`` internet shortcut or a macOS ``.webloc`` file."""
    text = read_text_file(path)
    found = re.findall(r"(?im)^\s*URL\s*=\s*(\S+)", text) or re.findall(r"<string>\s*(https?://[^<\s]+)\s*</string>",
                                                                        text)
    return [u.strip() for u in found if u.strip()]


def read_email_file(path: Path) -> tuple[str, str]:
    """(subject, visible body text) of an ``.eml`` file."""
    with Path(path).open("rb") as fh:
        msg = BytesParser(policy=policy.default).parse(fh)
    subject = str(msg.get("subject", "") or "")
    body = msg.get_body(preferencelist=("plain", "html"))
    text = ""
    if body is not None:
        try:
            content = body.get_content()
        except (LookupError, ValueError):
            content = ""
        text = html_to_text(content) if body.get_content_subtype() == "html" else str(content)
    return subject, text


def _safe_name(path: Path, index: int) -> str:
    stem = slugify(path.stem, max_len=40) or "dosya"
    return f"{index:02d}_{stem}"


def raw_copy_dir(workdir: Path, raw_dir: Path | None = None) -> Path:
    """Folder for the raw copies of one input (KVKK: the raw folder has the 14-day retention).

    ``raw_dir`` given: used as is. Otherwise a work folder inside ``data/analiz`` maps to
    ``data/raw/girdi/<same relative path>`` ('_gelen_<stamp>' session or '<listing>/<stamp>_ek').
    Outside that layout (ad-hoc use) the copies stay in ``<workdir>/kaynak``.
    """
    if raw_dir is not None:
        return Path(raw_dir)
    workdir = Path(workdir)
    for parent in workdir.parents:
        if parent.name == "analiz":
            return parent.parent / "raw" / RAW_INTAKE_SUBDIR / workdir.relative_to(parent)
    return workdir / SOURCE_SUBDIR


def _copy_source(src: Path, raw_root: Path, base: str) -> Path:
    """Raw copy of an input file. ``shutil.copy`` (not copy2): the 14-day retention counts from
    intake, not from the original file's (possibly old) modification time."""
    raw_root.mkdir(parents=True, exist_ok=True)
    target = unique_path(raw_root / f"{base}{src.suffix.lower()}")
    shutil.copy(src, target)
    return target


@dataclass
class _Collected:
    raw_root: Path
    texts: list[str] = field(default_factory=list)
    images: list[Path] = field(default_factory=list)
    photos: list[Path] = field(default_factory=list)
    pdfs: list[PdfText] = field(default_factory=list)
    other_files: list[Path] = field(default_factory=list)
    links: list[str] = field(default_factory=list)
    structured: dict[str, Any] | None = None
    notes: list[str] = field(default_factory=list)
    counts: Counter[str] = field(default_factory=Counter)
    tiled: int = 0


def _analysis_copy(copy: Path, workdir: Path, base: str, suffix: str) -> Path:
    """Copy of an image in the analysis folder in a format Claude reads (BMP/TIFF/AVIF -> PNG)."""
    if suffix in _CLAUDE_IMAGE_SUFFIXES:
        target = unique_path(workdir / f"{base}{suffix}")
        shutil.copy2(copy, target)
        return target
    target = unique_path(workdir / f"{base}.png")
    with Image.open(copy) as image:
        image.convert("RGBA" if "A" in image.getbands() else "RGB").save(target, format="PNG")
    return target


def _take_image(src: Path, workdir: Path, base: str, col: _Collected) -> None:
    try:
        width, height = image_size(src)
    except (UnidentifiedImageError, OSError, ValueError):
        col.notes.append(f"{src.name}: görsel açılamadı, atlandı.")
        return
    copy = _copy_source(src, col.raw_root, base)
    col.counts["görsel"] += 1
    if height > MAX_TILE_HEIGHT and height / max(width, 1) >= TILE_MIN_ASPECT:
        tiles = tile_image(copy, workdir)
        col.images.extend(tiles)
        col.tiled += 1
        return
    col.images.append(_analysis_copy(copy, workdir, base, src.suffix.lower()))


def _take_photo(src: Path, workdir: Path, base: str, col: _Collected) -> None:
    """The car's own photo (extension ``foto-NN.*``): its own group, never tiled; pictures smaller
    than a listing photo (avatars, logos) are dropped (KVKK: photos only of cars)."""
    try:
        width, height = image_size(src)
    except (UnidentifiedImageError, OSError, ValueError):
        col.notes.append(f"{src.name}: fotoğraf açılamadı, atlandı.")
        return
    long_side, short_side = max(width, height), min(width, height)
    if long_side < PHOTO_MIN_SIDE[0] or short_side < PHOTO_MIN_SIDE[1]:
        col.notes.append(f"{src.name}: araç fotoğrafı için çok küçük ({width}×{height}), atlandı.")
        return
    copy = _copy_source(src, col.raw_root, base)
    col.counts["fotoğraf"] += 1
    col.photos.append(_analysis_copy(copy, workdir, base, src.suffix.lower()))


def _take_pdf(src: Path, workdir: Path, base: str, col: _Collected) -> None:
    copy = _copy_source(src, col.raw_root, base)
    pdf = read_pdf_text(copy)
    col.counts["PDF"] += 1
    if pdf.error and not pdf.page_count:
        col.notes.append(f"{src.name}: {pdf.error}")
        col.pdfs.append(pdf)
        return
    if pdf.error:
        col.notes.append(f"{src.name}: {pdf.error}")
    report = pdf.role == "ekspertiz" and pdf.has_text_layer
    # A text report sends its layout text plus only the pages whose damage data is a picture;
    # other PDFs render their text-less pages (scans entirely).
    pages = pdf.visual_pages if report else pdf.image_pages
    rendered = render_pages(copy, workdir, pages=pages) if pages and not pdf.encrypted else []
    col.pdfs.append(pdf.model_copy(update={"page_images": rendered}))
    col.images.extend(rendered)
    if report:
        extra = f" + {len(rendered)} şema/görsel sayfa" if rendered else ""
        col.notes.append(f"{src.name}: ekspertiz raporu ilk aşamada okunacak (rapor metni{extra}).")
    elif pdf.has_text_layer and rendered:
        col.notes.append(f"{src.name}: {len(rendered)} sayfa metinsiz, görüntü olarak okunacak.")


def _take_file(src: Path, index: int, workdir: Path, col: _Collected, seen: set[str]) -> None:
    if not src.is_file():
        col.notes.append(f"{src.name}: dosya bulunamadı.")
        return
    kind = classify_file(src)
    if kind is FileKind.IGNORED:
        return
    if src.stat().st_size == 0:
        col.notes.append(f"{src.name}: boş dosya, atlandı.")
        return
    digest = sha256_file(src)
    if digest in seen:
        col.notes.append(f"{src.name}: aynı dosya ikinci kez geldi, atlandı.")
        return
    seen.add(digest)
    base = _safe_name(src, index)
    if kind is FileKind.IMAGE and is_photo_name(src.name):
        _take_photo(src, workdir, base, col)
    elif kind is FileKind.IMAGE:
        _take_image(src, workdir, base, col)
    elif kind is FileKind.PDF:
        _take_pdf(src, workdir, base, col)
    elif kind is FileKind.TEXT:
        text = read_text_file(src).strip()
        if text:
            col.texts.append(text)
            col.counts["metin dosyası"] += 1
        else:
            col.notes.append(f"{src.name}: metin olarak okunamadı, atlandı.")
    elif kind is FileKind.HTML:
        copy = _copy_source(src, col.raw_root, base)
        text = html_to_text(read_text_file(copy)).strip()
        col.other_files.append(copy)
        if text:
            col.texts.append(text)
            col.counts["kayıtlı sayfa"] += 1
    elif kind is FileKind.JSON:
        copy = _copy_source(src, col.raw_root, base)
        col.other_files.append(copy)
        try:
            data = json.loads(read_text_file(copy))
        except ValueError:
            col.notes.append(f"{src.name}: JSON okunamadı.")
            return
        if isinstance(data, dict) and col.structured is None:
            col.structured = data
            col.counts["JSON verisi"] += 1
    elif kind is FileKind.EMAIL:
        subject, body = read_email_file(src)
        if body.strip():
            col.texts.append((f"Konu: {subject}\n" if subject else "") + body.strip())
            col.links.extend(extract_links(body)[:MAX_LINKS_FROM_EMAIL])
            col.counts["e-posta"] += 1
    elif kind is FileKind.SHORTCUT:
        col.links.extend(read_shortcut(src))
    elif kind is FileKind.SPREADSHEET:
        col.other_files.append(_copy_source(src, col.raw_root, base))
        col.notes.append(f"{src.name}: tablo dosyası ilan olarak okunmaz (TSB listesiyse 'tsb-import' kullan).")
    else:
        col.notes.append(f"{src.name}: desteklenmeyen dosya türü (iPhone HEIC ise JPG/PNG olarak gönder).")


# --------------------------------------------------------------------------- listing from text


def _raw_listing_from_texts(texts: Sequence[str], raw: RawInput, links: Sequence[LinkInfo]) -> RawListing | None:
    """Pasted / text-layer listing text -> RawListing via the normaliser's text parser."""
    text = "\n\n".join(t for t in texts if t.strip())
    if not text:
        return None
    link = next((ln for ln in links if ln.listing_id and ln.kind in ("marketplace", "corporate")), None)
    source = link.source if link else (raw.source or ListingSource.USER)
    try:
        listing = raw_from_text(text, channel=raw.channel, source=source, url=link.url if link else None,
                                observed_at=raw.received_at)
    except NotImplementedError:
        log.debug("normalize.listing.raw_from_text is not implemented yet")
        return None
    except Exception:  # noqa: BLE001 - a parser bug must not lose the user's input
        log.exception("raw_from_text failed")
        return None
    if link and not listing.source_listing_id:
        listing = listing.model_copy(update={"source_listing_id": link.listing_id})
    return listing


def _raw_listing_from_capture(pages: Sequence[CapturePage], raw: RawInput, links: Sequence[LinkInfo],
                              page_damage: Sequence[DamagePart]) -> RawListing | None:
    """Extension page text -> RawListing: title + 'Label: Value' fields + page text through the
    text parser; the page's paint diagram as listing-sourced part statuses."""
    page = pages[0]
    text = "\n\n".join(p.parser_text() for p in pages if p.parser_text())
    if not text and not page_damage:
        return None
    link = next((ln for ln in links if ln.listing_id and ln.kind in ("marketplace", "corporate")), None)
    page_source = site_source(page.site) if page.site else None
    source = link.source if link else (raw.source or page_source or ListingSource.USER)
    try:
        listing = raw_from_text(text, channel=raw.channel, source=source, url=link.url if link else page.url,
                                observed_at=raw.received_at, page_capture=not page.is_list)
    except NotImplementedError:
        log.debug("normalize.listing.raw_from_text is not implemented yet")
        return None
    except Exception:  # noqa: BLE001 - a parser bug must not lose the user's input
        log.exception("raw_from_text failed for an extension page")
        return None
    update: dict[str, Any] = {"damage": merge_page_damage(listing.damage, page_damage)}
    if not listing.source_listing_id:
        if link is not None:
            update["source_listing_id"] = link.listing_id
        elif page.listing_no and page.listing_no.isdigit() and listing.source.is_marketplace:
            update["source_listing_id"] = page.listing_no
    return listing.model_copy(update=update)


def apply_page_damage(listing: RawListing, prepared: PreparedInput) -> RawListing:
    """Merge the extension page's paint-diagram statuses into a listing built from EXTRACT.

    The diagram classes are read from the page itself, so they replace EXTRACT's listing-sourced
    readings of the same parts (report and photo findings stay; the facts merge still lets the
    most severe one win). No-op when the input had no extension page.
    """
    if not prepared.page_damage:
        return listing
    return listing.model_copy(update={"damage": merge_page_damage(listing.damage, prepared.page_damage)})


def _text_key(text: str) -> str:
    return " ".join(text.split())


def _dedupe_texts(texts: Sequence[str]) -> list[str]:
    """Drop repeated texts (an extension capture hands sayfa.txt over as file and as text)."""
    seen: set[str] = set()
    out: list[str] = []
    for text in texts:
        key = _text_key(text)
        if key and key not in seen:
            seen.add(key)
            out.append(text)
    return out


def _summary(col: _Collected, links: Sequence[LinkInfo]) -> str | None:
    parts: list[str] = []
    for label in ("görsel", "fotoğraf", "PDF", "metin dosyası", "kayıtlı sayfa", "e-posta", "JSON verisi"):
        if col.counts[label]:
            parts.append(f"{col.counts[label]} {label}")
    if col.tiled:
        parts.append(f"{col.tiled} uzun ekran görüntüsü parçalara bölündü")
    if links:
        parts.append(f"{len(links)} bağlantı")
    return ("Alındı: " + ", ".join(parts) + ".") if parts else None


def _link_notes(links: Sequence[LinkInfo]) -> list[str]:
    notes = []
    for link in links:
        if link.kind == "marketplace":
            notes.append(
                f"{link.source.value} bağlantısı açılmaz; ilan no {link.listing_id}." if link.listing_id
                else f"{link.source.value} bağlantısında ilan numarası yok."
            )
        elif link.kind == "corporate" and not link.fetchable:
            notes.append(f"{link.url}: kurumsal sitede ilan sayfası değil, çekilmeyecek.")
        elif link.kind == "other":
            notes.append(f"{link.url}: desteklenmeyen site, açılmayacak.")
    return notes


def _capture_pages(texts: Sequence[str]) -> tuple[list[str], list[CapturePage]]:
    """Replace extension page texts by their analysis form (structured sections first)."""
    out: list[str] = []
    pages: list[CapturePage] = []
    for text in texts:
        page = parse_page_text(text)
        if page is None:
            out.append(text)
            continue
        pages.append(page)
        analysis = page.analysis_text()
        if analysis:
            out.append(analysis)
    return _dedupe_texts(out), pages


def prepare_sync(raw: RawInput, *, workdir: Path, settings: Settings, raw_dir: Path | None = None
                 ) -> PreparedInput:
    """Blocking implementation of :func:`prepare_input` (file copies, tiling, PDF parsing)."""
    workdir = Path(workdir)
    workdir.mkdir(parents=True, exist_ok=True)
    col = _Collected(raw_root=raw_copy_dir(workdir, raw_dir))
    seen: set[str] = set()
    for index, src in enumerate(raw.files, start=1):
        try:
            _take_file(Path(src), index, workdir, col, seen)
        except Exception:  # noqa: BLE001 - one broken file must not drop the whole input
            log.exception("intake failed for %s", Path(src).name)
            col.notes.append(f"{Path(src).name}: işlenemedi.")
    raw_text = unicodedata.normalize("NFC", raw.text.strip()) if raw.text and raw.text.strip() else None
    if raw_text:
        col.texts.insert(0, raw_text)
    col.texts, pages = _capture_pages(_dedupe_texts(col.texts))
    list_pages = [p for p in pages if p.is_list]
    pages = [p for p in pages if not p.is_list]
    list_only = bool(list_pages) and not pages
    # A result page's rows are alert-row-level listings keyed by their own URLs (FORMAT.md rule 5).
    rows = [row for page in list_pages for row in list_raw_listings(page, observed_at=raw.received_at)]
    # An extension page lists its own links (page URL, report links); links quoted inside the
    # page text are not inputs. Other pasted text keeps the usual link extraction. A result page's
    # URL is never a listing link (it carries the filters, not a listing).
    text_links = [] if parse_page_text(raw_text) is not None else extract_links(raw_text or "")
    page_links = [url for page in pages for url in page.links()]
    links = parse_links([*([] if list_only else raw.links), *text_links, *page_links, *col.links])
    page_damage = _merge_page_damage(pages)
    listing_texts = [*col.texts, *(p.text for p in col.pdfs if p.role == "ilan")]
    report_pages = {p for pdf in col.pdfs if pdf.role == "ekspertiz" for p in pdf.page_images}
    listing_images = [p for p in col.images if p not in report_pages]
    raw_listing = None
    if pages:  # built even with screenshots: the EXTRACT fallback then keeps the page diagram
        raw_listing = _raw_listing_from_capture(pages, raw, links, page_damage)
    elif not list_only and not listing_images and listing_texts:
        raw_listing = _raw_listing_from_texts(listing_texts, raw, links)
    reports = [pdf for pdf in col.pdfs if pdf.role == "ekspertiz"]
    listing_material = bool(listing_images or col.texts or col.photos or any(p.role == "ilan" for p in col.pdfs))
    if list_only:  # screenshots are evidence; EXTRACT only when no row could be read
        needs_extract = not rows and bool(listing_images)
    else:
        needs_extract = bool(listing_images) or bool(reports and listing_material)
    messages = [m for m in (_summary(col, links),) if m]
    if list_pages:
        if rows:
            messages.append(f"Arama sonucu sayfası: {len(rows)} ilan satırı okundu; satır düzeyinde "
                            "değerlendirilecek (ilan bağlantıları açılmaz).")
        else:
            messages.append("Arama sonucu sayfasında ilan satırı okunamadı"
                            + ("; ekran görüntüleri okunacak." if listing_images else "."))
    if page_damage:
        messages.append(f"Eklenti sayfasından boya/değişen şeması okundu ({len(page_damage)} parça).")
    messages.extend(col.notes)
    messages.extend(_link_notes(links))
    max_images = settings.claude.max_images_per_call
    if len(listing_images) > max_images:
        messages.append(f"{len(listing_images)} görsel var; Claude her çağrıda en fazla {max_images} görsel okur, "
                        "gerekirse birkaç parti halinde işlenecek.")
    if not (col.images or col.photos or col.texts or col.pdfs or links or rows or col.structured or raw.structured
            or raw.note or raw.listing_id is not None):
        messages.append("Analiz edilecek bir şey bulunamadı.")
    return PreparedInput(
        raw=raw,
        workdir=workdir,
        texts=col.texts,
        images=col.images,
        pdfs=col.pdfs,
        links=links,
        needs_extract=needs_extract,
        raw_listing=raw_listing,
        messages=messages,
        other_files=col.other_files,
        structured=col.structured,
        page_damage=page_damage,
        raw_dir=col.raw_root if col.raw_root.exists() else None,
        photos=col.photos,
        list_rows=rows,
        page_kind=PAGE_KIND_LIST if list_only else (pages[0].kind if pages else None),
    )


def _merge_page_damage(pages: Sequence[CapturePage]) -> list[DamagePart]:
    found: dict[Part, DamagePart] = {}
    for page in pages:
        for dp in page.damage:
            current = found.get(dp.part)
            if current is None or (dp.status.rank or 0) > (current.status.rank or 0):
                found[dp.part] = dp
    return [found[p] for p in Part if p in found]


async def prepare_input(raw: RawInput, *, workdir: Path, settings: Settings, raw_dir: Path | None = None
                        ) -> PreparedInput:
    """Copy/tile images, read PDFs, parse links and pasted text into ``workdir``.

    Raw copies (originals, page PDFs, saved HTML, JSON) go to ``raw_dir`` (default: derived from
    ``workdir``, see :func:`raw_copy_dir`).
    """
    return await asyncio.to_thread(prepare_sync, raw, workdir=workdir, settings=settings, raw_dir=raw_dir)


# --------------------------------------------------------------------------- Telegram sessions

_TEXT_MIN_CHARS = 120  # shorter free text in a session is a user note, longer is listing text


@dataclass
class IntakeSession:
    """One open Telegram intake session (in memory)."""

    chat_id: str
    opened_at: datetime
    last_at: datetime
    files: list[Path] = field(default_factory=list)
    texts: list[str] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)
    links: list[str] = field(default_factory=list)
    media_groups: set[str] = field(default_factory=set)
    # A session opened by a file replying to a listing card: its material is added to that listing
    # (RawInput.listing_id -> the pipeline's follow-up path) instead of becoming a new listing.
    listing_id: int | None = None

    @property
    def has_content(self) -> bool:
        return bool(self.files or self.texts or self.notes or self.links)

    def item_count(self) -> int:
        return len(self.files) + len(self.texts) + len(self.notes) + len(self.links)


def _split_text_item(text: str) -> tuple[list[str], str]:
    """(links, remaining text) of a chat message; scheme-less links are removed as written."""
    links = extract_links(text)
    rest = text
    for url in links:
        rest = rest.replace(url, " ")
        rest = rest.replace(url.removeprefix("https://"), " ")
    return links, re.sub(r"[ \t]+", " ", rest).strip()


class IntakeSessionManager:
    """Telegram intake sessions: open on a link or first media item; collect by media_group_id,
    replies and files within 90 s; close on 90 s inactivity, /bitti or 'Analiz et'."""

    def __init__(self, *, window_s: int = GROUP_WINDOW_S, channel: Channel = Channel.TELEGRAM) -> None:
        self.window_s = window_s
        self.channel = channel
        self._open: dict[str, IntakeSession] = {}
        self._ready: list[RawInput] = []

    def add(self, chat_id: str, item: Path | str, *, at: datetime, media_group_id: str | None = None,
            listing_id: int | None = None) -> None:
        """Add a file path or text/link to the chat's open session (opening one if needed).

        ``listing_id``: the item replies to that listing's card; a session for another listing (or a
        session without one that already holds material) is closed first. Items without
        ``listing_id`` join the open session, whatever it is for."""
        session = self._open.get(chat_id)
        same_album = media_group_id is not None and session is not None and media_group_id in session.media_groups
        expired = session is not None and not same_album and (at - session.last_at).total_seconds() >= self.window_s
        other_target = (session is not None and listing_id is not None and session.listing_id != listing_id
                        and (session.listing_id is not None or session.has_content))
        if session is not None and (expired or other_target):
            raw = self._to_raw(session)
            if raw is not None:
                self._ready.append(raw)
            del self._open[chat_id]
            session = None
        if session is None:
            session = IntakeSession(chat_id=chat_id, opened_at=at, last_at=at, listing_id=listing_id)
            self._open[chat_id] = session
        elif listing_id is not None and session.listing_id is None:
            session.listing_id = listing_id
        if isinstance(item, Path):
            if item not in session.files:
                session.files.append(item)
        else:
            links, rest = _split_text_item(item)
            for url in links:
                if url not in session.links:
                    session.links.append(url)
            if rest:
                is_listing_text = len(rest) >= _TEXT_MIN_CHARS or rest.count("\n") >= 3
                (session.texts if is_listing_text else session.notes).append(rest)
        if media_group_id is not None:
            session.media_groups.add(media_group_id)
        session.last_at = max(session.last_at, at)

    def close_due(self, *, at: datetime) -> list[RawInput]:
        """Close sessions idle for >= window_s and return their RawInputs."""
        out, self._ready = self._ready, []
        for chat_id, session in list(self._open.items()):
            if (at - session.last_at).total_seconds() >= self.window_s:
                del self._open[chat_id]
                raw = self._to_raw(session)
                if raw is not None:
                    out.append(raw)
        return out

    def close(self, chat_id: str) -> RawInput | None:
        """Close a chat's session now (/bitti or 'Analiz et')."""
        session = self._open.pop(chat_id, None)
        return self._to_raw(session) if session is not None else None

    def session(self, chat_id: str) -> IntakeSession | None:
        return self._open.get(chat_id)

    def is_open(self, chat_id: str) -> bool:
        return chat_id in self._open

    @property
    def open_count(self) -> int:
        return len(self._open)

    def _to_raw(self, session: IntakeSession) -> RawInput | None:
        if not session.has_content:
            return None
        return RawInput(
            files=list(session.files),
            text="\n\n".join(session.texts) or None,
            links=list(session.links),
            channel=self.channel,
            received_at=session.opened_at,
            chat_id=session.chat_id,
            note="\n".join(session.notes) or None,
            listing_id=session.listing_id,
        )


def session_items(raw: RawInput) -> list[dict[str, Any]]:
    """Compact, PII-free description of a session's items for ``intake_session.items_json``."""
    items: list[dict[str, Any]] = [{"type": "file", "name": Path(p).name} for p in raw.files]
    items.extend({"type": "link", "url": url} for url in raw.links)
    if raw.text:
        items.append({"type": "text", "chars": len(raw.text)})
    if raw.note:
        items.append({"type": "note", "chars": len(raw.note)})
    return items


async def record_session(
    db: Database,
    raw: RawInput,
    *,
    closed_at: datetime | None = None,
    listing_id: int | None = None,
) -> int:
    """Store a closed intake session (table ``intake_session``, owner F); returns its id."""
    res = await db.execute(
        "INSERT INTO intake_session (chat_id, channel, opened_at, closed_at, listing_id, items_json) "
        "VALUES (?, ?, ?, ?, ?, ?)",
        (raw.chat_id, raw.channel.value, to_db(raw.received_at), to_db(closed_at or now()), listing_id,
         dumps(session_items(raw))),
    )
    return int(res.lastrowid or 0)


async def set_session_listing(db: Database, session_id: int, listing_id: int) -> None:
    """Link a recorded intake session to the listing it produced."""
    await db.execute("UPDATE intake_session SET listing_id = ? WHERE id = ?", (listing_id, session_id))


async def recent_sessions(db: Database, *, limit: int = 20) -> list[dict[str, Any]]:
    """Latest intake sessions, newest first (Durum page)."""
    return await db.fetchall("SELECT * FROM intake_session ORDER BY opened_at DESC, id DESC LIMIT ?", (limit,))
