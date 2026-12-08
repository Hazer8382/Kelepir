"""The Gözcü's model list (decisions.md U19, U20, U23, U26; release 1.1 CONTRACT-1.1.md section 4).

The Chrome extension opens a listing page only for new result rows of the user's model list: every
P1/P2 family of the models catalog plus the favourites, per family the make and model keywords, the
model years, the tier, the favourite flag, the engine keywords (they tell a Corolla 1.8 Hybrid row from
a 1.5 one) and the km limit, the X model names that contain a listed model word ("Corolla Cross") and
the words of the excluded engines (U23: "1.0", "999 cc"), and the F2 cash band (``price.band_min`` /
``band_max``: a row priced outside it is rejected at row level anyway, so the Gözcü never opens it).

Two producers share this module:

- ``extension/tools/make_whitelist.py`` bakes the list into ``extension/lib/models-whitelist.js`` at
  build time from the repo's config files (:func:`build_from_files`; the owner's list, also the
  extension's fallback);
- the app serves the list of the *running* configuration at ``GET /api/gozcu/whitelist``
  (:func:`whitelist_for_config`): the catalog with the user's profile applied (favourites, ``makes``
  allowlist, ``show_risky``), the effective price band, km limits and model years. Without a profile
  and without DB overrides both give the same data. U34: with ``focus.only`` the served list holds only
  the focus families (``focus.notify_all``: no price band, no upper model year); the baked list stays
  the full catalog list (the extension's fallback).

Keywords are folded exactly like ``extension/lib/gozcu-plan.js`` foldWords (Turkish lower case, ASCII
letters and digits, one space between tokens) and match on token boundaries only, never as raw
substrings.

Favourites come from the catalog when it marks them (a family with ``favourite: true``, or
``extensions.favourites``: a list of family keys or of favourite groups whose ``families`` list names
them - the form kelepir.rules.favourites reads -, or a mapping whose ``families`` lists name them);
otherwise from :data:`DEFAULT_FAVOURITES` (the U19 decision). With a profile applied the profile's
favourites (the groups :func:`kelepir.config.profile.apply_profile_to_models` kept) are the list, even
when empty. A family of tier X (U23: every 1.0-litre engine) is never on the list, not even as a
favourite, and its engine words are never used.

Pure functions on plain mappings (the YAML form of models.yaml); only PyYAML and the standard library
are imported, so the build script runs without the app's other dependencies. No side effects at
import time.
"""

from __future__ import annotations

import hashlib
import json
import re
import unicodedata
from collections.abc import Callable, Iterable, Mapping, Sequence
from pathlib import Path
from typing import Any

import yaml

LIST_TIERS = ("P1", "P2")
TIER_RANK = {"P1": 1, "P2": 2, "P3": 3, "P4": 4, "X": 9}
# U19 (2026-11-30) with the main session's decisions: Corolla 1.8 Hybrid (sedan, HB/TS), Clio 5 1.3 TCe
# EDC (U23: not the 1.0 X-Tronic), Megane 4 1.3 TCe / 1.5 dCi / 1.5 Blue dCi EDC (not the P3 1.2 TCe).
# Used only when models.yaml marks no favourite (and no profile is applied).
DEFAULT_FAVOURITES: tuple[str, ...] = ()  # public build: no default favourites (the profile chooses them)
# Other spellings of a make in titles and URL slugs (folded).
MAKE_ALIASES = {"volkswagen": ("vw",)}
# An X model entry with any of these fields is conditional (engine, years, gearbox, fuel): not a name rule.
X_CONDITION_KEYS = ("tokens", "years", "gearbox_classes", "fuel")
# models.yaml ``extensions`` key the profile layer stores its data under (kelepir.config.profile.CATALOG_EXT_KEY).
PROFILE_EXT_KEY = "_profile"
SOURCE_FILES = "config/models.yaml"
SOURCE_PROFILE = "config/models.yaml + profile.yaml"
ORIGIN_MODELS = "models.yaml"
ORIGIN_DEFAULT = "varsayılan (U19)"
ORIGIN_PROFILE = "profil"
# Answer format of GET /api/gozcu/whitelist.
FORMAT = "kelepir-whitelist/1"


# --------------------------------------------------------------------------- text helpers


def fold_words(text: object) -> str:
    """Comparison form, identical to lib/gozcu-plan.js foldWords."""
    s = str(text if text is not None else "").replace("İ", "i").replace("I", "ı").lower().replace("ı", "i")
    s = unicodedata.normalize("NFD", s)
    s = "".join(ch for ch in s if not 0x300 <= ord(ch) <= 0x36F)  # combining marks, as in the JS
    return re.sub(r"[^a-z0-9]+", " ", s).strip()


def has_words(text: str, phrase: str) -> bool:
    """True when `phrase` occurs in `text` on token boundaries (both folded)."""
    return bool(phrase) and f" {phrase} " in f" {text} "


def minimal(words: Iterable[object]) -> list[str]:
    """Folded phrases in first-seen order, without duplicates and without a phrase that contains
    another one of the list (it can never match where the shorter one does not)."""
    seen: list[str] = []
    for word in words:
        folded = fold_words(word)
        if folded and folded not in seen:
            seen.append(folded)
    return [w for w in seen if not any(o != w and has_words(w, o) for o in seen)]


def _present(value: Any) -> bool:
    """Whether a condition field of an X entry is set. A year range counts only with a bound (the
    catalog's pydantic form always carries ``{"min": null, "max": null}``)."""
    if isinstance(value, Mapping):
        return any(v is not None for v in value.values())
    return bool(value)


# --------------------------------------------------------------------------- catalog pieces


def tier_of(family: Mapping[str, Any]) -> str:
    """The family tier, or the best P1/P2 variant tier of a family listed for one of its variants."""
    tiers = [str(family.get("tier") or "P4")]
    tiers += [str(v.get("tier")) for v in family.get("variants") or [] if v.get("tier")]
    listed = [t for t in tiers if t in LIST_TIERS]
    return min(listed, key=TIER_RANK.__getitem__) if listed else tiers[0]


def favourite_keys(data: Mapping[str, Any]) -> tuple[list[str], str]:
    """Favourite family keys and where they came from ('models.yaml' or the U19 default)."""
    families = data.get("families") or []
    marked = [str(f["key"]) for f in families if f.get("favourite") is True or f.get("favori") is True]
    extensions = data.get("extensions") or {}
    block = extensions.get("favourites", extensions.get("favoriler"))
    if isinstance(block, list):
        for item in block:
            if isinstance(item, str):
                marked.append(item)
            elif isinstance(item, Mapping):  # a favourite group (kelepir.rules.favourites)
                for key in ("families", "aileler", "keys"):
                    if isinstance(item.get(key), list):
                        marked += [str(k) for k in item[key] if isinstance(k, str)]
    elif isinstance(block, Mapping):
        groups = [block, *(v for v in block.values() if isinstance(v, Mapping))]
        for group in groups:
            for key in ("families", "aileler", "keys"):
                if isinstance(group.get(key), list):
                    marked += [str(k) for k in group[key] if isinstance(k, str)]
    if marked:
        return list(dict.fromkeys(marked)), ORIGIN_MODELS
    return list(DEFAULT_FAVOURITES), ORIGIN_DEFAULT


def km_limits(data: Mapping[str, Any], calibration: Mapping[str, Any] | None) -> dict[str, int | None]:
    """Per family the highest km a row may show and still be worth opening (U26, 2026-11-30): a
    confidently read km above ``calibration.km_hide_above`` (rules.yaml ``extensions.calibration``,
    200,000; the profile's ``km_max``) hides the car, except the exempt families (Corolla 1.8 Hybrid)
    whose favourite ceiling (220,000) applies; a favourite with a lower ceiling (Clio 5 / Megane 4:
    180,000) is a visible ❌ above it. Families without an entry use the key ``"*"``."""
    calibration = calibration or {}
    hide_above = calibration.get("km_hide_above", 200_000)
    exempt = set(calibration.get("km_hide_exempt_families") or [])
    limits: dict[str, int | None] = {"*": int(hide_above) if hide_above else None}
    groups = (data.get("extensions") or {}).get("favourites") or []
    for group in groups if isinstance(groups, list) else []:
        if not isinstance(group, Mapping):
            continue
        ceiling = group.get("km_no_penalty_max")
        for key in group.get("families") or []:
            if not isinstance(ceiling, int) or ceiling <= 0:
                continue
            if key in exempt or not hide_above:
                limits[str(key)] = ceiling
            else:
                limits[str(key)] = min(ceiling, int(hide_above))
    for key in exempt:
        limits.setdefault(str(key), None)
    return limits


def years_of(family: Mapping[str, Any]) -> list[int | None]:
    years = family.get("years") or {}
    low, high = years.get("min"), years.get("max")
    return [int(low) if low is not None else None, int(high) if high is not None else None]


def clip_years(years: list[int | None], year_range: Sequence[int | None]) -> list[int | None] | None:
    """A family's years inside the user's model-year filter (``filters.year_min`` / ``year_max``);
    None when nothing is left (the family is never worth opening)."""
    low, high = years
    lo_filter, hi_filter = (list(year_range) + [None, None])[:2]
    if lo_filter is not None:
        low = max(low, int(lo_filter)) if low is not None else int(lo_filter)
    if hi_filter is not None:
        high = min(high, int(hi_filter)) if high is not None else int(hi_filter)
    if low is not None and high is not None and low > high:
        return None
    return [low, high]


def make_words(make: object) -> list[str]:
    folded = fold_words(make)
    return minimal([folded, *MAKE_ALIASES.get(folded, ())])


def list_entries(
    data: Mapping[str, Any],
    favourites: Iterable[str],
    kms: Mapping[str, int | None] | None = None,
    *,
    makes: Iterable[str] = (),
    year_range: Sequence[int | None] = (None, None),
    only: Callable[[str], bool] | None = None,
    open_end: bool = False,
) -> list[dict[str, Any]]:
    """One entry per family on the user's list (P1/P2 or favourite), in catalog order. ``makes``: the
    profile's make allowlist (empty = every make); ``year_range``: the model-year filter. ``only``
    (U34 ``focus.only``): exactly the families it accepts (any tier but X); ``open_end`` (U34
    ``focus.notify_all``): no upper model year (a newer facelift of a focus model is opened too)."""
    favs = set(favourites)
    kms = kms or {}
    allowed = {fold_words(m) for m in makes if fold_words(m)}
    entries: list[dict[str, Any]] = []
    for family in data.get("families") or []:
        key = str(family.get("key") or "")
        tier = tier_of(family)
        if not key or str(family.get("tier") or "") == "X":
            continue  # an X family (U23 1.0 engines) is never listed, not even as a favourite
        if only is not None:
            if not only(key):
                continue  # U34: the Gözcü opens only the focus families' pages
        elif tier not in LIST_TIERS and key not in favs:
            continue
        if allowed and fold_words(family.get("make")) not in allowed:
            continue  # a make outside the profile's allowlist is hidden by the rules anyway
        family_years = years_of(family)
        if open_end:
            family_years = [family_years[0], None]
        years = clip_years(family_years, year_range)
        if years is None:
            continue
        words = minimal([family.get("model"), *(family.get("model_aliases") or [])])
        engines = minimal(
            token for v in family.get("variants") or [] if str(v.get("tier") or "") != "X"
            for token in v.get("engine_tokens") or []
        )
        entries.append({
            "family": key,
            "model": str(family.get("model") or ""),
            "makes": make_words(family.get("make")),
            "words": words,
            "years": years,
            "tier": tier,
            "fav": key in favs,
            "engines": [e for e in engines if e not in words],
            "kmMax": kms.get(key, kms.get("*")),
        })
    return entries


def _listed_tokens(data: Mapping[str, Any], entries: list[dict[str, Any]]) -> set[str]:
    """Folded engine and gearbox tokens of the listed families (an exclusion word must never hit them)."""
    listed = {e["family"] for e in entries}
    tokens: set[str] = set()
    for family in data.get("families") or []:
        if str(family.get("key") or "") not in listed:
            continue
        for variant in family.get("variants") or []:
            tokens.update(fold_words(t) for t in variant.get("engine_tokens") or [])
            for option in variant.get("gearbox_options") or []:
                if isinstance(option, Mapping):
                    tokens.update(fold_words(t) for t in option.get("tokens") or [])
    return tokens


def token_exclusions(data: Mapping[str, Any], entries: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """U23: words of X entries that always mean an excluded engine: unconditional engine entries (only
    ``tokens``, e.g. '1.0') and the tokens of model entries naming a listed model ('Clio' + 'x-tronic').
    A token that a listed family itself uses is left out (it would hide wanted rows)."""
    x = data.get("x") or {}
    used = _listed_tokens(data, entries)
    listed_words = {w for e in entries for w in e["words"]}
    out: list[dict[str, Any]] = []
    for item in [*(x.get("engines") or []), *(x.get("models") or [])]:
        tokens = item.get("tokens") or []
        if not tokens or any(_present(item.get(k)) for k in ("years", "gearbox_classes", "fuel")):
            continue
        models = [fold_words(m) for m in item.get("models") or []]
        if item.get("makes") and not models:
            continue  # make-conditional engine entry: the JS list has no make condition for exclusions
        if models and not any(m in listed_words for m in models):
            continue
        words = [w for w in minimal(tokens) if w not in used]
        if words:
            makes = minimal(w for mk in item.get("makes") or [] for w in make_words(mk))
            out.append({"id": str(item.get("id") or ""), "makes": makes, "words": words})
    return out


def exclusions(data: Mapping[str, Any], entries: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Unconditional X model names that contain a listed model word of the same make, then the U23
    token exclusions (:func:`token_exclusions`)."""
    out: list[dict[str, Any]] = []
    for item in (data.get("x") or {}).get("models") or []:
        if any(_present(item.get(k)) for k in X_CONDITION_KEYS) or not item.get("models"):
            continue
        makes = minimal(w for mk in item.get("makes") or [] for w in make_words(mk))
        names = []
        for name in item["models"]:
            folded = fold_words(name)
            for entry in entries:
                if makes and not set(makes) & set(entry["makes"]):
                    continue
                if any(w != folded and has_words(folded, w) for w in entry["words"]):
                    names.append(folded)
                    break
        if names:
            out.append({"id": str(item.get("id") or ""), "makes": makes, "words": minimal(names)})
    return out + token_exclusions(data, entries)


# --------------------------------------------------------------------------- the list


def price_band(low: object, high: object) -> dict[str, int] | None:
    return {"min": int(low), "max": int(high)} if low is not None and high is not None else None  # type: ignore[call-overload]


def whitelist_data(
    data: Mapping[str, Any],
    *,
    band: dict[str, int] | None,
    calibration: Mapping[str, Any] | None,
    favourites: Iterable[str] | None = None,
    origin: str | None = None,
    makes: Iterable[str] = (),
    year_range: Sequence[int | None] = (None, None),
    source: str = SOURCE_FILES,
    only: Callable[[str], bool] | None = None,
    open_end: bool = False,
) -> tuple[dict[str, Any], list[str]]:
    """The whitelist (what models-whitelist.js exports as ``DATA``) and the favourite keys the catalog
    does not know (skipped). ``favourites`` None = :func:`favourite_keys` of the catalog. ``only`` /
    ``open_end``: the U34 focus (:func:`list_entries`)."""
    if favourites is None:
        fav_list, fav_origin = favourite_keys(data)
    else:
        fav_list, fav_origin = list(favourites), origin or ORIGIN_PROFILE
    known = {str(f.get("key")) for f in data.get("families") or []}
    missing = [k for k in fav_list if k not in known]
    entries = list_entries(data, fav_list, km_limits(data, calibration), makes=makes, year_range=year_range,
                           only=only, open_end=open_end)
    exclude = exclusions(data, entries)
    # An engine word that contains an exclusion word can never match (the row is excluded first).
    banned = [w for item in exclude for w in item["words"]]
    for entry in entries:
        entry["engines"] = [e for e in entry["engines"] if not any(has_words(e, w) for w in banned)]
    return {
        "source": source,
        "tiers": list(LIST_TIERS),
        "favourites": fav_origin,
        "priceBand": band,
        "entries": entries,
        "exclude": exclude,
    }, missing


def _read_yaml(path: Path) -> dict[str, Any]:
    if not path.exists():
        return {}
    loaded = yaml.safe_load(path.read_text(encoding="utf-8"))
    return loaded if isinstance(loaded, dict) else {}


def build_from_files(models_path: Path, settings_path: Path, rules_path: Path) -> tuple[dict[str, Any], list[str]]:
    """The owner's list from the repo's config files (extension/tools/make_whitelist.py): models.yaml,
    settings.yaml ``price.band_min`` / ``band_max`` and rules.yaml ``extensions.calibration``."""
    data = _read_yaml(Path(models_path))
    price = _read_yaml(Path(settings_path)).get("price") or {}
    rules = _read_yaml(Path(rules_path))
    calibration = (rules.get("extensions") or {}).get("calibration") or {}
    return whitelist_data(data, band=price_band(price.get("band_min"), price.get("band_max")), calibration=calibration)


def whitelist_for_config(config: Any) -> dict[str, Any]:
    """The list of the running configuration (a :class:`kelepir.config.loader.ConfigBundle`): the
    catalog with the user's profile applied (favourites, ``makes`` allowlist, ``show_risky``), the
    effective price band (settings.yaml < profile < DB override), the km limits of the effective
    rules and the model-year filter. Without a profile and overrides it equals the baked list."""
    models = config.models
    data = models.model_dump(mode="json") if hasattr(models, "model_dump") else dict(models or {})
    rules = config.rules
    rule_ext = (rules.extensions if hasattr(rules, "extensions") else (rules or {}).get("extensions")) or {}
    calibration = rule_ext.get("calibration") if isinstance(rule_ext, Mapping) else None
    settings = config.settings
    band = price_band(settings.price.band_min, settings.price.band_max)
    filters = getattr(settings, "filters", None)
    year_range = (getattr(filters, "year_min", None), getattr(filters, "year_max", None))
    # U34 focus.only: only the focus families' pages are opened; with notify_all every one of them is
    # shown whatever its price or (newer) model year, so no price band and no upper year either
    focus = getattr(settings, "focus", None)
    only = focus.matches if focus is not None and focus.only_active else None
    open_end = bool(only is not None and focus is not None and focus.notify_active)
    if open_end:
        band = None
    extensions = data.get("extensions") or {}
    stored = extensions.get(PROFILE_EXT_KEY)
    if isinstance(stored, Mapping):  # a profile is applied: its favourites (even none) and makes
        groups = extensions.get("favourites") or []
        favourites: list[str] = []
        for group in groups if isinstance(groups, list) else []:
            if isinstance(group, Mapping):
                favourites += [str(k) for k in group.get("families") or [] if str(k) not in favourites]
        makes = [str(m) for m in stored.get("makes") or []]
        result, _missing = whitelist_data(
            data, band=band, calibration=calibration, favourites=favourites, origin=ORIGIN_PROFILE,
            makes=makes, year_range=year_range, source=SOURCE_PROFILE, only=only, open_end=open_end,
        )
        return result
    result, _missing = whitelist_data(data, band=band, calibration=calibration, year_range=year_range,
                                      only=only, open_end=open_end)
    return result


def whitelist_rev(data: Mapping[str, Any]) -> str:
    """Short content hash of a list: the extension fetches the list again when it changes."""
    text = json.dumps(data, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:16]


__all__ = [
    "DEFAULT_FAVOURITES",
    "FORMAT",
    "LIST_TIERS",
    "build_from_files",
    "exclusions",
    "favourite_keys",
    "fold_words",
    "has_words",
    "km_limits",
    "list_entries",
    "minimal",
    "whitelist_data",
    "whitelist_for_config",
    "whitelist_rev",
]
