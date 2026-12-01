"""PDF handling (spec 4.1). Owner: F (inputs).

PyMuPDF text layer first (normalise split Turkish glyphs such as 'Mü ş teri'); render pages to
PNG when there is no text layer. CPU work: call via ``asyncio.to_thread``.

Evidence (docs/research/verify_damage_expert.json): real ekspertiz PDFs printed by Chrome/Skia use
Type3 fonts with ToUnicode maps; extraction works but Turkish letters come out split
('Mü ş teri') and words run together ('SağÖn'). Scanned PDFs (e.g. the Ziraat sample pages,
SEDDK circular) have no text layer and must go through EXTRACT as images.

Layout reading (samples/eval/REPORT.md, 2026-11-30): ``layout_pages`` keeps tables usable for
EXTRACT - X-mark tables become "Parça: Durum" lines and two-column pages keep their reading order
(creation order); ``visual_pages`` lists pages whose damage information is a picture (body
diagram) and must be rendered for EXTRACT even though they have a text layer. A report PDF goes
to EXTRACT as ``layout_text`` (a data block) plus only its ``visual_pages`` as images: the same
accuracy as rendering every page (68/69 vs 68/69 in the evaluation) at a third of the turns.
"""

from __future__ import annotations

import logging
import re
import unicodedata
from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal

from pydantic import Field

from kelepir.core.models import KModel
from kelepir.ingest.textutil import fold

log = logging.getLogger(__name__)

# A page counts as text when it has at least this many letters (scans often carry a page number
# or a watermark only).
MIN_LETTERS_PER_PAGE = 40

PdfRole = Literal["ilan", "ekspertiz", "bilinmiyor"]


class PdfText(KModel):
    pages: list[str] = Field(default_factory=list)
    has_text_layer: bool = False
    page_count: int = 0
    image_pages: list[int] = Field(default_factory=list)  # 0-based pages without a text layer
    encrypted: bool = False
    error: str | None = None  # Turkish, user-facing (e.g. 'PDF açılamadı')
    path: Path | None = None
    role: PdfRole | None = None  # 'ilan' (printed listing page) / 'ekspertiz' report / unknown
    layout_pages: list[str] = Field(default_factory=list)  # layout-aware text per page (tables kept)
    visual_pages: list[int] = Field(default_factory=list)  # 0-based pages EXTRACT must see as images
    # Rendered pages of this PDF that EXTRACT reads (set by intake; also listed in
    # PreparedInput.images). For a report: its visual pages only.
    page_images: list[Path] = Field(default_factory=list)

    @property
    def text(self) -> str:
        """All pages joined (form feed between pages)."""
        return "\n\f\n".join(p for p in self.pages if p.strip())

    @property
    def layout_text(self) -> str:
        """Layout-aware text with page markers (falls back to ``text``); input for EXTRACT."""
        if not any(p.strip() for p in self.layout_pages):
            return self.text
        return "\n".join(f"--- sayfa {i} ---\n{p if p.strip() else '(metin yok: sayfa görsel olarak eklendi)'}"
                         for i, p in enumerate(self.layout_pages, start=1))


# --------------------------------------------------------------------------- glyph repair

_LIGATURES = {"ﬀ": "ff", "ﬁ": "fi", "ﬂ": "fl", "ﬃ": "ffi", "ﬄ": "ffl", "ﬅ": "st", "ﬆ": "st"}
_INVISIBLE = dict.fromkeys(map(ord, "­​‌‍⁠﻿"), None)
_SPACES = dict.fromkeys(map(ord, "     "), " ")

# Spacing diacritics (as emitted by some PDF producers, e.g. TeX/Skia) -> combining marks, with the
# Turkish letters each mark can sit on. Producers put the mark before ('˘g', '˙I') or after
# ('s¸', 'o¨') its letter, so both orders are tried (mark-before first).
_SPACING_MARKS: tuple[tuple[str, str, str], ...] = (
    ("˘", "̆", "gG"),  # breve        ˘g / g˘ -> ğ
    ("¨", "̈", "oOuU"),  # diaeresis  ¨o / o¨ -> ö, ü
    ("ˆ", "̂", "aAiIuU"),  # circumflex -> â, î, û
    ("˙", "̇", "I"),  # dot above    ˙I -> İ
    ("¸", "̧", "sScC"),  # cedilla    s¸ / ¸s -> ş, ç
)
_SPACING_RULES = tuple(
    (re.compile(f"{mark} ?([{bases}])"), re.compile(f"([{bases}]) ?{mark}"), combining)
    for mark, combining, bases in _SPACING_MARKS
)

_LOWER_SPECIAL = "çğıöşü"
_UPPER_SPECIAL = "ÇĞİÖŞÜ"
_LOWER = "a-zçğıöşüâîû"
_UPPER = "A-ZÇĞİÖŞÜÂÎÛ"
_LETTER = _LOWER + _UPPER

# 'Mü ş teri' -> 'Müşteri': a lone lowercase special letter inside a word.
_ISOLATED_INNER = re.compile(rf"(?<=[{_LETTER}]) ([{_LOWER_SPECIAL}]) (?=[{_LOWER}])")
# 'Sa ğ Ön' / 'Boyal ı.' -> 'Sağ Ön' / 'Boyalı.': a lone lowercase special letter ending a word.
_ISOLATED_FINAL = re.compile(rf"(?<=[{_LETTER}]) ([{_LOWER_SPECIAL}])(?=$|[ \t]*[\r\n]|[.,;:!?]| [{_UPPER}0-9(])",
                             re.MULTILINE)
# 'Sol Ç amurluk' -> 'Sol Çamurluk': a lone uppercase special letter starting a word.
_ISOLATED_INITIAL = re.compile(rf"(?:(?<=\s)|^)([{_UPPER_SPECIAL}]) (?=[{_LOWER}])", re.MULTILINE)
# 'SağÖn' -> 'Sağ Ön', 'SolÖn' -> 'Sol Ön': run-together words around special letters.
_RUN_TOGETHER_SPECIAL = re.compile(rf"(?<=[{_LOWER_SPECIAL}])(?=[{_UPPER}][{_LOWER}])|(?<=[{_LOWER}])(?=[{_UPPER_SPECIAL}][{_LOWER}])")
# 'SolArka', 'SağÇamurluk' -> part-name vocabulary of ekspertiz tables.
_RUN_TOGETHER_PARTS = re.compile(
    r"\b(Sol|Sağ|Ön|Arka|Orta|Motor|Bagaj|Tavan)(?=(?:Ön|Arka|Orta|Çamurluk|Kapı|Tampon|Direk|Podye|Şasi|"
    r"Marşpiyel|Far|Stop|Cam|Panel|Kaput|Kapak|Taban|Sütun|Havuz)[a-zçğıöşü]*)"
)


def _compose_spacing_diacritics(text: str) -> str:
    """Turn spacing marks into combining marks so NFC can compose them ('s¸' -> 'ş')."""
    for before, after, combining in _SPACING_RULES:
        text = before.sub(lambda m, c=combining: m.group(1) + c, text)
        text = after.sub(lambda m, c=combining: m.group(1) + c, text)
    return text


def fix_split_glyphs(text: str) -> str:
    """Join Turkish letters split by spaces in extracted text ('Mü ş teri' -> 'Müşteri').

    Also composes decomposed/spacing diacritics ('s¸' -> 'ş', 'g˘' -> 'ğ', '˙I' -> 'İ'), expands
    ligatures, removes invisible characters and splits run-together words of ekspertiz tables
    ('SağÖn Çamurluk' -> 'Sağ Ön Çamurluk'). The rules are conservative: only single special
    letters standing alone between spaces are joined; ambiguous all-caps text is left as is.
    """
    if not text:
        return text
    for ligature, plain in _LIGATURES.items():
        text = text.replace(ligature, plain)
    text = text.translate(_INVISIBLE).translate(_SPACES)
    text = _compose_spacing_diacritics(text)
    text = unicodedata.normalize("NFC", text)
    previous = None
    while previous != text:  # chains like 'De ğ i ş mi ş'
        previous = text
        text = _ISOLATED_INNER.sub(r"\1", text)
        text = _ISOLATED_FINAL.sub(r"\1", text)
        text = _ISOLATED_INITIAL.sub(r"\1", text)
    text = _RUN_TOGETHER_SPECIAL.sub(" ", text)
    text = _RUN_TOGETHER_PARTS.sub(r"\1 ", text)
    return text


# --------------------------------------------------------------------------- classification

_LISTING_CUES = ("ilan no", "ilan tarihi", "kimden", "seri", "kasa tipi", "agir hasar kayitli", "plaka / uyruk",
                 "sahibinden.com", "arabam.com", "takas", "vites", "yakit tipi", "motor hacmi")
_REPORT_CUES = ("ekspertiz", "rapor no", "parca adi", "tespit", "kaporta", "boya kalinligi", "motor performans",
                "test sonucu", "musteri", "sasi no", "kontrol edilemedi", "orijinal", "degisen", "mikron")


def classify_pdf_text(text: str) -> PdfRole:
    """Guess whether a PDF text layer is a printed listing page or an ekspertiz report."""
    folded = fold(text[:20000])
    listing = sum(1 for cue in _LISTING_CUES if cue in folded)
    report = sum(1 for cue in _REPORT_CUES if cue in folded)
    if report >= 3 and report > listing:
        return "ekspertiz"
    if listing >= 3 and listing >= report:
        return "ilan"
    return "bilinmiyor"


def _letter_count(text: str) -> int:
    return sum(1 for ch in text if ch.isalpha())


# --------------------------------------------------------------------------- layout reading (ekspertiz tables)
#
# Evaluation 2026-11-29 (samples/eval/REPORT.md): sort=True text loses the column of X-mark tables
# ("Bagaj kapağı      X"), interleaves two-column pages and keeps only the legend of picture
# diagrams. The layout reader below keeps creation order (logical order for Chrome/HTML/reportlab
# PDFs), rebuilds ruled-table rows from word coordinates and turns X-mark tables into
# "Parça: Durum" lines. ``visual_pages`` names the pages whose damage information is a picture.

_MARK_LABELS: tuple[tuple[tuple[str, ...], str], ...] = (
    (("lokal", "boyali"), "Lokal Boyalı"),
    (("sokulup", "takilmis"), "Sökülüp Takılmış"),
    (("boyasiz", "gocuk"), "Boyasız Göçük Düzeltme"),
    (("orijinal",), "Orijinal"),
    (("orjinal",), "Orijinal"),
    (("lokal",), "Lokal Boyalı"),
    (("boyali",), "Boyalı"),
    (("boyanmis",), "Boyalı"),
    (("degisen",), "Değişen"),
    (("degismis",), "Değişen"),
    (("macunlu",), "Macunlu"),
    (("duzeltme",), "Düzeltme"),
    (("kaynakli",), "Kaynaklı"),
    (("hasarli",), "Hasarlı"),
    (("diger",), "Diğer"),
    (("not",), "Not"),
)
_MARK_STATUS = {"Orijinal", "Lokal Boyalı", "Boyalı", "Değişen", "Sökülüp Takılmış", "Macunlu", "Düzeltme",
                "Kaynaklı", "Hasarlı", "Boyasız Göçük Düzeltme"}
_MARKS = {"x", "✓", "✔", "√", "●", "■", "☒", "☑", "✗", "✘"}
_PRIVATE_USE = re.compile("[-]")  # icon fonts (legend squares, check boxes)
_DAMAGE_WORDS = re.compile(r"boya|degis|lokal|kaporta|hasar|orijinal|sema|parca")
_LEGEND = re.compile(r"(?:^|\s)(?:b/2|l|b|d)\s*[:=]\s*(?:lokal|boya|degis)")
_STATUS_WORDS = re.compile(r"orijinal|boyali|degisen|degismis")


@dataclass
class _Word:
    x0: float
    y0: float
    x1: float
    y1: float
    text: str

    @property
    def xc(self) -> float:
        return (self.x0 + self.x1) / 2

    @property
    def yc(self) -> float:
        return (self.y0 + self.y1) / 2


def _clean_word(text: str) -> str:
    return " ".join(_PRIVATE_USE.sub(" ", text).split())


def _words(page: Any) -> list[_Word]:
    out = []
    for w in page.get_text("words"):
        text = _clean_word(str(w[4]))
        if text:
            out.append(_Word(w[0], w[1], w[2], w[3], text))
    return out


def _rows(words: list[_Word]) -> list[list[_Word]]:
    """Visual rows: words whose vertical centres lie within half the median word height."""
    if not words:
        return []
    heights = sorted(w.y1 - w.y0 for w in words)
    tol = max(1.5, heights[len(heights) // 2] * 0.5)
    rows: list[list[_Word]] = []
    for word in sorted(words, key=lambda w: (w.yc, w.x0)):
        if rows and abs(sum(x.yc for x in rows[-1]) / len(rows[-1]) - word.yc) <= tol:
            rows[-1].append(word)
        else:
            rows.append([word])
    return rows


def _header_labels(row: list[_Word]) -> list[tuple[str, float, float]]:
    words = sorted(row, key=lambda w: w.x0)
    folded = [re.sub(r"[^a-z/]", "", fold(w.text)) for w in words]
    labels: list[tuple[str, float, float]] = []
    i = 0
    while i < len(words):
        for tokens, name in _MARK_LABELS:
            n = len(tokens)
            if folded[i : i + n] == list(tokens):
                labels.append((name, words[i].x0, words[i + n - 1].x1))
                i += n
                break
        else:
            i += 1
    return labels


def _is_mark(word: _Word) -> bool:
    return fold(word.text).strip() in _MARKS


def mark_table_lines(page: Any) -> list[tuple[tuple[float, float, float, float], list[str]]]:
    """X-mark tables read by word coordinates -> [(bbox, ["Parça: Durum", ...])].

    Header row = >= 3 status labels; a mark (X, ✓ ...) belongs to the label with the nearest
    centre; words left of the first label are the part name; other words in the status area are
    kept as a note. The table ends at the first unmarked row after a marked one (unless it has a
    note) or at a vertical gap above 2.5 row heights.
    """
    rows = _rows(_words(page))
    out: list[tuple[tuple[float, float, float, float], list[str]]] = []
    i = 0
    while i < len(rows):
        labels = _header_labels(rows[i])
        if sum(1 for name, _a, _b in labels if name in _MARK_STATUS) < 3:
            i += 1
            continue
        header = rows[i]
        left_edge = min(x0 for _n, x0, _x1 in labels) - 4
        row_h = max(6.0, max(w.y1 for w in header) - min(w.y0 for w in header))
        last_y = max(w.y1 for w in header)
        xs = [v for w in header for v in (w.x0, w.x1)]
        y1 = last_y
        lines: list[str] = []
        seen_mark = False
        j = i + 1
        while j < len(rows):
            row = rows[j]
            if min(w.y0 for w in row) - last_y > 2.5 * row_h + 6:
                break
            name_words = [w for w in row if w.x1 <= left_edge and not _is_mark(w)]
            marks = [w for w in row if _is_mark(w) and w.xc > left_edge]
            other = [w for w in row if w.xc > left_edge and not _is_mark(w)]
            if not marks and ((seen_mark and not other) or not name_words):
                break
            name = " ".join(w.text for w in sorted(name_words, key=lambda w: w.x0)).strip() or "(parça adı okunamadı)"
            statuses = [min(labels, key=lambda lb: abs((lb[1] + lb[2]) / 2 - m.xc))[0]
                        for m in sorted(marks, key=lambda w: w.x0)]
            line = f"{name}: {', '.join(dict.fromkeys(statuses)) if statuses else 'işaret yok'}"
            note = " ".join(w.text for w in sorted(other, key=lambda w: w.x0)).strip()
            lines.append(f"{line} (not: {note})" if note else line)
            seen_mark = seen_mark or bool(marks)
            xs += [v for w in row for v in (w.x0, w.x1)]
            y1 = last_y = max(w.y1 for w in row)
            j += 1
        if lines and seen_mark:
            columns = " / ".join(name for name, _a, _b in labels)
            head = f"[İşaretli tablo — sütunlar: {columns}; her satırda işaretli sütun yazıldı]"
            out.append(((min(xs), min(w.y0 for w in header), max(xs), y1), [head, *lines]))
            i = j
        else:
            i += 1
    return out


def _inside(inner: Sequence[float], outer: Sequence[float], tol: float = 2.0) -> bool:
    cx, cy = (inner[0] + inner[2]) / 2, (inner[1] + inner[3]) / 2
    return outer[0] - tol <= cx <= outer[2] + tol and outer[1] - tol <= cy <= outer[3] + tol


def _table_rows(words: list[_Word], bbox: Sequence[float]) -> list[str]:
    """Rows of a ruled table region rebuilt from word coordinates: 'cell | cell | cell'."""
    inside = [w for w in words if _inside((w.x0, w.y0, w.x1, w.y1), bbox)]
    if not inside:
        return []
    heights = sorted(w.y1 - w.y0 for w in inside)
    gap = max(5.0, heights[len(heights) // 2] * 0.6)
    lines = []
    for row in _rows(inside):
        cells: list[list[_Word]] = []
        for word in sorted(row, key=lambda w: w.x0):
            if cells and word.x0 - cells[-1][-1].x1 <= gap:
                cells[-1].append(word)
            else:
                cells.append([word])
        lines.append(" | ".join(" ".join(w.text for w in cell) for cell in cells))
    return lines


def layout_page_text(page: Any, *, tables: bool = False) -> str:
    """Creation-order blocks; X-mark tables as 'Parça: Durum' lines (word coordinates, ~10 ms/page).

    ``tables=True`` also rebuilds ruled tables row by row ('a | b | c') from the regions that
    ``find_tables`` reports; it costs about 1 s per page on real reports, so it is off by default
    (creation order already keeps a table's cells together and in reading order).
    """
    words = _words(page)
    regions = mark_table_lines(page)
    ruled: list[tuple[float, ...]] = []
    if tables:
        try:
            ruled = [tuple(t.bbox) for t in page.find_tables().tables]  # region only: cell text is unreliable
        except Exception:  # noqa: BLE001 - PyMuPDF without find_tables or an odd page
            ruled = []
    for bbox in ruled:
        if not any(_inside(bbox, r, 6) or _inside(r, bbox, 6) for r, _l in regions):
            rows = _table_rows(words, bbox)
            if rows:
                regions.append((bbox, rows))
    out: list[str] = []
    emitted: set[int] = set()
    for block in page.get_text("blocks", sort=False):
        if len(block) < 7 or block[6] != 0 or not _clean_word(str(block[4])):
            continue
        hit = next((k for k, (bbox, _l) in enumerate(regions) if _inside(block[:4], bbox)), None)
        if hit is None:
            out.extend(_clean_word(line) for line in str(block[4]).splitlines() if _clean_word(line))
        elif hit not in emitted:
            emitted.add(hit)
            out.extend(regions[hit][1])
    for k, (_bbox, lines) in enumerate(regions):
        if k not in emitted:
            out.extend(lines)
    return fix_split_glyphs("\n".join(out))


def drop_repeated_lines(pages: list[str], *, min_pages: int = 3, share: float = 0.6) -> list[str]:
    """Page headers/footers repeated on most pages are kept only where they first occur."""
    if len(pages) < min_pages:
        return pages
    counts: Counter[str] = Counter()
    for text in pages:
        counts.update({line.strip() for line in text.splitlines() if line.strip()})
    repeated = {line for line, n in counts.items() if n >= max(min_pages, share * len(pages)) and len(line) <= 140}
    seen: set[str] = set()
    out = []
    for text in pages:
        kept = []
        for line in text.splitlines():
            key = line.strip()
            if key in repeated:
                if key in seen:
                    continue
                seen.add(key)
            kept.append(line)
        out.append("\n".join(kept))
    return out


def _picture_ratio(page: Any, ignore: set[int]) -> float:
    """Largest picture / page area, ignoring backgrounds (>= 90 %) and pictures on most pages."""
    area = abs(page.rect.width * page.rect.height) or 1.0
    best = 0.0
    try:
        infos = page.get_image_info(xrefs=True)
    except Exception:  # noqa: BLE001
        return 0.0
    for info in infos:
        if info.get("xref") in ignore:
            continue
        x0, y0, x1, y1 = info.get("bbox", (0, 0, 0, 0))
        ratio = abs((x1 - x0) * (y1 - y0)) / area
        if ratio < 0.9:
            best = max(best, ratio)
    return best


def visual_page_indexes(doc: Any, *, min_picture: float = 0.12, max_status_words: int = 6) -> list[int]:
    """0-based pages that EXTRACT must also see as images: no text layer, a damage legend whose
    marks live in a picture ('B: Boyalı', 'B/2: Lokal Boyalı'), or a large picture on a damage
    page without a per-part status table in the text layer."""
    seen: Counter[int] = Counter()
    for page in doc:
        try:
            seen.update({int(i["xref"]) for i in page.get_image_info(xrefs=True) if i.get("xref")})
        except Exception:  # noqa: BLE001
            continue
    repeated = {x for x, n in seen.items() if doc.page_count >= 3 and n >= 0.6 * doc.page_count}
    picked: list[int] = []
    for index, page in enumerate(doc):
        raw = page.get_text("text")
        folded = fold(raw)
        if _letter_count(raw) < MIN_LETTERS_PER_PAGE or _LEGEND.search(folded):
            picked.append(index)
        elif (_picture_ratio(page, repeated) >= min_picture and _DAMAGE_WORDS.search(folded)
              and len(_STATUS_WORDS.findall(folded)) < max_status_words):
            picked.append(index)
    return picked


# --------------------------------------------------------------------------- reading / rendering


def _open(path: Path):  # noqa: ANN202 - pymupdf.Document (imported lazily)
    import pymupdf  # lazy: heavy import, keeps module import side-effect free and fast

    return pymupdf.open(path)


def read_pdf_text(path: Path) -> PdfText:
    """Extract the text layer per page (fixed glyphs); ``has_text_layer`` False for scans.

    Text PDFs also get ``layout_pages`` (tables kept, see :func:`layout_page_text`) and
    ``visual_pages`` (text-less pages plus picture diagrams, see :func:`visual_page_indexes`).
    Never raises for bad input: unreadable or encrypted files give ``error`` (Turkish).
    """
    path = Path(path)
    try:
        doc = _open(path)
    except Exception as exc:  # noqa: BLE001 - FileDataError, EmptyFileError, RuntimeError ...
        log.info("pdf open failed for %s: %s", path.name, exc)
        return PdfText(path=path, error="PDF açılamadı (bozuk ya da PDF değil)")
    with doc:
        if doc.needs_pass and not doc.authenticate(""):
            return PdfText(path=path, page_count=doc.page_count, encrypted=True,
                           image_pages=list(range(doc.page_count)), error="PDF şifreli; şifresiz halini gönder")
        pages: list[str] = []
        image_pages: list[int] = []
        for index in range(doc.page_count):
            try:
                raw = doc[index].get_text("text", sort=True)
            except Exception as exc:  # noqa: BLE001
                log.info("pdf page %d text failed for %s: %s", index, path.name, exc)
                raw = ""
            fixed = fix_split_glyphs(raw).strip()
            pages.append(fixed)
            if _letter_count(fixed) < MIN_LETTERS_PER_PAGE:
                image_pages.append(index)
        has_text = len(image_pages) < doc.page_count
        layout: list[str] = []
        visual: list[int] = list(image_pages)
        if has_text:
            try:
                layout = drop_repeated_lines([
                    "" if index in image_pages else layout_page_text(doc[index]) for index in range(doc.page_count)
                ])
                visual = sorted(set(visual) | set(visual_page_indexes(doc)))
            except Exception as exc:  # noqa: BLE001 - layout is an extra; the plain text stays usable
                log.info("pdf layout reading failed for %s: %s", path.name, exc)
                layout = []
        result = PdfText(pages=pages, has_text_layer=has_text, page_count=doc.page_count, image_pages=image_pages,
                         path=path, layout_pages=layout, visual_pages=visual)
    if result.has_text_layer:
        result = result.model_copy(update={"role": classify_pdf_text(result.text)})
    return result


def render_pages(
    path: Path,
    out_dir: Path,
    *,
    dpi: int = 150,
    max_pages: int = 30,
    pages: list[int] | None = None,
) -> list[Path]:
    """Render pages to PNG files for EXTRACT; returns paths in page order.

    ``pages`` (0-based) limits rendering, e.g. to ``PdfText.image_pages``. Unreadable or
    encrypted files give an empty list.
    """
    path = Path(path)
    out_dir = Path(out_dir)
    try:
        doc = _open(path)
    except Exception as exc:  # noqa: BLE001
        log.info("pdf open failed for %s: %s", path.name, exc)
        return []
    out: list[Path] = []
    with doc:
        if doc.needs_pass and not doc.authenticate(""):
            return []
        indices = list(range(doc.page_count)) if pages is None else sorted(set(pages))
        indices = [i for i in indices if 0 <= i < doc.page_count][: max(0, max_pages)]
        if indices:
            out_dir.mkdir(parents=True, exist_ok=True)
        for index in indices:
            target = out_dir / f"{path.stem}_s{index + 1:02d}.png"
            try:
                doc[index].get_pixmap(dpi=dpi).save(target)
            except Exception as exc:  # noqa: BLE001
                log.info("pdf page %d render failed for %s: %s", index, path.name, exc)
                continue
            out.append(target)
    return out
