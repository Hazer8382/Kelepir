"""Format-agnostic pass-through parser (spec 4.2). Owner: F (inputs).

Regex all sahibinden/arabam listing URLs/IDs + nearest title/price text -> rows (RawListing with
``row_level=True``, visibility alert_only, facts source alert_mail). Links are NEVER followed.
Compare 'N yeni ilan' counts with parsed rows (truncation warning).

How 'nearest' works without knowing the template: the mail is linearised (HTML -> text with the
positions of every ``<a href>``); each listing's occurrences (image link, title link, button) form
a span; the text between two listings' spans is that listing's card. Whether cards put the price
after or before the links is decided by a vote over all listings of the mail. Click-tracking
redirects that carry the target URL percent-encoded are unwrapped by decoding the string only.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from email.message import EmailMessage
from html.parser import HTMLParser
from urllib.parse import unquote, urlsplit

from pydantic import Field

from kelepir.core.enums import Channel, ListingSource, Visibility
from kelepir.core.models import KModel, RawListing
from kelepir.inbox.router import NOTIFICATION_PHRASES, MailKind, push_app_name, route
from kelepir.inbox.textutil import fold, html_to_text, looks_like_html, text_parts
from kelepir.normalize.text import scrub_pii

_MARKET_URL = re.compile(
    r"(?:https?://|www\.)(?:[a-z0-9-]+\.)*(?:sahibinden\.com|arabam\.com)(?:/[^\s\"'<>()\[\]{}|\\^`]*)?", re.IGNORECASE)
_SAHIBINDEN_DETAIL = re.compile(r"/(?:ilan|listing)/(?:(?P<slug>[^/?#]*)-)?(?P<id>\d{6,12})(?=/|$|[?#])",
                                re.IGNORECASE)
_ARABAM_DETAIL = re.compile(r"/ilan/(?:(?P<a>[^/?#]+)/)?(?:(?P<b>[^/?#]+)/)?(?P<id>\d{6,10})(?=/|$|[?#])",
                            re.IGNORECASE)
_ID_IN_TEXT = re.compile(r"ilan\s*(?:no|numarasi)\s*[:#.]?\s*(\d{7,12})")
_PRICE = re.compile(
    r"(?<![\d.,])(\d{1,3}(?:[.\s]\d{3})+|\d{4,9})(?:,\d{1,2})?\s*(?:TL|₺)(?![a-zçğıöşü])|₺\s*(\d{1,3}(?:[.\s]\d{3})+|\d{4,9})",
    re.IGNORECASE)
_KM = re.compile(r"(?<![\d.,])(\d{1,3}(?:\.\d{3})+|\d{1,7})\s*km\b", re.IGNORECASE)
_YEAR = re.compile(r"(?<![\d.,/])(19[89]\d|20[0-3]\d)(?![\d.,/])")
_NEW_COUNT = (
    re.compile(r"(?<!\d)(\d{1,4})\s+(?:adet\s+)?yeni\s+ilan"),
    re.compile(r"yeni\s+ilan(?:lar)?\s*[:(]\s*(\d{1,4})"),
    re.compile(r"(?<!\d)(\d{1,4})\s+new\s+listing"),
)
_TIME_LINE = re.compile(r"^\s*(?:\d{1,2}[./]\d{1,2}(?:[./]\d{2,4})?\s*)?\d{1,2}[:.]\d{2}(?::\d{2})?\s*$|"
                        r"^\s*\d{4}-\d{2}-\d{2}[ T]\d{2}:\d{2}")
_GENERIC_LINK_TEXT = frozenset({
    "", "incele", "ilani incele", "detay", "detaylar", "detaylari gor", "ilani gor", "goruntule", "tikla",
    "tiklayin", "buraya tiklayin", "ilana git", "hemen incele", "ilana bak", "view", "details", "tumunu gor",
    "tum ilanlari gor", "aramayi gor", "favorilerim",
})
_GENERIC_WORDS = frozenset({"yeni", "ilan", "ilanlar", "ilanlari", "favori", "favorilerim", "aramaniz", "aramanizda",
                            "aramalarim", "aramalar", "kayitli", "arama", "bildirim", "bildirimler", "ayarlari",
                            "ayarlar", "sahibinden", "arabam", "com", "var", "uygun", "fiyat", "fiyati", "dustu",
                            "tum", "gor", "incele", "abonelik", "iptal", "cik", "tikla", "tiklayin", "eslesen",
                            "aramanizla", "hemen", "goruntule", "detay", "detaylar"})
_REGION_LIMIT = 600
_SITE_IDS: dict[ListingSource, str] = {ListingSource.SAHIBINDEN: "sahibinden.com", ListingSource.ARABAM: "arabam.com"}
_APP_SOURCES = (("sahibinden", ListingSource.SAHIBINDEN), ("arabam", ListingSource.ARABAM))


class ListingRef(KModel):
    source: ListingSource
    listing_id: str
    url: str
    title: str | None = None
    price_text: str | None = None
    extra: dict[str, str] = Field(default_factory=dict)


# --------------------------------------------------------------------------- URLs


def parse_marketplace_url(url: str) -> tuple[ListingSource, str | None, list[str]] | None:
    """(source, listing ID, slug words) of a sahibinden/arabam URL string; None for other sites.

    Same rules as ``kelepir.ingest.links.parse_link`` (cross-checked by tests); duplicated
    because same-layer packages cannot import each other.
    """
    text = url.strip()
    parts = urlsplit(text if "://" in text else "https://" + text)
    host = (parts.hostname or "").lower().rstrip(".")
    path = unquote(parts.path or "/")
    if host == "sahibinden.com" or host.endswith(".sahibinden.com"):
        match = _SAHIBINDEN_DETAIL.search(path)
        if not match:
            return ListingSource.SAHIBINDEN, None, []
        return ListingSource.SAHIBINDEN, match.group("id"), _slug_words(match.group("slug"))
    if host == "arabam.com" or host.endswith(".arabam.com"):
        match = _ARABAM_DETAIL.search(path)
        if not match:
            return ListingSource.ARABAM, None, []
        return ListingSource.ARABAM, match.group("id"), _slug_words(match.group("a"), match.group("b"))
    return None


def _slug_words(*slugs: str | None) -> list[str]:
    words: list[str] = []
    for slug in slugs:
        words.extend(w for w in re.split(r"[-_]+", (slug or "").lower()) if w)
    return words


def canonical_url(source: ListingSource, listing_id: str) -> str:
    """Display/reference URL for an ID found as text (never requested)."""
    return f"https://www.{_SITE_IDS[source]}/ilan/{listing_id}"


def _embedded_urls(href: str) -> list[str]:
    """``href`` itself plus marketplace URLs hidden percent-encoded inside it (tracking redirects)."""
    found = [href]
    decoded = href
    for _ in range(3):
        decoded = unquote(decoded)
        found.extend(m.group(0) for m in _MARKET_URL.finditer(decoded))
    return found


# --------------------------------------------------------------------------- linearisation


@dataclass
class _Anchor:
    start: int
    end: int
    href: str
    text: str


class _Linearizer(HTMLParser):
    _BLOCK = frozenset({"p", "div", "br", "tr", "li", "ul", "ol", "table", "section", "article", "h1", "h2", "h3",
                        "h4", "h5", "h6", "dt", "dd", "hr", "center", "blockquote"})
    _SKIP = frozenset({"script", "style", "head", "title", "noscript"})

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []
        self.pos = 0
        self.anchors: list[_Anchor] = []
        self._open: list[tuple[str, int, list[str]]] = []
        self._skip = 0

    def _emit(self, text: str) -> None:
        if not text:
            return
        self.parts.append(text)
        self.pos += len(text)
        for _href, _start, texts in self._open:
            texts.append(text)

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag in self._SKIP:
            self._skip += 1
            return
        attributes = dict(attrs)
        if tag == "a":
            self._open.append((attributes.get("href") or "", self.pos, []))
        elif tag == "img" and attributes.get("alt"):
            self._emit(f" {attributes['alt']} ")
        elif tag in self._BLOCK:
            self._emit("\n")
        elif tag in ("td", "th", "span"):
            self._emit(" ")

    def handle_endtag(self, tag: str) -> None:
        if tag in self._SKIP:
            self._skip = max(0, self._skip - 1)
            return
        if tag == "a" and self._open:
            href, start, texts = self._open.pop()
            self.anchors.append(_Anchor(start, self.pos, href, re.sub(r"\s+", " ", "".join(texts)).strip()))
        elif tag in self._BLOCK:
            self._emit("\n")
        elif tag in ("td", "th"):
            self._emit(" ")

    def handle_data(self, data: str) -> None:
        if not self._skip:
            self._emit(re.sub(r"[ \t\r\f\v ]+", " ", data.replace("\n", " ")))


def _linearize(content: str) -> tuple[str, list[_Anchor]]:
    if not looks_like_html(content):
        return content, []
    parser = _Linearizer()
    try:
        parser.feed(content)
        parser.close()
    except Exception:  # noqa: BLE001 - malformed HTML: use what was parsed
        pass
    while parser._open:  # unclosed anchors
        href, start, texts = parser._open.pop()
        parser.anchors.append(_Anchor(start, parser.pos, href, re.sub(r"\s+", " ", "".join(texts)).strip()))
    return "".join(parser.parts), parser.anchors


# --------------------------------------------------------------------------- extraction


@dataclass
class _Occurrence:
    start: int
    end: int
    url: str
    text: str


@dataclass
class _Found:
    source: ListingSource
    listing_id: str
    url: str
    occurrences: list[_Occurrence] = field(default_factory=list)

    @property
    def start(self) -> int:
        return min(o.start for o in self.occurrences)

    @property
    def end(self) -> int:
        return max(o.end for o in self.occurrences)


def _is_generic(text: str) -> bool:
    folded = fold(text).strip(" .:>»›-")
    return folded in _GENERIC_LINK_TEXT or not re.search(r"[a-zçğıöşü]{2,}", folded) \
        or bool(_PRICE.fullmatch(text.strip())) or folded.startswith(("http", "www."))


def _clean_price(match: re.Match[str]) -> str:
    digits = re.sub(r"[.\s]", "", match.group(1) or match.group(2) or "")
    return f"{int(digits):,}".replace(",", ".") + " TL" if digits else match.group(0)


def _first_price(text: str) -> str | None:
    match = _PRICE.search(text)
    return _clean_price(match) if match else None


_URL_TEXT = re.compile(r"https?://\S+|www\.\S+", re.IGNORECASE)
_ID_LABEL = re.compile(r"(?:İ|I|i|ı)lan\s*(?:No|Numarası|no|numarası)\s*[:#.]?\s*\d+", re.IGNORECASE)


def _strip_noise(text: str) -> str:
    """Remove prices, km, URLs and 'İlan No: …' from a text line; tidy separators."""
    text = _ID_LABEL.sub(" ", _URL_TEXT.sub(" ", _KM.sub(" ", _PRICE.sub(" ", text))))
    text = re.sub(r"(?:\s*[-–·|,]\s*){2,}", " - ", text)
    return re.sub(r"\s+", " ", text).strip(" ·|-–,")


def _title_from_text(text: str) -> str | None:
    """First line that reads like a car title: >= 2 non-generic words, not a heading or a price."""
    for line in text.splitlines():
        candidate = _strip_noise(line)
        folded = fold(candidate)
        if candidate.endswith(":") or any(phrase in folded for phrase in NOTIFICATION_PHRASES):
            continue  # headings such as 'Favorilerinizdeki ilan yayından kaldırıldı:'
        words = [w for w in re.findall(r"[^\W\d_]{2,}", folded) if w not in _GENERIC_WORDS]
        if len(words) >= 2 and not _is_generic(candidate) and 4 <= len(candidate) <= 160:
            return candidate
    return None


def _collect(flat: str, anchors: Sequence[_Anchor], default_source: ListingSource | None) -> list[_Found]:
    found: dict[tuple[ListingSource, str], _Found] = {}

    def add(source: ListingSource, listing_id: str, url: str, occurrence: _Occurrence) -> None:
        key = (source, listing_id)
        if key not in found:
            found[key] = _Found(source, listing_id, url)
        found[key].occurrences.append(occurrence)

    for anchor in anchors:
        for candidate in _embedded_urls(anchor.href):
            parsed = parse_marketplace_url(candidate)
            if parsed and parsed[1]:
                add(parsed[0], parsed[1], candidate, _Occurrence(anchor.start, anchor.end, candidate, anchor.text))
                break
    for match in _MARKET_URL.finditer(flat):
        parsed = parse_marketplace_url(match.group(0))
        if parsed and parsed[1]:
            url = match.group(0).rstrip(".,;:!?)")
            add(parsed[0], parsed[1], url if "://" in url else "https://" + url,
                _Occurrence(match.start(), match.end(), url, ""))
    folded = fold(flat)
    if len(folded) == len(flat):  # positions are comparable
        for match in _ID_IN_TEXT.finditer(folded):
            listing_id = match.group(1)
            source = default_source
            if source is None and len(found) > 0:
                sources = {s for s, _ in found}
                source = next(iter(sources)) if len(sources) == 1 else None
            if source is None:
                source = ListingSource.SAHIBINDEN if len(listing_id) >= 10 else ListingSource.ARABAM
            add(source, listing_id, canonical_url(source, listing_id),
                _Occurrence(match.start(), match.end(), canonical_url(source, listing_id), ""))
    return sorted(found.values(), key=lambda f: f.start)


# --------------------------------------------------------------------------- cards

Key = tuple[ListingSource, str]
_VOID = frozenset({"br", "img", "hr", "meta", "input", "link", "wbr", "area", "base", "col", "embed", "source",
                   "track", "param"})
_ROOT_TAGS = frozenset({"#root", "html", "body"})


class _Node:
    __slots__ = ("tag", "parent", "children", "href")

    def __init__(self, tag: str, parent: _Node | None, href: str | None = None) -> None:
        self.tag = tag
        self.parent = parent
        self.children: list[_Node | str] = []
        self.href = href


class _DomBuilder(HTMLParser):
    """Minimal, forgiving DOM tree (enough to find the container of each listing card)."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.root = _Node("#root", None)
        self.stack: list[_Node] = [self.root]
        self.anchors: list[_Node] = []
        self._skip = 0

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag in _Linearizer._SKIP:
            self._skip += 1
            return
        if self._skip:
            return
        attributes = dict(attrs)
        if tag == "img":
            if attributes.get("alt"):
                self.stack[-1].children.append(f" {attributes['alt']} ")
            return
        if tag in _VOID:
            if tag in ("br", "hr"):
                self.stack[-1].children.append("\n")
            return
        node = _Node(tag, self.stack[-1], attributes.get("href") if tag == "a" else None)
        self.stack[-1].children.append(node)
        self.stack.append(node)
        if tag == "a":
            self.anchors.append(node)

    def handle_startendtag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        self.handle_starttag(tag, attrs)
        if tag not in _VOID and tag not in _Linearizer._SKIP and not self._skip:
            self.handle_endtag(tag)

    def handle_endtag(self, tag: str) -> None:
        if tag in _Linearizer._SKIP:
            self._skip = max(0, self._skip - 1)
            return
        if self._skip:
            return
        for index in range(len(self.stack) - 1, 0, -1):
            if self.stack[index].tag == tag:
                del self.stack[index:]
                return

    def handle_data(self, data: str) -> None:
        if not self._skip:
            self.stack[-1].children.append(data)


def _node_text(node: _Node) -> str:
    parts: list[str] = []

    def walk(current: _Node) -> None:
        for child in current.children:
            if isinstance(child, str):
                parts.append(re.sub(r"[ \t\r\f\v ]+", " ", child.replace("\n", " ")) if child != "\n" else "\n")
                continue
            block = child.tag in _Linearizer._BLOCK
            parts.append("\n" if block else (" " if child.tag in ("td", "th", "span") else ""))
            walk(child)
            parts.append("\n" if block else (" " if child.tag in ("td", "th") else ""))

    walk(node)
    lines = (re.sub(r"\s+", " ", line).strip() for line in "".join(parts).split("\n"))
    return "\n".join(line for line in lines if line)


def _anchor_key(anchor: _Node) -> Key | None:
    for candidate in _embedded_urls(anchor.href or ""):
        parsed = parse_marketplace_url(candidate)
        if parsed and parsed[1]:
            return parsed[0], parsed[1]
    return None


def _dom_cards(content: str, keys: set[Key]) -> dict[Key, str]:
    """Card text per listing: the largest element that holds only that listing's links."""
    builder = _DomBuilder()
    try:
        builder.feed(content)
        builder.close()
    except Exception:  # noqa: BLE001 - malformed HTML: no structural cards
        return {}
    occurrences: dict[Key, list[_Node]] = {}
    owners: dict[int, set[Key]] = {}

    def mark(node: _Node, key: Key) -> None:
        occurrences.setdefault(key, []).append(node)
        current: _Node | None = node
        while current is not None:
            owners.setdefault(id(current), set()).add(key)
            current = current.parent

    for anchor in builder.anchors:
        key = _anchor_key(anchor)
        if key is not None and key in keys:
            mark(anchor, key)
    stack = [builder.root]
    while stack:  # bare URLs written as text inside the HTML
        node = stack.pop()
        for child in node.children:
            if isinstance(child, _Node):
                stack.append(child)
            elif "sahibinden" in child or "arabam" in child:
                for match in _MARKET_URL.finditer(child):
                    parsed = parse_marketplace_url(match.group(0))
                    if parsed and parsed[1] and (parsed[0], parsed[1]) in keys:
                        mark(node, (parsed[0], parsed[1]))
    cards: dict[Key, str] = {}
    for key, nodes in occurrences.items():
        chains = []
        for node in nodes:
            chain: list[_Node] = []
            current: _Node | None = node
            while current is not None:
                chain.append(current)
                current = current.parent
            chains.append(list(reversed(chain)))
        common = chains[0][0]
        for depth in range(min(len(c) for c in chains)):
            if all(c[depth] is chains[0][depth] for c in chains):
                common = chains[0][depth]
            else:
                break
        if owners.get(id(common)) != {key}:
            continue  # two listings inside one element: no structural card
        while (common.parent is not None and common.parent.tag not in _ROOT_TAGS
               and owners.get(id(common.parent)) == {key}):
            common = common.parent
        cards[key] = _node_text(common)
    return cards


def _paragraph_cards(flat: str, listings: Sequence[_Found]) -> dict[Key, str]:
    """Plain text: the blank-line separated paragraph that contains exactly one listing."""
    cards: dict[Key, str] = {}
    paragraphs = [(m.start(), m.end()) for m in re.finditer(r"\S(?:.*?\S)??(?=\n\s*\n|\Z)", flat, re.S)]
    for start, end in paragraphs:
        inside = [item for item in listings if any(start <= o.start < end for o in item.occurrences)]
        if len(inside) == 1:
            cards[(inside[0].source, inside[0].listing_id)] = flat[start:end]
    if len(listings) == 1 and not cards:
        cards[(listings[0].source, listings[0].listing_id)] = flat
    return cards


def _region_cards(flat: str, listings: Sequence[_Found]) -> dict[Key, tuple[str, str | None]]:
    """Fallback without structure: assign each price to one listing by the mail's dominant side."""
    bounds = []
    for index, item in enumerate(listings):
        before_start = listings[index - 1].end if index else max(0, item.start - _REGION_LIMIT)
        after_end = listings[index + 1].start if index + 1 < len(listings) else min(len(flat), item.end + _REGION_LIMIT)
        bounds.append((min(before_start, item.start), max(after_end, item.end)))
    prices = [(m.start(), m.end(), _clean_price(m)) for m in _PRICE.finditer(flat)]

    def in_range(lo: int, hi: int) -> list[tuple[int, int, str]]:
        return [p for p in prices if lo <= p[0] and p[1] <= hi]

    after_votes = sum(1 for item, (_lo, hi) in zip(listings, bounds) if in_range(item.end, hi))
    before_votes = sum(1 for item, (lo, _hi) in zip(listings, bounds) if in_range(lo, item.start))
    prefer_after = after_votes >= before_votes
    claimed: dict[int, int] = {}  # price start -> listing index
    chosen: dict[int, tuple[int, int, str, str]] = {}  # listing index -> (start, end, text, side)
    for rank in (0, 1):  # primary side for everyone first, then fallbacks
        for index, item in enumerate(listings):
            if index in chosen:
                continue
            lo, hi = bounds[index]
            inside = in_range(item.start, item.end)
            after = [p for p in in_range(item.end, hi) if p[0] not in claimed]
            before = [p for p in in_range(lo, item.start) if p[0] not in claimed]
            options = [("inside", inside[:1])]
            sides = [("after", after[:1]), ("before", before[-1:])]
            options += sides if prefer_after else list(reversed(sides))
            for side, found in options[: 2 if rank == 0 else 3]:
                if found:
                    start, end, text = found[0]
                    chosen[index] = (start, end, text, side)
                    claimed[start] = index
                    break
    out: dict[Key, tuple[str, str | None]] = {}
    for index, item in enumerate(listings):
        lo, hi = bounds[index]
        price = chosen.get(index)
        if price is None:
            text = flat[item.start:hi]
        elif price[3] == "before":
            earlier = [p[1] for p in prices if lo <= p[1] <= price[0] and p[0] in claimed and claimed[p[0]] != index]
            text = flat[max([lo, *earlier]):item.end]
        else:
            text = flat[item.start:max(price[1], item.end)]
        out[(item.source, item.listing_id)] = (text, price[2] if price else None)
    return out


def _pick_year(title: str | None, card: str) -> str | None:
    """Model year from the title, else from the card line with the km or the price (never dates)."""
    for text in (title or "",):
        if match := _YEAR.search(_PRICE.sub(" ", text)):
            return match.group(1)
    lines = card.splitlines()
    for pattern in (_KM, _PRICE):
        for line in lines:
            if pattern.search(line) and (match := _YEAR.search(_PRICE.sub(" ", line))):
                return match.group(1)
    return None


def extract_listing_refs(content: str, *, default_source: ListingSource | None = None) -> list[ListingRef]:
    """Listing references (ID from the URL string) with nearby title/price text, de-duplicated.

    ``default_source`` decides the platform of bare 'İlan No: 123…' mentions (else: the only
    platform linked in the content, else by ID length).
    """
    if not content:
        return []
    flat, anchors = _linearize(content)
    listings = _collect(flat, anchors, default_source)
    if not listings:
        return []
    keys = {(item.source, item.listing_id) for item in listings}
    cards = _dom_cards(content, keys) if looks_like_html(content) else _paragraph_cards(flat, listings)
    regions = _region_cards(flat, listings)
    refs: list[ListingRef] = []
    for item in listings:
        key = (item.source, item.listing_id)
        region_text, region_price = regions[key]
        card = cards.get(key)
        price = _first_price(card) if card else None
        if card is None or (price is None and region_price is not None):
            card, price = region_text, region_price
        texts = [o.text for o in item.occurrences if o.text and not _is_generic(o.text)]
        title = max(texts, key=len) if texts else _title_from_text(card or "")
        extra: dict[str, str] = {}
        if km := _KM.search(card or ""):
            extra["km_text"] = km.group(0)
        if year := _pick_year(title, card or ""):
            extra["year_text"] = year
        refs.append(ListingRef(source=item.source, listing_id=item.listing_id, url=item.url,
                               title=title, price_text=price, extra=extra))
    return refs


def refs_to_raw_listings(refs: list[ListingRef], *, observed_at: datetime) -> list[RawListing]:
    """Row-level RawListings for the pipeline."""
    rows = []
    for ref in refs:
        fields = {}
        if ref.extra.get("km_text"):
            fields["km"] = ref.extra["km_text"]
        if ref.extra.get("year_text"):
            fields["year"] = ref.extra["year_text"]
        rows.append(RawListing(
            source=ref.source,
            source_listing_id=ref.listing_id,
            url=ref.url,
            visibility=Visibility.ALERT_ONLY,
            channel=Channel.IMAP,
            observed_at=observed_at,
            title=ref.title,
            price_text=ref.price_text,
            fields=fields,
            row_level=True,
            extra={k: v for k, v in ref.extra.items() if k not in ("km_text", "year_text")},
        ))
    return rows


def declared_new_count(content: str) -> int | None:
    """The 'N yeni ilan' count of an alert mail, if present."""
    folded = fold(content or "")
    for pattern in _NEW_COUNT:
        if match := pattern.search(folded):
            return int(match.group(1))
    return None


# --------------------------------------------------------------------------- MacroDroid push mails

# MacroDroid magic text that was not replaced ('{not_title}', '{notification}', '{hour}:{minute}',
# older versions: '[not_title]'). Curly braces never occur in notification texts; square brackets
# do ('[Fırsat]'), so only MacroDroid's own names count there.
_CURLY_PLACEHOLDER = re.compile(r"\{\s*[A-Za-z_][A-Za-z0-9_ ]{0,40}\}")
_SQUARE_PLACEHOLDER = re.compile(
    r"\[(?:not_[a-z0-9_]+|notification[a-z0-9_]*|app_name|app_package|hour(?:_0)?|minute|second|"
    r"day_of_month|day_of_week|month(?:_digit)?|year|system_time|time|date|device_name)\]", re.IGNORECASE)
# Labelled body of the earlier macro ('uygulama: …', 'zaman: …', 'baslik: …', 'metin: …').
_PUSH_LABELS = {"uygulama": "app", "app": "app", "zaman": "time", "saat": "time", "baslik": "title",
                "title": "title", "metin": "text", "text": "text", "bildirim": "text", "icerik": "text"}
# Saved-search / favourite notifications. Anything else from the app (chat messages carry the
# other person's name, campaigns) is ignored without keeping its text (KVKK, spec 1.6).
# New-listing alerts use wording only the platform's own notifications have; a price-drop or
# removed phrase alone could be a seller's chat reply ('Araç satıldı'), so it needs a favourite
# context word or a listing link next to it.
_NEW_LISTING_PHRASES = ("yeni ilan", "aramaniza uygun", "aramanizla eslesen", "kayitli arama", "favori arama",
                        "takip ettiginiz arama", "kriterlerinize uygun", "ilan bildirimi", "arama sonuc",
                        "aramanizda", "new listing", "saved search")
_FAVOURITE_CONTEXT = ("favori", "takip ettiginiz", "takip ettigin", "takipteki", "takip listen", "izlediginiz")
_CHANGE_PHRASES = tuple(p for p in NOTIFICATION_PHRASES if p not in _NEW_LISTING_PHRASES) + (
    "fiyati dusmus", "fiyatini dusurdu", "fiyat guncellemesi")


def _resolve(line: str | None) -> str | None:
    """A body line without unresolved placeholders; None when nothing meaningful is left."""
    if not line:
        return None
    cleaned = _SQUARE_PLACEHOLDER.sub(" ", _CURLY_PLACEHOLDER.sub(" ", line))
    cleaned = re.sub(r"\s+", " ", cleaned).strip(" \t-–:|·")
    return cleaned if re.search(r"[0-9A-Za-zÇĞİÖŞÜçğıöşü]", cleaned) else None


def _labelled_push(lines: Sequence[str]) -> dict[str, str] | None:
    """{'app'|'time'|'title'|'text': value} for a labelled body (>= 2 known labels), else None."""
    found: dict[str, str] = {}
    for line in lines:
        label, sep, value = line.partition(":")
        key = _PUSH_LABELS.get(fold(label).strip()) if sep else None
        if key is None:
            continue
        resolved = _resolve(value)
        if resolved and key not in found:
            found[key] = resolved
        elif key not in found:
            found[key] = ""
    return found if len(found) >= 2 else None


def _push_source(app: str, title: str | None, text: str | None, refs: Sequence[ListingRef]) -> ListingSource | None:
    folded_app = fold(app)
    source = next((src for key, src in _APP_SOURCES if key in folded_app), None)
    if source is not None:
        return source
    if not app:  # app name unresolved: the notification may still name the site
        folded = fold(" ".join(x for x in (title, text) if x))
        named = {src for key, src in _APP_SOURCES if key in folded}
        if len(named) == 1:
            return named.pop()
    linked = {r.source for r in refs}
    return linked.pop() if len(linked) == 1 else None


def is_alert_push(title: str | None, text: str | None, *, has_listing_link: bool = False) -> bool:
    """True for saved-search / favourite notifications (new listings, price drop, removed)."""
    folded = fold(" ".join(x for x in (title, text) if x))
    if any(phrase in folded for phrase in _NEW_LISTING_PHRASES) or declared_new_count(folded) is not None:
        return True
    changed = any(phrase in folded for phrase in _CHANGE_PHRASES)
    return changed and (has_listing_link or any(word in folded for word in _FAVOURITE_CONTEXT))


class PushInfo(KModel):
    """A MacroDroid push mail: subject ``[PUSH] {app}``, body ``title\\ntext\\ntime``.

    ``is_alert`` is False for other notifications (chat messages, campaigns); their title and text
    are not kept (KVKK).
    """

    app: str
    source: ListingSource | None = None
    title: str | None = None
    text: str | None = None
    time_text: str | None = None
    price_text: str | None = None
    new_count: int | None = None
    refs: list[ListingRef] = Field(default_factory=list)
    is_alert: bool = False


def parse_push(subject: str, body: str) -> PushInfo:
    """Split a push mail into app / title / text / time and find price, count and listing links.

    The subject tag may sit behind forward prefixes ('Fwd: [PUSH] …') and may be the older
    '[KELEPIR-PUSH]'; the time line is optional (the setup guide sends 'title\\ntext' only);
    unresolved MacroDroid placeholders ('{not_title}') count as missing.
    """
    app = _resolve(push_app_name(subject)) or ""
    raw_lines = [line.strip() for line in (body or "").replace("\r", "").split("\n")]
    while raw_lines and not raw_lines[0]:
        raw_lines.pop(0)
    while raw_lines and not raw_lines[-1]:
        raw_lines.pop()
    labelled = _labelled_push(raw_lines)
    time_text: str | None = None
    if labelled is not None:
        app = app or labelled.get("app", "")
        title = labelled.get("title") or None
        text = labelled.get("text") or None
        time_text = labelled.get("time") or None
    else:
        values = [_resolve(line) for line in raw_lines]
        if len(values) >= 2 and values[-1] is not None and _TIME_LINE.match(values[-1]):
            time_text = values.pop()
        title = values[0] if values else None
        text = " ".join(v for v in values[1:] if v) or None
    refs = extract_listing_refs(body or "", default_source=_push_source(app, title, text, []))
    if not is_alert_push(title, text, has_listing_link=bool(refs)):
        return PushInfo(app=app, source=_push_source(app, None, None, []), time_text=time_text)
    joined = " ".join(x for x in (title, text) if x)
    return PushInfo(app=app, source=_push_source(app, title, text, refs), title=title, text=text,
                    time_text=time_text, price_text=_first_price(joined), new_count=declared_new_count(joined),
                    refs=refs, is_alert=True)


def _car_text(candidates: Iterable[str | None]) -> str | None:
    best, best_score = None, 0
    for candidate in candidates:
        if not candidate:
            continue
        stripped = _strip_noise(candidate).strip(":")
        score = sum(1 for w in re.findall(r"[^\W_]{2,}", fold(stripped)) if w not in _GENERIC_WORDS)
        if score > best_score:
            best, best_score = stripped, score
    return best


def parse_push_mail(subject: str, body: str, *, observed_at: datetime) -> RawListing | None:
    """MacroDroid push mail -> row-level RawListing (title/price from the notification).

    None when the app is not sahibinden/arabam, the notification is not a saved-search/favourite
    alert (chat messages are never kept), or it carries neither a price nor a listing link (e.g.
    '3 yeni ilan' only; use :func:`parse_push` for such counts).
    """
    info = parse_push(subject, body)
    if info.source is None or not info.is_alert:
        return None
    ref = next((r for r in info.refs if r.source is info.source), None)
    if ref is None and info.price_text is None:
        return None
    joined = " ".join(x for x in (info.title, info.text) if x)
    fields = {}
    if km := _KM.search(joined):
        fields["km"] = km.group(0)
    if year := _YEAR.search(_PRICE.sub(" ", joined)):
        fields["year"] = year.group(1)
    return RawListing(
        source=info.source,
        source_listing_id=ref.listing_id if ref else None,
        url=ref.url if ref else None,
        visibility=Visibility.ALERT_ONLY,
        channel=Channel.IMAP,
        observed_at=observed_at,
        title=scrub_pii(_car_text([info.title, info.text]) or (ref.title if ref else None) or "") or None,
        price_text=info.price_text or (ref.price_text if ref else None),
        fields=fields,
        row_level=True,
        extra={k: v for k, v in {"push_app": info.app, "push_title": scrub_pii(info.title or ""),
                                 "push_text": scrub_pii(info.text or ""), "push_time": info.time_text}.items() if v},
    )


# --------------------------------------------------------------------------- whole mails


class MailParse(KModel):
    """Everything the pipeline needs from one routed mail."""

    kind: MailKind
    refs: list[ListingRef] = Field(default_factory=list)
    rows: list[RawListing] = Field(default_factory=list)
    declared: int | None = None
    warning: str | None = None  # Turkish truncation warning


def parse_mail(msg: EmailMessage, *, observed_at: datetime, kind: MailKind | None = None) -> MailParse:
    """Route a mail and extract its listing rows (links are never followed)."""
    kind = kind or route(msg)
    if kind is MailKind.PUSH:
        parts = text_parts(msg)
        body = next((c for s, c in parts if s == "plain" and c.strip()), None)
        if body is None:  # HTML-only push mail: read its text, not its markup
            body = next((html_to_text(c) for s, c in parts if s == "html"), parts[0][1] if parts else "")
        subject = str(msg.get("subject", "") or "")
        info = parse_push(subject, body)
        if not info.is_alert:  # chat message / campaign: nothing is kept (KVKK)
            return MailParse(kind=kind)
        row = parse_push_mail(subject, body, observed_at=observed_at)
        rows = [row] if row else []
        return MailParse(kind=kind, refs=info.refs, rows=rows, declared=info.new_count)
    if kind is MailKind.UNKNOWN:
        return MailParse(kind=kind)
    default = ListingSource.ARABAM if kind is MailKind.ARABAM_ALERT else (
        ListingSource.SAHIBINDEN if kind is MailKind.SAHIBINDEN_ALERT else None)
    refs: list[ListingRef] = []
    seen: set[tuple[ListingSource, str]] = set()
    declared: int | None = None
    parts = text_parts(msg)
    html_parts = [c for s, c in parts if s == "html"]
    for content in html_parts or [c for _s, c in parts]:  # prefer HTML (titles/prices live in cards)
        for ref in extract_listing_refs(content, default_source=default):
            if (ref.source, ref.listing_id) not in seen:
                seen.add((ref.source, ref.listing_id))
                refs.append(ref)
        declared = declared if declared is not None else declared_new_count(content)
    rows = refs_to_raw_listings(refs, observed_at=observed_at)
    rows = [row.model_copy(update={"extra": {**row.extra, "mail_kind": kind.value}}) for row in rows]
    warning = None
    if declared is not None and declared > len(refs):
        warning = (f"E-postada {declared} yeni ilan yazıyor ama {len(refs)} ilan bağlantısı bulundu "
                   "(e-posta kısaltılmış olabilir).")
    return MailParse(kind=kind, refs=refs, rows=rows, declared=declared, warning=warning)
