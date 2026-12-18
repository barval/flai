"""The release gate must pass on the repository it ships with.

These are the scripts a release runs by hand. A script that reports a finding on a
clean tree teaches the operator to ignore it, and a script nobody runs is worse
than none — so each one is invoked here, on this checkout, and must exit `0`.

The database-backed checks are deliberately absent: this file stays a fast unit
run that needs no PostgreSQL and no Redis.
"""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / ".opencode" / "skills" / "preparing-flai-release" / "scripts"

CLEAN_GATES = (
    "check_translations.py",
    "check_catalog_drift.py",
    "check_api_docs.py",
    "check_doc_headings.py",
    "check_readme_toc.py",
    "check_secrets.py",
    "check_dead_paths.py",
    "check_doc_claims.py",
    "check_skill_claims.py",
    "check_compose_profiles.py",
    "check_env_parity.py",
    "check_behaviour_claims.py",
    "check_deploy_keys.py",
    "check_skills_coverage.py",
    "check_help_coverage.py",
    "check_readme_features.py",
)


def _run(*args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, *args], cwd=ROOT, capture_output=True, text=True, timeout=180
    )


@pytest.mark.unit
@pytest.mark.parametrize("script", CLEAN_GATES)
def test_a_release_gate_is_clean_on_this_tree(script: str) -> None:
    result = _run(str(SCRIPTS / script))
    assert result.returncode == 0, f"{script} reported findings:\n{result.stdout}\n{result.stderr}"


@pytest.mark.unit
def test_every_script_is_named_in_the_skill() -> None:
    """A helper the procedure never names is a helper nobody runs."""
    skill = (SCRIPTS.parent / "SKILL.md").read_text(encoding="utf-8")
    missing = [path.name for path in sorted(SCRIPTS.glob("*.py")) if path.name not in skill]
    assert missing == []


@pytest.mark.unit
def test_skill_claims_reports_a_dead_command(tmp_path: Path) -> None:
    """The checker has teeth: a command the code does not register is a finding."""
    script = SCRIPTS / "check_skill_claims.py"
    if not script.exists():
        pytest.skip("checker absent")

    target = tmp_path / ".opencode" / "skills" / "probe"
    target.mkdir(parents=True)
    (target / "SKILL.md").write_text(
        "# probe\n\nRun `flask definitely-not-a-command` for the release.\n", encoding="utf-8"
    )
    (tmp_path / ".env.example").write_text("", encoding="utf-8")
    (tmp_path / "tests").mkdir()

    # The checker resolves paths from its own location, so point it at the probe by
    # copying the checker into a repository-shaped scratch tree.
    layout = tmp_path / ".opencode" / "skills" / "preparing-flai-release" / "scripts"
    layout.mkdir(parents=True)
    (layout / "check_skill_claims.py").write_text(script.read_text(encoding="utf-8"), encoding="utf-8")
    (tmp_path / "app").mkdir()
    (tmp_path / "app" / "cli.py").write_text("", encoding="utf-8")
    (tmp_path / "app" / "config.py").write_text("", encoding="utf-8")
    (tmp_path / "app" / "settings_registry.py").write_text("", encoding="utf-8")
    (tmp_path / "docker-compose.yml").write_text("services: {}\n", encoding="utf-8")

    probe = _run(str(layout / "check_skill_claims.py"))
    assert probe.returncode == 1
    assert "definitely-not-a-command" in probe.stdout


@pytest.mark.unit
def test_behaviour_claims_reports_a_contradiction(tmp_path: Path) -> None:
    """The checker has teeth: a documented call the code does not make is a finding."""
    script = SCRIPTS / "check_behaviour_claims.py"
    layout = tmp_path / ".opencode" / "skills" / "preparing-flai-release" / "scripts"
    layout.mkdir(parents=True)
    (layout / script.name).write_text(script.read_text(encoding="utf-8"), encoding="utf-8")

    (tmp_path / "docs").mkdir()
    # The document keeps the registered sentence; the code lost the call it promises.
    (tmp_path / "AGENTS.md").write_text(
        "The tool does **not** index it, and chat is never offered scheduler_run.\n", encoding="utf-8"
    )
    (tmp_path / "docs" / "DOCUMENTS.md").write_text("An upload is indexed on arrival.\n", encoding="utf-8")
    (tmp_path / "docs" / "SCHEDULER.md").write_text("A restart cannot wedge an item.\n", encoding="utf-8")
    (tmp_path / "app").mkdir()
    # The tool now calls what the document denies: exactly the drift this checks.
    (tmp_path / "app" / "tools.py").write_text(
        "def _exec_write_document():\n    queue('index_document')\n", encoding="utf-8"
    )
    (tmp_path / "app" / "routes.py").parent.mkdir(exist_ok=True)
    (tmp_path / "app" / "routes").mkdir(exist_ok=True)
    (tmp_path / "app" / "routes" / "documents.py").write_text('task_type = "index_document"\n', encoding="utf-8")
    (tmp_path / "app" / "scheduler_runs.py").write_text("def recover_after_restart():\n    pass\n", encoding="utf-8")
    (tmp_path / "app" / "scheduler_runner.py").write_text("ROUNDS = SCHEDULER_RUN_ROUNDS\n", encoding="utf-8")

    result = _run(str(layout / script.name))
    assert result.returncode == 1
    assert "write-document-no-auto-index" in result.stdout
    assert "CONTRADICTED" in result.stdout


@pytest.mark.unit
def test_deploy_keys_reports_an_undocumented_flag(tmp_path: Path) -> None:
    """The checker has teeth: a parsed key that the usage text omits is a finding."""
    script = SCRIPTS / "check_deploy_keys.py"
    layout = tmp_path / ".opencode" / "skills" / "preparing-flai-release" / "scripts"
    layout.mkdir(parents=True)
    (layout / script.name).write_text(script.read_text(encoding="utf-8"), encoding="utf-8")

    body = """#!/usr/bin/env bash
for arg in "$@"; do
    case "$arg" in
        --with-rag) RAG=true ;;
        --with-hidden) HIDDEN=true ;;
    esac
done
cat <<'USAGE'
  --with-rag    Deploy RAG
USAGE
"""
    (tmp_path / "deploy.sh").write_text(body, encoding="utf-8")
    (tmp_path / "deploy-ru.sh").write_text(body, encoding="utf-8")
    (tmp_path / ".opencode" / "skills" / "deploying-flai").mkdir(parents=True)
    (tmp_path / ".opencode" / "skills" / "deploying-flai" / "SKILL.md").write_text(
        "Run `--with-rag` or `--with-hidden`.\n", encoding="utf-8"
    )
    for name in ("README.md", "README-ru.md"):
        (tmp_path / name).write_text("`--with-rag` and `--with-hidden`.\n", encoding="utf-8")
    (tmp_path / "docs").mkdir()
    for name in ("x.md", "x-ru.md"):
        (tmp_path / "docs" / name).write_text("`--with-rag` and `--with-hidden`.\n", encoding="utf-8")

    result = _run(str(layout / script.name))
    assert result.returncode == 1
    assert "--with-hidden" in result.stdout
    assert "MISSING_IN_USAGE" in result.stdout


@pytest.mark.unit
def test_deploy_keys_reports_a_flag_missing_from_the_readme(tmp_path: Path) -> None:
    """The quick start is where a person copies a command: an omitted profile is a finding."""
    script = SCRIPTS / "check_deploy_keys.py"
    layout = tmp_path / ".opencode" / "skills" / "preparing-flai-release" / "scripts"
    layout.mkdir(parents=True)
    (layout / script.name).write_text(script.read_text(encoding="utf-8"), encoding="utf-8")

    body = """#!/usr/bin/env bash
for arg in "$@"; do
    case "$arg" in
        --with-rag) RAG=true ;;
        --with-hidden) HIDDEN=true ;;
    esac
done
cat <<'USAGE'
  --with-rag    Deploy RAG
  --with-hidden Deploy the hidden profile
USAGE
"""
    (tmp_path / "deploy.sh").write_text(body, encoding="utf-8")
    (tmp_path / "deploy-ru.sh").write_text(body, encoding="utf-8")
    (tmp_path / ".opencode" / "skills" / "deploying-flai").mkdir(parents=True)
    (tmp_path / ".opencode" / "skills" / "deploying-flai" / "SKILL.md").write_text(
        "`--with-rag` and `--with-hidden`.\n", encoding="utf-8"
    )
    for name in ("README.md", "README-ru.md"):
        (tmp_path / name).write_text("`--with-rag` only.\n", encoding="utf-8")
    (tmp_path / "docs").mkdir()
    for name in ("x.md", "x-ru.md"):
        (tmp_path / "docs" / name).write_text("`--with-rag` and `--with-hidden`.\n", encoding="utf-8")

    result = _run(str(layout / script.name))

    assert result.returncode == 1
    assert "README_MISSING" in result.stdout
    assert "--with-hidden" in result.stdout


@pytest.mark.unit
def test_deploy_keys_reports_a_flag_missing_from_the_docs(tmp_path: Path) -> None:
    """A profile the scripts and README offer but no doc explains is a finding."""
    script = SCRIPTS / "check_deploy_keys.py"
    layout = tmp_path / ".opencode" / "skills" / "preparing-flai-release" / "scripts"
    layout.mkdir(parents=True)
    (layout / script.name).write_text(script.read_text(encoding="utf-8"), encoding="utf-8")

    body = """#!/usr/bin/env bash
for arg in "$@"; do
    case "$arg" in
        --with-rag) RAG=true ;;
        --with-hidden) HIDDEN=true ;;
    esac
done
cat <<'USAGE'
  --with-rag    Deploy RAG
  --with-hidden Deploy the hidden profile
USAGE
"""
    (tmp_path / "deploy.sh").write_text(body, encoding="utf-8")
    (tmp_path / "deploy-ru.sh").write_text(body, encoding="utf-8")
    (tmp_path / ".opencode" / "skills" / "deploying-flai").mkdir(parents=True)
    (tmp_path / ".opencode" / "skills" / "deploying-flai" / "SKILL.md").write_text(
        "`--with-rag` and `--with-hidden`.\n", encoding="utf-8"
    )
    for name in ("README.md", "README-ru.md"):
        (tmp_path / name).write_text("`--with-rag` and `--with-hidden`.\n", encoding="utf-8")
    (tmp_path / "docs").mkdir()
    for name in ("x.md", "x-ru.md"):
        (tmp_path / "docs" / name).write_text("`--with-rag` only.\n", encoding="utf-8")

    result = _run(str(layout / script.name))

    assert result.returncode == 1
    assert "DOCS_MISSING" in result.stdout
    assert "--with-hidden" in result.stdout


@pytest.mark.unit
def test_mypy_ratchet_reports_an_entry_with_no_file(tmp_path: Path) -> None:
    """A typo in the silence list suppresses nothing, so it must be a finding."""
    script = SCRIPTS / "check_mypy_ratchet.py"
    layout = tmp_path / ".opencode" / "skills" / "preparing-flai-release" / "scripts"
    layout.mkdir(parents=True)
    (layout / script.name).write_text(script.read_text(encoding="utf-8"), encoding="utf-8")
    (tmp_path / "pyproject.toml").write_text(
        "[tool.mypy]\npython_version = 3.12\n\n"
        "[[tool.mypy.overrides]]\nmodule = [\"app.gone\"]\nignore_errors = true\n",
        encoding="utf-8",
    )

    result = _run(str(layout / script.name))

    assert result.returncode == 1
    assert "app.gone" in result.stdout


@pytest.mark.unit
def test_skills_coverage_reports_a_capability_without_a_line(tmp_path: Path) -> None:
    """A tool nobody wrote down is a capability the assistant cannot offer."""
    script = SCRIPTS / "check_skills_coverage.py"
    layout = tmp_path / ".opencode" / "skills" / "preparing-flai-release" / "scripts"
    layout.mkdir(parents=True)
    (layout / script.name).write_text(script.read_text(encoding="utf-8"), encoding="utf-8")

    (tmp_path / "app").mkdir()
    (tmp_path / "app" / "tools.py").write_text(
        "from typing import Any\n\n"
        "_EXECUTOR_MAP: dict[str, Any] = {\n"
        '    "ghost_tool": lambda ctx, **kw: None,\n'
        "}\n",
        encoding="utf-8",
    )
    (tmp_path / "app" / "tool_registry.py").write_text(
        "TOOL_SPECS: tuple[ToolSpec, ...] = (\n"
        "    ToolSpec(\n"
        '        id="ghost_task",\n'
        "    ),\n"
        ")\n\n"
        "RLM_TOOL_SPECS: tuple[ToolSpec, ...] = ()\n",
        encoding="utf-8",
    )
    for lang in ("en", "ru"):
        folder = tmp_path / "prompts" / lang
        folder.mkdir(parents=True)
        (folder / "skills.txt").write_text("  - test capability\n", encoding="utf-8")

    result = _run(str(layout / script.name))

    assert result.returncode == 1
    assert "UNOWNED TOOL" in result.stdout and "ghost_tool" in result.stdout
    assert "UNOWNED TASK" in result.stdout and "ghost_task" in result.stdout


@pytest.mark.unit
def test_readme_features_reports_an_unlinked_document(tmp_path: Path) -> None:
    """A document nobody can reach from the README is a capability the reader never sees."""
    script = SCRIPTS / "check_readme_features.py"
    layout = tmp_path / ".opencode" / "skills" / "preparing-flai-release" / "scripts"
    layout.mkdir(parents=True)
    (layout / script.name).write_text(script.read_text(encoding="utf-8"), encoding="utf-8")

    (tmp_path / "docs").mkdir()
    (tmp_path / "docs" / "ORPHAN.md").write_text("# orphan\n", encoding="utf-8")
    (tmp_path / "docs" / "ORPHAN-ru.md").write_text("# orphan\n", encoding="utf-8")
    (tmp_path / "prompts" / "en").mkdir(parents=True)
    (tmp_path / "prompts" / "en" / "base_text.template").write_text(
        "## 1. SIMPLE\n\n## 14. SOMETHING — [-FOO-] and query\n", encoding="utf-8"
    )
    (tmp_path / "README.md").write_text("one of fourteen categories\n", encoding="utf-8")
    (tmp_path / "README-ru.md").write_text("в одну из четырнадцати категорий\n", encoding="utf-8")

    result = _run(str(layout / script.name))

    assert result.returncode == 1
    assert "UNLINKED DOC" in result.stdout and "docs/ORPHAN.md" in result.stdout
    assert "MISSING MARKER" in result.stdout and "[-FOO-]" in result.stdout


@pytest.mark.unit
def test_help_coverage_reports_a_missing_topic_section(tmp_path: Path) -> None:
    """A registry topic without a reference section is a help answer with nothing to say."""
    script = SCRIPTS / "check_help_coverage.py"
    layout = tmp_path / ".opencode" / "skills" / "preparing-flai-release" / "scripts"
    layout.mkdir(parents=True)
    (layout / script.name).write_text(script.read_text(encoding="utf-8"), encoding="utf-8")

    (tmp_path / "app").mkdir()
    (tmp_path / "app" / "help_topics.py").write_text(
        "HELP_TOPICS = (\n"
        "    HelpTopic(\n"
        '        id="alpha",\n'
        "    ),\n"
        "    HelpTopic(\n"
        '        id="beta",\n'
        "    ),\n"
        ")\n",
        encoding="utf-8",
    )
    for lang in ("en", "ru"):
        folder = tmp_path / "prompts" / lang
        folder.mkdir(parents=True)
    (tmp_path / "prompts" / "en" / "help_topics.md").write_text(
        "# Help\n\n## alpha\nAlpha steps.\n\n## beta\nBeta steps.\n", encoding="utf-8"
    )
    # The Russian file lost the second topic section.
    (tmp_path / "prompts" / "ru" / "help_topics.md").write_text(
        "# Help\n\n## alpha\nAlpha steps.\n", encoding="utf-8"
    )
    skill = tmp_path / "skills" / "flai-help"
    skill.mkdir(parents=True)
    (skill / "SKILL.md").write_text("Call `flai_check`.\n", encoding="utf-8")
    (skill / "SKILL.ru.md").write_text("Call `flai_check`.\n", encoding="utf-8")
    (tmp_path / "docs").mkdir()
    (tmp_path / "docs" / "HELP.md").write_text("# Help\n", encoding="utf-8")
    (tmp_path / "docs" / "HELP-ru.md").write_text("# Help\n", encoding="utf-8")
    (tmp_path / "README.md").write_text("See [HELP.md](docs/HELP.md).\n", encoding="utf-8")
    (tmp_path / "README-ru.md").write_text("See [HELP-ru.md](docs/HELP-ru.md).\n", encoding="utf-8")

    result = _run(str(layout / script.name))

    assert result.returncode == 1
    assert "TOPIC MISSING" in result.stdout
    assert "prompts/ru/help_topics.md" in result.stdout
    assert "beta" in result.stdout
