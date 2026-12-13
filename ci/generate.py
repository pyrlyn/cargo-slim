#!/usr/bin/env python3
"""Generate .github/workflows/ci.yml from ci/github.cue.

Usage:
    python3 ci/generate.py           write the workflow
    python3 ci/generate.py --check   fail when the checked-in workflow is stale
"""

import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SOURCE = ROOT / "ci" / "github.cue"
TARGET = ROOT / ".github" / "workflows" / "ci.yml"
HEADER = "# Generated from ci/github.cue by ci/generate.py. Do not edit.\n"


def render() -> str:
    result = subprocess.run(
        ["cue", "export", str(SOURCE), "-e", "workflow", "--out", "yaml"],
        check=True,
        capture_output=True,
        text=True,
        cwd=ROOT,
    )
    return HEADER + result.stdout


def main() -> int:
    rendered = render()
    if "--check" in sys.argv[1:]:
        if not TARGET.exists() or TARGET.read_text() != rendered:
            print("ci.yml is stale; run: python3 ci/generate.py", file=sys.stderr)
            return 1
        print("ci.yml is current")
        return 0
    TARGET.parent.mkdir(parents=True, exist_ok=True)
    TARGET.write_text(rendered)
    print(f"wrote {TARGET.relative_to(ROOT)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
