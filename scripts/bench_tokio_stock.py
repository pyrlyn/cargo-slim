#!/usr/bin/env python3
"""Bounded, offline stock Cargo Tokio test-subset baseline.

A git archive of the pinned committed tree, an exact lockfile, and copies of
already cached registry inputs enter a newly created temporary directory.
No existing source, target, registry or config is changed; no install/network.
"""
from __future__ import annotations

import argparse
from collections import Counter
from contextlib import ExitStack
import hashlib
import json
import os
from pathlib import Path
import platform
import re
import shutil
import sys
import signal
import stat
import subprocess
import tarfile
import tempfile
import time
import zipfile

import bench_stock as bench
import bench_session_archive as session_archive

REVISION = "0dfdc6ac20029a0c0271626379504318d4f1c7f2"
LOCK_SHA256 = "4293ba00e3ec5983a9fe8b93c332ed383e60013e0acb03dc35a156cb84aad5fc"
DEFAULT_LOCKFILE = Path(__file__).resolve().parents[1] / "fixtures/tokio-0dfdc6ac/Cargo.lock"
TESTS = ("sync_mutex", "sync_semaphore", "sync_mpsc")
EDIT_FILE = Path("tokio/src/sync/batch_semaphore.rs")
OLD = b"self.permits.load(Acquire) >> Self::PERMIT_SHIFT"
NEW = b"(self.permits.load(Acquire) >> Self::PERMIT_SHIFT).wrapping_add(0)"
SUMMARY = re.compile(
    r"test result: ok\. (\d+) passed; (\d+) failed; (\d+) ignored; (\d+) measured; (\d+) filtered out;"
)
REGISTRY_DIRS = ("cache", "index", "src")


def sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def checked_edit(original: bytes) -> bytes:
    if original.count(OLD) != 1:
        raise ValueError("pinned edit anchor missing or ambiguous")
    return original.replace(OLD, NEW)


def test_summary(stdout: str) -> dict:
    matches = SUMMARY.findall(stdout)
    if len(matches) != 1:
        raise ValueError("expected exactly one successful libtest summary")
    summary = dict(zip(("passed", "failed", "ignored", "measured", "filtered_out"), map(int, matches[0])))
    if not summary["passed"] or summary["failed"]:
        raise ValueError(f"unexpected test result: {summary}")
    return summary


def assert_regular_registry(root: Path) -> None:
    for name in REGISTRY_DIRS:
        directory = root / name
        if directory.is_symlink() or not directory.is_dir():
            raise ValueError(f"registry input must be a real directory: {directory}")
        for path, dirs, files in os.walk(directory, followlinks=False):
            for child in dirs:
                if not stat.S_ISDIR((Path(path) / child).lstat().st_mode):
                    raise ValueError("registry snapshot refuses symlinks or special directories")
            for child in files:
                if not stat.S_ISREG((Path(path) / child).lstat().st_mode):
                    raise ValueError("registry snapshot refuses symlinks or special files")


def prepare(source_repo: Path, lockfile: Path, registry: Path, base: Path, max_bytes: int) -> dict:
    # Use only the committed tree, never the source checkout's working edits.
    resolved = bench.run(["git", "-C", str(source_repo), "rev-parse", REVISION + "^{commit}"], cwd=base).stdout.strip()
    if resolved != REVISION:
        raise ValueError("Tokio revision mismatch")
    lock = lockfile.read_bytes()
    if sha256(lock) != LOCK_SHA256:
        raise ValueError("lockfile does not match the pinned dependency snapshot")
    assert_regular_registry(registry)
    registry_size = bench.artifact_snapshot([registry / name for name in REGISTRY_DIRS])
    if max(registry_size["logical_bytes"], registry_size["allocated_bytes"] or 0) > max_bytes // 2:
        raise ValueError("cached registry inputs exceed half the scratch byte budget")
    workspace = base / "workspace"
    workspace.mkdir(exist_ok=False)
    archive = base / "source.tar"
    with archive.open("xb") as stdout:
        subprocess.run(["git", "-C", str(source_repo), "archive", "--format=tar", REVISION],
                       cwd=base, stdout=stdout, check=True, timeout=60)
    with tarfile.open(archive, "r") as source:
        source.extractall(workspace, filter="data")
    # This tar was produced by our own command; removing it is not cleanup of
    # any user artifact. Keep only the exact extracted source and copied lock.
    archive.unlink()
    (workspace / "Cargo.lock").write_bytes(lock)
    if b"crate-type" in (workspace / "tokio/Cargo.toml").read_bytes():
        raise ValueError("not the intended default Tokio library configuration")
    dest = base / "cargo-home" / "registry"
    dest.mkdir(parents=True, exist_ok=False)
    for name in REGISTRY_DIRS:
        shutil.copytree(registry / name, dest / name, symlinks=True)
    assert_regular_registry(dest)
    return registry_size


def snapshot(base: Path, *, monitoring: bool = False) -> tuple[dict, dict]:
    artifacts = bench.artifact_snapshot([base / "target", base / "build"], allow_disappearing=monitoring)
    scratch = bench.artifact_snapshot([base], allow_disappearing=monitoring)
    return artifacts, scratch


def update_peaks(peaks: dict, artifacts: dict, scratch: dict) -> None:
    for category, data in (("artifacts", artifacts), ("scratch", scratch)):
        out = peaks.setdefault(category, {})
        for key in ("logical_bytes", "allocated_bytes"):
            value = data[key]
            if value is not None:
                out[key] = max(value, out.get(key, 0))
        if "vanished_paths_observed" in data:
            count = data["vanished_paths_observed"]
            out["vanished_paths_observed_during_sampling"] = out.get("vanished_paths_observed_during_sampling", 0) + count


def write_checkpoint(stream, event: str, data: dict) -> None:
    """Durable numeric checkpoint, if the caller requested a new output file."""
    if stream is not None:
        stream.write(json.dumps({"event": event, "data": data}, sort_keys=True) + "\n")
        stream.flush()
        os.fsync(stream.fileno())


def stop_own_group(proc: subprocess.Popen) -> None:
    # The process group was created specifically for this scratch invocation.
    if proc.poll() is not None:
        return
    try:
        os.killpg(proc.pid, signal.SIGTERM)
    except ProcessLookupError:
        return
    try:
        proc.wait(timeout=5)
    except subprocess.TimeoutExpired:
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        proc.wait()


def bounded_run(command: list[str], *, base: Path, env: dict, label: str,
                timeout_s: int, max_bytes: int, peaks: dict) -> tuple[str, str, float]:
    logs = base / "logs"
    logs.mkdir(exist_ok=True)
    out_path, err_path = logs / (label + ".out"), logs / (label + ".err")
    start = time.perf_counter()
    with out_path.open("xb") as stdout, err_path.open("xb") as stderr:
        proc = subprocess.Popen(command, cwd=base / "workspace", env=env,
                                stdout=stdout, stderr=stderr, start_new_session=True)
        try:
            while True:
                try:
                    proc.wait(timeout=2)
                    break
                except subprocess.TimeoutExpired:
                    artifact, scratch = snapshot(base, monitoring=True)
                    update_peaks(peaks, artifact, scratch)
                    if max(scratch["logical_bytes"], scratch["allocated_bytes"] or 0) > max_bytes:
                        raise RuntimeError("scratch byte budget exceeded during command")
                    if time.perf_counter() - start > timeout_s:
                        raise RuntimeError(f"command exceeded {timeout_s}s")
        except BaseException:
            stop_own_group(proc)
            raise
    wall = time.perf_counter() - start
    artifact, scratch = snapshot(base)
    update_peaks(peaks, artifact, scratch)
    if max(scratch["logical_bytes"], scratch["allocated_bytes"] or 0) > max_bytes:
        raise RuntimeError("scratch byte budget exceeded after command")
    stdout = out_path.read_text(errors="replace")
    stderr = err_path.read_text(errors="replace")
    if proc.returncode:
        raise RuntimeError(f"{label} failed ({proc.returncode}):\n{stdout[-4000:]}\n{stderr[-10000:]}")
    return stdout, stderr, wall


def inspect_debug_map(executable: Path, base: Path, env: dict, label: str,
                      max_bytes: int, peaks: dict) -> dict | None:
    # Read-only Mach-O debug map inspection; no debugger or inferior launched.
    dsymutil = shutil.which("dsymutil") if platform.system() == "Darwin" else None
    if not dsymutil:
        return None
    stdout, _, _ = bounded_run([dsymutil, "--dump-debug-map", str(executable)],
                               base=base, env=env, label=label, timeout_s=90,
                               max_bytes=max_bytes, peaks=peaks)
    if not stdout.strip() or "objects:" not in stdout or not stdout.count("filename:"):
        raise RuntimeError("Mach-O debug-map output is missing")
    return {"sha256": sha256(stdout.encode()), "lines": len(stdout.splitlines()),
            "object_filename_entries": stdout.count("filename:")}


def archive_clean_tree(base: Path, executable: Path, env: dict,
                       max_bytes: int, peaks: dict) -> dict:
    """Only called on our own quiescent scratch build, after runtime checks."""
    artifacts, scratch = snapshot(base)
    raw = max(artifacts["logical_bytes"], artifacts["allocated_bytes"] or 0)
    current = max(scratch["logical_bytes"], scratch["allocated_bytes"] or 0)
    # Conservative reserve for two archives and a full staging tree; no
    # live-file deletion and no arbitrary-cache restore entry point.
    if current + raw * 4 + 64_000_000 > max_bytes:
        raise RuntimeError("insufficient bounded scratch budget for full archive and materialization")
    codecs = [("deflate-5", zipfile.ZIP_DEFLATED, 5)]
    if hasattr(zipfile, "ZIP_ZSTANDARD"):
        codecs.append(("zstd-3", zipfile.ZIP_ZSTANDARD, 3))
    archive_dir = base / "archive-experiment"
    archive_dir.mkdir(exist_ok=False)
    original_sessions = session_archive.finalized_sessions(base / "build/debug/incremental")
    incremental_logical = bench.target_snapshot(base / "build/debug/incremental")["logical_bytes"]
    debug_before = inspect_debug_map(executable, base, env, "archive-debug-before", max_bytes, peaks)
    manifests = None
    results = []
    for name, codec, level in codecs:
        print(f"stock Tokio archive: {name}", file=sys.stderr, flush=True)
        archive = archive_dir / (name + ".zip")
        start = time.perf_counter()
        manifest = session_archive.pack(base, archive, compression=codec, level=level)
        pack_s = time.perf_counter() - start
        if manifests is not None and manifest != manifests:
            raise RuntimeError("source manifest changed between codec measurements")
        manifests = manifest
        start = time.perf_counter()
        session_archive.verify_payloads(archive, manifest)
        verify_s = time.perf_counter() - start
        sizes = session_archive.archive_sizes(archive, manifest)
        if (sizes["all_logical_bytes"] != artifacts["logical_bytes"]
                or sizes["incremental_logical_bytes"] != incremental_logical):
            raise RuntimeError("archive hardlink payload attribution disagrees with source snapshot")
        results.append({"codec": name, "pack_verify_source_s": pack_s,
                        "decode_verify_payloads_s": verify_s, **sizes})
        update_peaks(peaks, *snapshot(base))
    selected = min(results, key=lambda row: row["archive_bytes"])
    if manifests is None:
        raise RuntimeError("no archive manifest")
    fresh = base / "restore-stage"
    donor = base / "original-artifacts"
    start = time.perf_counter()
    session_archive.stage_restore(archive_dir / (selected["codec"] + ".zip"), fresh, manifests)
    restore_s = time.perf_counter() - start
    if session_archive.finalized_sessions(fresh / "build/debug/incremental") != original_sessions:
        raise RuntimeError("restored finalized session/lock names changed")
    if session_archive.inventory(base) != manifests:
        raise RuntimeError("original artifact tree changed before scratch publication")
    donor.mkdir(exist_ok=False)
    for root in session_archive.ROOTS:
        (base / root).rename(donor / root)
    for root in session_archive.ROOTS:
        (fresh / root).rename(base / root)
    if session_archive.inventory(base) != manifests:
        raise RuntimeError("published scratch tree differs from verified manifest")
    debug_after = inspect_debug_map(executable, base, env, "archive-debug-after", max_bytes, peaks)
    if debug_before != debug_after:
        raise RuntimeError("restored Mach-O debug-map output differs")
    restored_size = bench.artifact_snapshot([base / root for root in session_archive.ROOTS])
    donor_size = bench.artifact_snapshot([donor / root for root in session_archive.ROOTS])
    actual_scratch = snapshot(base)[1]
    update_peaks(peaks, restored_size, actual_scratch)
    if max(actual_scratch["logical_bytes"], actual_scratch["allocated_bytes"] or 0) > max_bytes:
        raise RuntimeError("archive scratch byte budget exceeded")
    selected_allocated = selected["archive_allocated_bytes"]
    live_allocated = restored_size["allocated_bytes"]
    donor_allocated = donor_size["allocated_bytes"]
    all_allocated = [row["archive_allocated_bytes"] for row in results]
    return {
        "status": "verified_same_path_scratch_restore",
        "codecs": results, "zstd_available": hasattr(zipfile, "ZIP_ZSTANDARD"),
        "selected": selected["codec"], "restore_verify_s": restore_s,
        "manifest_entries": dict(Counter(entry["kind"] for entry in manifests)),
        "finalized_session_count": len(original_sessions["sessions"]),
        "sibling_lock_count": len(original_sessions["locks"]),
        "names_modes_mtime_hashes_hardlinks_verified": True,
        "debug_map": {"before": debug_before, "after": debug_after, "identical": debug_before is not None},
        "materialized_tree": restored_size, "retained_donor_tree": donor_size,
        "selected_archive_plus_live_logical": selected["archive_bytes"] + restored_size["logical_bytes"],
        "selected_archive_plus_live_allocated": selected_allocated + live_allocated
            if selected_allocated is not None and live_allocated is not None else None,
        "all_archives_plus_live_and_donor_logical": sum(row["archive_bytes"] for row in results)
            + restored_size["logical_bytes"] + donor_size["logical_bytes"],
        "all_archives_plus_live_and_donor_allocated": sum(all_allocated) + live_allocated + donor_allocated
            if None not in [*all_allocated, live_allocated, donor_allocated] else None,
        "whole_scratch_after_restore": actual_scratch,
    }


def run_benchmark(source_repo: Path, lockfile: Path, registry: Path, pin: str,
                  max_bytes: int, jobs: int, archive_restore: bool = False, checkpoint=None) -> dict:
    with tempfile.TemporaryDirectory(prefix="cargo-slim-tokio-stock-") as temp:
        base = Path(temp).resolve()
        cargo, rustc = bench.installed_toolchain(pin, base)
        cargo_ver = bench.run([str(cargo), "--version"], cwd=base).stdout.strip()
        rustc_ver = bench.run([str(rustc), "--version", "--verbose"], cwd=base).stdout.strip()
        registry_size = prepare(source_repo, lockfile, registry, base, max_bytes)
        workspace = base / "workspace"
        target, build = base / "target", base / "build"
        incremental = build / "debug" / "incremental"
        env = bench.clean_environment(base / "cargo-home", target, rustc)
        env.update(CARGO_BUILD_BUILD_DIR=str(build), CARGO_BUILD_JOBS=str(jobs))
        edit_path = workspace / EDIT_FILE
        original = edit_path.read_bytes()
        edited = checked_edit(original)
        command = [str(cargo), "test", "--offline", "--locked", "-p", "tokio",
                   "--features", "full", "--no-run", "--message-format=json", "-vv",
                   "--config", "profile.test.debug=2"]
        for test in TESTS:
            command.extend(("--test", test))
        start_load = bench.load()
        phases = []
        reference_summary = None
        peaks: dict = {}
        archive_report = None
        for phase in bench.PHASES:
            if phase == "edit":
                edit_path.write_bytes(edited)
            elif phase == "revert":
                edit_path.write_bytes(original)
                if edit_path.read_bytes() != original:
                    raise RuntimeError("revert changed bytes")
            print(f"stock Tokio subset: {phase}", file=sys.stderr, flush=True)
            with ExitStack() as stack:
                prior = session_archive.product_witnesses(incremental, stack) if (
                    archive_report and archive_report["status"] == "verified_same_path_scratch_restore"
                    and phase in {"edit", "revert"}) else None
                stdout, stderr, wall = bounded_run(command, base=base, env=env,
                                                   label=phase + "-build", timeout_s=360,
                                                   max_bytes=max_bytes, peaks=peaks)
                retained = session_archive.continuity(prior, incremental) if prior is not None else None
            units = bench.artifacts(stdout)
            executables = {unit["target"]["name"]: Path(unit["executable"]) for unit in units
                           if unit.get("executable") and "test" in unit["target"]["kind"]}
            if set(executables) != set(TESTS):
                raise RuntimeError(f"unexpected test targets: {executables.keys()}")
            compiled = [unit for unit in units if not unit["fresh"]]
            if phase == "warm":
                if compiled:
                    raise RuntimeError("unchanged warm test build compiled units")
            else:
                tokio_units = [unit for unit in compiled if unit["target"]["name"] == "tokio"]
                debug_values = [unit.get("profile", {}).get("debuginfo") for unit in tokio_units]
                if not debug_values or any(value not in {2, "2", "full"} for value in debug_values):
                    raise RuntimeError(f"stock Tokio Cargo profile did not report full debug: {debug_values}")
                # Cargo JSON provides the profile; actual finalized dep-graph
                # files prove the configured split build-dir holds incremental
                # cache output. Verbose command formatting is supplemental.
                graphs = sorted(incremental.glob("tokio-*/s-*/dep-graph.bin"))
                if not graphs or not any(path.stat().st_size > 0 for path in graphs):
                    raise RuntimeError("no Tokio incremental graph found in selected build-dir")
                tokio_rustc = [line for line in stderr.splitlines()
                               if "--crate-name tokio " in line or "--crate-name=tokio " in line]
                flag_evidence = {"cargo_tokio_debug_values": debug_values,
                                 "tokio_incremental_graphs": len(graphs),
                                 "verbose_full_debug_observed": any("debuginfo=2" in line for line in tokio_rustc),
                                 "verbose_incremental_observed": any(
                                     f"incremental={incremental}" in line for line in tokio_rustc)}
            artifact, scratch = snapshot(base)
            update_peaks(peaks, artifact, scratch)
            row = {"phase": phase, "wall_s": wall,
                   "units_compiled": len(compiled), "units_fresh": len(units) - len(compiled),
                   "target": bench.target_snapshot(target), "build": bench.target_snapshot(build),
                   "artifact_union": artifact, "incremental_tree": bench.target_snapshot(incremental),
                   "incremental_bin_subset": bench.incremental_snapshot(incremental)}
            if phase != "warm":
                row["rustc_evidence"] = flag_evidence
            if retained is not None:
                row["work_product_continuity"] = retained
            summaries = {}
            total_runtime = 0.0
            for test, executable in sorted(executables.items()):
                out, _, runtime = bounded_run([str(executable), "--test-threads=1"], base=base, env=env,
                                               label=f"{phase}-{test}", timeout_s=90,
                                               max_bytes=max_bytes, peaks=peaks)
                summaries[test] = test_summary(out)
                total_runtime += runtime
            if reference_summary is None:
                reference_summary = summaries
            elif reference_summary != summaries:
                raise RuntimeError("test set/count changed between phases")
            row["tests"] = summaries
            row["test_runtime_s"] = total_runtime
            phases.append(row)
            write_checkpoint(checkpoint, "phase", row)
            if phase == "clean" and archive_restore:
                try:
                    archive_report = archive_clean_tree(base, executables["sync_mutex"], env, max_bytes, peaks)
                except (ValueError, OSError, RuntimeError, zipfile.BadZipFile) as error:
                    # Do not continue from any partially staged/published tree.
                    # Record the concrete blocker, never claim a restore.
                    archive_report = {"status": "blocked", "reason": str(error).replace(str(base), "<scratch>")}
                write_checkpoint(checkpoint, "archive_experiment", archive_report)
                if archive_report["status"] == "blocked":
                    break
        if sha256((workspace / "Cargo.lock").read_bytes()) != LOCK_SHA256:
            raise RuntimeError("locked dependency snapshot changed")
        return {
            "scope": "stock stable Rust/Cargo; bounded Tokio full-feature synchronization integration-test subset, not all Tokio tests",
            "platform": {"system": platform.system(), "release": platform.release(),
                         "machine": platform.machine(), "logical_cpus": os.cpu_count()},
            "toolchain": {"cargo": cargo_ver, "rustc": rustc_ver},
            "configuration": {"revision": REVISION, "lock_sha256": LOCK_SHA256,
                              "test_targets": list(TESTS), "features": ["full"], "jobs": jobs,
                              "debug": 2, "incremental": True, "offline": True, "locked": True,
                              "stock_codegen_defaults": True, "separate_build_dir": True,
                              "archive_restore": archive_restore,
                              "edit_file": str(EDIT_FILE), "source_sha256": sha256(original),
                              "edited_source_sha256": sha256(edited), "max_scratch_bytes": max_bytes,
                              "peak_polling_interval_s": 2, "start_load": start_load,
                              "end_load": bench.load()},
            "registry_input_snapshot": registry_size,
            "phases": phases,
            "archive_experiment": archive_report,
            "observed_peaks": peaks,
        }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source-repo", type=Path, required=True, help="local Git checkout containing the pinned commit")
    parser.add_argument("--lockfile", type=Path, default=DEFAULT_LOCKFILE,
                        help="existing lockfile with the pinned SHA-256 (default: bundled fixture)")
    parser.add_argument("--registry", type=Path, required=True, help="existing Cargo registry input snapshot (read only)")
    parser.add_argument("--toolchain", required=True, help="already installed stock toolchain")
    parser.add_argument("--max-bytes", type=int, default=4_000_000_000)
    parser.add_argument("--jobs", type=int, choices=(1, 2), default=1)
    parser.add_argument("--archive-restore", action="store_true",
                        help="verify complete archive codecs and same-path restore in own scratch after clean")
    parser.add_argument("--checkpoint", type=Path,
                        help="exclusive new JSONL file for verified completed phases/archive before later errors")
    args = parser.parse_args()
    if os.name != "posix":
        parser.error("bounded own-process-group monitor is currently POSIX only")
    if not 500_000_000 <= args.max_bytes <= 5_000_000_000:
        parser.error("scratch budget must be between 500 MB and 5 GB")
    with ExitStack() as stack:
        checkpoint = stack.enter_context(args.checkpoint.open("x", encoding="utf-8")) if args.checkpoint else None
        report = run_benchmark(args.source_repo.resolve(), args.lockfile.resolve(),
                               args.registry.resolve(), args.toolchain, args.max_bytes, args.jobs,
                               args.archive_restore, checkpoint)
        write_checkpoint(checkpoint, "complete", {"phases": len(report["phases"]),
                                                   "observed_peaks": report["observed_peaks"]})
        print(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()
