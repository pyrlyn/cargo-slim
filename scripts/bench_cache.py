#!/usr/bin/env python3
"""Stock Cargo versus the Cargo Slim unit cache on pinned Tokio.

Each repeat runs every variant in a fresh scratch directory, alternating the
variant order between repeats (ABC, CBA, ...):

  stock      plain Cargo, no wrapper
  slim       --cache local, APFS clone where supported
  slim-copy  --cache local with CARGO_SLIM_MATERIALIZE=copy (portable fallback)

Phases: cold build in checkout 1, no-op warm, one-line edit, exact revert,
cold build in an independent checkout 2 (the slim store is warm), then the
selected tests in checkout 2. Debug info (debug=2) and incremental stay on.
Time, CPU, RSS and storage are recorded separately for every phase; target
directories, the idle store and clone-aware physical bytes are never summed
into one number. Every raw run is kept in the JSON report.

Inputs are read only: a pinned Tokio commit from a Git checkout (git archive),
the bundled lockfile and an existing registry snapshot copied into scratch.
"""
from __future__ import annotations

import argparse
from contextlib import ExitStack
import hashlib
import json
import os
from pathlib import Path
import platform
import shutil
import statistics
import subprocess
import sys
import tempfile
import time

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import bench_stock as bench  # noqa: E402
import bench_tokio_stock as tokio  # noqa: E402
import slim_clone as clone  # noqa: E402
import slim_store  # noqa: E402

VARIANTS = ("stock", "slim", "slim-copy")
PHASES = ("cold", "warm", "edit", "revert", "second-worktree")
LAUNCHER = """
import json, resource, subprocess, sys
code = subprocess.run(sys.argv[2:]).returncode
u = resource.getrusage(resource.RUSAGE_CHILDREN)
scale = 1 if sys.platform == "darwin" else 1024
with open(sys.argv[1], "w") as out:
    json.dump({"utime": u.ru_utime, "stime": u.ru_stime, "maxrss": u.ru_maxrss * scale}, out)
sys.exit(code)
"""
MIN_FREE = 3_000_000_000


def group_rss(pgid: int) -> int:
    result = subprocess.run(["ps", "-A", "-o", "pgid=,rss="], capture_output=True, text=True)
    total = 0
    for line in result.stdout.splitlines():
        parts = line.split()
        if len(parts) == 2 and parts[0] == str(pgid):
            total += int(parts[1]) * 1024
    return total


def run_phase(command: list[str], cwd: Path, env: dict, logs: Path, label: str, timeout: int) -> dict:
    """One Cargo command: wall, CPU of all descendants, largest process RSS,
    sampled peak RSS of the whole process group."""
    usage = logs / f"{label}.rusage.json"
    start = time.perf_counter()
    with open(logs / f"{label}.out", "xb") as out, open(logs / f"{label}.err", "xb") as err:
        proc = subprocess.Popen([sys.executable, "-c", LAUNCHER, str(usage), *command], cwd=cwd, env=env,
                                stdout=out, stderr=err, start_new_session=True)
        peak = 0
        try:
            while proc.poll() is None:
                peak = max(peak, group_rss(proc.pid))
                if time.perf_counter() - start > timeout:
                    raise RuntimeError(f"{label} exceeded {timeout}s")
                time.sleep(0.25)
        except BaseException:
            tokio.stop_own_group(proc)
            raise
    wall = time.perf_counter() - start
    if proc.returncode:
        tail = (logs / f"{label}.err").read_text(errors="replace")[-4000:]
        raise RuntimeError(f"{label} failed ({proc.returncode}):\n{tail}")
    data = json.loads(usage.read_text())
    return {"wall_s": round(wall, 3), "cpu_s": round(data["utime"] + data["stime"], 3),
            "max_process_rss_bytes": data["maxrss"], "peak_group_rss_bytes": peak}


def workspace_members(workspace: Path, cargo: Path, env: dict) -> set[str]:
    meta = subprocess.run([str(cargo), "metadata", "--offline", "--no-deps", "--format-version", "1"],
                          cwd=workspace, env=env, capture_output=True, text=True, check=True, timeout=120)
    return {package["name"] for package in json.loads(meta.stdout)["packages"]}


def dependency_manifest(target: Path, members: set[str]) -> str:
    """Digest of every non-workspace unit output: equal across checkouts and
    between stock and slim when restores are exact."""
    digest = hashlib.sha256()
    build = target / "debug" / "build"
    for path in sorted(build.rglob("*")):
        rel = path.relative_to(build)
        # Dep-info and linked proc macros name their checkout's path by design.
        if path.is_file() and len(rel.parts) >= 4 and rel.parts[0] not in members and rel.parts[2] == "out" \
                and path.suffix not in (".d", ".dylib", ".so", ".dll"):
            digest.update(str(rel).encode() + b"\0" + hashlib.sha256(path.read_bytes()).digest())
    return digest.hexdigest()


def debug_map(target: Path) -> dict:
    if not shutil.which("dsymutil"):
        return {"available": False}
    binaries = [p for p in (target / "debug" / "build" / "tokio").glob("*/out/*")
                if p.is_file() and os.access(p, os.X_OK) and p.suffix == "" and "-" in p.name]
    objects = unresolved = 0
    for binary in sorted(binaries):
        text = subprocess.run(["dsymutil", "--dump-debug-map", str(binary)], capture_output=True,
                              text=True, timeout=120).stdout
        for line in text.splitlines():
            if "filename:" in line:
                objects += 1
                path = line.split("filename:", 1)[1].strip().strip("'").split("(")[0]
                unresolved += not Path(path).exists()
    return {"available": True, "binaries": len(binaries), "objects": objects, "unresolved": unresolved}


def incremental(target: Path) -> dict:
    root = target / "debug" / "incremental"
    if not root.exists():
        return {"bytes": 0, "sessions": 0}
    space = clone.space([root])
    sessions = sum(1 for p in root.glob("*/s-*") if p.is_dir())
    return {"bytes": space["logical_bytes"], "sessions": sessions}


def storage(wt1: Path, wt2: Path, store: Path | None) -> dict:
    report = {"checkout1_target": clone.space([wt1 / "target"]),
              "checkout2_target": clone.space([wt2 / "target"])}
    roots = [wt1 / "target", wt2 / "target"]
    if store is not None:
        report["store"] = clone.space([store])
        roots.append(store)
    # One clone-aware total for everything this variant keeps on disk.
    report["union"] = clone.space(roots)
    return report


def events(store: Path | None) -> dict:
    if store is None:
        return {}
    log = store / "log" / "events.jsonl"
    found = {}
    if log.exists():
        for line in log.read_text().splitlines():
            event = json.loads(line)
            key = f"{event['result']}:{event['reason']}"
            found[key] = found.get(key, 0) + 1
        log.rename(log.with_suffix(f".{time.time_ns()}.jsonl"))
    return dict(sorted(found.items()))


def run_variant(variant: str, repeat: int, base: Path, cargo: Path, env: dict, members: set[str],
                tests: tuple[str, ...], timeout: int) -> dict:
    if shutil.disk_usage(base).free < MIN_FREE:
        raise RuntimeError("less than 3 GB free on the scratch volume; stopping before the next variant")
    run = base / f"r{repeat}-{variant}"
    run.mkdir()
    logs = run / "logs"
    logs.mkdir()
    wt1, wt2 = run / "checkout1", run / "checkout2"
    shutil.copytree(base / "workspace", wt1, symlinks=True)
    shutil.copytree(base / "workspace", wt2, symlinks=True)
    store = None
    env = dict(env)
    if variant != "stock":
        store = run / "store"
        store.mkdir(mode=0o700)
        env.update(RUSTC_WRAPPER=str(HERE / "slim_rustc.py"), CARGO_SLIM_STORE=str(store))
        if variant == "slim-copy":
            env["CARGO_SLIM_MATERIALIZE"] = "copy"
    build = [str(cargo), "test", "--offline", "--locked", "-p", "tokio", "--features", "full",
             "--config", "profile.test.debug=2", "--timings"]
    for test in tests:
        build += ["--test", test]
    edit_path = wt1 / tokio.EDIT_FILE
    original = edit_path.read_bytes()
    phases = []
    for phase in PHASES:
        cwd = wt2 if phase == "second-worktree" else wt1
        if phase == "edit":
            edit_path.write_bytes(tokio.checked_edit(original))
        elif phase == "revert":
            edit_path.write_bytes(original)
        result = run_phase(build + ["--no-run"], cwd, env, logs, phase, timeout)
        timing_dir = cwd / "target" / "cargo-timings"
        reports = sorted(timing_dir.glob("cargo-timing-*.html"))
        if reports:
            units = slim_store.cargo_units(reports[-1].read_text())
            path = slim_store.critical_path(units)
            result["cargo_units"] = len(units)
            result["critical_path_s"] = round(sum(u["duration"] for u in path), 3)
            result["critical_path"] = [f"{u['name']}{u.get('target', '')}" for u in path]
        # Timing reports are measurement output, not build artifacts.
        shutil.move(str(timing_dir), str(logs / f"{phase}-timings"))
        result.update(phase=phase, cache_events=events(store), storage=storage(wt1, wt2, store),
                      incremental={"checkout1": incremental(wt1 / "target"),
                                   "checkout2": incremental(wt2 / "target")},
                      dependency_manifest=dependency_manifest(cwd / "target", members))
        phases.append(result)
    test_run = run_phase(build, wt2, env, logs, "tests", timeout)
    summaries = tokio.SUMMARY.findall((logs / "tests.out").read_text())
    passed = sum(int(s[0]) for s in summaries)
    failed = sum(int(s[1]) for s in summaries)
    if failed or len(summaries) != len(tests):
        raise RuntimeError(f"tests failed in {variant}: {summaries}")
    correctness = {"tests_passed": passed, "test_binaries": len(summaries),
                   "debug_map": debug_map(wt2 / "target"),
                   "checkouts_identical_dependencies":
                       dependency_manifest(wt1 / "target", members) == dependency_manifest(wt2 / "target", members)}
    if store is not None:
        out = subprocess.run([sys.executable, str(HERE / "slim_store.py"), "--store", str(store), "verify"],
                             capture_output=True, text=True, timeout=600)
        correctness["store_verify_ok"] = json.loads(out.stdout)["ok"]
    report = {"variant": variant, "repeat": repeat, "phases": phases, "test_run": test_run,
              "correctness": correctness}
    # Own scratch for this variant only: remove it before the next one.
    shutil.rmtree(run)
    return report


def spread(values: list[float]) -> dict:
    return {"median": statistics.median(values), "min": min(values), "max": max(values), "n": len(values)}


def summarize(raw: list[dict]) -> dict:
    summary: dict = {}
    for variant in sorted({r["variant"] for r in raw}):
        runs = [r for r in raw if r["variant"] == variant]
        per_phase = {}
        for phase in PHASES:
            rows = [next(p for p in r["phases"] if p["phase"] == phase) for r in runs]
            per_phase[phase] = {
                "wall_s": spread([p["wall_s"] for p in rows]),
                "cpu_s": spread([p["cpu_s"] for p in rows]),
                "max_process_rss_mb": spread([p["max_process_rss_bytes"] / 1e6 for p in rows]),
                "peak_group_rss_mb": spread([p["peak_group_rss_bytes"] / 1e6 for p in rows]),
                "critical_path_s": spread([p.get("critical_path_s", 0) for p in rows]),
                "checkout1_target_logical_mb": spread([p["storage"]["checkout1_target"]["logical_bytes"] / 1e6 for p in rows]),
                "checkout2_target_logical_mb": spread([p["storage"]["checkout2_target"]["logical_bytes"] / 1e6 for p in rows]),
                "store_logical_mb": spread([p["storage"].get("store", {}).get("logical_bytes", 0) / 1e6 for p in rows]),
                "union_logical_mb": spread([p["storage"]["union"]["logical_bytes"] / 1e6 for p in rows]),
                "union_allocated_mb": spread([p["storage"]["union"]["allocated_bytes"] / 1e6 for p in rows]),
                "union_physical_mb": spread([p["storage"]["union"]["physical_bytes"] / 1e6 for p in rows]),
                "incremental_checkout1_mb": spread([p["incremental"]["checkout1"]["bytes"] / 1e6 for p in rows]),
                "cache_events": rows[-1]["cache_events"],
                "dependency_manifests": sorted({p["dependency_manifest"] for p in rows}),
            }
        summary[variant] = {"phases": per_phase,
                            "tests_passed": sorted({r["correctness"]["tests_passed"] for r in runs}),
                            "correctness": [r["correctness"] for r in runs]}
    summary["dependency_outputs_identical_across_variants"] = {
        phase: len({next(p for p in r["phases"] if p["phase"] == phase)["dependency_manifest"] for r in raw}) == 1
        for phase in PHASES}
    return summary


def environment(cargo: Path, rustc: Path, base: Path, jobs: int) -> dict:
    def out(command):
        try:
            return subprocess.run(command, capture_output=True, text=True, timeout=30).stdout.strip()
        except OSError:
            return None
    repo = HERE.parent
    return {
        "platform": platform.platform(), "machine": platform.machine(), "python": platform.python_version(),
        "cpu": out(["sysctl", "-n", "machdep.cpu.brand_string"]), "ncpu": os.cpu_count(),
        "memory_bytes": out(["sysctl", "-n", "hw.memsize"]),
        "cargo": out([str(cargo), "--version"]), "rustc": out([str(rustc), "-vV"]),
        "tokio_revision": tokio.REVISION, "lock_sha256": tokio.LOCK_SHA256,
        "harness_commit": out(["git", "-C", str(repo), "rev-parse", "HEAD"]),
        "harness_dirty": bool(out(["git", "-C", str(repo), "status", "--porcelain", "--", "scripts"])),
        "jobs": jobs, "load_avg_start": os.getloadavg(), "scratch_free_bytes": shutil.disk_usage(base).free,
        "profile": "test, debug=2, incremental on (Cargo default for workspace members)",
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--source-repo", type=Path, required=True)
    parser.add_argument("--lockfile", type=Path, default=tokio.DEFAULT_LOCKFILE)
    parser.add_argument("--registry", type=Path, required=True)
    parser.add_argument("--toolchain", required=True)
    parser.add_argument("--repeats", type=int, default=3)
    parser.add_argument("--jobs", type=int, default=8)
    parser.add_argument("--variants", default=",".join(VARIANTS))
    parser.add_argument("--tests", default=",".join(tokio.TESTS))
    parser.add_argument("--scratch", type=Path, help="parent for the temporary scratch directory")
    parser.add_argument("--timeout", type=int, default=1800)
    parser.add_argument("--output", type=Path, required=True, help="new JSON report file (must not exist)")
    args = parser.parse_args()
    variants = tuple(args.variants.split(","))
    if not set(variants) <= set(VARIANTS) or not 1 <= args.repeats <= 20:
        parser.error("unknown variant or repeats out of range 1..20")
    tests = tuple(args.tests.split(","))
    with ExitStack() as stack:
        output = stack.enter_context(args.output.open("x", encoding="utf-8"))
        temp = stack.enter_context(tempfile.TemporaryDirectory(prefix="cargo-slim-bench-cache-", dir=args.scratch))
        base = Path(temp).resolve()
        cargo, rustc = bench.installed_toolchain(args.toolchain, base)
        tokio.prepare(args.source_repo.resolve(), args.lockfile.resolve(), args.registry.resolve(), base,
                      4_000_000_000)
        env = bench.clean_environment(base / "cargo-home", base / "unused-target", rustc)
        env.pop("CARGO_TARGET_DIR")
        env.update(CARGO_BUILD_JOBS=str(args.jobs))
        members = workspace_members(base / "workspace", cargo, env)
        info = environment(cargo, rustc, base, args.jobs)
        raw = []
        for repeat in range(args.repeats):
            order = variants if repeat % 2 == 0 else tuple(reversed(variants))
            for variant in order:
                result = run_variant(variant, repeat, base, cargo, env, members, tests, args.timeout)
                raw.append(result)
                print(f"repeat {repeat} {variant}: " + ", ".join(
                    f"{p['phase']} {p['wall_s']}s" for p in result["phases"]), file=sys.stderr, flush=True)
        info["load_avg_end"] = os.getloadavg()
        report = {"environment": info, "variants": variants, "phases": PHASES, "tests": tests,
                  "summary": summarize(raw), "raw": raw}
        json.dump(report, output, indent=1, sort_keys=True)
        output.write("\n")


if __name__ == "__main__":
    main()
