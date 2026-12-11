"""Deterministic checks for code in an answer."""

from __future__ import annotations

import pytest

from app.code_check import check_answer

pytestmark = pytest.mark.unit


def test_a_python_syntax_error_is_reported():
    issues = check_answer("```python\nprint('ok'\n```")

    assert issues and "Python syntax error" in issues[0]


def test_valid_python_is_clean():
    assert check_answer("```python\ndef add(a, b):\n    return a + b\n```") == []


def test_an_indented_fragment_is_not_a_module():
    """A snippet copied out of a function starts indented; it is not a syntax error."""
    assert check_answer("```python\n    return value + 1\n```") == []


def test_an_unclosed_html_tag_is_reported():
    issues = check_answer("```html\n<html><body><div>hi</body></html>\n```")

    assert any("<div> is not closed" in issue for issue in issues)


def test_balanced_html_is_clean():
    page = """```html
<!DOCTYPE html>
<html><head><meta charset="utf-8"></head>
<body><div><script type="module">const x = 1;</script></div></body></html>
```"""

    assert check_answer(page) == []


def test_a_case_sensitive_three_addon_path_is_reported():
    issues = check_answer(
        "```html\n<script type=\"module\">\n"
        "import { OrbitControls } from 'three/addons/controls/ORBIT_CONTROLS.JS';\n"
        "</script>\n```"
    )

    assert any("controls/OrbitControls.js" in issue for issue in issues)


def test_the_canonical_three_addon_path_is_clean():
    issues = check_answer(
        "```html\n<script type=\"module\">\n"
        "import { OrbitControls } from 'three/addons/controls/OrbitControls.js';\n"
        "</script>\n```"
    )

    assert issues == []


def test_an_invented_three_patch_version_is_reported():
    issues = check_answer("```html\n<script src=\"https://cdn.jsdelivr.net/npm/three@0.163.2/build/three.min.js\"></script>\n```")

    assert any("not a published release" in issue for issue in issues)


def test_a_newer_published_three_release_is_clean():
    """The prompt pins 0.164.0; a real newer release must not trigger a repair."""
    assert check_answer("```html\n<script src=\"https://cdn.jsdelivr.net/npm/three@0.165.0/build/three.module.js\"></script>\n```") == []


def test_a_version_outside_the_range_is_reported():
    issues = check_answer("```html\n<script src=\"https://cdn.jsdelivr.net/npm/three@0.159.0/build/three.module.js\"></script>\n```")

    assert any("not a published release" in issue for issue in issues)


def test_prose_without_a_fence_is_ignored():
    assert check_answer("Use three@0.163.0 and ORBIT_CONTROLS.JS if you like.") == []


def test_a_bash_syntax_error_is_reported():
    issues = check_answer("```bash\nif true; then\n  echo hi\n```")

    assert issues and "Bash syntax error" in issues[0]


def test_valid_bash_is_clean():
    assert check_answer("```bash\nif true; then\n  echo hi\nfi\n```") == []


def test_a_javascript_syntax_error_is_reported():
    pytest.importorskip("tree_sitter")
    issues = check_answer("```js\nfunction f() {\n  return 1;\n```")

    assert issues and "JavaScript syntax error" in issues[0]


def test_modern_javascript_is_clean():
    pytest.importorskip("tree_sitter")
    code = """```js
import { OrbitControls } from 'three/addons/controls/OrbitControls.js';
const value = window?.foo?.bar ?? 0n;
class Cube { #x = 1; get x() { return this.#x; } }
```"""

    assert check_answer(code) == []
