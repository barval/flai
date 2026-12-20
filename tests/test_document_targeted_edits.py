"""Targeted edits inside a document: locator rules and format boundaries."""

from __future__ import annotations

from pathlib import Path

import pytest

from app import documents_write
from app.documents_write import DocumentWriteError, apply_targeted_edits

ROOT = Path(__file__).resolve().parents[1]
TOOLS = ROOT / "app" / "tools.py"


@pytest.mark.unit
def test_replace_edits_one_exact_snippet_and_keeps_the_rest():
    content = "Title\n\nFirst line.\n\nKeep me.\n"
    new_content, rows, sheets, labels = apply_targeted_edits(
        "md",
        content,
        None,
        None,
        [{"kind": "replace", "find": "First line.", "replace": "Edited line."}],
    )
    assert new_content == "Title\n\nEdited line.\n\nKeep me.\n"
    assert rows is None and sheets is None
    assert labels and "replace" in labels[0]


@pytest.mark.unit
def test_replace_refuses_missing_and_ambiguous_matches():
    with pytest.raises(DocumentWriteError) as missing:
        apply_targeted_edits("txt", "hello", None, None, [{"kind": "replace", "find": "bye", "replace": "x"}])
    assert missing.value.code == "edit_no_match"
    with pytest.raises(DocumentWriteError) as twice:
        apply_targeted_edits("txt", "a a", None, None, [{"kind": "replace", "find": "a", "replace": "b"}])
    assert twice.value.code == "edit_ambiguous"


@pytest.mark.unit
def test_heading_edit_replaces_the_section_until_the_next_same_level_heading():
    content = "# Report\n\nIntro\n\n## Results\nold text\n\n### Detail\nold detail\n\n## Next\nkeep\n"
    new_content, _, _, labels = apply_targeted_edits(
        "md",
        content,
        None,
        None,
        [{"kind": "heading", "heading": "Results", "content": "new results"}],
    )
    assert "new results" in new_content
    assert "old text" not in new_content
    assert "old detail" not in new_content
    assert "## Next\nkeep" in new_content
    assert labels == ['heading "Results"']


@pytest.mark.unit
def test_heading_edit_requires_a_markdown_document_and_one_section():
    with pytest.raises(DocumentWriteError) as wrong_format:
        apply_targeted_edits("txt", "# H\nx", None, None, [{"kind": "heading", "heading": "H", "content": "y"}])
    assert wrong_format.value.code == "edit_kind"
    with pytest.raises(DocumentWriteError) as missing:
        apply_targeted_edits("md", "# H\nx", None, None, [{"kind": "heading", "heading": "Absent", "content": "y"}])
    assert missing.value.code == "edit_no_heading"
    with pytest.raises(DocumentWriteError) as twice:
        content = "# A\nx\n# A\ny"
        apply_targeted_edits("md", content, None, None, [{"kind": "heading", "heading": "A", "content": "z"}])
    assert twice.value.code == "edit_ambiguous"


@pytest.mark.unit
def test_csv_row_and_cell_edits_update_only_the_targets():
    rows = [["Name", "City"], ["Ann", "Rome"], ["Bob", "Paris"]]
    content, new_rows, sheets, labels = apply_targeted_edits(
        "csv",
        "",
        rows,
        None,
        [
            {"kind": "cell", "cell": "B2", "value": "Milan"},
            {"kind": "row", "row": 3, "values": ["Robert", "Lyon"]},
        ],
    )
    assert content == ""
    assert new_rows == [["Name", "City"], ["Ann", "Milan"], ["Robert", "Lyon"]]
    assert sheets is None
    assert labels == ["cell B2", "row 3"]


@pytest.mark.unit
def test_xlsx_edits_can_target_a_named_sheet():
    sheets = [
        {"name": "Summary", "rows": [["Total", "0"]]},
        {"name": "Lines", "rows": [["Item", "Qty"], ["A", "1"], ["B", "2"]]},
    ]
    _, new_rows, new_sheets, labels = apply_targeted_edits(
        "xlsx",
        "",
        None,
        sheets,
        [
            {"kind": "cell", "sheet": "Summary", "cell": "B1", "value": "3"},
            {"kind": "row", "sheet": "Lines", "row": 2, "values": ["A", "5"]},
        ],
    )
    assert new_rows is None
    assert new_sheets[0]["rows"] == [["Total", "3"]]
    assert new_sheets[1]["rows"][1] == ["A", "5"]
    assert labels == ['sheet "Summary", cell B1', 'sheet "Lines", row 2']


@pytest.mark.unit
def test_table_edit_errors_are_specific():
    rows = [["A", "B"]]
    with pytest.raises(DocumentWriteError) as missing_sheet:
        apply_targeted_edits("xlsx", "", None, [{"name": "One", "rows": rows}], [
            {"kind": "cell", "sheet": "Nope", "cell": "A1", "value": "x"}
        ])
    assert missing_sheet.value.code == "edit_no_sheet"
    with pytest.raises(DocumentWriteError) as row_range:
        apply_targeted_edits("csv", "", rows, None, [{"kind": "row", "row": 9, "values": ["x"]}])
    assert row_range.value.code == "edit_row_range"
    with pytest.raises(DocumentWriteError) as wrong_kind:
        apply_targeted_edits("md", "text", None, None, [{"kind": "row", "row": 1, "values": ["x"]}])
    assert wrong_kind.value.code == "edit_kind"
    with pytest.raises(DocumentWriteError) as bad_cell:
        apply_targeted_edits("csv", "", rows, None, [{"kind": "cell", "cell": "2B", "value": "x"}])
    assert bad_cell.value.code == "edit_bad"


@pytest.mark.unit
def test_tool_schema_exposes_targeted_edits_and_new_error_codes():
    source = TOOLS.read_text(encoding="utf-8")
    assert '"edits": {' in source
    assert "apply_document_edits" in source
    for code in ("edit_no_match", "edit_ambiguous", "edit_no_heading", "edit_no_sheet", "edit_row_range"):
        assert f'"{code}":' in source


@pytest.mark.unit
def test_targeted_edit_note_is_built_from_locators():
    assert hasattr(documents_write, "apply_document_edits")
    source = (ROOT / "app" / "documents_write.py").read_text(encoding="utf-8")
    assert 'note = "edited: " + "; ".join(descriptors)' in source
