"""Small Turkish text helpers private to the sources package (owner: F).

Same-layer packages cannot share code (docs/contracts.md section 2), so this mirrors the few
helpers of ``kelepir.ingest.textutil`` that the corporate parsers need.
"""

from __future__ import annotations

import re
import unicodedata

_TR_LOWER = str.maketrans({"I": "ı", "İ": "i"})
_TR_FOLD = str.maketrans({"ı": "i", "ş": "s", "ğ": "g", "ç": "c", "ö": "o", "ü": "u", "â": "a", "î": "i", "û": "u"})


def tr_lower(text: str) -> str:
    return text.translate(_TR_LOWER).lower()


def tr_title(text: str) -> str:
    """'ELAZIĞ' -> 'Elazığ', 'İSTANBUL' -> 'İstanbul', 'samsun / tekkeköy' -> 'Samsun / Tekkeköy'."""
    words = []
    for word in tr_lower(text).split():
        first = "İ" if word[0] == "i" else word[0].upper()
        words.append(first + word[1:])
    return " ".join(words)


def fold(text: str) -> str:
    """Matching-only folding: lower-case, Turkish letters -> ASCII, accents removed."""
    lowered = tr_lower(unicodedata.normalize("NFC", text)).translate(_TR_FOLD)
    return "".join(ch for ch in unicodedata.normalize("NFKD", lowered) if not unicodedata.combining(ch))


def compact_key(text: str) -> str:
    """Folded text without spaces/punctuation: 'Sağ Ön Çamurluk' -> 'sagoncamurluk'."""
    return re.sub(r"[^a-z0-9]+", "", fold(text))


def slugify(text: str) -> str:
    """URL slug as Renew builds it: lower-case words joined by '-', dots kept ('1.3-tce')."""
    return re.sub(r"[^a-z0-9.]+", "-", fold(text)).strip("-")


def format_tl(amount: int) -> str:
    """1310000 -> '1.310.000 TL' (cash price text understood by normalize.price_status)."""
    return f"{amount:,}".replace(",", ".") + " TL"


def to_int(value: object) -> int | None:
    """Lenient integer: 1310000, '1310000', '1.310.000', '81330.0', 'null' -> int or None."""
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        return int(value)
    text = str(value).strip()
    if not text or text.lower() in ("null", "none", "undefined", "nan"):
        return None
    if re.fullmatch(r"\d+(?:\.0+)?", text):
        return int(float(text))
    digits = re.sub(r"[.\s]", "", text)
    if re.fullmatch(r"\d+", digits):
        return int(digits)
    return None


def to_bool(value: object) -> bool | None:
    """True/False from booleans and 'true'/'false'/'evet'/'hayır'/'1'/'0'; None if unknown."""
    if isinstance(value, bool):
        return value
    if value is None:
        return None
    text = fold(str(value)).strip()
    if text in ("true", "evet", "1", "var", "yes"):
        return True
    if text in ("false", "hayir", "0", "yok", "no"):
        return False
    return None


def clean(value: object) -> str | None:
    """Trimmed, NFC-normalised string or None for empty / placeholder values.

    NFC matters: Renew sends 'İstanbul' decomposed ('I' + U+0307), which would not match the
    composed spelling in config/cities.yaml.
    """
    if value is None or isinstance(value, bool):
        return None
    text = re.sub(r"\s+", " ", unicodedata.normalize("NFC", str(value))).strip()
    if not text or text.lower() in ("null", "none", "undefined", "-"):
        return None
    return text
