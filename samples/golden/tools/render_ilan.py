"""Render a generic, unbranded listing screenshot (PNG) from :class:`ListingContent` with Pillow.

Neutral slate/teal palette and a made-up header ("örnek ilan sitesi"), so it never imitates a
real marketplace. Labels follow the common Turkish listing table (Marka / Seri / Model ... - note
the sahibinden-style trap: "Seri" = model family, "Model" = version). Emojis in the description
are drawn with the OS emoji font when available, otherwise dropped.
"""

from __future__ import annotations

from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

from artifact_content import STATUS_LABEL, Fonts, ListingContent, part_label

WIDTH = 1100
PAD = 24
SLATE = (47, 62, 70)
TEAL = (0, 105, 92)
INK = (33, 33, 33)
MUTED = (110, 110, 110)
ROW_ALT = (245, 246, 247)
BORDER = (215, 218, 222)
DAMAGE_FILL = {
    "orijinal": (236, 238, 240),
    "lokal_boyali": (255, 229, 150),
    "boyali": (255, 190, 120),
    "degisen": (238, 128, 128),
    "sokulup_takilmis": (180, 210, 245),
    "belirtilmemis": (255, 255, 255),
}
MINI_GRID = (  # (part, col, row, col_span, row_span), front at the top
    ("front_bumper", 0, 0, 3, 1),
    ("front_left_fender", 0, 1, 1, 1), ("hood", 1, 1, 1, 1), ("front_right_fender", 2, 1, 1, 1),
    ("front_left_door", 0, 2, 1, 1), ("roof", 1, 2, 1, 2), ("front_right_door", 2, 2, 1, 1),
    ("rear_left_door", 0, 3, 1, 1), ("rear_right_door", 2, 3, 1, 1),
    ("rear_left_fender", 0, 4, 1, 1), ("trunk_lid", 1, 4, 1, 1), ("rear_right_fender", 2, 4, 1, 1),
    ("rear_bumper", 0, 5, 3, 1),
)


def _is_emoji(ch: str) -> bool:
    cp = ord(ch)
    return 0x1F000 <= cp <= 0x1FAFF or 0x2600 <= cp <= 0x27BF or cp in (0x203C, 0x2049, 0x2B50, 0x2B55)


def _runs(text: str) -> list[tuple[str, bool]]:
    runs: list[tuple[str, bool]] = []
    for ch in text:
        if ch in ("️", "‍"):
            continue
        emoji = _is_emoji(ch)
        if runs and runs[-1][1] == emoji:
            runs[-1] = (runs[-1][0] + ch, emoji)
        else:
            runs.append((ch, emoji))
    return runs


class Painter:
    def __init__(self, fonts: Fonts) -> None:
        self.fonts = fonts
        self.img = Image.new("RGB", (WIDTH, 4200), "white")
        self.d = ImageDraw.Draw(self.img)
        self._cache: dict[tuple[str, int], ImageFont.FreeTypeFont] = {}

    def font(self, size: int, bold: bool = False) -> ImageFont.FreeTypeFont:
        path = self.fonts.ui_bold if bold else self.fonts.ui
        key = (str(path), size)
        if key not in self._cache:
            self._cache[key] = ImageFont.truetype(str(path), size)
        return self._cache[key]

    def emoji_font(self, size: int) -> ImageFont.FreeTypeFont | None:
        if self.fonts.emoji is None:
            return None
        key = (str(self.fonts.emoji), size)
        if key not in self._cache:
            try:
                self._cache[key] = ImageFont.truetype(str(self.fonts.emoji), size)
            except OSError:
                return None
        return self._cache[key]

    def length(self, text: str, size: int, bold: bool = False) -> float:
        total = 0.0
        efont = self.emoji_font(size)
        for run, emoji in _runs(text):
            if emoji:
                if efont is not None:
                    total += self.d.textlength(run, font=efont)
            else:
                total += self.d.textlength(run, font=self.font(size, bold))
        return total

    def text(self, x: float, y: float, text: str, size: int, *, bold: bool = False, fill=INK) -> None:
        efont = self.emoji_font(size)
        for run, emoji in _runs(text):
            if emoji:
                if efont is None:
                    continue
                self.d.text((x, y + 1), run, font=efont, embedded_color=True)
                x += self.d.textlength(run, font=efont)
            else:
                font = self.font(size, bold)
                self.d.text((x, y), run, font=font, fill=fill)
                x += self.d.textlength(run, font=font)

    def wrap(self, text: str, size: int, max_w: float, bold: bool = False) -> list[str]:
        lines: list[str] = []
        for para in text.splitlines():
            words, line = para.split(), ""
            for word in words:
                cand = f"{line} {word}".strip()
                if self.length(cand, size, bold) <= max_w or not line:
                    line = cand
                else:
                    lines.append(line)
                    line = word
            lines.append(line)
        return lines


def render_listing_png(content: ListingContent, fonts: Fonts, out_path: Path) -> Path:
    p = Painter(fonts)
    d = p.d
    # header bar (generic, made-up name)
    d.rectangle([0, 0, WIDTH, 56], fill=SLATE)
    p.text(PAD, 14, "örnek ilan sitesi", 22, bold=True, fill=(255, 255, 255))
    p.text(WIDTH - PAD - p.length("sentetik ekran görüntüsü", 15), 20, "sentetik ekran görüntüsü", 15,
           fill=(210, 220, 225))
    y = 70
    p.text(PAD, y, content.breadcrumb, 15, fill=MUTED)
    y += 30
    for line in p.wrap(content.title, 26, WIDTH - 2 * PAD, bold=True):
        p.text(PAD, y, line, 26, bold=True)
        y += 36
    y += 8
    top = y
    # photo placeholder
    d.rectangle([PAD, top, PAD + 520, top + 390], fill=(228, 231, 234), outline=BORDER)
    label = "FOTOĞRAF (sentetik)"
    p.text(PAD + 260 - p.length(label, 20, True) / 2, top + 182, label, 20, bold=True, fill=MUTED)
    # right column: price, location, info rows
    rx = PAD + 520 + 24
    rw = WIDTH - PAD - rx
    p.text(rx, top, content.price, 32, bold=True, fill=TEAL)
    p.text(rx, top + 46, content.location, 17, fill=MUTED)
    ry = top + 80
    row_h = 31
    for i, (key, value) in enumerate(content.rows):
        if i % 2 == 0:
            d.rectangle([rx, ry, rx + rw, ry + row_h], fill=ROW_ALT)
        d.line([rx, ry + row_h, rx + rw, ry + row_h], fill=BORDER)
        p.text(rx + 8, ry + 6, key, 16, bold=True)
        value_x = rx + 190
        shown = value
        while shown and p.length(shown, 16) > rw - 200:
            shown = shown[:-2] + "…"
        p.text(value_x, ry + 6, shown, 16, fill=TEAL if key == "Ağır Hasar Kayıtlı" else INK)
        ry += row_h
    y = max(top + 390, ry) + 28
    # description
    p.text(PAD, y, "Açıklama", 21, bold=True)
    y += 34
    d.line([PAD, y - 4, WIDTH - PAD, y - 4], fill=BORDER)
    for line in p.wrap(content.description, 17, WIDTH - 2 * PAD):
        p.text(PAD, y, line, 17)
        y += 27
    y += 20
    # paint/replaced block: mini diagram + grouped lists
    p.text(PAD, y, "Boya, Değişen ve Hasar Bilgisi", 21, bold=True)
    y += 34
    d.line([PAD, y - 4, WIDTH - PAD, y - 4], fill=BORDER)
    cell_w, cell_h = 112, 44
    gx, gy = PAD, y + 4
    for part, col, row, cs, rs in MINI_GRID:
        status = content.damage_status.get(part, "belirtilmemis")
        x0, y0 = gx + col * cell_w + 2, gy + row * cell_h + 2
        x1, y1 = x0 + cs * cell_w - 4, y0 + rs * cell_h - 4
        d.rectangle([x0, y0, x1, y1], fill=DAMAGE_FILL.get(status, (255, 255, 255)), outline=(120, 120, 120))
        name = part_label(part).replace("Sol ", "Sol ").replace("Sağ ", "Sağ ")
        size = 12
        while p.length(name, size) > (x1 - x0 - 6) and size > 9:
            size -= 1
        p.text((x0 + x1) / 2 - p.length(name, size) / 2, (y0 + y1) / 2 - 9, name, size)
    lx = gx + 3 * cell_w + 30
    ly = y + 4
    for status_label, names in content.damage_groups:
        key = next((k for k, v in STATUS_LABEL.items() if v == status_label), "orijinal")
        d.rectangle([lx, ly + 4, lx + 16, ly + 20], fill=DAMAGE_FILL.get(key, (255, 255, 255)), outline=(120, 120, 120))
        p.text(lx + 24, ly, status_label, 17, bold=True)
        ly += 26
        for line in p.wrap(", ".join(names), 16, WIDTH - PAD - lx - 24):
            p.text(lx + 24, ly, line, 16)
            ly += 24
        ly += 10
    y = max(gy + 6 * cell_h, ly) + 26
    p.text(PAD, y, "Sentetik test görüntüsüdür; gerçek bir ilana, satıcıya veya siteye ait değildir.", 13, fill=MUTED)
    y += 30
    out_path.parent.mkdir(parents=True, exist_ok=True)
    p.img.crop((0, 0, WIDTH, y)).save(out_path, format="PNG", optimize=True)
    return out_path


__all__ = ["render_listing_png"]
