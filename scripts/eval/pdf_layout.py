"""Layout-aware PDF text for ekspertiz reports (prototype for ``kelepir.ingest.pdf``).

Why: ``read_pdf_text`` uses ``page.get_text("text", sort=True)``. That is fine for prose, but
- X-mark tables (one column per paint state, an "X" in one of them) lose the column: the text
  only shows "Bagaj kapağı      X" and the reader has to guess the column from whitespace;
- two-column pages are interleaved line by line ("Tavan  Orijinal Kilometre: 70.000");
- pages whose damage information is a picture (D-Expert body diagram, Garanti "Kaporta detay")
  keep only the legend in the text layer ("B: Boyalı  B/2: Lokal Boyalı  D: Değişmiş").

This module provides
- ``mark_tables(page)``: word-coordinate reading of X-mark tables (header labels -> columns,
  each mark -> the nearest header column) -> "Parça: Durum" lines;
- ``layout_page_text(page)``: creation-order text blocks (the logical reading order of HTML /
  Chrome / reportlab PDFs, so two-column pages are not interleaved); ruled table regions
  (``find_tables`` is used only to find the region) re-built row by row from word coordinates
  ("Tavan | ORİJİNAL | [90 - 110]"); X-mark tables replaced by their "Parça: Durum" lines;
- ``layout_text(path)``: all pages, with page headers/footers that repeat on most pages kept once;
- ``visual_pages(path)``: pages that should ALSO go to EXTRACT as images (no text layer, a damage
  legend whose marks live in a picture, or a large picture on a page about paint/damage).

Pure functions over PyMuPDF documents; no network, no side effects at import.
"""

from __future__ import annotations

import re
import sys
import unicodedata
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

_REPO = Path(__file__).resolve().parents[2]
if str(_REPO / "src") not in sys.path:
    sys.path.insert(0, str(_REPO / "src"))

from kelepir.ingest.pdf import MIN_LETTERS_PER_PAGE, fix_split_glyphs  # noqa: E402

# --------------------------------------------------------------------------- vocabulary

# Header labels of X-mark tables (folded tokens -> canonical Turkish label). Multi-token labels
# first so "Lokal Boyalı" wins over "Boyalı".
_LABELS: tuple[tuple[tuple[str, ...], str], ...] = (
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
_STATUS_LABELS = {"Orijinal", "Lokal Boyalı", "Boyalı", "Değişen", "Sökülüp Takılmış", "Macunlu", "Düzeltme",
                  "Kaynaklı", "Hasarlı", "Boyasız Göçük Düzeltme"}
_MARKS = {"x", "✓", "✔", "√", "●", "■", "☒", "☑", "✗", "✘"}
_PRIVATE_USE = re.compile("[-]")  # icon fonts (legend squares, check boxes)

_DAMAGE_WORDS = re.compile(r"boya|degis|lokal|kaporta|hasar|orijinal|sema|parca")
_LEGEND = re.compile(r"(?:^|\s)(?:b/2|l|b|d)\s*[:=]\s*(?:lokal|boya|degis)")


def fold(text: str) -> str:
    """Turkish-aware ASCII fold for matching (İ->i, ı->i, ş->s ...), lower case."""
    text = text.replace("İ", "i").replace("I", "ı").lower()
    text = text.translate(str.maketrans("çğıöşüâîû", "cgiosuaiu"))
    text = unicodedata.normalize("NFKD", text)
    return "".join(ch for ch in text if not unicodedata.combining(ch))


def _clean(text: str) -> str:
    return " ".join(_PRIVATE_USE.sub(" ", text).split())


# --------------------------------------------------------------------------- words and rows


@dataclass
class Word:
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


@dataclass
class Row:
    words: list[Word] = field(default_factory=list)

    @property
    def y0(self) -> float:
        return min(w.y0 for w in self.words)

    @property
    def y1(self) -> float:
        return max(w.y1 for w in self.words)

    @property
    def yc(self) -> float:
        return (self.y0 + self.y1) / 2


def page_words(page: Any) -> list[Word]:
    out = []
    for w in page.get_text("words"):
        text = _clean(str(w[4]))
        if text:
            out.append(Word(w[0], w[1], w[2], w[3], text))
    return out


def group_rows(words: list[Word]) -> list[Row]:
    """Visual rows: words whose vertical centres are close (half the median word height)."""
    if not words:
        return []
    heights = sorted(w.y1 - w.y0 for w in words)
    tol = max(1.5, heights[len(heights) // 2] * 0.5)
    rows: list[Row] = []
    for word in sorted(words, key=lambda w: (w.yc, w.x0)):
        if rows and abs(rows[-1].yc - word.yc) <= tol:
            rows[-1].words.append(word)
        else:
            rows.append(Row([word]))
    return rows


def row_cells(row: Row, *, gap: float) -> list[str]:
    """Split a visual row into cells where the horizontal gap between words exceeds ``gap``."""
    cells: list[list[Word]] = []
    for word in sorted(row.words, key=lambda w: w.x0):
        if cells and word.x0 - cells[-1][-1].x1 <= gap:
            cells[-1].append(word)
        else:
            cells.append([word])
    return [" ".join(w.text for w in cell) for cell in cells]


# --------------------------------------------------------------------------- X-mark tables


@dataclass
class Label:
    name: str
    x0: float
    x1: float

    @property
    def xc(self) -> float:
        return (self.x0 + self.x1) / 2


def header_labels(row: Row) -> list[Label]:
    """Status column labels in a row (left to right); multi-word labels merged."""
    words = sorted(row.words, key=lambda w: w.x0)
    folded = [re.sub(r"[^a-z/]", "", fold(w.text)) for w in words]
    labels: list[Label] = []
    i = 0
    while i < len(words):
        for tokens, name in _LABELS:
            n = len(tokens)
            if folded[i : i + n] == list(tokens):
                labels.append(Label(name, words[i].x0, words[i + n - 1].x1))
                i += n
                break
        else:
            i += 1
    return labels


@dataclass
class MarkTable:
    bbox: tuple[float, float, float, float]
    lines: list[str]


def _is_mark(word: Word) -> bool:
    return fold(word.text).strip() in _MARKS


def mark_tables(page: Any) -> list[MarkTable]:
    """Read X-mark tables by word coordinates.

    A header row has >= 3 status labels (Orijinal / Lokal Boyalı / Boyalı / Değişen ...). In each
    following row the words left of the first status column are the part name, and every mark
    (X, ✓ ...) right of it belongs to the label whose centre is nearest. Text under a 'Diğer' /
    'Not' column is kept as a note. The table ends at the first row without a mark (and without
    a note) after a mark row, or at a vertical gap larger than 2.5 row heights.
    """
    rows = group_rows(page_words(page))
    tables: list[MarkTable] = []
    i = 0
    while i < len(rows):
        labels = header_labels(rows[i])
        if len([lb for lb in labels if lb.name in _STATUS_LABELS]) < 3:
            i += 1
            continue
        header = rows[i]
        left_edge = min(lb.x0 for lb in labels) - 4
        lines: list[str] = []
        last_y = header.y1
        row_h = max(6.0, header.y1 - header.y0)
        xs = [w.x0 for w in header.words] + [w.x1 for w in header.words]
        y1 = header.y1
        seen_mark = False
        j = i + 1
        while j < len(rows):
            row = rows[j]
            if row.y0 - last_y > 2.5 * row_h + 6:
                break
            name_words = [w for w in row.words if w.x1 <= left_edge and not _is_mark(w)]
            marks = [w for w in row.words if _is_mark(w) and w.xc > left_edge]
            other = [w for w in row.words if w.xc > left_edge and not _is_mark(w)]
            if not marks and ((seen_mark and not other) or not name_words):
                break
            name = " ".join(w.text for w in sorted(name_words, key=lambda w: w.x0)).strip()
            statuses = [min(labels, key=lambda lb: abs(lb.xc - m.xc)).name for m in sorted(marks, key=lambda w: w.x0)]
            note = " ".join(w.text for w in sorted(other, key=lambda w: w.x0)).strip()
            status_text = ", ".join(dict.fromkeys(statuses)) if statuses else "işaret yok"
            line = f"{name or '(parça adı okunamadı)'}: {status_text}"
            if note:
                line += f" (not: {note})"
            lines.append(line)
            seen_mark = seen_mark or bool(marks)
            xs += [w.x0 for w in row.words] + [w.x1 for w in row.words]
            y1 = row.y1
            last_y = row.y1
            j += 1
        if lines and seen_mark:
            header_text = " / ".join(lb.name for lb in labels)
            out = [f"[İşaretli tablo — sütunlar: {header_text}; her satırda işaretli sütun yazıldı]", *lines]
            tables.append(MarkTable((min(xs), header.y0, max(xs), y1), out))
            i = j
        else:
            i += 1
    return tables


# --------------------------------------------------------------------------- ruled tables


def table_regions(page: Any) -> list[tuple[float, float, float, float]]:
    """Bounding boxes of ruled tables (PyMuPDF ``find_tables``; only the region is used)."""
    try:
        found = page.find_tables()
    except Exception:  # noqa: BLE001 - older PyMuPDF or odd page
        return []
    return [tuple(t.bbox) for t in getattr(found, "tables", []) or []]


def region_lines(words: list[Word], bbox: tuple[float, ...]) -> list[str]:
    """Rows of a table region rebuilt from word coordinates: 'cell | cell | cell'."""
    inside = [w for w in words if _inside((w.x0, w.y0, w.x1, w.y1), bbox)]
    if not inside:
        return []
    heights = sorted(w.y1 - w.y0 for w in inside)
    gap = max(5.0, heights[len(heights) // 2] * 0.6)
    return [" | ".join(c for c in row_cells(row, gap=gap) if c) for row in group_rows(inside)]


# --------------------------------------------------------------------------- page text


def _inside(inner: tuple[float, ...], outer: tuple[float, ...], tol: float = 2.0) -> bool:
    x0, y0, x1, y1 = inner[:4]
    ox0, oy0, ox1, oy1 = outer[:4]
    cx, cy = (x0 + x1) / 2, (y0 + y1) / 2
    return ox0 - tol <= cx <= ox1 + tol and oy0 - tol <= cy <= oy1 + tol


def _block_text(raw: str) -> str:
    lines = [_clean(line) for line in str(raw).strip().splitlines()]
    return "\n".join(line for line in lines if line)


def layout_page_text(page: Any, *, tables: bool = True) -> str:
    """Reading-order text of one page with tables rendered row by row (see module doc).

    ``tables=False`` skips ``find_tables`` (about 1 s per page on real reports); X-mark tables are
    still rebuilt (word coordinates, ~10 ms per page).
    """
    words = page_words(page)
    regions: list[tuple[tuple[float, float, float, float], list[str]]] = []
    for table in mark_tables(page):
        regions.append((table.bbox, table.lines))
    for bbox in table_regions(page) if tables else []:
        if any(_inside(bbox, r[0], tol=6) or _inside(r[0], bbox, tol=6) for r in regions):
            continue  # the X-mark reading already covers it
        lines = region_lines(words, bbox)
        if lines:
            regions.append((bbox, lines))
    blocks = [b for b in page.get_text("blocks", sort=False) if len(b) >= 7 and b[6] == 0 and _clean(str(b[4]))]
    emitted: set[int] = set()
    out: list[str] = []
    for block in blocks:
        hit = next((idx for idx, (bbox, _lines) in enumerate(regions) if _inside(block[:4], bbox)), None)
        if hit is None:
            out.append(_block_text(block[4]))
        elif hit not in emitted:
            emitted.add(hit)
            out.extend(regions[hit][1])
    for idx, (_bbox, lines) in enumerate(regions):  # regions without a text block of their own
        if idx not in emitted:
            out.extend(lines)
    return fix_split_glyphs("\n".join(line for line in out if line.strip()))


def _drop_repeated(pages: list[str], *, min_pages: int = 3, share: float = 0.6) -> list[str]:
    """Keep page headers/footers that repeat on most pages only on the first page they occur."""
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


def layout_text(path: Path, *, tables: bool = True) -> list[str]:
    """Layout text per page ('' for pages without a usable text layer)."""
    import pymupdf

    pages: list[str] = []
    with pymupdf.open(Path(path)) as doc:
        for page in doc:
            text = layout_page_text(page, tables=tables)
            letters = sum(1 for ch in text if ch.isalpha())
            pages.append(text if letters >= MIN_LETTERS_PER_PAGE else "")
    return _drop_repeated(pages)


def layout_document(path: Path, *, tables: bool = True) -> str:
    """All pages joined with page markers (for EXTRACT's VERİ block)."""
    parts = []
    for number, text in enumerate(layout_text(path, tables=tables), start=1):
        parts.append(f"--- sayfa {number} ---\n{text if text.strip() else '(metin katmanı yok: sayfa görsel olarak eklendi)'}")
    return "\n".join(parts)


# --------------------------------------------------------------------------- pages that need pixels


def _image_infos(page: Any) -> list[dict[str, Any]]:
    try:
        return list(page.get_image_info(xrefs=True))
    except Exception:  # noqa: BLE001
        return []


def _largest_image_ratio(page: Any, ignore_xrefs: set[int]) -> float:
    """Largest picture area / page area, ignoring backgrounds (>= 90 % of the page) and pictures
    repeated on most pages (logos, frames, watermarks)."""
    area = abs(page.rect.width * page.rect.height) or 1.0
    best = 0.0
    for info in _image_infos(page):
        if info.get("xref") in ignore_xrefs:
            continue
        x0, y0, x1, y1 = info.get("bbox", (0, 0, 0, 0))
        ratio = abs((x1 - x0) * (y1 - y0)) / area
        if ratio < 0.9:
            best = max(best, ratio)
    return best


def visual_pages(path: Path, *, min_image_ratio: float = 0.12, max_status_words: int = 6) -> list[int]:
    """0-based pages that should also be read as images.

    - no usable text layer (scan / picture-only page), or
    - a damage legend in the text ("B: Boyalı", "B/2: Lokal Boyalı"): the marks are in a picture, or
    - a large picture (>= ``min_image_ratio`` of the page; backgrounds and pictures repeated on
      most pages ignored) on a page about paint/damage whose text layer has no per-part status
      table (fewer than ``max_status_words`` status words).
    """
    import pymupdf

    picked: list[int] = []
    with pymupdf.open(Path(path)) as doc:
        seen: Counter[int] = Counter()
        for page in doc:
            seen.update({int(info["xref"]) for info in _image_infos(page) if info.get("xref")})
        repeated = {x for x, n in seen.items() if doc.page_count >= 3 and n >= 0.6 * doc.page_count}
        for index, page in enumerate(doc):
            raw = page.get_text("text")
            folded = fold(raw)
            if sum(1 for ch in raw if ch.isalpha()) < MIN_LETTERS_PER_PAGE or _LEGEND.search(folded):
                picked.append(index)
                continue
            status_words = len(re.findall(r"orijinal|boyali|degisen|degismis", folded))
            if (_largest_image_ratio(page, repeated) >= min_image_ratio and _DAMAGE_WORDS.search(folded)
                    and status_words < max_status_words):
                picked.append(index)
    return picked


if __name__ == "__main__":  # manual check: python scripts/eval/pdf_layout.py file.pdf [...]
    for arg in sys.argv[1:]:
        print(f"##### {arg} visual pages (1-based): {[p + 1 for p in visual_pages(Path(arg))]}")
        print(layout_document(Path(arg)))
        print()
