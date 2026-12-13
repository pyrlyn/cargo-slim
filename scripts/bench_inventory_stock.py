#!/usr/bin/env python3
"""Tiny offline stock-Cargo fixture for the read-only artifact inventory."""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import tempfile

import artifact_inventory as inventory
import bench_stock as bench


def fixture(pin: str, functions: int) -> dict:
    with tempfile.TemporaryDirectory(prefix="cargo-slim-inventory-stock-") as temp:
        root = Path(temp).resolve()
        cargo, rustc = bench.installed_toolchain(pin, root)
        workspace = root / "workspace"
        bench.create_workspace(workspace, functions)
        target, build = root / "target", root / "build"
        env = bench.clean_environment(root / "cargo-home", target, rustc)
        env["CARGO_BUILD_BUILD_DIR"] = str(build)
        bench.run([str(cargo), "generate-lockfile", "--offline"], cwd=workspace, env=env)
        result = bench.run([str(cargo), "build", "--offline", "--locked", "--message-format=json"],
                           cwd=workspace, env=env)
        units = bench.artifacts(result.stdout)
        binaries = [Path(unit["executable"]) for unit in units if unit.get("executable")]
        if len(binaries) != 1:
            raise RuntimeError("fixture must produce exactly one executable")
        binary = binaries[0]
        actual = bench.run([str(binary)], cwd=workspace, env=env).stdout.strip()
        if actual != str(bench.expected_checksum(functions, bench.OFFSET)):
            raise RuntimeError("fixture checksum mismatch")
        report = inventory.run_inventory(target, build, [binary], 10_000_000, 10_000_000)
        report["fixture"] = {
            "cargo": bench.run([str(cargo), "--version"], cwd=root).stdout.strip(),
            "rustc": bench.run([str(rustc), "--version"], cwd=root).stdout.strip(),
            "functions": functions, "full_debug": True, "incremental": True, "jobs": 1,
            "runtime_checksum_verified": True,
        }
        return report


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--toolchain", required=True, help="already installed native Rust toolchain")
    parser.add_argument("--functions", type=int, choices=range(8, 65), default=16)
    args = parser.parse_args()
    print(json.dumps(fixture(args.toolchain, args.functions), indent=2))


if __name__ == "__main__":
    main()
