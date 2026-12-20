"""The shipped monitoring pack matches the metrics the app actually serves."""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
DASHBOARD = ROOT / "monitoring" / "grafana" / "flai-dashboard.json"
ALERTS = ROOT / "monitoring" / "prometheus" / "flai-alerts.yml"


@pytest.mark.unit
def test_dashboard_and_rules_are_present_and_dashboard_is_valid_json():
    dashboard = json.loads(DASHBOARD.read_text(encoding="utf-8"))
    assert dashboard["title"] == "FLAI — local AI service"
    assert dashboard["__inputs"][0]["name"] == "DS_PROMETHEUS"
    assert len(dashboard["panels"]) >= 7
    assert ALERTS.read_text(encoding="utf-8").count("alert:") >= 4


@pytest.mark.unit
def test_every_expression_uses_a_metric_exposed_by_metrics_endpoint(client):
    body = client.get("/metrics").get_data(as_text=True)
    exposed = set(re.findall(r"^([a-z_][a-z0-9_]*)\{?", body, re.MULTILINE))
    for family in re.findall(r"^# TYPE ([a-z0-9_]+) histogram$", body, re.MULTILINE):
        exposed.update({family, f"{family}_bucket", f"{family}_sum", f"{family}_count"})
    texts = [DASHBOARD.read_text(encoding="utf-8"), ALERTS.read_text(encoding="utf-8")]
    referenced = set()
    for text in texts:
        referenced.update(re.findall(r"\bflai_[a-z0-9_]+", text))
        referenced.update(re.findall(r"\bup\b", text))
    assert referenced
    assert referenced <= exposed | {"up"}, referenced - exposed


@pytest.mark.unit
def test_grafana_is_not_bundled_as_a_dependency_or_container():
    for path in ("docker-compose.gpu.base.yml", "docker-compose.cpu.yml", "requirements.txt", "pyproject.toml"):
        assert "grafana" not in (ROOT / path).read_text(encoding="utf-8").lower(), path
