"""Text helpers private to the inbox package (owner: F): Turkish folding, mail bodies.

Same-layer packages cannot share code (docs/contracts.md section 2), hence the small overlap with
``kelepir.ingest.textutil``.
"""

from __future__ import annotations

import re
import unicodedata
from email.message import EmailMessage, Message
from html.parser import HTMLParser

_TR_LOWER = str.maketrans({"I": "ı", "İ": "i"})
_TR_FOLD = str.maketrans({"ı": "i", "ş": "s", "ğ": "g", "ç": "c", "ö": "o", "ü": "u", "â": "a", "î": "i", "û": "u"})
_BLOCK_TAGS = frozenset({"p", "div", "br", "tr", "li", "ul", "ol", "table", "section", "article", "h1", "h2", "h3",
                         "h4", "h5", "h6", "dt", "dd", "hr", "blockquote", "center", "title"})
_SKIP_TAGS = frozenset({"script", "style", "noscript", "template", "head"})


def fold(text: str) -> str:
    """Matching-only folding: Turkish lower-case, ı/ş/ğ/ç/ö/ü -> ASCII, accents removed."""
    lowered = unicodedata.normalize("NFC", text).translate(_TR_LOWER).lower().translate(_TR_FOLD)
    return "".join(ch for ch in unicodedata.normalize("NFKD", lowered) if not unicodedata.combining(ch))


class _Text(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []
        self.skip = 0

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag in _SKIP_TAGS:
            self.skip += 1
        elif tag in _BLOCK_TAGS:
            self.parts.append("\n")
        elif tag in ("td", "th"):
            self.parts.append(" ")

    def handle_endtag(self, tag: str) -> None:
        if tag in _SKIP_TAGS:
            self.skip = max(0, self.skip - 1)
        elif tag in _BLOCK_TAGS:
            self.parts.append("\n")

    def handle_data(self, data: str) -> None:
        if not self.skip:
            self.parts.append(data)


def html_to_text(html: str) -> str:
    parser = _Text()
    try:
        parser.feed(html)
        parser.close()
    except Exception:  # noqa: BLE001 - malformed mail HTML: keep what was parsed
        pass
    lines = (re.sub(r"[ \t\r\f\v ]+", " ", line).strip() for line in "".join(parser.parts).split("\n"))
    return "\n".join(line for line in lines if line)


def looks_like_html(text: str) -> bool:
    return bool(re.search(r"<(?:html|body|a|div|table|td|p|br|span)\b", text, re.IGNORECASE))


def _part_content(part: Message) -> str:
    try:
        content = part.get_content() if isinstance(part, EmailMessage) else part.get_payload(decode=True)
    except (LookupError, ValueError, AssertionError):
        content = part.get_payload(decode=True)
    if isinstance(content, bytes):
        charset = part.get_content_charset() or "utf-8"
        try:
            content = content.decode(charset, errors="replace")
        except LookupError:
            content = content.decode("utf-8", errors="replace")
    return unicodedata.normalize("NFC", content) if isinstance(content, str) else ""


def text_parts(msg: Message) -> list[tuple[str, str]]:
    """All (subtype, content) text parts of a message, including forwarded (message/rfc822) ones."""
    out: list[tuple[str, str]] = []
    for part in msg.walk():
        if part.get_content_maintype() != "text":
            continue
        if part.get_content_subtype() not in ("html", "plain"):
            continue
        if part.get_filename() and part.get_content_disposition() == "attachment":
            continue
        out.append((part.get_content_subtype(), _part_content(part)))
    return out


def visible_text(msg: Message) -> str:
    """Readable body: the plain part, else the HTML part as text (first one of each kind)."""
    parts = text_parts(msg)
    for subtype, content in parts:
        if subtype == "plain" and content.strip():
            return content
    for subtype, content in parts:
        if subtype == "html":
            return html_to_text(content)
    return ""
