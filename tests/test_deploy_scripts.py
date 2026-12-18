"""The deploy scripts are code that ships, and a missing argument stops an install.

`disable_env_key NET_TOOLS_ENABLED` was called without its message, and the function read
`$2` under `set -u`: the deployment died at that line on a machine that had never disabled
netdiag before, with a message about a variable boundary. The scripts are not executed by
the suite — a syntax check and a call-shape check are what can run here.
"""

import re
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ("deploy.sh", "deploy-ru.sh")


@pytest.mark.unit
@pytest.mark.parametrize("name", SCRIPTS)
def test_the_script_parses(name: str) -> None:
    result = subprocess.run(["bash", "-n", str(ROOT / name)], capture_output=True, text=True)
    assert result.returncode == 0, result.stderr


@pytest.mark.unit
@pytest.mark.parametrize("name", SCRIPTS)
def test_every_env_key_call_carries_its_message(name: str) -> None:
    """A call with only a key reaches `$2` unbound and aborts the install."""
    text = (ROOT / name).read_text(encoding="utf-8")
    bare = [
        line.strip()
        for line in text.splitlines()
        if re.match(r"^\s*(enable|disable)_env_key\s+[A-Z0-9_]+\s*$", line)
    ]
    assert bare == [], f"{name}: env-key call without a message: {bare}"


@pytest.mark.unit
@pytest.mark.parametrize("name", SCRIPTS)
def test_the_env_key_helpers_do_not_require_a_second_argument(name: str) -> None:
    text = (ROOT / name).read_text(encoding="utf-8")
    assert 'local key="$1" message="$2"' not in text, f"{name}: `$2` aborts under set -u"


@pytest.mark.unit
@pytest.mark.parametrize("name", SCRIPTS)
def test_ensure_env_key_appends_a_key_the_old_env_never_had(name: str, tmp_path: Path) -> None:
    """`enable_env_key()` only edits an existing line, so an older .env ignored
    the crawler flag — measured 2026-12-07 on a CPU host with no CRAWL_ENABLED."""
    source = (ROOT / name).read_text(encoding="utf-8")
    start = source.index("ensure_env_key() {")
    end = source.index("\n}\n", start) + 3
    (tmp_path / ".env").write_text("EXISTING=1\n", encoding="utf-8")
    harness = (
        source[start:end]
        + "\nensure_env_key CRAWL_ENABLED true\nensure_env_key CRAWL4AI_API_TOKEN flai-crawler-token\n"
    )

    subprocess.run(["bash", "-c", harness], cwd=tmp_path, check=True, capture_output=True, text=True)

    written = (tmp_path / ".env").read_text(encoding="utf-8")
    assert "CRAWL_ENABLED=true" in written
    assert "CRAWL4AI_API_TOKEN=flai-crawler-token" in written
    assert "EXISTING=1" in written


@pytest.mark.unit
@pytest.mark.parametrize("name", SCRIPTS)
def test_with_crawler_forces_the_key_and_supplies_the_token(name: str) -> None:
    text = (ROOT / name).read_text(encoding="utf-8")

    assert "set_env_key_value CRAWL_ENABLED true" in text
    assert "ensure_env_key CRAWL4AI_API_TOKEN flai-crawler-token" in text


@pytest.mark.unit
@pytest.mark.parametrize("name", SCRIPTS)
def test_memory_sidecar_flag_writes_the_new_memory_embedding_key(name: str) -> None:
    """`--with-slm` now controls the optional FastEmbed sidecar, not the removed SuperLocalMemory."""
    text = (ROOT / name).read_text(encoding="utf-8")
    assert 'ensure_env_key MEMORY_EMBED_URL "http://flai-memory-embed:8767"' in text
    assert 'disable_env_key MEMORY_EMBED_URL' in text
    assert "SLM_URL" not in text
    assert "flai-slm" not in text
    assert "--profile with-slm" in text


def test_memory_embedding_sidecar_is_on_by_default_with_an_opt_out():
    for name in ("deploy.sh", "deploy-ru.sh"):
        text = (ROOT / name).read_text(encoding="utf-8")
        assert "WITH_SLM=true" in text, name
        assert "--without-slm)" in text and "WITH_SLM=false" in text, name
        assert "--without-slm" in text.split("USAGE", 1)[1] if "USAGE" in text else True
