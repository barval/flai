"""The Prometheus endpoint exposes the worker's open descriptor count."""

import re

import pytest


@pytest.mark.unit
def test_metrics_report_open_file_descriptors(client):
    body = client.get("/metrics").get_data(as_text=True)

    assert "# HELP flai_open_fds" in body
    assert "# TYPE flai_open_fds gauge" in body
    match = re.search(r"^flai_open_fds (-?\d+)$", body, re.MULTILINE)
    assert match is not None
    assert int(match.group(1)) > 0
