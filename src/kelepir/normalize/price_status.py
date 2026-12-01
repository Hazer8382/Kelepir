"""Price normalisation (spec 5.1). Owner: A (normalize).

Statuses: nakit | kdv_haric (x1.20) | pesinat | kredili | takasli | placeholder | belirsiz.
Only nakit and kdv_haric produce ``PriceInfo.cash`` (which alone enters F2 and valuation).

Rules (docs/research/review_evaluation_correctness.json, finding "price normalisation"):
- '+KDV 1.050.000' -> kdv_haric, cash 1.260.000; 'KDV dahil' stays nakit.
- 'Takas olur' / 'takasa açığız' / 'kredi imkanı' are NOT flags (stay nakit); only statements
  that tie the *listed price* to a condition change the status ('fiyat takasla geçerlidir',
  'kredili fiyattır', 'fiyat peşinattır', '150.000 TL peşinatla', a price field '390.000 TL peşin
  + 36 ay senet' or '300.000 TL + takas'). A text cue ('kalanı 36 ay senetle', 'takas üstü fark')
  counts only with an amount far below the band (financing boilerplate never turns a full price
  into a down payment).
- Placeholder amounts (settings.price.placeholder_prices, repeated digits, '123456..', < 10.000
  TL) -> placeholder, cash None. No amount -> belirsiz.
- A cash amount below :data:`MIN_ASKING_PRICE_TL` is no car price (a damage record, an instalment,
  a fee): placeholder, cash None - it never enters F2 (listing 3394: the SBM record '44.340,47 TL'
  was read as the price and F2-rejected a P1 Corolla).
- An explicit cash price in the text ('nakit fiyatı 1.100.000 TL') wins over a conditional one.

Label awareness (:func:`is_non_price_label`): an amount labelled as a damage record / tramer / SBM,
insurance, instalment, down payment, credit, ekspertiz or another fee is never the asking price.
Provenance (``PRICE_SOURCE_*``, stored as ``Listing.extra['price_source']``): only a confidently
read price (a 'Fiyat' label, the page's price box, structured data) can eliminate a car at F2; an
unlabelled amount picked from free text is weak (:data:`WEAK_PRICE_SOURCES`) and only shown.
"""

from __future__ import annotations

import re

from kelepir.config.settings import PriceSection
from kelepir.core.enums import PriceStatus
from kelepir.core.models import PriceInfo
from kelepir.normalize.text import fold, parse_number, tokenize

MIN_PLAUSIBLE_TL = 10_000
"""Below this an asking price is a placeholder ('1 TL', '1.000 TL')."""

MIN_ASKING_PRICE_TL = 150_000
"""Below this an amount is never a car's asking price. The cars in scope cost several times more:
the F2 band is 950.000-1.300.000 TL (config/settings.yaml) and the cheapest of 1,368 corporate
listings in samples/market/2026-11-29/price_points.csv is 400.000 TL, while damage records,
instalments, down payments and fees are usually smaller (listing 3394: SBM record 44.340,47 TL).
Such an amount is kept for display but never becomes the cash price (status placeholder)."""

MIN_CASH_MENTION_TL = MIN_ASKING_PRICE_TL
"""An explicit 'nakit X TL' must be a plausible car price ('nakit 100.000 TL indirim' is not one)."""

# --------------------------------------------------------------------------- price provenance

# Where the asking price was read, stored as ``Listing.extra['price_source']`` (decision of
# 2026-11-30 on listing 3394: a single uncertain number must never eliminate a car). Only a
# confidently read price - a 'Fiyat' label or a clear 'Fiyat … TL' line, the amount at the
# listing title (the page's price box), structured data, an alert row, a screenshot read - can be
# F2-rejected; an unlabelled amount picked from free text is weak: shown, never cash.
PRICE_SOURCE_LABEL = "label"
PRICE_SOURCE_PAGE = "page"
PRICE_SOURCE_TEXT = "text"
PRICE_SOURCE_STRUCTURED = "structured"
PRICE_SOURCE_ALERT = "alert"
PRICE_SOURCE_ROW = "row"
PRICE_SOURCE_IMAGE = "image"
PRICE_SOURCE_LABELS_TR: dict[str, str] = {
    PRICE_SOURCE_LABEL: "ilandaki 'Fiyat' bilgisinden okundu",
    PRICE_SOURCE_PAGE: "ilan başlığının yanındaki fiyattan okundu",
    PRICE_SOURCE_TEXT: "ilan metnindeki etiketsiz bir tutardan okundu",
    PRICE_SOURCE_STRUCTURED: "kurumsal sitenin ilan verisinden okundu",
    PRICE_SOURCE_ALERT: "e-posta / bildirim satırından okundu",
    PRICE_SOURCE_ROW: "arama sonucu satırından okundu",
    PRICE_SOURCE_IMAGE: "ekran görüntüsünden (Claude okuması) okundu",
}
WEAK_PRICE_SOURCES = frozenset({PRICE_SOURCE_TEXT})
"""Price sources that never F2-reject a car (the price is asked instead)."""


def price_source_text(source: object) -> str | None:
    """Turkish 'where the price was read' text of a ``price_source`` value (None when unknown)."""
    return PRICE_SOURCE_LABELS_TR.get(source) if isinstance(source, str) else None


def is_confident_price(price: PriceInfo | None, source: object) -> bool:
    """A known cash price read from a confident place (a result-row column, a 'Fiyat' label, the
    page's price box, structured data …), not a weak free-text read."""
    return price is not None and price.cash is not None and source not in WEAK_PRICE_SOURCES


def keeps_stored_price(new: PriceInfo | None, new_source: object,
                       stored: PriceInfo | None, stored_source: object) -> bool:
    """True when a new reading of the same listing must not replace the stored price (round 5,
    Gözcü detail capture of listing 1152: the row's 1.300.000 TL was replaced by the detail page's
    weak 'belirsiz' reading, and F2 then rejected the car as 'fiyat nakit değil').

    The stored price is kept when it is a confident cash price and the new reading is weaker: no
    amount, a weak free-text amount or an unclear (belirsiz) status. A confident new reading always
    replaces it (a real price change, or a page that says the price is credit / a down payment)."""
    if not is_confident_price(stored, stored_source):
        return False
    if new is None or (new.raw is None and new.cash is None and new.amount is None):
        return True
    if new_source in WEAK_PRICE_SOURCES:
        return True
    return new.status is PriceStatus.BELIRSIZ


# --------------------------------------------------------------------------- non-price amounts

# Nouns of amounts that are not the asking price: damage record / tramer / SBM, insurance,
# financing (instalment, monthly, down payment, credit, bill, term, interest), ekspertiz, fees,
# rent. Folded whole tokens; a possessive or plural suffix is allowed ('sigortası', 'kaskosu',
# 'masrafları'). Adjectival / privative / dative forms ('tramerli', 'hasarsız', 'krediye uygun')
# describe the car and label no amount, so they never match.
_NON_PRICE_NOUNS = frozenset({
    "hasar", "tramer", "sbm", "kasko", "sigorta", "taksit", "aylik", "pesinat", "kredi", "senet", "vade", "faiz",
    "ekspertiz", "masraf", "ucret", "harc", "vergi", "mtv", "noter", "muayene", "kapora", "depozito", "kira",
    "prim",
})
# Other prices that are not the asking price ('Sıfır fiyatı', 'Liste fiyatı', 'Eski fiyat',
# 'Piyasa değeri'): only together with a head word below.
_OTHER_PRICE_QUALIFIERS = frozenset({"sifir", "liste", "eski", "onceki", "piyasa"})
# Generic heads after such a noun: 'Hasar kaydı', 'Hasar tutarı', 'Kasko değeri', 'Aylık ödeme'.
_NON_PRICE_HEADS = frozenset({
    "kaydi", "kayitlari", "kayit", "tutari", "tutar", "bedeli", "miktari", "degeri", "deger", "primi", "ucreti",
    "fiyati", "fiyat", "odemesi", "odeme", "limiti", "toplami",
})
_POSSESSIVE_SUFFIXES = ("", "i", "u", "si", "su", "ler", "lar", "leri", "lari")
_TRAILING_QUALIFIER = re.compile(r"\s*\([^()]*\)\s*$")
_CURRENCY_TOKENS = frozenset({"tl", "try", "lira"})


def _non_price_noun(token: str) -> bool:
    return any(token == noun + suffix for noun in _NON_PRICE_NOUNS for suffix in _POSSESSIVE_SUFFIXES)


def is_non_price_label(label: str | None) -> bool:
    """True when ``label`` - the words before an amount on its line, or the label line above a
    bare amount - names an amount that is not the asking price: a damage record ('Hasar kaydı
    (SBM)', 'Hasar tutarı', 'Tramer'), insurance ('Kasko değeri', 'Trafik sigortası'), financing
    ('Aylık taksit', 'Peşinat', 'Kredi tutarı'), ekspertiz or another fee ('Noter masrafı'), or a
    new-car / list / old price ('Sıfır fiyatı').

    Phrase-based on whole folded tokens: the label must END with the noun, or with a generic head
    ('kaydı', 'tutarı', 'değeri', 'fiyatı' ...) right after it, so a negation ('Tramer yok'), an
    adjective ('TRAMERLİ COROLLA') or a sentence that merely mentions the word labels nothing. A
    trailing qualifier in parentheses and a currency word are ignored ('Kasko değeri (TL)').
    """
    if not label or not label.strip():
        return False
    text = label.strip().rstrip(":=-–— \t")
    while True:
        stripped = _TRAILING_QUALIFIER.sub("", text).rstrip(":=-–— \t")
        if stripped == text:
            break
        text = stripped
    tokens = [t.folded for t in tokenize(text)]
    while tokens and tokens[-1] in _CURRENCY_TOKENS:
        tokens.pop()
    if not tokens:
        return False
    last = tokens[-1]
    if _non_price_noun(last):
        return True
    if last in _NON_PRICE_HEADS and len(tokens) >= 2:
        before = tokens[-2]
        return _non_price_noun(before) or before in _OTHER_PRICE_QUALIFIERS
    return False

_AMOUNT = r"(\d{1,3}(?:[.,]\d{3})+|\d+(?:[.,]\d+)?)\s*(milyon|mn|bin|k|m)?(?![a-z])\s*(?:tl|₺|try|lira)?"
_AMOUNT_RE = re.compile(_AMOUNT)
_SPACE_THOUSANDS_RE = re.compile(r"(?<![\d.,])\d{1,3}(?:\s\d{3})+(?![\d.,])")


def _normalize_spaces(folded: str) -> str:
    """'1 150 000 tl' -> '1.150.000 tl' (space as thousands separator)."""
    return _SPACE_THOUSANDS_RE.sub(lambda m: m.group(0).replace(" ", "."), folded)


def _amount_from_match(number: str, unit: str | None) -> int | None:
    multiplier = {"milyon": 1_000_000, "mn": 1_000_000, "m": 1_000_000, "bin": 1_000, "k": 1_000}.get(unit or "", 1)
    value = parse_number(number.replace(" ", "."), multiplier=multiplier)
    if value is None:
        return None
    if unit == "m" and value >= 100:
        return None  # '150 m' is not 150 million TL
    return int(round(value * multiplier))


def parse_tl_amount(text: str | None) -> int | None:
    """Parse a TL amount: '1.150.000 TL' -> 1150000, '1,15 milyon' -> 1150000, '950 bin' -> 950000.

    Also '1 milyon 150 bin', '₺1.235.000', '1.235.000,00 TL', '1 235 000 TL', '1.2M'. The first
    amount in the text wins. Returns ``None`` when there is no number.
    """
    if not text:
        return None
    folded = _normalize_spaces(fold(text))
    combined = re.search(r"(\d+(?:[.,]\d+)?)\s*milyon\s*(\d+(?:[.,]\d+)?)\s*bin", folded)
    if combined:
        millions = parse_number(combined.group(1), multiplier=1_000_000)
        thousands = parse_number(combined.group(2), multiplier=1_000)
        if millions is not None and thousands is not None:
            return int(round(millions * 1_000_000 + thousands * 1_000))
    for match in _AMOUNT_RE.finditer(folded):
        if match.start() > 0 and (folded[match.start() - 1].isdigit() or folded[match.start() - 1] in ".,"):
            continue
        amount = _amount_from_match(match.group(1), match.group(2))
        if amount is not None:
            return amount
    return None


def is_placeholder(amount: int, settings: PriceSection) -> bool:
    """Placeholder/bait amounts: configured list, < 10.000 TL, repeated digits, 123456..."""
    if amount in settings.placeholder_prices or amount < MIN_PLAUSIBLE_TL:
        return True
    digits = str(amount)
    if len(digits) >= 6 and len(set(digits)) == 1:
        return True
    return len(digits) >= 6 and "123456789".startswith(digits)


# Cue patterns on folded text (price text + title + description).
_KDV_INCLUDED = re.compile(r"kdv\s*(?:dahil|dahildir|dahil\s*fiyat)(?!\s*degil)|kdv'?li\s*fiyat|kdvli\s*fiyat")
_KDV_EXCLUDED = re.compile(
    r"\+\s*%?\s*(?:20\s*)?kdv|kdv\s*haric|kdv\s*dahil\s*degil|kdv'?\s*siz|kdvsiz|arti\s*kdv|kdv\s*ilave|"
    r"kdv\s*eklen|uzerine\s*(?:%\s*20\s*)?kdv"
)
_PESINAT = re.compile(
    r"fiyat\w*\s+pesinat|pesinat\s+fiyat|ilan(?:daki)?\s+fiyat\w*\s+pesinat|pesinat\w*\s+(?:tutari|bedeli)\b"
)
_KREDILI = re.compile(
    r"kredili\s+fiyat|fiyat\w*\s+kredili|fiyat\w*\s+kredi\w*\s+(?:ile|icin)\s+gecerli|kredi\s+ile\s+gecerli|"
    r"krediye\s+gore\s+fiyat|fiyat\w*\s+krediye\s+gore|kredili\s+satis\s+fiyat|senetli\s+fiyat|"
    r"kredi\s+kullanana\s+(?:bu\s+)?fiyat"
)
_TAKASLI = re.compile(
    r"fiyat\w*\s+takas\w*\s+(?:ile\s+)?gecerli|takasli\s+fiyat|takas\s+fiyati|fiyat\w*\s+takas\s+icin|"
    r"takas\s+halinde\s+(?:bu\s+)?fiyat|takasa\s+gore\s+fiyat|fiyat\w*\s+takasa\s+gore|takasli\s+satis\s+fiyat"
)
# Cues inside the price field itself ('1.150.000 TL (kredili)', '950.000 TL takaslı').
_PRICE_TEXT_KREDI = re.compile(r"kredili|kredi\s+ile|krediyle|senetli")
_PRICE_TEXT_TAKAS = re.compile(r"takasli|takasla|takas\s+ile|takas\s+fiyat|takas\s*\+|\+\s*takas|takas\s+farki")
# 'Peşin' (= cash) next to instalments in the price field means a down payment: '390.000 TL peşin +
# 36 ay senet'. In the text only together with an implausibly low amount (financing boilerplate
# such as '%30 peşin, kalanı 12 ay vade' must not turn a full price into a down payment).
_INSTALMENT = re.compile(r"\b(?:senet\w*|taksit\w*|vade\w*|\d{1,2}\s*ay(?:a|lik)?\b)")
_PESIN_WORD = re.compile(r"\bpesin\b|\bpesin(?:i|e|den)\b")
_REST_IN_INSTALMENTS = re.compile(r"\bkalan\w*\s+(?:\d{1,2}\s*ay\w*\s+)?(?:senet|taksit|vade)\w*")
_TRADE_DIFFERENCE = re.compile(r"\btakas\w*\s+(?:\+\s*)?(?:ustu|farki|fark)\b|\bfark\w*\s+\w*\s*takas\w*")
_LOW_AMOUNT_SHARE = 0.6
"""A listed amount below this share of the band minimum can be a down payment / trade-in difference."""
_CASH_DIFFERS = re.compile(r"nakit\w*\s+(?:alim\w*\s+|satis\w*\s+)?fiyat\w*\s+farkli|nakitte\s+fiyat\w*\s+farkli")
_EXPLICIT_CASH = re.compile(
    r"nakit\s*(?:fiyat\w*|olarak|alimda|satista|odemede)?\s*[:=]?\s*" + _AMOUNT, re.IGNORECASE
)


_CONTEXT_PRICE = re.compile(r"(fiyat\w*)\s*[:=]?\s*" + _AMOUNT)


def _context_price(folded: str) -> int | None:
    """A clear 'Fiyat: 1.150.000 TL' in the text (mail rows, pasted text): the first plausible
    amount after a 'fiyat' word whose label is not another price ('Kasko fiyatı 25.000 TL',
    'Sıfır fiyatı 2.100.000 TL')."""
    for match in _CONTEXT_PRICE.finditer(folded):
        line_start = folded.rfind("\n", 0, match.start()) + 1
        if is_non_price_label(folded[line_start : match.end(1)]):
            continue
        amount = _amount_from_match(match.group(2), match.group(3))
        if amount is not None and amount >= MIN_ASKING_PRICE_TL:
            return amount
    return None


def _explicit_cash(folded: str) -> int | None:
    """'nakit fiyatı 1.100.000 TL' / 'nakit 1.1 milyon' -> amount (>= MIN_CASH_MENTION_TL)."""
    for match in _EXPLICIT_CASH.finditer(folded):
        amount = _amount_from_match(match.group(1), match.group(2))
        if amount is not None and amount >= MIN_CASH_MENTION_TL:
            return amount
    return None


def _down_payment_amount(folded: str, amount: int) -> bool:
    """'150.000 TL peşinatla' / 'peşinatı 150.000' where the number equals the listed amount."""
    for match in re.finditer(_AMOUNT + r"\s*(?:'?\s*(?:den|dan))?\s*pesinat", folded):
        if _amount_from_match(match.group(1), match.group(2)) == amount:
            return True
    for match in re.finditer(r"pesinat\w*\s*[:=]?\s*" + _AMOUNT, folded):
        if _amount_from_match(match.group(1), match.group(2)) == amount:
            return True
    return False


def classify_price(
    price_text: str | None,
    *,
    context: str | None = None,
    settings: PriceSection,
) -> PriceInfo:
    """Determine the price status and cash equivalent.

    ``context`` is the title + description (e.g. 'fiyat takasla geçerlidir' -> takasli,
    '+KDV' -> kdv_haric). Rules: '+KDV 1.050.000' -> cash 1.260.000; 'Takas olur' is NOT a flag
    (stays nakit); placeholder amounts (``settings.placeholder_prices``, e.g. 1.111.111) and cash
    amounts below :data:`MIN_ASKING_PRICE_TL` -> placeholder with ``cash=None``; down payment /
    credit / trade-in prices -> ``cash=None``; unparseable -> belirsiz.
    """
    raw = price_text.strip() if price_text and price_text.strip() else None
    price_folded = _normalize_spaces(fold(raw)) if raw else ""
    context_folded = _normalize_spaces(fold(context)) if context else ""
    combined = f"{price_folded} \n {context_folded}"

    amount = parse_tl_amount(raw)
    if amount is None and context_folded:
        # Mail rows / pasted text sometimes carry the price only in the text ('Fiyat: 1.150.000 TL').
        amount = _context_price(context_folded)
    if amount is None:
        return PriceInfo(raw=raw, status=PriceStatus.BELIRSIZ)
    if is_placeholder(amount, settings):
        return PriceInfo(raw=raw, status=PriceStatus.PLACEHOLDER, amount=amount)

    explicit = _explicit_cash(combined)
    low_amount = amount < settings.band_min * _LOW_AMOUNT_SHARE
    if (
        "pesinat" in price_folded
        or _PESINAT.search(combined)
        or _down_payment_amount(combined, amount)
        or (_PESIN_WORD.search(price_folded) and _INSTALMENT.search(price_folded))
        or (low_amount and _REST_IN_INSTALMENTS.search(context_folded))
    ):
        status = PriceStatus.PESINAT
    elif _PRICE_TEXT_KREDI.search(price_folded) or _KREDILI.search(combined):
        status = PriceStatus.KREDILI
    elif (
        _PRICE_TEXT_TAKAS.search(price_folded)
        or _TAKASLI.search(combined)
        or (low_amount and _TRADE_DIFFERENCE.search(context_folded))
    ):
        status = PriceStatus.TAKASLI
    elif _CASH_DIFFERS.search(combined) and explicit is None:
        return PriceInfo(raw=raw, status=PriceStatus.BELIRSIZ, amount=amount)
    elif amount < MIN_ASKING_PRICE_TL:
        # No car costs this: a damage record, instalment or fee read as the price (listing 3394).
        if explicit is not None and not is_placeholder(explicit, settings):
            return PriceInfo(raw=raw, status=PriceStatus.NAKIT, amount=explicit, cash=explicit)
        return PriceInfo(raw=raw, status=PriceStatus.PLACEHOLDER, amount=amount)
    elif _KDV_EXCLUDED.search(combined) and not _KDV_INCLUDED.search(combined):
        cash = int(round(amount * settings.kdv_multiplier))
        return PriceInfo(raw=raw, status=PriceStatus.KDV_HARIC, amount=amount, cash=cash)
    else:
        return PriceInfo(raw=raw, status=PriceStatus.NAKIT, amount=amount, cash=amount)

    if explicit is not None and explicit != amount and not is_placeholder(explicit, settings):
        return PriceInfo(raw=raw, status=PriceStatus.NAKIT, amount=explicit, cash=explicit)
    return PriceInfo(raw=raw, status=status, amount=amount)
