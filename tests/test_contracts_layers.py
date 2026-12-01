"""Layering rule (docs/contracts.md section 2): a package may import only lower layers.

core < config < db, net < normalize < valuation < rules < ai, ingest, sources, inbox
< notify, ops < ui < app < cli < __main__. Imports inside ``if TYPE_CHECKING:`` are ignored.
"""

from __future__ import annotations

import ast
from pathlib import Path

import pytest

SRC_PKG = Path(__file__).resolve().parents[1] / "src" / "kelepir"

LAYERS: dict[str, int] = {
    "core": 0,
    "config": 1,
    "db": 2,
    "net": 2,
    "normalize": 3,
    "valuation": 4,
    "rules": 5,
    "ai": 6,
    "ingest": 6,
    "sources": 6,
    "inbox": 6,
    "notify": 7,
    "ops": 7,
    "ui": 8,
    "app": 9,
    "cli": 10,
    "__main__": 11,
    "__init__": 0,
}


def _package_of(path: Path) -> str:
    rel = path.relative_to(SRC_PKG)
    return rel.parts[0].removesuffix(".py") if len(rel.parts) > 1 or rel.suffix == ".py" else rel.parts[0]


def _is_type_checking_block(node: ast.AST) -> bool:
    if not isinstance(node, ast.If):
        return False
    test = node.test
    return (isinstance(test, ast.Name) and test.id == "TYPE_CHECKING") or (
        isinstance(test, ast.Attribute) and test.attr == "TYPE_CHECKING"
    )


def _runtime_imports(tree: ast.AST) -> list[str]:
    found: list[str] = []

    def visit(node: ast.AST) -> None:
        for child in ast.iter_child_nodes(node):
            if _is_type_checking_block(child):
                for orelse in child.orelse:  # type: ignore[attr-defined]
                    visit(orelse)
                continue
            if isinstance(child, ast.Import):
                found.extend(alias.name for alias in child.names)
            elif isinstance(child, ast.ImportFrom) and child.module and child.level == 0:
                found.append(child.module)
            visit(child)

    visit(tree)
    return [name for name in found if name == "kelepir" or name.startswith("kelepir.")]


def _python_files() -> list[Path]:
    return sorted(SRC_PKG.rglob("*.py"))


@pytest.mark.parametrize("path", _python_files(), ids=lambda p: str(p.relative_to(SRC_PKG)))
def test_imports_respect_layers(path: Path) -> None:
    package = _package_of(path)
    assert package in LAYERS, f"unknown package {package}: add it to LAYERS and docs/contracts.md"
    own_rank = LAYERS[package]
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    violations = []
    for module in _runtime_imports(tree):
        parts = module.split(".")
        if len(parts) < 2:
            continue
        target = parts[1]
        if target == package:
            continue
        if LAYERS.get(target, 99) >= own_rank:
            violations.append(module)
    assert not violations, f"{path.name} ({package}) imports higher/equal layers: {violations}"
