#!/usr/bin/env python3
"""Target growth over repeated edit, recompile and run cycles of one test binary.

Two seeded fixtures hold 20 or 50 generated unit tests in one library crate, so
every test is linked into one test binary. Each cycle changes one small value
in a randomly chosen test body, recompiles with ``cargo test --no-run`` and runs
the resulting test binary once. After every cycle the script records the
target directory, the D2 generation store (hard links counted once across both
roots), the test binary and a per-subdirectory breakdown.

Arms: ``d2`` is the documented winner (patched nightly D2 Cargo with the store
on, ``incremental = false``, ``debug = 0``); ``stock`` is the same toolchain's
unmodified Cargo with the same profile. All writes go to a newly created
scratch directory given with ``--scratch``; nothing is deleted.
"""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import platform
import random
import stat
import subprocess
import sys
import time

import bench_stock as bench

DEFAULT_TOOLCHAIN = "nightly-2026-11-24"
DEFAULT_ITERATIONS = 100
DEFAULT_SEED = 20261216
TEST_COUNTS = (20, 50)
ARMS = ("d2", "stock")
THRESHOLD_LOW_PERCENT = 10.0
THRESHOLD_HIGH_PERCENT = 20.0
PERCENT = 100.0
SUMMARY_ITERATIONS = (1, 10, 25, 50, 100)
BREAKDOWN_DEPTH = 3
LIBRARY_FUNCTIONS = 48
VALUE_MIN = 1_000
VALUE_MAX = 9_999_999
SEED_MIN = 1
SEED_MAX = 1_000_000
MASK = (1 << 64) - 1
MIX_MULTIPLIER = 31
COMMAND_TIMEOUT_SECONDS = 600
CRATE_NAME = "growth_fixture"
FIRST_ITERATION = 1


def mix(seed: int, value: int) -> int:
    return (seed * MIX_MULTIPLIER + value) & MASK


def library_source() -> str:
    lines = ["// Shared helpers: give the single test binary a non-trivial body.", ""]
    for i in range(LIBRARY_FUNCTIONS):
        lines.extend([
            "#[inline(never)]",
            f"pub fn helper_{i}(seed: u64) -> u64 {{",
            f"    seed.rotate_left({i % MIX_MULTIPLIER + 1}).wrapping_mul({MIX_MULTIPLIER}).wrapping_add({i})",
            "}",
            "",
        ])
    lines.extend(["pub fn fold(seed: u64) -> u64 {", "    let mut value = seed;"])
    lines.extend(f"    value = helper_{i}(value);" for i in range(LIBRARY_FUNCTIONS))
    lines.extend(["    value", "}", ""])
    return "\n".join(lines)


def generate_tests(count: int, seed: int) -> list[dict]:
    rng = random.Random(seed * MIX_MULTIPLIER + count)
    return [
        {"index": i, "seed": rng.randint(SEED_MIN, SEED_MAX), "value": rng.randint(VALUE_MIN, VALUE_MAX)}
        for i in range(count)
    ]


def edit_plan(tests: list[dict], iterations: int, seed: int) -> list[dict]:
    """One edit per iteration after the first: a random test gets a new value."""
    rng = random.Random(seed + len(tests))
    plan = []
    for iteration in range(FIRST_ITERATION + 1, iterations + 1):
        index = rng.randrange(len(tests))
        value = rng.randint(VALUE_MIN, VALUE_MAX)
        while value == tests[index]["value"]:
            value = rng.randint(VALUE_MIN, VALUE_MAX)
        tests[index]["value"] = value
        plan.append({"iteration": iteration, "test": index, "value": value})
    return plan


def render_source(tests: list[dict]) -> str:
    lines = [library_source(), "#[cfg(test)]", "mod generated_tests {", "    use super::*;", ""]
    for test in tests:
        expected = mix(test["seed"], test["value"])
        lines.extend([
            "    #[test]",
            f"    fn generated_{test['index']:03d}() {{",
            f"        let value: u64 = {test['value']};",
            f"        assert_eq!({test['seed']}u64.wrapping_mul({MIX_MULTIPLIER}).wrapping_add(value), {expected});",
            "        assert_ne!(fold(value), fold(value.wrapping_add(1)));",
            "    }",
            "",
        ])
    lines.extend(["}", ""])
    return "\n".join(lines)


def create_workspace(root: Path, tests: list[dict]) -> Path:
    (root / "src").mkdir(parents=True)
    (root / "Cargo.toml").write_text(
        f'[package]\nname = "{CRATE_NAME}"\nversion = "0.1.0"\nedition = "2021"\n\n'
        "[profile.dev]\nincremental = false\ndebug = 0\n",
        encoding="utf-8",
    )
    source = root / "src" / "lib.rs"
    source.write_text(render_source(tests), encoding="utf-8")
    return source


def walk_files(root: Path):
    if not root.is_dir():
        return
    for directory, dirs, names in os.walk(root, followlinks=False):
        dirs[:] = [name for name in dirs if not (Path(directory) / name).is_symlink()]
        for name in names:
            path = Path(directory) / name
            info = path.lstat()
            if stat.S_ISREG(info.st_mode):
                yield path, info


def bucket(path: Path, root: Path, label: str) -> str:
    parts = path.relative_to(root).parts[:-1]
    return "/".join((label, *parts[:BREAKDOWN_DEPTH]))


def measure(target: Path, store: Path | None) -> dict:
    """Logical bytes with every inode counted once across target and store."""
    seen: set[tuple[int, int]] = set()
    totals = {"target_bytes": 0, "store_unique_bytes": 0, "allocated_bytes": 0}
    breakdown: dict[str, int] = {}
    roots = [(target, "target")] + ([(store, "store")] if store else [])
    for root, label in roots:
        for path, info in walk_files(root):
            identity = (info.st_dev, info.st_ino)
            if identity in seen:
                continue
            seen.add(identity)
            key = "target_bytes" if label == "target" else "store_unique_bytes"
            totals[key] += info.st_size
            totals["allocated_bytes"] += info.st_blocks * 512
            name = bucket(path, root, label)
            breakdown[name] = breakdown.get(name, 0) + info.st_size
    totals["total_bytes"] = totals["target_bytes"] + totals["store_unique_bytes"]
    totals["unique_files"] = len(seen)
    totals["breakdown"] = dict(sorted(breakdown.items()))
    return totals


def environment(cargo_home: Path, target: Path, rustc: Path, store: Path | None) -> dict:
    env = bench.clean_environment(cargo_home, target, rustc)
    env["CARGO_INCREMENTAL"] = "0"
    env["CARGO_PROFILE_DEV_DEBUG"] = "0"
    env.pop("CARGO_SLIM_D", None)
    env.pop("CARGO_SLIM_D_STORE", None)
    if store is not None:
        env.update(CARGO_SLIM_D="1", CARGO_SLIM_D_STORE=str(store))
    return env


def run(command: list[str], cwd: Path, env: dict) -> subprocess.CompletedProcess:
    result = subprocess.run(command, cwd=cwd, env=env, capture_output=True, text=True,
                            timeout=COMMAND_TIMEOUT_SECONDS)
    if result.returncode:
        raise RuntimeError(f"command failed ({result.returncode}): {command}\n{result.stdout}\n{result.stderr}")
    return result


def test_binary(messages: str) -> Path:
    found = [
        Path(message["executable"]) for message in bench.artifacts(messages)
        if message["profile"]["test"] and message.get("executable")
    ]
    if len(found) != 1:
        raise RuntimeError(f"expected exactly one test binary, got {found}")
    return found[0]


def cycle(workspace: Path, cargo: Path, env: dict, target: Path, store: Path | None,
          iteration: int, edit: dict | None) -> dict:
    command = [str(cargo), "test", "--no-run", "--lib", "--offline", "--message-format=json"]
    start = time.perf_counter()
    built = run(command, workspace, env)
    compiled_at = time.perf_counter()
    binary = test_binary(built.stdout)
    executed = run([str(binary)], workspace, env)
    finished = time.perf_counter()
    passed = next((line for line in executed.stdout.splitlines() if line.startswith("test result:")), "")
    if "ok." not in passed:
        raise RuntimeError(f"test binary did not pass: {executed.stdout}")
    units = bench.artifacts(built.stdout)
    return {
        "iteration": iteration,
        "edit": edit,
        "compile_seconds": round(compiled_at - start, 4),
        "run_seconds": round(finished - compiled_at, 4),
        "recompiled_units": sum(not unit["fresh"] for unit in units),
        "binary_bytes": binary.stat().st_size,
        "test_result": passed,
        **measure(target, store),
    }


def growth_percent(first: int, last: int) -> float:
    return round((last / first - 1) * PERCENT, 2) if first else 0.0


def summarize(rows: list[dict]) -> dict:
    first = rows[0]
    last = rows[-1]
    totals = [row["total_bytes"] for row in rows]
    binaries = [row["binary_bytes"] for row in rows]
    growth = growth_percent(first["total_bytes"], last["total_bytes"])
    peak_growth = growth_percent(first["total_bytes"], max(totals))
    if growth > THRESHOLD_HIGH_PERCENT:
        verdict = "exceeded"
    elif growth > THRESHOLD_LOW_PERCENT:
        verdict = "within 10-20% band"
    else:
        verdict = "held"
    changed = {}
    for key in set(first["breakdown"]) | set(last["breakdown"]):
        delta = last["breakdown"].get(key, 0) - first["breakdown"].get(key, 0)
        if delta:
            changed[key] = delta
    return {
        "iterations": len(rows),
        "first_total_bytes": first["total_bytes"],
        "last_total_bytes": last["total_bytes"],
        "min_total_bytes": min(totals),
        "max_total_bytes": max(totals),
        "growth_percent": growth,
        "peak_growth_percent": peak_growth,
        "binary_growth_percent": growth_percent(first["binary_bytes"], last["binary_bytes"]),
        "first_binary_bytes": first["binary_bytes"],
        "last_binary_bytes": last["binary_bytes"],
        "min_binary_bytes": min(binaries),
        "max_binary_bytes": max(binaries),
        "verdict": verdict,
        "breakdown_delta_bytes": dict(sorted(changed.items(), key=lambda item: -abs(item[1]))),
        "checkpoints": {
            str(n): {k: rows[n - 1][k] for k in ("target_bytes", "store_unique_bytes", "total_bytes",
                                                "allocated_bytes", "binary_bytes")}
            for n in SUMMARY_ITERATIONS if n <= len(rows)
        },
    }


def run_arm(base: Path, arm: str, count: int, iterations: int, seed: int,
            cargos: dict[str, Path], rustc: Path) -> dict:
    tests = generate_tests(count, seed)
    plan = edit_plan([dict(test) for test in tests], iterations, seed)
    workspace = base / "workspace"
    source = create_workspace(workspace, tests)
    target = base / "target"
    store = base / "store" if arm == "d2" else None
    env = environment(base / "cargo-home", target, rustc, store)
    run([str(cargos[arm]), "generate-lockfile", "--offline"], workspace, env)
    rows = [cycle(workspace, cargos[arm], env, target, store, FIRST_ITERATION, None)]
    edits = {edit["iteration"]: edit for edit in plan}
    current = {test["index"]: test for test in tests}
    print(f"{arm} tests={count} iteration 1/{iterations}: "
          f"total={rows[-1]['total_bytes']} binary={rows[-1]['binary_bytes']}", file=sys.stderr, flush=True)
    for iteration in range(FIRST_ITERATION + 1, iterations + 1):
        edit = edits[iteration]
        current[edit["test"]]["value"] = edit["value"]
        source.write_text(render_source(list(current.values())), encoding="utf-8")
        rows.append(cycle(workspace, cargos[arm], env, target, store, iteration, edit))
        print(f"{arm} tests={count} iteration {iteration}/{iterations}: "
              f"total={rows[-1]['total_bytes']} binary={rows[-1]['binary_bytes']}",
              file=sys.stderr, flush=True)
    return {"arm": arm, "tests": count, "edit_plan": plan, "summary": summarize(rows), "rows": rows}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--scratch", type=Path, required=True,
                        help="new directory for generated fixtures, targets and stores")
    parser.add_argument("--patched-cargo", type=Path, help="patched D2 Cargo binary (required for the d2 arm)")
    parser.add_argument("--toolchain", default=DEFAULT_TOOLCHAIN, help="already installed toolchain")
    parser.add_argument("--iterations", type=int, default=DEFAULT_ITERATIONS)
    parser.add_argument("--seed", type=int, default=DEFAULT_SEED)
    parser.add_argument("--tests", type=int, choices=TEST_COUNTS, action="append")
    parser.add_argument("--arm", choices=ARMS, action="append")
    parser.add_argument("--output", type=Path, help="write JSON here instead of stdout")
    args = parser.parse_args()
    arms = args.arm or list(ARMS)
    counts = args.tests or list(TEST_COUNTS)
    if "d2" in arms and not args.patched_cargo:
        parser.error("--patched-cargo is required for the d2 arm")
    scratch = args.scratch.resolve()
    scratch.mkdir(parents=True, exist_ok=False)
    stock_cargo, rustc = bench.installed_toolchain(args.toolchain, scratch)
    cargos = {"stock": stock_cargo, "d2": args.patched_cargo.resolve() if args.patched_cargo else None}
    results = []
    for count in counts:
        for arm in arms:
            base = scratch / f"{arm}-{count}"
            base.mkdir()
            results.append(run_arm(base, arm, count, args.iterations, args.seed, cargos, rustc))
    report = {
        "scope": "one dependency-free crate whose unit tests link into one test binary; "
                 "each cycle edits one test value, recompiles with cargo test --no-run and runs the binary",
        "platform": {"system": platform.system(), "release": platform.release(),
                     "machine": platform.machine(), "logical_cpus": os.cpu_count()},
        "toolchain": {
            "cargo": bench.run([str(stock_cargo), "--version"], cwd=scratch).stdout.strip(),
            "rustc": bench.run([str(rustc), "--version"], cwd=scratch).stdout.strip(),
            "patched_cargo": bench.run([str(cargos["d2"]), "--version"], cwd=scratch).stdout.strip()
            if cargos["d2"] else None,
        },
        "configuration": {"iterations": args.iterations, "seed": args.seed, "tests": counts, "arms": arms,
                          "profile": {"incremental": False, "debug": 0},
                          "threshold_percent": [THRESHOLD_LOW_PERCENT, THRESHOLD_HIGH_PERCENT]},
        "results": results,
    }
    text = json.dumps(report, indent=2) + "\n"
    if args.output:
        args.output.write_text(text, encoding="utf-8")
    else:
        print(text)


if __name__ == "__main__":
    main()
