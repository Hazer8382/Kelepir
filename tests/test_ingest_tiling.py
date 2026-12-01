"""Scrolling-screenshot tiling (spec 4.1): native width, overlapping tiles <= 1568 px tall."""

from __future__ import annotations

from pathlib import Path

import pytest
from PIL import Image

from kelepir.ingest.tiling import MAX_TILE_HEIGHT, image_size, needs_tiling, tile_image, tile_offsets


def _size(path: Path) -> tuple[int, int]:
    with Image.open(path) as image:
        return image.size


def _gradient(path: Path, width: int, height: int, *, mode: str = "RGB", fmt: str = "PNG",
              exif_orientation: int | None = None) -> Path:
    """Image whose row y has a distinct colour (so overlaps can be compared pixel by pixel)."""
    image = Image.new("RGB", (width, height))
    pixels = image.load()
    for y in range(height):
        colour = (y % 256, (y // 256) % 256, (y * 7) % 256)
        for x in range(0, width, max(1, width // 8)):
            pixels[x, y] = colour
    if mode != "RGB":
        image = image.convert(mode)
    kwargs = {}
    if exif_orientation is not None:
        exif = Image.Exif()
        exif[0x0112] = exif_orientation
        kwargs["exif"] = exif
    image.save(path, format=fmt, **kwargs)
    return path


@pytest.mark.parametrize(
    ("height", "max_height", "overlap", "expected"),
    [
        (4000, 1568, 120, [0, 1448, 2432]),
        (1568, 1568, 120, [0]),
        (1000, 1568, 120, [0]),
        (1569, 1568, 120, [0, 1]),
        (3136, 1568, 0, [0, 1568]),
        (3000, 1000, 100, [0, 900, 1800, 2000]),
    ],
)
def test_tile_offsets(height: int, max_height: int, overlap: int, expected: list[int]) -> None:
    tops = tile_offsets(height, max_height, overlap)
    assert tops == expected
    assert tops[-1] + min(max_height, height) == height  # last tile reaches the bottom
    for a, b in zip(tops, tops[1:]):
        assert b - a <= max_height - overlap  # adjacent tiles overlap by >= overlap


@pytest.mark.parametrize(("max_height", "overlap"), [(0, 0), (100, 100), (100, -1)])
def test_tile_offsets_rejects_bad_parameters(max_height: int, overlap: int) -> None:
    with pytest.raises(ValueError):
        tile_offsets(500, max_height, overlap)


def test_tall_screenshot_is_split_at_native_width(tmp_path: Path) -> None:
    src = _gradient(tmp_path / "uzun.png", 360, 4000)
    assert needs_tiling(src)
    tiles = tile_image(src, tmp_path / "out")
    assert [t.name for t in tiles] == ["uzun_parca01.png", "uzun_parca02.png", "uzun_parca03.png"]
    sizes = [_size(t) for t in tiles]
    assert all(w == 360 and h == MAX_TILE_HEIGHT for w, h in sizes)
    with Image.open(src) as original, Image.open(tiles[1]) as second:
        # tile 2 starts at y=1448: its first row equals row 1448 of the original
        assert second.getpixel((0, 0)) == original.getpixel((0, 1448))
        assert second.getpixel((0, 119)) == original.getpixel((0, 1567))
    with Image.open(src) as original, Image.open(tiles[2]) as last:
        assert last.getpixel((0, MAX_TILE_HEIGHT - 1)) == original.getpixel((0, 3999))


def test_small_image_is_copied_unchanged(tmp_path: Path) -> None:
    src = _gradient(tmp_path / "kisa.jpg", 400, 900, fmt="JPEG")
    assert not needs_tiling(src)
    tiles = tile_image(src, tmp_path / "out")
    assert len(tiles) == 1
    assert tiles[0].read_bytes() == src.read_bytes()


def test_custom_height_and_overlap(tmp_path: Path) -> None:
    src = _gradient(tmp_path / "a.png", 100, 2500)
    tiles = tile_image(src, tmp_path / "out", max_height=1000, overlap=50)
    assert [_size(t)[1] for t in tiles] == [1000, 1000, 1000]


def test_exif_rotation_is_applied_before_slicing(tmp_path: Path) -> None:
    # Stored 2000x900, orientation 6 (rotate 90°) -> displayed 900x2000 (portrait, needs tiles).
    src = _gradient(tmp_path / "foto.jpg", 2000, 900, fmt="JPEG", exif_orientation=6)
    assert image_size(src) == (900, 2000)
    assert needs_tiling(src)
    tiles = tile_image(src, tmp_path / "out")
    assert len(tiles) == 2
    assert all(_size(t) == (900, MAX_TILE_HEIGHT) for t in tiles)


def test_cmyk_input_is_written_as_png(tmp_path: Path) -> None:
    src = _gradient(tmp_path / "cmyk.jpg", 200, 2000, mode="CMYK", fmt="JPEG")
    tiles = tile_image(src, tmp_path / "out")
    assert len(tiles) == 2
    with Image.open(tiles[0]) as tile:
        assert tile.format == "PNG" and tile.mode == "RGB"


def test_name_clashes_get_unique_names(tmp_path: Path) -> None:
    src = _gradient(tmp_path / "a.png", 50, 400)
    first = tile_image(src, tmp_path / "out")
    second = tile_image(src, tmp_path / "out")
    assert first[0].name == "a.png" and second[0].name == "a-2.png"
