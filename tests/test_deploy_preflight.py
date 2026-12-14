"""The deploy script refuses a host the stack cannot fit on.

The README's tiers (disk, RAM, cores) used to be prose only: an ENOSPC halfway
through a 15 GB model left a truncated file and an opaque failure. The check
runs before a byte is downloaded and is tested against a fake host.
"""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

import pytest

pytestmark = pytest.mark.unit

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ["deploy.sh", "deploy-ru.sh"]


def _function_text(script: str) -> str:
    text = (ROOT / script).read_text(encoding="utf-8")
    start = text.index("check_resources() {")
    end = text.index("download_qwen4_gsq_universal() {", start)
    return text[start:end]


def _run(tmp_path: Path, script: str, disk_gb: int, vram: int, cpu: int, **profiles: str) -> tuple[int, str]:
    (tmp_path / "fn.sh").write_text(_function_text(script), encoding="utf-8")
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    for name, body in {
        "nproc": f'#!/bin/sh\necho {cpu}\n',
        "nvidia-smi": f'#!/bin/sh\necho {vram}\n',
        "df": (
            "#!/bin/sh\n"
            'echo "Filesystem 1024-blocks Used Available Capacity Mounted on"\n'
            f'echo "fake 1 1 {disk_gb * 1048576} 1% /"\n'
        ),
    }.items():
        path = bin_dir / name
        path.write_text(body, encoding="utf-8")
        path.chmod(path.stat().st_mode | 0o111)
    runner = tmp_path / "run.sh"
    runner.write_text(
        'info() { echo "INFO $*"; }\n'
        'warn() { echo "WARN $*"; }\n'
        'error() { echo "ERROR $*"; exit 1; }\n'
        "WITH_IMAGE_GEN=${WITH_IMAGE_GEN:-false}\n"
        "WITH_VIDEO=${WITH_VIDEO:-false}\n"
        "WITH_MUSIC=${WITH_MUSIC:-false}\n"
        "WITH_SLM=${WITH_SLM:-false}\n"
        "WITH_CRAWLER=${WITH_CRAWLER:-false}\n"
        "source fn.sh\n"
        "check_resources\n",
        encoding="utf-8",
    )
    env = {
        **os.environ,
        "PATH": f"{bin_dir}:{os.environ['PATH']}",
        **{key: value for key, value in profiles.items()},
    }
    out = subprocess.run(["bash", str(runner)], cwd=tmp_path, env=env, text=True, capture_output=True)
    return out.returncode, out.stdout + out.stderr


@pytest.mark.parametrize("script", SCRIPTS)
class TestPreflight:
    def test_a_full_media_stack_needs_more_than_a_base_disk(self, tmp_path, script):
        rc, out = _run(
            tmp_path, script, disk_gb=100, vram=16311, cpu=8,
            WITH_IMAGE_GEN="true", WITH_VIDEO="true",
        )
        assert rc == 1, out
        assert "105" in out and ("100 GB free" in out or "100 ГБ" in out)

    def test_the_override_proceeds_with_a_warning(self, tmp_path, script):
        rc, out = _run(
            tmp_path, script, disk_gb=100, vram=16311, cpu=8,
            WITH_IMAGE_GEN="true", WITH_VIDEO="true", SKIP_DISK_CHECK="true",
        )
        assert rc == 0, out
        assert "WARN" in out
        assert "100" in out and "105" in out

    def test_enough_disk_passes(self, tmp_path, script):
        rc, out = _run(tmp_path, script, disk_gb=200, vram=16311, cpu=8, WITH_MUSIC="true")
        assert rc == 0, out
        assert "ERROR" not in out
        assert "need ~" in out or "нужно ~" in out

    def test_too_few_cores_warns_but_does_not_block(self, tmp_path, script):
        rc, out = _run(tmp_path, script, disk_gb=200, vram=16311, cpu=2)
        assert rc == 0, out
        assert "2 CPU" in out or "2 ядер" in out
