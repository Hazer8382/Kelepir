"""Shared helpers for the normalize tests (owner A): real keyword engine, test catalog, listings."""

from __future__ import annotations

from functools import cache
from pathlib import Path
from typing import Any

import yaml

from kelepir.config.loader import load_keywords
from kelepir.config.schemas import KeywordsFile, ModelsFile
from kelepir.core.enums import ListingSource, Visibility
from kelepir.core.models import KeywordHit, Listing
from kelepir.normalize.keywords import KeywordEngine, compile_keywords

FIXTURES = Path(__file__).resolve().parent / "fixtures"
TEST_CATALOG = FIXTURES / "normalize" / "models_test.yaml"


@cache
def real_keywords() -> KeywordsFile:
    """config/keywords.yaml as shipped."""
    return load_keywords()


@cache
def real_engine() -> KeywordEngine:
    return compile_keywords(real_keywords())


@cache
def sample_catalog() -> ModelsFile:
    """tests/fixtures/normalize/models_test.yaml (independent of D's config/models.yaml)."""
    return ModelsFile.model_validate(yaml.safe_load(TEST_CATALOG.read_text(encoding="utf-8")))


def make_listing(**fields: Any) -> Listing:
    base: dict[str, Any] = {
        "source": ListingSource.USER,
        "source_listing_id": "test",
        "visibility": Visibility.USER_SUBMITTED,
    }
    base.update(fields)
    return Listing(**base)


def active(hits: list[KeywordHit]) -> list[KeywordHit]:
    return [h for h in hits if h.active]


def active_ids(hits: list[KeywordHit]) -> set[str]:
    return {h.keyword_id for h in hits if h.active}
