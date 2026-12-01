"""Render an extension test fixture (HTML) to a ``sayfa.txt``-like text (extension/FORMAT.md).

Offline approximation of ``extension/lib/page-scripts.js`` (extractPage) + ``lib/compose.js``
(buildPageText) for the simple synthetic fixtures under ``extension/tests/fixtures``: visible
``innerText`` (CSS ``display:none`` from ``<style>`` simple/descendant class rules, ``hidden``
attribute, closed ``<details>``), hidden sections that match the damage keywords, the paint
diagram read from CSS classes, label/value fields and report-link candidates. Phone numbers are
scrubbed like ``lib/scrub.js``. No browser and no network: the URL is only a string.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import urljoin, urlsplit

SKIP = {"script", "style", "noscript", "template", "svg", "math", "canvas", "iframe", "object", "embed", "head",
        "link", "meta", "title", "select", "option", "optgroup", "datalist", "video", "audio", "img", "picture",
        "source", "track", "input", "textarea", "map", "area", "br", "hr", "wbr"}
INLINE = {"a", "abbr", "b", "bdi", "bdo", "big", "cite", "code", "data", "del", "dfn", "em", "font", "i", "ins", "kbd",
          "label", "mark", "nobr", "q", "s", "samp", "small", "span", "strong", "sub", "sup", "time", "tt", "u", "var"}
VOID = {"area", "base", "br", "col", "embed", "hr", "img", "input", "link", "meta", "source", "track", "wbr"}
HIDDEN_KEYWORDS = re.compile(r"boya|de[gğ][iıİ][sş]|lokal|or[iıİ]?j[iıİ]nal|tramer|e[kx]s?per|hasar|kaput|tavan", re.I)
REPORT_LINK = re.compile(r"e[kx]s?pertiz|expertise|rapor|report", re.I)
PDF_PATH = re.compile(r"\.pdf$|/expertise/\d", re.I)
DAMAGE_PARTS = {
    "front-bumper": "Ön Tampon", "front-hood": "Motor Kaputu", "roof": "Tavan",
    "front-right-mudguard": "Sağ Ön Çamurluk", "front-right-door": "Sağ Ön Kapı", "rear-right-door": "Sağ Arka Kapı",
    "rear-right-mudguard": "Sağ Arka Çamurluk", "front-left-mudguard": "Sol Ön Çamurluk",
    "front-left-door": "Sol Ön Kapı", "rear-left-door": "Sol Arka Kapı", "rear-left-mudguard": "Sol Arka Çamurluk",
    "rear-hood": "Bagaj Kapağı", "rear-bumper": "Arka Tampon",
}
DAMAGE_STATUSES = ((re.compile(r"^local-?painted", re.I), "Lokal boyalı"), (re.compile(r"^painted", re.I), "Boyalı"),
                   (re.compile(r"^changed", re.I), "Değişmiş"), (re.compile(r"^original", re.I), "Orijinal"))
_SEP = r"[ \t.\-]"
_AREA = r"[2-58]\d{2}"
PHONE_RE = re.compile(
    rf"(?<![\d+])(?:\(?(?:\+|00){_SEP}?90\)?{_SEP}{{0,2}}\(?0?{_SEP}?\(?{_AREA}\)?|90{_SEP}?\(?5\d{{2}}\)?"
    rf"|\(?0{_SEP}{{0,2}}\(?{_AREA}\)?|\(?5\d{{2}}\)?){_SEP}{{0,2}}\d{{3}}{_SEP}?\d{{2}}{_SEP}?\d{{2}}(?!\d)"
)
PHONE_PLACEHOLDER = "[telefon silindi]"


def scrub_phones(text: str) -> str:
    return PHONE_RE.sub(PHONE_PLACEHOLDER, text or "")


def collapse(text: str) -> str:
    return " ".join(str(text or "").split())


# --------------------------------------------------------------------------- DOM


@dataclass
class Node:
    tag: str
    attrs: dict[str, str]
    parent: Node | None = None
    children: list[Node | str] = field(default_factory=list)

    @property
    def classes(self) -> list[str]:
        return (self.attrs.get("class") or "").split()

    def iter(self):  # noqa: ANN201 - generator of Nodes
        yield self
        for child in self.children:
            if isinstance(child, Node):
                yield from child.iter()


class _Builder(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.root = Node("#document", {})
        self.cur = self.root

    def handle_starttag(self, tag, attrs):  # noqa: ANN001
        node = Node(tag, {k: (v if v is not None else "") for k, v in attrs}, parent=self.cur)
        self.cur.children.append(node)
        if tag not in VOID:
            self.cur = node

    def handle_endtag(self, tag):  # noqa: ANN001
        node = self.cur
        while node is not None and node.tag != tag:
            node = node.parent
        if node is not None and node.parent is not None:
            self.cur = node.parent

    def handle_data(self, data):  # noqa: ANN001
        self.cur.children.append(data)


def parse_html(html: str) -> Node:
    builder = _Builder()
    builder.feed(html)
    return builder.root


def _hidden_selectors(root: Node) -> list[list[str]]:
    sels: list[list[str]] = []
    for node in root.iter():
        if node.tag != "style":
            continue
        css = "".join(c for c in node.children if isinstance(c, str))
        for selector, body in re.findall(r"([^{}]+)\{([^}]*)\}", css):
            if re.search(r"display\s*:\s*none", body):
                for sel in selector.split(","):
                    sels.append(sel.split())
    return sels


def _simple_match(node: Node, simple: str) -> bool:
    tag, _, cls = simple.partition(".")
    if tag and tag != node.tag:
        return False
    return not cls or all(c in node.classes for c in cls.split("."))


def _matches(node: Node, selector: list[str]) -> bool:
    if not selector or not _simple_match(node, selector[-1]):
        return False
    anc = node.parent
    for simple in reversed(selector[:-1]):
        while anc is not None and not _simple_match(anc, simple):
            anc = anc.parent
        if anc is None:
            return False
        anc = anc.parent
    return True


def self_hidden(node: Node, sels: list[list[str]]) -> bool:
    if "hidden" in node.attrs or re.search(r"display\s*:\s*none", node.attrs.get("style", "")):
        return True
    if node.parent is not None and node.parent.tag == "details" and "open" not in node.parent.attrs \
            and node.tag != "summary":
        return True
    return any(_matches(node, sel) for sel in sels)


# --------------------------------------------------------------------------- text


def inner_text(node: Node, sels: list[list[str]], *, respect_hidden: bool = True) -> str:
    """Rough innerText: block boundaries -> new lines, table cells -> tabs, inline runs joined."""
    out: list[str] = []

    def walk(n: Node | str) -> None:
        if isinstance(n, str):
            out.append(re.sub(r"\s+", " ", n))
            return
        if n.tag in SKIP:
            if n.tag == "br":
                out.append("\n")
            return
        if respect_hidden and self_hidden(n, sels):
            return
        block = n.tag not in INLINE
        if block:
            out.append("\n")
        for child in n.children:
            walk(child)
        if n.tag in ("td", "th"):
            out.append("\t")
        if block:
            out.append("\n")

    for child in node.children:
        walk(child)
    lines = [re.sub(r"[ ]+", " ", line).strip(" ") for line in "".join(out).split("\n")]
    text = "\n".join(line.strip() for line in lines)
    return re.sub(r"\n{2,}", "\n", text).strip()


def block_text(node: Node) -> str:
    """Text of a (hidden) subtree with a line per block (page-scripts.js blockText)."""
    lines: list[str] = []
    current: list[str] = []
    last_block: Node | None = None

    def block_of(n: Node) -> Node:
        p = n
        while p.parent is not None and p.tag in INLINE and p is not node:
            p = p.parent
        return p

    def walk(n: Node | str, owner: Node) -> None:
        nonlocal current, last_block
        if isinstance(n, str):
            t = collapse(n)
            if not t:
                return
            blk = block_of(owner)
            if current and blk is not last_block:
                lines.append(" ".join(current))
                current = []
            current.append(t)
            last_block = blk
            return
        if n.tag in SKIP:
            return
        for child in n.children:
            walk(child, n)

    walk(node, node.parent or node)
    if current:
        lines.append(" ".join(current))
    return "\n".join(lines)


def hidden_sections(root: Node, sels: list[list[str]], visible: str) -> list[str]:
    body = next((n for n in root.iter() if n.tag == "body"), root)
    roots: list[Node] = []
    stack = [body]
    while stack:
        el = stack.pop()
        for child in el.children:
            if not isinstance(child, Node) or child.tag in SKIP:
                continue
            (roots if self_hidden(child, sels) else stack).append(child)
    order = {id(n): i for i, n in enumerate(body.iter())}
    roots.sort(key=lambda n: order.get(id(n), 0))
    blocks = [block_text(r) for r in roots]
    blocks = [b[:4000] for b in blocks if b and HIDDEN_KEYWORDS.search(b)]
    norm_visible = collapse(visible).lower()
    kept: list[str] = []
    for b in sorted(blocks, key=len, reverse=True):
        key = collapse(b).lower()
        if not key or key in norm_visible or any(key in collapse(k).lower() for k in kept):
            continue
        kept.append(b)
    return sorted(kept, key=lambda b: blocks.index(b))


def damage_lines(root: Node) -> list[str]:
    found: dict[str, str] = {}
    for el in root.iter():
        if len(el.classes) < 2:
            continue
        part = next((c for c in el.classes if c in DAMAGE_PARTS), None)
        status = next((label for c in el.classes if c != part for rx, label in DAMAGE_STATUSES if rx.search(c)), None)
        if part and status and part not in found:
            found[part] = status
    return [f"{DAMAGE_PARTS[p]}: {s}" for p, s in found.items()] if len(found) >= 3 else []


def fields(root: Node) -> list[tuple[str, str]]:
    out: list[tuple[str, str]] = []

    def text_of(n: Node) -> str:
        return collapse(block_text(n).replace("\n", " "))

    def add(k: str, v: str) -> None:
        key, value = re.sub(r"\s*:$", "", collapse(k)), collapse(v)
        if key and value and len(key) <= 60 and len(value) <= 300 and re.search(r"[^\W\d_]", key) \
                and (key, value) not in out:
            out.append((key, value))

    for el in root.iter():
        kids = [c for c in el.children if isinstance(c, Node)]
        if el.tag == "dt" and el.parent is not None:
            sibs = [c for c in el.parent.children if isinstance(c, Node)]
            idx = sibs.index(el)
            if idx + 1 < len(sibs) and sibs[idx + 1].tag == "dd":
                add(text_of(el), text_of(sibs[idx + 1]))
        elif el.tag == "li" and len(kids) == 2 and kids[0].tag in ("strong", "b", "label", "dt", "th"):
            add(text_of(kids[0]), text_of(kids[1]))
        elif el.tag == "tr" and len(kids) == 2 and kids[0].tag in ("td", "th"):
            add(text_of(kids[0]), text_of(kids[1]))
    return out


def report_links(root: Node, base_url: str) -> tuple[list[str], list[str]]:
    """(pdf downloads, other report links) like planReportLinks (max 3 PDFs, 5 candidates)."""
    page = base_url.split("#")[0]
    found: list[tuple[str, bool, int]] = []
    for el in root.iter():
        raw, tag = None, el.tag
        if tag == "a":
            raw = el.attrs.get("href")
        elif tag in ("iframe", "embed"):
            raw = el.attrs.get("src")
        elif tag == "object":
            raw = el.attrs.get("data")
        if not raw:
            continue
        url = urljoin(base_url, raw).split("#")[0]
        if urlsplit(url).scheme not in ("http", "https") or url == page or any(u == url for u, _p, _r in found):
            continue
        pdf = bool(PDF_PATH.search(urlsplit(url).path)) or "pdf" in (el.attrs.get("type") or "").lower()
        if not pdf and not REPORT_LINK.search(url):
            continue
        found.append((url, pdf, 0 if pdf else (1 if tag != "a" else 2)))
    found.sort(key=lambda item: item[2])
    found = found[:5]
    downloads = [u for u, pdf, _r in found if pdf][:3]
    return downloads, [u for u, _pdf, _r in found if u not in downloads]


def render_sayfa_txt(html: str, *, url: str, site: str, listing_id: str | None, note: str = "",
                     captured_at: str = "2026-11-29T21:30:05+03:00") -> str:
    root = parse_html(html)
    sels = _hidden_selectors(root)
    title_node = next((n for n in root.iter() if n.tag == "title"), None)
    title = collapse("".join(c for c in title_node.children if isinstance(c, str))) if title_node else ""
    body = next((n for n in root.iter() if n.tag == "body"), root)
    visible = inner_text(body, sels)
    hidden = hidden_sections(root, sels, visible)
    damage = damage_lines(root)
    pairs = fields(root)
    _downloads, links = report_links(root, url)
    one_line = " / ".join(line.strip() for line in note.splitlines() if line.strip())
    lines = [
        f"URL: {url}",
        f"Başlık: {collapse(scrub_phones(title)) or '-'}",
        f"Yakalama zamanı: {captured_at}",
        f"Kullanıcı notu: {scrub_phones(one_line) or '-'}",
        f"Site: {site}",
        f"İlan no: {listing_id or '-'}",
        "",
        "--- SAYFA METNİ ---",
        re.sub(r"\n{3,}", "\n\n", scrub_phones(visible)).strip(),
    ]
    if hidden:
        lines += ["", "--- GİZLİ BÖLÜMLER ---"]
        for i, text in enumerate(hidden, start=1):
            lines += [f"[{i}]", scrub_phones(text)]
    if damage:
        lines += ["", "--- HASAR ŞEMASI (sayfa kodundan) ---", *damage]
    if pairs:
        lines += ["", "--- ALANLAR ---", *(f"{scrub_phones(k)}: {scrub_phones(v)}" for k, v in pairs)]
    if links:
        lines += ["", "--- RAPOR BAĞLANTILARI ---", *links]
    return "\n".join(lines) + "\n"


# The extension's own test constants (extension/tests/runner.js); strings only, never fetched.
FIXTURES = {
    "ext_sahibinden": {
        "file": "extension/tests/fixtures/listing-sahibinden-like.html",
        "url": "https://www.sahibinden.com/ilan/vasita-otomobil-toyota-corolla-1-8-hybrid-flame-x-pack-1310352887/detay",
        "site": "sahibinden", "listing_id": "1310352887",
        "note": "Satıcı kaput orijinal dedi.\nTel 0532 999 88 77",
    },
    "ext_arabam": {
        "file": "extension/tests/fixtures/listing-arabam-like.html",
        "url": "https://www.arabam.com/ilan/galeriden-satilik-renault-megane-1-3-tce-touch/temiz-megane-edc/45794833",
        "site": "arabam", "listing_id": "45794833", "note": "",
    },
    "ext_renew": {
        "file": "extension/tests/fixtures/listing-renew-like.html",
        "url": "https://renewturkiye.com/ilan/renault-megane-sedan-1.3-tce-joy-365345",
        "site": "renew", "listing_id": "365345", "note": "",
    },
}


def render_fixture(key: str, repo: Path) -> str:
    spec = FIXTURES[key]
    html = (repo / spec["file"]).read_text(encoding="utf-8")
    return render_sayfa_txt(html, url=spec["url"], site=spec["site"], listing_id=spec["listing_id"], note=spec["note"])


if __name__ == "__main__":
    import sys

    repo = Path(__file__).resolve().parents[2]
    for key in sys.argv[1:] or list(FIXTURES):
        print(f"########## {key}\n{render_fixture(key, repo)}")
