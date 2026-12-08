"""Focus families (decisions.md U34, 2026-12-08). Owner: C (rules).

The owner: "Sistem yapay zekâ olmadan çalışsın. İlanlarda yalnız Corolla Hybrid ara ve HER Corolla
Hybrid'i Telegram'a gönder." ``settings.focus`` names the focus families (models.yaml family keys or
glob patterns such as ``corolla*hybrid*``):

- :func:`focus_member`: whether a listing belongs to the focus. A listing matched to a focus family
  is in it; so is a listing of the same make and model as a focus family whose own data says hybrid
  (fuel field, a fuel fact, the engine/title words) but that the catalog could not place in that
  family - e.g. a MY2023+ facelift Corolla Hybrid outside the family's years (``match.candidates``)
  or one guessed into the petrol family. Pure; no profile, no I/O.
- :func:`focus_reject`: the F1 reason of a listing outside the focus when ``focus.only`` is set
  ("yalnız Corolla Hybrid aranıyor"); :func:`kelepir.rules.filters.run_filters` checks it first and a
  source's ``show_all`` never turns it into a note.
"""

from __future__ import annotations

from collections.abc import Iterable

from kelepir.config.schemas import ModelsFile
from kelepir.config.settings import Settings
from kelepir.core.enums import FilterStep, Severity
from kelepir.core.models import FactSheet, Listing, ModelMatch, Reason
from kelepir.rules._text import contains_phrase, same_name

FOCUS_REASON_CODE = "f1_odak"
_HYBRID_WORDS = ("hibrit", "hybrid")


def _hybrid_text(values: Iterable[str | None]) -> bool:
    return any(contains_phrase(value, word) for value in values if value for word in _HYBRID_WORDS)


def stated_hybrid(listing: Listing, facts: FactSheet | None = None) -> bool:
    """The listing's own data says hybrid: the fuel field, else a fuel fact, else the engine / package /
    model / title words (never the free description). An explicit non-hybrid fuel wins over words."""
    if listing.fuel and listing.fuel.strip():
        return _hybrid_text([listing.fuel])
    stated = facts.values.get("fuel") if facts is not None else None
    if isinstance(stated, str) and stated.strip():
        return _hybrid_text([stated])
    return _hybrid_text([listing.engine_text, listing.package_text, listing.model, listing.title])


def _same_model_as_focus(keys: Iterable[str], settings: Settings, catalog: ModelsFile) -> bool:
    """Whether one of the catalog families ``keys`` has the make and model of a focus family."""
    focus_families = [f for f in catalog.families if settings.focus.matches(f.key)]
    if not focus_families:
        return False
    for key in keys:
        family = catalog.family(key)
        if family is None:
            continue
        if any(same_name(family.make, f.make) and same_name(family.model, f.model) for f in focus_families):
            return True
    return False


def focus_member(
    listing: Listing,
    match: ModelMatch | None,
    settings: Settings,
    catalog: ModelsFile | None = None,
    facts: FactSheet | None = None,
) -> bool:
    """Whether the listing belongs to the focus families (False when no focus is set)."""
    focus = settings.focus
    if not focus.active:
        return False
    family_key = match.family_key if match is not None else None
    if focus.matches(family_key):
        return True
    if catalog is None:
        return False
    keys = [k for k in (family_key, *(match.candidates if match is not None else ()), listing.family_key) if k]
    if not keys or not _same_model_as_focus(dict.fromkeys(keys), settings, catalog):
        return False
    return stated_hybrid(listing, facts)


def focus_reject(settings: Settings) -> Reason:
    """F1 reason of a listing outside the focus (``focus.only``)."""
    return Reason(code=FOCUS_REASON_CODE, message=f"yalnız {settings.focus.label} aranıyor",
                  severity=Severity.R, step=FilterStep.F1)


__all__ = ["FOCUS_REASON_CODE", "focus_member", "focus_reject", "stated_hybrid"]
