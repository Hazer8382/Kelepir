"""Listing photos (user request 2026-11-30: photos and the listing link are captured and shown).
Owner: INTEGRATION.

- Corporate listings that pass F1-F4: the main photo and up to 3 more are downloaded from the
  URLs the source stored in ``listing.extra['photos']`` (older rows: ``photo_urls``), only from
  that source's own hosts (``allowed_domains``, ``extra_document_hosts`` and an optional
  ``photo_hosts`` class attribute) through the guarded client of :mod:`kelepir.net.http`
  (per-host pacing, never sahibinden/arabam/shbdn). A bot-challenge answer stops the downloads
  and starts the source's 24 h back-off, exactly like a crawl (:mod:`kelepir.sources.blocking`).
- Extension captures: the ``foto-NN.*`` files (meta kind ``photo``) are the car's own photos and
  get the same role. Marketplace photos only ever come as files from the extension.

Stored as ``data/foto/<listing_id>/NN.jpg`` (at most 1280 px, re-encoded JPEG: EXIF/GPS and
other metadata are dropped) plus a thumbnail ``NN_k.jpg`` (at most 480 px). Attachments: kind
``photo`` (full size) and ``photo_thumb`` (thumbnail), paths relative to the data folder. ``01``
is the main photo (gallery order). Pillow work runs in a worker thread (``asyncio.to_thread``).
"""

from __future__ import annotations

import io
import logging
import os
import re
from collections.abc import Iterable, Mapping
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import httpx
from PIL import Image, ImageOps, ImageStat, UnidentifiedImageError

from kelepir.net.http import ForbiddenDomainError, check_url, normalize_host
from kelepir.sources.blocking import BLOCK_STATUSES, SourceBlockedError, detect_block
from kelepir.sources.photos import is_car_photo

log = logging.getLogger(__name__)

PHOTO_SUBDIR = "foto"
ATT_PHOTO = "photo"
ATT_PHOTO_THUMB = "photo_thumb"
THUMB_SUFFIX = "_k"
MAX_CORPORATE_PHOTOS = 4  # the main photo and up to 3 more
MAX_CAPTURE_PHOTOS = 8  # extension default 'İlan fotoğraflarını al' count
# Round 5: the AI looks at the car's own photos (the Gözcü captures up to 6) and at the page
# screenshots of a Gözcü detail capture (extension 1.3.2: foto-91 top of the page with the price box,
# foto-92 the damage section), always, in front of the gallery photos.
MAX_ANALYZE_PHOTOS = 6
PAGE_SHOT_MIN_INDEX = 91  # foto-91 ... foto-99: page screenshots, not gallery photos (extension gozcu-plan.js)
TOP_SHOT_INDEX = 91  # meta.json files[].screenshot "top": title, price box, info table
DAMAGE_SHOT_INDEX = 92  # meta.json files[].screenshot "damage": the damage section
# extension 1.6: foto-93 the ekspertiz part of the page (screenshot "ekspertiz"), foto-94 ... foto-96
# pictures of the listing's own ekspertiz report the page showed or linked (files[].report_image).
EKSPERTIZ_SHOT_INDEX = 93
REPORT_IMAGE_INDICES = (94, 95, 96)
MAX_LISTING_PHOTOS = 16
FULL_MAX_SIDE = 1280
THUMB_MAX_SIDE = 480
MIN_PHOTO_SIDE = 160  # smaller pictures are icons/logos, never car photos
# Gözcü row photo (the result-page thumbnail of a row, extension 1.2 'foto-<id>'): stored as photo
# 99 so a later capture of the listing page (foto-NN -> 01, 02 ...) becomes the main photo; result
# thumbnails can be as small as 120x90, and the extension already picked the row's car picture.
ROW_PHOTO_INDEX = 99
ROW_PHOTO_MIN_SIDE = 80
FULL_QUALITY = 85
THUMB_QUALITY = 78
MAX_PHOTO_BYTES = 12 * 1024 * 1024
SNIFF_BYTES = 64 * 1024
PHOTO_TIMEOUT_S = 30.0

_NAME_RE = re.compile(r"^(\d{2,3})\.jpg$", re.IGNORECASE)
# Extension capture photo files ('foto-01.jpg'; intake copies them as '<NN>_foto-01.jpg').
_CAPTURE_PHOTO_RE = re.compile(r"(?:^|[_\s-])foto-\d{1,3}(?:-\d+)?$", re.IGNORECASE)


# --------------------------------------------------------------------------- pure helpers


def photo_urls(extra: Mapping[str, Any], *, limit: int | None = None) -> list[str]:
    """Photo URLs a corporate source stored (``photos``, else the older ``photo_urls``), in
    gallery order, de-duplicated; entries may be strings or ``{"url": ...}`` mappings.

    Non-car pictures (``sources.photos.is_car_photo``: logos, placeholders, body-type silhouettes)
    are left out again here, so a listing stored before a filter fix never downloads one."""
    raw: Any = extra.get("photos")
    if not raw:
        raw = extra.get("photo_urls")
    items = raw if isinstance(raw, (list, tuple)) else []
    out: list[str] = []
    for item in items:
        url = item if isinstance(item, str) else None
        if isinstance(item, Mapping):
            value = item.get("url") or item.get("src")
            url = value if isinstance(value, str) else None
        if not url:
            continue
        url = url.strip()
        if url.startswith("//"):
            url = "https:" + url
        if url.lower().startswith(("http://", "https://")) and url not in out and is_car_photo(url):
            out.append(url)
    return out[:limit] if limit is not None else out


def photo_name(index: int) -> str:
    return f"{int(index):02d}.jpg"


def thumb_name(index: int) -> str:
    return f"{int(index):02d}{THUMB_SUFFIX}.jpg"


def thumbnail_path(photo: Path) -> Path:
    """``foto/12/01.jpg`` -> ``foto/12/01_k.jpg`` (the naming convention the panel relies on)."""
    photo = Path(photo)
    return photo.with_name(f"{photo.stem}{THUMB_SUFFIX}.jpg")


def photo_index(path: Path | str) -> int | None:
    """``01.jpg`` -> 1 (thumbnails and other names -> None)."""
    match = _NAME_RE.match(Path(path).name)
    return int(match.group(1)) if match else None


def is_capture_photo(path: Path | str) -> bool:
    """An extension ``foto-NN.*`` file (also as the intake's ``<NN>_foto-NN.*`` copy)."""
    return bool(_CAPTURE_PHOTO_RE.search(Path(path).stem))


_PAGE_SHOT_RE = re.compile(r"(?:^|[_\s-])foto-(\d{1,3})(?:-\d+)?$", re.IGNORECASE)


def is_page_screenshot(path: Path | str) -> bool:
    """A Gözcü page screenshot saved in the photo range (``foto-91`` top of the page with the
    price box, ``foto-92`` the damage section; extension 1.3.2): AI material, never a gallery photo."""
    match = _PAGE_SHOT_RE.search(Path(path).stem)
    return bool(match) and int(match.group(1)) >= PAGE_SHOT_MIN_INDEX


def page_shot_order(path: Path | str) -> tuple[int, int]:
    """Sort key of page screenshots for the AI: the damage section first, then (extension 1.6) the
    ekspertiz part and the listing's own ekspertiz report pictures, then the page top, then any other
    reserved number."""
    match = _PAGE_SHOT_RE.search(Path(path).stem)
    number = int(match.group(1)) if match else 999
    if number == DAMAGE_SHOT_INDEX:
        tier = 0
    elif number == EKSPERTIZ_SHOT_INDEX or number in REPORT_IMAGE_INDICES:
        tier = 1
    elif number == TOP_SHOT_INDEX:
        tier = 2
    else:
        tier = 3
    return tier, number


def _to_rgb(image: Image.Image) -> Image.Image:
    if image.mode in ("RGBA", "LA") or (image.mode == "P" and "transparency" in image.info):
        rgba = image.convert("RGBA")
        canvas = Image.new("RGB", rgba.size, (255, 255, 255))
        canvas.paste(rgba, mask=rgba.getchannel("A"))
        return canvas
    return image.convert("RGB")


def _jpeg(image: Image.Image, side: int, quality: int) -> bytes:
    copy = image.copy()
    copy.thumbnail((side, side), Image.Resampling.LANCZOS)
    buffer = io.BytesIO()
    copy.save(buffer, format="JPEG", quality=quality, optimize=True, progressive=True)
    return buffer.getvalue()


def is_placeholder_image(image: Image.Image) -> bool:
    """A site's 'no photo' placeholder (grey camera / car icon on a flat background, 2026-12-01: the
    same tiny file stood in as the photo of several listings): nearly every pixel within ±24 of one
    grey level, no colour, almost no detail. Real photos measured 0.07-0.44 / sat 27-61 / std 47-85."""
    small = _to_rgb(image).copy()
    small.thumbnail((96, 96))
    grey = small.convert("L")
    hist = grey.histogram()
    total = sum(hist) or 1
    mode = max(range(256), key=lambda i: hist[i])
    near = sum(hist[max(0, mode - 24):mode + 25]) / total
    saturation = ImageStat.Stat(small.convert("HSV")).mean[1]
    spread = ImageStat.Stat(grey).stddev[0]
    return near >= 0.93 and saturation < 6 and spread < 15


def encode_photo(data: bytes, *, full_side: int = FULL_MAX_SIDE, thumb_side: int = THUMB_MAX_SIDE,
                 min_side: int = MIN_PHOTO_SIDE) -> tuple[bytes, bytes]:
    """(full-size JPEG, thumbnail JPEG) of an image (CPU work: call via ``asyncio.to_thread``).

    The orientation is applied and every metadata block (EXIF, GPS, comments) is dropped.
    Raises ``ValueError`` for data that is not a usable photo (not an image, shorter side below
    ``min_side``, a decompression bomb).
    """
    try:
        with Image.open(io.BytesIO(data)) as opened:
            opened.load()
            if min(opened.size) < min_side:
                raise ValueError(f"görsel çok küçük ({opened.size[0]}x{opened.size[1]})")
            image = _to_rgb(ImageOps.exif_transpose(opened))
        if is_placeholder_image(image):
            raise ValueError("boş 'fotoğraf yok' görseli")
    except ValueError:
        raise
    except (UnidentifiedImageError, OSError, Image.DecompressionBombError, SyntaxError) as exc:
        raise ValueError("fotoğraf okunamadı") from exc
    return _jpeg(image, full_side, FULL_QUALITY), _jpeg(image, thumb_side, THUMB_QUALITY)


def _host_matches(host: str, domains: Iterable[str]) -> bool:
    for domain in domains:
        wanted = normalize_host(str(domain))
        if wanted and (host == wanted or host.endswith("." + wanted)):
            return True
    return False


def photo_host_allowed(url: str, source: Any) -> bool:
    """A photo URL may be requested only from the source's own hosts: ``is_allowed_url`` (its
    domains + document hosts, robots ``disallowed_paths`` respected) or its optional
    ``photo_hosts`` (image CDNs the source owner checked). Never a denied marketplace host."""
    parts = urlsplit(url)
    if parts.scheme not in ("http", "https") or not parts.hostname:
        return False
    try:
        check_url(url)
    except ForbiddenDomainError:
        return False
    allowed = getattr(source, "is_allowed_url", None)
    if callable(allowed):
        try:
            if allowed(url, documents=True):
                return True
        except TypeError:  # an older signature without 'documents'
            if allowed(url):
                return True
    extra_hosts = tuple(getattr(source, "photo_hosts", ()) or ())
    return bool(extra_hosts) and _host_matches(normalize_host(parts.hostname), extra_hosts)


# --------------------------------------------------------------------------- network


async def _read_capped(response: httpx.Response, limit: int) -> bytes:
    chunks: list[bytes] = []
    total = 0
    async for chunk in response.aiter_bytes():
        chunks.append(chunk)
        total += len(chunk)
        if total > limit:
            break
    return b"".join(chunks)


async def download_photo(
    client: httpx.AsyncClient,
    url: str,
    *,
    source_name: str,
    max_bytes: int = MAX_PHOTO_BYTES,
    timeout_s: float = PHOTO_TIMEOUT_S,
) -> bytes | None:
    """One photo through the guarded client; None for a missing / non-image / oversized answer.

    Raises :class:`~kelepir.sources.blocking.SourceBlockedError` for a bot challenge (the caller
    records the back-off and stops); ``ForbiddenDomainError`` comes from the client itself.
    """
    async with client.stream("GET", url, timeout=timeout_s) as response:
        status = response.status_code
        ctype = response.headers.get("content-type", "").split(";")[0].strip().lower()
        image_like = ctype.startswith("image/") or ctype in ("", "application/octet-stream", "binary/octet-stream")
        if status in BLOCK_STATUSES or not image_like:
            head = (await _read_capped(response, SNIFF_BYTES))[:SNIFF_BYTES]
            signal = detect_block(status, response.headers, head.decode("utf-8", errors="replace"),
                                  body_size=len(head))
            if signal is not None:
                raise SourceBlockedError(source_name, url, signal)
            return None
        if status != 200:
            return None
        data = await _read_capped(response, max_bytes)
    if not data or len(data) > max_bytes:
        return None
    return data


# --------------------------------------------------------------------------- files


def existing_indices(folder: Path) -> set[int]:
    """Photo numbers already used in a listing's photo folder."""
    try:
        names = [p.name for p in Path(folder).iterdir()]
    except OSError:
        return set()
    return {i for i in (photo_index(n) for n in names) if i is not None}


def _atomic_write(path: Path, data: bytes) -> None:
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_bytes(data)
    os.replace(tmp, path)


def write_photo_files(folder: Path, index: int, full: bytes, thumb: bytes) -> tuple[Path, Path]:
    """Write ``NN.jpg`` and ``NN_k.jpg`` (atomically) and return their paths."""
    folder = Path(folder)
    folder.mkdir(parents=True, exist_ok=True)
    full_path = folder / photo_name(index)
    thumb_path = folder / thumb_name(index)
    _atomic_write(full_path, full)
    _atomic_write(thumb_path, thumb)
    return full_path, thumb_path
