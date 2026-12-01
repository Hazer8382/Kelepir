"""Car photo URLs for corporate listings (``RawListing.extra['photos']``). Owner: F (inputs).

Every adapter collects its candidate URLs in page order (main photo first) and passes them to
:func:`photo_list`, which keeps at most :data:`MAX_PHOTOS` absolute http(s) URLs:

- protocol-relative ('//cdn...') and relative paths are made absolute; a doubled prefix
  ('https://www.otoshops.com/https://file.otoshops.net/...', seen in Otoshops og:image) keeps the
  last absolute URL;
- logos, placeholders (incl. body-type silhouettes such as Renew's ``File/KasaTipleri/hatchback-5.png``
  for a car without photos), banners, icons, avatars / advisor pictures and damage-diagram images are
  dropped (the panel shows photos of the car only; KVKK: never a person's picture);
- size variants of one photo ('_Kucuk' / '_Orta' / '_Buyuk', '_thumbnail' / '_big', '/450x/',
  '/mnresize/480/') count once; the largest variant seen wins (a URL without any size marker is
  the original upload and beats every resized copy), the first position is kept;
- marketplace hosts (sahibinden / arabam / shbdn) are never kept (non-negotiable 1).

The URLs are only stored; nothing here downloads an image.
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from urllib.parse import urljoin, urlsplit

from kelepir.net.http import is_forbidden_host
from kelepir.sources.textutil import fold

MAX_PHOTOS = 8

# Path words (at a token start, folded) that mark a non-car picture.
_SKIP_RE = re.compile(
    r"(?:^|[/_.\-])(?:logo|placeholder|no[-_]?image|no[-_]?photo|nophoto|noimage|default|avatar|profil|"
    r"personel|danisman|advisor|adverter|staff|icon|sprite|banner|slider|watermark|blank|spacer|loading|"
    # 'kasa[-_]?tip': body-type pictures ('KasaTipi/11.png' Otoshops, 'KasaTipleri/hatchback-5.png' Renew)
    r"(?:arac)?ekspertiz|kasa[-_]?tip|hasar[-_]?sema|diagram)"
)
_NON_IMAGE_SUFFIXES = (".pdf", ".html", ".htm", ".aspx", ".php", ".js", ".css", ".svg", ".gif", ".ico", ".json")
_ABSOLUTE_RE = re.compile(r"https?://", re.IGNORECASE)
# Size markers: (pattern, rank of the matched size); a higher rank is a larger image.
_SIZE_SUFFIX_RE = re.compile(r"_(kucuk|thumb|thumbnail|small|orta|medium|buyuk|big|large|original)(?=\.[a-z0-9]+$)",
                             re.IGNORECASE)
_SIZE_RANK = {"kucuk": 1, "thumb": 1, "thumbnail": 1, "small": 1, "orta": 2, "medium": 2, "buyuk": 3, "big": 3,
              "large": 3, "original": 4}
_MNRESIZE_RE = re.compile(r"/mnresize/(\d+)/(\d+|-)/", re.IGNORECASE)
_WIDTH_DIR_RE = re.compile(r"/(\d{2,4})x/", re.IGNORECASE)


def absolute_photo_url(value: object, *, base: str | None = None) -> str | None:
    """An absolute http(s) URL for ``value`` (None when it cannot be one)."""
    if not isinstance(value, str):
        return None
    text = value.strip().replace("\\/", "/")
    if not text or text.startswith(("data:", "javascript:", "blob:")):
        return None
    starts = [m.start() for m in _ABSOLUTE_RE.finditer(text)]
    if len(starts) > 1:  # 'https://site/https://cdn/...' -> the inner, real URL
        text = text[starts[-1]:]
    if text.startswith("//"):
        text = "https:" + text
    elif not _ABSOLUTE_RE.match(text):
        if not base:
            return None
        text = urljoin(base, text)
    parts = urlsplit(text)
    if parts.scheme.lower() not in ("http", "https") or not parts.hostname:
        return None
    return text


def is_car_photo(url: str) -> bool:
    """False for logos, placeholders, diagrams, icons, avatars and non-image documents."""
    parts = urlsplit(url)
    if is_forbidden_host(parts.hostname):
        return False
    path = fold(parts.path)
    if path.endswith(_NON_IMAGE_SUFFIXES):
        return False
    return not _SKIP_RE.search(path)


_ORIGINAL_RANK = 10**9  # no size marker at all: the original upload (Nissan gallery vs mnresize cards)


def _size_key(url: str) -> tuple[str, int]:
    """(identity of the photo without its size marker, size rank)."""
    rank = 0
    marked = False
    key = url
    if match := _MNRESIZE_RE.search(key):
        rank, marked = int(match.group(1)), True
        key = key[: match.start()] + "/" + key[match.end():]
    if match := _WIDTH_DIR_RE.search(key):
        rank, marked = max(rank, int(match.group(1))), True
        key = key[: match.start()] + "/" + key[match.end():]
    if match := _SIZE_SUFFIX_RE.search(key):
        rank, marked = max(rank, _SIZE_RANK[match.group(1).lower()] * 10_000), True
        key = key[: match.start()] + key[match.end():]
    return key.lower(), rank if marked else _ORIGINAL_RANK


def photo_list(candidates: Iterable[object], *, base: str | None = None, limit: int = MAX_PHOTOS) -> list[str]:
    """Ordered, de-duplicated car photo URLs (main photo first, at most ``limit``)."""
    keys: list[str] = []
    chosen: dict[str, tuple[str, int]] = {}
    for candidate in candidates:
        url = absolute_photo_url(candidate, base=base)
        if url is None or not is_car_photo(url):
            continue
        key, rank = _size_key(url)
        if key not in chosen:
            if len(keys) >= limit:
                continue
            keys.append(key)
            chosen[key] = (url, rank)
        elif rank > chosen[key][1]:
            chosen[key] = (url, rank)
    return [chosen[key][0] for key in keys]
