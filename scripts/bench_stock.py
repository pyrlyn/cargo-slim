#!/usr/bin/env python3
"""Bounded stock Cargo debug/incremental benchmark on a dependency-free workspace.

All writes are to a newly created temporary directory. No user source, Cargo
configuration, cache or target directories are modified. The benchmark reports
snapshot bytes, not peak disk use, and is a small fixture, not a real-app result.
"""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import platform
import shutil
import stat
import statistics
import subprocess
import sys
import tempfile
import time

import probe_incremental

WRAPPER = Path(__file__).resolve().with_name("cargo_slim.py")
MODES = ("inherit", "full", "off", "line-tables-only")
PHASES = ("clean", "warm", "edit", "revert")
SEED = 17
OFFSET = 3
EDIT_OFFSET = 5
MASK = (1 << 64) - 1


def expected_checksum(functions: int, offset: int) -> int:
    value = SEED
    for i in range(functions):
        value = (value * 31 + offset + i) & MASK
    return value


def library_source(functions: int, offset: int) -> bytes:
    lines = [f"const OFFSET: u64 = {offset};", ""]
    for i in range(functions):
        lines.extend([
            "#[inline(never)]",
            f"fn step_{i}(seed: u64) -> u64 {{",
            f"    seed.wrapping_mul(31).wrapping_add(OFFSET + {i})",
            "}", "",
        ])
    lines.extend(["pub fn checksum(seed: u64) -> u64 {", "    let mut value = seed;"])
    lines.extend(f"    value = step_{i}(value);" for i in range(functions))
    lines.extend(["    value", "}", ""])
    return "\n".join(lines).encode("ascii")


def create_workspace(root: Path, functions: int) -> Path:
    """Generate a fixed, two-member, no-registry fixture; return the edited file."""
    for member in ("lib", "app"):
        (root / member / "src").mkdir(parents=True)
    (root / "Cargo.toml").write_text(
        '[workspace]\nmembers = ["lib", "app"]\nresolver = "2"\n'
        '[profile.dev]\ndebug = 2\nincremental = true\n',
        encoding="utf-8",
    )
    (root / "lib" / "Cargo.toml").write_text(
        '[package]\nname = "slim_bench_lib"\nversion = "0.1.0"\nedition = "2021"\n',
        encoding="utf-8",
    )
    (root / "app" / "Cargo.toml").write_text(
        '[package]\nname = "slim-bench-app"\nversion = "0.1.0"\nedition = "2021"\n'
        '[dependencies]\nslim_bench_lib = { path = "../lib" }\n',
        encoding="utf-8",
    )
    (root / "app" / "src" / "main.rs").write_text(
        f'fn main() {{ println!("{{}}", slim_bench_lib::checksum({SEED})); }}\n',
        encoding="utf-8",
    )
    source = root / "lib" / "src" / "lib.rs"
    source.write_bytes(library_source(functions, OFFSET))
    return source


def artifact_snapshot(roots: list[Path], *, allow_disappearing: bool = False) -> dict:
    seen: set[tuple[int, int]] = set()
    logical = 0
    allocated: int | None = 0
    vanished = 0
    for root in roots:
        for directory, dirs, names in os.walk(root, followlinks=False):
            dirs[:] = [name for name in dirs if not (Path(directory) / name).is_symlink()]
            for name in names:
                try:
                    info = (Path(directory) / name).lstat()
                except FileNotFoundError:
                    if not allow_disappearing:
                        raise
                    # A compiler can unlink/rename an entry during a sampled
                    # walk. It is gone at lstat time; count the observation,
                    # but keep strict quiescent snapshots strict.
                    vanished += 1
                    continue
                if not stat.S_ISREG(info.st_mode):
                    continue
                identity = (info.st_dev, info.st_ino)
                if identity in seen:
                    continue
                seen.add(identity)
                logical += info.st_size
                if allocated is not None:
                    allocated = allocated + info.st_blocks * 512 if hasattr(info, "st_blocks") else None
    result = {
        "logical_bytes": logical, "allocated_bytes": allocated, "unique_regular_files": len(seen),
    }
    if allow_disappearing:
        result["vanished_paths_observed"] = vanished
    return result


def target_snapshot(root: Path) -> dict:
    return artifact_snapshot([root])


def incremental_snapshot(root: Path) -> dict:
    files = probe_incremental.inventory(root) if root.is_dir() else []
    return {
        "logical_bytes": sum(info.st_size for _, info in files),
        "files": len(files),
    }


def artifacts(output: str) -> list[dict]:
    return [message for line in output.splitlines() if line.startswith("{")
            if (message := json.loads(line)).get("reason") == "compiler-artifact"]


def rotate_modes(repeat: int) -> tuple[str, ...]:
    index = repeat % len(MODES)
    return MODES[index:] + MODES[:index]


def clean_environment(cargo_home: Path, target: Path, rustc: Path) -> dict:
    env = {key: value for key, value in os.environ.items()
           if not key.startswith(("CARGO_", "RUSTC_"))
           and key not in {"RUSTFLAGS", "RUSTDOCFLAGS", "RUSTC", "RUSTDOC", "RUSTUP_TOOLCHAIN"}}
    env.update({
        "CARGO_HOME": str(cargo_home), "CARGO_TARGET_DIR": str(target),
        "CARGO_INCREMENTAL": "1", "CARGO_BUILD_JOBS": "1",
        "CARGO_NET_OFFLINE": "true", "RUSTC": str(rustc),
    })
    return env


def run(command: list[str], *, cwd: Path, env: dict | None = None) -> subprocess.CompletedProcess:
    result = subprocess.run(command, cwd=cwd, env=env, capture_output=True, text=True, timeout=60)
    if result.returncode:
        raise RuntimeError(f"command failed ({result.returncode}): {command}\n{result.stdout}\n{result.stderr}")
    return result


def installed_toolchain(pin: str, cwd: Path) -> tuple[Path, Path]:
    """Resolve real installed Cargo/rustc binaries, never invoke an auto-install."""
    rustup = shutil.which("rustup")
    if not rustup:
        raise RuntimeError("rustup is required to select an installed toolchain; no toolchain is installed by this script")
    installed = run([rustup, "toolchain", "list"], cwd=cwd).stdout.splitlines()
    names = [line.split()[0] for line in installed if line.split()]
    matches = [name for name in names if name == pin or name.startswith(pin + "-")]
    if pin in matches:
        selected = pin
    elif len(matches) == 1:
        selected = matches[0]
    else:
        raise RuntimeError(f"select one already installed toolchain, got {matches!r} for {pin!r}")
    programs = [Path(run([rustup, "which", "--toolchain", selected, program], cwd=cwd).stdout.strip())
                for program in ("cargo", "rustc")]
    if not all(program.is_file() for program in programs):
        raise RuntimeError("installed Cargo/rustc binaries not found")
    return programs[0], programs[1]


def sample(base: Path, mode: str, functions: int, cargo: Path, rustc: Path, do_probe: bool,
           separate_build_dir: bool = False) -> dict:
    workspace = base / "workspace"
    source = create_workspace(workspace, functions)
    initial = source.read_bytes()
    target = base / "target"
    env = clean_environment(base / "cargo-home", target, rustc)
    build = base / "build" if separate_build_dir else target
    if separate_build_dir:
        env["CARGO_BUILD_BUILD_DIR"] = str(build)
    incremental = build / "debug" / "incremental"
    roots = [target, build] if separate_build_dir else [target]
    run([str(cargo), "generate-lockfile", "--offline"], cwd=workspace, env=env)
    rows = []
    for phase in PHASES:
        if phase == "edit":
            source.write_bytes(library_source(functions, EDIT_OFFSET))
        elif phase == "revert":
            source.write_bytes(initial)
            if source.read_bytes() != initial:
                raise RuntimeError("revert is not byte exact")
        expected = expected_checksum(functions, EDIT_OFFSET if phase == "edit" else OFFSET)
        command = [
            sys.executable, str(WRAPPER), "--cargo", str(cargo), "--debug", mode, "--",
            "build", "--offline", "--locked", "--message-format=json",
        ]
        start = time.perf_counter()
        result = run(command, cwd=workspace, env=env)
        wall = time.perf_counter() - start
        units = artifacts(result.stdout)
        if {unit["target"]["name"] for unit in units} != {"slim_bench_lib", "slim-bench-app"}:
            raise RuntimeError(f"unexpected Cargo artifacts in {phase}")
        if phase == "warm" and not all(unit["fresh"] for unit in units):
            raise RuntimeError("warm build unexpectedly compiled a fixture unit")
        if phase != "warm" and not any(not unit["fresh"] for unit in units):
            raise RuntimeError(f"stock Cargo unexpectedly reused everything in {phase}")
        executables = [Path(unit["executable"]) for unit in units if unit.get("executable")]
        if len(executables) != 1:
            raise RuntimeError(f"expected exactly one binary, got {executables}")
        output = run([str(executables[0])], cwd=workspace, env=env).stdout.strip()
        if output != str(expected):
            raise RuntimeError(f"wrong checksum in {mode}/{phase}: {output}, expected {expected}")
        if not incremental.is_dir():
            raise RuntimeError("Cargo did not create the expected incremental directory")
        directory_sizes = {"target": target_snapshot(target), "build": target_snapshot(build)}
        union_size = artifact_snapshot(roots)
        rows.append({
            "phase": phase, "wall_s": wall, "checksum": expected,
            "compiled_units": sum(not unit["fresh"] for unit in units),
            "fresh_units": sum(unit["fresh"] for unit in units),
            # Legacy field name: total files across *both* roots, deduplicating
            # hardlinks that cross from the build-dir to the target-dir.
            "target": union_size,
            "artifact_union": union_size,
            "artifact_dirs": directory_sizes,
            "incremental_bin": incremental_snapshot(incremental),
        })
    report = {"mode": mode, "phases": rows}
    if do_probe:
        result = probe_incremental.probe(incremental, ["gzip-5", "xz-1"])
        # Aggregate only; avoid fixture-specific temporary paths in published reports.
        report["stock_incremental_probe_after_revert"] = [
            {"codec": row["codec"], "by_kind": row["by_kind"]} for row in result["results"]
        ]
    return report


def summarize(samples: list[dict]) -> list[dict]:
    medians = []
    for mode in MODES:
        matching = [row for row in samples if row["mode"] == mode]
        for phase in PHASES:
            rows = [next(row for row in item["phases"] if row["phase"] == phase) for item in matching]
            allocated = [row["target"]["allocated_bytes"] for row in rows]
            times = [row["wall_s"] for row in rows]
            medians.append({
                "mode": mode, "phase": phase, "median_wall_s": statistics.median(times),
                "min_wall_s": min(times), "max_wall_s": max(times),
                "median_logical_bytes": statistics.median(row["target"]["logical_bytes"] for row in rows),
                "median_allocated_bytes": statistics.median(allocated) if None not in allocated else None,
                "median_incremental_bin_bytes": statistics.median(row["incremental_bin"]["logical_bytes"] for row in rows),
                "median_compiled_units": statistics.median(row["compiled_units"] for row in rows),
            })
    return medians


def load() -> list[float] | None:
    return list(os.getloadavg()) if hasattr(os, "getloadavg") else None


def benchmark(pin: str, repeats: int, functions: int, separate_build_dir: bool = False) -> dict:
    with tempfile.TemporaryDirectory(prefix="cargo-slim-stock-bench-") as temp:
        base = Path(temp)
        cargo, rustc = installed_toolchain(pin, base)
        cargo_version = run([str(cargo), "--version"], cwd=base).stdout.strip()
        rustc_version = run([str(rustc), "--version", "--verbose"], cwd=base).stdout.strip()
        start_load = load()
        samples = []
        for repeat in range(repeats):
            # Rotate mode order to moderate first-run/cache-order effects.
            for index, mode in enumerate(rotate_modes(repeat)):
                print(f"repeat {repeat + 1}/{repeats}: {mode}", file=sys.stderr, flush=True)
                # A bounded scratch workspace per measurement, removed only by
                # this TemporaryDirectory context; path lengths remain constant.
                with tempfile.TemporaryDirectory(prefix=f"r{repeat:02d}m{index:02d}-", dir=base) as scratch:
                    item = sample(Path(scratch), mode, functions, cargo, rustc, repeat == 0 and mode == "full",
                                  separate_build_dir)
                    samples.append({"repeat": repeat + 1, **item})
        return {
            "scope": "dependency-free two-member stock Cargo workspace; not real-app or peak disk measurements",
            "platform": {"system": platform.system(), "release": platform.release(),
                         "machine": platform.machine(), "logical_cpus": os.cpu_count()},
            "toolchain": {"cargo": cargo_version, "rustc": rustc_version},
            "configuration": {"repeats": repeats, "functions": functions, "jobs": 1,
                              "incremental": True, "inherit_debug": 2,
                              "offline": True, "locked": True, "separate_build_dir": separate_build_dir,
                              "phases": list(PHASES), "mode_order": "rotated",
                              "start_load": start_load, "end_load": load()},
            "medians": summarize(samples),
            "samples": samples,
        }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--toolchain", required=True, help="already installed Rust toolchain, e.g. 1.100.0")
    parser.add_argument("--repeats", type=int, choices=range(1, 11), default=3)
    parser.add_argument("--functions", type=int, choices=range(8, 257), default=64)
    parser.add_argument("--separate-build-dir", action="store_true",
                        help="set separate stock Cargo build-dir and count both artifact directories")
    args = parser.parse_args()
    print(json.dumps(benchmark(args.toolchain, args.repeats, args.functions, args.separate_build_dir), indent=2))


if __name__ == "__main__":
    main()
