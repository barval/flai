"""A tool call whose arguments arrived as Hermes XML instead of JSON.

Measured 2026-11-27: `write_document` was called with one key, its value holding
"</name><parameter=format>svg</format><parameter=content><svg …", so the tool
refused, the model retried twice, and the loop appended the whole drawing to the
prompt three times (65 049 tokens in a 24 576 window).
"""

import pytest

from app.tools import _arguments_from_parameter_markup, parse_tool_arguments

pytestmark = pytest.mark.unit

SVG = '<svg xmlns="http://www.w3.org/2000/svg"><circle r="4"/></svg>'
SCHEMA = {
    "type": "object",
    "properties": {
        "name": {"type": "string"},
        "format": {"type": "string"},
        "content": {"type": "string"},
    },
    "required": ["name", "format", "content"],
}


def _markup_arguments(closed: bool = True) -> dict:
    tail = "</parameter>" if closed else ""
    return {
        "name": (
            "Пингвин на лыжах.svg</name>\n<parameter=format>\nsvg</format>\n"
            f"<parameter=content>\n{SVG}{tail}"
        )
    }


def test_hermes_markup_becomes_a_real_argument_dict():
    arguments, usable = parse_tool_arguments(_markup_arguments(), SCHEMA)

    assert usable is True
    assert arguments["name"] == "Пингвин на лыжах.svg"
    assert arguments["format"] == "svg"
    assert arguments["content"].startswith("<svg")
    assert arguments["content"].endswith("</svg>")


def test_an_unclosed_last_parameter_keeps_everything_after_it():
    arguments, usable = parse_tool_arguments(_markup_arguments(closed=False), SCHEMA)

    assert usable is True
    assert arguments["format"] == "svg"
    assert SVG in arguments["content"]


def test_the_same_markup_inside_a_json_string_is_repaired_too():
    import json

    arguments, usable = parse_tool_arguments(json.dumps(_markup_arguments()), SCHEMA)

    assert usable is True
    assert arguments["content"].startswith("<svg")


def test_parameters_that_were_never_closed_are_split_on_each_opening_tag():
    # Measured 2026-12-09: no closing tag survived, and a leaked second call
    # arrived beside the first as its own key, so every parameter after `name`
    # was buried inside that value.
    arguments = {
        "name": (
            "index.html<parameter=format>txt<parameter=content>"
            "<!DOCTYPE html><html><body>cube</body></html>"
        ),
        "tool_call": "<function=list_documents>\n<parameter=limit>\n1<parameter=rows>[]",
    }

    repaired = _arguments_from_parameter_markup(arguments)

    assert repaired is not None
    assert repaired["name"] == "index.html"
    assert repaired["format"] == "txt"
    assert repaired["content"] == "<!DOCTYPE html><html><body>cube</body></html>"
    assert "tool_call" not in repaired


def test_the_repaired_html_page_is_refused_as_a_document():
    from app import documents_write

    arguments, usable = parse_tool_arguments(
        {
            "name": "index.html<parameter=format>txt<parameter=content>"
            "<!DOCTYPE html><html><body>cube</body></html>"
        },
        SCHEMA,
    )

    assert usable is True
    with pytest.raises(documents_write.DocumentWriteError) as excinfo:
        documents_write.write_document_file(
            "unit-user", arguments["name"], content=arguments["content"], fmt=arguments["format"]
        )
    assert excinfo.value.code == "html_page"


def test_ordinary_arguments_are_left_alone():
    plain = {"name": "a.md", "format": "md", "content": "# Title"}

    assert _arguments_from_parameter_markup(plain) is None
    assert parse_tool_arguments(plain, SCHEMA)[0] == plain
