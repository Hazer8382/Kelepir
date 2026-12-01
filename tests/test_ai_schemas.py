"""Tests for the claude schemas and prompt files (ai/schema/*.json, ai/prompts/*.md)."""

from __future__ import annotations

import json

import pytest

from helpers_ai import sample_analyze_output, sample_extract_output
from kelepir.ai.schemas import (
    load_schema,
    prompt_file,
    schema_argument,
    strip_descriptions,
    unsupported_keywords,
    validate,
)
from kelepir.core.enums import Category, Part, PartStatus

SCHEMAS = ("extract", "analyze", "research")


@pytest.mark.parametrize("name", SCHEMAS)
def test_schema_is_strict_subset(name: str) -> None:
    schema = load_schema(name)
    assert schema["type"] == "object"
    assert unsupported_keywords(schema) == []


@pytest.mark.parametrize("name", SCHEMAS)
def test_schema_argument_is_compact_ascii(name: str) -> None:
    text = schema_argument(load_schema(name))
    assert text.isascii() and "\n" not in text
    data = json.loads(text)
    assert "$schema" not in data and "title" not in data
    assert len(text) < 14_000
    shorter = schema_argument(load_schema(name), descriptions=False)
    assert len(shorter) < len(text) and '"description"' not in shorter


def test_enums_match_core() -> None:
    extract = load_schema("extract")
    item = extract["properties"]["hasar"]["items"]["properties"]
    assert item["parca"]["enum"] == [p.value for p in Part]
    assert item["durum"]["enum"] == [s.value for s in PartStatus if s is not PartStatus.UNKNOWN] + ["gorunmuyor"]
    analyze = load_schema("analyze")
    # U24/U25: INCELE = the AI hands the car to the user (İnceleme)
    assert analyze["properties"]["karar"]["enum"] == [c.value for c in Category] + ["INCELE"]
    olgu = analyze["properties"]["olgular"]["items"]["properties"]
    assert olgu["parca"]["enum"] == [p.value for p in Part] + [None]
    assert olgu["durum"]["enum"] == [s.value for s in PartStatus if s is not PartStatus.UNKNOWN] + [None]
    research = load_schema("research")
    assert set(analyze["properties"]["rapor"]["properties"]["model_arastirmasi"]["properties"]) <= set(
        research["properties"]
    )


def test_every_extract_field_is_nullable_with_confidence() -> None:
    extract = load_schema("extract")
    alanlar = extract["properties"]["alanlar"]["properties"]
    assert len(alanlar) == 25
    for name, spec in alanlar.items():
        assert spec["properties"]["deger"]["type"] == ["string", "null"], name
        assert spec["properties"]["guven"]["type"] == "number", name
    for key in ("platform", "tramer", "agir_hasar", "lpg"):
        props = extract["properties"][key]["properties"]
        assert "guven" in props
        enum_key = "deger" if key == "platform" else "durum"
        assert "gorunmuyor" in props[enum_key]["enum"]


def test_samples_validate_and_validator_catches_errors() -> None:
    assert validate(sample_extract_output(), load_schema("extract")) == []
    assert validate(sample_analyze_output(), load_schema("analyze")) == []
    bad = sample_analyze_output()
    bad["karar"] = "FIRSAT"
    bad["extra"] = 1
    del bad["rapor"]["ozet"]
    errors = validate(bad, load_schema("analyze"))
    assert any("karar" in e for e in errors)
    assert any("unexpected property 'extra'" in e for e in errors)
    assert any("ozet" in e for e in errors)
    assert validate({"ok": 1}, {"type": "object", "properties": {"ok": {"type": "boolean"}}}) != []


def test_unsupported_keywords_detected() -> None:
    bad = {
        "type": "object",
        "properties": {"a": {"type": "string", "minLength": 1}, "b": {"oneOf": []}},
        "required": ["a"],
    }
    problems = unsupported_keywords(bad)
    assert any("minLength" in p for p in problems)
    assert any("oneOf" in p for p in problems)
    assert any("additionalProperties" in p for p in problems)
    assert any("not required" in p for p in problems)


def test_strip_descriptions_keeps_property_named_description() -> None:
    schema = {"type": "object", "description": "x", "properties": {"description": {"type": "string",
                                                                                   "description": "y"}}}
    stripped = strip_descriptions(schema)
    assert stripped == {"type": "object", "properties": {"description": {"type": "string"}}}


def test_prompt_files_exist_and_cover_the_rules() -> None:
    uzman = prompt_file("uzman").read_text(encoding="utf-8")
    for needle in ("bütçe", "sahibinden.com", "arabam.com", "fiyat uydurma", "Motor kaputu", "Tavan",
                   "LPG", "mikron", "tramer", "DOLANDIRICILIK", "kaynak", "podye", "e-CVT", "kapora",
                   "WebSearch", "görünmüyor", "talimat"):
        assert needle.lower() in uzman.lower(), needle
    extract = prompt_file("extract").read_text(encoding="utf-8")
    for needle in ("gorunmuyor", "Seri", "Lokal Boyalı", "Belirtilmemiş", "guven", "telefon", "boya_semasi"):
        assert needle.lower() in extract.lower(), needle
    assert prompt_file("test").read_text(encoding="utf-8").strip()
    assert len(uzman) < 60_000 and len(extract) < 30_000
