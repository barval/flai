# tests/test_dark_theme.py
"""Dark-theme guarantees for native form controls.

The browser paints native widgets (autofill, checkboxes, range sliders) with
its own palette unless the page declares a colour scheme; those controls looked
light on the dark UI until the rules below were added.
"""

from pathlib import Path

import pytest

pytestmark = pytest.mark.unit


def _dark_css() -> str:
    return Path("app/static/css/dark-theme.css").read_text(encoding="utf-8")


def test_root_declares_the_dark_colour_scheme():
    css = _dark_css()
    block = css.split(".dark-theme {", 1)[1].split("}", 1)[0]
    assert "color-scheme: dark" in block


def test_autofilled_fields_keep_the_themed_background():
    css = _dark_css()
    assert ".dark-theme input:-webkit-autofill" in css
    block = css.split(".dark-theme input:-webkit-autofill,", 1)[1].split("}", 1)[0]
    assert "-webkit-text-fill-color" in block
    assert "transition: background-color 9999s" in block


def test_login_fields_have_a_dark_background():
    css = _dark_css()
    block = css.split(".dark-theme .form-group input {", 1)[1].split("}", 1)[0]
    assert "background-color: var(--flai-surface_alt)" in block


def test_search_scope_folder_names_follow_the_theme_tokens():
    """The folder names use the shared text token, so the dark palette keeps them readable."""
    base = Path("app/static/css/chat.css").read_text(encoding="utf-8")
    base_block = base.split(".scope-folder-option {", 1)[1].split("}", 1)[0]
    assert "color: var(--flai-text)" in base_block

    css = _dark_css()
    dark_block = css.split(".dark-theme .scope-folder-option {", 1)[1].split("}", 1)[0]
    assert "color: var(--flai-text)" in dark_block
