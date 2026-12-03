#!/usr/bin/env python3
"""Pinned stock Tokio subset in a factory-owned scratch park/restore lifecycle.

The source repository, lockfile and cached registry are read-only inputs.
There is deliberately no existing target, arbitrary archive or resume path.
The explicit idle mode releases only the prototype's verified own donor.
"""
from __future__ import annotations

import argparse
from contextlib import ExitStack
import json
from pathlib import Path
import platform
import shutil
import sys

import bench_session_archive as archive
import bench_restore_matched as matched
import bench_stock as bench
import bench_tokio_stock as tokio
import scratch_lifecycle as life

EXPECTED_TEST_COUNTS = {"sync_mpsc": 107, "sync_mutex": 9, "sync_semaphore": 33}
GOAL_BYTES = 200_000_000


class ScratchGuard:
    def __init__(self, owner: life.ScratchLifecycle, budget: int):
        self.owner = owner
        self.budget = budget
        self.peaks: dict = {}

    @staticmethod
    def largest(sizes: dict) -> int:
        return max(sizes["logical_bytes"], sizes["allocated_bytes"] or 0)

    def update(self, name: str, sizes: dict) -> None:
        result = self.peaks.setdefault(name, {})
        for key in ("logical_bytes", "allocated_bytes"):
            if sizes[key] is not None:
                result[key] = max(result.get(key, 0), sizes[key])
        if "vanished_paths_observed" in sizes:
            result["vanished_paths_observed_during_sampling"] = (
                result.get("vanished_paths_observed_during_sampling", 0) + sizes["vanished_paths_observed"]
            )

    def __call__(self, monitoring: bool) -> None:
        active = bench.artifact_snapshot([self.owner.active], allow_disappearing=monitoring)
        scratch = bench.artifact_snapshot([self.owner.root], allow_disappearing=monitoring)
        self.update("active_artifacts", active)
        self.update("whole_scratch", scratch)
        if self.largest(scratch) > self.budget:
            raise RuntimeError("owned scratch byte budget exceeded")

    def record(self, footprint: dict) -> None:
        self.update("stable_artifact_store_live_donor_stage_and_state",
                    footprint["artifact_store_live_donor_stage_and_state"])
        self.update("active_artifacts", footprint["parts"]["active"])
        self.update("whole_scratch", footprint["whole_scratch"])
        if self.largest(footprint["whole_scratch"]) > self.budget:
            raise RuntimeError("stable owned scratch byte budget exceeded")

    def reserve_archive_and_stage(self, footprint: dict) -> None:
        # Conservative preflight before the synchronous archive/stage
        # transaction: current scratch + up to three more live trees +
        # manifest/container margin. Stable steps are also measured later.
        active = self.largest(footprint["parts"]["active"])
        scratch = self.largest(footprint["whole_scratch"])
        if scratch + active * 3 + 64_000_000 > self.budget:
            raise RuntimeError("insufficient owned scratch reserve for archive and verified materialization")


def check_libtest(summaries: dict) -> None:
    if set(summaries) != set(EXPECTED_TEST_COUNTS):
        raise RuntimeError("pinned Tokio test suite set changed")
    for name, expected in EXPECTED_TEST_COUNTS.items():
        counts = summaries[name]
        if counts["passed"] != expected or any(
            counts[key] for key in ("failed", "ignored", "measured", "filtered_out")
        ):
            raise RuntimeError(f"unexpected pinned Tokio test count in {name}: {counts}")


def debug_snapshot(owner: life.ScratchLifecycle, executable: Path, workspace: Path,
                   env: dict, guard: ScratchGuard) -> dict | None:
    tool = shutil.which("dsymutil") if platform.system() == "Darwin" else None
    if not tool:
        return None
    stdout, _, _ = owner.run_child([tool, "--dump-debug-map", str(executable)],
                                    cwd=workspace, env=env, timeout=90, monitor=guard)
    if "objects:" not in stdout or not stdout.count("filename:"):
        raise RuntimeError("read-only Mach-O debug-map output missing")
    return {"sha256": life.hash_bytes(stdout.encode()), "lines": len(stdout.splitlines()),
            "object_filename_entries": stdout.count("filename:")}


def idle_goal(park: dict) -> dict:
    snapshot = park["snapshots"].get("parked_archive_only")
    if snapshot is None:
        return {"observed": False, "reason": "donor retained by default"}
    if any(snapshot["parts"][name]["logical_bytes"] for name in
           ("active", "donor", "verify-stage", "restore-stage")):
        raise RuntimeError("archive-only state still contains materialized artifacts")
    size = snapshot["artifact_store_live_donor_stage_and_state"]
    return {"observed": True, "goal_decimal_bytes": GOAL_BYTES,
            "idle_store_manifest_journal_state": size,
            "whole_scratch": snapshot["whole_scratch"],
            "logical_below_goal": size["logical_bytes"] < GOAL_BYTES,
            "allocated_below_goal": size["allocated_bytes"] < GOAL_BYTES if size["allocated_bytes"] is not None else None,
            "active_goal_claimed": False}


def benchmark(source_repo: Path, lockfile: Path, registry: Path, pin: str, budget: int,
              jobs: int, demonstrate_idle: bool, checkpoint=None, matched_repeats: int = 0) -> dict:
    if matched_repeats and not demonstrate_idle:
        raise ValueError("matched comparison requires own disposable donor release")
    if matched_repeats:
        matched.schedule(matched_repeats)
    with life.ScratchLifecycle.owned() as owner:
        root = owner.root
        cargo, rustc = bench.installed_toolchain(pin, root)
        registry_size = tokio.prepare(source_repo, lockfile, registry, root, budget)
        workspace = root / "workspace"
        target, build = owner.active / "target", owner.active / "build"
        incremental = build / "debug/incremental"
        env = bench.clean_environment(root / "cargo-home", target, rustc)
        env.update(CARGO_BUILD_BUILD_DIR=str(build), CARGO_BUILD_JOBS=str(jobs))
        edit_path = workspace / tokio.EDIT_FILE
        original = edit_path.read_bytes()
        edited = tokio.checked_edit(original)
        command = [str(cargo), "test", "--offline", "--locked", "-p", "tokio",
                   "--features", "full", "--no-run", "--message-format=json", "-vv",
                   "--config", "profile.test.debug=2"]
        for test in tokio.TESTS:
            command.extend(("--test", test))
        guard = ScratchGuard(owner, budget)
        guard(False)
        phases = []
        park_report = restore_report = debug_report = goal = comparison = None
        start_load = bench.load()
        for phase in bench.PHASES:
            if phase == "edit":
                edit_path.write_bytes(edited)
            elif phase == "revert":
                edit_path.write_bytes(original)
                if edit_path.read_bytes() != original:
                    raise RuntimeError("revert changed source bytes")
            print(f"stock Tokio lifecycle: {phase}", file=sys.stderr, flush=True)
            with ExitStack() as stack:
                prior = archive.product_witnesses(incremental, stack) if phase in {"edit", "revert"} else None
                stdout, stderr, elapsed = owner.run_child(command, cwd=workspace, env=env,
                                                           timeout=360, monitor=guard)
                retained = archive.continuity(prior, incremental) if prior is not None else None
            units = bench.artifacts(stdout)
            executables = {unit["target"]["name"]: Path(unit["executable"]) for unit in units
                           if unit.get("executable") and "test" in unit["target"]["kind"]}
            if set(executables) != set(tokio.TESTS):
                raise RuntimeError("pinned selected executables changed")
            compiled = [unit for unit in units if not unit["fresh"]]
            if phase == "warm" and compiled:
                raise RuntimeError("restored unchanged build recompiled units")
            evidence = None
            if phase != "warm":
                debug_values = [unit.get("profile", {}).get("debuginfo") for unit in compiled
                                if unit["target"]["name"] == "tokio"]
                graphs = sorted(incremental.glob("tokio-*/s-*/dep-graph.bin"))
                lines = [line for line in stderr.splitlines()
                         if "--crate-name tokio " in line or "--crate-name=tokio " in line]
                evidence = {"cargo_tokio_debug_values": debug_values,
                            "tokio_incremental_graphs": len(graphs),
                            "verbose_debug_observed": any("debuginfo=2" in line for line in lines),
                            "verbose_incremental_observed": any(f"incremental={incremental}" in line for line in lines)}
                if (not debug_values or any(value not in {2, "2", "full"} for value in debug_values)
                        or not graphs or not evidence["verbose_debug_observed"]
                        or not evidence["verbose_incremental_observed"]):
                    raise RuntimeError("full debug/incremental stock rustc evidence missing")
            summaries = {}
            runtime = 0.0
            for name, executable in sorted(executables.items()):
                out, _, seconds = owner.run_child([str(executable), "--test-threads=1"],
                                                  cwd=workspace, env=env, timeout=90, monitor=guard)
                summaries[name] = tokio.test_summary(out)
                runtime += seconds
            check_libtest(summaries)
            footprint = owner.footprint()
            guard.record(footprint)
            row = {"phase": phase, "wall_s": elapsed, "units_compiled": len(compiled),
                   "units_fresh": len(units) - len(compiled), "tests": summaries,
                   "test_runtime_s": runtime, "active_artifacts": footprint["parts"]["active"],
                   "complete_incremental": bench.target_snapshot(incremental),
                   "incremental_bin_subset": bench.incremental_snapshot(incremental),
                   "footprint": footprint}
            if evidence is not None:
                row["rustc_evidence"] = evidence
            if retained is not None:
                row["work_product_continuity"] = retained
            phases.append(row)
            tokio.write_checkpoint(checkpoint, "phase", row)
            if phase == "clean":
                guard.reserve_archive_and_stage(footprint)
                before = debug_snapshot(owner, executables["sync_mutex"], workspace, env, guard)
                print("stock Tokio lifecycle: park and verify durable archive", file=sys.stderr, flush=True)
                park_report = owner.park(release_donor=demonstrate_idle)
                for snapshot in park_report["snapshots"].values():
                    guard.record(snapshot)
                if demonstrate_idle and any(path.exists() or path.is_symlink() for path in (
                    owner.active, owner.donor, owner.root / "verify-stage", owner.root / "restore-stage"
                )):
                    raise RuntimeError("verified archive-only park left a materialization path")
                goal = idle_goal(park_report)
                tokio.write_checkpoint(checkpoint, "park", {"report": park_report, "idle_goal": goal})
                print("stock Tokio lifecycle: restore and publish", file=sys.stderr, flush=True)
                if matched_repeats:
                    comparison = matched.compare(owner, matched_repeats, budget, guard,
                                                 lambda row: tokio.write_checkpoint(checkpoint, "matched_restore", row))
                else:
                    restore_report = owner.restore()
                    guard.record(restore_report["staged"])
                    guard.record(restore_report["published"])
                    tokio.write_checkpoint(checkpoint, "restore", restore_report)
                after = debug_snapshot(owner, executables["sync_mutex"], workspace, env, guard)
                if before != after:
                    raise RuntimeError("Mach-O debug map changed after owned lifecycle")
                debug_report = {"before": before, "after": after, "identical": before is not None}
                tokio.write_checkpoint(checkpoint, "debug_map", debug_report)
        if tokio.sha256((workspace / "Cargo.lock").read_bytes()) != tokio.LOCK_SHA256:
            raise RuntimeError("pinned dependency lock changed")
        final_footprint = owner.footprint()
        guard.record(final_footprint)
        return {
            "scope": "factory-owned stock Tokio three-suite subset only; scratch archive-only idle, not active 200 MB or production eviction",
            "platform": {"system": platform.system(), "release": platform.release(), "machine": platform.machine()},
            "toolchain": {"cargo": bench.run([str(cargo), "--version"], cwd=root).stdout.strip(),
                          "rustc": bench.run([str(rustc), "--version", "--verbose"], cwd=root).stdout.strip()},
            "configuration": {"revision": tokio.REVISION, "lock_sha256": tokio.LOCK_SHA256,
                              "test_targets": list(tokio.TESTS), "features": ["full"],
                              "jobs": jobs, "debug": 2, "incremental": True, "offline": True,
                              "demonstrate_idle": demonstrate_idle, "stock_codegen_defaults": True,
                              "separate_build_dir_inside_owned_active": True,
                              "source_sha256": tokio.sha256(original), "edited_source_sha256": tokio.sha256(edited),
                              "max_scratch_bytes": budget, "peak_polling_interval_s": 2,
                              "start_load": start_load, "end_load": bench.load()},
            "registry_input_snapshot": registry_size, "park": park_report, "idle_goal": goal,
            "restore": restore_report, "matched_restore": comparison, "debug_map": debug_report, "phases": phases,
            "final_footprint": final_footprint, "observed_peaks": guard.peaks,
        }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source-repo", type=Path, required=True, help="read-only local Git checkout")
    parser.add_argument("--lockfile", type=Path, default=tokio.DEFAULT_LOCKFILE)
    parser.add_argument("--registry", type=Path, required=True, help="read-only local cached registry")
    parser.add_argument("--toolchain", required=True, help="already installed native Rust")
    parser.add_argument("--jobs", type=int, choices=(1, 2), default=1)
    parser.add_argument("--max-bytes", type=int, default=4_000_000_000)
    parser.add_argument("--demonstrate-idle", action="store_true",
                        help="release only our own manifest-verified disposable donor")
    parser.add_argument("--matched-repeats", type=int, choices=(1, 2, 3), default=0,
                        help="compare both restore modes from one archive; retain all private generations")
    parser.add_argument("--checkpoint", type=Path, help="new exclusive JSONL output for validated phases")
    args = parser.parse_args()
    if args.matched_repeats and not args.demonstrate_idle:
        parser.error("matched comparison requires --demonstrate-idle for own disposable donor")
    if not 500_000_000 <= args.max_bytes <= 5_000_000_000:
        parser.error("scratch budget must be 500 MB..5 GB")
    with ExitStack() as stack:
        checkpoint = stack.enter_context(args.checkpoint.open("x", encoding="utf-8")) if args.checkpoint else None
        result = benchmark(args.source_repo.resolve(), args.lockfile.resolve(), args.registry.resolve(),
                           args.toolchain, args.max_bytes, args.jobs, args.demonstrate_idle, checkpoint, args.matched_repeats)
        tokio.write_checkpoint(checkpoint, "complete", {"phases": len(result["phases"]),
                                                        "observed_peaks": result["observed_peaks"]})
        print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
