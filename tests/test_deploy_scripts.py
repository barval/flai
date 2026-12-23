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


def _deploy_sandbox(tmp_path: Path, script: str, env_text: str | None = None) -> Path:
    import shutil

    (tmp_path / script).write_text(
        (ROOT / script).read_text(encoding="utf-8").replace('\nmain "$@"', "\n"),
        encoding="utf-8",
    )
    shutil.copy(ROOT / ".env.example", tmp_path / ".env.example")
    if env_text is not None:
        (tmp_path / ".env").write_text(env_text, encoding="utf-8")
    return tmp_path


def _optional_env_snapshot(text: str, keys: tuple[str, ...]) -> dict[str, list[str]]:
    result = {key: [] for key in keys}
    for line in text.splitlines():
        for key in keys:
            if line.startswith(f"{key}=") or line.startswith(f"# {key}="):
                result[key].append(line)
    return result


@pytest.mark.unit
@pytest.mark.parametrize("name", SCRIPTS)
def test_fresh_install_enables_docling_and_code_interpreter_with_generated_tokens(name: str, tmp_path: Path) -> None:
    sandbox = _deploy_sandbox(tmp_path, name)
    cmd = (
        f"source ./{name}; setup_env; "
        "WITH_DOCLING=true; WITH_CODE_INTERPRETER=true; WITH_SLM=true; "
        "enable_env_features; "
        "FLAI_PLATFORM=cpu; resolve_stack; "
        "printf 'PROFILES=%s\\n' \"$PROFILES\""
    )
    result = subprocess.run(["bash", "-c", cmd], cwd=sandbox, env={**__import__("os").environ, "FLAI_PLATFORM": "cpu"}, capture_output=True, text=True)
    assert result.returncode == 0, result.stderr
    env_text = (sandbox / ".env").read_text(encoding="utf-8")
    for key, url in (
        ("DOCLING_ENABLED", "true"),
        ("DOCLING_URL", "http://flai-docling:8030"),
        ("CODE_INTERPRETER_ENABLED", "true"),
        ("CODE_INTERPRETER_URL", "http://flai-code-interpreter:8031"),
    ):
        assert f"{key}={url}" in env_text, (name, key)
    for token in ("DOCLING_API_TOKEN", "CODE_INTERPRETER_API_TOKEN", "SECRET_KEY", "QDRANT_API_KEY"):
        line = next(line for line in env_text.splitlines() if line.startswith(f"{token}="))
        value = line.split("=", 1)[1]
        assert value and "your_" not in value, (name, token, value)
    assert "with-docling" in result.stdout and "with-code-interpreter" in result.stdout and "with-slm" in result.stdout


@pytest.mark.unit
@pytest.mark.parametrize("name", SCRIPTS)
def test_update_without_flags_preserves_existing_optional_services(name: str, tmp_path: Path) -> None:
    base = (ROOT / ".env.example").read_text(encoding="utf-8")
    replacements = {
        "# DOCLING_ENABLED=false": "DOCLING_ENABLED=true",
        "# DOCLING_URL=http://flai-docling:8030": "DOCLING_URL=http://flai-docling:8030",
        "# DOCLING_API_TOKEN=your_docling_token_here": "DOCLING_API_TOKEN=keep-docling-token",
        "# CODE_INTERPRETER_ENABLED=false": "CODE_INTERPRETER_ENABLED=true",
        "# CODE_INTERPRETER_URL=http://flai-code-interpreter:8031": "CODE_INTERPRETER_URL=http://flai-code-interpreter:8031",
        "# CODE_INTERPRETER_API_TOKEN=your_code_interpreter_token_here": "CODE_INTERPRETER_API_TOKEN=keep-ci-token",
        "# SVG_TRACE_URL=http://flai-svg-trace:8010": "SVG_TRACE_URL=http://flai-svg-trace:8010",
        "# WEMM_VIDEO_URL=http://flai-wemm:8020": "WEMM_VIDEO_URL=http://flai-wemm:8020",
        "MUSIC_URL=": "MUSIC_URL=http://flai-music:8001",
        "STEM_SEPARATION_URL=": "STEM_SEPARATION_URL=http://flai-stem-separator:8003",
        "MEMORY_EMBED_URL=http://flai-memory-embed:8767": "# MEMORY_EMBED_URL=http://flai-memory-embed:8767",
    }
    lines = []
    for line in base.splitlines():
        lines.append(replacements.get(line, line))
    # Drop the commented MUSIC_URL duplicate so the active value is unambiguous.
    env_text = "\n".join(line for line in lines if not line.startswith("# MUSIC_URL=")) + "\n"
    sandbox = _deploy_sandbox(tmp_path, name, env_text)
    cmd = f"source ./{name}; ENV_EXISTED=true; WITH_SLM=true; enable_env_features"
    result = subprocess.run(["bash", "-c", cmd], cwd=sandbox, capture_output=True, text=True)
    assert result.returncode == 0, result.stderr
    after = (sandbox / ".env").read_text(encoding="utf-8")
    assert "DOCLING_ENABLED=true" in after and "DOCLING_URL=http://flai-docling:8030" in after
    assert "DOCLING_API_TOKEN=keep-docling-token" in after
    assert "CODE_INTERPRETER_ENABLED=true" in after and "CODE_INTERPRETER_URL=http://flai-code-interpreter:8031" in after
    assert "CODE_INTERPRETER_API_TOKEN=keep-ci-token" in after
    assert "MUSIC_URL=http://flai-music:8001" in after
    assert "STEM_SEPARATION_URL=http://flai-stem-separator:8003" in after
    assert "SVG_TRACE_URL=http://flai-svg-trace:8010" in after
    assert "WEMM_VIDEO_URL=http://flai-wemm:8020" in after
    # A disabled memory sidecar must stay disabled when the update names no SLM flag.
    assert "# MEMORY_EMBED_URL=" in after and not any(
        line.startswith("MEMORY_EMBED_URL=") for line in after.splitlines()
    )


@pytest.mark.unit
@pytest.mark.parametrize("name", SCRIPTS)
def test_update_without_flags_restores_previous_optional_profiles(name: str, tmp_path: Path) -> None:
    """Services kept in .env/state must stay in the compose profile list on update."""
    base = (ROOT / ".env.example").read_text(encoding="utf-8")
    replacements = {
        "# DOCLING_ENABLED=false": "DOCLING_ENABLED=true",
        "# DOCLING_URL=http://flai-docling:8030": "DOCLING_URL=http://flai-docling:8030",
        "# CODE_INTERPRETER_ENABLED=false": "CODE_INTERPRETER_ENABLED=true",
        "# CODE_INTERPRETER_URL=http://flai-code-interpreter:8031": "CODE_INTERPRETER_URL=http://flai-code-interpreter:8031",
        "# SVG_TRACE_URL=http://flai-svg-trace:8010": "SVG_TRACE_URL=http://flai-svg-trace:8010",
        "# WEMM_VIDEO_URL=http://flai-wemm:8020": "WEMM_VIDEO_URL=http://flai-wemm:8020",
        "# SEARXNG_URL=http://flai-searxng:8080": "SEARXNG_URL=http://flai-searxng:8080",
        "# PIPER_URL=http://flai-piper:8888/tts": "PIPER_URL=http://flai-piper:8888/tts",
        "MUSIC_URL=": "MUSIC_URL=http://flai-music:8001",
        "STEM_SEPARATION_URL=": "STEM_SEPARATION_URL=http://flai-stem-separator:8003",
    }
    env_text = "\n".join(replacements.get(line, line) for line in base.splitlines()) + "\n"
    sandbox = _deploy_sandbox(tmp_path, name, env_text)
    (sandbox / ".flai-deploy-state").write_text(
        "PREVIOUS_IMAGE_TAG=14.2\nIMAGE_TAG=14.3\n"
        "COMPOSE_FILE=docker-compose.gpu.yml\n"
        "PROFILES= --profile with-image-gen --profile with-rag --profile with-video\n",
        encoding="utf-8",
    )
    fake_bin = tmp_path / "bin"
    fake_bin.mkdir()
    fake_docker = fake_bin / "docker"
    fake_docker.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    fake_docker.chmod(fake_docker.stat().st_mode | 0o111)
    import os

    env = {**os.environ, "PATH": f"{fake_bin}:{os.environ['PATH']}", "FLAI_PLATFORM": "cpu"}
    cmd = (
        f"source ./{name}; ENV_EXISTED=true; "
        "SEARXNG_URL=''; "  # clear inherited shell state if any
        "FLAI_PLATFORM=cpu; resolve_stack; printf '%s\\n' \"$PROFILES\""
    )
    result = subprocess.run(["bash", "-c", cmd], cwd=sandbox, env=env, capture_output=True, text=True)
    assert result.returncode == 0, result.stderr
    profiles = result.stdout
    for profile in (
        "with-image-gen", "with-rag", "with-video", "with-docling", "with-code-interpreter",
        "with-music", "with-stems", "with-svg-trace", "with-video-understand", "with-search",
        "with-voice-piper", "with-slm",
    ):
        assert f"--profile {profile}" in profiles, (name, profile, profiles)
