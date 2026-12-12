#!/usr/bin/env python3
"""The pinned inference build and the default model's requirements are one claim.

A release moved llama-swap to v279 / llama.cpp b12973, and the 16 GB seed moved
from Qwen4 to Qwen3.6 Q2_K_XL. Qwen4 stays a documented option whose 11.5 GB
n-gram table needs 24 GB of system RAM. Both facts are invisible to ruff and mypy:
the code is right, the prose is stale.

This check reads the pinned image tag and requires the requirement claims to
name the same build, the 16 GB seed to be Qwen3.6 Q2_K_XL, and the optional
Qwen4 system-RAM facts to exist in both languages.
Read-only. Exit 0 when they agree, 1 on findings, 2 on a usage error.
"""

from __future__ import annotations

import re
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[4]
COMPOSE = REPO / "docker-compose.gpu.base.yml"


def pinned_build() -> str | None:
    """The llama.cpp build in the default llama-swap image tag."""
    text = COMPOSE.read_text(encoding="utf-8", errors="replace")
    match = re.search(r"llama-swap:v\d+-[a-z0-9]+-b(\d+)", text)
    return match.group(1) if match else None


def read(path: str) -> str:
    return (REPO / path).read_text(encoding="utf-8", errors="replace")


def main() -> int:
    build = pinned_build()
    if not build:
        print(f"FAIL: no llama-swap image tag in {COMPOSE.relative_to(REPO)}", file=sys.stderr)
        return 2

    findings: list[str] = []

    def require(path: str, needle: str, label: str) -> None:
        if needle not in read(path):
            findings.append(f"{path}: missing {label} ({needle!r})")

    def build_claim(path: str, pattern: str, label: str) -> None:
        match = re.search(pattern, read(path))
        if match is None:
            findings.append(f"{path}: no {label}")
        elif match.group(1) != build:
            findings.append(f"{path}: {label} says b{match.group(1)}, pinned b{build}")

    # The build a reader is told to use must be the build the compose file pins.
    for path in ("README.md", "README-ru.md", "AGENTS.md", "docs/BENCHMARKS.md"):
        require(path, f"b{build}", "the pinned llama.cpp build")
    build_claim("docs/MODELS.md", r"b(\d+) or newer", "the Qwen4 build requirement")
    build_claim("docs/MODELS-ru.md", r"b(\d+) или новее", "the Qwen4 build requirement")
    require("docs/UPGRADES.md", f"b{build} loads it", "the Qwen4 build requirement")
    require("docs/UPGRADES-ru.md", f"b{build} грузит его", "the Qwen4 build requirement")

    # The 16 GB seed is Qwen3.6 Q2_K_XL; Qwen4 remains the documented option
    # whose 11.5 GB table costs 24 GB of system RAM.
    require("README.md", "Qwen3.6-35B-A3B UD-Q2_K_XL", "the 16 GB Qwen3.6 seed")
    require("README-ru.md", "Qwen3.6-35B-A3B UD-Q2_K_XL", "the 16 GB Qwen3.6 seed")
    require("README.md", "Qwen4 IQ2_XS", "the optional Qwen4 model")
    require("README-ru.md", "Qwen4 IQ2_XS", "the optional Qwen4 model")
    require("README.md", "11.5 GB per-layer n-gram table", "the Qwen4 RAM explanation")
    require("README.md", "system RAM", "the Qwen4 RAM explanation")
    require("README-ru.md", "таблицу n-gram объёмом 11,5 ГБ", "the Qwen4 RAM explanation")
    require("README-ru.md", "системной RAM", "the Qwen4 RAM explanation")
    require("docs/MODELS.md", "Qwen4-35B-A3B", "the Qwen4 model")
    require("docs/MODELS.md", "11.5 GB", "the Qwen4 table size")
    require("docs/MODELS.md", "per_layer_token_embd\\.weight=CPU", "the Qwen4 placement flag")
    require("docs/MODELS.md", "24 GB of system RAM", "the Qwen4 RAM requirement")
    require("docs/MODELS-ru.md", "Qwen4-35B-A3B", "the Qwen4 model")
    require("docs/MODELS-ru.md", "11,5 ГБ", "the Qwen4 table size")
    require("docs/MODELS-ru.md", "per_layer_token_embd\\.weight=CPU", "the Qwen4 placement flag")
    require("docs/MODELS-ru.md", "24 ГБ системной RAM", "the Qwen4 RAM requirement")
    require("docs/FAQ.md", "Qwen4", "the Qwen4 system-RAM note")
    require("docs/FAQ.md", "24 GB", "the Qwen4 system-RAM note")
    require("docs/FAQ-ru.md", "Qwen4", "the Qwen4 system-RAM note")
    require("docs/FAQ-ru.md", "24 ГБ", "the Qwen4 system-RAM note")

    if findings:
        for finding in findings:
            print(f"FAIL: {finding}")
        print(f"{len(findings)} finding(s)")
        return 1
    print(f"0 finding(s); pinned llama.cpp b{build}, 16 GB seed and Qwen4 claims agree")
    return 0


if __name__ == "__main__":
    sys.exit(main())
