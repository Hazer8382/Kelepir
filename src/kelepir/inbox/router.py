"""Mail router (spec 4.2). Owner: F (inputs).

Route by original sender/subject (forwarded mails keep the original From + HTML): arabam alert,
sahibinden alert, favourite price-drop/removed, MacroDroid push mail (subject ``[PUSH] {app}``,
body ``title\\ntext\\ntime``), unknown.

Push mails are recognised by the subject tag only (decision D6): ``[PUSH]`` or ``[KELEPIR-PUSH]``,
any case, also behind forward/reply prefixes (``Fwd:``, ``İlt:``, ``TR:`` ...). Never by sender:
MacroDroid sends them from the user's own Gmail account.

The real alert formats are not known yet (docs/research/sahibinden.json: 'The e-mail format ...
is unknown and needs a live test'), so routing relies on robust signals only: the original
sender's domain (Gmail auto-forward keeps ``From``; manual forwards carry a 'Forwarded message' /
'İletilen ileti' block or a message/rfc822 attachment), subject/body phrases, and listing links of
one marketplace in the body.
"""

from __future__ import annotations

import re
from email.message import EmailMessage, Message
from email.utils import getaddresses, parseaddr
from enum import StrEnum

from kelepir.core.enums import ListingSource
from kelepir.inbox.textutil import fold, html_to_text, text_parts, visible_text


class MailKind(StrEnum):
    ARABAM_ALERT = "arabam_alert"
    SAHIBINDEN_ALERT = "sahibinden_alert"
    FAVOURITE_PRICE_DROP = "favourite_price_drop"
    FAVOURITE_REMOVED = "favourite_removed"
    PUSH = "push"
    UNKNOWN = "unknown"


MARKETPLACE_KINDS = frozenset({MailKind.ARABAM_ALERT, MailKind.SAHIBINDEN_ALERT, MailKind.FAVOURITE_PRICE_DROP,
                               MailKind.FAVOURITE_REMOVED})

_SITE_DOMAINS: dict[str, ListingSource] = {"sahibinden.com": ListingSource.SAHIBINDEN, "arabam.com": ListingSource.ARABAM}
_FORWARD_MARKERS = (
    "forwarded message", "iletilen ileti", "iletilmis ileti", "begin forwarded message", "original message",
    "orijinal ileti", "ozgun ileti", "mensaje reenviado", "weitergeleitete nachricht",
)
_FROM_LINE = re.compile(r"^\s*[>*\s]*(?:from|kimden|gönderen|gonderen|de|von)\s*:\s*\**\s*(.+?)\s*$",
                        re.IGNORECASE | re.MULTILINE)
_SUBJECT_LINE = re.compile(r"^\s*[>*\s]*(?:subject|konu)\s*:\s*\**\s*(.+?)\s*$", re.IGNORECASE | re.MULTILINE)
_SUBJECT_PREFIX = re.compile(r"^\s*(?:(?:fwd?|fw|ilt|İlt|İLT|ılt|ynt|re|tr|wg|aw|rv)\s*:\s*)+", re.IGNORECASE)
_EMAIL_RE = re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+")
# '[PUSH]' (spec 4.2, docs/kurulum/04-macrodroid.md) and the older '[KELEPIR-PUSH]' tag.
_PUSH_SUBJECT = re.compile(r"^\s*\[\s*(?:kelepir[\s_-]*)?push\s*\]", re.IGNORECASE)
_LISTING_LINK = re.compile(r"(?:sahibinden\.com|arabam\.com)(?:/|%2F)+(?:[a-z]{2}(?:/|%2F)+)?(?:ilan|listing)",
                           re.IGNORECASE)

# Folded phrases (spec 4.2 favourite notifications vs saved-search alerts).
_REMOVED_PHRASES = ("yayindan kaldirildi", "yayinda degil", "yayindan kalkti", "ilan kaldirildi", "satildi",
                    "yayini sona erdi", "artik yayinda", "ilan silindi", "yayindan cikti")
_PRICE_DROP_PHRASES = ("fiyati dustu", "fiyat dusus", "fiyati degisti", "fiyat degisikligi", "fiyati guncellendi",
                       "fiyat guncelle", "indirime girdi", "fiyati azaldi", "fiyat alarmi", "fiyatinda indirim",
                       "fiyatinda degisiklik")
_ALERT_PHRASES = ("yeni ilan", "favori arama", "kayitli arama", "aramaniza uygun", "aramanizla eslesen",
                  "arama sonuc", "kriterlerinize uygun", "ilan bildirimi", "takip ettiginiz arama", "aramanizda",
                  "new listing", "saved search")
NOTIFICATION_PHRASES = _REMOVED_PHRASES + _PRICE_DROP_PHRASES + _ALERT_PHRASES


def _address(value: str | None) -> str | None:
    if not value:
        return None
    _name, addr = parseaddr(value)
    if not addr:
        match = _EMAIL_RE.search(value)
        addr = match.group(0) if match else ""
    addr = addr.strip().strip("<>").lower()
    return addr if "@" in addr else None


def decoded_subject(msg: Message) -> str:
    return re.sub(r"\s+", " ", str(msg.get("subject", "") or "")).strip()


def strip_subject_prefixes(subject: str) -> str:
    """'Fwd: İlt: Yeni ilanlar' -> 'Yeni ilanlar'."""
    return _SUBJECT_PREFIX.sub("", subject).strip()


def is_push_subject(subject: str | None) -> bool:
    """MacroDroid push mail: the subject starts with ``[PUSH]`` / ``[KELEPIR-PUSH]`` (any case),
    possibly behind forward/reply prefixes. The sender is never consulted (decision D6)."""
    text = re.sub(r"\s+", " ", subject or "").strip()
    return bool(_PUSH_SUBJECT.match(text) or _PUSH_SUBJECT.match(strip_subject_prefixes(text)))


def push_app_name(subject: str | None) -> str:
    """The app part of a push subject: 'Fwd: [PUSH] sahibinden.com' -> 'sahibinden.com'."""
    text = strip_subject_prefixes(re.sub(r"\s+", " ", subject or "").strip())
    return _PUSH_SUBJECT.sub("", text, count=1).strip()


def _forwarded_attachment(msg: Message) -> Message | None:
    for part in msg.walk():
        if part.get_content_type() == "message/rfc822":
            payload = part.get_payload()
            if isinstance(payload, list) and payload:
                return payload[0]
            if isinstance(payload, Message):
                return payload
    return None


def _forward_block(text: str) -> str | None:
    """Text from the first forward marker line on (Gmail EN/TR, Outlook, Apple Mail)."""
    lines = text.splitlines()
    for index, line in enumerate(lines):
        folded = fold(line)
        if any(marker in folded for marker in _FORWARD_MARKERS):
            return "\n".join(lines[index:])
    return None


def _forward_blocks(msg: Message) -> list[str]:
    """Forward blocks found in any text part (plain or HTML-as-text)."""
    blocks = []
    for subtype, content in text_parts(msg):
        text = html_to_text(content) if subtype == "html" else content
        if (block := _forward_block(text)) is not None:
            blocks.append(block)
    return blocks


def original_sender(msg: EmailMessage) -> str | None:
    """The original sender address (unwrapping forwarded messages)."""
    inner = _forwarded_attachment(msg)
    if inner is not None and (addr := _address(str(inner.get("from", "")))):
        return addr
    for block in _forward_blocks(msg):
        if (match := _FROM_LINE.search(block)) and (addr := _address(match.group(1))):
            return addr
    for header in ("x-original-from", "x-original-sender"):
        if addr := _address(str(msg.get(header, "") or "")):
            return addr
    return _address(str(msg.get("from", "") or ""))


def original_subject(msg: EmailMessage) -> str:
    """Subject of the original mail (forward prefixes and wrappers removed)."""
    inner = _forwarded_attachment(msg)
    if inner is not None and inner.get("subject"):
        return strip_subject_prefixes(decoded_subject(inner))
    for block in _forward_blocks(msg):
        if match := _SUBJECT_LINE.search(block):
            return strip_subject_prefixes(match.group(1))
    return strip_subject_prefixes(decoded_subject(msg))


def site_of_address(address: str | None) -> ListingSource | None:
    if not address or "@" not in address:
        return None
    domain = address.rsplit("@", 1)[1].lower().rstrip(".")
    for site_domain, source in _SITE_DOMAINS.items():
        if domain == site_domain or domain.endswith("." + site_domain):
            return source
    return None


def _sites_linked(msg: Message) -> set[ListingSource]:
    sites: set[ListingSource] = set()
    for _subtype, content in text_parts(msg):
        for match in _LISTING_LINK.finditer(content):
            sites.add(ListingSource.SAHIBINDEN if "sahibinden" in match.group(0).lower() else ListingSource.ARABAM)
    return sites


def mail_site(msg: EmailMessage) -> ListingSource | None:
    """sahibinden / arabam for marketplace mails (by original sender, else by its listing links)."""
    site = site_of_address(original_sender(msg))
    if site is not None:
        return site
    for address in (a for _n, a in getaddresses([str(msg.get("reply-to", "") or "")])):
        if site := site_of_address(address):
            return site
    linked = _sites_linked(msg)
    return next(iter(linked)) if len(linked) == 1 else None


def _alert_kind(site: ListingSource) -> MailKind:
    return MailKind.SAHIBINDEN_ALERT if site is ListingSource.SAHIBINDEN else MailKind.ARABAM_ALERT


def route(msg: EmailMessage) -> MailKind:
    """Classify a message."""
    subject = decoded_subject(msg)
    if is_push_subject(subject):
        return MailKind.PUSH
    site = mail_site(msg)
    if site is None:
        return MailKind.UNKNOWN
    folded_subject = fold(f"{subject} {original_subject(msg)}")
    if any(p in folded_subject for p in _REMOVED_PHRASES):
        return MailKind.FAVOURITE_REMOVED
    if any(p in folded_subject for p in _PRICE_DROP_PHRASES):
        return MailKind.FAVOURITE_PRICE_DROP
    if any(p in folded_subject for p in _ALERT_PHRASES):
        return _alert_kind(site)
    body = fold(visible_text(msg))[:20000]
    if any(p in body for p in _REMOVED_PHRASES):
        return MailKind.FAVOURITE_REMOVED
    if any(p in body for p in _PRICE_DROP_PHRASES):
        return MailKind.FAVOURITE_PRICE_DROP
    if site in _sites_linked(msg) or any(p in body for p in _ALERT_PHRASES):
        return _alert_kind(site)
    return MailKind.UNKNOWN


