"""JSON schema and prompt resources for claude structured output. Owner: E (ai).

- ``load_schema(name)``: ``ai/schema/<name>.json`` (extract, analyze, research), cached, copied.
- ``prompt_file(name)``: ``ai/prompts/<name>.md`` (uzman, extract, test).
- ``schema_argument(schema)``: the compact single-argv form passed to ``--json-schema`` (no
  ``$schema``/``$id``/``title`` at the top level, ASCII-only so no code page can mangle it).
- ``validate(instance, schema)``: a small validator for the JSON-schema subset used here
  (type incl. type arrays, enum, properties, required, additionalProperties false, items). The
  CLI already validates structured output; this is defence in depth and test support.
- ``unsupported_keywords(schema)``: keywords structured output does not support (oneOf, minLength,
  ...) plus objects that are not strict (additionalProperties must be false, every property
  required; optional values are expressed as nullable types).
"""

from __future__ import annotations

import copy
import json
from collections.abc import Iterator, Mapping
from functools import cache
from pathlib import Path
from typing import Any

SCHEMA_DIR = Path(__file__).resolve().parent / "schema"
PROMPT_DIR = Path(__file__).resolve().parent / "prompts"

SCHEMA_EXTRACT = "extract"
SCHEMA_ANALYZE = "analyze"
SCHEMA_RESEARCH = "research"

PROMPT_UZMAN = "uzman"
PROMPT_EXTRACT = "extract"
PROMPT_TEST = "test"

# Keywords the structured-output path does not support (docs/research/claude_headless.json:
# "no oneOf, not, numeric or string-length constraints, or recursive schemas").
UNSUPPORTED_KEYWORDS = frozenset(
    {
        "oneOf",
        "anyOf",
        "allOf",
        "not",
        "if",
        "then",
        "else",
        "minLength",
        "maxLength",
        "minimum",
        "maximum",
        "exclusiveMinimum",
        "exclusiveMaximum",
        "multipleOf",
        "pattern",
        "patternProperties",
        "format",
        "minItems",
        "maxItems",
        "uniqueItems",
        "$ref",
        "$defs",
        "definitions",
        "const",
    }
)

_TOP_LEVEL_STRIP = ("$schema", "$id", "title")


@cache
def _schema_text(name: str) -> str:
    return (SCHEMA_DIR / f"{name}.json").read_text(encoding="utf-8")


def load_schema(name: str) -> dict[str, Any]:
    """A fresh copy of ``ai/schema/<name>.json`` (the file is read once per process)."""
    data = json.loads(_schema_text(name))
    if not isinstance(data, dict):
        raise ValueError(f"schema {name} is not a JSON object")
    return data


def prompt_file(name: str) -> Path:
    """Absolute path of ``ai/prompts/<name>.md`` (passed to --append-system-prompt-file)."""
    return PROMPT_DIR / f"{name}.md"


def strip_descriptions(schema: Any) -> Any:
    """Copy of ``schema`` without ``description`` annotations (to shorten the argv if needed)."""
    if isinstance(schema, Mapping):
        out: dict[str, Any] = {}
        for key, value in schema.items():
            if key == "description":
                continue
            if key == "properties" and isinstance(value, Mapping):
                out[key] = {prop: strip_descriptions(sub) for prop, sub in value.items()}
            else:
                out[key] = strip_descriptions(value)
        return out
    if isinstance(schema, list):
        return [strip_descriptions(v) for v in schema]
    return schema


def schema_argument(schema: Mapping[str, Any], *, descriptions: bool = True) -> str:
    """Compact JSON text for ``--json-schema`` (one argv element, never passed via a shell)."""
    data = {k: copy.deepcopy(v) for k, v in schema.items() if k not in _TOP_LEVEL_STRIP}
    if not descriptions:
        data = strip_descriptions(data)
    return json.dumps(data, ensure_ascii=True, separators=(",", ":"))


# --------------------------------------------------------------------------- validation

_JSON_TYPES: dict[str, tuple[type, ...]] = {
    "object": (dict,),
    "array": (list,),
    "string": (str,),
    "boolean": (bool,),
    "null": (type(None),),
}


def _type_ok(value: Any, type_name: str) -> bool:
    if type_name == "integer":
        return isinstance(value, int) and not isinstance(value, bool)
    if type_name == "number":
        return isinstance(value, (int, float)) and not isinstance(value, bool)
    return isinstance(value, _JSON_TYPES.get(type_name, ()))


def _iter_errors(instance: Any, schema: Mapping[str, Any], path: str) -> Iterator[str]:
    declared = schema.get("type")
    if declared is not None:
        types = declared if isinstance(declared, list) else [declared]
        if not any(_type_ok(instance, t) for t in types):
            yield f"{path or '$'}: type {type(instance).__name__} is not {declared}"
            return
    if "enum" in schema and instance not in schema["enum"]:
        yield f"{path or '$'}: {instance!r} is not one of the allowed values"
        return
    if isinstance(instance, dict):
        props = schema.get("properties") or {}
        for key in schema.get("required") or []:
            if key not in instance:
                yield f"{path or '$'}: missing required property {key!r}"
        if schema.get("additionalProperties") is False:
            for key in instance:
                if key not in props:
                    yield f"{path or '$'}: unexpected property {key!r}"
        for key, sub in props.items():
            if key in instance and isinstance(sub, Mapping):
                yield from _iter_errors(instance[key], sub, f"{path}.{key}" if path else key)
    elif isinstance(instance, list):
        items = schema.get("items")
        if isinstance(items, Mapping):
            for idx, item in enumerate(instance):
                yield from _iter_errors(item, items, f"{path}[{idx}]")


def validate(instance: Any, schema: Mapping[str, Any], *, limit: int = 20) -> list[str]:
    """Validation errors of ``instance`` against the supported subset (empty list = valid)."""
    errors: list[str] = []
    for err in _iter_errors(instance, schema, ""):
        errors.append(err)
        if len(errors) >= limit:
            break
    return errors


def unsupported_keywords(schema: Any, path: str = "$") -> list[str]:
    """Problems that would make a schema unsuitable for strict structured output."""
    problems: list[str] = []
    if isinstance(schema, Mapping):
        for key in schema:
            if key in UNSUPPORTED_KEYWORDS:
                problems.append(f"{path}: unsupported keyword {key}")
        types = schema.get("type")
        type_list = types if isinstance(types, list) else [types]
        if "object" in type_list:
            props = schema.get("properties")
            if not isinstance(props, Mapping):
                problems.append(f"{path}: object without properties")
            else:
                if schema.get("additionalProperties") is not False:
                    problems.append(f"{path}: additionalProperties must be false")
                missing = [k for k in props if k not in (schema.get("required") or [])]
                if missing:
                    problems.append(f"{path}: properties not required: {missing}")
                for key, sub in props.items():
                    problems.extend(unsupported_keywords(sub, f"{path}.{key}"))
        if "array" in type_list:
            items = schema.get("items")
            if not isinstance(items, Mapping):
                problems.append(f"{path}: array without items schema")
            else:
                problems.extend(unsupported_keywords(items, f"{path}[]"))
        if "enum" in schema:
            allowed = schema["enum"]
            if None in allowed and "null" not in type_list:
                problems.append(f"{path}: enum allows null but type does not")
            if "null" in type_list and None not in allowed:
                problems.append(f"{path}: nullable enum must list null")
    return problems
