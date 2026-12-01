"""Text helpers shared by the valuation modules (pure functions, no I/O).

Turkish folding and a token normaliser for vehicle texts: TSB 'Tip Adı' strings and listing
version/package texts are normalised the same way, so they can be compared token by token.
TSB names are inconsistent (docs/research/verify_priority_models.json: 'HATCBACK',
'1.6 .JET 120 DCT', '130DCTGSR', 'XTRONIC' vs 'X-TRONIC', 'MULTIDRIVES', '1.2TURBO',
'PASSIONX-PACK'), so we never compare raw substrings ('STATION' contains 'AT').

This module is private to ``kelepir.valuation``; ``kelepir.normalize.text`` owns the general
listing text helpers.
"""

from __future__ import annotations

import functools
import re
import unicodedata
from collections.abc import Iterable, Sequence

_TR_FOLD = str.maketrans(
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


def fold(text: str | None) -> str:
    """Lower-case ASCII folding for matching only ('AĞIR Kasım' -> 'agir kasim')."""
    if not text:
        return ""
    lowered = text.translate(_TR_FOLD).lower()
    decomposed = unicodedata.normalize("NFKD", lowered)
    return "".join(ch for ch in decomposed if not unicodedata.combining(ch))


# Applied in order to folded text. Each rule maps a spelling family to one canonical token.
_ALIASES: tuple[tuple[re.Pattern[str], str], ...] = tuple(
    (re.compile(pattern), repl)
    for pattern, repl in (
        (r"(?<=\d),(?=\d)", "."),  # 1,5 -> 1.5
        (r"\bm\s*/\s*m\b", " mm "),  # Toyota M/M = single-clutch AMT
        (r"\ba\s*/\s*t\b", " at "),
        (r"\bx[\s.\-]*tronic\b|\bxtr\b", " xtronic "),
        (r"\be[\s\-]*cvt\b", " ecvt "),
        (r"\bmulti\s*drive(?:\s*s\b|s\b)?|\bmuldidrive\b|\bmultid\.?\s*s\b|\bmds\b", " multidrives "),
        (r"\bm\s*\.\s*jet\b|\bmulti\s*jet\b|\bmjet\b|(?<![a-z0-9])\.jet\b", " mjet "),
        (r"\bblue\s*hdi\b", " bluehdi "),
        (r"\bblue\s*dci\b", " bluedci "),
        (r"\bf\s*\.\s*hybrid\b|\bhibrit\b|\bhibrid\b|\bhybride?\b", " hybrid "),
        (r"\be[\s\-]*torq\b", " etorq "),
        (r"\be[\s\-]*tech\b", " etech "),
        (r"\beco[\s\-]*g\b", " ecog "),
        (
            r"\bs\s*\.\s*wagon\b|\bstation\s*wagon\b|\bsports?\s*tourer\b|\bs\s*\.\s*tourer\b|\bkombi\b|\bstation\b",
            " wagon ",
        ),
        (r"\bhatch\s*back\b|\bhatcback\b", " hb "),
        (r"\btouring\s*sports?\b", " ts "),
        (r"(?<=[a-z])x[\s\-]*pack\b", " xpack "),  # PASSIONX-PACK
        (r"\bx[\s\-]*pack\b", " xpack "),
        (r"\brs[\s\-]*line\b", " rsline "),
        (r"\bgt[\s\-]*line\b", " gtline "),
        (r"\bc[\s\-]*hr\b", " chr "),
        # VW T-Roc / T-Cross: one model token each, so 'cross' never reads as a body word and the
        # two models never share the model token 't' (TSB 'T-ROC 1.5 TSI ...' vs 'T-CROSS 1.0 TSI ...')
        (r"\bt[\s\-]*roc\b", " troc "),
        (r"\bt[\s\-]*cross\b", " tcross "),
        (r"\bd[\s\-]*4d\b", " d4d "),
        (r"\bt[\s\-]*jet\b", " tjet "),
        (r"\bs[\s\-]*tronic\b", " stronic "),
        (r"\be?s?asy[\s\-]*r\b", " easyr "),
        (r"(\d\.\d)(?=[a-z])", r"\1 "),  # 1.2TURBO -> 1.2 TURBO, 1.0i -> 1.0 i
        # Otokoç / Toyota Plaza write the power glued to its unit ('1.6 MJET 130HP', '... e-CVT 140HP',
        # '90 BG'): split it so the power stage sees 130 / 140 (C-HR 122 hp vs the 140 hp 2nd generation)
        (r"(?<=\d)(hp|ps|bg)\b", r" \1"),
        (r"(\d)(dct|edc|cvt)", r"\1 \2"),  # 130DCT -> 130 DCT
        (r"\bdctgsr\b", " dct gsr "),
        (r"(?<=[a-z]{3})(?=\d{2,3}\b)", " "),  # TCE130 -> TCE 130 (keeps AT6, EAT8, EV40)
    )
)

_TOKEN = re.compile(r"\d+\.\d+|[a-z0-9]+")


def normalize_vehicle_text(text: str | None) -> str:
    """Folded text with canonical spellings (``'COROLLA 1,8 Hibrit X-Pack'`` -> ``'corolla 1.8 hybrid xpack'``)."""
    if not text:
        return ""
    return _normalize_cached(text)


@functools.lru_cache(maxsize=65536)
def _normalize_cached(text: str) -> str:
    # Pure and hot (every TSB type name for every listing and comparable): memoised.
    out = fold(text)
    for pattern, repl in _ALIASES:
        out = pattern.sub(repl, out)
    return " ".join(_TOKEN.findall(out))


def vehicle_tokens(text: str | None) -> list[str]:
    """Tokens of :func:`normalize_vehicle_text` (decimals such as ``1.8`` stay one token)."""
    return normalize_vehicle_text(text).split()


def tokens_of(parts: Iterable[str | None]) -> list[str]:
    """Tokens of several text parts joined with spaces (``None`` parts are skipped)."""
    return vehicle_tokens(" ".join(p for p in parts if p))


# --------------------------------------------------------------------------- token classes

GEAR_AUTO = frozenset(
    {
        "ecvt", "cvt", "xtronic", "multidrives", "edc", "edc6", "edc7", "dct", "ddct", "6dct", "7dct", "tct",
        "dsg", "stronic", "tiptronic", "steptronic", "at", "at6", "at7", "at8", "at9", "6at", "7at", "8at",
        "9at", "eat6", "eat8", "ivt", "otomatik", "ov", "automatic", "powershift", "cvt7",
    }
)
GEAR_AMT = frozenset(
    {
        "mm", "mmt", "multimode", "amt", "5amt", "easyr", "dualogic", "easytronic", "etg", "etg5", "etg6",
        "egs", "mcp", "mcp6", "bmp", "bmp6", "2tronic", "asg", "ags", "ishift", "auto6r", "quickshift",
        "selespeed", "durashift", "softouch", "softip", "allshift", "mta", "smg", "sensodrive",
    }
)
GEAR_MANUAL = frozenset({"manuel", "manual", "mt", "5mt", "6mt", "duz"})

FUEL_DIESEL = frozenset(
    {
        "dci", "bluedci", "mjet", "multijet", "d4d", "tdi", "crdi", "hdi", "bluehdi", "cdti", "tdci", "dizel",
        "diesel", "jtd", "jtdm", "crd", "dtec", "idtec", "ecoblue", "cdi", "bluetec",
    }
)
FUEL_HYBRID = frozenset({"hybrid", "mhev", "hev", "phev", "ehev", "shvs"})
FUEL_ELECTRIC = frozenset({"ev", "electric", "elektrik", "elektrikli", "kwh", "bev", "etron"})
FUEL_LPG = frozenset({"lpg", "ecog", "bifuel", "otogaz"})
FUEL_PETROL = frozenset(
    {
        "benzin", "benzinli", "petrol", "tce", "etorq", "fire", "tjet", "tsi", "tfsi", "vvti", "valvematic",
        "mpi", "gdi", "tgdi", "puretech", "thp", "vti", "ecoboost", "sce", "vtec", "ivtec", "firefly",
    }
)

# Body tokens -> canonical body.
BODY_TOKENS = {
    "sedan": "sedan",
    "hb": "hb",
    "wagon": "wagon",
    "ts": "wagon",
    "sw": "wagon",
    "estate": "wagon",
    "cross": "cross",
    "crossover": "cross",
    "suv": "cross",
    "coupe": "coupe",
    "cabrio": "cabrio",
    "van": "van",
    "pickup": "pickup",
}

# Generation / emission / marketing tokens that are not trims.
NOISE_TOKENS = frozenset(
    {
        "fl", "faz", "faz2", "e6", "e6d", "e6dt", "e5", "e4", "gsr", "euro", "yeni", "new", "kapi", "kapili", "i",
        "hp", "ps", "bg", "tb", "turbo", "16v", "8v", "12v", "vvt", "4x2", "4x4", "2wd", "4wd", "awd", "trac",
        "s", "d", "n", "ve", "ile", "the", "otomobil", "arac",
    }
)

_DISPLACEMENT = re.compile(r"^\d\.\d$")
_YEAR = re.compile(r"^(19|20)\d{2}$")


def is_displacement(token: str) -> bool:
    """'1.8' -> True (0.6-6.5 litres)."""
    return bool(_DISPLACEMENT.match(token)) and 0.6 <= float(token) <= 6.5


def is_year(token: str) -> bool:
    return bool(_YEAR.match(token))


def power_value(token: str) -> int | None:
    """Engine power written in a type name (2-3 digit number 50-400), else ``None``."""
    if token.isdigit() and 2 <= len(token) <= 3:
        value = int(token)
        if 50 <= value <= 400:
            return value
    return None


def fuel_class(tokens: Iterable[str]) -> str | None:
    """'electric' | 'hybrid' | 'diesel' | 'lpg' | 'petrol' | None from tokens (strongest first)."""
    toks = set(tokens)
    if toks & FUEL_ELECTRIC or any(re.match(r"^ev\d{2,3}$", t) for t in toks):
        return "electric"
    if toks & FUEL_HYBRID or ("etech" in toks and "hybrid" in toks):
        return "hybrid"
    if toks & FUEL_DIESEL:
        return "diesel"
    if toks & FUEL_LPG:
        return "lpg"
    if toks & FUEL_PETROL:
        return "petrol"
    return None


def fuel_field_class(fuel: str | None) -> str | None:
    """Fuel field ('Benzin', 'Dizel', 'Hibrit', 'Benzin & LPG', 'Elektrik') -> class."""
    toks = vehicle_tokens(fuel)
    if not toks:
        return None
    cls = fuel_class(toks)
    if cls is not None:
        return cls
    return None


def gear_signal(tokens: Iterable[str]) -> str:
    """'amt' | 'auto' | 'manual' | 'none' from type-name tokens (AMT wins over generic tokens)."""
    toks = set(tokens)
    if toks & GEAR_AMT:
        return "amt"
    if toks & GEAR_AUTO:
        return "auto"
    if toks & GEAR_MANUAL:
        return "manual"
    return "none"


def body_of(tokens: Iterable[str]) -> str | None:
    """Canonical body from tokens; 'cross' + 'wagon' (Egea Cross Wagon) -> 'crosswagon'."""
    bodies = [BODY_TOKENS[t] for t in tokens if t in BODY_TOKENS]
    if not bodies:
        return None
    if "cross" in bodies and "wagon" in bodies:
        return "crosswagon"
    return bodies[0]


# --------------------------------------------------------------------------- patterns

# models.yaml documents ``tsb_type_patterns`` as Python regular expressions searched in the folded
# TSB 'Tip Adı' ('^corolla 1\.8 hybrid\b'); simple patterns are token sequences with '*'.
_REGEX_SYNTAX = re.compile(r"[\\^$()\[\]{}?|+]")


def is_regex_pattern(pattern: str) -> bool:
    """True for a regular-expression pattern (contains one of ``\\ ^ $ ( ) [ ] { } ? | +``)."""
    return bool(_REGEX_SYNTAX.search(pattern))


@functools.lru_cache(maxsize=2048)
def _compiled(pattern: str) -> re.Pattern[str] | None:
    try:
        return re.compile(pattern, re.IGNORECASE)
    except re.error:
        return None


@functools.lru_cache(maxsize=65536)
def _folded_name(text: str) -> str:
    return " ".join(fold(text).split())


@functools.lru_cache(maxsize=4096)
def _pattern_parts(pattern: str) -> tuple[tuple[str, ...], ...]:
    return tuple(tuple(p) for p in (vehicle_tokens(chunk) for chunk in pattern.split("*")) if p)


def pattern_matches(pattern: str, tokens: Sequence[str], *, text: str | None = None) -> bool:
    """Pattern match used for ``models.yaml: tsb_type_patterns``.

    Regular expressions (the models.yaml format, e.g. ``'^corolla 1\\.8 hybrid\\b'``) are searched
    case-insensitively in the folded type name ``text`` (whitespace collapsed) when given, then in
    the canonical token text ``' '.join(tokens)``; an invalid expression falls back to the token
    rule below.

    Token patterns: the pattern's tokens must appear contiguously and in order; ``*`` matches any
    number of tokens. ``'COROLLA 1.8 HYBRID'`` matches 'COROLLA 1.8 HYBRID DREAM E-CVT' but neither
    'COROLLA HB 1.8 HYBRID ...' nor the facelift 'COROLLA HYBRID 1.8 ... FL'.
    """
    if is_regex_pattern(pattern):
        rx = _compiled(pattern)
        if rx is not None:
            if text is not None and rx.search(_folded_name(text)):
                return True
            return rx.search(" ".join(tokens)) is not None
    parts = _pattern_parts(pattern)
    if not parts:
        return True
    pos = 0
    for part in parts:
        found = _find_sublist(tokens, part, pos)
        if found < 0:
            return False
        pos = found + len(part)
    return True


def _find_sublist(tokens: Sequence[str], part: Sequence[str], start: int) -> int:
    n = len(part)
    wanted = list(part)
    for i in range(start, len(tokens) - n + 1):
        if list(tokens[i : i + n]) == wanted:
            return i
    return -1


def format_tl(amount: int | float | None) -> str:
    """Turkish thousands separators: 1150000 -> '1.150.000'."""
    if amount is None:
        return "?"
    return f"{round(amount):,}".replace(",", ".")


def format_pct(value: float, *, digits: int = 1) -> str:
    """Turkish decimal comma: 4.5 -> '4,5'."""
    text = f"{value:.{digits}f}".replace(".", ",")
    if "," in text:
        text = text.rstrip("0").rstrip(",")
    return text
