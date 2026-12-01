"""Favourite models and their near-term maintenance reserve (user decision U19). Owner: C (rules).

The user (2026-11-30): "Clio, Megane ve ÖZELLİKLE HYBRID 1.8 COROLLA için ekstra hassas ve alma
yanlısı ol". config/models.yaml ``extensions.favourites`` lists the favourite groups:

- ``budget_ceiling``: the after-negotiation budget for P(final <= budget) instead of
  ``price.budget_after_negotiation`` (Corolla 1.8 Hybrid 1,200,000; Clio 5 / Megane 4 1,170,000);
- ``km_no_penalty_max``: no km penalty in the verdict or the 'olur' score up to this km;
- ``max_painted_bolt_on``: up to this many painted bolt-on panels are normal (no '3-4 boyalı
  parça' F1 note);
- ``tramer_ok_ratio``: a documented bolt-on-only tramer up to this share of K is fine (no F1);
- ``roof_hail_pdr_ok``: paintless roof hail repair is fine (a note; U15 makes it a note for every
  car anyway).

``extensions.knowledge.<family>.maintenance_reserve`` (models.yaml) holds km bands of the
near-term maintenance a buyer should keep money for (docs/knowledge/toyota-hibrit.md "Bakım ve
büyük masraflar", renault.md); :func:`maintenance_reserve` picks the band for a listing's km and
adds the age note (e.g. the Toyota hybrid battery cover until the car is 10 years old).

Pure: reads only the loaded catalog (no I/O). Invalid entries raise :class:`ConfigError` so a YAML
typo surfaces in the models tests instead of silently dropping a favourite.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any, Self

from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator

from kelepir.config.schemas import ModelsFile
from kelepir.core.errors import ConfigError
from kelepir.core.models import KModel
from kelepir.rules.labels import tl_text


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class FavouriteSpec(_Strict):
    """One favourite group of models.yaml ``extensions.favourites``."""

    key: str
    label: str
    families: list[str] = Field(min_length=1)
    budget_ceiling: int = Field(gt=0)
    km_no_penalty_max: int = Field(default=0, ge=0)
    max_painted_bolt_on: int = Field(default=3, ge=0, le=13)
    tramer_ok_ratio: float = Field(default=0.10, ge=0.0, le=0.25)
    roof_hail_pdr_ok: bool = True
    note: str | None = None


class AgeNote(_Strict):
    """A note that depends on the car's age (years since the model year)."""

    max_age: int = Field(ge=0)
    within: str  # age < max_age
    after: str  # age >= max_age


class MaintenanceBand(_Strict):
    """Near-term maintenance for a km range ``[km_min, km_max)``."""

    km_min: int = Field(default=0, ge=0)
    km_max: int | None = Field(default=None, gt=0)
    items: list[str] = Field(min_length=1)
    cost_tl: tuple[int, int]
    note: str | None = None

    @model_validator(mode="after")
    def _check(self) -> Self:
        low, high = self.cost_tl
        if low < 0 or high < low:
            raise ValueError("cost_tl: [alt, üst] ve alt <= üst olmalı")
        if self.km_max is not None and self.km_max <= self.km_min:
            raise ValueError("km_max, km_min'den büyük olmalı")
        return self

    def contains(self, km: int) -> bool:
        return km >= self.km_min and (self.km_max is None or km < self.km_max)


class MaintenanceSpec(_Strict):
    """``maintenance_reserve`` of a family (a list of bands, or bands + an age note)."""

    bands: list[MaintenanceBand] = Field(min_length=1)
    age_note: AgeNote | None = None


class MaintenanceReserve(KModel):
    """The reserve shown in Detay for a listing (U19)."""

    family_key: str
    km: int | None = None
    items: list[str] = Field(default_factory=list)
    cost_low: int = 0
    cost_high: int = 0
    note: str | None = None
    line: str = ""

    def to_extra(self) -> dict[str, Any]:
        return {
            "family": self.family_key,
            "km": self.km,
            "items": list(self.items),
            "cost_tl": [self.cost_low, self.cost_high],
            "note": self.note,
            "line": self.line,
        }


def _errors(exc: ValidationError) -> str:
    return "; ".join(".".join(str(p) for p in err["loc"]) + ": " + err["msg"] for err in exc.errors())


def favourites(catalog: ModelsFile | None) -> list[FavouriteSpec]:
    """The favourite groups of the catalog (empty when none are configured)."""
    raw = catalog.extensions.get("favourites") if catalog is not None else None
    if not raw:
        return []
    if not isinstance(raw, Sequence) or isinstance(raw, (str, bytes)):
        raise ConfigError("config/models.yaml extensions.favourites bir liste olmalı")
    specs: list[FavouriteSpec] = []
    for index, item in enumerate(raw):
        try:
            specs.append(FavouriteSpec.model_validate(item))
        except ValidationError as exc:
            raise ConfigError(f"config/models.yaml extensions.favourites[{index}] geçersiz: {_errors(exc)}") from None
    keys = [s.key for s in specs]
    if len(set(keys)) != len(keys):
        raise ConfigError("config/models.yaml extensions.favourites: anahtarlar tekrar ediyor")
    return specs


def favourite_for(catalog: ModelsFile | None, family_key: str | None) -> FavouriteSpec | None:
    """The favourite group of a models.yaml family (``None`` = not a favourite)."""
    if not family_key:
        return None
    for spec in favourites(catalog):
        if family_key in spec.families:
            return spec
    return None


def maintenance_spec(catalog: ModelsFile | None, family_key: str | None) -> MaintenanceSpec | None:
    """The ``maintenance_reserve`` data of a family (``None`` when the family has none)."""
    if catalog is None or not family_key:
        return None
    knowledge = catalog.extensions.get("knowledge")
    entry = knowledge.get(family_key) if isinstance(knowledge, Mapping) else None
    raw = entry.get("maintenance_reserve") if isinstance(entry, Mapping) else None
    if raw is None:
        return None
    data = {"bands": raw} if isinstance(raw, Sequence) and not isinstance(raw, (str, bytes)) else raw
    try:
        return MaintenanceSpec.model_validate(data)
    except ValidationError as exc:
        raise ConfigError(
            f"config/models.yaml knowledge.{family_key}.maintenance_reserve geçersiz: {_errors(exc)}"
        ) from None


def _km_text(km: int) -> str:
    return f"{round(km / 1000):d} bin km"


def maintenance_reserve(
    catalog: ModelsFile | None,
    family_key: str | None,
    *,
    km: int | None,
    model_year: int | None,
    current_year: int,
) -> MaintenanceReserve | None:
    """Near-term maintenance reserve for the listing's km (U19 'bakım rezervi')."""
    spec = maintenance_spec(catalog, family_key)
    if spec is None or family_key is None:
        return None
    band = next((b for b in spec.bands if km is not None and b.contains(km)), None)
    if band is None:
        band = spec.bands[0] if km is None else None
    if band is None:
        return None
    notes: list[str] = [band.note] if band.note else []
    if spec.age_note is not None and model_year is not None:
        age = current_year - model_year
        notes.append(spec.age_note.within if age < spec.age_note.max_age else spec.age_note.after)
    low, high = band.cost_tl
    where = f" (~{_km_text(km)})" if km is not None else ""
    amount = tl_text(low).removesuffix(" TL") + "–" + tl_text(high)
    line = f"Yakın bakım rezervi{where}: {', '.join(band.items)} ≈ {amount}"
    return MaintenanceReserve(
        family_key=family_key,
        km=km,
        items=list(band.items),
        cost_low=low,
        cost_high=high,
        note=" ".join(notes) or None,
        line=line,
    )


APPEAL_MIN, APPEAL_MAX = 0.5, 1.5


def appeal_factor(catalog: ModelsFile | None, family_key: str | None) -> float:
    """The user's per-family appeal (docs/kullanici-kalibrasyon.md principle 2): his value of the car
    as a share of the market ask (Egea 1.6 MJ DCT ~0.91, C-HR Hybrid ~0.97; 1.0 = market).
    models.yaml ``extensions.appeal.<family_key>`` (a number or ``{factor: ...}``); anything
    unusable counts as 1.0."""
    raw = catalog.extensions.get("appeal") if catalog is not None else None
    if not family_key or not isinstance(raw, Mapping):
        return 1.0
    value = raw.get(family_key)
    if isinstance(value, Mapping):
        value = value.get("factor")
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return 1.0
    return float(value) if APPEAL_MIN <= float(value) <= APPEAL_MAX else 1.0


def favourite_extra(spec: FavouriteSpec) -> dict[str, Any]:
    """The ``scores.extra['favourite']`` value (panel/Telegram: '⭐ Favori')."""
    return {
        "key": spec.key,
        "label": spec.label,
        "budget_ceiling": spec.budget_ceiling,
        "km_no_penalty_max": spec.km_no_penalty_max,
    }


__all__ = [
    "APPEAL_MAX",
    "APPEAL_MIN",
    "AgeNote",
    "FavouriteSpec",
    "MaintenanceBand",
    "MaintenanceReserve",
    "MaintenanceSpec",
    "appeal_factor",
    "favourite_extra",
    "favourite_for",
    "favourites",
    "maintenance_reserve",
    "maintenance_spec",
]
