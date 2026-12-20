#!/usr/bin/env python3
"""Check compose profiles and service parity.

``check_doc_claims.py`` catches a documented profile that no compose file
defines. The other direction is just as real and had no guard: a profile that
exists and is documented nowhere. Measured — ``with-tts-kokoro`` starts a
container and is named in no README, no ``AGENTS.md`` and no ``docs/`` page, so
a person reading the documentation cannot know the profile exists.

This script reports:

* **undocumented** — a profile a compose file defines that the READMEs and
  `AGENTS.md` do not mention. A mention buried in `docs/` does not count: the
  README is where a person chooses a stack, and `--with-net-tools` was missing
  there for a whole release while `docs/NET_TOOLS.md` described it;
* **missing** — a profile a document mentions that no compose file defines
  (the same finding as ``check_doc_claims.py``, kept here so one command answers
  both halves);
* **service parity** — a service that exists in the default GPU stack
  (``docker-compose.gpu.base.yml`` + ``docker-compose.gpu.nvidia.yml``) but not
  in ``docker-compose.cpu.yml`` (or the reverse). Measured 2026-12-07:
  the Crawl4AI sidecar was added in v12.4 only to the GPU file and silently
  disappeared from every CPU installation, although it needs no GPU at all.
  A service that genuinely cannot run on one platform must be listed in
  ``GPU_ONLY_SERVICES`` / ``CPU_ONLY_SERVICES`` with the reason, so the
  exception is visible instead of being an omission.

It also names the compose files and prints the validation command; it does not
run Docker itself.

Exit codes:
    0  every profile resolves both ways and the service sets match
    1  at least one finding
    2  usage error
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

DOCUMENTS = ("README.md", "README-ru.md", "AGENTS.md")
# A profile, not a pattern (`with-voice-*`), an anchor (`#-working-with-...`) or a
# fragment of one (`with-tts-` inside a sentence about the family).
PROFILE = re.compile(r"(?<![-#/\w])(with-[a-z0-9]+(?:-[a-z0-9]+)*)(?![\w*-])")

#: Services that only make sense on the named platform. Every entry needs a
#: reason; an empty entry is a service somebody forgot, not a decision.
GPU_ONLY_SERVICES: frozenset[str] = frozenset({
    # Opt-in GPU Whisper container from the NVIDIA overlay (--with-whisper-gpu);
    # the CPU stack runs the CPU ASR server instead.
    "whisper-gpu",
})
CPU_ONLY_SERVICES: frozenset[str] = frozenset()

#: The default NVIDIA stack: the shared base plus its overlay. The AMD/Intel
#: overlays only replace services from the base, so they add no names.
GPU_SERVICE_FILES = ("docker-compose.gpu.base.yml", "docker-compose.gpu.nvidia.yml")

SERVICE_KEY = re.compile(r"^  ([A-Za-z0-9_.-]+):\s*$")
TOP_LEVEL_KEY = re.compile(r"^[A-Za-z0-9_.-]+:\s*$")


def _services(path: Path) -> set[str]:
    """Top-level service names of a compose file, without a YAML dependency.

    The docs job installs Babel only, so this script must not import PyYAML.
    Service keys are the two-space-indented mapping keys under ``services:``;
    nested keys are four spaces or deeper.
    """
    names: set[str] = set()
    in_services = False
    for line in path.read_text(encoding="utf-8", errors="ignore").splitlines():
        if line.strip() == "services:" and not line.startswith(" "):
            in_services = True
            continue
        if not in_services:
            continue
        if TOP_LEVEL_KEY.match(line):
            break
        match = SERVICE_KEY.match(line)
        if match:
            names.add(match.group(1))
    return names


def _defined(root: Path) -> dict[str, str]:
    """profile -> the compose file that defines it."""
    found: dict[str, str] = {}
    for path in sorted(root.glob("docker-compose*.yml")):
        text = path.read_text(encoding="utf-8", errors="ignore")
        for block in re.findall(r"profiles:\s*\n((?:\s*-\s*\S+\n?)+)", text):
            for name in re.findall(r"-\s*([A-Za-z0-9_-]+)", block):
                found.setdefault(name, path.name)
        for inline in re.findall(r"profiles:\s*\[([^\]]+)\]", text):
            for name in (item.strip().strip("\"'") for item in inline.split(",")):
                if name:
                    found.setdefault(name, path.name)
    return found


def _documented(root: Path) -> dict[str, str]:
    found: dict[str, str] = {}
    pages = [root / name for name in DOCUMENTS]
    for page in pages:
        if not page.exists():
            continue
        for name in PROFILE.findall(page.read_text(encoding="utf-8", errors="ignore")):
            found.setdefault(name, str(page.relative_to(root)))
    return found


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--json", action="store_true", help="machine-readable output")
    args = parser.parse_args()

    root = Path(__file__).resolve().parents[4]
    if not list(root.glob("docker-compose*.yml")):
        print(f"no compose files in {root}", file=sys.stderr)
        return 2

    defined = _defined(root)
    documented = _documented(root)

    undocumented = sorted(set(defined) - set(documented))
    missing = sorted(set(documented) - set(defined))

    gpu_services: set[str] = set()
    for name in GPU_SERVICE_FILES:
        path = root / name
        if path.exists():
            gpu_services |= _services(path)
    cpu_file = root / "docker-compose.cpu.yml"
    cpu_services = _services(cpu_file) if cpu_file.exists() else set()
    missing_in_cpu = sorted(gpu_services - cpu_services - GPU_ONLY_SERVICES)
    missing_in_gpu = sorted(cpu_services - gpu_services - CPU_ONLY_SERVICES)

    if args.json:
        print(
            json.dumps(
                {
                    "undocumented": [{"profile": p, "defined_in": defined[p]} for p in undocumented],
                    "missing": [{"profile": p, "mentioned_in": documented[p]} for p in missing],
                    "missing_in_cpu": missing_in_cpu,
                    "missing_in_gpu": missing_in_gpu,
                },
                ensure_ascii=False,
                indent=1,
            )
        )
    else:
        for name in undocumented:
            print(f"UNDOCUMENTED  {name}  defined in {defined[name]}, named in no README/AGENTS/docs")
        for name in missing:
            print(f"MISSING       {name}  mentioned in {documented[name]}, defined in no compose file")
        for name in missing_in_cpu:
            print(f"CPU MISSING   {name}  defined in the GPU stack, absent from docker-compose.cpu.yml")
        for name in missing_in_gpu:
            print(f"GPU MISSING   {name}  defined in docker-compose.cpu.yml, absent from the GPU stack")
        print(f"\n{len(undocumented)} undocumented, {len(missing)} missing profile(s)")
        print(f"{len(missing_in_cpu)} service(s) missing on CPU, {len(missing_in_gpu)} missing on GPU")
        print("Validate the compose entry files before shipping:")
        for name in (
            "docker-compose.gpu.yml",
            "docker-compose.cpu.yml",
            "docker-compose.gpu-amd.yml",
            "docker-compose.gpu-intel.yml",
        ):
            path = root / name
            if path.exists():
                print(f"  docker compose -f {name} config >/dev/null")

    return 1 if undocumented or missing or missing_in_cpu or missing_in_gpu else 0


if __name__ == "__main__":
    sys.exit(main())
