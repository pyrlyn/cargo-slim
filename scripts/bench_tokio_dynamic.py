#!/usr/bin/env python3
"""Paired native stock Tokio active-size/runtime experiment, macOS only.

No config/target mutation outside generated scratch. The dynamic variant
requires explicit loader handling; not a default or deployable-size claim.
"""
from __future__ import annotations

import argparse
from contextlib import ExitStack
import json
import os
from pathlib import Path
import platform
import re
import subprocess
import tempfile

import bench_stock as bench
import bench_tokio_stock as tokio
from bench_tokio_lifecycle import check_libtest

MODES = ("baseline", "prefer-dynamic")
DEPENDENCY = re.compile(r"^\s*(.+?)\s+\(compatibility version ")


def dylib_names(output: str) -> list[str]:
    return [m.group(1) for line in output.splitlines() if (m := DEPENDENCY.match(line))]


def linkage(executables: dict[str, Path], base: Path, libdir: Path) -> dict:
    """Read direct/recursive toolchain dependencies, never resolve arbitrary paths."""
    pending = list(executables.values())
    visited = set()
    toolchain = {}
    system = set()
    unresolved = set()
    direct = {}
    while pending:
        path = pending.pop()
        if path in visited:
            continue
        visited.add(path)
        if len(visited) > 32:
            raise RuntimeError("dependency inventory bound exceeded")
        names = dylib_names(bench.run(["otool", "-L", str(path)], cwd=base).stdout)
        if path in executables.values():
            direct[path.name] = names
        for name in names:
            # Apple's system libraries are not charged per generation.
            if name.startswith(("/usr/lib/", "/System/Library/")):
                system.add(name)
                continue
            if name.startswith("@rpath/") and Path(name).name == name.removeprefix("@rpath/"):
                candidate = libdir / Path(name).name
                if candidate.is_file() and candidate.resolve().parent == libdir.resolve():
                    toolchain[candidate.name] = candidate.stat().st_size
                    pending.append(candidate)
                    continue
            # Redact unknown absolute local paths from published report.
            unresolved.add(Path(name).name)
    # Direct records only retain basename for unknown absolute paths.
    direct = {key: [name if name.startswith("@") or name.startswith(("/usr/lib/", "/System/Library/"))
                    else Path(name).name for name in names] for key, names in direct.items()}
    return {"direct": direct, "toolchain_dylibs": toolchain,
            "toolchain_dylib_logical_bytes": sum(toolchain.values()),
            "system_dependency_count": len(system), "unresolved_non_system": sorted(unresolved),
            "complete_non_system_inventory": not unresolved}


def should_probe_direct(mode: str, phase: str, test: str) -> bool:
    # A known failed dynamic loader can abort and generate OS crash reports.
    # Probe one representative clean executable only, then use explicit
    # runtime loader handling for all dynamic tests; don't repeat failures.
    return mode == "baseline" or (phase == "clean" and test == "sync_mutex")


def direct_probe(executable: Path, base: Path, env: dict) -> dict:
    # Listing tests probes the dynamic loader with practically no runtime
    # work; actual tests run separately with the explicit loader if necessary.
    result = subprocess.run([str(executable), "--list"], cwd=base / "workspace",
                            env=env, capture_output=True, text=True, timeout=30)
    return {"returncode": result.returncode, "direct_test_list_ok": result.returncode == 0}


def run_mode(mode: str, source: Path, lockfile: Path, registry: Path, pin: str, budget: int,
             jobs: int, checkpoint=None) -> dict:
    if mode not in MODES:
        raise ValueError("unknown mode")
    with tempfile.TemporaryDirectory(prefix="cargo-slim-tokio-dynamic-") as temp:
        base = Path(temp).resolve()
        cargo, rustc = bench.installed_toolchain(pin, base)
        libdir = Path(bench.run([str(rustc), "--print", "target-libdir"], cwd=base).stdout.strip())
        registry_size = tokio.prepare(source, lockfile, registry, base, budget)
        workspace = base / "workspace"
        target, build = base / "target", base / "build"
        incremental = build / "debug/incremental"
        env = bench.clean_environment(base / "cargo-home", target, rustc)
        for key in ("DYLD_LIBRARY_PATH", "DYLD_FALLBACK_LIBRARY_PATH", "LD_LIBRARY_PATH", "LD_PRELOAD"):
            env.pop(key, None)
        env.update(CARGO_BUILD_BUILD_DIR=str(build), CARGO_BUILD_JOBS=str(jobs))
        if mode == "prefer-dynamic":
            env["RUSTFLAGS"] = "-C prefer-dynamic"
        edit = workspace / tokio.EDIT_FILE
        original = edit.read_bytes()
        changed = tokio.checked_edit(original)
        command = [str(cargo), "test", "--offline", "--locked", "-p", "tokio", "--features", "full",
                   "--no-run", "--message-format=json", "-vv", "--config", "profile.test.debug=2"]
        for test in tokio.TESTS:
            command.extend(("--test", test))
        phases, peaks = [], {}
        start_load = bench.load()
        for phase in bench.PHASES:
            if phase == "edit":
                edit.write_bytes(changed)
            elif phase == "revert":
                edit.write_bytes(original)
            out, err, elapsed = tokio.bounded_run(command, base=base, env=env, label=phase + "-build",
                                                  timeout_s=360, max_bytes=budget, peaks=peaks)
            units = bench.artifacts(out)
            compiled = [u for u in units if not u["fresh"]]
            executables = {u["target"]["name"]: Path(u["executable"]) for u in units
                           if u.get("executable") and "test" in u["target"]["kind"]}
            if set(executables) != set(tokio.TESTS) or bool(compiled) == (phase == "warm"):
                raise RuntimeError("unexpected pinned compiler targets/freshness")
            evidence = None
            if phase != "warm":
                debug = [u["profile"]["debuginfo"] for u in compiled if u["target"]["name"] == "tokio"]
                lines = [line for line in err.splitlines() if "--crate-name tokio " in line]
                evidence = {"debug_values": debug, "debug_observed": any("debuginfo=2" in line for line in lines),
                            "incremental_observed": any(f"incremental={incremental}" in line for line in lines),
                            "prefer_dynamic_observed": any("prefer-dynamic" in line for line in lines)}
                if (not debug or any(v != 2 for v in debug) or not evidence["debug_observed"]
                        or not evidence["incremental_observed"]
                        or evidence["prefer_dynamic_observed"] != (mode == "prefer-dynamic")):
                    raise RuntimeError("requested full debug/incremental/codegen evidence missing")
            artifact, scratch = tokio.snapshot(base)
            deps = linkage(executables, base, libdir)
            probes, summaries = {}, {}
            for name, exe in sorted(executables.items()):
                probes[name] = (direct_probe(exe, base, env) if should_probe_direct(mode, phase, name)
                                else {"direct_test_list_ok": None, "reason": "avoid repeated dynamic loader aborts"})
                if mode == "baseline" and not probes[name]["direct_test_list_ok"]:
                    raise RuntimeError("baseline failed direct loader probe")
                test_env = {**env, "DYLD_LIBRARY_PATH": str(libdir)} if mode == "prefer-dynamic" else env
                stdout, _, _ = tokio.bounded_run([str(exe), "--test-threads=1"], base=base, env=test_env,
                                                label=phase + "-" + name, timeout_s=90,
                                                max_bytes=budget, peaks=peaks)
                summaries[name] = tokio.test_summary(stdout)
            check_libtest(summaries)
            row = {"phase": phase, "wall_s": elapsed, "compiled_units": len(compiled),
                   "fresh_units": len(units)-len(compiled), "active_artifact_union": artifact,
                   "complete_incremental": bench.target_snapshot(incremental),
                   "external_toolchain_plus_active_logical_bytes": artifact["logical_bytes"] + deps["toolchain_dylib_logical_bytes"],
                   "linkage": deps, "direct_loader_probes": probes, "tests": summaries,
                   "rustc_evidence": evidence}
            if phase in {"clean", "revert"}:
                row["debug_map"] = tokio.inspect_debug_map(executables["sync_mutex"], base, env,
                                                            phase + "-debug-map", budget, peaks)
            phases.append(row)
            tokio.write_checkpoint(checkpoint, "variant_phase", {"mode": mode, **row})
        if tokio.sha256((workspace / "Cargo.lock").read_bytes()) != tokio.LOCK_SHA256:
            raise RuntimeError("locked dependency set changed")
        return {"mode": mode, "phases": phases, "observed_peaks": peaks,
                "registry_input_snapshot": registry_size, "start_load": start_load, "end_load": bench.load(),
                "cargo": bench.run([str(cargo), "--version"], cwd=base).stdout.strip(),
                "rustc": bench.run([str(rustc), "--version", "--verbose"], cwd=base).stdout.strip()}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source-repo", type=Path, required=True)
    parser.add_argument("--lockfile", type=Path, default=tokio.DEFAULT_LOCKFILE)
    parser.add_argument("--registry", type=Path, required=True)
    parser.add_argument("--toolchain", required=True)
    parser.add_argument("--jobs", type=int, choices=(1, 2), default=1)
    parser.add_argument("--max-bytes", type=int, default=3_000_000_000)
    parser.add_argument("--checkpoint", type=Path)
    parser.add_argument("--reverse", action="store_true", help="dynamic first for a later paired repeat")
    args = parser.parse_args()
    if platform.system() != "Darwin" or not 500_000_000 <= args.max_bytes <= 5_000_000_000:
        parser.error("macOS and 500MB..5GB scratch budget required")
    with ExitStack() as stack:
        checkpoint = stack.enter_context(args.checkpoint.open("x", encoding="utf-8")) if args.checkpoint else None
        order = tuple(reversed(MODES)) if args.reverse else MODES
        samples = [run_mode(mode, args.source_repo.resolve(), args.lockfile.resolve(), args.registry.resolve(),
                            args.toolchain, args.max_bytes, args.jobs, checkpoint) for mode in order]
        print(json.dumps({"scope": "pinned 3-suite stock Tokio subset; active local size plus measured external toolchain dependencies; not deployable/debugger parity",
                          "revision": tokio.REVISION, "lock_sha256": tokio.LOCK_SHA256,
                          "jobs": args.jobs, "order": order, "samples": samples}, indent=2))


if __name__ == "__main__":
    main()
