"""Tramer (insurance claim) amounts from listing text and fields (spec 6.3). Owner: A (normalize).

Typical phrasings (docs/research/tramer_legal_scams.json, "How sellers state TRAMER"):
'Tramer: 18.500 TL', '18.5 bin tramer', '18500₺ hasar kaydı', 'tramer kaydı 2 adet toplam 35.000',
'tramersiz', 'hasar kaydı yok'. A year 2003..now near an amount is kept for CPI/K normalisation;
a missing year stays unknown (never guessed). 'Tramer yok' sets ``declared_none`` - which does NOT
mean accident-free. 'ağır hasar kaydı' is not a tramer statement.
"""

from __future__ import annotations

import re

from kelepir.core.models import TramerInfo, TramerRecord
from kelepir.core.timeutil import now
from kelepir.normalize.text import fold, parse_number

MIN_TRAMER_TL = 100
MAX_TRAMER_TL = 5_000_000

_KEYWORD = r"(?:tramer|(?<!agir )hasar\s*kayd[i]|(?<!agir )hasar\s*kayit|sbm\s*kayd[i])"
# A number followed by km/model/cc... is not a claim amount ('Tramer yok, 148.000 km').
_NOT_MONEY = r"(?!\s*(?:km|kilometre|model|my|cc|hp|bg|ps|adet|yil|ay\b|gun|kez|defa|parca|kisi))"
_NUMBER = r"(\d{1,3}(?:[.,]\d{3})+|\d+(?:[.,]\d+)?)\s*(bin|k)?(?![a-z0-9])" + _NOT_MONEY
# Between 'tramer' and the amount: no digits, no sentence end and no negation ('tramer yok, ...').
_GAP = (
    r"(?:(?:19|20)\d\d\s*(?:'?\s*(?:de|da|te|ta|deki|daki)\b|yil\w*|senesi\w*)?\s*"
    r"|\d{1,2}\s*(?:adet|kez|defa)\s*|(?!yok|bulunma|temiz|sifir)[^\d\n.!?;]|\.(?!\s)){0,30}?"
)
_AMOUNT_AFTER = re.compile(_KEYWORD + _GAP + _NUMBER + r"\s*(tl|₺|lira)?")
_AMOUNT_BEFORE = re.compile(_NUMBER + r"\s*(tl|₺|lira)?\s*(?:'?\s*lik|'?\s*luk)?\s*" + _KEYWORD)
_NONE_RE = re.compile(
    r"\btramersiz\b|\btramer\s*(?:kaydi|kayit|tutari)?\s*[:=]?\s*(?:yok|yoktur|bulunmamaktadir|bulunmuyor|"
    r"sifir|temiz|0(?![\d.,])\s*(?:tl)?)\b|(?<!agir )\bhasar\s*kaydi\s*[:=]?\s*(?:yok|yoktur|bulunmamaktadir|"
    r"bulunmuyor|temiz)\b"
)
_TOTAL_RE = re.compile(r"toplam\w*\s*[:=]?\s*$")
_YEAR_RE = re.compile(r"(?<![\d.,])(20[0-3]\d)(?![\d]|[.,]\d)")


def _amount(number: str, unit: str | None) -> int | None:
    multiplier = 1_000 if unit in ("bin", "k") else 1
    value = parse_number(number, multiplier=multiplier)
    if value is None:
        return None
    amount = int(round(value * multiplier))
    return amount if MIN_TRAMER_TL <= amount <= MAX_TRAMER_TL else None


def _looks_like_year(number: str, unit: str | None, currency: str | None) -> bool:
    return unit is None and currency is None and bool(re.fullmatch(r"20[0-3]\d|19\d\d", number))


def _nearest_year(folded: str, start: int, end: int, current_year: int) -> int | None:
    best: tuple[int, int] | None = None
    lo, hi = max(0, start - 40), min(len(folded), end + 40)
    window = folded[lo:hi]
    for match in _YEAR_RE.finditer(window):
        year = int(match.group(1))
        if not 2003 <= year <= current_year:
            continue
        pos = lo + match.start()
        if start <= pos < end:
            continue
        after = window[match.end() : match.end() + 8]
        before = window[max(0, match.start() - 14) : match.start()]
        if re.match(r"\s*(?:model|my\b)", after) or re.search(r"model\s*(?:yili)?\s*[:=]?\s*$", before):
            continue  # '2019 model' is the model year, not the claim year
        distance = min(abs(pos - start), abs(pos - end))
        if best is None or distance < best[0]:
            best = (distance, year)
    return best[1] if best else None


def parse_tramer(text: str | None, *, current_year: int | None = None) -> TramerInfo | None:
    """Tramer facts in a text (description, note or the 'Tramer' field); ``None`` if none.

    'Tramer 2023 12k' -> one record (12.000 TL, 2023); '12.000 ve 8.500 TL tramer' -> two
    records; 'toplam 35.000' -> ``total_tl``; 'tramer yok' -> ``declared_none``.
    """
    if not text or not text.strip():
        return None
    year_now = current_year if current_year is not None else now().year
    folded = re.sub(r"(?<=\d) (?=\d{3}(?!\d))", ".", fold(text))
    records: list[TramerRecord] = []
    total: int | None = None
    seen: set[tuple[int, int]] = set()

    def add(match: re.Match[str], number_group: int) -> None:
        nonlocal total
        number, unit = match.group(number_group), match.group(number_group + 1)
        currency = match.group(number_group + 2) if match.lastindex and match.lastindex >= number_group + 2 else None
        if _looks_like_year(number, unit, currency):
            return
        amount = _amount(number, unit)
        if amount is None:
            return
        span = (match.start(number_group), match.end(number_group))
        if span in seen:
            return
        seen.add(span)
        if _TOTAL_RE.search(folded[max(0, span[0] - 12) : span[0]]):
            total = amount
            return
        records.append(TramerRecord(amount_tl=amount, year=_nearest_year(folded, span[0], span[1], year_now)))

    for match in _AMOUNT_AFTER.finditer(folded):
        add(match, 1)
        # Further amounts in the same clause ('12.000 TL ve 8.500 TL').
        clause_end = re.search(r"[\n!?;]|\.\s", folded[match.end() :])
        stop = match.end() + (clause_end.start() if clause_end else len(folded) - match.end())
        for extra in re.finditer(_NUMBER + r"\s*(tl|₺|lira)?", folded[match.end() : stop]):
            shifted = re.compile(_NUMBER + r"\s*(tl|₺|lira)?").match(folded, match.end() + extra.start())
            if shifted and (extra.group(3) or extra.group(2)):
                add(shifted, 1)
    for match in _AMOUNT_BEFORE.finditer(folded):
        add(match, 1)

    declared_none = bool(_NONE_RE.search(folded)) and not records and total is None
    if not records and total is None and not declared_none:
        return None
    if records and total is None and len(records) > 1:
        total = sum(r.amount_tl for r in records)
    return TramerInfo(declared_none=declared_none, records=records, total_tl=total)


def parse_tramer_field(value: str | None, *, current_year: int | None = None) -> TramerInfo | None:
    """The structured 'Tramer' field: '2.413 TL', 'Tramer tutarı yok', 'Yok', 'Belirtilmemiş'."""
    if not value or not value.strip():
        return None
    folded = fold(value).strip()
    if folded in {"belirtilmemis", "bilinmiyor", "-", "var"}:
        return None
    if folded in {"yok", "hayir", "0", "0 tl", "tramer yok", "tramer tutari yok", "tramersiz"}:
        return TramerInfo(declared_none=True)
    match = re.fullmatch(r"(?:tramer\s*)?" + _NUMBER + r"\s*(?:tl|₺|lira)?\.?", folded)
    if match:
        amount = _amount(match.group(1), match.group(2))
        if amount is not None:
            return TramerInfo(total_tl=amount)
    return parse_tramer(value, current_year=current_year)
