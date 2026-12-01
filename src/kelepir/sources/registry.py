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
    if source is ListingSource.INTERCITY:  # its JSON search is filtered by the F2 price band
        return {"price_min": settings.price.band_min, "price_max": settings.price.band_max}
    if source is ListingSource.RENEW:  # the cheapest-first list is read up to the F2 band ceiling
        return {"price_ceiling": settings.price.band_max}
    return {}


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
