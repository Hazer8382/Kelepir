"""User profile ``<data_dir>/profile.yaml`` (release 1.1, decision U31; docs/release/CONTRACT-1.1.md
section 1). Owner: workstream A.

The profile is the user's own answers (first-run wizard, panel 'Ayarlar'); it is never in git.
**No profile file = today's behaviour**: every function here is only applied when a profile exists.

Precedence of settings: ``config/settings.yaml`` < profile < DB ``settings_override``.
:func:`profile_overrides` turns the profile into dotted settings keys; the loader applies them as
one block on top of settings.yaml and then the DB overrides on top of that.

The profile also adjusts the content files (copies, the files on disk are never changed):

- :func:`apply_profile_to_models`: favourites -> tier P1 + the favourite badge; ``show_risky``
  X entries leave the X list (shown as P3 with the X reason as a warning, linked tier-X
  families become P3); the ``makes`` allowlist. The rules read these through
  :func:`profile_catalog_data` (``kelepir.rules.filters``).
- :func:`apply_profile_to_rules`: the km limit (``km_max`` / ``km_max_exempt``) and the paint
  switches (U15/U25 hide rules). Pillar, chassis and structural hiding can never be switched off.
- :func:`apply_profile_to_keywords`: the paint switches for the R keyword phrases.
- :func:`apply_profile_to_cities`: the distance reference (``base_city``).

Catalog helpers for the UI/wizard: :func:`catalog_families`, :func:`catalog_makes`,
:func:`risky_entries`. :func:`profile_from_config` derives a profile that reproduces the running
configuration (form defaults; saving it unchanged changes nothing).

Pure functions apart from :func:`load_profile` / :func:`save_profile` (file I/O on call) and the
lazy loads of the catalog helpers when no catalog is passed. No side effects at import time.
"""

from __future__ import annotations

import copy
import dataclasses
import logging
import os
import re
import tempfile
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import time
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal, Self

import yaml
from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator, model_validator

from kelepir.config.schemas import (
    CitiesFile,
    KeywordsFile,
    ModelsFile,
    RulesFile,
    XEntry,
    XSection,
)
from kelepir.config.settings import GOZCU_SITES, ResolvedPaths, Settings, parse_hours
from kelepir.core.enums import GearboxClass, Part, PartStatus, Severity, Tier

if TYPE_CHECKING:
    from kelepir.config.loader import ConfigBundle

log = logging.getLogger(__name__)

PROFILE_FILE = "profile.yaml"
PROFILE_VERSION = 1
AI_PROVIDERS: tuple[str, ...] = ("none", "claude_cli", "anthropic", "openai", "gemini")
WEEKDAYS: tuple[str, ...] = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")
WEEKDAY_LABELS_TR: dict[str, str] = {
    "mon": "Pzt", "tue": "Sal", "wed": "Çar", "thu": "Per", "fri": "Cum", "sat": "Cmt", "sun": "Paz",
}
AI_PROVIDER_LABELS_TR: dict[str, str] = {
    "none": "Yapay zekâ kapalı (yalnız kurallar)",
    "claude_cli": "Claude (bilgisayardaki claude CLI oturumu)",
    "anthropic": "Anthropic API anahtarı",
    "openai": "OpenAI API anahtarı",
    "gemini": "Google Gemini API anahtarı",
}

# models.yaml ``extensions`` key that carries the profile's catalog data at runtime (never in YAML).
CATALOG_EXT_KEY = "_profile"

# Paint switches (decisions U15/U25). Only these cells/phrases change; pillar, podye, chassis,
# floor, roof-rail and welding rules stay R whatever the profile says.
HOOD_SOFT_STATUSES = frozenset(
    {PartStatus.LOCAL_PAINTED, PartStatus.PAINTED, PartStatus.PUTTY, PartStatus.STRAIGHTENED, PartStatus.REPLACED}
)
ROOF_SOFT_STATUSES = frozenset({PartStatus.LOCAL_PAINTED, PartStatus.PAINTED, PartStatus.PUTTY})
HOOD_ROOF_KEYWORDS: dict[str, str] = {
    "kaput_boyali": "Kaputta boya var: hangi sebeple boyandı, ne kadar? (Ayarlar: kaput boyası yalnız uyarı)",
    "kaput_lokal": "Kaputtaki lokal boya ne kadar? (Ayarlar: kaput boyası yalnız uyarı)",
    "kaput_macun": "Kaputta macun var: hangi darbe, ne kadar? (Ayarlar: kaput işlemi yalnız uyarı)",
    "kaput_degisen": "Kaput neden değişti? Ön panel / podye işlemi var mı?",
    "tavan_boyali": "Tavan neden boyandı? Tavan sacında kaynak/kesme var mı?",
    "tavan_lokal": "Tavandaki lokal boya ne kadar? Tavan sacında kaynak/kesme var mı?",
}
HEAVY_PAINT_KEYWORDS: dict[str, str] = {
    "cok_parca_boyali": "Hangi parçalar boyalı, neden? Ekspertiz raporu var mı?",
}
HIDE_COUNT_OFF = 13  # rules._config DamageOptions max: a car with every body panel worked stays hidden

_TIME_RE = re.compile(r"^\s*(\d{1,2}):(\d{2})\s*$")


# =========================================================================== model


class _ProfileModel(BaseModel):
    model_config = ConfigDict(extra="forbid")


class AiProfile(_ProfileModel):
    provider: Literal["none", "claude_cli", "anthropic", "openai", "gemini"] = "none"
    model: str | None = None  # provider default when null
    daily_limit: int = Field(default=20, ge=0, le=1000)  # -> claude.caps.auto_daily_*
    hourly_user_limit: int = Field(default=5, ge=0, le=200)  # -> claude.caps.user_hourly

    @field_validator("model", mode="before")
    @classmethod
    def _blank_model(cls, value: Any) -> Any:
        if isinstance(value, str) and not value.strip():
            return None
        return value.strip() if isinstance(value, str) else value


class PaintProfile(_ProfileModel):
    hide_hood_roof: bool = True  # false = hood/roof paint only a warning (shown, never ✅)
    hide_heavy_paint: bool = True  # false = a largely painted body / full repaint only a warning
    hide_structural: bool = True  # pillars/chassis: always hidden (cannot be switched off)

    @field_validator("hide_structural", mode="after")
    @classmethod
    def _always_structural(cls, value: bool) -> bool:
        return True  # contract: pillar/chassis/structural hiding can never be switched off


class FiltersProfile(_ProfileModel):
    price_min: int = Field(default=500_000, gt=0)  # -> price.band_min
    price_max: int = Field(default=2_000_000, gt=0)  # -> price.band_max
    budget: int | None = Field(default=None, gt=0)  # -> price.budget_after_negotiation (null = price_max)
    year_min: int | None = Field(default=None, ge=1950, le=2100)
    year_max: int | None = Field(default=None, ge=1950, le=2100)
    km_max: int | None = Field(default=200_000, gt=0)  # null = no limit
    km_max_exempt: list[str] = Field(default_factory=list)  # family keys (or favourite group keys)
    automatic_only: bool = True
    makes: list[str] = Field(default_factory=list)  # empty = every make
    favourites: list[str] = Field(default_factory=list)  # family keys -> P1 + favourite badge
    show_risky: list[str] = Field(default_factory=list)  # X entry ids still shown (P3 + warning)
    base_city: str | None = None  # null = no distance rule
    paint: PaintProfile = Field(default_factory=PaintProfile)

    @field_validator("km_max_exempt", "makes", "favourites", "show_risky", mode="after")
    @classmethod
    def _unique_names(cls, values: list[str]) -> list[str]:
        out: list[str] = []
        for raw in values:
            name = str(raw).strip()
            if name and name not in out:
                out.append(name)
        return out

    @field_validator("base_city", mode="before")
    @classmethod
    def _blank_city(cls, value: Any) -> Any:
        if isinstance(value, str):
            return value.strip() or None
        return value

    @model_validator(mode="after")
    def _ranges(self) -> Self:
        if self.price_min >= self.price_max:
            raise ValueError("en düşük fiyat en yüksek fiyattan küçük olmalı")
        if self.budget is not None and not (self.price_min <= self.budget <= self.price_max):
            raise ValueError("bütçe fiyat aralığının içinde olmalı")
        if self.year_min is not None and self.year_max is not None and self.year_min > self.year_max:
            raise ValueError("en eski model yılı en yeni model yılından büyük olamaz")
        return self

    @property
    def effective_budget(self) -> int:
        return self.budget if self.budget is not None else self.price_max


def _hhmm(value: Any, *, end: bool) -> str:
    match = _TIME_RE.match(str(value or ""))
    if match is None:
        raise ValueError("saat SS:DD biçiminde olmalı (ör. 08:00)")
    hour, minute = int(match.group(1)), int(match.group(2))
    if (hour, minute) == (24, 0) and end:
        return "24:00"
    if not (0 <= hour <= 23 and 0 <= minute <= 59):
        raise ValueError("saat 00:00-23:59 arasında olmalı (bitiş için 24:00 da olur)")
    return f"{hour:02d}:{minute:02d}"


class ActiveHours(_ProfileModel):
    start: str = "08:00"
    end: str = "22:00"

    @field_validator("start", mode="before")
    @classmethod
    def _start(cls, value: Any) -> str:
        return _hhmm(value, end=False)

    @field_validator("end", mode="before")
    @classmethod
    def _end(cls, value: Any) -> str:
        return _hhmm(value, end=True)

    @property
    def window(self) -> str:
        """``"08:00-22:00"`` (settings ``gozcu.active_hours`` format)."""
        return f"{self.start}-{self.end}"


class ScheduleProfile(_ProfileModel):
    active_hours: ActiveHours = Field(default_factory=ActiveHours)
    days: list[Literal["mon", "tue", "wed", "thu", "fri", "sat", "sun"]] = Field(
        default_factory=lambda: list(WEEKDAYS)  # type: ignore[arg-type]
    )

    @field_validator("days", mode="after")
    @classmethod
    def _ordered_days(cls, values: list[str]) -> list[str]:
        return [d for d in WEEKDAYS if d in values]


class StorageProfile(_ProfileModel):
    data_dir: str | None = None  # chosen folder (null = default data/)

    @field_validator("data_dir", mode="before")
    @classmethod
    def _blank_dir(cls, value: Any) -> Any:
        if isinstance(value, str):
            return value.strip() or None
        return value


class NotifyProfile(_ProfileModel):
    telegram: bool = False


class Profile(_ProfileModel):
    """``<data_dir>/profile.yaml`` (CONTRACT-1.1 section 1)."""

    version: int = PROFILE_VERSION
    mode: Literal["local", "server"] = "local"
    ai: AiProfile = Field(default_factory=AiProfile)
    platforms: list[Literal["sahibinden", "arabam"]] = Field(
        default_factory=lambda: list(GOZCU_SITES)  # type: ignore[arg-type]
    )
    filters: FiltersProfile = Field(default_factory=FiltersProfile)
    schedule: ScheduleProfile = Field(default_factory=ScheduleProfile)
    storage: StorageProfile = Field(default_factory=StorageProfile)
    notify: NotifyProfile = Field(default_factory=NotifyProfile)

    @field_validator("platforms", mode="after")
    @classmethod
    def _unique_platforms(cls, values: list[str]) -> list[str]:
        return [s for s in GOZCU_SITES if s in values]

    @field_validator("version", mode="after")
    @classmethod
    def _known_version(cls, value: int) -> int:
        if value != PROFILE_VERSION:
            raise ValueError(f"desteklenen profil sürümü {PROFILE_VERSION}")
        return value


# =========================================================================== file I/O


def profile_path(paths: ResolvedPaths) -> Path:
    """``<data_dir>/profile.yaml`` (the data dir follows ``KELEPIR_DATA_DIR``)."""
    return paths.data_dir / PROFILE_FILE


def load_profile(path: Path) -> Profile | None:
    """Read the profile; ``None`` when the file does not exist (= today's behaviour).

    An unreadable or invalid file raises :class:`ConfigError` (Turkish message, no values)."""
    from kelepir.config.loader import load_yaml, validate_model  # loader imports this module

    target = Path(path)
    if not target.exists():
        return None
    return validate_model(Profile, load_yaml(target), source=str(target))


_HEADER = (
    "# Kelepir Radar kullanıcı profili (kurulum sihirbazı / panel Ayarlar yazar).\n"
    "# Elle düzenlenebilir; uygulama başlarken okunur. Bu dosya git'e girmez.\n"
)


def profile_yaml(profile: Profile) -> str:
    """The profile as YAML text (field order of the contract, Turkish characters kept)."""
    data = profile.model_dump(mode="json")
    return _HEADER + yaml.safe_dump(data, allow_unicode=True, sort_keys=False, default_flow_style=False)


def save_profile(path: Path, profile: Profile) -> Path:
    """Write the profile atomically (temp file in the same folder + ``os.replace``)."""
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    text = profile_yaml(Profile.model_validate(profile.model_dump()))
    fd, tmp_name = tempfile.mkstemp(prefix=".profile-", suffix=".tmp", dir=str(target.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as handle:
            handle.write(text)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_name, target)
    except BaseException:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise
    return target


# =========================================================================== settings layer


def profile_overrides(profile: Profile) -> dict[str, Any]:
    """Dotted settings keys of the profile (applied between settings.yaml and the DB overrides).

    ``mode: server`` -> ``ui.host`` 0.0.0.0 + ``ui.allow_remote`` (panel password required).
    Not mapped here (other owners read the profile itself): ``ai.provider`` (B), ``schedule.days``
    (C: ping), ``storage.data_dir`` (D: kelepir-launcher.json / installer)."""
    f = profile.filters
    out: dict[str, Any] = {
        "price.band_min": f.price_min,
        "price.band_max": f.price_max,
        "price.budget_after_negotiation": f.effective_budget,
        "claude.caps.auto_daily_development": profile.ai.daily_limit,
        "claude.caps.auto_daily_production": profile.ai.daily_limit,
        "claude.caps.user_hourly": profile.ai.hourly_user_limit,
        "gozcu.sites": list(profile.platforms),
        "gozcu.active_hours": profile.schedule.active_hours.window,
        "telegram.enabled": profile.notify.telegram,
        "filters.automatic_only": f.automatic_only,
        "filters.year_min": f.year_min,
        "filters.year_max": f.year_max,
    }
    if profile.mode == "server":
        # Server mode (CONTRACT-1.1 section 4/5): the panel listens on every interface and every
        # request needs the panel password (secrets.yaml panel_password / panel.token, >= 16
        # characters); kelepir.ui.app.check_bind_host refuses to start without it.
        out["ui.host"] = "0.0.0.0"
        out["ui.allow_remote"] = True
    if profile.ai.provider == "claude_cli" and profile.ai.model:
        out["claude.model"] = profile.ai.model
    if f.base_city:
        out["distance.base_city"] = f.base_city
        out["app.base_city"] = f.base_city
    else:  # no distance reference: the distance term adds nothing
        out.update({"distance.same_city_pp": 0, "distance.unknown_pp": 0, "distance.beyond_pp": 0,
                    "distance.bands": []})
    return out


def _set_dotted(data: dict[str, Any], key: str, value: Any) -> bool:
    node: Any = data
    parts = key.split(".")
    for part in parts[:-1]:
        if not isinstance(node, dict) or part not in node:
            return False
        node = node[part]
    if not isinstance(node, dict):
        return False
    node[parts[-1]] = copy.deepcopy(value)
    return True


def apply_profile_settings(settings: Settings, profile: Profile) -> tuple[Settings, list[str]]:
    """settings.yaml values + the profile, validated as one block (a price band that moves
    entirely needs all three price keys at once). When the block is invalid, the keys are applied
    one by one like DB overrides (invalid ones skipped and reported)."""
    from kelepir.config.loader import apply_overrides

    overrides = profile_overrides(profile)
    candidate = settings.model_dump(mode="json")
    if all(_set_dotted(candidate, key, value) for key, value in overrides.items()):
        try:
            return Settings.model_validate(candidate), []
        except ValidationError:
            pass
    result, errors = apply_overrides(settings, overrides)
    return result, [f"profil: {e}" for e in errors]


def setting_value(settings: Settings, key: str) -> Any:
    """Current JSON value of a dotted settings key (``None`` when the key does not exist)."""
    node: Any = settings.model_dump(mode="json")
    for part in key.split("."):
        if not isinstance(node, dict) or part not in node:
            return None
        node = node[part]
    return node


# =========================================================================== text helpers

_FOLD_TABLE = str.maketrans({"ı": "i", "ş": "s", "ğ": "g", "ç": "c", "ö": "o", "ü": "u", "â": "a", "î": "i", "û": "u",
                             "ë": "e", "é": "e", "ò": "o"})


def _fold(text: str | None) -> str:
    if not text:
        return ""
    value = text.replace("İ", "i").replace("I", "ı").lower().translate(_FOLD_TABLE)
    return re.sub(r"(?<=\d),(?=\d)", ".", value)


def _has_phrase(text: str, phrase: str) -> bool:
    """Token-boundary phrase match on folded text ('1.0' does not match '11.0' or '1.05')."""
    folded, wanted = _fold(text), _fold(phrase).strip()
    if not wanted:
        return False
    pattern = r"(?<![a-z0-9.])" + re.escape(wanted) + r"(?![a-z0-9])"
    return re.search(pattern, folded) is not None


def _same(a: str | None, b: str | None) -> bool:
    return bool(a) and bool(b) and _fold(a).strip() == _fold(b).strip()


# =========================================================================== catalog helpers


@dataclass(frozen=True)
class FamilyInfo:
    """One models.yaml family for pickers (wizard, Ayarlar)."""

    key: str
    make: str
    model: str
    engine: str
    gearbox: str
    years: str
    tier: str
    generation: str = ""

    @property
    def label(self) -> str:
        gen = f" ({self.generation})" if self.generation else ""
        return f"{self.make} {self.model}{gen} — {self.engine}"


@dataclass(frozen=True)
class RiskyEntry:
    """An X combination the user may still want to see (CONTRACT-1.1 ``risky_entries``)."""

    id: str
    label: str
    reason: str
    kind: str  # 'motor' | 'şanzıman' | 'model'
    families: tuple[str, ...] = ()


def _models_or_load(models: ModelsFile | None, cfg_dir: Path | None) -> ModelsFile:
    if models is not None:
        return models
    from kelepir.config.loader import load_models

    return load_models(cfg_dir=cfg_dir)


def _years_text(lo: int | None, hi: int | None) -> str:
    if lo is None and hi is None:
        return ""
    if lo is not None and hi is not None:
        return str(lo) if lo == hi else f"{lo}–{hi}"
    return f"{lo}+" if lo is not None else f"–{hi}"


def catalog_families(models: ModelsFile | None = None, *, cfg_dir: Path | None = None) -> list[FamilyInfo]:
    """Every family of config/models.yaml: key, make, model, engine, gearbox, years, tier."""
    catalog = _models_or_load(models, cfg_dir)
    out: list[FamilyInfo] = []
    for family in catalog.families:
        engines = list(dict.fromkeys(v.engine for v in family.variants))
        boxes: list[str] = []
        for variant in family.variants:
            for option in variant.gearbox_options:
                if option.gearbox is GearboxClass.MANUAL:
                    continue
                label = option.label or option.gearbox.label_tr
                if label not in boxes:
                    boxes.append(label)
        out.append(FamilyInfo(
            key=family.key, make=family.make, model=family.model, engine=", ".join(engines),
            gearbox=", ".join(boxes), years=_years_text(family.years.min, family.years.max),
            tier=family.tier.value, generation=family.generation_label or family.generation,
        ))
    return out


def catalog_makes(models: ModelsFile | None = None, *, cfg_dir: Path | None = None) -> list[str]:
    """Makes of the catalog's shown families (sorted, Turkish-folded duplicates dropped)."""
    catalog = _models_or_load(models, cfg_dir)
    seen: dict[str, str] = {}
    for family in catalog.families:
        if family.tier is Tier.X:
            continue
        seen.setdefault(_fold(family.make), family.make)
    return sorted(seen.values(), key=_fold)


_PAREN_RE = re.compile(r"\s*\([^()]*\)")


def _clean(text: str) -> str:
    """Reason text without parenthesised notes (sources, decision refs, examples)."""
    previous = None
    while previous != text:
        previous, text = text, _PAREN_RE.sub("", text)
    return re.sub(r"\s+", " ", text).strip()


def _short(text: str, limit: int = 70) -> str:
    text = text.strip()
    for sep in ("; ", ". "):
        if sep in text:
            text = text.split(sep, 1)[0].strip()
    text = text.rstrip(".;, ")
    if len(text) > limit:
        text = text[: limit - 1].rsplit(" ", 1)[0].rstrip(",;") + "…"
    return text


def _makes_text(makes: Sequence[str]) -> str:
    unique: dict[str, str] = {}
    for make in makes:
        key = _fold(make).replace(" ", "")
        if key not in unique and not any(k.startswith(key) or key.startswith(k) for k in unique):
            unique[key] = make
    names = list(unique.values())
    if len(names) > 3:
        return "/".join(names[:3]) + "…"
    return "/".join(names)


def risky_label(entry: XEntry) -> str:
    """Short Turkish label, e.g. 'Peugeot/Citroen/DS… 1.6 THP motor — zincir, yağ tüketimi, …'."""
    reason = _clean(entry.reason)
    if ":" in reason:
        head, tail = (part.strip() for part in reason.split(":", 1))
        name, problem = _short(head, 50), _short(tail)
    else:
        name, problem = "", _short(reason, 80)
    mentioned = f"{name} {problem}"
    parts: list[str] = []
    if entry.makes and not any(_has_phrase(mentioned, m) for m in entry.makes):
        parts.append(_makes_text(entry.makes))
    if not name and entry.models and not any(_has_phrase(mentioned, m) for m in entry.models):
        parts.append(", ".join(entry.models[:3]))
    name = " ".join([*parts, name]).strip()
    if not name:
        return problem
    return f"{name} — {problem}" if problem else name


def _entry_links_family(entry: XEntry, family: Any) -> bool:
    """Whether a tier-X family is the same combination as an X entry (make/model/engine tokens)."""
    if not (entry.makes or entry.models or entry.tokens):
        return False
    if entry.makes and not any(_same(m, family.make) for m in entry.makes):
        return False
    names = [family.model, *family.model_aliases]
    if entry.models and not any(_same(m, n) for m in entry.models for n in names):
        return False
    if entry.tokens:
        texts = [f"{family.model} {v.engine} {' '.join(v.engine_tokens)}" for v in family.variants]
        if not any(_has_phrase(text, token) for text in texts for token in entry.tokens):
            return False
    if not entry.years.is_open:
        lo, hi = family.years.min or 0, family.years.max or 9999
        if (entry.years.max is not None and entry.years.max < lo) or (entry.years.min is not None and entry.years.min > hi):
            return False
    return True


def _x_entries(catalog: ModelsFile, x: XSection | None = None) -> list[tuple[str, XEntry]]:
    x = x or catalog.x
    return [*(("motor", e) for e in x.engines), *(("şanzıman", e) for e in x.gearboxes),
            *(("model", e) for e in x.models)]


def risky_entries(models: ModelsFile | None = None, *, cfg_dir: Path | None = None) -> list[RiskyEntry]:
    """Every X combination of models.yaml (engines, gearboxes, models): id, label, reason.

    On a catalog already adjusted by a profile the original X list is used, so the entries the
    user chose to see are still listed. Excluded brands are not listed (``makes`` handles makes)."""
    catalog = _models_or_load(models, cfg_dir)
    stored = (catalog.extensions or {}).get(CATALOG_EXT_KEY)
    x: XSection | None = None
    x_keys = {f.key for f in catalog.families if f.tier is Tier.X}
    if isinstance(stored, Mapping) and isinstance(stored.get("x_original"), Mapping):
        x = XSection.model_validate(stored["x_original"])
        x_keys = set(stored.get("x_families") or []) | x_keys
    x_families = [f for f in catalog.families if f.key in x_keys]
    out: list[RiskyEntry] = []
    for kind, entry in _x_entries(catalog, x):
        linked = tuple(f.key for f in x_families if _entry_links_family(entry, f))
        out.append(RiskyEntry(id=entry.id, label=risky_label(entry), reason=entry.reason, kind=kind, families=linked))
    return out


# =========================================================================== content layer


@dataclass(frozen=True)
class ProfileCatalogData:
    """What the rules need from the profile (``models.extensions['_profile']``)."""

    makes: tuple[str, ...] = ()
    risky: tuple[XEntry, ...] = ()
    risky_families: Mapping[str, str] = field(default_factory=dict)

    def make_allowed(self, make: str | None) -> bool:
        """Empty allowlist or unknown make = allowed; else the make must be listed."""
        if not self.makes or not make:
            return True
        return any(_same(m, make) for m in self.makes)


def profile_catalog_data(catalog: ModelsFile | None) -> ProfileCatalogData | None:
    """The profile data stored on an adjusted catalog (``None`` = no profile applied)."""
    raw = (catalog.extensions or {}).get(CATALOG_EXT_KEY) if catalog is not None else None
    if not isinstance(raw, Mapping):
        return None
    risky = tuple(XEntry.model_validate(e) for e in raw.get("risky_shown", []) or [])
    families = raw.get("risky_families") or {}
    return ProfileCatalogData(
        makes=tuple(str(m) for m in raw.get("makes", []) or []),
        risky=risky,
        risky_families={str(k): str(v) for k, v in families.items()} if isinstance(families, Mapping) else {},
    )


def _favourite_groups(catalog: ModelsFile) -> list[dict[str, Any]]:
    raw = (catalog.extensions or {}).get("favourites") or []
    return [dict(item) for item in raw if isinstance(item, Mapping)]


def _expand_family_keys(keys: Iterable[str], catalog: ModelsFile) -> list[str]:
    """Family keys; a favourite group key (e.g. ``corolla_18_hybrid``) stands for its families."""
    groups = {str(g.get("key")): list(g.get("families") or []) for g in _favourite_groups(catalog)}
    out: list[str] = []
    for key in keys:
        for fam in groups.get(key, [key]):
            if fam not in out:
                out.append(fam)
    return out


def _family_label(family: Any) -> str:
    engines = ", ".join(dict.fromkeys(v.engine for v in family.variants))
    return f"{family.make} {family.model} {engines}".strip()


def apply_profile_to_models(models: ModelsFile, profile: Profile) -> tuple[ModelsFile, list[str]]:
    """A copy of the catalog adjusted by the profile; returns ``(models, warnings)``.

    - ``favourites``: those families become P1 (an X family stays X) and the favourite groups
      (U19 badge, budget ceiling, km tolerance) keep only the chosen families; a chosen family
      outside the groups gets its own group with the profile budget as ceiling.
    - ``show_risky``: those X entries leave the X list (the rules warn and treat the car as P3);
      a tier-X family that is the same combination becomes P3.
    - ``makes``: stored as the allowlist the rules check (empty = every make)."""
    catalog = models.model_copy(deep=True)
    warnings: list[str] = []
    f = profile.filters
    by_key = {fam.key: fam for fam in catalog.families}
    x_original = catalog.x.model_dump(mode="json")
    x_family_keys = [fam.key for fam in catalog.families if fam.tier is Tier.X]

    # ---- show_risky
    wanted = set(f.show_risky)
    shown: list[XEntry] = []
    risky_families: dict[str, str] = {}
    x_families = [fam for fam in catalog.families if fam.tier is Tier.X]
    if wanted:
        known = {e.id for _k, e in _x_entries(catalog)}
        for unknown in sorted(wanted - known):
            warnings.append(f"profil: bilinmeyen riskli kombinasyon '{unknown}' yok sayıldı")
        x = catalog.x
        for attr in ("engines", "gearboxes", "models"):
            kept: list[XEntry] = []
            for entry in getattr(x, attr):
                if entry.id in wanted:
                    shown.append(entry)
                    for fam in x_families:
                        if _entry_links_family(entry, fam):
                            risky_families.setdefault(fam.key, entry.reason)
                else:
                    kept.append(entry)
            setattr(x, attr, kept)
        for key in risky_families:
            by_key[key].tier = Tier.P3

    # ---- favourites
    chosen = [k for k in _expand_family_keys(f.favourites, catalog)]
    for unknown in [k for k in chosen if k not in by_key]:
        warnings.append(f"profil: bilinmeyen favori model '{unknown}' yok sayıldı")
    chosen = [k for k in chosen if k in by_key]
    groups: list[dict[str, Any]] = []
    covered: set[str] = set()
    for group in _favourite_groups(catalog):
        fams = [k for k in group.get("families") or [] if k in chosen]
        if fams:
            groups.append({**group, "families": fams})
            covered.update(fams)
    for key in chosen:
        family = by_key[key]
        if family.tier is not Tier.X and key not in risky_families:
            family.tier = Tier.P1
        if key not in covered:
            groups.append({"key": key, "label": _family_label(family), "families": [key],
                           "budget_ceiling": f.effective_budget, "km_no_penalty_max": 0})
            covered.add(key)
    extensions = dict(catalog.extensions or {})
    extensions["favourites"] = groups
    extensions[CATALOG_EXT_KEY] = {
        "makes": list(f.makes),
        "risky_shown": [e.model_dump(mode="json") for e in shown],
        "risky_families": risky_families,
        "x_original": x_original,  # the full X list (Ayarlar still lists the shown entries)
        "x_families": x_family_keys,
    }
    catalog.extensions = extensions
    return catalog, warnings


def _soften(statuses: dict[PartStatus, Severity], soft: frozenset[PartStatus]) -> dict[PartStatus, Severity]:
    return {s: (Severity.F2 if s in soft and sev is Severity.R else sev) for s, sev in statuses.items()}


def apply_profile_to_rules(
    rules: RulesFile, profile: Profile, *, models: ModelsFile | None = None
) -> tuple[RulesFile, list[str]]:
    """A copy of the rules adjusted by the profile; returns ``(rules, warnings)``.

    - km (U26): ``extensions.calibration.km_hide_above`` = ``km_max`` (null = no limit) and
      ``km_hide_exempt_families`` = ``km_max_exempt`` (favourite group keys expand to families).
    - ``paint.hide_hood_roof: false``: hood paint/putty/straightening/replacement and roof
      paint/putty become F2 (shown with the question, never ✅: the gate still wants an original
      hood and roof); hood welding and roof replacement/welding/straightening stay R.
    - ``paint.hide_heavy_paint: false``: the U15 'body largely painted/replaced' hide and the full
      repaint become warnings (F2).
    - Pillars, podye, chassis, floor, roof rails, welding: never changed."""
    out = rules.model_copy(deep=True)
    f = profile.filters
    ext = copy.deepcopy(dict(out.extensions or {}))
    calibration = dict(ext.get("calibration") or {})
    calibration["km_hide_above"] = f.km_max
    calibration["km_hide_exempt_families"] = (
        _expand_family_keys(f.km_max_exempt, models) if models is not None else list(f.km_max_exempt)
    )
    ext["calibration"] = calibration
    paint = f.paint
    if not paint.hide_hood_roof:
        if Part.HOOD in out.parts:
            out.parts[Part.HOOD].statuses = _soften(out.parts[Part.HOOD].statuses, HOOD_SOFT_STATUSES)
        if Part.ROOF in out.parts:
            out.parts[Part.ROOF].statuses = _soften(out.parts[Part.ROOF].statuses, ROOF_SOFT_STATUSES)
    if not paint.hide_heavy_paint:
        damage = dict(ext.get("damage") or {})
        damage["hide_worked_min"] = HIDE_COUNT_OFF
        damage["hide_replaced_min"] = HIDE_COUNT_OFF
        ext["damage"] = damage
        patterns = out.patterns
        if patterns.full_repaint_hood_original is Severity.R:
            patterns.full_repaint_hood_original = Severity.F2
        if patterns.full_repaint_otherwise is Severity.R:
            patterns.full_repaint_otherwise = Severity.F2
    out.extensions = ext
    return out, []


def apply_profile_to_keywords(keywords: KeywordsFile, profile: Profile) -> KeywordsFile:
    """A copy of the keywords with the paint switches applied (R phrases -> F2 + question)."""
    paint = profile.filters.paint
    soft: dict[str, str] = {}
    if not paint.hide_hood_roof:
        soft.update(HOOD_ROOF_KEYWORDS)
    if not paint.hide_heavy_paint:
        soft.update(HEAVY_PAINT_KEYWORDS)
    if not soft:
        return keywords
    out = keywords.model_copy(deep=True)
    for rules in out.groups.values():
        for rule in rules:
            if rule.id in soft and rule.severity is Severity.R:
                rule.severity = Severity.F2
                rule.question = rule.question or soft[rule.id]
    return out


def apply_profile_to_cities(cities: CitiesFile, profile: Profile) -> tuple[CitiesFile, list[str]]:
    """The distance reference: ``base_city`` becomes ``cities.base`` (an unknown city is ignored)."""
    base = profile.filters.base_city
    if not base:
        return cities, []
    found = cities.find(base)
    if found is None:
        if cities.cities:
            return cities, [f"profil: '{base}' il listesinde yok; uzaklık referansı değişmedi"]
        return cities, []
    if found.name == cities.base:
        return cities, []
    return cities.model_copy(update={"base": found.name}), []


@dataclass(frozen=True)
class ProfiledContent:
    models: ModelsFile
    rules: RulesFile
    keywords: KeywordsFile
    cities: CitiesFile
    warnings: tuple[str, ...] = ()


def apply_profile_content(
    profile: Profile, *, models: ModelsFile, rules: RulesFile, keywords: KeywordsFile, cities: CitiesFile
) -> ProfiledContent:
    """All content-file adjustments of a profile at once (the original objects are untouched)."""
    new_models, w1 = apply_profile_to_models(models, profile)
    new_rules, w2 = apply_profile_to_rules(rules, profile, models=models)
    new_cities, w3 = apply_profile_to_cities(cities, profile)
    return ProfiledContent(models=new_models, rules=new_rules, keywords=apply_profile_to_keywords(keywords, profile),
                           cities=new_cities, warnings=tuple([*w1, *w2, *w3]))


def rebuild_bundle(
    bundle: ConfigBundle, profile: Profile | None, overrides: Mapping[str, Any] | None = None
) -> ConfigBundle:
    """The bundle re-loaded from the config files with ``profile`` (None = no profile) and the DB
    ``overrides`` (panel 'Ayarlar' save; the secrets and paths stay)."""
    from kelepir.config.loader import load_all

    env = dict(os.environ)
    fresh = load_all(bundle.paths.config_dir, overrides=overrides, env=env, root=bundle.paths.repo_root,
                     profile=profile)
    return dataclasses.replace(fresh, paths=bundle.paths, secrets=bundle.secrets)


# =========================================================================== derive


def _get_ext(rules: RulesFile, section: str) -> Mapping[str, Any]:
    raw = (rules.extensions or {}).get(section)
    return raw if isinstance(raw, Mapping) else {}


def profile_from_config(bundle: ConfigBundle, *, base: Profile | None = None) -> Profile:
    """A profile that reproduces the running configuration (wizard and Ayarlar defaults).

    Fields the configuration does not hold (mode, AI provider and model, days, storage) come from
    ``base`` (the stored profile), else today's values (``claude_cli``)."""
    settings, models, rules = bundle.settings, bundle.models, bundle.rules
    start = base or bundle.profile or Profile(ai=AiProfile(provider="claude_cli"))
    data = start.model_dump(mode="json")
    price = settings.price
    caps = settings.claude.caps
    data["ai"].update(daily_limit=int(caps.auto_daily_cap), hourly_user_limit=int(caps.user_hourly))
    data["platforms"] = list(settings.gozcu.sites)
    start_t, end_t = parse_hours(settings.gozcu.active_hours)
    end_text = "24:00" if end_t == time(0, 0) and start_t != time(0, 0) else end_t.strftime("%H:%M")
    data["schedule"]["active_hours"] = {"start": start_t.strftime("%H:%M"), "end": end_text}
    data["notify"]["telegram"] = bool(settings.telegram.enabled)
    calibration = _get_ext(rules, "calibration")
    damage = _get_ext(rules, "damage")
    pdata = profile_catalog_data(models)
    hood = rules.parts.get(Part.HOOD)
    hood_hidden = hood is None or hood.statuses.get(PartStatus.PAINTED, Severity.R) is Severity.R
    favourites: list[str] = []
    for group in _favourite_groups(models):
        favourites.extend(k for k in group.get("families") or [] if k not in favourites)
    filters = settings.filters
    distance_off = not settings.distance.bands and settings.distance.unknown_pp == 0 \
        and settings.distance.beyond_pp == 0 and settings.distance.same_city_pp == 0
    data["filters"].update(
        price_min=price.band_min, price_max=price.band_max, budget=price.budget_after_negotiation,
        year_min=filters.year_min, year_max=filters.year_max,
        km_max=calibration.get("km_hide_above", 200_000),
        km_max_exempt=list(calibration.get("km_hide_exempt_families",
                                           ["corolla_e210_sedan_hybrid", "corolla_e210_hb_ts_hybrid"])),
        automatic_only=filters.automatic_only,
        makes=list(pdata.makes) if pdata is not None else [],
        favourites=favourites,
        show_risky=[e.id for e in pdata.risky] if pdata is not None else [],
        base_city=None if distance_off else bundle.cities.base or settings.distance.base_city,
        paint={"hide_hood_roof": hood_hidden,
               "hide_heavy_paint": int(damage.get("hide_worked_min", 5)) < HIDE_COUNT_OFF,
               "hide_structural": True},
    )
    return Profile.model_validate(data)


def profile_error_text(exc: ValidationError) -> str:
    """Turkish one-line summary of a profile validation error (no input values)."""
    parts = []
    for err in exc.errors():
        msg = str(err.get("msg", "geçersiz")).removeprefix("Value error, ")
        parts.append(msg)
    return "; ".join(dict.fromkeys(parts)) or "geçersiz değer"


__all__ = [
    "AI_PROVIDERS",
    "CATALOG_EXT_KEY",
    "PROFILE_FILE",
    "FamilyInfo",
    "Profile",
    "ProfileCatalogData",
    "ProfiledContent",
    "RiskyEntry",
    "apply_profile_content",
    "apply_profile_settings",
    "apply_profile_to_cities",
    "apply_profile_to_keywords",
    "apply_profile_to_models",
    "apply_profile_to_rules",
    "catalog_families",
    "catalog_makes",
    "load_profile",
    "profile_catalog_data",
    "profile_from_config",
    "profile_overrides",
    "profile_path",
    "rebuild_bundle",
    "risky_entries",
    "risky_label",
    "save_profile",
]
