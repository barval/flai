#!/usr/bin/env python3
"""Check that the default universal model is named the same everywhere.

Three places decide what a fresh 16 GB installation runs: the seed in
``app/database.py``, the downloader in ``deploy.sh``/``deploy-ru.sh``, and the
tier tables a person reads (READMEs, MODELS, the deploying skill). They drifted
apart once - the seed named one model while the deploy script fetched another -
so this compares them instead of trusting a comment. Since v13.9 the 16 GB seed
is Qwen4 GSQ-RCO IQ3_XXS and its downloader is ``download_qwen4_gsq_universal``,
guarded by ``RAM_MB >= 30000`` (the 10.7 GiB n-gram table lives in RAM).

Read-only. Exit 0 when they agree, 1 on findings, 2 on a usage error.
"""

from __future__ import annotations

import re
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[4]
TIER = "15000"

ROWS = [
    "README.md",
    "README-ru.md",
    "docs/MODELS.md",
    "docs/MODELS-ru.md",
    ".opencode/skills/deploying-flai/SKILL.md",
]


def normalise(name: str) -> str:
    """Model name without a split suffix, comparable across prose and code."""
    name = name.strip().strip("`| ")
    name = re.sub(r"-(?:0000\d|000\d\d)-of-\d+(?:\.gguf)?$", "", name)
    name = name.replace(".gguf", "")
    name = name.replace("_", "-").replace(" ", "-")
    return name.lower()


def seed_model() -> str | None:
    text = (REPO / "app/database.py").read_text(encoding="utf-8")
    block = re.search(r"_UNIVERSAL_SEED = \{(.*?)\n\}", text, re.S)
    if not block:
        return None
    match = re.search(rf"^\s*{TIER}:\s*\"([^\"]+)\"", block.group(1), re.M)
    return match.group(1) if match else None


def deploy_model(script: str) -> str | None:
    """The model the 16 GB branch downloads, Qwen4 or the Qwen3.6 fallback."""
    text = (REPO / script).read_text(encoding="utf-8")
    qwen4 = re.search(
        rf"elif \(\( VRAM_MB >= {TIER} && RAM_MB >= 30000 \)\);?[^\n]*\n(?:\s*#[^\n]*\n)*\s*download_qwen4_gsq_universal",
        text,
    )
    if qwen4:
        return "Qwen4-35B-A3B-GSQ-RCO-IQ3_XXS"
    block = re.search(
        rf"elif \(\( VRAM_MB >= {TIER} \)\);?[^\n]*\n\s*download_qwen36_universal \"([^\"]+)\"",
        text,
    )
    return block.group(1) if block else None


def tier_row(path: str) -> str | None:
    text = (REPO / path).read_text(encoding="utf-8")
    for line in text.splitlines():
        if (
            line.startswith("|")
            and "VRAM" in line
            and ("16 GB" in line or "16 ГБ" in line)
            and "Qwen" in line
        ):
            return line
    return None


def main() -> int:
    seed = seed_model()
    if not seed:
        print("usage: could not read the 15 000 MB seed from app/database.py", file=sys.stderr)
        return 2
    wanted = normalise(seed)
    findings = []

    for script in ("deploy.sh", "deploy-ru.sh"):
        got = deploy_model(script)
        if not got:
            findings.append(f"{script}: no MODEL in the VRAM_MB >= {TIER} branch")
        elif normalise(got) != wanted:
            findings.append(f"{script}: downloads {got}, the seed runs {seed}")

    for path in ROWS:
        row = tier_row(path)
        if row is None:
            findings.append(f"{path}: no 16 GB VRAM row")
        elif wanted not in normalise(row):
            findings.append(f"{path}: the 16 GB row does not name {seed}")

    for finding in findings:
        print(f"FINDING {finding}")
    print(f"{len(findings)} finding(s); the 16 GB seed is {seed}")
    return 1 if findings else 0


if __name__ == "__main__":
    sys.exit(main())
