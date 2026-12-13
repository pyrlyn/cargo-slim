#!/usr/bin/env python3
"""Small synthetic owned scratch restore phase profile, no compiler workload."""
from __future__ import annotations

import argparse
import json
import random
import statistics
import sys

import bench_session_archive as archive
from scratch_lifecycle import ScratchLifecycle


def run(repeats: int) -> dict:
    if not 1 <= repeats <= 5:
        raise ValueError("repeats must be between 1 and 5")
    samples = []
    for repeat in range(repeats):
        for reuse in (False, True) if repeat % 2 == 0 else (True, False):
            with ScratchLifecycle.owned() as owner:
                rng = random.Random(1729)
                cache = owner.active / "build/debug/incremental/crate-abc"
                session = cache / "s-abc-def-ghi"
                session.mkdir(parents=True)
                for name in sorted(archive.CACHE_FILES):
                    (session / name).write_bytes(rng.randbytes(2 * 1024 * 1024))
                (cache / "s-abc-def.lock").touch()
                out = owner.active / "target/debug"
                out.mkdir(parents=True)
                for i in range(32):
                    (out / f"obj-{i}.o").write_bytes(rng.randbytes(256 * 1024))
                expected = archive.inventory(owner.active)
                parked = owner.park(release_donor=True)
                result = owner.restore(reuse_verified_inventory=reuse)
                if archive.inventory(owner.active) != expected:
                    raise RuntimeError("restored fixture differs")
                samples.append({"repeat": repeat, "reuse": reuse,
                                "archive_bytes": parked["archive"]["archive_bytes"],
                                "logical_bytes": sum(e.get("bytes", 0) for e in expected),
                                "total_s": result["restore_total_before_final_snapshot_s"],
                                **result["restore_phases_s"]})
    metrics = ("total_s", "archive_identity", "stage_restore_and_verify", "sync", "publish")
    medians = {str(reuse): {k: statistics.median(x[k] for x in samples if x["reuse"] == reuse)
                            for k in metrics} for reuse in (False, True)}
    return {"fixture": "synthetic 14 MiB random payload, 36 files; not stock Rust output",
            "python": sys.version, "samples": samples, "medians_s": medians}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repeats", type=int, default=3)
    args = parser.parse_args()
    print(json.dumps(run(args.repeats), indent=2))
