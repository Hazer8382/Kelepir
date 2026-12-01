"""Labelled listing texts (tests/fixtures/texts_labelled.yaml) against config/keywords.yaml.

Phase 1b Definition of Done (spec 11): ZERO false R on the text set. Also checks R recall and
each item's expected maximum level / active groups so regressions in either direction surface.
"""

from __future__ import annotations

from collections import Counter
from functools import cache
from pathlib import Path
from typing import Any

import pytest
import yaml

from kelepir.config.loader import load_keywords
from kelepir.core.enums import Severity
from kelepir.core.models import KeywordHit
from kelepir.normalize.keywords import KeywordEngine, compile_keywords

FIXTURE = Path(__file__).resolve().parent / "fixtures" / "texts_labelled.yaml"
LEVELS = {"R", "X", "F2", "F1", "info", "none"}  # X: U15 C/D local paint


@cache
def _items() -> list[dict[str, Any]]:
    return yaml.safe_load(FIXTURE.read_text(encoding="utf-8"))


@cache
def _engine() -> KeywordEngine:
    return compile_keywords(load_keywords())


def _scan(item: dict[str, Any]) -> list[KeywordHit]:
    if item.get("field", "description") == "title":
        return _engine().scan(item["text"], None)
    return _engine().scan(None, item["text"])


def _level(hits: list[KeywordHit]) -> str:
    active = [h for h in hits if h.active]
    if not active:
        return "none"
    ranked = [h.severity for h in active if h.severity is not None and h.severity is not Severity.A]
    if not ranked:
        return "info"
    return max(ranked, key=lambda s: s.rank).value


def _explain(hits: list[KeywordHit]) -> str:
    return "; ".join(
        f"{h.keyword_id}/{h.group} {h.severity} {'NEG' if h.negated else 'ACT'} '{h.matched_text}'" for h in hits
    )


def test_fixture_shape() -> None:
    items = _items()
    assert len(items) >= 200
    ids = [item["id"] for item in items]
    assert len(ids) == len(set(ids)), "duplicate ids"
    for item in items:
        assert item["expect"] in LEVELS, item["id"]
        assert item.get("field", "description") in {"title", "description"}, item["id"]
        assert item["text"].strip(), item["id"]
    tags = Counter(tag for item in items for tag in item.get("tags", []))
    # The set must cover the traps named in spec 1.4 / review finding 1.
    for needed in ("negation", "boilerplate", "selcuklu", "direksiyon", "ekspertiz", "sasi_no", "lpg", "trade_in"):
        assert tags[needed] > 0, needed


def test_zero_false_r() -> None:
    false_r = []
    for item in _items():
        if item["expect"] == "R":
            continue
        hits = _scan(item)
        if any(h.active and h.severity is Severity.R for h in hits):
            false_r.append(f"{item['id']}: {item['text']!r} -> {_explain(hits)}")
    assert not false_r, "false R:\n" + "\n".join(false_r)


def test_r_recall() -> None:
    missed = []
    for item in _items():
        if item["expect"] != "R":
            continue
        hits = _scan(item)
        if not any(h.active and h.severity is Severity.R for h in hits):
            missed.append(f"{item['id']}: {item['text']!r} -> {_explain(hits)}")
    assert not missed, "missed R:\n" + "\n".join(missed)


@pytest.mark.parametrize("item", _items(), ids=lambda item: item["id"])
def test_item_expectation(item: dict[str, Any]) -> None:
    hits = _scan(item)
    active_groups = {h.group for h in hits if h.active}
    assert _level(hits) == item["expect"], _explain(hits)
    missing = set(item.get("groups", [])) - active_groups
    assert not missing, f"missing groups {missing}: {_explain(hits)}"
    unexpected = set(item.get("absent", [])) & active_groups
    assert not unexpected, f"unexpected groups {unexpected}: {_explain(hits)}"
