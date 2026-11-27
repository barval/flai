# check_env_defaults.py
"""Numeric defaults in ``app/config.py`` and ``.env.example`` must agree.

A release that changes a timeout or a limit changes it in one place and forgets
the other, and the template then teaches a fresh installation a value the code no
longer uses. Measured: the voice isolation timeout was raised to 7200 s in the
code and in the deployment, while the configuration guide still taught 1800 s.

Only numeric defaults are compared: URLs, tokens and empty values are deployment
choices, and the template intentionally differs there.
"""

from __future__ import annotations

import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[4]

GETENV = re.compile(r'os\.getenv\(\s*"([A-Z0-9_]+)"\s*,\s*"(-?\d+(?:\.\d+)?)"\s*\)')
EXAMPLE = re.compile(r"^#?\s*([A-Z0-9_]+)=(-?\d+(?:\.\d+)?)\s*$", re.MULTILINE)


def main() -> int:
    config = ROOT / "app" / "config.py"
    example = ROOT / ".env.example"
    if not config.exists() or not example.exists():
        print(f"not a repository root: {ROOT}", file=sys.stderr)
        return 2

    code = {key: value for key, value in GETENV.findall(config.read_text(encoding="utf-8"))}
    template = {key: value for key, value in EXAMPLE.findall(example.read_text(encoding="utf-8"))}

    findings = []
    for key, value in sorted(code.items()):
        if key not in template:
            continue
        if float(template[key]) != float(value):
            findings.append(f"MISMATCH  {key}: code default {value}, .env.example {template[key]}")

    for finding in findings:
        print(finding)
    print(f"\n{len(findings)} finding(s); {len(code)} numeric default(s), {len(template)} numeric key(s) in the template")
    return 1 if findings else 0


if __name__ == "__main__":
    sys.exit(main())
