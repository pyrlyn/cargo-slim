#!/usr/bin/env python3
"""Generate .github/workflows/ci.yml and ci-command.yml from ci/github.cue.

Usage:
    python3 ci/generate.py           write the workflows
    python3 ci/generate.py --check   fail when a checked-in workflow is stale
"""

import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SOURCE = ROOT / "ci" / "github.cue"
WORKFLOWS = ROOT / ".github" / "workflows"
# CUE expression -> generated file
TARGETS = {"workflow": WORKFLOWS / "ci.yml", "command": WORKFLOWS / "ci-command.yml"}
HEADER = "# Generated from ci/github.cue by ci/generate.py. Do not edit.\n"


def render(expression: str) -> str:
    result = subprocess.run(
        ["cue", "export", str(SOURCE), "-e", expression, "--out", "yaml"],
        check=True,
        capture_output=True,
        text=True,
        cwd=ROOT,
    )
    return HEADER + result.stdout


def main() -> int:
    status = 0
    for expression, target in TARGETS.items():
        rendered = render(expression)
        if "--check" not in sys.argv[1:]:
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(rendered)
            print(f"wrote {target.relative_to(ROOT)}")
        elif not target.exists() or target.read_text() != rendered:
            print(f"{target.name} is stale; run: python3 ci/generate.py", file=sys.stderr)
            status = 1
        else:
            print(f"{target.name} is current")
    return status


if __name__ == "__main__":
    sys.exit(main())
