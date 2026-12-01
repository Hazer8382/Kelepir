"""Normalisation orchestration: RawListing -> NormalizedListing. Owner: A (normalize).

Steps: scrub PII from description -> map RawField keys to Listing fields -> price status ->
gearbox -> LPG -> keyword scan (title + description) -> model match -> facts (structured
damage, heavy-damage flag, tramer, LPG, keyword fact mappings, sided body-panel statements of
the free text via :mod:`kelepir.normalize.damage_text`) with ``source`` = the input's
FactSource (listing / corporate_json / alert_mail / photo ...).

Pure: no DB, no network. Keyword hits are returned as they are (rules read them, including
their seller questions); ``model_match`` carries the model/generation/year flags, questions and
data errors; ``NormalizedListing.flags`` carries the price-status notes. Gearbox, LPG and
cash-price questions are left to the rules, which derive them from the current state.
"""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from datetime import date, datetime
from typing import Any
from urllib.parse import unquote, urlsplit

from kelepir.config.schemas import ModelsFile
from kelepir.config.settings import Settings
from kelepir.core.enums import (
    Channel,
    FactField,
    FactSource,
    FilterStep,
    GearboxClass,
    ListingSource,
    LpgState,
    Part,
    PartStatus,
    PriceStatus,
    RawField,
    SellerType,
    Visibility,
)
from kelepir.core.hashing import short_hash
from kelepir.core.models import (
    Fact,
    Listing,
    NormalizedListing,
    PriceInfo,
    Question,
    RawListing,
    Reason,
    canonical_json,
)
from kelepir.core.timeutil import now
from kelepir.normalize.damage_text import LISTING_TEXT_PARTS, damage_facts_from_text, damage_section_facts
from kelepir.normalize.gearbox import classify_gearbox
from kelepir.normalize.generation import (
    AvailabilityFn,
    GenerationSignal,
    check_years,
    family_trims,
    identity_from_text,
    match_model,
)
from kelepir.normalize.keywords import KEYWORD_FACT_CONFIDENCE, KeywordEngine
from kelepir.normalize.lpg import detect_lpg
from kelepir.normalize.phrases import make_stream
from kelepir.normalize.price_status import (
    MIN_ASKING_PRICE_TL,
    MIN_PLAUSIBLE_TL,
    PRICE_SOURCE_ALERT,
    PRICE_SOURCE_IMAGE,
    PRICE_SOURCE_LABEL,
    PRICE_SOURCE_LABELS_TR,
    PRICE_SOURCE_PAGE,
    PRICE_SOURCE_ROW,
    PRICE_SOURCE_STRUCTURED,
    PRICE_SOURCE_TEXT,
    WEAK_PRICE_SOURCES,
    classify_price,
    is_non_price_label,
    parse_tl_amount,
    price_source_text,
)
from kelepir.normalize.text import compact, fold, fold_mapped, parse_int, parse_year, scrub_pii, tokenize
from kelepir.normalize.tramer_text import parse_tramer, parse_tramer_field

CASH_PRICE_QUESTION = Question(code="cash_price", text="Nakit (peşin) satış fiyatı nedir?", priority=10)

# --------------------------------------------------------------------------- pasted text

# Folded labels of sahibinden/arabam info tables -> RawField (docs/contracts.md 4.2: sahibinden
# 'Seri' -> model, 'Model' -> version).
_LABELS: dict[str, str] = {
    "marka": RawField.MAKE,
    "seri": RawField.MODEL,
    "model": RawField.VERSION,
    "versiyon": RawField.VERSION,
    "paket": RawField.PACKAGE,
    "donanim paketi": RawField.PACKAGE,
    "yil": RawField.YEAR,
    "model yili": RawField.YEAR,
    "ilk tescil": RawField.FIRST_REG_YEAR,
    "ilk tescil tarihi": RawField.FIRST_REG_YEAR,
    "ilk tescil yili": RawField.FIRST_REG_YEAR,
    "yakit": RawField.FUEL,
    "yakit tipi": RawField.FUEL,
    "yakit turu": RawField.FUEL,
    "vites": RawField.GEARBOX,
    "vites tipi": RawField.GEARBOX,
    "sanziman": RawField.GEARBOX,
    "arac durumu": RawField.CONDITION,
    "km": RawField.KM,
    "kilometre": RawField.KM,
    "kasa tipi": RawField.BODY,
    "kasa": RawField.BODY,
    "motor gucu": RawField.ENGINE_POWER,
    "motor hacmi": RawField.ENGINE_VOLUME,
    "cekis": RawField.DRIVE,
    "cekis tipi": RawField.DRIVE,
    "renk": RawField.COLOR,
    "garanti": RawField.WARRANTY,
    "garanti durumu": RawField.WARRANTY,
    "agir hasar kayitli": RawField.HEAVY_DAMAGE,
    "agir hasarli": RawField.HEAVY_DAMAGE,
    "agir hasar": RawField.HEAVY_DAMAGE,
    "plaka / uyruk": RawField.PLATE,
    "plaka uyruk": RawField.PLATE,
    "plaka no": RawField.PLATE,
    "plaka": RawField.PLATE,
    "uyruk": RawField.PLATE,
    "kimden": RawField.SELLER,
    "takas": RawField.SWAP,
    "takasa uygun": RawField.SWAP,
    "tramer": RawField.TRAMER,
    "tramer tutari": RawField.TRAMER,
    "ilan tarihi": RawField.LISTING_DATE,
    "il": RawField.CITY,
    "sehir": RawField.CITY,
    "ilce": RawField.DISTRICT,
    "ilan no": "listing_id",
    "ilan numarasi": "listing_id",
    "fiyat": "price",
}
_LABELS_BY_LENGTH = sorted(_LABELS, key=len, reverse=True)
# Compound report labels with an 'a / b' value (round 5: 'Yakıt / şanzıman  Benzin / Otomatik' left
# fuel and gearbox empty): folded label -> the single labels of the two parts (None = not stored;
# 'Tescil' is the latest registration date, only 'İlk tescil' is a field).
_COMPOUND_LABELS: dict[str, tuple[str | None, str | None]] = {
    "yakit / sanziman": ("yakit", "vites"),
    "yakit / sanziman tipi": ("yakit", "vites"),
    "yakit / vites": ("yakit", "vites"),
    "yakit tipi / vites tipi": ("yakit", "vites"),
    "yakit tipi / sanziman": ("yakit", "vites"),
    "motor hacmi / gucu": ("motor hacmi", "motor gucu"),
    "motor hacmi / guc": ("motor hacmi", "motor gucu"),
    "motor hacmi / motor gucu": ("motor hacmi", "motor gucu"),
    "tescil / ilk tescil": (None, "ilk tescil yili"),
    "tescil tarihi / ilk tescil": (None, "ilk tescil yili"),
    "tescil tarihi / ilk tescil tarihi": (None, "ilk tescil yili"),
}


def _compound_key(text: str) -> str:
    return re.sub(r"\s*/\s*", " / ", _label_key(text))


def _compound_line(line: str) -> tuple[str, str | None] | None:
    """('yakit / sanziman', 'Benzin / Otomatik') for a compound label line; (key, None) when the
    label stands alone (its value is on the next line); None for any other line."""
    key = _compound_key(line)
    if key in _COMPOUND_LABELS:
        return key, None
    match = re.match(r"^\s*([^:\t]{3,40}?)\s*(?::|\t+| {2,})\s*(.+?)\s*$", line)
    if match and (label := _compound_key(match.group(1))) in _COMPOUND_LABELS:
        return label, match.group(2)
    return None


def _compound_values(key: str, value: str) -> list[tuple[str, str]]:
    """The two parts of an 'a / b' value checked against their own labels (a wrong value is worse
    than none: a part that does not fit stays empty)."""
    parts = [p.strip() for p in value.split("/")]
    if len(parts) != 2:
        return []
    out: list[tuple[str, str]] = []
    for label, part in zip(_COMPOUND_LABELS[key], parts, strict=True):
        if label is not None and part and _value_ok(label, part):
            out.append((label, part))
    return out


_DESCRIPTION_HEADERS = {"aciklama", "ilan aciklamasi", "detayli bilgi", "aciklamalar"}
_PRICE_LINE = re.compile(r"^\s*(?:fiyat\s*[:=]?\s*)?[\d.,\s]{3,}\s*(?:tl|₺)\s*$", re.IGNORECASE)
_URL_RE = re.compile(r"https?://\S+|www\.\S+", re.IGNORECASE)
_SAHIBINDEN_ID = re.compile(r"sahibinden\.com/(?:ilan|listing)/(?:[^/?#\s]*-)?(\d{6,12})", re.IGNORECASE)
_ARABAM_ID = re.compile(r"arabam\.com/ilan/(?:[^/?#\s]+/)*?(\d{6,10})(?=[/?#\s]|$)", re.IGNORECASE)
# Labels only one platform uses (both have 'Marka', 'Seri', 'Model', 'Kimden').
_SAHIBINDEN_HINTS = {"agir hasar kayitli", "plaka / uyruk", "plaka uyruk", "km", "vites", "takas"}
_ARABAM_HINTS = {"kilometre", "vites tipi", "takasa uygun", "agir hasarli"}


def _label_key(text: str) -> str:
    folded = fold(text).strip().rstrip(":").strip()
    return re.sub(r"\s+", " ", folded)


# Page chrome copied together with a listing or report page (print / save / share / favourite /
# complaint buttons): never a value, a title or a location ('Yazdır / PDF kaydet' was read as the
# city 'Yazdır', listing 3394). Folded phrases; a line made only of them is dropped.
_UI_PHRASES = frozenset({
    "yazdir", "pdf kaydet", "pdf olarak kaydet", "pdf indir", "kaydet", "indir", "paylas", "ilani paylas",
    "favorilere ekle", "favorilerime ekle", "favorilerden cikar", "favorilerimden cikar", "sikayet et",
    "ilani sikayet et", "ilan sikayet", "mesaj gonder", "mesaj at", "telefonu goster", "numarayi goster",
    "kopyala", "linki kopyala", "baglantiyi kopyala", "tumunu gor", "devamini oku", "daha fazla goster", "kapat",
})
_UI_SPLIT = re.compile(r"\s*[/|·•]\s*")


def _is_ui_text(text: str) -> bool:
    """'Yazdır / PDF kaydet', 'Paylaş', 'Favorilere ekle', 'Şikayet et': buttons, not content."""
    parts = [" ".join(p.split()).strip(" .:!") for p in _UI_SPLIT.split(fold(text).strip())]
    parts = [p for p in parts if p]
    return bool(parts) and all(p in _UI_PHRASES for p in parts)


# Words that make a label line a longer, different label ('Paket içeriği', 'Yakıt durumu',
# 'Şanzıman kontrol İyi' of a report checklist, 'Marka / model'): a value never starts with one.
_LABEL_TAIL_WORDS = frozenset({
    "tipi", "turu", "cinsi", "icerigi", "gucu", "hacmi", "durumu", "bilgisi", "bilgileri", "detayi", "detaylari",
    "tarihi", "yili", "numarasi", "no", "kodu", "kontrol", "kontrolu", "kontrolleri", "testi", "sistemi",
    "secenegi", "secenekleri", "ozellikleri", "model", "marka", "seri", "versiyon", "sanziman", "yakit", "motor",
})
# Closed vocabularies: a fuel / gearbox value names one (a report's 'Yakıt sistemi sızdırmazlık
# kontrolü İyi' or 'Şanzıman yağ kaçakları İyi' is no fuel / gearbox). Stems of 3+ letters match a
# token's start ('benzinli', 'eat8'), shorter ones the whole token.
_FUEL_WORDS = ("benzin", "dizel", "motorin", "hibrit", "hybrid", "elektrik", "lpg", "cng", "hidrojen", "gasoline",
               "petrol", "diesel", "electric", "phev", "mhev", "hev", "bev", "otogaz")
_GEARBOX_WORDS = ("otomatik", "automatic", "manuel", "manual", "duz", "yari", "cvt", "ecvt", "dct", "edc", "dsg",
                  "tiptronic", "steptronic", "multidrive", "tronic", "shift", "powershift", "amt", "robot",
                  "easytronic", "dualogic", "selespeed", "geartronic", "ivt", "mmt", "etg", "eat", "pdk", "at", "mt")


def _names_word(tokens: Sequence[str], words: Sequence[str]) -> bool:
    return any(tok == w or (len(w) >= 3 and tok.startswith(w)) for tok in tokens for w in words)


_VALUE_CHECKS: dict[str, re.Pattern[str]] = {
    RawField.YEAR: re.compile(r"^(?:19|20)\d\d\b"),
    RawField.FIRST_REG_YEAR: re.compile(r"(?:19|20)\d\d"),
    RawField.KM: re.compile(r"^\d"),
    RawField.LISTING_DATE: re.compile(r"\d"),
    "listing_id": re.compile(r"^\d{5,}"),
    "price": re.compile(r"^\W*\d"),
}


def _value_ok(label: str, value: str) -> bool:
    """Whether ``value`` can be the value of ``label`` (a folded ``_LABELS`` key).

    Never page chrome ('Yazdır'), never the second half of a compound label ('Marka / model' ->
    '/ model') or the rest of a longer label ('Paket içeriği', 'Çekiş tipi', 'Şanzıman kontrol
    İyi'), never a label itself; year/km/ID/price values must look like numbers, fuel and gearbox
    values must name one, engine size/power values need a digit, a make has at most two words.
    Unknown stays unknown: a wrong value is worse than none (listing 3394)."""
    text = " ".join(value.split())
    if not text or text[0] in "/|·•" or _is_ui_text(text) or _label_key(text) in _LABELS:
        return False
    tokens = [t.folded for t in tokenize(text)]
    if not tokens or tokens[0] in _LABEL_TAIL_WORDS:
        return False
    key = str(_LABELS[label])
    check = _VALUE_CHECKS.get(key)
    if check is not None and not check.search(text):
        return False
    if key == RawField.FUEL:
        return _names_word(tokens, _FUEL_WORDS)
    if key == RawField.GEARBOX:
        return _names_word(tokens, _GEARBOX_WORDS)
    if key in (RawField.ENGINE_POWER, RawField.ENGINE_VOLUME):
        return any(c.isdigit() for c in text)
    if key == RawField.MAKE:
        return len(tokens) <= 2 and not any(c.isdigit() for c in text)
    if key == RawField.MODEL:
        return len(tokens) <= 4
    return True


def _split_label(line: str) -> tuple[str, str] | None:
    """'Marka: Toyota', 'Marka\tToyota', 'Marka   Toyota' -> (label, value)."""
    match = re.match(r"^\s*([^:\t]{2,30}?)\s*(?::|\t+| {2,})\s*(.+?)\s*$", line)
    if match and (label := _label_key(match.group(1))) in _LABELS and _value_ok(label, match.group(2)):
        return match.group(1), match.group(2)
    return None


def _prefix_label(line: str) -> tuple[str, str] | None:
    """'Marka Toyota' (single space). Values of year/km/ID/price labels must look like values,
    so 'Yıl sonu kampanyası' is not a year. A line that is itself a label ('Vites Tipi') is not
    'Vites' + 'Tipi', and 'Paket içeriği' / 'Yakıt durumu' are no package / fuel (:func:`_value_ok`)."""
    key = _label_key(line)
    if key in _LABELS:
        return None
    flat = " ".join(line.split())
    for label in _LABELS_BY_LENGTH:
        if key.startswith(label + " "):
            value = flat[len(label) :].strip(" :\t")
            if not value or len(value) > 40 or not _value_ok(label, value):
                return None
            return label, value
    return None


def _joined_label(line: str) -> tuple[str, str] | None:
    """Label and value run together, as a page's innerText gives them without a separator:
    'Yakıt TipiHybrid', 'Ağır Hasar KayıtlıHayır', 'Model Yılı2020', 'KM85.000'. The boundary
    must be a lower-to-upper case change or a letter followed by a digit ('Renkli ekran' and
    'İlk sahibinden' are not labels)."""
    flat = " ".join(line.split())
    mapped = fold_mapped(flat)
    folded = mapped.text
    for label in _LABELS_BY_LENGTH:
        if len(folded) <= len(label) or not folded.startswith(label):
            continue
        end = mapped.ends[len(label) - 1]
        if end >= len(flat):
            continue
        prev, nxt = flat[end - 1], flat[end]
        camel = prev.isalpha() and prev.islower() and nxt.isupper()
        if not (camel or (prev.isalpha() and nxt.isdigit())):
            continue
        value = flat[end:].strip(" :\t")
        if not value or len(value) > 60 or not _value_ok(label, value):
            continue
        return label, value
    return None


def marketplace_id(url_or_text: str | None) -> tuple[ListingSource, str] | None:
    """Listing ID parsed from a sahibinden/arabam URL string (never fetched, spec 1.1)."""
    if not url_or_text:
        return None
    match = _SAHIBINDEN_ID.search(url_or_text)
    if match:
        return ListingSource.SAHIBINDEN, match.group(1)
    match = _ARABAM_ID.search(url_or_text)
    if match:
        return ListingSource.ARABAM, match.group(1)
    return None


# Hosts whose URLs are listing pages (the marketplaces + kelepir.ingest.links.CORPORATE_DOMAINS; a
# test keeps both lists equal): only they may become a listing's URL.
LISTING_URL_HOSTS: tuple[str, ...] = (
    "sahibinden.com", "arabam.com", "renewturkiye.com", "toyota.com.tr", "otokocikinciel.com", "fordikinciel.com",
    "otoshops.com", "intercity2.com", "ikinciel.nissan.com.tr",
)


def is_listing_url(url: str | None) -> bool:
    """True for a marketplace or corporate listing URL (host or a subdomain of :data:`LISTING_URL_HOSTS`);
    parsed from the string only, never fetched."""
    text = str(url or "").strip()
    if not text:
        return False
    if not re.match(r"^https?://", text, re.IGNORECASE):
        text = "https://" + text
    try:
        host = (urlsplit(text).hostname or "").lower().rstrip(".")
    except ValueError:
        return False
    return any(host == h or host.endswith("." + h) for h in LISTING_URL_HOSTS)


# The marketplace's own page footer (2026-11-30: sahibinden's "Vasıta alırken/kiralarken bunlara
# dikkat edin! ... avans ya da kapora ödememeye özen gösteriniz" warning, then the site links) was
# read as the seller's text, so every Gözcü detail capture got the 'ilanda kapora sözü geçiyor' scam
# signal. A line starting with one of these (folded, lower case) ends the listing's own text.
_FOOTER_STARTS = (
    "vasita alirken/kiralarken bunlara dikkat edin",
    "vasita alirken bunlara dikkat edin",
    "sahibinden.com, tum kullanicilar icin",
    "sponsorlu baglanti",
    "arabam.com, tum kullanicilar icin",
    "guvenli alisverisin ipuclari",
)
# A site safety warning sentence anywhere ('... kapora ödememeye özen gösteriniz', 'kapora
# göndermeyiniz'): advice to the buyer, never the seller asking for a deposit.
_SITE_WARNING = re.compile(
    r"(kapora|kaparo|on odeme|avans)[^.!\n]{0,60}(odememeye|yapmamaya|gondermemeye|odemeyiniz|yapmayiniz|"
    r"gondermeyiniz|odemeyin|yapmayin|gondermeyin|ozen gosteriniz|dikkat ediniz)",
)


def _fold_line(line: str) -> str:
    table = str.maketrans("çğıöşüÇĞİÖŞÜâîû", "cgiosucgiosuaiu")
    return line.translate(table).lower().strip()


def strip_site_chrome(lines: list[str]) -> list[str]:
    """The listing's own lines: everything from the marketplace footer on is dropped, and site safety
    warning lines (never the seller's words) are left out."""
    kept: list[str] = []
    for line in lines:
        folded = _fold_line(line)
        if folded.startswith(_FOOTER_STARTS):
            break
        if _SITE_WARNING.search(folded):
            continue
        kept.append(line)
    return kept


def raw_from_text(
    text: str,
    *,
    channel: Channel,
    source: ListingSource = ListingSource.USER,
    url: str | None = None,
    observed_at: datetime | None = None,
    page_capture: bool = False,
) -> RawListing:
    """Parse pasted listing text (e.g. a copied sahibinden page: 'Marka  Toyota' lines, title,
    price, 'Açıklama') into a RawListing with RawField keys. Unparsed text goes to description.

    The asking price is read label-aware (listing 3394: an ekspertiz page's 'Hasar kaydı (SBM)⏎
    44.340,47 TL' was read as the price): a 'Fiyat' label wins; a bare amount line is the page's
    price box only at the title or right above the location / info table; an amount labelled as a
    damage record, insurance, instalment or fee is never the price; any other plausible amount is
    a weak free-text read, used only when nothing better exists. ``extra['price_source']`` records
    which (normalize.price_status ``PRICE_SOURCE_*``). Page chrome ('Yazdır / PDF kaydet') is
    dropped and a label never takes another label or a button as its value.

    ``page_capture``: the text is the extension's capture of a listing page (title, 'Label: Value'
    fields, then the page's own text): its first plausible bare amount before the description that
    no damage/insurance/fee label names is the price box (a confident read) even when gallery or
    button lines separate it from the title (round 5: a Gözcü detail capture's price read as 'text').
    """
    fields: dict[str, str] = {}
    title: str | None = None
    price_text: str | None = None
    price_source: str | None = None
    weak_price: str | None = None
    listing_id: str | None = None
    description_lines: list[str] = []
    leftover: list[str] = []
    in_description = False
    pending_label: str | None = None
    pending_compound: str | None = None
    seen_labels: set[str] = set()
    content = [(r.rstrip(), r.strip()) for r in (text or "").splitlines() if r.strip() and not _is_ui_text(r)]
    previous: str | None = None  # the content line before the current one (an amount's label)
    for index, (raw_line, line) in enumerate(content):
        before, previous = previous, line
        key = _label_key(line)
        if in_description:
            description_lines.append(raw_line)
            continue
        if key in _DESCRIPTION_HEADERS:
            in_description = True
            pending_label = pending_compound = None
            continue
        if pending_compound is not None:
            compound_key, pending_compound = pending_compound, None
            pairs = _compound_values(compound_key, line)
            for label, value in pairs:
                _store(fields, label, value)
                seen_labels.add(label)
            if pairs:
                continue
        compound = _compound_line(line)
        if compound is not None:
            if compound[1] is None:
                pending_compound, pending_label = compound[0], None
            else:
                for label, value in _compound_values(compound[0], compound[1]):
                    _store(fields, label, value)
                    seen_labels.add(label)
            continue
        if pending_label is not None:
            label, pending_label = pending_label, None
            if key in _LABELS:  # the previous label had no value: this line is the next label
                pending_label = key
                continue
            if _value_ok(label, line):
                if str(_LABELS[label]) == "price":
                    if price_text is None:
                        price_text, price_source = line, PRICE_SOURCE_LABEL
                elif str(_LABELS[label]) == "listing_id":
                    listing_id = listing_id or re.sub(r"\D", "", line) or None
                else:
                    _store(fields, label, line)
                seen_labels.add(label)
                continue
            # not a value of that label ('Paket içeriği'-like heads, buttons): read the line itself
        first_line = title is None and not seen_labels and price_text is None
        split = _split_label(line)
        if split is None and key in _LABELS:  # a label alone on its line ('Vites Tipi'): value follows
            pending_label = key
            continue
        split = split or _joined_label(line) or (None if first_line else _prefix_label(line))
        if split is not None:
            label = _label_key(split[0])
            if _LABELS[label] == "price":
                if price_text is None:
                    price_text, price_source = split[1], PRICE_SOURCE_LABEL
            elif _LABELS[label] == "listing_id":
                listing_id = listing_id or re.sub(r"\D", "", split[1]) or None
            else:
                _store(fields, label, split[1])
            seen_labels.add(label)
            continue
        if _PRICE_LINE.match(line):  # a bare amount: never a title or a location
            if price_text is None:
                following = content[index + 1][1] if index + 1 < len(content) else None
                role = _amount_role(line, before, following, title)
                if role == PRICE_SOURCE_TEXT and page_capture and weak_price is None:
                    # Round 5: the extension's capture of a listing page (manual or Gözcü detail) is the
                    # page's own text: its first plausible bare amount before the description that no
                    # damage/insurance/fee label names is the price box (gallery and button lines sit
                    # between the title and the price on sahibinden, so 'next to the title' fails there)
                    role = PRICE_SOURCE_PAGE
                if role == PRICE_SOURCE_PAGE:
                    price_text, price_source = line, PRICE_SOURCE_PAGE
                    continue
                if role == PRICE_SOURCE_TEXT and weak_price is None:
                    weak_price = line
            leftover.append(raw_line)
            continue
        if title is None and 8 <= len(line) <= 150 and not _URL_RE.search(line) and ">" not in line:
            title = line
            continue
        if RawField.CITY not in fields and _location(line, fields):
            continue
        leftover.append(raw_line)

    if price_text is None and weak_price is not None:
        price_text, price_source = weak_price, PRICE_SOURCE_TEXT
    description = "\n".join(strip_site_chrome(description_lines or leftover)).strip() or None
    detected = marketplace_id(url) or marketplace_id(text)
    final_source = source
    final_id: str | None = None
    if detected is not None:
        final_source, final_id = detected
    elif listing_id:
        sahibinden = len(seen_labels & _SAHIBINDEN_HINTS)
        arabam = len(seen_labels & _ARABAM_HINTS)
        if source in (ListingSource.SAHIBINDEN, ListingSource.ARABAM):
            final_id = listing_id
        elif source is ListingSource.USER and sahibinden != arabam:
            final_source = ListingSource.SAHIBINDEN if sahibinden > arabam else ListingSource.ARABAM
            final_id = listing_id
    extra: dict[str, Any] = {}
    if listing_id and final_id is None:
        extra["ilan_no"] = listing_id
    if price_text is not None and price_source is not None:
        extra["price_source"] = price_source
    urls = [u.rstrip(".,;:!?)»") for u in _URL_RE.findall(text or "")]
    # Round 5: only a marketplace / corporate listing URL may become the listing URL ('İlana git');
    # any other link in the text (a googleapis ekspertiz report, ...) is a report link.
    listing_urls = [u for u in urls if is_listing_url(u)]
    others = [u for u in dict.fromkeys(urls) if u not in listing_urls and u != url]
    if others:
        extra["report_links"] = others[:5]
    return RawListing(
        source=final_source,
        source_listing_id=final_id,
        url=url or (listing_urls[0] if listing_urls else None),
        visibility=Visibility.USER_SUBMITTED if channel.is_user_channel else Visibility.ALERT_ONLY,
        channel=channel,
        observed_at=observed_at or now(),
        title=title,
        description=description,
        price_text=price_text,
        fields=fields,
        seller_type=_seller_type(fields.get(RawField.SELLER)),
        extra=extra,
    )


def _store(fields: dict[str, str], label: str, value: str) -> None:
    key = str(_LABELS[label])
    value = value.strip()
    if value and key not in fields:
        fields[key] = value


def _location(line: str, fields: dict[str, str]) -> bool:
    """'Konya / Selçuklu / Yazır Mh.' -> city, district."""
    parts = _location_parts(line)
    if parts is None:
        return False
    fields[RawField.CITY] = parts[0]
    fields.setdefault(RawField.DISTRICT, parts[1])
    return True


# Turkey's 81 provinces (folded) and the short names listings use. A location line 'İl / İlçe
# [/ Mah.]' must start with one (docs/contracts.md 5.9): 'Yazdır / PDF kaydet', 'Marka / model'
# or a report's 'Ezik / çizik notu var' are no location (listing 3394). config/cities.yaml (owner
# B) holds the same names with coordinates; parsing stays free of config I/O, so they are here.
_PROVINCES = frozenset({
    "adana", "adiyaman", "afyonkarahisar", "agri", "aksaray", "amasya", "ankara", "antalya", "ardahan", "artvin",
    "aydin", "balikesir", "bartin", "batman", "bayburt", "bilecik", "bingol", "bitlis", "bolu", "burdur", "bursa",
    "canakkale", "cankiri", "corum", "denizli", "diyarbakir", "duzce", "edirne", "elazig", "erzincan", "erzurum",
    "eskisehir", "gaziantep", "giresun", "gumushane", "hakkari", "hatay", "igdir", "isparta", "istanbul", "izmir",
    "kahramanmaras", "karabuk", "karaman", "kars", "kastamonu", "kayseri", "kilis", "kirikkale", "kirklareli",
    "kirsehir", "kocaeli", "konya", "kutahya", "malatya", "manisa", "mardin", "mersin", "mugla", "mus",
    "nevsehir", "nigde", "ordu", "osmaniye", "rize", "sakarya", "samsun", "sanliurfa", "siirt", "sinop", "sirnak",
    "sivas", "tekirdag", "tokat", "trabzon", "tunceli", "usak", "van", "yalova", "yozgat", "zonguldak",
    "afyon", "antep", "maras", "urfa", "icel",
})


def _location_parts(line: str | None) -> list[str] | None:
    """The parts of an 'İl / İlçe[ / Mah.]' line whose first part is a province, else None."""
    if not line:
        return None
    parts = [p.strip() for p in line.split("/")]
    if not 2 <= len(parts) <= 4 or any(not p or any(c.isdigit() for c in p) for p in parts):
        return None
    if any(len(p) > 30 for p in parts):
        return None
    province = " ".join(re.sub(r"\([^)]*\)", " ", fold(parts[0])).split())
    return parts if province in _PROVINCES else None


# Info-table rows that open the listing details right below the price box (sahibinden: title,
# price, 'Konya / Selçuklu / …', 'İlan No …').
_INFO_OPENERS = frozenset({"ilan no", "ilan numarasi", "ilan tarihi"})


def _opens_info(line: str | None) -> bool:
    if not line:
        return False
    if _location_parts(line) is not None:
        return True
    key = _label_key(line)
    return any(key == opener or key.startswith(opener + " ") or key.startswith(opener + ":")
               for opener in _INFO_OPENERS)


def _same_text(a: str | None, b: str | None) -> bool:
    """One line repeats the other ('Toyota Corolla 1.8 Hybrid Dream' in the page body vs the
    capture title 'Toyota Corolla 1.8 Hybrid Dream 2020')."""
    ca, cb = compact(a or ""), compact(b or "")
    short, long_ = sorted((ca, cb), key=len)
    return len(short) >= 6 and short in long_ and len(short) >= 0.6 * len(long_)


def _amount_role(line: str, before: str | None, following: str | None, title: str | None) -> str | None:
    """What a bare amount line ('1.185.000 TL') of pasted text is:

    - ``PRICE_SOURCE_PAGE``: the listing's price box, a confident read - it opens the text, follows
      the title line, or sits right above the location / info table;
    - ``PRICE_SOURCE_TEXT``: another plausible amount of free text (a weak read: shown, never
      cash, never an F2 reject);
    - None: an amount whose label line names something else (damage record / SBM / tramer,
      insurance, instalment, down payment, credit, ekspertiz, fees: :func:`is_non_price_label`),
      or an implausible car price in free text."""
    amount = parse_tl_amount(line)
    if amount is None:
        return None
    at_title = before is None or (title is not None and _same_text(before, title))
    if not at_title and is_non_price_label(before):
        return None
    if at_title or _opens_info(following):
        return PRICE_SOURCE_PAGE
    return PRICE_SOURCE_TEXT if amount >= MIN_ASKING_PRICE_TL else None


# --------------------------------------------------------------------------- stable id

_ID_FIELDS = (
    RawField.MAKE, RawField.MODEL, RawField.VERSION, RawField.YEAR, RawField.KM, RawField.COLOR, RawField.CITY,
    RawField.PLATE,
)


def stable_listing_id(raw: RawListing) -> str:
    """Deterministic ``source_listing_id`` for material without a platform ID (hash of the
    normalised title, price text, key fields and attachment hashes)."""
    fields = {str(k): " ".join(fold(raw.fields[str(k)]).split()) for k in _ID_FIELDS if raw.fields.get(str(k))}
    attachments = raw.extra.get("attachment_hashes") or sorted(p.name for p in raw.attachments)
    payload: dict[str, Any] = {
        "source": raw.source.value,
        "title": " ".join(fold(raw.title).split()) if raw.title else None,
        "price": compact(raw.price_text) if raw.price_text else None,
        "fields": fields,
        "attachments": attachments,
    }
    if not (payload["title"] or payload["price"] or fields or attachments):
        payload["description"] = " ".join(fold(raw.description).split()) if raw.description else None
    return short_hash(canonical_json(payload))


# --------------------------------------------------------------------------- field helpers

_TECH_TOKENS = frozenset(
    {"tce", "dci", "bluedci", "tdi", "tsi", "tfsi", "hybrid", "hibrit", "multijet", "mjet", "etorq", "e", "d", "vvti",
     "vvt", "valvematic", "puretech", "thp", "bluehdi", "hdi", "ecoboost", "ecoblue", "tdci", "crdi", "gdi", "mpi",
     "tgdi", "fire", "sce", "ivtec", "vtec", "skyactiv", "cdti", "ecotec", "boosterjet", "dualjet", "dsi"}
)


def _clean(value: str | None) -> str | None:
    if value is None:
        return None
    text = " ".join(str(value).split())
    return None if not text or fold(text) in {"-", "belirtilmemis", "bilinmiyor"} else text


def engine_from_text(text: str | None) -> str | None:
    """'1.6 Multijet Urban Plus' -> '1.6 Multijet'; 'Corolla 1.6 Vision' -> '1.6'."""
    if not text:
        return None
    stream = make_stream(text)
    toks = stream.toks
    for index, tok in enumerate(toks):
        glued = re.fullmatch(r"(\d)[.,](\d)(?:l|lt)", tok.norm) or re.fullmatch(r"(\d),(\d)", tok.norm)
        if glued:
            # round 5 (U23 gap): '1.0L', '1,0L', '1,0' - the displacement in its plain form ('1.0')
            base = f"{glued.group(1)}.{glued.group(2)}"
            if index + 1 < len(toks) and toks[index + 1].compact in _TECH_TOKENS:
                return f"{base} {stream.surface(index + 1, index + 1)[2]}"
            return base
        if re.fullmatch(r"\d\.\d", tok.norm):
            end = index
            if index + 1 < len(toks) and stream.tight(index + 1) and toks[index + 1].compact in _TECH_TOKENS:
                end = index + 1
                if end + 1 < len(toks) and stream.tight(end + 1) and toks[index + 1].compact in {"e", "d"}:
                    end += 1  # 'e-Torq', 'D-4D'
            return stream.surface(index, end)[2]
    return None


def _seller_type(value: str | None) -> SellerType:
    folded = fold(value or "")
    if not folded:
        return SellerType.UNKNOWN
    if "sahibinden" in folded or folded in {"bireysel", "sahsi"}:
        return SellerType.PRIVATE
    if "galeri" in folded or "bayi" in folded or "yetkili" in folded:
        return SellerType.GALLERY
    return SellerType.UNKNOWN


def _yes_no(value: str | None) -> bool | None:
    folded = fold(value or "").strip()
    if folded in {"evet", "var", "e", "yes"}:
        return True
    if folded in {"hayir", "yok", "h", "no"}:
        return False
    return None


_MONTHS = {
    "ocak": 1, "subat": 2, "mart": 3, "nisan": 4, "mayis": 5, "haziran": 6, "temmuz": 7, "agustos": 8, "eylul": 9,
    "ekim": 10, "kasim": 11, "aralik": 12,
}


def parse_listing_date(value: str | None) -> date | None:
    """'18 Kasım 2026', '18.11.2026', '2026-11-18' -> date."""
    folded = fold(value or "").strip()
    if not folded:
        return None
    match = re.search(r"(\d{4})-(\d{1,2})-(\d{1,2})", folded)
    if match:
        year, month, day = (int(g) for g in match.groups())
    else:
        match = re.search(r"(\d{1,2})[./](\d{1,2})[./](\d{4})", folded)
        if match:
            day, month, year = (int(g) for g in match.groups())
        else:
            match = re.search(r"(\d{1,2})\s+([a-z]+)\s+(\d{4})", folded)
            if not match or match.group(2) not in _MONTHS:
                return None
            day, month, year = int(match.group(1)), _MONTHS[match.group(2)], int(match.group(3))
    try:
        return date(year, month, day)
    except ValueError:
        return None


_PLATE_RE = re.compile(r"\b(0[1-9]|[1-7]\d|8[01])\s*([A-Z]{1,3})\s*(\d{2,4})\b")


def plate_norm(value: str | None) -> str | None:
    """'42 ABC 123' -> '42ABC123' (Turkish plate format); None for 'Türkiye (TR) Plakalı'."""
    if not value:
        return None
    match = _PLATE_RE.search(value.upper().replace("İ", "I"))
    if not match:
        return None
    return "".join(match.groups())


def _is_foreign_plate(value: str | None) -> bool:
    tokens = {t.norm for t in make_stream(value or "").toks}
    return bool(tokens & {"mavi", "yabanci", "ma"})


def _default_source(raw: RawListing) -> FactSource:
    configured = raw.extra.get("fact_source")
    if configured:
        try:
            return FactSource(configured)
        except ValueError:
            pass
    if raw.channel is Channel.IMAP:
        return FactSource.ALERT_MAIL
    if raw.channel is Channel.CORPORATE or raw.source.is_corporate:
        return FactSource.CORPORATE_JSON
    return FactSource.LISTING


# Corporate sources keep their free text in ``extra`` (Intercity ``ek_bilgiler``, its staff contact
# block already cut by the source). It is the listing's description, so the keyword engine reads
# it like any listing text: heavy damage / LPG words there reach F4.
_CORPORATE_TEXT_KEYS = ("ek_bilgiler", "aciklama", "description", "notlar")


def corporate_text(raw: RawListing) -> str | None:
    """Free text of a corporate listing that has no ``description`` of its own."""
    if raw.channel is not Channel.CORPORATE and not raw.source.is_corporate:
        return None
    texts = [v.strip() for k in _CORPORATE_TEXT_KEYS if isinstance(v := raw.extra.get(k), str) and v.strip()]
    return "\n".join(dict.fromkeys(texts)) or None


_SLUG_STOP_WORDS = frozenset({
    "ilan", "listing", "vasita", "otomobil", "arazi", "suv", "pickup", "detay", "detail", "satilik", "sahibinden",
    "galeriden", "yetkili", "bayiden", "arac", "ikinci", "el", "en", "tr",
})


def url_slug_words(url: str | None) -> list[str]:
    """Words of a sahibinden / arabam listing URL's path, parsed from the string only (never
    fetched): '/ilan/vasita-otomobil-toyota-corolla-1-8-hybrid-dream-1310352887/detay' ->
    ['toyota', 'corolla', '1.8', 'hybrid', 'dream']. Digit pairs are joined ('1-8' -> '1.8'); the
    listing ID and generic words are dropped. Empty for any other URL."""
    if not url or marketplace_id(url) is None:
        return []
    path = unquote(urlsplit(url if "://" in url else "https://" + url).path).lower()
    parts = [p for p in re.split(r"[-_+/\s]+", path) if p]
    words: list[str] = []
    i = 0
    while i < len(parts):
        if i + 1 < len(parts) and len(parts[i]) == 1 == len(parts[i + 1]) and parts[i].isdigit() \
                and parts[i + 1].isdigit():
            words.append(f"{parts[i]}.{parts[i + 1]}")
            i += 2
            continue
        words.append(parts[i])
        i += 1
    return [w for w in dict.fromkeys(words) if w not in _SLUG_STOP_WORDS and not re.fullmatch(r"\d{6,}", w)]


def _make_trims(make: str, catalog: ModelsFile) -> list[tuple[str, ...]]:
    """Trim names of a make's families (models.yaml generation hints) as folded token tuples,
    longest first ('Vision Plus' before 'Vision')."""
    keys = {f.key for f in catalog.families if compact(f.make) == compact(make)}
    names = {t for key, trims in family_trims(catalog).items() if key in keys for t in trims}
    seqs = {tuple(tok.folded for tok in tokenize(name)) for name in names}
    return sorted((s for s in seqs if s), key=lambda s: (-len(s), s))


def text_identity(text: str | None, catalog: ModelsFile) -> tuple[str | None, str | None]:
    """``generation.identity_from_text``, retried without the make's trim names when the model is
    followed by one: 'toyota 2019 corolla dream 1.8 hybrid' (a URL slug) -> ('Toyota', 'Corolla').
    The title rule lets only a number or a body word follow a model name ('Corolla Cross' is
    another model); a trim of the same make is neither, yet names the same car."""
    make, model = identity_from_text(text, catalog)
    if make is None or model is not None or not text:
        return make, model
    tokens = [t.folded for t in tokenize(text)]
    kept: list[str] = []
    i = 0
    trims = _make_trims(make, catalog)
    while i < len(tokens):
        trim = next((s for s in trims if tuple(tokens[i : i + len(s)]) == s), None)
        if trim is not None:
            i += len(trim)
            continue
        kept.append(tokens[i])
        i += 1
    if len(kept) == len(tokens):
        return make, None
    again_make, again_model = identity_from_text(" ".join(kept), catalog)
    same = again_make is not None and compact(again_make) == compact(make)
    return make, (again_model if same else None)


_HEADER_MAX_LEN = 120  # a car header line is short; longer lines are prose


def header_identity(
    text: str | None, catalog: ModelsFile, *, make: str | None = None
) -> tuple[str, str, str | None] | None:
    """``(make, model, rest)`` from the first car header line of free text: a short line that
    starts with a catalogue make (optionally after the model year) and names one of its listed
    models (:func:`text_identity`), e.g. a pasted description's 'Toyota COROLLA 1.8 e-CVT DREAM
    OTOMATİK 122 HP_HYBRİD' or an ekspertiz report's 'Toyota Corolla 1.8 Hybrid Dream e-CVT ·
    2019' (listing 3394). ``rest`` is the text after the model name (version / engine words). A
    line naming another ``make`` or only mentioning a make ('Toyota servisinde bakımlı') is
    skipped; None when no line qualifies."""
    for raw_line in (text or "").splitlines():
        line = raw_line.strip()
        if not line or len(line) > _HEADER_MAX_LEN:
            continue
        found_make, found_model = text_identity(line, catalog)
        if found_make is None or found_model is None:
            continue
        if make is not None and compact(make) != compact(found_make):
            continue
        stream = make_stream(line)
        toks = [t.norm for t in stream.toks]
        start = 1 if toks and re.fullmatch(r"(?:19|20)\d\d", toks[0]) else 0
        make_toks = [t.norm for t in make_stream(found_make).toks]
        if toks[start : start + len(make_toks)] != make_toks:
            continue
        model_toks = [t.norm for t in make_stream(found_model).toks]
        end = None
        for i in range(start + len(make_toks), len(toks) - len(model_toks) + 1):
            if toks[i : i + len(model_toks)] == model_toks:
                end = stream.toks[i + len(model_toks) - 1].token.end
                break
        rest = line[end:].strip(" \t·•,;:-–—") if end is not None else ""
        return found_make, found_model, rest or None
    return None


def slug_identity(
    raw: RawListing,
    title: str | None,
    make: str | None,
    model: str | None,
    catalog: ModelsFile,
    *,
    words: Sequence[str] | None = None,
) -> tuple[str | None, str | None]:
    """Make / model from the listing's own URL slug words (``extra['slug_words']``, set for the
    rows of an extension result page; or ``words``, e.g. :func:`url_slug_words` of a pasted
    listing's URL) when neither the fields nor the title name them.

    sahibinden's result table hides the Marka / Seri columns of a filtered search, so a row reads
    '1.8 Hybrid Flame X-Pack - HATASIZ' while its URL
    '/ilan/vasita-otomobil-toyota-corolla-1-8-hybrid-...' still names make and series (the URL
    string is only parsed, never fetched). A title that names another make wins: then nothing is
    taken from the slug (verifier, round 2c: rows without a make never got a family, a K or a
    price verdict). A trim between the series and the engine ('corolla_dream_1.8_hybrid') does
    not hide the series (:func:`text_identity`, listing 3394)."""
    if words is None:
        words = raw.extra.get("slug_words")
    if (make and model) or not isinstance(words, (list, tuple)) or not words:
        return make, model
    found_make, found_model = text_identity(" ".join(w for w in words if isinstance(w, str)), catalog)
    if found_make is None:
        return make, model
    if make is None:
        title_make, _title_model = identity_from_text(title, catalog)
        if title_make is not None and compact(title_make) != compact(found_make):
            return make, model
        make = found_make
    if model is None and found_model is not None and compact(make) == compact(found_make):
        model = found_model
    return make, model


_DOTTED_DATE_RE = re.compile(r"(?<!\d)\d{1,2}[./-]\d{1,2}[./-]((?:19|20)\d\d)(?!\d)")


def _registration_year(text: str | None) -> int | None:
    """'2020', or the year of a registration date ('01.01.2020', an ekspertiz report's 'Tescil /
    ilk tescil' value, round 5)."""
    year = parse_year(text)
    if year is None and text and (match := _DOTTED_DATE_RE.search(text)):
        year = int(match.group(1))
    return year


def one_damage_fact_per_status(facts: Sequence[Fact]) -> list[Fact]:
    """One ``damage.<part>`` fact per part, status and source (round 5, listing 826: the page
    diagram, the damage section's list and the seller's sentence each stored 'sağ ön çamurluk
    boyalı'): the most confident wins, the earlier on a tie (the page diagram comes first).
    Different statuses of one part all stay: they are a contradiction the rules must see. Original
    and unknown readings all stay too (their evidence may carry a damage note the rules read)."""

    def key(fact: Fact) -> tuple[str, str, Any, str] | None:
        value = fact.value
        if not str(fact.field).startswith("damage.") or not isinstance(value, dict):
            return None
        if value.get("status") in (PartStatus.ORIGINAL.value, PartStatus.UNKNOWN.value):
            return None
        return str(fact.field), str(value.get("status")), value.get("microns"), fact.source.value

    best: dict[tuple[str, str, Any, str], int] = {}
    for index, fact in enumerate(facts):
        k = key(fact)
        if k is not None and (k not in best or fact.confidence > facts[best[k]].confidence):
            best[k] = index
    keep = set(best.values())
    return [f for i, f in enumerate(facts) if key(f) is None or i in keep]


def _dedupe_facts(facts: Sequence[Fact]) -> list[Fact]:
    seen: set[tuple[str, str, str, str | None]] = set()
    out: list[Fact] = []
    for fact in facts:
        key = (fact.field, canonical_json(fact.value), fact.source.value, fact.evidence)
        if key not in seen:
            seen.add(key)
            out.append(fact)
    return out


def _dedupe_questions(questions: Sequence[Question]) -> list[Question]:
    seen: set[str] = set()
    out: list[Question] = []
    for question in sorted(questions, key=lambda q: q.priority):
        if question.code not in seen:
            seen.add(question.code)
            out.append(question)
    return out


def _tl(amount: int) -> str:
    return f"{amount:,}".replace(",", ".") + " TL"


def price_source_of(raw: RawListing, price: PriceInfo) -> str | None:
    """Where the asking price of ``raw`` was read (normalize.price_status ``PRICE_SOURCE_*``):
    the producer's ``extra['price_source']`` (the pasted-text parser), else a 'Fiyat … TL' phrase
    of the text when the price field gave no amount, else by producer (EXTRACT screenshot read,
    alert mail, result row, corporate data). None when no amount was read or the producer is
    unknown (treated as a confident read, as before)."""
    if price.amount is None:
        return None
    explicit = raw.extra.get("price_source")
    if isinstance(explicit, str) and explicit in PRICE_SOURCE_LABELS_TR:
        return explicit
    if parse_tl_amount(raw.price_text) is None:
        return PRICE_SOURCE_LABEL  # classify_price found 'Fiyat: 1.150.000 TL' in the text
    if raw.extra.get("extract"):
        return PRICE_SOURCE_IMAGE
    if raw.channel is Channel.IMAP:
        return PRICE_SOURCE_ALERT
    if raw.row_level:
        return PRICE_SOURCE_ROW
    if raw.channel is Channel.CORPORATE or raw.source.is_corporate:
        return PRICE_SOURCE_STRUCTURED
    return None


def _price_flags(price: PriceInfo, source: str | None = None) -> list[Reason]:
    """Informational note on how the cash price was derived (no severity; rules decide)."""
    messages = {
        PriceStatus.KDV_HARIC: "Fiyat KDV hariç; nakit karşılığı %20 eklenerek hesaplandı",
        PriceStatus.PESINAT: "İlandaki fiyat peşinat; nakit fiyatı bilinmiyor",
        PriceStatus.KREDILI: "İlandaki fiyat kredili satış fiyatı; nakit fiyatı bilinmiyor",
        PriceStatus.TAKASLI: "İlandaki fiyat takasla geçerli; nakit fiyatı bilinmiyor",
        PriceStatus.PLACEHOLDER: "İlandaki fiyat yer tutucu (gerçek fiyat değil)",
        PriceStatus.BELIRSIZ: "Nakit fiyat belirlenemedi",
    }
    if price.status is PriceStatus.NAKIT:
        return []
    message = messages[price.status]
    if price.status is PriceStatus.BELIRSIZ and price.amount is None and price.raw is None:
        message = "Fiyat ilanda bulunamadı; nakit fiyatı sorulmalı"
    elif price.status is PriceStatus.BELIRSIZ and price.amount is not None and source in WEAK_PRICE_SOURCES:
        message = f"Fiyat kesin değil: {_tl(price.amount)} {price_source_text(source)}; nakit fiyatı sorulmalı"
    elif price.status is PriceStatus.PLACEHOLDER and price.amount is not None \
            and MIN_PLAUSIBLE_TL <= price.amount < MIN_ASKING_PRICE_TL:
        message = f"İlandaki tutar {_tl(price.amount)} bir otomobil fiyatı olamaz (gerçek fiyat değil)"
    return [Reason(code=f"price_{price.status.value}", message=message, step=FilterStep.F2)]


# --------------------------------------------------------------------------- normalize


def normalize_listing(
    raw: RawListing,
    *,
    catalog: ModelsFile,
    engine: KeywordEngine,
    settings: Settings,
    availability: AvailabilityFn | None = None,
    tsb_years: Mapping[str, set[int]] | None = None,
    extra_signals: Sequence[GenerationSignal] = (),
    current_year: int | None = None,
) -> NormalizedListing:
    """Normalise one RawListing (pure; no DB, no network).

    Optional: ``availability``/``tsb_years`` (TSB variant x year availability, from valuation
    data) and ``extra_signals`` (generation evidence) feed :func:`match_model`.
    """
    fields = {str(k).lower(): v for k, v in raw.fields.items()}
    title = scrub_pii(raw.title) if raw.title else None
    raw_description = raw.description or corporate_text(raw)
    description = scrub_pii(raw_description) if raw_description else None
    source = _default_source(raw)
    warnings: list[str] = []

    make = _clean(fields.get(RawField.MAKE))
    model = _clean(fields.get(RawField.MODEL))
    make, model = slug_identity(raw, title, make, model, catalog)
    if not raw.extra.get("slug_words"):
        # A pasted listing's own sahibinden / arabam URL names the car too (listing 3394).
        make, model = slug_identity(raw, title, make, model, catalog, words=url_slug_words(raw.url))
    header_rest: str | None = None
    if model is None and identity_from_text(title, catalog)[1] is None:
        # Neither the info table nor the title names the series (a pasted description, an
        # ekspertiz page, listing 3394): a trim after the series in the title ('COROLLA DREAM
        # 1.8'), else the first car header line of the text names the car.
        title_make, title_model = text_identity(title, catalog)
        if title_model is not None and (make is None or compact(make) == compact(title_make or "")):
            make, model = make or title_make, title_model
        elif (header := header_identity(description, catalog, make=make or title_make)) is not None:
            make, model, header_rest = make or header[0], header[1], header[2]
    version = _clean(fields.get(RawField.VERSION))
    package = _clean(fields.get(RawField.PACKAGE)) or version or header_rest
    engine_text = (_clean(fields.get(RawField.ENGINE)) or engine_from_text(version) or engine_from_text(title)
                   or engine_from_text(header_rest))
    fuel = _clean(fields.get(RawField.FUEL))
    gearbox_raw = _clean(fields.get(RawField.GEARBOX))
    model_year = parse_year(fields.get(RawField.YEAR))
    if model_year is None and title:
        years_in_title = {int(y) for y in re.findall(r"(?<!\d)((?:19|20)\d\d)(?!\d)", fold(title))}
        years_in_title = {y for y in years_in_title if 1990 <= y <= (current_year or now().year) + 1}
        if len(years_in_title) == 1:
            model_year = years_in_title.pop()
    first_reg_year = _registration_year(fields.get(RawField.FIRST_REG_YEAR))
    km = parse_int(fields.get(RawField.KM))
    if km is not None and not 0 <= km <= 2_000_000:
        warnings.append(f"Kilometre değeri okunamadı: {fields.get(RawField.KM)}")
        km = None
    seller_type = raw.seller_type if raw.seller_type is not SellerType.UNKNOWN else _seller_type(
        fields.get(RawField.SELLER)
    )
    price = classify_price(raw.price_text, context="\n".join(t for t in (title, description) if t),
                           settings=settings.price)
    read_from = price_source_of(raw, price)
    if read_from in WEAK_PRICE_SOURCES and price.cash is not None:
        # An unlabelled amount picked from free text is shown but never trusted: no cash, so F2
        # never eliminates the car on it and the rules ask for the price (listing 3394).
        price = PriceInfo(raw=price.raw, status=PriceStatus.BELIRSIZ, amount=price.amount)
    plate_field = fields.get(RawField.PLATE)

    provenance = {
        name: source
        for name, value in (
            ("make", make), ("model", model), ("package_text", package), ("engine_text", engine_text),
            ("fuel", fuel), ("gearbox_raw", gearbox_raw), ("model_year", model_year),
            ("first_reg_year", first_reg_year), ("km", km), ("price", price.amount),
        )
        if value is not None
    }
    extra: dict[str, Any] = dict(raw.extra)
    # Always written (None clears a stale value in the stored extra); rules.filters F2 reads it.
    extra["price_source"] = read_from
    for key in (RawField.VERSION, RawField.SWAP, RawField.WARRANTY, RawField.ENGINE_POWER, RawField.ENGINE_VOLUME,
                RawField.DRIVE, RawField.CONDITION):
        value = _clean(fields.get(key))
        if value is not None:
            extra.setdefault(str(key), value)

    listing = Listing(
        source=raw.source,
        source_listing_id=raw.source_listing_id or stable_listing_id(raw),
        url=raw.url,
        visibility=raw.visibility,
        plate_norm=plate_norm(plate_field),
        title=title,
        description=description,
        make=make,
        model=model,
        body=_clean(fields.get(RawField.BODY)),
        package_text=package,
        engine_text=engine_text,
        fuel=fuel,
        gearbox_raw=gearbox_raw,
        model_year=model_year if model_year is None or 1950 <= model_year <= 2100 else None,
        first_reg_year=first_reg_year,
        km=km,
        color=_clean(fields.get(RawField.COLOR)),
        city=_clean(fields.get(RawField.CITY)),
        district=_clean(fields.get(RawField.DISTRICT)),
        seller_type=seller_type,
        listing_date=parse_listing_date(fields.get(RawField.LISTING_DATE)),
        price=price,
        provenance=provenance,
        extra=extra,
        first_seen=raw.observed_at,
        last_seen=raw.observed_at,
    )

    hits = engine.scan(title, description)
    match_kwargs: dict[str, Any] = {
        "tsb_years": tsb_years, "availability": availability, "extra_signals": extra_signals,
        "current_year": current_year,
    }
    match = match_model(listing, catalog, **match_kwargs)
    gearbox = classify_gearbox(
        texts=[title, model, version, package, engine_text],
        gearbox_field=gearbox_raw,
        fuel=fuel,
        options=match.gearbox_options,
        tokens=engine.cfg.gearbox,
        make=make or match.make,
        extras=engine.extensions.gearbox,
    )
    if gearbox.gearbox_class is not GearboxClass.UNKNOWN:
        listing = listing.model_copy(update={"gearbox_class": gearbox.gearbox_class})
        match = match_model(listing, catalog, **match_kwargs)
    listing.family_key = match.family_key
    listing.extra["gearbox"] = {
        "confidence": gearbox.confidence.value,
        "reasons": gearbox.reasons,
        "options": [o.value for o in gearbox.options],
    }
    years = check_years(listing.model_year, listing.first_reg_year, km=listing.km, current_year=current_year)
    if listing.model_year is not None:
        listing.extra["candidate_model_years"] = years.candidate_years

    lpg = detect_lpg(
        fuel=fuel, title=title, description=description, package_text=package, make=make or match.make,
        model=model, cfg=engine.cfg.lpg, negation=engine.cfg.negation, extras=engine.extensions.lpg,
        context=engine.extensions.context,
    )

    facts: list[Fact] = list(raw.facts)
    facts.extend(
        Fact.damage(dp.part, dp.status, source=dp.source or source, microns=dp.microns, evidence=dp.evidence,
                    confidence=dp.confidence)
        for dp in raw.damage
    )
    heavy = _yes_no(fields.get(RawField.HEAVY_DAMAGE))
    if heavy is not None:
        facts.append(Fact(field=FactField.HEAVY_DAMAGE, value=heavy, source=source,
                          evidence=f"Ağır Hasar Kayıtlı: {fields.get(RawField.HEAVY_DAMAGE)}"))
    tramer = parse_tramer_field(fields.get(RawField.TRAMER), current_year=current_year) or parse_tramer(
        description, current_year=current_year
    )
    if tramer is not None:
        facts.append(Fact(field=FactField.TRAMER, value=tramer.to_jsonable(), source=source,
                          evidence=fields.get(RawField.TRAMER) or "açıklama"))
    if lpg.state is not LpgState.UNKNOWN:
        facts.append(Fact(field=FactField.LPG, value=lpg.state.value, source=source,
                          evidence="; ".join(lpg.evidence) or None))
    if plate_field and _is_foreign_plate(plate_field):
        facts.append(Fact(field=FactField.MA_PLATE, value=True, source=source, evidence=f"Plaka / Uyruk: {plate_field}"))
    # Round 5 (listing 826): the page's damage section ('Boyalı Parçalar' + part lines, 'Motor
    # Kaputu: Boyalı') read strictly, every part (a hood in 'Boyalı Parçalar' hides the car); its
    # legend and marker letters say nothing, and the free-text grammar below never re-reads it.
    facts.extend(damage_section_facts(description, source=source))
    facts.extend(engine.facts_from_hits(hits, source=source))
    # Sided body-panel statements in free text ("sağ arka çamurluk değişen", "sol kapılar boyalı",
    # "2 parça boyalı (sağ ön kapı, bagaj kapağı)") -> damage.<part> facts (review B2). Hood, roof
    # and structure stay with the keyword engine (its context analysis keeps false R at zero).
    for prefix, text in (("Başlık: ", title), ("", description)):
        facts.extend(
            f
            for f in damage_facts_from_text(
                text, source=source, parts=LISTING_TEXT_PARTS | {Part.ROOF}, confidence=KEYWORD_FACT_CONFIDENCE,
                extras=engine.extensions.context, evidence_prefix=prefix, sections=False,
            )
            # Roof only as PDR ('tavanda dolu, boyasız göçük düzeltme'): F2 hail pattern, never a clear.
            if f.part is not Part.ROOF or (isinstance(f.value, dict) and f.value.get("status") == "pdr")
        )
    facts = one_damage_fact_per_status(facts)

    # Model flags/questions/data errors stay in ``model_match`` (rules read them there with their
    # severities). Gearbox / LPG / cash-price questions are regenerated by the rules from the
    # current state (and stay correct after a seller note), so they are not forwarded here; the
    # decisions' own questions remain on GearboxDecision / LpgDecision for direct callers.
    flags = _price_flags(price, read_from)
    questions: list[Question] = []
    if not (make or match.make):
        warnings.append("Marka/model okunamadı")
    if listing.model_year is None:
        warnings.append("Model yılı okunamadı")
    if price.amount is None:
        warnings.append("Fiyat okunamadı")

    return NormalizedListing(
        listing=listing,
        facts=_dedupe_facts(facts),
        keyword_hits=hits,
        model_match=match,
        flags=flags,
        questions=_dedupe_questions(questions),
        row_level=raw.row_level,
        warnings=warnings,
    )
