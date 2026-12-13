"""Matched restores from one archive, private scratch experiment only.

Retain each completed materialization in a distinct sibling until factory
cleanup. Each timed restore publishes to the same original active path.
No arbitrary target/archive or restart adoption.
"""
from __future__ import annotations

import os
try:
    import resource
except ImportError:
    resource = None
import statistics
import time

import bench_session_archive as archive
import bench_stock as bench
import scratch_lifecycle as life


def schedule(repeats: int) -> list[bool]:
    if not 1 <= repeats <= 3:
        raise ValueError("matched repeats must be 1..3")
    return [mode for i in range(repeats)
            for mode in ((False, True) if i % 2 == 0 else (True, False))]


def largest(snapshot: dict) -> int:
    return max(snapshot["logical_bytes"], snapshot["allocated_bytes"] or 0)


def compare(owner: life.ScratchLifecycle, repeats: int, budget: int, guard=None,
            checkpoint=None) -> dict:
    if resource is None:
        raise RuntimeError("matched comparison requires POSIX resource accounting")
    order = schedule(repeats)
    owner.require_quiescent({"PARKED"})
    if any(path.exists() or path.is_symlink() for path in (owner.active, owner.donor)):
        raise RuntimeError("matched comparison requires archive-only private scratch")
    expected = owner.verify_archive_identity()
    identity = owner.journal()["archive_sha256"]
    manifest_sha = owner.journal()["manifest_sha256"]
    logical = sum(e.get("bytes", 0) for e in expected)
    # Reserve for all completed generations, container and filesystem metadata.
    # Guard checks observed allocation after every trial, not a hard FS quota.
    if largest(bench.artifact_snapshot([owner.root])) + len(order) * (logical + 32_000_000) > budget:
        raise RuntimeError("matched comparison exceeds conservative scratch reserve")
    rows = []
    retained = []
    for i, reuse in enumerate(order):
        before = resource.getrusage(resource.RUSAGE_SELF)
        started = time.perf_counter()
        result = owner.restore(reuse_verified_inventory=reuse)
        wall = time.perf_counter() - started
        after = resource.getrusage(resource.RUSAGE_SELF)
        if guard:
            guard.record(result["staged"])
            guard.record(result["published"])
        if archive.inventory(owner.active) != expected or owner.verify_archive_identity() != expected:
            raise RuntimeError("matched restore changed artifact or archive")
        if (owner.journal()["archive_sha256"], owner.journal()["manifest_sha256"]) != (identity, manifest_sha):
            raise RuntimeError("matched restore changed archive identity")
        row = {"index": i, "reuse_verified_inventory": reuse,
               "wall_with_reporting_s": wall, "total_before_final_snapshot_s": result["restore_total_before_final_snapshot_s"],
               "phases_s": result["restore_phases_s"], "exact_manifest_match": True,
               "cpu_user_s": after.ru_utime - before.ru_utime,
               "cpu_system_s": after.ru_stime - before.ru_stime,
               "process_peak_rss_native_units_cumulative": after.ru_maxrss,
               "staged_whole_scratch": result["staged"]["whole_scratch"],
               "published_whole_scratch": result["published"]["whole_scratch"],
               "active_artifacts": result["published"]["parts"]["active"]}
        if i < len(order) - 1:
            name = f"comparison-materialized-{i:02d}"
            path = owner.root / name
            if path.exists() or path.is_symlink():
                raise RuntimeError("unexpected comparison destination")
            # Keep the verified generation, never delete it to get a low
            # footprint. This journal transition is experiment-only.
            owner.write_journal("COMPARISON_RETAINING", comparison_name=name)
            owner.active.rename(path)
            life.fsync_dir(owner.root)
            owner.assert_direct_dir(path)
            if archive.inventory(path) != expected:
                raise RuntimeError("retained comparison changed artifact")
            retained.append(path)
            owner.write_journal("PARKED")
        all_generations = bench.artifact_snapshot([*retained, owner.active, owner.store])
        whole = bench.artifact_snapshot([owner.root])
        if largest(whole) > budget:
            raise RuntimeError("matched comparison exceeded scratch budget")
        row["all_retained_active_and_store"] = all_generations
        row["whole_scratch"] = whole
        rows.append(row)
        if checkpoint:
            checkpoint(row)
    medians = {}
    for reuse in (False, True):
        selected = [row for row in rows if row["reuse_verified_inventory"] == reuse]
        medians[str(reuse)] = {
            "wall_with_reporting_s": statistics.median(row["wall_with_reporting_s"] for row in selected),
            "total_before_final_snapshot_s": statistics.median(row["total_before_final_snapshot_s"] for row in selected),
            **{key: statistics.median(row["phases_s"][key] for row in selected)
               for key in selected[0]["phases_s"]}}
    return {"archive_sha256": identity, "manifest_sha256": manifest_sha,
            "per_generation_logical_bytes": logical, "repeats": repeats, "rows": rows,
            "medians_s": medians, "retained_generation_count": len(retained),
            "observed_stable_whole_scratch_peak": {
                key: max(row[field][key] or 0 for row in rows
                         for field in ("staged_whole_scratch", "published_whole_scratch", "whole_scratch"))
                for key in ("logical_bytes", "allocated_bytes")},
            "rss_unit": "bytes" if os.uname().sysname == "Darwin" else "platform-native",
            "last_generation_active": True,
            "scope": "same archive and original active paths; retained private copies, no per-trial rebuild; stable snapshots not instantaneous peak"}
