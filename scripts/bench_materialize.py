#!/usr/bin/env python3
"""Repeated restore cost and storage: APFS clone versus portable copy.

Restores every binary output of every entry in an existing store into fresh
directories under --scratch (same verification as a real cache hit: digest
of the materialized file, mode, fresh mtime). Modes alternate each round.
Reports wall time, logical, per-file allocated and clone-aware physical
bytes, plus the volume's free-space change as an independent cross-check.
The store is only read; scratch directories are created and removed here.
"""
from __future__ import annotations

import argparse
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

sys.path.insert(0, str(Path(__file__).resolve().parent))
import slim_cache as cache  # noqa: E402
import slim_clone as clone  # noqa: E402


def blobs(store: Path) -> list[tuple[str, int]]:
    found = {}
    for entry in (store / "entries").rglob("*.json"):
        data = json.loads(entry.read_text())
        for output in data["outputs"]:
            if not output.get("template"):
                found[output["sha256"]] = output["mode"]
    return sorted(found.items())


def free_bytes(path: Path) -> int:
    info = os.statvfs(path)
    return info.f_bavail * info.f_frsize


def restore_all(store: Path, items: list[tuple[str, int]], dest: Path, mode: str) -> dict:
    os.environ[clone.MODE_ENV] = mode
    methods: dict[str, int] = {}
    start = time.perf_counter()
    for digest, file_mode in items:
        source = store / "objects" / digest[:2] / digest
        tmp, final = dest / f".{digest}.tmp", dest / digest
        method = clone.materialize_verified(source, tmp, digest)
        os.chmod(tmp, file_mode & 0o777)
        os.utime(tmp)
        os.replace(tmp, final)
        methods[method] = methods.get(method, 0) + 1
    return {"wall_s": time.perf_counter() - start, "methods": methods}


def run(store: Path, scratch: Path, rounds: int) -> dict:
    items = blobs(store)
    if not items:
        raise SystemExit("store has no entries")
    raw = []
    store_space = clone.space([store / "objects"])
    for index in range(rounds):
        order = ("clone", "copy") if index % 2 == 0 else ("copy", "clone")
        for label in order:
            mode = "auto" if label == "clone" else "copy"
            with tempfile.TemporaryDirectory(prefix=f"restore-{label}-", dir=scratch) as temp:
                dest = Path(temp)
                subprocess.run(["sync"], check=False)
                before = free_bytes(dest)
                result = restore_all(store, items, dest, mode)
                subprocess.run(["sync"], check=False)
                result["volume_free_delta_bytes"] = before - free_bytes(dest)
                # Clones share blocks with the store, so measure what the
                # restore adds on top of the store, not the restore alone.
                together = clone.space([store / "objects", dest])
                result.update(clone.space([dest]))
                result["physical_added_bytes"] = together["physical_bytes"] - store_space["physical_bytes"]
                result.update(round=index, label=label)
                raw.append(result)
    summary = {}
    for label in ("clone", "copy"):
        runs = [r for r in raw if r["label"] == label]
        walls = [r["wall_s"] for r in runs]
        summary[label] = {
            "runs": len(runs), "median_wall_s": statistics.median(walls),
            "min_wall_s": min(walls), "max_wall_s": max(walls),
            "methods": runs[-1]["methods"], "logical_bytes": runs[-1]["logical_bytes"],
            "allocated_bytes": runs[-1]["allocated_bytes"],
            "physical_added_median": statistics.median(r["physical_added_bytes"] for r in runs),
            "volume_free_delta_median": statistics.median(r["volume_free_delta_bytes"] for r in runs),
        }
    return {
        "environment": {"platform": platform.platform(), "python": platform.python_version(),
                        "machine": platform.machine(), "store_files": len(items),
                        "store_logical_bytes": sum((store / "objects" / d[:2] / d).stat().st_size
                                                   for d, _ in items)},
        "summary": summary, "raw": raw,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--store", type=Path, required=True, help="existing cache store (read only)")
    parser.add_argument("--scratch", type=Path, required=True,
                        help="directory on the volume to measure; restores are created and removed below it")
    parser.add_argument("--rounds", type=int, default=5)
    args = parser.parse_args()
    if not 1 <= args.rounds <= 50:
        parser.error("rounds must be 1..50")
    store = args.store.resolve()
    stored = sum(p.stat().st_size for p in (store / "objects").rglob("*") if p.is_file())
    # A copy round needs the full size again; keep a wide margin on a busy disk.
    if shutil.disk_usage(args.scratch).free < 4 * stored:
        parser.error("not enough free space on the scratch volume for a copy round")
    print(json.dumps(run(store, args.scratch.resolve(), args.rounds), indent=2))


if __name__ == "__main__":
    main()
