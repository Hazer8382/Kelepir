"""Tiny Turkish text helpers private to the rules package (matching only, never display).

The rules package must not depend on the parallel normalize implementation for its own
matching (X-list tokens, fuel/colour checks), so it keeps this minimal, pure copy:
Turkish folding plus phrase matching on token boundaries (spec 1.4: never raw substrings,
``"at"`` must not match ``"station"``).
"""

from __future__ import annotations

import re
import unicodedata
from functools import lru_cache

_TR_TABLE = str.maketrans(
    {
        "İ": "i",
        "I": "i",
        "ı": "i",
        "Ş": "s",
        "ş": "s",
        "Ğ": "g",
        "ğ": "g",
        "Ç": "c",
        "ç": "c",
        "Ö": "o",
        "ö": "o",
        "Ü": "u",
        "ü": "u",
        "Â": "a",
        "â": "a",
        "Î": "i",
        "î": "i",
        "Û": "u",
        "û": "u",
    }
)
_DECIMAL_COMMA = re.compile(r"(?<=\d),(?=\d)")
_SEPARATORS = re.compile(r"[\s\-/_]+")
_SEPARATOR_CLASS = r"[\s\-/_]*"


def fold(text: str | None) -> str:
    """Lower-case with Turkish rules, strip diacritics, ``1,6`` -> ``1.6`` (matching only)."""
    if not text:
        return ""
    lowered = text.translate(_TR_TABLE).lower()
    decomposed = unicodedata.normalize("NFKD", lowered)
    stripped = "".join(ch for ch in decomposed if not unicodedata.combining(ch))
    return _DECIMAL_COMMA.sub(".", stripped)


@lru_cache(maxsize=4096)
def _phrase_pattern(folded_phrase: str) -> re.Pattern[str] | None:
    parts = [p for p in _SEPARATORS.split(folded_phrase) if p]
    if not parts:
        return None
    body = _SEPARATOR_CLASS.join(re.escape(p) for p in parts)
    return re.compile(rf"(?<![a-z0-9]){body}(?![a-z0-9])")


def contains_phrase(text: str | None, phrase: str | None) -> bool:
    """True if ``phrase`` occurs in ``text`` on token boundaries (both folded).

    Separators inside the phrase (space, hyphen, slash, underscore) match any run of those
    separators or none (``"easy-r"`` ~ ``"easy r"`` ~ ``"easyr"``); a decimal point is part of
    the token (``"1.6"`` does not match ``"16"`` or ``"11.6"``).
    """
    if not text or not phrase:
        return False
    pattern = _phrase_pattern(fold(phrase).strip())
    if pattern is None:
        return False
    return pattern.search(fold(text)) is not None


def any_phrase(text: str | None, phrases: list[str] | tuple[str, ...]) -> str | None:
    """The first phrase found in ``text`` (see :func:`contains_phrase`), else ``None``."""
    for phrase in phrases:
        if contains_phrase(text, phrase):
            return phrase
    return None


def same_name(a: str | None, b: str | None) -> bool:
    """Case/diacritic-insensitive equality of two names (``"Citroën"`` == ``"CITROEN"``)."""
    if not a or not b:
        return False
    return " ".join(_SEPARATORS.split(fold(a).strip())) == " ".join(_SEPARATORS.split(fold(b).strip()))
