"""Chrome extension captures (``kelepir-capture/1``, extension/FORMAT.md). Owner: F (inputs).

One click of "Kelepir'e gönder" writes ``<watch dir>/<capture-id>/`` with ``sayfa.txt``,
``ekran-NN.jpg``, ``foto-NN.<ext>``, ``ekspertiz-N.pdf`` and, last, ``meta.json`` (the
completion marker). This module reads that format; it is pure apart from reading files and never
requests anything (the captured URL is a marketplace page more often than not, spec 1.1):

- :func:`load_meta` / :func:`capture_raw_input`: folder -> one ``RawInput`` (folder watcher);
- :func:`parse_page_text`: the ``sayfa.txt`` layout (header lines, page text, marked sections)
  for intake. ``HASAR ŞEMASI`` lines are read from the page's paint-diagram classes, so they are
  trusted more than a photo reading and become listing-sourced part statuses
  (:attr:`CapturePage.damage`); the structured sections go first in the text handed to EXTRACT
  (whose text limit would otherwise cut them off after a long page text).

Format 1.1 (extension 1.1.0): the ``Sayfa türü`` header (``ilan`` | ``liste``; missing = a 1.0
capture = ``ilan``); ``foto-NN.*`` files are the car's own photos (their own group, fact source
``photo``; ``files[].url`` is provenance only and never fetched); a search-result page
(``liste``, folder ``<stamp>_<site>`` without a listing id) carries ``--- LİSTE SATIRLARI ---``
with one ``url | başlık | fiyat | yıl | km | renk | il / ilçe | ilan tarihi | kimden`` line per
result row. :func:`list_raw_listings` turns those rows into alert-row-level listings keyed by
the row URL (source and listing id parsed from the URL string); the page URL of a result page is
never a listing link.

Gözcü (extension 1.2, decisions.md U12): the watcher browser writes result-page captures whose
``sayfa.txt`` header says ``Gözcü: evet`` (``Gözcü ilk tarama: evet`` on a tab's first scan), an
optional ``rows.json`` that names each row's photo file (``foto-<listing id>.<ext>``), and status
files ``gozcu-durum.json``. This module only recognises those names and headers
(:attr:`CapturePage.is_gozcu`, :func:`is_gozcu_status_name` ...); :mod:`kelepir.ingest.gozcu` reads
the status and row files.
"""

from __future__ import annotations

import json
import re
import unicodedata
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any, Literal
from urllib.parse import unquote, urlsplit

from kelepir.core.enums import (
    Channel,
    FactField,
    FactSource,
    ListingSource,
    Part,
    PartStatus,
    RawField,
    SellerType,
    Visibility,
)
from kelepir.core.models import DamagePart, Fact, RawInput, RawListing
from kelepir.core.timeutil import to_tr, tr_tz
from kelepir.ingest.links import parse_link
from kelepir.ingest.textutil import fold

CAPTURE_SCHEMA = "kelepir-capture/1"
META_NAME = "meta.json"
PAGE_TEXT_NAME = "sayfa.txt"
MAX_META_BYTES = 2_000_000
MAX_PAGE_TEXT_BYTES = 2_000_000
MAX_REPORT_LINKS = 10

# '<yyyyMMdd-HHmmss>_<site>[_<listing id>]' (extension/lib/naming.js makeCaptureId); a result
# page ('liste') has no listing id: '<stamp>_<site>'.
_CAPTURE_ID_RE = re.compile(r"^\d{8}-\d{6}_[A-Za-z0-9-]+(?:_.+)?$")
_CAPTURE_STAMP_RE = re.compile(r"^(\d{8}-\d{6})_([A-Za-z0-9-]+)")
_SCREENSHOT_RE = re.compile(r"^ekran-(\d{1,3})(?: \(\d+\))?\.jpe?g$", re.IGNORECASE)
_REPORT_PDF_RE = re.compile(r"^ekspertiz-(\d{1,2})(?: \(\d+\))?\.pdf$", re.IGNORECASE)
_PAGE_TEXT_RE = re.compile(r"^sayfa(?: \(\d+\))?\.txt$", re.IGNORECASE)
# The car's own photos (format 1.1): foto-01.<ext> ... foto-15.<ext>, extension from the MIME type.
_PHOTO_RE = re.compile(r"^foto-(\d{1,3})(?: \(\d+\))?\.(?:jpe?g|png|webp|gif|avif|bmp|heic|heif)$", re.IGNORECASE)
# Gözcü (extension 1.2): status files, the optional row file and one photo per result row named
# after the row's listing id (foto-<id>.<ext>; Chrome may add ' (1)' on a name clash).
GOZCU_STATUS_NAME = "gozcu-durum.json"
GOZCU_ROWS_NAME = "rows.json"
_GOZCU_STATUS_RE = re.compile(r"^g[oö]zc[uü][-_]durum(?:[-_. ][^\\/]*?)?(?: \(\d+\))?\.json$", re.IGNORECASE)
_GOZCU_ROWS_RE = re.compile(r"^(?:rows|satirlar)(?: \(\d+\))?\.json$", re.IGNORECASE)
_GOZCU_PHOTO_RE = re.compile(
    r"^foto-(?P<id>[0-9A-Za-z][0-9A-Za-z_-]{0,63}?)(?: \(\d+\))?\.(?:jpe?g|png|webp|gif|avif|bmp)$", re.IGNORECASE)
_YES = frozenset({"evet", "e", "true", "1", "yes", "var", "acik"})

PAGE_KIND_LISTING = "ilan"
PAGE_KIND_LIST = "liste"
LIST_COLUMNS = 9  # url | başlık | fiyat | yıl | km | renk | il / ilçe | ilan tarihi | kimden
MAX_LIST_ROWS = 100  # extension LIMITS.maxListRows

# Extension site tags (naming.js KNOWN_SITES) -> ListingSource; other tags are domain labels.
_SITE_SOURCES: dict[str, ListingSource] = {
    "sahibinden": ListingSource.SAHIBINDEN,
    "arabam": ListingSource.ARABAM,
    "renew": ListingSource.RENEW,
    "toyota": ListingSource.TOYOTA,
    "otokoc": ListingSource.OTOKOC,
}
# Site tags and domains of the Gözcü sites the user removed (decisions.md U20; U22: the Gözcü keeps
# only sahibinden and arabam): never a source again (a row of theirs is skipped).
REMOVED_SITE_TAGS = frozenset({"dod", "carvak", "kavak", "borusannext", "borusan", "borusan-next", "spoticar"})
REMOVED_SITE_DOMAINS: tuple[str, ...] = ("dod.com.tr", "carvak.com", "borusannext.com", "spoticar.com.tr")
_MARKETPLACE_URLS = {
    ListingSource.SAHIBINDEN: "https://www.sahibinden.com/ilan/{id}",
    ListingSource.ARABAM: "https://www.arabam.com/ilan/{id}",
}

MetaState = Literal["ok", "missing", "invalid"]


# --------------------------------------------------------------------------- meta.json


def is_capture_name(name: str) -> bool:
    """True for a folder name in the extension's capture-id format."""
    return bool(_CAPTURE_ID_RE.match(name))


def capture_stamp_site(name: str) -> tuple[str, str] | None:
    """('20261129-213005', 'sahibinden') of a capture-id folder name, None for other names."""
    match = _CAPTURE_STAMP_RE.match(name)
    return (match.group(1), match.group(2)) if match else None


def is_photo_name(name: str) -> bool:
    """True for the extension's listing-photo files (``foto-NN.<ext>``, format 1.1)."""
    return bool(_PHOTO_RE.match(Path(name).name))


def is_page_text_name(name: str) -> bool:
    """True for the extension's ``sayfa.txt`` (also Chrome's ``sayfa (1).txt``)."""
    return bool(_PAGE_TEXT_RE.match(Path(name).name))


def is_gozcu_status_name(name: str) -> bool:
    """True for a Gözcü status file (``gozcu-durum.json``, also ``gozcu-durum-<stamp>.json``)."""
    return bool(_GOZCU_STATUS_RE.match(Path(name).name))


def is_gozcu_rows_name(name: str) -> bool:
    """True for the optional row file of a Gözcü result-page capture (``rows.json``)."""
    return bool(_GOZCU_ROWS_RE.match(Path(name).name))


def gozcu_photo_id(name: str) -> str | None:
    """The listing id of a Gözcü row photo (``foto-1310352801.jpg`` -> '1310352801'), else None.

    Format-1.1 gallery photos (``foto-01`` ... ``foto-15``) are not row photos."""
    match = _GOZCU_PHOTO_RE.match(Path(name).name)
    if match is None or _PHOTO_RE.match(Path(name).name):
        return None
    return match.group("id")


def is_yes(value: object) -> bool:
    """'evet' / 'Evet' / 'true' / '1' (a header flag of the extension)."""
    return isinstance(value, str) and fold(value).strip() in _YES


def looks_like_capture(folder: Path, files: Iterable[Path]) -> bool:
    """A folder written by the extension: capture-id name, a meta.json, sayfa.txt, ekran-NN.jpg,
    foto-NN.* or a Gözcü status file.

    Such a folder is never handed out on the plain quiet-period rule (FORMAT.md watcher rule 1).
    """
    if is_capture_name(folder.name):
        return True
    for path in files:
        name = path.name
        if path.parent == folder and (name.lower() == META_NAME or _PAGE_TEXT_RE.match(name)
                                      or _SCREENSHOT_RE.match(name) or _PHOTO_RE.match(name)
                                      or _GOZCU_STATUS_RE.match(name)):
            return True
    return False


def load_meta(path: Path) -> tuple[MetaState, dict[str, Any] | None]:
    """('ok', meta) when ``meta.json`` exists, parses and has ``schema == 'kelepir-capture/1'``."""
    path = Path(path)
    try:
        if not path.is_file():
            return "missing", None
        data = path.read_bytes()[:MAX_META_BYTES]
    except OSError:
        return "missing", None
    try:
        meta = json.loads(data.decode("utf-8-sig"))
    except (UnicodeDecodeError, ValueError):
        return "invalid", None
    if not isinstance(meta, dict) or meta.get("schema") != CAPTURE_SCHEMA:
        return "invalid", None
    return "ok", meta


def site_source(site: object) -> ListingSource:
    """Extension ``site`` tag -> ListingSource (unknown tags, 'yerel', 'site' and the removed Gözcü
    sites (U20, U22) -> other)."""
    tag = str(site or "").strip().lower()
    if tag in _SITE_SOURCES:
        return _SITE_SOURCES[tag]
    if tag in REMOVED_SITE_TAGS:
        return ListingSource.OTHER
    try:
        source = ListingSource(tag)
    except ValueError:
        return ListingSource.OTHER
    return ListingSource.OTHER if source in (ListingSource.USER,) else source


def _text(value: object, *, limit: int = 4000) -> str | None:
    if not isinstance(value, str):
        return None
    text = unicodedata.normalize("NFC", value).strip()
    return text[:limit] if text else None


def _http_url(value: object) -> str | None:
    text = _text(value, limit=2000)
    if text and re.match(r"^https?://\S+$", text, re.IGNORECASE):
        return text
    return None


def _clean_listing_id(value: object) -> str | None:
    text = _text(value, limit=64)
    if not text:
        return None
    return text if re.fullmatch(r"[0-9A-Za-z-]{5,40}", text) else None


def capture_links(meta: dict[str, Any]) -> list[str]:
    """[meta.url] + meta.report_links (+ the canonical marketplace URL of meta.listing_id).

    The links are only parsed by intake (marketplace links are never fetched); the canonical
    ``/ilan/<id>`` form carries ``meta.listing_id`` when the page URL itself has no parsable ID.
    """
    links: list[str] = []
    url = _http_url(meta.get("url"))
    if url:
        links.append(url)
    source = site_source(meta.get("site"))
    listing_id = _clean_listing_id(meta.get("listing_id"))
    if listing_id and source in _MARKETPLACE_URLS and listing_id.isdigit():
        links.append(_MARKETPLACE_URLS[source].format(id=listing_id))
    report_links = meta.get("report_links") if isinstance(meta.get("report_links"), list) else []
    for value in report_links[:MAX_REPORT_LINKS]:
        link = _http_url(value)
        if link and link not in links:
            links.append(link)
    return links


def capture_warnings(meta: dict[str, Any] | None, state: MetaState) -> list[str]:
    """Turkish warnings for the result file: fallback without meta.json + the extension's errors."""
    out: list[str] = []
    if state == "missing":
        out.append("Eklenti yakalaması tamamlanmamış görünüyor (meta.json yok); klasördeki dosyalarla işlendi.")
    elif state == "invalid":
        out.append("Eklenti yakalamasının meta.json dosyası okunamadı; klasördeki dosyalarla işlendi.")
    errors = meta.get("errors") if meta and isinstance(meta.get("errors"), list) else []
    out.extend(f"Eklenti uyarısı: {text}" for text in (_text(e, limit=300) for e in errors[:10]) if text)
    return out


def _capture_order(path: Path) -> tuple[int, int, str]:
    name = path.name
    if _PAGE_TEXT_RE.match(name):
        return (0, 0, name.lower())
    if match := _SCREENSHOT_RE.match(name):
        return (1, int(match.group(1)), name.lower())
    if match := _REPORT_PDF_RE.match(name):
        return (2, int(match.group(1)), name.lower())
    if match := _PHOTO_RE.match(name):
        return (3, int(match.group(1)), name.lower())
    return (4, 0, name.lower())


def analysis_files(files: Sequence[Path]) -> list[Path]:
    """The capture's input files in reading order (sayfa.txt, ekran-NN, ekspertiz-N, foto-NN,
    others).

    ``meta.json`` is the completion marker, not an input file.
    """
    keep = [Path(p) for p in files if Path(p).name.lower() != META_NAME]
    return sorted(keep, key=_capture_order)


def read_page_text(path: Path) -> str | None:
    """``sayfa.txt`` as written by the extension (UTF-8, read with utf-8-sig), NFC-normalised."""
    try:
        data = Path(path).read_bytes()[:MAX_PAGE_TEXT_BYTES]
    except OSError:
        return None
    text = unicodedata.normalize("NFC", data.decode("utf-8-sig", errors="replace")).replace("\x00", "")
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    return text if text.strip() else None


def capture_raw_input(
    folder: Path,
    files: Sequence[Path],
    *,
    meta: dict[str, Any] | None,
    received_at: datetime,
) -> RawInput:
    """One RawInput for a capture folder (FORMAT.md watcher rules 4 and 5).

    files = sayfa.txt, ekran-*.jpg, ekspertiz-*.pdf, foto-*.* (+ files the user added); text =
    sayfa.txt; links = [meta.url] + meta.report_links; note = meta.note; channel watch_folder;
    source from meta.site. Without a usable meta.json (fallback) the sayfa.txt header supplies
    URL, site and note. A search-result page (``Sayfa türü: liste``) gets no links: its URL is the
    results page, never a listing (its rows carry their own URLs). Never raises for a non-empty
    folder.
    """
    inputs = analysis_files(files)
    page_path = next((p for p in inputs if _PAGE_TEXT_RE.match(p.name) and p.parent == Path(folder)), None)
    text = read_page_text(page_path) if page_path is not None else None
    page = parse_page_text(text) if text else None
    links: list[str] = []
    note: str | None = None
    source: ListingSource | None = None
    if meta is not None:
        links = capture_links(meta)
        note = _text(meta.get("note"))
        source = site_source(meta.get("site"))
    elif page is not None:
        links = [u for u in (page.url,) if u] + page.report_links[:MAX_REPORT_LINKS]
        note = page.note
        source = site_source(page.site) if page.site else None
    if page is not None and page.is_list:
        links = []
    try:
        return RawInput(files=inputs, text=text, links=links, note=note, source=source,
                        channel=Channel.WATCH_FOLDER, received_at=received_at)
    except ValueError:  # nothing usable besides meta.json: hand the files over as they are
        return RawInput(files=[Path(p) for p in files] or inputs, channel=Channel.WATCH_FOLDER,
                        received_at=received_at)


# --------------------------------------------------------------------------- sayfa.txt

MARK_PAGE = "--- SAYFA METNİ ---"
MARK_LIST = "--- LİSTE SATIRLARI ---"
# extension 1.6: the text each section tab the Gözcü opened brought onto a listing page ("[Açıklama]",
# "[Boya, Değişen ve Tramer]" ... then that text); an older server reads it as page text.
MARK_TABS = "--- AÇILAN SEKMELER ---"
MARK_HIDDEN = "--- GİZLİ BÖLÜMLER ---"
MARK_DAMAGE = "--- HASAR ŞEMASI (sayfa kodundan) ---"
MARK_FIELDS = "--- ALANLAR ---"
MARK_LINKS = "--- RAPOR BAĞLANTILARI ---"
# Sections after the page text, in the order the extension writes them (compose.js buildPageText;
# a result page has only LİSTE SATIRLARI).
_SECTION_ORDER = (MARK_PAGE, MARK_LIST, MARK_TABS, MARK_HIDDEN, MARK_DAMAGE, MARK_FIELDS, MARK_LINKS)
# A tab's label line in AÇILAN SEKMELER; the extension's phone placeholder is never one.
_TAB_LABEL = re.compile(r"\[([^\[\]]{1,80})\]")
_PHONE_PLACEHOLDER = "[telefon silindi]"

# Diagram labels (extension/lib/constants.js DAMAGE_PARTS) -> Part, compared folded.
_DIAGRAM_PARTS: dict[str, Part] = {
    "on tampon": Part.FRONT_BUMPER,
    "motor kaputu": Part.HOOD,
    "kaput": Part.HOOD,
    "tavan": Part.ROOF,
    "sag on camurluk": Part.FRONT_RIGHT_FENDER,
    "sag on kapi": Part.FRONT_RIGHT_DOOR,
    "sag arka kapi": Part.REAR_RIGHT_DOOR,
    "sag arka camurluk": Part.REAR_RIGHT_FENDER,
    "sol on camurluk": Part.FRONT_LEFT_FENDER,
    "sol on kapi": Part.FRONT_LEFT_DOOR,
    "sol arka kapi": Part.REAR_LEFT_DOOR,
    "sol arka camurluk": Part.REAR_LEFT_FENDER,
    "bagaj kapagi": Part.TRUNK_LID,
    "arka kaput": Part.TRUNK_LID,
    "arka tampon": Part.REAR_BUMPER,
}
# Diagram status labels (constants.js DAMAGE_STATUSES) -> PartStatus.
_DIAGRAM_STATUSES: dict[str, PartStatus] = {
    "orijinal": PartStatus.ORIGINAL,
    "boyali": PartStatus.PAINTED,
    "boyanmis": PartStatus.PAINTED,
    "lokal boyali": PartStatus.LOCAL_PAINTED,
    "lokal boyanmis": PartStatus.LOCAL_PAINTED,
    "degismis": PartStatus.REPLACED,
    "degisen": PartStatus.REPLACED,
}
# ALANLAR pairs that carry people's data (KVKK, spec 1.6): never copied into analysis text.
_PERSONAL_LABELS = frozenset({
    "satici", "satici adi", "ilan sahibi", "ad soyad", "adi soyadi", "isim", "yetkili", "danisman",
    "satis danismani", "telefon", "cep", "cep telefonu", "gsm", "e-posta", "eposta", "e posta", "mail",
    "adres", "iletisim", "uye", "uyelik", "motor no", "motor numarasi", "sasi no", "sasi numarasi",
})
_TITLE_SUFFIX = re.compile(r"\s+[-|–]\s+(?:sahibinden\.com|arabam\.com)\b.*$", re.IGNORECASE)


@dataclass
class ListRow:
    """One ``LİSTE SATIRLARI`` line of a search-result page (values as shown; None = '-')."""

    url: str
    title: str | None = None
    price: str | None = None
    year: str | None = None
    km: str | None = None
    color: str | None = None
    location: str | None = None  # 'Konya / Selçuklu', 'İstanbul, Kadıköy'
    listing_date: str | None = None  # '29 Kasım 2026', 'Bugün', '3 gün önce' (relative to captured_at)
    seller: str | None = None  # 'Sahibinden' | 'Galeriden' | 'Yetkili Bayiden' | "Rent a Car'dan"

    @property
    def city(self) -> str | None:
        return split_location(self.location)[0]

    @property
    def district(self) -> str | None:
        return split_location(self.location)[1]


@dataclass
class CapturePage:
    """Parsed ``sayfa.txt``: header values, page text and the marked sections."""

    header: dict[str, str]
    body: str
    hidden: list[str] = field(default_factory=list)
    damage_lines: list[str] = field(default_factory=list)
    fields: list[tuple[str, str]] = field(default_factory=list)
    report_links: list[str] = field(default_factory=list)
    list_lines: list[str] = field(default_factory=list)  # raw LİSTE SATIRLARI lines (result pages)
    tabs: list[tuple[str, str]] = field(default_factory=list)  # AÇILAN SEKMELER: (tab label, its text)

    @property
    def kind(self) -> str:
        """'ilan' (one listing) or 'liste' (search results); no 'Sayfa türü' line = 1.0 = 'ilan'."""
        value = _header_value(self.header.get("sayfa turu"))
        return PAGE_KIND_LIST if value and fold(value).strip() == PAGE_KIND_LIST else PAGE_KIND_LISTING

    @property
    def is_list(self) -> bool:
        return self.kind == PAGE_KIND_LIST

    @property
    def is_gozcu(self) -> bool:
        """Written by the Gözcü (extension 1.2 watcher mode): header ``Gözcü: evet``."""
        return is_yes(self.header.get("gozcu"))

    @property
    def gozcu_initial(self) -> bool:
        """The first scan of a Gözcü tab (``Gözcü ilk tarama: evet``): its rows are the listings
        already online when watching started (evaluated quietly, never notified)."""
        return self.is_gozcu and is_yes(self.header.get("gozcu ilk tarama"))

    @property
    def is_gozcu_detail(self) -> bool:
        """A listing page the Gözcü opened and captured by itself (decisions.md U20, header
        ``Gözcü detay: evet``): not user material; it completes a row the Gözcü saw before."""
        return not self.is_list and is_yes(self.header.get("gozcu detay"))

    @property
    def row_url(self) -> str | None:
        """The result-row link a Gözcü detail capture was opened from (header ``Satır URL`` /
        ``Liste URL`` / ``Kaynak satır``, when the extension writes one)."""
        for key in ("satir url", "satir urlsi", "liste url", "kaynak satir", "satir"):
            url = _http_url(self.header.get(key))
            if url:
                return url
        return None

    @property
    def request_token(self) -> str | None:
        """The user request a Gözcü detail capture answers (header ``Kelepir isteği: r12-0``,
        decisions.md U29), None without one or for a malformed token."""
        value = _header_value(self.header.get("kelepir istegi"))
        if not value:
            return None
        token = value.strip()
        return token if re.fullmatch(r"r\d{1,9}-\d{1,6}", token) else None

    @property
    def captured_at(self) -> datetime | None:
        """'Yakalama zamanı' (ISO-8601, +03:00) as an Istanbul datetime."""
        value = _header_value(self.header.get("yakalama zamani"))
        if not value:
            return None
        try:
            return to_tr(datetime.fromisoformat(value.replace("Z", "+00:00")))
        except ValueError:
            return None

    @property
    def list_rows(self) -> list[ListRow]:
        """Valid result rows (at most :data:`MAX_LIST_ROWS`); malformed lines are skipped."""
        rows = [row for row in (parse_list_line(line) for line in self.list_lines) if row is not None]
        return rows[:MAX_LIST_ROWS]

    @property
    def url(self) -> str | None:
        return _http_url(self.header.get("url"))

    @property
    def title(self) -> str | None:
        title = _header_value(self.header.get("baslik"))
        return _TITLE_SUFFIX.sub("", title).strip() or None if title else None

    @property
    def note(self) -> str | None:
        return _header_value(self.header.get("kullanici notu"))

    @property
    def site(self) -> str | None:
        return _header_value(self.header.get("site"))

    @property
    def listing_no(self) -> str | None:
        return _clean_listing_id(_header_value(self.header.get("ilan no")))

    @property
    def damage(self) -> list[DamagePart]:
        """Listing-sourced part statuses from the page's paint diagram (most severe per part)."""
        return parse_damage_lines(self.damage_lines)

    @property
    def public_fields(self) -> list[tuple[str, str]]:
        """ALANLAR pairs without people's data (seller/advisor names, phones, addresses)."""
        return [(k, v) for k, v in self.fields if _label_key(k) not in _PERSONAL_LABELS]

    def links(self) -> list[str]:
        """The captured page URL and the report links the extension listed (never fetched here).

        A search-result page has none: its URL is the results page, not a listing.
        """
        if self.is_list:
            return []
        return [u for u in (self.url,) if u] + [u for u in self.report_links if u != self.url]

    def analysis_text(self) -> str:
        """Text for EXTRACT / ANALYZE: page facts and structured sections first, page text last.

        The user's note is not repeated here (it travels as the input's note); the capture time
        is dropped. A result page gives its rows first (the EXTRACT fallback when no row could be
        parsed reads the page text and the screenshots).
        """
        lines: list[str] = []
        if self.is_list:
            lines.append("Sayfa türü: arama sonuçları (liste)")
        for label, value in (("Sayfa", None if self.is_list else self.url), ("Başlık", self.title),
                             ("Site", self.site), ("İlan no", self.listing_no)):
            if value:
                lines.append(f"{label}: {value}")
        if self.list_lines:
            lines += ["", MARK_LIST, *self.list_lines]
        if self.damage_lines:
            lines += ["", MARK_DAMAGE, *self.damage_lines]
        fields = self.public_fields
        if fields:
            lines += ["", MARK_FIELDS, *(f"{k}: {v}" for k, v in fields)]
        if self.report_links:
            lines += ["", MARK_LINKS, *self.report_links]
        if self.hidden:
            lines += ["", MARK_HIDDEN]
            for index, block in enumerate(self.hidden, start=1):
                lines += [f"[{index}]", block]
        if self.tabs:  # the description and the damage tab as the page showed them after a click
            lines += ["", MARK_TABS]
            for label, block in self.tabs:
                lines += [f"[{label}]", block]
        if self.body.strip():
            lines += ["", MARK_PAGE, self.body.strip()]
        return "\n".join(lines).strip()

    def parser_text(self) -> str:
        """Text for the pasted-text parser: title first, then 'Label: Value' pairs, then the page."""
        lines = [t for t in (self.title,) if t]
        lines += [f"{k}: {v}" for k, v in self.public_fields]
        if self.body.strip():
            lines += ["", self.body.strip()]
        for _label, block in self.tabs:
            lines += ["", block]
        for block in self.hidden:
            lines += ["", block]
        return "\n".join(lines).strip()


def _label_key(text: str) -> str:
    return re.sub(r"\s+", " ", fold(text).strip().rstrip(":").strip())


def _header_value(value: str | None) -> str | None:
    if value is None:
        return None
    text = value.strip()
    return None if not text or text == "-" else text


def is_page_text(text: str | None) -> bool:
    """True for the extension's ``sayfa.txt`` layout ('URL: …' header + page-text marker)."""
    if not text:
        return False
    head = text.lstrip("﻿").lstrip()
    return head.startswith("URL:") and MARK_PAGE in text


def parse_page_text(text: str | None) -> CapturePage | None:
    """Split a ``sayfa.txt`` into header, page text and sections; None for other texts.

    Section markers are honoured only in the extension's order (a marker-like line inside a later
    section stays content), so the page's own text cannot reorder the file.
    """
    if not is_page_text(text):
        return None
    assert text is not None
    lines = text.replace("\r\n", "\n").replace("\r", "\n").lstrip("﻿").split("\n")
    header: dict[str, str] = {}
    index = 0
    while index < len(lines) and lines[index].strip() and lines[index].strip() != MARK_PAGE:
        label, sep, value = lines[index].partition(":")
        if sep:
            header[_label_key(label)] = value.strip()
        index += 1
    # LİSTE SATIRLARI is honoured only on a result page, so a listing's own text cannot open it.
    is_list = fold(header.get("sayfa turu", "")).strip() == PAGE_KIND_LIST
    order = _SECTION_ORDER if is_list else tuple(m for m in _SECTION_ORDER if m != MARK_LIST)
    sections: dict[str, list[str]] = {mark: [] for mark in _SECTION_ORDER}
    current: str | None = None
    rank = -1
    for line in lines[index:]:
        stripped = line.strip()
        if stripped in order and order.index(stripped) > rank:
            current, rank = stripped, order.index(stripped)
            continue
        if current is not None:
            sections[current].append(line.rstrip())
    hidden: list[str] = []
    block: list[str] = []
    for line in sections[MARK_HIDDEN]:
        if re.fullmatch(r"\[\d{1,3}\]", line.strip()):
            if block:
                hidden.append("\n".join(block).strip())
            block = []
        elif not line.startswith("[... "):
            block.append(line)
    if block and "\n".join(block).strip():
        hidden.append("\n".join(block).strip())
    tabs = _tab_blocks(sections[MARK_TABS])
    pairs: list[tuple[str, str]] = []
    for line in sections[MARK_FIELDS]:
        label, sep, value = line.partition(":")
        if sep and label.strip() and value.strip():
            pairs.append((label.strip(), value.strip()))
    links = [u.strip() for u in sections[MARK_LINKS] if _http_url(u.strip())]
    damage_lines = [ln.strip() for ln in sections[MARK_DAMAGE] if ln.strip()]
    list_lines = [ln.strip() for ln in sections[MARK_LIST] if ln.strip().lower().startswith("http")]
    body = "\n".join(ln for ln in sections[MARK_PAGE] if not ln.startswith("[... metin kısaltıldı]"))
    return CapturePage(header=header, body=body.strip(), hidden=[h for h in hidden if h],
                       damage_lines=damage_lines, fields=pairs, report_links=links, list_lines=list_lines, tabs=tabs)


def _tab_blocks(lines: Sequence[str]) -> list[tuple[str, str]]:
    """AÇILAN SEKMELER lines -> (tab label, text) pairs; text before the first label and empty tabs
    are dropped."""
    tabs: list[tuple[str, str]] = []
    label: str | None = None
    block: list[str] = []

    def flush() -> None:
        text = "\n".join(block).strip()
        if label and text:
            tabs.append((label, text))

    for line in lines:
        stripped = line.strip()
        match = _TAB_LABEL.fullmatch(stripped)
        if match and stripped.lower() != _PHONE_PLACEHOLDER:
            flush()
            label, block = match.group(1).strip(), []
        elif label is not None:
            block.append(line)
    flush()
    return tabs


def parse_damage_lines(lines: Iterable[str]) -> list[DamagePart]:
    """'Motor Kaputu: Boyalı' lines -> listing-sourced DamagePart values (most severe per part).

    Unknown parts or statuses are skipped (unknown stays unknown, never original).
    """
    found: dict[Part, DamagePart] = {}
    for line in lines:
        label, sep, status_text = line.partition(":")
        if not sep:
            continue
        part = _DIAGRAM_PARTS.get(_label_key(label))
        status = _DIAGRAM_STATUSES.get(_label_key(status_text))
        if part is None or status is None:
            continue
        candidate = DamagePart(part=part, status=status, source=FactSource.LISTING, confidence=1.0,
                               evidence=f"Sayfa boya şeması: {label.strip()}: {status_text.strip()}")
        current = found.get(part)
        if current is None or (status.rank or 0) > (current.status.rank or 0):
            found[part] = candidate
    return [found[p] for p in Part if p in found]


def merge_page_damage(damage: Sequence[DamagePart], page_damage: Sequence[DamagePart]) -> list[DamagePart]:
    """Put the page-diagram statuses in place of listing-sourced readings of the same parts.

    The page's diagram classes are what the screenshot of that diagram shows, read without
    guessing, so they replace EXTRACT's ``listing`` readings of those parts; report and photo
    findings are kept (the facts merge still lets the most severe one win).
    """
    covered = {dp.part for dp in page_damage}
    kept = [dp for dp in damage if not (dp.part in covered and dp.source in (None, FactSource.LISTING))]
    return [*kept, *page_damage]


# --------------------------------------------------------------------------- result pages (format 1.1)

_TR_MONTHS = {"ocak": 1, "subat": 2, "mart": 3, "nisan": 4, "mayis": 5, "haziran": 6, "temmuz": 7, "agustos": 8,
              "eylul": 9, "ekim": 10, "kasim": 11, "aralik": 12}
_DATE_ISO = re.compile(r"(\d{4})-(\d{1,2})-(\d{1,2})")
_DATE_DOTTED = re.compile(r"(?<!\d)(\d{1,2})[./](\d{1,2})[./](\d{4}|\d{2})(?!\d)")
_DATE_WORDS = re.compile(r"(?<!\d)(\d{1,2})\s+([a-z]+)(?:\s+(\d{4}))?")
_RELATIVE = re.compile(r"(\d{1,3})\s*(gun|hafta|ay)\s*(?:once|evvel)")
_SAME_DAY = re.compile(r"\d{1,3}\s*(?:saat|dakika|dk|saniye|sn)\s*(?:once|evvel)|^az once|^simdi")
_RELATIVE_UNIT_DAYS = {"gun": 1, "hafta": 7, "ay": 30}
_UUID = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}", re.IGNORECASE)
_DIGIT_RUN = re.compile(r"\d{5,}")


def parse_list_line(line: str) -> ListRow | None:
    """One ``LİSTE SATIRLARI`` line -> :class:`ListRow` (None for the '#' line or a malformed one).

    Row lines start with ``http``; the separator is ``' | '`` and there are always exactly
    :data:`LIST_COLUMNS` columns; ``-`` means 'not shown on the row'.
    """
    text = (line or "").strip()
    if not text.lower().startswith("http"):
        return None
    parts = [part.strip() for part in text.split(" | ")]
    if len(parts) != LIST_COLUMNS:
        return None
    url = _http_url(parts[0])
    if url is None:
        return None
    values = [None if not v or v == "-" else unicodedata.normalize("NFC", v) for v in parts[1:]]
    title, price, year, km, color, location, listing_date, seller = values
    return ListRow(url=url, title=title, price=price, year=year, km=km, color=color, location=location,
                   listing_date=listing_date, seller=seller)


def split_location(text: str | None) -> tuple[str | None, str | None]:
    """'Konya / Selçuklu' or 'İstanbul, Kadıköy' -> (il, ilçe); a single value is the il."""
    if not text or not text.strip():
        return None, None
    parts = [p.strip() for p in re.split(r"\s+/\s+|\s*,\s*", text.strip()) if p.strip()]
    if not parts:
        return None, None
    return parts[0], (parts[1] if len(parts) > 1 else None)


def resolve_listing_date(text: str | None, captured_at: datetime) -> str | None:
    """'İlan tarihi' as shown on a result row -> ISO date (``YYYY-MM-DD``), relative to the capture.

    'Bugün', 'Dün', '3 gün önce', '2 hafta önce', '5 saat önce', '29 Kasım 2026', '29 Kasım' (year
    of the capture, or the year before when that would lie in the future), '28.11.2026'. Unknown
    forms give None (the listing date then stays unknown).
    """
    if not text or not text.strip():
        return None
    folded = " ".join(fold(text).split())
    base = to_tr(captured_at).date()
    found: date | None = None
    if re.match(r"^bugun\b", folded) or _SAME_DAY.search(folded):
        found = base
    elif re.match(r"^dun\b", folded):
        found = base - timedelta(days=1)
    elif match := _RELATIVE.search(folded):
        found = base - timedelta(days=int(match.group(1)) * _RELATIVE_UNIT_DAYS[match.group(2)])
    elif match := _DATE_ISO.search(folded):
        found = _safe_date(int(match.group(1)), int(match.group(2)), int(match.group(3)))
    elif match := _DATE_DOTTED.search(folded):
        year = int(match.group(3))
        found = _safe_date(year + 2000 if year < 100 else year, int(match.group(2)), int(match.group(1)))
    elif (match := _DATE_WORDS.search(folded)) and match.group(2) in _TR_MONTHS:
        day, month = int(match.group(1)), _TR_MONTHS[match.group(2)]
        if match.group(3):
            found = _safe_date(int(match.group(3)), month, day)
        else:
            found = _safe_date(base.year, month, day)
            if found is not None and found > base + timedelta(days=1):
                found = _safe_date(base.year - 1, month, day)
    return found.isoformat() if found is not None else None


def _safe_date(year: int, month: int, day: int) -> date | None:
    try:
        return date(year, month, day)
    except ValueError:
        return None


def _row_seller(text: str | None) -> tuple[SellerType | None, bool]:
    """(seller type, rental company) of the 'kimden' column."""
    folded = fold(text or "")
    if not folded.strip():
        return None, False
    if "rent a car" in folded or "rentacar" in folded.replace(" ", ""):
        return SellerType.GALLERY, True
    if "sahibinden" in folded:
        return SellerType.PRIVATE, False
    if "galeri" in folded or "bayi" in folded or "yetkili" in folded:
        return SellerType.GALLERY, False
    return None, False


def _generic_listing_id(url: str) -> str | None:
    """Listing id of another site's row URL (extension naming.js rule): a UUID in the path, else
    the last run of 5+ digits."""
    path = unquote(urlsplit(url).path or "")
    uuids = _UUID.findall(path)
    if uuids:
        return uuids[-1].lower()
    runs = _DIGIT_RUN.findall(path)
    return runs[-1] if runs else None


def _row_identity(url: str) -> tuple[ListingSource, str | None, list[str], SellerType | None] | None:
    """(source, listing id, slug words, seller hint) from the row URL string (never fetched).

    sahibinden/arabam rows need a parsable listing id; corporate rows too (their crawler owns
    those listings, a hash-keyed duplicate would be worse than skipping); other sites are keyed
    '<host>:<id>' under ``ListingSource.OTHER``; a row of a Gözcü site the user removed (U20, U22) or
    of any other denied host is skipped.
    """
    host = (urlsplit(url).hostname or "").lower().rstrip(".")
    if any(host == d or host.endswith("." + d) for d in REMOVED_SITE_DOMAINS):
        return None
    info = parse_link(url)
    if info.kind == "marketplace":
        if not info.source.is_browser_only or not info.listing_id:
            return None
        return info.source, info.listing_id, info.slug_words, info.seller_hint
    if info.kind == "corporate":
        if not info.listing_id:
            return None
        return info.source, info.listing_id, info.slug_words, None
    host = (urlsplit(url).hostname or "").lower()
    other = _generic_listing_id(url)
    return ListingSource.OTHER, (f"{host}:{other}" if host and other else None), [], None


def row_identity(url: str | None) -> tuple[ListingSource, str] | None:
    """(source, listing id) a result row with this URL gets (:func:`list_raw_listings`); used to merge
    a Gözcü detail capture into the row listing it was opened from (decisions.md U20). Never fetched."""
    link = _http_url(url)
    if link is None:
        return None
    identity = _row_identity(link)
    if identity is None or not identity[1]:
        return None
    return identity[0], identity[1]


def list_raw_listings(
    page: CapturePage,
    *,
    observed_at: datetime | None = None,
    channel: Channel = Channel.USER_SCREEN,
) -> list[RawListing]:
    """A result page's rows as alert-row-level listings (FORMAT.md watcher rule 5).

    One ``RawListing`` per row, keyed by the row URL (``source`` + ``source_listing_id`` parsed
    from the URL string), visibility ``alert_only``, ``row_level=True``, channel ``user_screen``
    (result-list rows are row-level comps, docs/contracts.md section 3): title, price text, year,
    km, colour, il/ilçe, listing date (resolved against the capture time) and seller type. A
    "Rent a Car'dan" seller adds the listing-sourced ``fleet_rental`` note (U1: shown with a
    warning, never a reject). Duplicate rows (showcase + list) are kept once; the page URL is
    never used as a listing link.
    """
    if not page.is_list:
        return []
    captured = page.captured_at or (to_tr(observed_at) if observed_at is not None else datetime.now(tr_tz()))
    out: list[RawListing] = []
    seen: set[tuple[str, str]] = set()
    for row in page.list_rows:
        if not (row.title or row.price):
            continue
        identity = _row_identity(row.url)
        if identity is None:
            continue
        source, listing_id, words, hint = identity
        key = (source.value, listing_id or row.url)
        if key in seen:
            continue
        seen.add(key)
        fields: dict[str, str] = {}
        for raw_field, value in ((RawField.YEAR, row.year), (RawField.KM, row.km), (RawField.COLOR, row.color),
                                 (RawField.CITY, row.city), (RawField.DISTRICT, row.district),
                                 (RawField.SELLER, row.seller),
                                 (RawField.LISTING_DATE, resolve_listing_date(row.listing_date, captured))):
            if value:
                fields[raw_field.value] = value
        seller_type, rental = _row_seller(row.seller)
        facts = []
        if rental:
            facts.append(Fact(field=FactField.FLEET_RENTAL.value, value=True, source=FactSource.LISTING,
                              evidence=f"Kimden: {row.seller}", confidence=0.9))
        extra: dict[str, Any] = {"liste_satiri": True}
        if words:
            extra["slug_words"] = words[:12]
        out.append(RawListing(
            source=source,
            source_listing_id=listing_id,
            url=row.url,
            visibility=Visibility.ALERT_ONLY,
            channel=channel,
            observed_at=captured,
            title=row.title,
            price_text=row.price,
            fields=fields,
            facts=facts,
            seller_type=seller_type or hint or SellerType.UNKNOWN,
            row_level=True,
            extra=extra,
        ))
    return out


def capture_page_kind(text: str | None) -> str | None:
    """'ilan' / 'liste' of an extension ``sayfa.txt`` text, None for other texts."""
    page = parse_page_text(text)
    return page.kind if page is not None else None
