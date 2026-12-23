"""Code interpreter sidecar, client, tool and PNG document output."""

from __future__ import annotations

import base64
import importlib.util
from pathlib import Path
from types import SimpleNamespace

import pytest

from app import code_interpreter, documents_write, tools


@pytest.mark.unit
def test_interpreter_is_disabled_without_flag_or_url(monkeypatch):
    monkeypatch.setattr(code_interpreter, "_setting", lambda key, default: default)
    assert code_interpreter.enabled() is False


@pytest.mark.unit
def test_client_run_sends_code_files_and_timeout(monkeypatch):
    monkeypatch.setattr(
        code_interpreter,
        "_setting",
        lambda key, default: {
            "CODE_INTERPRETER_ENABLED": True,
            "CODE_INTERPRETER_URL": "http://flai-code-interpreter:8031",
            "CODE_INTERPRETER_API_TOKEN": "tok",
            "CODE_INTERPRETER_TIMEOUT_S": 30,
        }.get(key, default),
    )
    seen = {}

    def fake_post(url, json=None, headers=None, timeout=None):
        seen.update({"url": url, "json": json, "headers": headers, "timeout": timeout})
        return SimpleNamespace(status_code=200, json=lambda: {"ok": True, "exit_code": 0, "stdout": "4\n", "files": []})

    monkeypatch.setattr(code_interpreter.requests, "post", fake_post)
    answer = code_interpreter.run("print(2+2)", files=[{"name": "a.csv", "content_b64": "YSxi"}])
    assert answer["stdout"] == "4\n"
    assert seen["url"] == "http://flai-code-interpreter:8031/run"
    assert seen["headers"] == {"Authorization": "Bearer tok"}
    assert seen["json"]["timeout_s"] == 30
    assert seen["timeout"] == 45


@pytest.mark.unit
def test_client_errors_become_code_interpreter_error(monkeypatch):
    monkeypatch.setattr(
        code_interpreter,
        "_setting",
        lambda key, default: {
            "CODE_INTERPRETER_ENABLED": True,
            "CODE_INTERPRETER_URL": "http://flai-code-interpreter:8031",
        }.get(key, default),
    )

    def broken(*args, **kwargs):
        raise code_interpreter.requests.ConnectionError("down")

    monkeypatch.setattr(code_interpreter.requests, "post", broken)
    with pytest.raises(code_interpreter.CodeInterpreterError):
        code_interpreter.run("print(1)")


@pytest.mark.unit
def test_quota_and_audit_use_redis():
    class FakeRedis:
        def __init__(self):
            self.store = {}
            self.lists = {}

        def get(self, key):
            return self.store.get(key)

        def incr(self, key):
            self.store[key] = int(self.store.get(key) or 0) + 1
            return self.store[key]

        def expire(self, key, ttl):
            return True

        def lpush(self, key, value):
            self.lists.setdefault(key, []).append(value)
            return 1

        def ltrim(self, key, start, end):
            return True

        def lrange(self, key, start, end):
            return list(self.lists.get(key, []))

    fake = FakeRedis()
    app = SimpleNamespace(config={"CODE_INTERPRETER_DAILY_RUNS": 2}, request_queue=SimpleNamespace(redis=fake))
    assert code_interpreter.quota_allowed(app, "alice")[0] is True
    code_interpreter.charge_run(app, "alice")
    code_interpreter.charge_run(app, "alice")
    assert code_interpreter.quota_allowed(app, "alice")[0] is False
    code_interpreter.record_call(app, "alice", 0, 1.25, 2)
    calls = code_interpreter.recent_calls(5, app=app)
    assert calls and calls[0]["login"] == "alice" and calls[0]["files_written"] == 2


@pytest.mark.unit
def test_png_document_is_written_from_raw_bytes_without_body():
    data = b"\x89PNG\r\n\x1a\npayload"
    assert documents_write._render("png", "", None, None, raw_bytes=data) == data
    with pytest.raises(documents_write.DocumentWriteError) as exc:
        documents_write._render("png", "", None, None)
    assert exc.value.code == "empty"


@pytest.mark.unit
def test_run_python_tool_saves_png_csv_and_reports_stdout(monkeypatch):
    monkeypatch.setattr(code_interpreter, "available", lambda: True)
    monkeypatch.setattr(code_interpreter, "quota_allowed", lambda app, login: (True, 0, 10))
    monkeypatch.setattr(code_interpreter, "charge_run", lambda app, login: None)
    monkeypatch.setattr(code_interpreter, "record_call", lambda *a, **kw: None)
    monkeypatch.setattr(
        code_interpreter,
        "run",
        lambda code, files=None: {
            "ok": True,
            "exit_code": 0,
            "stdout": "mean = 4.5\n",
            "stderr": "",
            "files": [
                {"name": "chart.png", "content_b64": base64.b64encode(b"\x89PNGdata").decode()},
                {"name": "summary.csv", "content_b64": base64.b64encode(b"name,value\na,1\n").decode()},
            ],
        },
    )
    saved = []

    def fake_write(user_id, name, content="", fmt="md", rows=None, append=False, sheets=None, overwrite=False, raw_bytes=None):
        saved.append({"name": name, "fmt": fmt, "content": content, "rows": rows, "raw_bytes": raw_bytes})
        return SimpleNamespace(filename=name, requested_name=name, size=len(raw_bytes or b""), id="x", version=1)

    monkeypatch.setattr(documents_write, "write_document_file", fake_write)
    ctx = {"user_id": "alice", "lang": "en", "app": SimpleNamespace(config={})}
    result = tools._exec_run_python(ctx, "print('mean = 4.5')")
    assert "mean = 4.5" in result
    assert "Saved documents: chart.png, summary.csv" in result
    assert [item["fmt"] for item in saved] == ["png", "csv"]
    assert saved[0]["raw_bytes"] == b"\x89PNGdata"
    assert saved[1]["rows"] == [["name", "value"], ["a", "1"]]


@pytest.mark.unit
def test_run_python_tool_accepts_a_library_document(monkeypatch, tmp_path):
    monkeypatch.setattr(code_interpreter, "available", lambda: True)
    monkeypatch.setattr(code_interpreter, "quota_allowed", lambda app, login: (True, 0, 10))
    monkeypatch.setattr(code_interpreter, "charge_run", lambda app, login: None)
    monkeypatch.setattr(code_interpreter, "record_call", lambda *a, **kw: None)
    root = tmp_path / "documents"
    (root / "alice").mkdir(parents=True)
    (root / "alice" / "doc.csv").write_text("a,b\n1,2\n", encoding="utf-8")
    monkeypatch.setattr(
        documents_write,
        "resolve_readable_document",
        lambda user_id, target: {"filename": "data.csv", "file_path": "alice/doc.csv"},
    )
    seen = {}

    def fake_run(code, files=None):
        seen["files"] = files
        return {"ok": True, "exit_code": 0, "stdout": "ok", "stderr": "", "files": []}

    monkeypatch.setattr(code_interpreter, "run", fake_run)
    ctx = {"user_id": "alice", "lang": "en", "app": SimpleNamespace(config={"DOCUMENTS_FOLDER": str(root)})}
    result = tools._exec_run_python(ctx, "import pandas as pd", ["data.csv"])
    assert "ok" in result
    assert seen["files"][0]["name"] == "data.csv"
    assert base64.b64decode(seen["files"][0]["content_b64"]) == b"a,b\n1,2\n"


@pytest.mark.unit
def test_run_python_tool_refuses_when_quota_is_spent(monkeypatch):
    monkeypatch.setattr(code_interpreter, "available", lambda: True)
    monkeypatch.setattr(code_interpreter, "quota_allowed", lambda app, login: (False, 10, 10))
    ctx = {"user_id": "alice", "lang": "en", "app": SimpleNamespace(config={})}
    result = tools._exec_run_python(ctx, "print(1)")
    assert result.startswith("⚠️ ")
    assert "limit" in result.lower()


@pytest.mark.unit
def test_code_interpreter_service_runs_isolated_script(monkeypatch):
    monkeypatch.setenv("CODE_INTERPRETER_API_TOKEN", "svc-token")
    spec = importlib.util.spec_from_file_location(
        "code_interpreter_service_app", Path("services/code-interpreter/app.py")
    )
    module = importlib.util.module_from_spec(spec)
    assert spec and spec.loader
    spec.loader.exec_module(module)
    client = module.app.test_client()
    assert client.get("/health").status_code == 401
    response = client.post(
        "/run",
        json={"code": "print(2 + 2)\nopen('result.csv', 'w').write('a,b\\n1,2\\n')", "timeout_s": 10},
        headers={"Authorization": "Bearer svc-token"},
    )
    assert response.status_code == 200
    payload = response.get_json()
    assert payload["ok"] is True and payload["exit_code"] == 0
    assert payload["stdout"].strip() == "4"
    files = {item["name"]: item for item in payload["files"]}
    assert "result.csv" in files
    assert base64.b64decode(files["result.csv"]["content_b64"]).decode() == "a,b\n1,2\n"
