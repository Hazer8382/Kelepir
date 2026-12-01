"""Small Turkish text helpers private to the ingest package (owner: F).

``kelepir.normalize.text`` (owner A) is the canonical place for matching helpers; these few
functions exist here because ingest needs them for file names and labels independently of the
normaliser (and same-layer packages cannot share code, see docs/contracts.md section 2).
"""

from __future__ import annotations

import re
import unicodedata
from html.parser import HTMLParser

_TR_LOWER = str.maketrans({"I": "ı", "İ": "i"})
_TR_FOLD = str.maketrans({"ı": "i", "ş": "s", "ğ": "g", "ç": "c", "ö": "o", "ü": "u", "â": "a", "î": "i", "û": "u"})
_NON_SLUG = re.compile(r"[^a-z0-9]+")


def tr_lower(text: str) -> str:
    """Lower-case with Turkish dotted/dotless i rules ('IŞIK' -> 'ışık', 'İSTANBUL' -> 'istanbul')."""
    return text.translate(_TR_LOWER).lower()


def tr_title(text: str) -> str:
    """Turkish-aware title case for city names etc. ('ELAZIĞ' -> 'Elazığ', 'izmir' -> 'İzmir')."""
    words = []
    for word in tr_lower(text).split():
        first = word[0]
        first = "İ" if first == "i" else first.upper()
        words.append(first + word[1:])
    return " ".join(words)


def fold(text: str) -> str:
    """Turkish folding for matching only: lower-case, ı/ş/ğ/ç/ö/ü -> ASCII, other accents removed."""
    lowered = tr_lower(unicodedata.normalize("NFC", text)).translate(_TR_FOLD)
    decomposed = unicodedata.normalize("NFKD", lowered)
    return "".join(ch for ch in decomposed if not unicodedata.combining(ch))


def slugify(text: str, *, max_len: int = 60) -> str:
    """Filesystem-safe ASCII slug: 'Corolla 1.8 Hybrid 2020' -> 'corolla-1-8-hybrid-2020'."""
    slug = _NON_SLUG.sub("-", fold(text)).strip("-")
    if len(slug) > max_len:
        slug = slug[:max_len].rstrip("-")
    return slug


_BLOCK_TAGS = frozenset(
    {"p", "div", "br", "tr", "li", "ul", "ol", "table", "section", "article", "header", "footer", "h1", "h2", "h3",
     "h4", "h5", "h6", "dt", "dd", "dl", "hr", "title"}
)
_SKIP_TAGS = frozenset({"script", "style", "noscript", "template", "svg"})


class _TextExtractor(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []
        self._skip = 0

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag in _SKIP_TAGS:
            self._skip += 1
        elif tag in _BLOCK_TAGS:
            self.parts.append("\n")
        elif tag in ("td", "th"):
            self.parts.append(" ")

    def handle_endtag(self, tag: str) -> None:
        if tag in _SKIP_TAGS:
            self._skip = max(0, self._skip - 1)
        elif tag in _BLOCK_TAGS:
            self.parts.append("\n")

    def handle_data(self, data: str) -> None:
        if not self._skip:
            self.parts.append(data)


def html_to_text(html: str) -> str:
    """Visible text of an HTML document (scripts/styles dropped, blocks on their own lines)."""
    parser = _TextExtractor()
    try:
        parser.feed(html)
        parser.close()
    except Exception:  # noqa: BLE001 - malformed markup: keep what was parsed
        pass
    lines = (re.sub(r"[ \t\r\f\v]+", " ", line).strip() for line in "".join(parser.parts).split("\n"))
    return "\n".join(line for line in lines if line)
