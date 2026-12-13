#!/usr/bin/env python3
"""Tiny end-to-end persistent generated-fixture CLI verification."""
from __future__ import annotations
import argparse
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile

CLI = Path(__file__).resolve().with_name("managed_fixture_store.py")


def run(pin: str) -> dict:
    temp = tempfile.TemporaryDirectory(prefix="cargo-slim-fixture-cli-", delete=False)
    with temp as owned:
        # Keep an unsuccessful test's own scratch for diagnosis; do not
        # clean a potentially live interrupted controller's target.
        base = Path(owned).resolve()
        root, cap = base/"fixture", base/"fixture.cap"
        foreign = base/"foreign"
        foreign.mkdir()
        sentinel = foreign/"Cargo.toml"
        sentinel.write_bytes(b"not a fixture or executable project")
        before = {p.name: p.read_bytes() for p in foreign.iterdir()}
        def call(*args, expect=0, env=None):
            result = subprocess.run([sys.executable, str(CLI), *map(str,args)], capture_output=True,
                                    text=True, env=env, timeout=90)
            if result.returncode != expect:
                raise RuntimeError(f"unexpected fixture CLI result {result.returncode}: {result.stdout} {result.stderr}")
            return json.loads(result.stdout)
        refusal = call("init", "--generated-fixture", "--root", foreign, "--capability", base/"foreign.cap",
                       "--toolchain", pin, expect=2)
        init = call("init", "--generated-fixture", "--root", root, "--capability", cap, "--toolchain", pin)
        initial = call("status", "--capability", cap)
        env = {**os.environ, "CARGO_TARGET_DIR": str(foreign), "CARGO_BUILD_BUILD_DIR": str(foreign),
               "CARGO_HOME": str(foreign), "RUSTC_WRAPPER": str(foreign/"not-executable"),
               "RUSTFLAGS": "--invalid-ambient-flag"}
        build = call("build", "--capability", cap, env=env)
        warm = call("build", "--capability", cap, env=env)
        tests = call("test", "--capability", cap, env=env)
        final = call("status", "--capability", cap)
        if not build["compiled"] or warm["compiled"] or not tests["test_passed"]:
            raise RuntimeError("unexpected managed fixture build/test results")
        if ({p.name: p.read_bytes() for p in foreign.iterdir()} != before
                or set(p.name for p in base.iterdir()) != {"fixture", "fixture.cap", "foreign"}):
            raise RuntimeError("foreign workspace or outer fixture directory changed")
        if final["state"] != "READY":
            raise RuntimeError("final fixture state is not verified")
        temp.cleanup()
        return {"scope": "generated fixture only; independent persistent CLI invocations",
                "init": init, "initial_status": initial, "build": build, "warm": warm, "test": tests,
                "final_status": final, "preexisting_workspace_refused": refusal["status"] == "refused",
                "foreign_sentinel_unchanged": True, "outer_fixture_entries_exact": True,
                "ambient_escape_overrides_not_used": True}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--toolchain", required=True)
    args = parser.parse_args()
    print(json.dumps(run(args.toolchain), indent=2))
