"""Guard the semantic theme token layer used by the light and dark palettes."""

from __future__ import annotations

import re
from pathlib import Path

import pytest

pytestmark = pytest.mark.unit

CSS_DIR = Path("app/static/css")


def _theme_css() -> str:
    return (CSS_DIR / "theme.css").read_text(encoding="utf-8")


def _tokens(block: str) -> dict[str, str]:
    return dict(re.findall(r"(--flai-[a-z0-9_-]+)\s*:\s*([^;]+);", block))


def _palette_blocks() -> tuple[dict[str, str], dict[str, str]]:
    css = _theme_css()
    light = _tokens(css.split(":root {", 1)[1].split("}", 1)[0])
    dark = _tokens(css.split(".dark-theme {", 1)[1].split("}", 1)[0])
    return light, dark


def test_both_palettes_define_the_same_tokens():
    light, dark = _palette_blocks()
    assert light and dark
    assert set(light) == set(dark)
    assert any(name.endswith("-rgb") for name in light)


def test_every_component_token_resolves_in_both_palettes():
    light, dark = _palette_blocks()
    defined = set(light) | set(dark)
    used: set[str] = set()
    for path in CSS_DIR.glob("*.css"):
        if path.name == "theme.css":
            continue
        used |= set(re.findall(r"var\((--flai-[a-z0-9_-]+)", path.read_text(encoding="utf-8")))
    assert used, "component stylesheets must use the token layer"
    assert used <= defined, f"undefined theme tokens: {sorted(used - defined)}"


def test_selected_palettes_are_installed():
    light, dark = _palette_blocks()
    assert light["--flai-page_bg"] == "#f3f5f8"
    assert light["--flai-header_bg"] == "#223142"
    assert light["--flai-logout_bg"] == "#e74c3c"
    assert dark["--flai-page_bg"] == "#16181d"
    assert dark["--flai-header_bg"] == "#1a2330"
    assert dark["--flai-logout_bg"] == "#c0392b"


def test_templates_and_export_load_theme_css():
    base = Path("app/templates/base.html").read_text(encoding="utf-8")
    assert "css/theme.css" in base
    export = Path("app/static/js/chat-export.js").read_text(encoding="utf-8")
    assert "/static/css/theme.css" in export
