"""The module map and the builder must name the same keys.

``FlaiApp.modules`` is a TypedDict, while ``create_app`` builds a plain dict
incrementally under ``if`` blocks. The cast between them is only honest while
both sides list the same keys, so this test reads the builder's source instead
of trusting a comment.
"""

from __future__ import annotations

import ast
from pathlib import Path

from app.app_types import ModuleMap

BUILDER = Path(__file__).resolve().parent.parent / "app" / "__init__.py"


def _written_keys() -> set[str]:
    """Every string key assigned into the local ``modules`` dict."""
    tree = ast.parse(BUILDER.read_text(encoding="utf-8"))
    keys: set[str] = set()
    for node in ast.walk(tree):
        if not isinstance(node, ast.Assign):
            continue
        for target in node.targets:
            if (
                isinstance(target, ast.Subscript)
                and isinstance(target.value, ast.Name)
                and target.value.id == "modules"
                and isinstance(target.slice, ast.Constant)
                and isinstance(target.slice.value, str)
            ):
                keys.add(target.slice.value)
    return keys


def test_the_builder_writes_only_declared_keys():
    declared = set(ModuleMap.__annotations__)
    assert _written_keys() - declared == set()


def test_every_declared_key_is_written_by_the_builder():
    declared = set(ModuleMap.__annotations__)
    assert declared - _written_keys() == set()
