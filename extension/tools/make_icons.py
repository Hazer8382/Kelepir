"""Generate the extension's toolbar icons (16/32/48/128 px PNG) with Pillow.

Design: teal rounded square, white magnifier, small car glyph inside the lens. No third-party
branding. Each size is drawn on a large canvas and downsampled (LANCZOS) for smooth edges; the
small sizes use thicker strokes so the glyph stays readable.

Usage (from the repo root):
    .\\.venv\\Scripts\\python.exe extension\\tools\\make_icons.py
"""

from __future__ import annotations

from pathlib import Path

from PIL import Image, ImageDraw

SIZES = (16, 32, 48, 128)
MASTER = 512
ICON_DIR = Path(__file__).resolve().parents[1] / "icons"

BACKGROUND = (15, 118, 110, 255)  # teal-700
RING = (255, 255, 255, 255)
LENS = (204, 251, 241, 255)  # teal-100
CAR = (19, 78, 74, 255)  # teal-900
WINDOW = (204, 251, 241, 255)


def _draw_car(draw: ImageDraw.ImageDraw, cx: float, cy: float, scale: float, detailed: bool) -> None:
    """Side view of a small sedan centred on (cx, cy); `scale` = car width in px."""
    w = scale
    body_top = cy - 0.02 * w
    body = (cx - 0.5 * w, body_top, cx + 0.5 * w, cy + 0.22 * w)
    draw.rounded_rectangle(body, radius=0.1 * w, fill=CAR)
    cabin = [
        (cx - 0.30 * w, body_top + 1),
        (cx - 0.17 * w, cy - 0.26 * w),
        (cx + 0.17 * w, cy - 0.26 * w),
        (cx + 0.32 * w, body_top + 1),
    ]
    draw.polygon(cabin, fill=CAR)
    if detailed:
        windows = [
            (cx - 0.22 * w, body_top - 0.01 * w),
            (cx - 0.13 * w, cy - 0.19 * w),
            (cx + 0.13 * w, cy - 0.19 * w),
            (cx + 0.23 * w, body_top - 0.01 * w),
        ]
        draw.polygon(windows, fill=WINDOW)
        draw.rectangle((cx - 0.015 * w, cy - 0.20 * w, cx + 0.015 * w, body_top), fill=CAR)
    wheel_r = 0.11 * w
    for wx in (cx - 0.28 * w, cx + 0.28 * w):
        wy = cy + 0.22 * w
        draw.ellipse((wx - wheel_r, wy - wheel_r, wx + wheel_r, wy + wheel_r), fill=CAR)
        if detailed:
            hub = wheel_r * 0.45
            draw.ellipse((wx - hub, wy - hub, wx + hub, wy + hub), fill=WINDOW)


def draw_icon(bold: bool) -> Image.Image:
    """Draw the master icon; `bold` thickens strokes for the 16/32 px versions."""
    img = Image.new("RGBA", (MASTER, MASTER), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)
    draw.rounded_rectangle((0, 0, MASTER - 1, MASTER - 1), radius=int(MASTER * 0.22), fill=BACKGROUND)

    ring_w = 58 if bold else 40
    handle_w = 84 if bold else 64
    cx, cy, r = 222, 222, 150 if bold else 148

    # Handle first, so the ring covers its inner end.
    hx0, hy0, hx1, hy1 = cx + r * 0.62, cy + r * 0.62, 440, 440
    draw.line((hx0, hy0, hx1, hy1), fill=RING, width=handle_w)
    draw.ellipse((hx1 - handle_w / 2, hy1 - handle_w / 2, hx1 + handle_w / 2, hy1 + handle_w / 2), fill=RING)

    draw.ellipse((cx - r, cy - r, cx + r, cy + r), fill=RING)
    inner = r - ring_w
    draw.ellipse((cx - inner, cy - inner, cx + inner, cy + inner), fill=LENS)

    _draw_car(draw, cx, cy + 6, scale=inner * (1.55 if bold else 1.45), detailed=not bold)
    return img


def main() -> None:
    """Write icons/icon{16,32,48,128}.png next to the manifest."""
    ICON_DIR.mkdir(parents=True, exist_ok=True)
    masters = {True: draw_icon(bold=True), False: draw_icon(bold=False)}
    for size in SIZES:
        master = masters[size <= 32]
        icon = master.resize((size, size), Image.Resampling.LANCZOS)
        path = ICON_DIR / f"icon{size}.png"
        icon.save(path, format="PNG", optimize=True)
        print(f"wrote {path} ({size}x{size})")


if __name__ == "__main__":
    main()
