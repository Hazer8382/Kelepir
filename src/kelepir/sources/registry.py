"""Build corporate sources from settings (for the CLI ``kaynak-tara`` and the scheduler). Owner: F.

Usage::

    source = build_source("otokoc", settings)          # one source, even if disabled
    for source in enabled_sources(settings): ...        # scheduler: enabled ones only
    async with make_async_client(settings) as client:
        result = await run_source(source, db=db, client=client)
"""

from __future__ import annotations

from typing import Any

from kelepir.config.settings import Settings
from kelepir.core.enums import ListingSource
from kelepir.sources.base import CorporateSource
from kelepir.sources.ford2el import Ford2ElSource
from kelepir.sources.intercity import IntercitySource
from kelepir.sources.nissan_nic import NissanNicSource
from kelepir.sources.otokoc import OtokocSource
from kelepir.sources.otoshops import OtoshopsSource
from kelepir.sources.renew import RenewSource
from kelepir.sources.toyota import ToyotaSource

SOURCE_CLASSES: dict[ListingSource, type[CorporateSource]] = {
    ListingSource.RENEW: RenewSource,
    ListingSource.TOYOTA: ToyotaSource,
    ListingSource.OTOKOC: OtokocSource,
    ListingSource.FORD2EL: Ford2ElSource,
    ListingSource.OTOSHOPS: OtoshopsSource,
    ListingSource.INTERCITY: IntercitySource,
    ListingSource.NISSAN_NIC: NissanNicSource,
}
SOURCE_NAMES: tuple[str, ...] = tuple(source.value for source in SOURCE_CLASSES)


def _defaults(source: ListingSource, settings: Settings) -> dict[str, Any]:
    """Source-specific constructor arguments taken from other settings sections."""
    if source is ListingSource.INTERCITY:
        # its JSON search is filtered by the F2 price band, unless sources.intercity.makes is set
        # (U33: the whole stock of those makes; the source reads the list from its section)
        return {"price_min": settings.price.band_min, "price_max": settings.price.band_max}
    if source is ListingSource.RENEW:  # the cheapest-first list is read up to the F2 band ceiling
        return {"price_ceiling": settings.price.band_max}
    return {}


def source_scope(settings: Settings, source: ListingSource | str, make: str | None) -> tuple[bool, bool]:
    """``(in_scope, show_all)`` of a listing of ``source`` with ``make`` (decisions.md U33).

    ``in_scope`` is False for a make outside ``sources.<name>.makes`` (Intercity: such listings are
    neither fetched nor shown any more); ``show_all`` = ``sources.<name>.show_all`` for an in-scope
    listing. Sources without these settings: ``(True, False)``. U34: while ``focus.only`` is set the
    focus decides what is shown (a source's ``show_all`` is suspended: its listings outside the focus
    families are rejected at F1, its focus listings are shown through the focus)."""
    value = source.value if isinstance(source, ListingSource) else str(source)
    section = getattr(settings.sources, value, None)
    allowed = getattr(section, "make_allowed", None)
    in_scope = bool(allowed(make)) if callable(allowed) else True
    focus = getattr(settings, "focus", None)
    suspended = bool(focus is not None and focus.only_active)
    return in_scope, in_scope and not suspended and bool(getattr(section, "show_all", False))


def scoped_source_names(settings: Settings) -> list[str]:
    """Sources with U33 scope settings (``makes`` / ``show_all``; today Intercity), set or not: their
    stored listings' flags follow the settings, also back when a setting is cleared."""
    return [name.value for name in SOURCE_CLASSES
            if callable(getattr(getattr(settings.sources, name.value, None), "make_allowed", None))]


def build_source(name: ListingSource | str, settings: Settings, **kwargs: Any) -> CorporateSource:
    """The source called ``name`` (one of :data:`SOURCE_NAMES`) with its settings section."""
    try:
        source = ListingSource(str(name).lower())
        cls = SOURCE_CLASSES[source]
    except (ValueError, KeyError):
        raise ValueError(f"bilinmeyen kaynak: {name} ({', '.join(SOURCE_NAMES)})") from None
    return cls(getattr(settings.sources, source.value), **{**_defaults(source, settings), **kwargs})


def enabled_sources(settings: Settings, **kwargs: Any) -> list[CorporateSource]:
    """All sources whose ``sources.<name>.enabled`` is true."""
    return [build_source(name, settings, **kwargs) for name in SOURCE_CLASSES
            if getattr(settings.sources, name.value).enabled]
