"""Link handling (spec 4.1, 1.1). Owner: F (inputs).

Allowlisted corporate domains (renewturkiye.com, toyota.com.tr, otokocikinciel.com; since 2026-11-29
also fordikinciel.com, otoshops.com, intercity2.com, ikinciel.nissan.com.tr) -> fetch & parse via
the corporate source. sahibinden/arabam links -> NEVER fetched: parse the listing ID
and slug words from the URL string, look the listing up in the DB and reply within 10 s with a
checklist: bilgi tablosu, boya/değişen şeması, açıklama, ekspertiz — 'dosya olarak gönder'.

Gözcü (decisions.md U12, U20, U22): since 2026-11-30 the user's own Chrome in the Gözcü VM watches
only sahibinden and arabam. The hosts of the Gözcü sites the user removed stay refused by every HTTP
client of the app (built into ``kelepir.net.http.NEVER_FETCH_DOMAINS``; app.main also passes
:data:`BROWSER_ONLY_FETCH_DENYLIST` as ``extra_denylist``); their links are ``kind='marketplace'``
links of source ``other`` (never fetchable, no listing ID).

Everything here is pure string processing: no network, no DB. The caller (pipeline / Telegram
handler) looks up ``repo.find_listing(db, info.source, info.listing_id)`` and passes the result to
:func:`checklist_message`; corporate detail links (``fetchable``) are fetched through the matching
``kelepir.sources`` class.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Sequence
from typing import Literal
from urllib.parse import unquote, urlsplit

from pydantic import Field

from kelepir.core.enums import ListingSource, SellerType, Visibility
from kelepir.core.models import Evaluation, KModel, Listing
from kelepir.core.timeutil import to_tr
from kelepir.net.http import BROWSER_ONLY_DOMAINS as REMOVED_GOZCU_HOSTS
from kelepir.net.http import is_forbidden_host

# Domain -> source. Subdomains match too (www., m., ekspertiz. ...).
MARKETPLACE_DOMAINS: dict[str, ListingSource] = {
    "sahibinden.com": ListingSource.SAHIBINDEN,
    "shbdn.com": ListingSource.SAHIBINDEN,  # sahibinden static CDN (also in the HTTP denylist)
    "shbd.io": ListingSource.SAHIBINDEN,  # sahibinden's share short links (HTTP denylist too; no ID in the URL)
    "arabam.com": ListingSource.ARABAM,
}
# Gözcü sites besides the marketplaces above: none since decisions.md U22 (the Gözcü watches only
# sahibinden and arabam); the name stays for callers that check it.
BROWSER_ONLY_DOMAINS: dict[str, ListingSource] = {}
# Hosts the app's HTTP clients refuse on top of the sahibinden.com / arabam.com / shbdn.com denylist:
# the removed Gözcü sites (built into kelepir.net.http as well; app.main passes this tuple as
# make_async_client ``extra_denylist`` too, the denylist can only grow).
BROWSER_ONLY_FETCH_DENYLIST: tuple[str, ...] = tuple(REMOVED_GOZCU_HOSTS)
CORPORATE_DOMAINS: dict[str, ListingSource] = {
    "renewturkiye.com": ListingSource.RENEW,
    "toyota.com.tr": ListingSource.TOYOTA,
    "otokocikinciel.com": ListingSource.OTOKOC,
    "fordikinciel.com": ListingSource.FORD2EL,
    "otoshops.com": ListingSource.OTOSHOPS,
    "intercity2.com": ListingSource.INTERCITY,
    "ikinciel.nissan.com.tr": ListingSource.NISSAN_NIC,
}
# Paths the corporate robots.txt files disallow (docs/research/arabam_and_others.json,
# verify_arabam_and_others.json, more_sources.json): never fetched even when a user sends such a link.
CORPORATE_DISALLOWED_PATHS: dict[ListingSource, tuple[str, ...]] = {
    ListingSource.RENEW: ("/login", "/favorites", "/profile", "/car/compare"),
    ListingSource.TOYOTA: ("/api/", "/search"),
    ListingSource.OTOKOC: ("/api/", "/ilan-olustur"),
    ListingSource.FORD2EL: ("/arama", "/arac-karsilastir"),
    ListingSource.OTOSHOPS: ("/tum-arabalar", "/arabam-ne-kadar-eder-test"),
}
# Sources added 2026-11-29: their detail links are fetched without query string / fragment (Otoshops'
# robots.txt disallows '*?*'; the others never need one).
QUERYLESS_SOURCES = frozenset({ListingSource.FORD2EL, ListingSource.OTOSHOPS, ListingSource.INTERCITY,
                               ListingSource.NISSAN_NIC})

SOURCE_LABELS: dict[ListingSource, str] = {
    ListingSource.SAHIBINDEN: "sahibinden.com",
    ListingSource.ARABAM: "arabam.com",
    ListingSource.RENEW: "Renew",
    ListingSource.TOYOTA: "Toyota Xchange",
    ListingSource.OTOKOC: "Otokoç 2. El",
    ListingSource.FORD2EL: "Ford 2.El",
    ListingSource.OTOSHOPS: "Otoshops",
    ListingSource.INTERCITY: "Intercity 2.El",
    ListingSource.NISSAN_NIC: "Nissan İkinci El (NIC)",
    ListingSource.USER: "kullanıcı",
    ListingSource.OTHER: "diğer",
}

_URL_RE = re.compile(r"(?:https?://|www\.)[^\s<>\"'`{}|\\^\[\]]+", re.IGNORECASE)
_BARE_DOMAIN_RE = re.compile(
    r"(?<![\w./@-])(?:[a-z0-9-]+\.)*(?:sahibinden\.com|shbd\.io|arabam\.com|renewturkiye\.com|toyota\.com\.tr|"
    r"otokocikinciel\.com|fordikinciel\.com|otoshops\.com|intercity2\.com|ikinciel\.nissan\.com\.tr)"
    r"/[^\s<>\"'`{}|\\^\[\]]*",
    re.IGNORECASE,
)
_TRAILING_PUNCT = ".,;:!?'\"»›>…"

# sahibinden: /ilan/<slug>-<id>/detay, /ilan/<id>, /en/listing/<slug>-<id>/detail (IDs ~10 digits)
_SAHIBINDEN_DETAIL = re.compile(r"/(?:ilan|listing)/(?:(?P<slug>[^/?#]*)-)?(?P<id>\d{6,12})(?=/|$)", re.IGNORECASE)
# arabam: /ilan/<seller>-satilik-<make-model-version>/<title-slug>/<id> or /ilan/<id> (8 digits)
_ARABAM_DETAIL = re.compile(
    r"/ilan/(?:(?P<a>[^/?#]+)/)?(?:(?P<b>[^/?#]+)/)?(?P<id>\d{6,10})(?=/|$)", re.IGNORECASE
)
# Renew / Otokoç: /ilan/<slug>-<id>
_SLUG_ID_DETAIL = re.compile(r"^/ilan/(?P<slug>[^/?#]+)-(?P<id>\d{3,10})/?$", re.IGNORECASE)
# Toyota: /ikinci-el/arac-detay.<slug>-<uuid>
_TOYOTA_DETAIL = re.compile(
    r"^/ikinci-el/arac-detay\.(?P<slug>.+?)-(?P<id>[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})/?$",
    re.IGNORECASE,
)
# Ford 2.El / Otoshops (B2EL): /<make>-<model>-<version>-<year>-[<body>-<fuel>|ikinci-el]-araba-<id>
_B2EL_DETAIL = re.compile(r"^/(?P<slug>[a-z0-9_-]+?)-araba-(?P<id>\d{3,10})/?$", re.IGNORECASE)
# Intercity: /arac/<no>/<slug>; Nissan NIC: /ikinci-el-detay/<slug>-<id>
_INTERCITY_DETAIL = re.compile(r"^/arac/(?P<id>\d{3,10})(?:/(?P<slug>[^/?#]*))?/?$", re.IGNORECASE)
_NISSAN_DETAIL = re.compile(r"^/ikinci-el-detay/(?P<slug>[^/?#]+)-(?P<id>\d{3,10})/?$", re.IGNORECASE)
_CORPORATE_DETAIL: dict[ListingSource, re.Pattern[str]] = {
    ListingSource.TOYOTA: _TOYOTA_DETAIL,
    ListingSource.FORD2EL: _B2EL_DETAIL,
    ListingSource.OTOSHOPS: _B2EL_DETAIL,
    ListingSource.INTERCITY: _INTERCITY_DETAIL,
    ListingSource.NISSAN_NIC: _NISSAN_DETAIL,
}

_GENERIC_SLUG_WORDS = frozenset(
    {"vasita", "otomobil", "ilan", "detay", "satilik", "listing", "detail", "vehicles", "cars", "arazi", "suv",
     "pickup", "arac", "ikinci", "el"}
)
_ARABAM_SELLER_PREFIXES: tuple[tuple[str, SellerType], ...] = (
    ("sahibinden-satilik-", SellerType.PRIVATE),
    ("galeriden-satilik-", SellerType.GALLERY),
    ("yetkili-bayiden-satilik-", SellerType.GALLERY),
)


class LinkInfo(KModel):
    url: str
    kind: Literal["marketplace", "corporate", "other"]
    source: ListingSource = ListingSource.OTHER
    listing_id: str | None = None
    slug_words: list[str] = Field(default_factory=list)
    fetchable: bool = False
    seller_hint: SellerType | None = None  # arabam slugs say 'sahibinden-satilik' / 'galeriden-satilik'

    @property
    def is_marketplace(self) -> bool:
        return self.kind == "marketplace"


# --------------------------------------------------------------------------- extraction


def _strip_trailing(url: str) -> str:
    while url and url[-1] in _TRAILING_PUNCT:
        url = url[:-1]
    # Drop unbalanced closing brackets ("(bkz. https://x.com/a)").
    for opening, closing in (("(", ")"), ("[", "]"), ("{", "}")):
        while url.endswith(closing) and url.count(closing) > url.count(opening):
            url = url[:-1]
    return url


def _with_scheme(url: str) -> str:
    return url if re.match(r"^https?://", url, re.IGNORECASE) else "https://" + url


def extract_links(text: str) -> list[str]:
    """All http(s) URLs in a text, in order, de-duplicated.

    Also picks up scheme-less ``www.`` links and bare links to the known marketplace/corporate
    domains (``sahibinden.com/ilan/...``); those get an ``https://`` prefix.
    """
    if not text:
        return []
    spans: list[tuple[int, int, str]] = []
    for match in _URL_RE.finditer(text):
        spans.append((match.start(), match.end(), match.group(0)))
    for match in _BARE_DOMAIN_RE.finditer(text):
        if not any(start <= match.start() < end for start, end, _ in spans):
            spans.append((match.start(), match.end(), match.group(0)))
    spans.sort()
    seen: set[str] = set()
    out: list[str] = []
    for _start, _end, raw in spans:
        url = _with_scheme(_strip_trailing(raw))
        if urlsplit(url).hostname and url not in seen:
            seen.add(url)
            out.append(url)
    return out


# --------------------------------------------------------------------------- parsing


def _domain_match(host: str, table: dict[str, ListingSource]) -> ListingSource | None:
    for domain, source in table.items():
        if host == domain or host.endswith("." + domain):
            return source
    return None


def _join_digit_pairs(words: list[str]) -> list[str]:
    """arabam/sahibinden slugs write '1.8' as '1-8': ['1', '8'] -> ['1.8']."""
    out: list[str] = []
    i = 0
    while i < len(words):
        if i + 1 < len(words) and len(words[i]) == 1 and words[i].isdigit() and len(words[i + 1]) == 1 \
                and words[i + 1].isdigit():
            out.append(f"{words[i]}.{words[i + 1]}")
            i += 2
        else:
            out.append(words[i])
            i += 1
    return out


def slug_words(*slugs: str | None) -> list[str]:
    """Lower-case words of URL slugs without generic words, digit pairs joined, de-duplicated."""
    words: list[str] = []
    for slug in slugs:
        if not slug:
            continue
        parts = [p for p in re.split(r"[-_+\s]+", unquote(slug).lower()) if p]
        words.extend(_join_digit_pairs(parts))
    seen: set[str] = set()
    out = []
    for word in words:
        if word in _GENERIC_SLUG_WORDS or word in seen:
            continue
        seen.add(word)
        out.append(word)
    return out


def _parse_sahibinden(path: str) -> tuple[str | None, list[str]]:
    match = _SAHIBINDEN_DETAIL.search(path)
    if match:
        return match.group("id"), slug_words(match.group("slug"))
    # Search pages (/toyota-corolla?...) carry model words but no listing ID.
    first = path.strip("/").split("/")[0] if path.strip("/") else ""
    return None, slug_words(first)


def _parse_arabam(path: str) -> tuple[str | None, list[str], SellerType | None]:
    match = _ARABAM_DETAIL.search(path)
    seller: SellerType | None = None
    if not match:
        first = path.strip("/").split("/")[-1] if path.strip("/") else ""
        return None, slug_words(first), None
    first, second = match.group("a"), match.group("b")
    if first:
        lowered = first.lower()
        for prefix, hint in _ARABAM_SELLER_PREFIXES:
            if lowered.startswith(prefix):
                seller = hint
                first = first[len(prefix):]
                break
    return match.group("id"), slug_words(first, second), seller


def is_browser_only_url(url: str) -> bool:
    """True for a link the app never requests: sahibinden/arabam/shbdn and the hosts of the removed
    Gözcü sites (the kelepir.net.http denylist)."""
    host = (urlsplit(_with_scheme(str(url or "").strip())).hostname or "").lower().rstrip(".")
    return bool(host) and (_domain_match(host, MARKETPLACE_DOMAINS) is not None or is_forbidden_host(host))


def _parse_corporate(source: ListingSource, path: str) -> tuple[str | None, list[str], bool]:
    """(listing_id, slug_words, is_detail) for a corporate URL path."""
    match = _CORPORATE_DETAIL.get(source, _SLUG_ID_DETAIL).match(path)
    if not match:
        return None, slug_words(path.strip("/").split("/")[-1] if path.strip("/") else ""), False
    return match.group("id").lower(), slug_words(match.group("slug")), True


def is_disallowed_path(source: ListingSource, path: str) -> bool:
    """True for robots.txt-disallowed paths of a corporate source."""
    lowered = path.lower()
    return any(lowered.startswith(prefix) for prefix in CORPORATE_DISALLOWED_PATHS.get(source, ()))


def parse_link(url: str, *, corporate_domains: Sequence[str] | None = None) -> LinkInfo:
    """Classify a URL and parse the platform listing ID (no network).

    sahibinden: ~10-digit ID in ``/ilan/...-<id>/detay`` or ``/ilan/<id>``; arabam: 8-digit ID at
    the end of ``/ilan/.../<id>``; a link to any other denied host (the removed Gözcü sites) is a
    ``marketplace`` link of source ``other`` without an ID. ``fetchable`` is True only for corporate
    detail pages (never for marketplace links, robots-disallowed paths or unknown sites).
    ``corporate_domains`` (``settings.http.corporate_domains``) can narrow the corporate allowlist.
    """
    text = _strip_trailing(url.strip())
    full = _with_scheme(text)
    parts = urlsplit(full)
    host = (parts.hostname or "").lower().rstrip(".")
    path = parts.path or "/"

    marketplace = _domain_match(host, MARKETPLACE_DOMAINS)
    if marketplace is not None or is_forbidden_host(host):
        source = marketplace or ListingSource.OTHER
        seller: SellerType | None = None
        if source is ListingSource.ARABAM:
            listing_id, words, seller = _parse_arabam(path)
        elif source is ListingSource.SAHIBINDEN and not host.endswith(("shbdn.com", "shbd.io")):
            listing_id, words = _parse_sahibinden(path)
        else:
            listing_id, words = None, []
        return LinkInfo(url=full, kind="marketplace", source=source, listing_id=listing_id, slug_words=words,
                        fetchable=False, seller_hint=seller)

    corporate = _domain_match(host, CORPORATE_DOMAINS)
    if corporate is not None and corporate_domains is not None:
        allowed = {d.lower().rstrip(".") for d in corporate_domains}
        if not any(host == d or host.endswith("." + d) for d in allowed):
            corporate = None
    if corporate is not None:
        listing_id, words, is_detail = _parse_corporate(corporate, path)
        fetchable = (
            is_detail
            and _is_main_host(host, corporate)
            and parts.scheme in ("http", "https")
            and not is_disallowed_path(corporate, path)
        )
        url = f"{parts.scheme}://{parts.netloc}{path}" if corporate in QUERYLESS_SOURCES else full
        return LinkInfo(url=url, kind="corporate", source=corporate, listing_id=listing_id, slug_words=words,
                        fetchable=fetchable)

    return LinkInfo(url=full, kind="other", source=ListingSource.OTHER, fetchable=False)


def _is_main_host(host: str, source: ListingSource) -> bool:
    """Only the site itself (``domain`` or ``www.domain``) serves listing pages, not other subdomains."""
    for domain, src in CORPORATE_DOMAINS.items():
        if src is source:
            return host in (domain, f"www.{domain}")
    return False


def parse_links(urls: Iterable[str]) -> list[LinkInfo]:
    """Parse several URLs, de-duplicated by (source, listing ID) or URL, order kept."""
    seen: set[tuple[str, str]] = set()
    out: list[LinkInfo] = []
    for url in urls:
        info = parse_link(url)
        key = (info.source.value, info.listing_id) if info.listing_id else ("url", info.url)
        if key in seen:
            continue
        seen.add(key)
        out.append(info)
    return out


# --------------------------------------------------------------------------- messages


def format_tl(amount: int | None) -> str:
    """'1.195.000 TL' (Turkish thousands separator); '?' when unknown."""
    if amount is None:
        return "fiyat ?"
    return f"{amount:,}".replace(",", ".") + " TL"


_VISIBILITY_TR: dict[Visibility, str] = {
    Visibility.ALERT_ONLY: "e-posta/bildirim satırı",
    Visibility.FULL_INVENTORY: "kurumsal envanter",
    Visibility.USER_SUBMITTED: "senin gönderdiğin",
}

CHECKLIST_LINES: tuple[str, ...] = (
    "1. Bilgi tablosu (fiyat, yıl, km, vites, yakıt, Ağır Hasar Kayıtlı, Kimden)",
    "2. Boya/değişen şeması",
    "3. Açıklama metni (kopyalayıp yapıştırman da olur)",
    "4. Ekspertiz raporu (PDF ya da fotoğraf), varsa",
)


def _known_lines(known: Listing | None, last: Evaluation | None) -> list[str]:
    if known is None:
        return ["Bu ilan henüz kayıtlarımda yok."]
    price = known.price.cash if known.price and known.price.cash is not None else (
        known.price.amount if known.price else None)
    parts = [known.car_label, format_tl(price) if price is not None else None]
    seen = to_tr(known.first_seen).strftime("%d.%m %H:%M") if known.first_seen else None
    lines = ["📌 Bu ilanı tanıyorum: " + " · ".join(p for p in parts if p)]
    if seen:
        lines.append(f"İlk görülme: {seen} ({_VISIBILITY_TR.get(known.visibility, known.visibility.value)})")
    if last is not None:
        if last.category is not None:
            reason = "; ".join(r.message for r in last.reasons[:2] if r.message)
            lines.append(f"Ön karar: {last.category.label_tr}" + (f" — {reason}" if reason else ""))
        elif last.filter_result.failed_step is not None:
            reason = last.filter_result.reasons[0].message if last.filter_result.reasons else ""
            lines.append(f"Ön karar: filtrede elendi ({last.filter_result.failed_step.value})"
                         + (f" — {reason}" if reason else ""))
    return lines


def _join_lines(lines: Sequence[str]) -> str:
    """Join with newlines, collapsing runs of blank lines and trimming blank ends."""
    out: list[str] = []
    for line in lines:
        if not line and (not out or not out[-1]):
            continue
        out.append(line)
    while out and not out[-1]:
        out.pop()
    return "\n".join(out)


def checklist_message(info: LinkInfo, known: Listing | None, last: Evaluation | None) -> str:
    """Turkish reply for a link: what we already know + what to send ('dosya olarak')."""
    label = SOURCE_LABELS.get(info.source, info.source.value)
    if info.kind == "marketplace":
        if info.source is ListingSource.OTHER:  # another denied host (a removed Gözcü site)
            label = (urlsplit(info.url).hostname or "bu site").lower().removeprefix("www.")
        lines = [f"🔗 {label} ilanı" + (f" · No {info.listing_id}" if info.listing_id else "")]
        if info.slug_words:
            lines.append("(" + " ".join(info.slug_words[:12]) + ")")
        if info.source in (ListingSource.SAHIBINDEN, ListingSource.ARABAM):
            lines.append("Bu bağlantıyı açmıyorum: sahibinden/arabam sayfaları hiçbir zaman otomatik çekilmez.")
        else:
            lines.append(f"Bu bağlantıyı açmıyorum: {label} sayfaları yalnız senin tarayıcında okunur; "
                         "sunucu bu siteye hiç istek göndermez.")
        if info.listing_id:
            lines.append("")
            lines.extend(_known_lines(known, last))
        else:
            lines.append("Bağlantıda ilan numarası bulamadım; ilan sayfasının bağlantısını ya da ekran görüntüsünü "
                         "gönder.")
        lines.append("")
        lines.append("Analiz için şunları DOSYA OLARAK gönder (fotoğraf olarak gönderirsen Telegram sıkıştırır, "
                     "yazılar okunmaz):")
        lines.extend(CHECKLIST_LINES)
        lines.append("Uzun sayfa için kaydırmalı ekran görüntüsü de olur; ben parçalara bölerim.")
        return _join_lines(lines)
    if info.kind == "corporate":
        if info.fetchable:
            lines = [f"🏢 {label} ilanı" + (f" · No {info.listing_id}" if info.listing_id else ""),
                     "Kurumsal kaynak: sayfayı çekip analiz ediyorum."]
            if known is not None:
                lines.extend(_known_lines(known, last))
            return _join_lines(lines)
        return (f"🏢 {label} bağlantısı bir ilan sayfası değil (ya da bu adres taranamaz). "
                "İlanın kendi sayfasının bağlantısını gönder.")
    return ("Bu siteyi desteklemiyorum (desteklenen: renewturkiye.com, toyota.com.tr, otokocikinciel.com, "
            "fordikinciel.com, otoshops.com, intercity2.com, ikinciel.nissan.com.tr). "
            "İlanın ekran görüntülerini ya da metnini gönder.")
