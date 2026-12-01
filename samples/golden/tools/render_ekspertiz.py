"""Render a synthetic, unbranded ekspertiz report PDF from :class:`ReportContent`.

Layouts (``artifacts.ekspertiz_pdf`` in the case file):
- ``table``      single column: vehicle info, part status table, micron table, structure, OBD, tyres
- ``two_column`` vehicle/structure/OBD/tyres/tramer on the left, part status + microns on the right
- ``grid``       car-diagram-like grid of boxes (status + µm per panel), lists below
- ``scanned``    the table layout drawn with Pillow, slightly rotated with noise, embedded as an
                 image page (no text layer -> exercises the "render pages to PNG" path)
Text layouts use an embedded TTF (Arial/DejaVu) so Turkish characters survive text extraction.
"""

from __future__ import annotations

import io
import random
import re
from pathlib import Path

import pymupdf
from PIL import Image, ImageDraw, ImageFilter, ImageFont

from artifact_content import STATUS_LABEL, TABLE_STATUSES, Fonts, ReportContent

# MuPDF writes ToUnicode from the font's reverse cmap: Arial shares one glyph for U+0020/U+00A0 and
# one for U+002D/U+00AD, so extraction would yield NBSP / soft hyphens. Only two-token (bfchar)
# lines are rewritten, never bfrange bounds.
_NBSP_DST = re.compile(rb"(?m)^(<[0-9a-fA-F]{4}>[ \t]*)<00[aA]0>[ \t]*$")
_SHY_DST = re.compile(rb"(?m)^(<[0-9a-fA-F]{4}>[ \t]*)<00[aA][dD]>[ \t]*$")


def upper_tr(text: str) -> str:
    """Turkish upper case (i -> İ, ı -> I) that leaves the unit 'µm' alone."""
    return "µm".join(part.replace("i", "İ").replace("ı", "I").upper() for part in text.split("µm"))


def _fix_to_unicode(doc: pymupdf.Document) -> int:
    fixed = 0
    for xref in range(1, doc.xref_length()):
        try:
            if not doc.xref_is_stream(xref):
                continue
            stream = doc.xref_stream(xref)
        except Exception:  # noqa: BLE001 - unreadable objects are skipped
            continue
        if not stream or b"begincmap" not in stream:
            continue
        new = _SHY_DST.sub(rb"\g<1><002d>", _NBSP_DST.sub(rb"\g<1><0020>", stream))
        if new != stream:
            doc.update_stream(xref, new)
            fixed += 1
    return fixed

A4 = (595.28, 841.89)
MARGIN = 36.0
GREY = (0.45, 0.45, 0.45)
LINE = (0.55, 0.55, 0.55)
HEAD_FILL = (0.90, 0.92, 0.94)
STATUS_FILL = {
    "orijinal": (1.0, 1.0, 1.0),
    "lokal_boyali": (1.0, 0.95, 0.74),
    "boyali": (1.0, 0.84, 0.60),
    "degisen": (0.98, 0.72, 0.72),
    "sokulup_takilmis": (0.80, 0.90, 1.0),
    "macunlu": (0.86, 0.78, 0.96),
    "duzeltme": (0.86, 0.78, 0.96),
    "kaynakli": (0.86, 0.78, 0.96),
    "belirtilmemis": (0.88, 0.88, 0.88),
    "boyasiz_gocuk": (0.85, 0.95, 0.85),
}


class Canvas:
    """Tiny flowing-layout helper over a PyMuPDF document (fonts embedded per page)."""

    def __init__(self, doc: pymupdf.Document, fonts: Fonts, content: ReportContent) -> None:
        self.doc = doc
        self.fonts = fonts
        self.content = content
        self.font_r = pymupdf.Font(fontfile=str(fonts.regular))
        self.font_b = pymupdf.Font(fontfile=str(fonts.bold))
        self.page: pymupdf.Page | None = None
        self.y = MARGIN
        self.page_no = 0
        self.new_page()

    # -- pages
    def new_page(self) -> None:
        if self.page is not None:
            self._footer()
        self.page = self.doc.new_page(width=A4[0], height=A4[1])
        self.page.insert_font(fontname="tr", fontfile=str(self.fonts.regular))
        self.page.insert_font(fontname="trb", fontfile=str(self.fonts.bold))
        self.page_no += 1
        self.y = MARGIN
        if self.page_no > 1:
            self.text(MARGIN, self.y + 8, f"{self.content.title} — devam (Rapor No {self.content.report_no})", 8, color=GREY)
            self.y += 18

    def finish(self) -> None:
        self._footer()

    def _footer(self) -> None:
        assert self.page is not None
        y = A4[1] - MARGIN + 12
        self.page.draw_line((MARGIN, y - 12), (A4[0] - MARGIN, y - 12), color=LINE, width=0.4)
        self.text(MARGIN, y, self.content.disclaimer, 7, color=GREY)
        self.text(A4[0] - MARGIN - 40, y, f"Sayfa {self.page_no}", 7, color=GREY)

    def ensure(self, height: float) -> None:
        if self.y + height > A4[1] - MARGIN - 18:
            self.new_page()

    # -- primitives
    def width(self, s: str, size: float, bold: bool = False) -> float:
        return (self.font_b if bold else self.font_r).text_length(s, fontsize=size)

    def text(self, x: float, y: float, s: str, size: float = 9, *, bold: bool = False, color=(0, 0, 0)) -> None:
        assert self.page is not None
        self.page.insert_text((x, y), s, fontname="trb" if bold else "tr", fontsize=size, color=color)

    def fit(self, s: str, max_w: float, size: float, bold: bool = False) -> str:
        if self.width(s, size, bold) <= max_w:
            return s
        while s and self.width(s + "…", size, bold) > max_w:
            s = s[:-1]
        return s + "…"

    def wrap(self, s: str, max_w: float, size: float, bold: bool = False) -> list[str]:
        lines: list[str] = []
        for para in s.splitlines() or [""]:
            words, line = para.split(), ""
            for word in words:
                cand = f"{line} {word}".strip()
                if self.width(cand, size, bold) <= max_w or not line:
                    line = cand
                else:
                    lines.append(line)
                    line = word
            lines.append(line)
        return lines

    def rect(self, x0: float, y0: float, x1: float, y1: float, *, fill=None, color=LINE, width: float = 0.5) -> None:
        assert self.page is not None
        self.page.draw_rect(pymupdf.Rect(x0, y0, x1, y1), color=color, fill=fill, width=width)

    # -- blocks
    def header(self) -> None:
        c = self.content
        self.rect(MARGIN, self.y, A4[0] - MARGIN, self.y + 46, fill=HEAD_FILL, color=LINE)
        tw = self.width(c.title, 14, True)
        self.text((A4[0] - tw) / 2, self.y + 19, c.title, 14, bold=True)
        sub = f"{c.firm}   •   Rapor No: {c.report_no}   •   Tarih: {c.date_text}"
        sw = self.width(sub, 8.5)
        self.text((A4[0] - sw) / 2, self.y + 36, sub, 8.5, color=(0.2, 0.2, 0.2))
        self.y += 58

    def section(self, title: str, x: float = MARGIN, w: float | None = None) -> None:
        w = w if w is not None else A4[0] - 2 * MARGIN
        self.ensure(30)
        self.text(x, self.y + 10, upper_tr(title), 9.5, bold=True, color=(0.1, 0.2, 0.3))
        assert self.page is not None
        self.page.draw_line((x, self.y + 13), (x + w, self.y + 13), color=(0.1, 0.2, 0.3), width=0.8)
        self.y += 20

    def table(self, x: float, widths: list[float], header: list[str] | None, rows: list[list[str]],
              *, size: float = 8.5, row_h: float = 13.0, fills: list[tuple | None] | None = None) -> None:
        total = sum(widths)
        if header:
            self.ensure(row_h * 2)
            self.rect(x, self.y, x + total, self.y + row_h, fill=HEAD_FILL)
            cx = x
            for w, h in zip(widths, header):
                self.text(cx + 3, self.y + row_h - 3.6, self.fit(h, w - 5, size, True), size, bold=True)
                cx += w
            self.y += row_h
        for i, row in enumerate(rows):
            self.ensure(row_h)
            fill = fills[i] if fills and i < len(fills) else None
            self.rect(x, self.y, x + total, self.y + row_h, fill=fill)
            cx = x
            for k, (w, cell) in enumerate(zip(widths, row)):
                self.text(cx + 3, self.y + row_h - 3.6, self.fit(cell, w - 5, size), size)
                cx += w
                if k < len(widths) - 1:
                    assert self.page is not None
                    self.page.draw_line((cx, self.y), (cx, self.y + row_h), color=LINE, width=0.3)
            self.y += row_h
        self.y += 6

    def kv_table(self, x: float, w: float, pairs: list[tuple[str, str]], *, cols: int = 2, size: float = 8.5) -> None:
        col_w = w / cols
        rows = [pairs[i : i + cols] for i in range(0, len(pairs), cols)]
        for row in rows:
            self.ensure(14)
            for j, (k, v) in enumerate(row):
                cx = x + j * col_w
                self.rect(cx, self.y, cx + col_w, self.y + 14)
                self.text(cx + 3, self.y + 10, k + ":", size, bold=True)
                self.text(cx + 3 + min(70, col_w * 0.38), self.y + 10, self.fit(v, col_w * 0.6 - 6, size), size)
            self.y += 14
        self.y += 6

    def paragraph(self, x: float, w: float, s: str, size: float = 8.5) -> None:
        for line in self.wrap(s, w, size):
            self.ensure(12)
            self.text(x, self.y + 9, line, size)
            self.y += 11.5
        self.y += 4

    def bullet_list(self, x: float, w: float, items: list[str], size: float = 8.5) -> None:
        for item in items:
            lines = self.wrap(item, w - 10, size)
            for k, line in enumerate(lines):
                self.ensure(12)
                self.text(x, self.y + 9, "•" if k == 0 else " ", size)
                self.text(x + 9, self.y + 9, line, size)
                self.y += 11.5
        self.y += 4


# --------------------------------------------------------------------------- shared rows


def part_rows(c: ReportContent) -> tuple[list[list[str]], list[tuple | None]]:
    rows, fills = [], []
    for _, label, status in c.parts:
        cells = [label] + ["X" if status == s else "" for s in TABLE_STATUSES]
        cells.append("" if status in TABLE_STATUSES else STATUS_LABEL[status])
        rows.append(cells)
        fills.append(None if status == "orijinal" else STATUS_FILL.get(status))
    return rows, fills


def micron_pairs(c: ReportContent) -> list[list[str]]:
    items = [(label, f"{um} µm") for _, label, um in c.microns]
    half = (len(items) + 1) // 2
    left, right = items[:half], items[half:]
    rows = []
    for i in range(half):
        l_label, l_val = left[i]
        r_label, r_val = right[i] if i < len(right) else ("", "")
        rows.append([l_label, l_val, r_label, r_val])
    return rows


def render_table(canvas: Canvas) -> None:
    c = canvas.content
    full = A4[0] - 2 * MARGIN
    canvas.header()
    canvas.section("Araç bilgileri")
    canvas.kv_table(MARGIN, full, c.vehicle)
    canvas.section("Kaporta - parça durumu")
    rows, fills = part_rows(c)
    canvas.table(MARGIN, [170, 62, 72, 62, 62, full - 428], ["Parça", "Orijinal", "Lokal Boyalı", "Boyalı",
                 "Değişen", "Diğer / Not"], rows, fills=fills)
    canvas.section("Boya kalınlığı ölçümü (µm)")
    canvas.table(MARGIN, [165, 96, 165, full - 426], ["Parça", "Ölçüm", "Parça", "Ölçüm"], micron_pairs(c))
    canvas.section("Şasi / yapısal kontroller")
    canvas.table(MARGIN, [150, full - 150], None, [[k, v] for k, v in c.structural])
    canvas.section("OBD arıza kodları")
    canvas.bullet_list(MARGIN, full, c.obd)
    if c.tyres:
        canvas.section("Lastik diş derinliği")
        canvas.table(MARGIN, [full / 4] * 4, [k for k, _ in c.tyres], [[v for _, v in c.tyres]])
    if c.tramer:
        canvas.section("Hasar kaydı (SBM / PARCA)")
        canvas.bullet_list(MARGIN, full, c.tramer)
    canvas.section("Eksper görüşü")
    canvas.paragraph(MARGIN, full, c.comment or "-")


def render_two_column(canvas: Canvas) -> None:
    c = canvas.content
    canvas.header()
    left_x, gap = MARGIN, 14
    col_w = (A4[0] - 2 * MARGIN - gap) / 2
    right_x = left_x + col_w + gap
    top = canvas.y
    canvas.section("Araç bilgileri", left_x, col_w)
    canvas.kv_table(left_x, col_w, c.vehicle, cols=1)
    canvas.section("Yapısal kontroller", left_x, col_w)
    for k, v in c.structural:
        canvas.ensure(24)
        canvas.text(left_x, canvas.y + 9, k + ":", 8.5, bold=True)
        canvas.y += 11
        for line in canvas.wrap(v, col_w - 10, 8.2):
            canvas.text(left_x + 10, canvas.y + 9, line, 8.2,
                        color=(0.6, 0.05, 0.05) if v.startswith("İŞLEMLİ") else (0, 0, 0))
            canvas.y += 10.5
        canvas.y += 2
    canvas.section("OBD", left_x, col_w)
    canvas.bullet_list(left_x, col_w, c.obd)
    if c.tyres:
        canvas.section("Lastikler", left_x, col_w)
        canvas.table(left_x, [col_w / 2, col_w / 2], None, [[k, v] for k, v in c.tyres])
    if c.tramer:
        canvas.section("Hasar kaydı", left_x, col_w)
        canvas.bullet_list(left_x, col_w, c.tramer)
    left_bottom = canvas.y
    canvas.y = top
    canvas.section("Parça durumu", right_x, col_w)
    rows = [[label, STATUS_LABEL[status]] for _, label, status in c.parts]
    fills = [None if s == "orijinal" else STATUS_FILL.get(s) for _, _, s in c.parts]
    canvas.table(right_x, [col_w * 0.62, col_w * 0.38], ["Parça", "Durum"], rows, fills=fills)
    canvas.section("Boya kalınlığı (µm)", right_x, col_w)
    canvas.table(right_x, [col_w * 0.62, col_w * 0.38], ["Parça", "µm"], [[label, str(um)] for _, label, um in c.microns])
    canvas.y = max(canvas.y, left_bottom)
    canvas.section("Eksper görüşü")
    canvas.paragraph(MARGIN, A4[0] - 2 * MARGIN, c.comment or "-")


GRID = (  # (part, col, row, col_span, row_span) on a 3 x 6 grid, front at the top
    ("front_bumper", 0, 0, 3, 1),
    ("front_left_fender", 0, 1, 1, 1), ("hood", 1, 1, 1, 1), ("front_right_fender", 2, 1, 1, 1),
    ("front_left_door", 0, 2, 1, 1), ("roof", 1, 2, 1, 2), ("front_right_door", 2, 2, 1, 1),
    ("rear_left_door", 0, 3, 1, 1), ("rear_right_door", 2, 3, 1, 1),
    ("rear_left_fender", 0, 4, 1, 1), ("trunk_lid", 1, 4, 1, 1), ("rear_right_fender", 2, 4, 1, 1),
    ("rear_bumper", 0, 5, 3, 1),
)


def render_grid(canvas: Canvas) -> None:
    c = canvas.content
    full = A4[0] - 2 * MARGIN
    canvas.header()
    canvas.section("Araç bilgileri")
    canvas.kv_table(MARGIN, full, c.vehicle, cols=3, size=8)
    canvas.section("Kaporta şeması (üstten görünüş, ön yukarıda)")
    status, microns = c.status_of, c.micron_of
    labels = {p: label for p, label, _ in c.parts}
    cell_w, cell_h = 150.0, 50.0
    x0 = (A4[0] - 3 * cell_w) / 2
    y0 = canvas.y
    canvas.ensure(6 * cell_h + 10)
    for part, col, row, cs, rs in GRID:
        st = status.get(part, "belirtilmemis")
        bx0, by0 = x0 + col * cell_w + 3, y0 + row * cell_h + 3
        bx1, by1 = bx0 + cs * cell_w - 6, by0 + rs * cell_h - 6
        canvas.rect(bx0, by0, bx1, by1, fill=STATUS_FILL.get(st), color=(0.3, 0.3, 0.3), width=0.8)
        cx = (bx0 + bx1) / 2
        lines = [(labels.get(part, part), 8.5, True), (STATUS_LABEL[st], 8.5, False)]
        if part in microns:
            lines.append((f"{microns[part]} µm", 9, True))
        ty = (by0 + by1) / 2 - 6 * (len(lines) - 1)
        for text, size, bold in lines:
            tw = canvas.width(text, size, bold)
            canvas.text(cx - tw / 2, ty + 3, text, size, bold=bold)
            ty += 12
    canvas.y = y0 + 6 * cell_h + 8
    legend = ["orijinal", "lokal_boyali", "boyali", "degisen", "macunlu"]
    lx = MARGIN
    for st in legend:
        canvas.rect(lx, canvas.y, lx + 10, canvas.y + 10, fill=STATUS_FILL[st])
        canvas.text(lx + 14, canvas.y + 8.5, STATUS_LABEL[st], 8)
        lx += 18 + canvas.width(STATUS_LABEL[st], 8) + 14
    canvas.y += 20
    others = [(label, um) for p, label, um in c.microns if p not in {g[0] for g in GRID}]
    if others:
        canvas.section("Diğer ölçümler (µm)")
        canvas.bullet_list(MARGIN, full, [f"{label}: {um} µm" for label, um in others])
    canvas.section("Şasi / yapısal kontroller")
    canvas.table(MARGIN, [150, full - 150], None, [[k, v] for k, v in c.structural])
    canvas.section("OBD ve lastikler")
    tyre_text = ", ".join(f"{k} {v}" for k, v in c.tyres) or "-"
    canvas.bullet_list(MARGIN, full, [*c.obd, f"Lastik diş derinliği: {tyre_text}"])
    if c.tramer:
        canvas.section("Hasar kaydı (SBM / PARCA)")
        canvas.bullet_list(MARGIN, full, c.tramer)
    canvas.section("Eksper görüşü")
    canvas.paragraph(MARGIN, full, c.comment or "-")


# --------------------------------------------------------------------------- scanned (Pillow)


def _scanned_image(c: ReportContent, fonts: Fonts, *, seed: int) -> Image.Image:
    """Draw the report at 150 dpi, then rotate, blur and add noise like a phone/flatbed scan."""
    w, h = 1240, 1754
    img = Image.new("L", (w, h), 252)
    d = ImageDraw.Draw(img)
    f = lambda size, bold=False: ImageFont.truetype(str(fonts.bold if bold else fonts.regular), size)  # noqa: E731
    m, y = 80, 70
    d.rectangle([m, y, w - m, y + 90], outline=60, width=2)
    title_font = f(32, True)
    tw = d.textlength(c.title, font=title_font)
    d.text(((w - tw) / 2, y + 12), c.title, font=title_font, fill=20)
    sub = f"{c.firm}  |  Rapor No: {c.report_no}  |  Tarih: {c.date_text}"
    sf = f(19)
    d.text(((w - d.textlength(sub, font=sf)) / 2, y + 56), sub, font=sf, fill=40)
    y += 115

    def section(title: str) -> None:
        nonlocal y
        d.text((m, y), upper_tr(title), font=f(21, True), fill=20)
        d.line([m, y + 28, w - m, y + 28], fill=40, width=2)
        y += 40

    def row(cells: list[str], widths: list[int], *, bold: bool = False, height: int = 30) -> None:
        nonlocal y
        x = m
        font = f(18, bold)
        for cell, cw in zip(cells, widths):
            d.rectangle([x, y, x + cw, y + height], outline=90, width=1)
            d.text((x + 6, y + 5), cell, font=font, fill=15)
            x += cw
        y += height

    section("Araç bilgileri")
    half = (w - 2 * m) // 2
    for i in range(0, len(c.vehicle), 2):
        pair = c.vehicle[i : i + 2]
        cells = [f"{k}: {v}" for k, v in pair] + ([""] if len(pair) == 1 else [])
        row(cells, [half, half])
    y += 14
    section("Kaporta - parça durumu")
    widths = [330, 130, 150, 130, 130, w - 2 * m - 870]
    row(["Parça", "Orijinal", "Lokal Boyalı", "Boyalı", "Değişen", "Diğer"], widths, bold=True)
    for _, label, status in c.parts:
        cells = [label] + ["X" if status == s else "" for s in TABLE_STATUSES]
        cells.append("" if status in TABLE_STATUSES else STATUS_LABEL[status])
        row(cells, widths)
    y += 14
    section("Boya kalınlığı (µm)")
    for cells in micron_pairs(c):
        row(cells, [330, 210, 330, w - 2 * m - 870])
    y += 14
    section("Şasi / yapısal kontroller")
    for k, v in c.structural:
        row([k, v], [270, w - 2 * m - 270])
    y += 14
    section("OBD / lastik / hasar kaydı")
    lines = [*c.obd]
    if c.tyres:
        lines.append("Lastik: " + ", ".join(f"{k} {v}" for k, v in c.tyres))
    lines += c.tramer
    for line in lines:
        d.text((m, y), "• " + line, font=f(19), fill=20)
        y += 30
    y += 10
    section("Eksper görüşü")
    words, line = (c.comment or "-").split(), ""
    body = f(19)
    for word in words:
        cand = f"{line} {word}".strip()
        if d.textlength(cand, font=body) > w - 2 * m and line:
            d.text((m, y), line, font=body, fill=20)
            y += 28
            line = word
        else:
            line = cand
    d.text((m, y), line, font=body, fill=20)
    d.text((m, h - 70), c.disclaimer, font=f(15), fill=80)

    rng = random.Random(seed)
    img = img.rotate(1.3, resample=Image.Resampling.BICUBIC, expand=False, fillcolor=238)
    px = img.load()
    for _ in range(9000):  # speckles
        x, yy = rng.randrange(w), rng.randrange(h)
        px[x, yy] = rng.choice((30, 60, 90, 200, 255))
    shade = Image.linear_gradient("L").resize((w, h)).point(lambda v: 255 - v // 14)
    img = Image.composite(img, Image.new("L", (w, h), 225), shade)
    img = img.filter(ImageFilter.GaussianBlur(0.7))
    return img.point(lambda v: min(255, int(v * 0.94 + 10)))


def render_scanned(doc: pymupdf.Document, c: ReportContent, fonts: Fonts) -> None:
    img = _scanned_image(c, fonts, seed=int(c.case_id))
    buf = io.BytesIO()
    img.save(buf, format="PNG", optimize=True)
    page = doc.new_page(width=A4[0], height=A4[1])
    page.insert_image(page.rect, stream=buf.getvalue())


def render_ekspertiz_pdf(content: ReportContent, fonts: Fonts, layout: str, out_path: Path) -> Path:
    doc = pymupdf.open()
    if layout == "scanned":
        render_scanned(doc, content, fonts)
    else:
        canvas = Canvas(doc, fonts, content)
        {"table": render_table, "two_column": render_two_column, "grid": render_grid}[layout](canvas)
        canvas.finish()
        try:
            doc.subset_fonts()  # MuPDF's own subsetter (keeps the PDFs small); optional
        except Exception:  # noqa: BLE001 - full fonts are still valid, just larger
            pass
        data = doc.tobytes(garbage=3, deflate=True)
        doc.close()
        doc = pymupdf.open("pdf", data)
        _fix_to_unicode(doc)
    doc.set_metadata({
        "title": content.title,
        "author": "Kelepir Radar golden set (sentetik)",
        "subject": f"golden case {content.case_id} - {layout}",
        "producer": "PyMuPDF",
    })
    out_path.parent.mkdir(parents=True, exist_ok=True)
    doc.save(str(out_path), garbage=3, deflate=True)
    doc.close()
    return out_path
