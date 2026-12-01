"""Scrolling screenshot tiling (spec 4.1). Owner: F (inputs).

Slice at native width into overlapping tiles <= 1568 px tall (Pillow). CPU work: call via
``asyncio.to_thread``. Tiles are full-height except when the image itself is shorter; the last
tile is aligned to the bottom edge, so every adjacent pair overlaps by at least ``overlap`` px.
"""

from __future__ import annotations

import shutil
from pathlib import Path

from PIL import Image, ImageOps

MAX_TILE_HEIGHT = 1568
DEFAULT_OVERLAP = 120
_EXIF_ORIENTATION = 0x0112
_PNG_SAFE_MODES = frozenset({"1", "L", "LA", "I", "I;16", "P", "RGB", "RGBA"})


def tile_offsets(height: int, max_height: int = MAX_TILE_HEIGHT, overlap: int = DEFAULT_OVERLAP) -> list[int]:
    """Top offsets of the tiles for an image of ``height`` px (pure; used by :func:`tile_image`).

    >>> tile_offsets(4000, 1568, 120)
    [0, 1448, 2432]
    """
    if max_height <= 0:
        raise ValueError("max_height must be positive")
    if not 0 <= overlap < max_height:
        raise ValueError("overlap must be >= 0 and smaller than max_height")
    if height <= max_height:
        return [0]
    step = max_height - overlap
    tops = list(range(0, height - max_height + 1, step))
    if tops[-1] + max_height < height:
        tops.append(height - max_height)
    return tops


def _oriented_size(image: Image.Image) -> tuple[int, int]:
    """Displayed (width, height): EXIF orientations 5-8 swap the axes."""
    width, height = image.size
    try:
        orientation = image.getexif().get(_EXIF_ORIENTATION, 1)
    except Exception:  # noqa: BLE001 - broken EXIF must not stop intake
        orientation = 1
    if orientation in (5, 6, 7, 8):
        return height, width
    return width, height


def image_size(path: Path) -> tuple[int, int]:
    """Displayed size of an image file (reads the header only)."""
    with Image.open(path) as image:
        return _oriented_size(image)


def needs_tiling(path: Path, *, max_height: int = MAX_TILE_HEIGHT) -> bool:
    """True if the image is taller than ``max_height``."""
    return image_size(path)[1] > max_height


def unique_path(path: Path) -> Path:
    """``path`` or ``stem-2.ext``, ``stem-3.ext``... when it already exists."""
    if not path.exists():
        return path
    counter = 2
    while True:
        candidate = path.with_name(f"{path.stem}-{counter}{path.suffix}")
        if not candidate.exists():
            return candidate
        counter += 1


def _png_ready(image: Image.Image) -> Image.Image:
    if image.mode in _PNG_SAFE_MODES:
        return image
    if image.mode in ("PA", "RGBa", "La"):
        return image.convert("RGBA")
    return image.convert("RGB")


def tile_image(
    path: Path,
    out_dir: Path,
    *,
    max_height: int = MAX_TILE_HEIGHT,
    overlap: int = DEFAULT_OVERLAP,
) -> list[Path]:
    """Write overlapping tiles (native width, PNG) and return their paths in order.

    An image that fits is returned as a single-element list (copied unchanged). EXIF rotation is
    applied before slicing so tiles follow the displayed orientation.
    """
    tile_offsets(max_height + 1, max_height, overlap)  # validates the parameters
    path = Path(path)
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    with Image.open(path) as source:
        if _oriented_size(source)[1] <= max_height:
            target = unique_path(out_dir / path.name)
            shutil.copy2(path, target)
            return [target]
        upright = ImageOps.exif_transpose(source)
        frame = _png_ready(upright)
        width, height = frame.size
        tiles: list[Path] = []
        for index, top in enumerate(tile_offsets(height, max_height, overlap), start=1):
            box = (0, top, width, min(top + max_height, height))
            target = unique_path(out_dir / f"{path.stem}_parca{index:02d}.png")
            frame.crop(box).save(target, format="PNG")
            tiles.append(target)
        return tiles
