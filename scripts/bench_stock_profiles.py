#!/usr/bin/env python3
"""Small stock Cargo full-debug/incremental profile sweep; nothing deployed."""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import platform
import shlex
import shutil
import statistics
import subprocess
import tempfile
import time

import bench_stock as bench

VARIANTS = {
    "baseline": {},
    "split-off": {"split-debuginfo": "off"},
    "split-unpacked": {"split-debuginfo": "unpacked"},
    "split-packed": {"split-debuginfo": "packed"},
    "cgu-1": {"codegen-units": 1},
    "cgu-4": {"codegen-units": 4},
    "prefer-dynamic": {"prefer-dynamic": True},
}


def config(name: str) -> tuple[list[str], dict]:
    args = []
    env = {}
    for key, value in VARIANTS[name].items():
        if key == "prefer-dynamic":
            env["RUSTFLAGS"] = "-C prefer-dynamic"
        else:
            args.extend(("--config", f"profile.dev.{key}={json.dumps(value)}"))
    return args, env


def codegen_flags(stderr: str) -> list[dict]:
    result = []
    for line in stderr.splitlines():
        if "Running `" not in line or "--crate-name " not in line:
            continue
        args = shlex.split(line.split("Running `", 1)[1].rsplit("`", 1)[0])
        crate = args[args.index("--crate-name") + 1]
        flags = {}
        for index, arg in enumerate(args):
            if arg == "-C" and index + 1 < len(args):
                key, sep, value = args[index + 1].partition("=")
                flags[key] = value if sep else True
        # Never publish absolute scratch paths.
        flags = {key: flags[key] for key in ("debuginfo", "split-debuginfo", "codegen-units", "prefer-dynamic")
                 if key in flags} | {"incremental": bool(flags.get("incremental"))}
        result.append({"crate": crate, **flags})
    return result


def check_flags(name: str, flags: list[dict]) -> None:
    if {row["crate"] for row in flags} != {"slim_bench_lib", "slim_bench_app"}:
        raise RuntimeError("unexpected rustc invocations")
    for row in flags:
        if row.get("debuginfo") != "2" or not row["incremental"]:
            raise RuntimeError("loss of full debug/incremental")
        for key, value in VARIANTS[name].items():
            if row.get(key) != (str(value) if isinstance(value, int) and not isinstance(value, bool) else value):
                raise RuntimeError(f"requested {key} flag not observed")


def runtime(binary: Path, workspace: Path, env: dict, expected: int, target_libdir: Path) -> dict:
    result = subprocess.run([str(binary)], cwd=workspace, env=env,
                            capture_output=True, text=True, timeout=30)
    standalone = result.returncode == 0
    if not standalone:
        key = "DYLD_LIBRARY_PATH" if platform.system() == "Darwin" else "LD_LIBRARY_PATH"
        loader = {**env, key: str(target_libdir)}
        result = subprocess.run([str(binary)], cwd=workspace, env=loader,
                                capture_output=True, text=True, timeout=30)
    if result.returncode or result.stdout.strip() != str(expected):
        raise RuntimeError("fixture runtime checksum failed")
    return {"checksum": expected, "runs_without_added_toolchain_loader_path": standalone}


def debug_report(binary: Path, roots: list[Path], cwd: Path) -> dict:
    if platform.system() != "Darwin":
        return {"inspection": "not implemented on this platform"}
    tool = shutil.which("dsymutil")
    dwarfdump = shutil.which("dwarfdump")
    dsym = sorted({p for root in roots for p in root.rglob("*.dSYM") if p.is_dir()})
    report = {"dsym_bundles": len(dsym)}
    if tool:
        out = bench.run([tool, "--dump-debug-map", str(binary)], cwd=cwd).stdout
        report["debug_map_filename_entries"] = out.count("filename:")
    if dwarfdump:
        # Inspect one final binary/dSYM, and report only presence, not
        # debugger equivalence. In unpacked mode dwarf lives in object files.
        # The final executable alone is not expected to contain full DWARF.
        candidates = [p for p in dsym if p.name == binary.name + ".dSYM"]
        code = (candidates[0] if candidates else binary)
        proc = subprocess.run([dwarfdump, "--debug-info", str(code)], cwd=cwd,
                              capture_output=True, text=True, timeout=30)
        report["final_dwarf_inspection_ok"] = proc.returncode == 0
        report["final_dwarf_contains_variable"] = "DW_TAG_variable" in proc.stdout
    return report


def sample(base: Path, name: str, functions: int, cargo: Path, rustc: Path, libdir: Path) -> dict:
    workspace = base / "workspace"
    source = bench.create_workspace(workspace, functions)
    initial = source.read_bytes()
    target, build = base / "target", base / "build"
    env = bench.clean_environment(base / "cargo-home", target, rustc)
    # Normal direct-loading behavior is measured with no inherited library
    # search path disguising a new dynamic dependency.
    for key in ("DYLD_LIBRARY_PATH", "DYLD_FALLBACK_LIBRARY_PATH", "LD_LIBRARY_PATH", "LD_PRELOAD"):
        env.pop(key, None)
    opts, extra = config(name)
    env.update(extra, CARGO_BUILD_BUILD_DIR=str(build))
    bench.run([str(cargo), "generate-lockfile", "--offline"], cwd=workspace, env=env)
    rows = []
    for phase in bench.PHASES:
        if phase == "edit":
            source.write_bytes(bench.library_source(functions, bench.EDIT_OFFSET))
        elif phase == "revert":
            source.write_bytes(initial)
        command = [str(cargo), "build", "--offline", "--locked", "--message-format=json", "-vv", *opts]
        start = time.perf_counter()
        result = bench.run(command, cwd=workspace, env=env)
        elapsed = time.perf_counter() - start
        units = bench.artifacts(result.stdout)
        if {unit["target"]["name"] for unit in units} != {"slim_bench_lib", "slim-bench-app"}:
            raise RuntimeError("unexpected artifact units")
        if any(unit["profile"]["debuginfo"] != 2 for unit in units):
            raise RuntimeError("Cargo profile is not full debug")
        compiled = sum(not unit["fresh"] for unit in units)
        if compiled != (0 if phase == "warm" else 2):
            raise RuntimeError("unexpected stock fixture freshness")
        flags = codegen_flags(result.stderr)
        if phase != "warm":
            check_flags(name, flags)
        exe, = [Path(unit["executable"]) for unit in units if unit.get("executable")]
        expected = bench.expected_checksum(functions, bench.EDIT_OFFSET if phase == "edit" else bench.OFFSET)
        row = {"phase": phase, "wall_s": elapsed, "compiled_units": compiled,
               "flags": flags, "artifact_union": bench.artifact_snapshot([target, build]),
               "complete_incremental": bench.target_snapshot(build / "debug/incremental"),
               "binary_bytes": exe.stat().st_size,
               "runtime": runtime(exe, workspace, env, expected, libdir)}
        if name != "prefer-dynamic" and not row["runtime"]["runs_without_added_toolchain_loader_path"]:
            raise RuntimeError("non-dynamic variant unexpectedly requires a loader path")
        if phase == "revert":
            row["debug_observation"] = debug_report(exe, [target, build], workspace)
        rows.append(row)
    return {"name": name, "phases": rows}


def benchmark(pin: str, repeats: int, functions: int) -> dict:
    with tempfile.TemporaryDirectory(prefix="cargo-slim-profile-sweep-") as temp:
        root = Path(temp)
        cargo, rustc = bench.installed_toolchain(pin, root)
        libdir = Path(bench.run([str(rustc), "--print", "target-libdir"], cwd=root).stdout.strip())
        names = list(VARIANTS)
        if not 1 <= repeats <= 3 or not 8 <= functions <= 64:
            raise ValueError("bounded fixture only")
        start_load = bench.load()
        samples = []
        for repeat in range(repeats):
            order = names if repeat % 2 == 0 else list(reversed(names))
            for name in order:
                with tempfile.TemporaryDirectory(prefix="sample-", dir=root) as scratch:
                    samples.append({"repeat": repeat, **sample(Path(scratch), name, functions, cargo, rustc, libdir)})
        medians = {}
        for name in names:
            medians[name] = {}
            for phase in bench.PHASES:
                rows = [r for s in samples if s["name"] == name for r in s["phases"] if r["phase"] == phase]
                medians[name][phase] = {
                    "wall_s": statistics.median(r["wall_s"] for r in rows),
                    "wall_range_s": [min(r["wall_s"] for r in rows), max(r["wall_s"] for r in rows)],
                    "logical_bytes": statistics.median(r["artifact_union"]["logical_bytes"] for r in rows),
                    "allocated_bytes": statistics.median(r["artifact_union"]["allocated_bytes"] for r in rows),
                    "incremental_bytes": statistics.median(r["complete_incremental"]["logical_bytes"] for r in rows),
                }
        return {"scope": "small two-crate dependency-free stock workspace, active artifact union only, not real app",
                "platform": platform.system(), "cargo": bench.run([str(cargo), "--version"], cwd=root).stdout.strip(),
                "rustc": bench.run([str(rustc), "--version", "--verbose"], cwd=root).stdout.strip(),
                "configuration": {"repeats": repeats, "functions": functions, "jobs": 1,
                                  "full_debug": True, "incremental": True, "offline": True,
                                  "start_load": start_load, "end_load": bench.load()},
                "variants": VARIANTS, "medians": medians, "samples": samples}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--toolchain", required=True)
    parser.add_argument("--repeats", type=int, choices=(1, 2, 3), default=2)
    parser.add_argument("--functions", type=int, choices=range(8, 65), default=32)
    args = parser.parse_args()
    print(json.dumps(benchmark(args.toolchain, args.repeats, args.functions), indent=2))
