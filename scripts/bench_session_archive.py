#!/usr/bin/env python3
"""Scratch-only stock Cargo archive/restore experiment, not a cache manager.

Archives both own quiescent artifact roots, verifies a fresh stage, and
publishes them at their original paths in an isolated disposable fixture.
No user path, input archive or in-place compaction mode is accepted.
"""
from __future__ import annotations

import argparse
from collections import Counter
from contextlib import ExitStack
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import platform
import re
import shutil
import stat
import tempfile
import time
import zipfile

import bench_stock as bench

ROOTS = ("build", "target")
CACHE_FILES = frozenset({"dep-graph.bin", "query-cache.bin", "work-products.bin"})
FINAL_SESSION = re.compile(r"^s-[a-z0-9]+-[a-z0-9]+-[a-z0-9]+$")
BLOCK = 1024 * 1024


def safe_path(value: str) -> PurePosixPath:
    path = PurePosixPath(value)
    if (path.is_absolute() or not path.parts or path.as_posix() != value
            or any(part in {"", ".", ".."} for part in path.parts)
            or "\\" in value or "\x00" in value or path.parts[0] not in ROOTS):
        raise ValueError(f"unsupported relative artifact path: {value!r}")
    return path


def digest(path: Path) -> str:
    with path.open("rb") as file:
        return hashlib.file_digest(file, "sha256").hexdigest()


def inventory(base: Path) -> list[dict]:
    """Record complete roots; reject special files, symlinks and external aliases."""
    entries = []
    canonical: dict[tuple[int, int], dict] = {}
    counts: Counter = Counter()
    expected_links: dict[tuple[int, int], int] = {}

    def visit(path: Path) -> None:
        info = path.lstat()
        relative = path.relative_to(base).as_posix()
        safe_path(relative)
        entry = {"path": relative, "mode": stat.S_IMODE(info.st_mode), "mtime_ns": info.st_mtime_ns}
        if stat.S_ISDIR(info.st_mode):
            entries.append({**entry, "kind": "dir"})
            for child in sorted(path.iterdir()):
                visit(child)
            return
        if not stat.S_ISREG(info.st_mode):
            raise ValueError(f"special or symbolic artifact unsupported: {relative}")
        identity = (info.st_dev, info.st_ino)
        counts[identity] += 1
        expected_links[identity] = info.st_nlink
        if identity in canonical:
            entry.update(kind="hardlink", target=canonical[identity]["path"])
        else:
            entry.update(kind="file", bytes=info.st_size, sha256=digest(path))
            canonical[identity] = entry
        entries.append(entry)

    for root in ROOTS:
        path = base / root
        if not stat.S_ISDIR(path.lstat().st_mode):
            raise ValueError(f"artifact root must be a real directory: {root}")
        visit(path)
    if any(counts[key] != expected_links[key] for key in counts):
        raise ValueError("artifact inode also linked outside selected build/target roots")
    return entries


def finalized_sessions(incremental: Path) -> dict:
    """Require finalized rustc sessions and their original sibling lock names."""
    if not stat.S_ISDIR(incremental.lstat().st_mode):
        raise ValueError("incremental root must be a real directory")
    sessions = []
    locks = []
    for crate in sorted(incremental.iterdir()):
        if not stat.S_ISDIR(crate.lstat().st_mode):
            raise ValueError(f"unexpected crate cache entry: {crate.name}")
        for child in sorted(crate.iterdir()):
            info = child.lstat()
            if stat.S_ISREG(info.st_mode) and child.name.endswith(".lock"):
                locks.append(child.relative_to(incremental).as_posix())
                continue
            if not stat.S_ISDIR(info.st_mode) or not FINAL_SESSION.fullmatch(child.name) or child.name.endswith("-working"):
                raise ValueError(f"not a finalized session: {child.relative_to(incremental)}")
            lock = child.with_name(child.name.rsplit("-", 1)[0] + ".lock")
            if not lock.exists() or not stat.S_ISREG(lock.lstat().st_mode):
                raise ValueError(f"missing original sibling lock: {lock.name}")
            if any(not (child / name).is_file() or (child / name).is_symlink() for name in CACHE_FILES):
                raise ValueError(f"incomplete session: {child.relative_to(incremental)}")
            sessions.append(child.relative_to(incremental).as_posix())
    if not sessions:
        raise ValueError("no finalized incremental sessions found")
    return {"sessions": sessions, "locks": locks}


def manifest_bytes(entries: list[dict]) -> bytes:
    return json.dumps({"version": 1, "entries": entries}, sort_keys=True, separators=(",", ":")).encode()


def pack(base: Path, archive: Path, *, compression: int = zipfile.ZIP_DEFLATED, level: int = 5) -> list[dict]:
    """Capture own fixture's closed roots. Return trusted in-memory manifest."""
    finalized_sessions(base / "build/debug/incremental")
    before = inventory(base)
    with zipfile.ZipFile(archive, "x", compression=compression, compresslevel=level) as output:
        output.writestr("manifest.json", manifest_bytes(before))
        for entry in before:
            if entry["kind"] == "file":
                # ZipFile.write has a stable internal path; archive timestamp
                # granularity is irrelevant because the exact mtime is in ours.
                output.write(base / safe_path(entry["path"]), "payload/" + entry["path"])
    if inventory(base) != before:
        raise RuntimeError("artifact tree changed while packing")
    return before


def validate_members(source: zipfile.ZipFile, expected: list[dict]) -> None:
    exact_manifest = manifest_bytes(expected)
    names = {"manifest.json"} | {"payload/" + entry["path"] for entry in expected if entry["kind"] == "file"}
    if set(source.namelist()) != names or len(source.namelist()) != len(names):
        raise ValueError("archive member set differs from expected manifest")
    if source.getinfo("manifest.json").file_size != len(exact_manifest) or source.read("manifest.json") != exact_manifest:
        raise ValueError("archive manifest mismatch")


def verify_payloads(archive: Path, expected: list[dict]) -> None:
    """Read and hash every complete file stream without another materialized tree."""
    with zipfile.ZipFile(archive) as source:
        validate_members(source, expected)
        for entry in expected:
            if entry["kind"] != "file":
                continue
            member = "payload/" + safe_path(entry["path"]).as_posix()
            if source.getinfo(member).file_size != entry["bytes"]:
                raise ValueError(f"archive length mismatch: {entry['path']}")
            seen = 0
            hash_ = hashlib.sha256()
            with source.open(member) as raw:
                while block := raw.read(BLOCK):
                    seen += len(block)
                    if seen > entry["bytes"]:
                        raise ValueError("archive member grew beyond expected length")
                    hash_.update(block)
            if seen != entry["bytes"] or hash_.hexdigest() != entry["sha256"]:
                raise ValueError(f"archive hash mismatch: {entry['path']}")


def archive_sizes(archive: Path, expected: list[dict]) -> dict:
    """Attribute payload by every alias reachable from the incremental subtree."""
    prefix = "build/debug/incremental/"
    inc_paths = set()
    bin_paths = set()
    for entry in expected:
        if not entry["path"].startswith(prefix) or entry["kind"] == "dir":
            continue
        canonical = entry["target"] if entry["kind"] == "hardlink" else entry["path"]
        inc_paths.add(canonical)
        if PurePosixPath(entry["path"]).name in CACHE_FILES:
            bin_paths.add(canonical)
    total = Counter()
    with zipfile.ZipFile(archive) as source:
        validate_members(source, expected)
        for entry in expected:
            if entry["kind"] != "file":
                continue
            packed = source.getinfo("payload/" + entry["path"]).compress_size
            total["all_logical_bytes"] += entry["bytes"]
            total["all_packed_member_bytes"] += packed
            if entry["path"] in inc_paths:
                total["incremental_logical_bytes"] += entry["bytes"]
                total["incremental_packed_member_bytes"] += packed
            if entry["path"] in bin_paths:
                total["incremental_bin_logical_bytes"] += entry["bytes"]
                total["incremental_bin_packed_member_bytes"] += packed
    info = archive.stat()
    return {**dict(total), "archive_bytes": info.st_size,
            "archive_allocated_bytes": info.st_blocks * 512 if hasattr(info, "st_blocks") else None,
            "manifest_and_container_bytes": info.st_size - total["all_packed_member_bytes"]}


def stage_restore(archive: Path, fresh: Path, expected: list[dict]) -> None:
    """Internal scratch experiment only. Reject unknown/changed archive entries."""
    with zipfile.ZipFile(archive) as source:
        validate_members(source, expected)
        # Never use extract/extractall. Every destination path is checked, new
        # and rooted under the experiment's fresh directory.
        fresh.mkdir(exist_ok=False)
        for entry in expected:
            destination = fresh / safe_path(entry["path"])
            if entry["kind"] == "dir":
                destination.mkdir(exist_ok=False)
            elif entry["kind"] == "hardlink":
                os.link(fresh / safe_path(entry["target"]), destination)
            elif entry["kind"] == "file":
                member = "payload/" + entry["path"]
                if source.getinfo(member).file_size != entry["bytes"]:
                    raise ValueError(f"archive length mismatch: {entry['path']}")
                seen = 0
                hash_ = hashlib.sha256()
                with source.open(member) as raw, destination.open("xb") as out:
                    while block := raw.read(BLOCK):
                        seen += len(block)
                        if seen > entry["bytes"]:
                            raise ValueError("archive member grew beyond expected length")
                        out.write(block)
                        hash_.update(block)
                if seen != entry["bytes"] or hash_.hexdigest() != entry["sha256"]:
                    raise ValueError(f"archive hash mismatch: {entry['path']}")
                os.chmod(destination, entry["mode"])
                os.utime(destination, ns=(entry["mtime_ns"], entry["mtime_ns"]))
            else:
                raise ValueError("unknown artifact kind")
        # Creating children changes directory mtime; restore it last.
        for entry in reversed(expected):
            if entry["kind"] == "dir":
                destination = fresh / safe_path(entry["path"])
                os.chmod(destination, entry["mode"])
                os.utime(destination, ns=(entry["mtime_ns"], entry["mtime_ns"]))
    if inventory(fresh) != expected:
        raise RuntimeError("restored names, modes, mtimes, hashes or hardlinks differ")
    finalized_sessions(fresh / "build/debug/incremental")


def session_source(functions: int, offset: int) -> bytes:
    """Multiple modules, changing just one work product rather than every body."""
    lines = []
    for i in range(functions):
        value = offset if i == 0 else bench.OFFSET + i
        lines.extend([
            f"mod part_{i} {{",
            "    #[inline(never)]",
            f"    pub fn step(seed: u64) -> u64 {{ seed.wrapping_mul(31).wrapping_add({value}) }}",
            "}", "",
        ])
    lines.extend(["pub fn checksum(seed: u64) -> u64 {", "    let mut value = seed;"])
    lines.extend(f"    value = part_{i}::step(value);" for i in range(functions))
    lines.extend(["    value", "}", ""])
    return "\n".join(lines).encode("ascii")


def expected_checksum(functions: int, offset: int) -> int:
    value = bench.SEED
    for i in range(functions):
        term = offset if i == 0 else bench.OFFSET + i
        value = (value * 31 + term) & bench.MASK
    return value


def product_locations(root: Path) -> dict[tuple[str, str, int, int], list[Path]]:
    products: dict[tuple[str, str, int, int], list[Path]] = {}
    for session in finalized_sessions(root)["sessions"]:
        directory = root / session
        for path in directory.iterdir():
            if path.suffix not in {".o", ".rmeta"}:
                continue
            if not stat.S_ISREG(path.lstat().st_mode):
                raise ValueError("special work product")
            info = path.stat()
            # A unique crate/name/inode may have multiple finalized session
            # aliases. Keep every location so a newly added session is
            # distinguished from an unchanged session, regardless of order.
            key = (directory.parent.name, path.name, info.st_dev, info.st_ino)
            products.setdefault(key, []).append(path)
    return products


def product_paths(root: Path) -> dict[tuple[str, str, int, int], Path]:
    return {key: paths[0] for key, paths in product_locations(root).items()}


def product_witnesses(root: Path, stack: ExitStack) -> dict:
    """Hold read-only product descriptors to avoid false inode-number reuse."""
    witnesses = {}
    for key, paths in product_locations(root).items():
        file = stack.enter_context(paths[0].open("rb"))
        info = os.fstat(file.fileno())
        witnesses[key] = (info.st_dev, info.st_ino, hashlib.file_digest(file, "sha256").hexdigest(),
                          frozenset(path.parent.name for path in paths))
    return witnesses


def continuity(previous: dict, root: Path) -> dict:
    current = product_locations(root)
    retained = []
    retained_new_session = []
    for key, paths in current.items():
        path = paths[0]
        st = path.stat()
        if key in previous and (st.st_dev, st.st_ino, digest(path)) == previous[key][:3]:
            retained.append(key)
            if {item.parent.name for item in paths} - previous[key][3]:
                retained_new_session.append(key)
    return {"before": len(previous), "after": len(current), "retained_inode_and_content": len(retained),
            "retained_by_crate": dict(Counter(key[0].split("-", 1)[0] for key in retained)),
            "retained_into_different_session": len(retained_new_session),
            "retained_into_different_session_by_crate": dict(
                Counter(key[0].split("-", 1)[0] for key in retained_new_session))}


def sample(base: Path, cargo: Path, rustc: Path, functions: int, restored: bool) -> dict:
    workspace = base / "workspace"
    source = bench.create_workspace(workspace, functions)
    source.write_bytes(session_source(functions, bench.OFFSET))
    original = source.read_bytes()
    target, build = base / "target", base / "build"
    incremental = build / "debug" / "incremental"
    env = bench.clean_environment(base / "cargo-home", target, rustc)
    env["CARGO_BUILD_BUILD_DIR"] = str(build)
    bench.run([str(cargo), "generate-lockfile", "--offline"], cwd=workspace, env=env)
    results = []
    experiment = None
    for phase in bench.PHASES:
        if phase == "edit":
            source.write_bytes(session_source(functions, bench.EDIT_OFFSET))
        elif phase == "revert":
            source.write_bytes(original)
        expected = expected_checksum(functions, bench.EDIT_OFFSET if phase == "edit" else bench.OFFSET)
        with ExitStack() as stack:
            prior = product_witnesses(incremental, stack) if phase in {"edit", "revert"} else None
            command = [str(cargo), "build", "--offline", "--locked", "--message-format=json", "-vv"]
            now = time.perf_counter()
            result = bench.run(command, cwd=workspace, env=env)
            wall = time.perf_counter() - now
            units = bench.artifacts(result.stdout)
            if {unit["target"]["name"] for unit in units} != {"slim_bench_lib", "slim-bench-app"}:
                raise RuntimeError("fixture artifacts missing")
            compiled = sum(not unit["fresh"] for unit in units)
            if compiled != (0 if phase == "warm" else 2):
                raise RuntimeError(f"unexpected freshness in {phase}: {compiled} compiled")
            if not incremental.is_dir():
                raise RuntimeError("Cargo did not use the distinct build-dir")
            if phase != "warm" and f"incremental={incremental}" not in result.stderr:
                raise RuntimeError("rustc verbose command did not identify expected incremental path")
            if phase != "warm" and "debuginfo=2" not in result.stderr:
                raise RuntimeError("fixture did not retain full debug information")
            binaries = [Path(unit["executable"]) for unit in units if unit.get("executable")]
            if len(binaries) != 1 or bench.run([str(binaries[0])], cwd=workspace, env=env).stdout.strip() != str(expected):
                raise RuntimeError("fixture checksum mismatch")
            session_names = finalized_sessions(incremental)
            row = {"phase": phase, "compiled_units": compiled, "wall_s": wall, "checksum": expected,
                   "target": bench.target_snapshot(target), "build": bench.target_snapshot(build),
                   "union": bench.artifact_snapshot([target, build]),
                   "incremental_tree": bench.target_snapshot(incremental),
                   "finalized_session_count": len(session_names["sessions"]),
                   "lock_count": len(session_names["locks"]),
                   "work_products": len(product_paths(incremental))}
            if prior is not None:
                row["work_product_continuity"] = continuity(prior, incremental)
            results.append(row)
        if phase == "clean" and restored:
            archive = base / "fixture.zip"
            fresh = base / "restore-stage"
            donor = base / "original-artifacts"
            start = time.perf_counter()
            before = pack(base, archive)
            pack_s = time.perf_counter() - start
            start = time.perf_counter()
            stage_restore(archive, fresh, before)
            restore_s = time.perf_counter() - start
            if finalized_sessions(fresh / "build/debug/incremental") != session_names:
                raise RuntimeError("original session or lock names changed")
            if inventory(base) != before:
                raise RuntimeError("donor changed during restore")
            # Only own disposable workspace. Keep both original dirs under a
            # separate donor; no unlink/overwrite of existing user files. The
            # two renames are not a production atomic transaction.
            donor.mkdir(exist_ok=False)
            for name in ROOTS:
                (base / name).rename(donor / name)
            for name in ROOTS:
                (fresh / name).rename(base / name)
            if inventory(base) != before:
                raise RuntimeError("published scratch tree differs")
            counts = Counter(entry["kind"] for entry in before)
            archive_info = archive.stat()
            donor_size = bench.artifact_snapshot([donor / name for name in ROOTS])
            restored_size = bench.artifact_snapshot([base / name for name in ROOTS])
            experiment = {
                "archive_bytes": archive_info.st_size,
                "archive_allocated_bytes": archive_info.st_blocks * 512 if hasattr(archive_info, "st_blocks") else None,
                "coexisting_logical_bytes": archive_info.st_size + donor_size["logical_bytes"] + restored_size["logical_bytes"],
                "pack_verify_s": pack_s, "restore_verify_s": restore_s,
                "manifest_entries": dict(counts), "complete_names_mode_mtime_sha256_hardlinks_verified": True,
                "session_names": session_names["sessions"], "lock_names": session_names["locks"],
                "retained_original_tree": donor_size,
                "new_materialized_tree": restored_size,
            }
    report = {"kind": "archive-restored" if restored else "untouched-control", "phases": results}
    if experiment is not None:
        report["archive"] = experiment
    return report


def run_experiment(pin: str, functions: int) -> dict:
    with tempfile.TemporaryDirectory(prefix="cargo-slim-session-archive-") as temp:
        root = Path(temp)
        cargo, rustc = bench.installed_toolchain(pin, root)
        samples = []
        for index, restored in enumerate((False, True)):
            with tempfile.TemporaryDirectory(prefix=f"sample-{index}-", dir=root) as scratch:
                samples.append(sample(Path(scratch), cargo, rustc, functions, restored))
        comparable = [
            ([row["work_product_continuity"]["retained_inode_and_content"] for row in item["phases"]
              if "work_product_continuity" in row])
            for item in samples
        ]
        return {
            "reuse_evidence_matches_nonzero_control": comparable[0] == comparable[1] and all(comparable[0]),
            "scope": "own isolated split build/target workspace; same original paths, quiescent snapshot; not production cache management",
            "platform": {"system": platform.system(), "release": platform.release(), "machine": platform.machine()},
            "toolchain": {"cargo": bench.run([str(cargo), "--version"], cwd=root).stdout.strip(),
                          "rustc": bench.run([str(rustc), "--version"], cwd=root).stdout.strip()},
            "configuration": {"functions": functions, "jobs": 1, "debug": 2, "incremental": True, "offline": True},
            "samples": samples,
        }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--toolchain", required=True)
    parser.add_argument("--functions", type=int, choices=range(8, 65), default=16)
    args = parser.parse_args()
    print(json.dumps(run_experiment(args.toolchain, args.functions), indent=2))


if __name__ == "__main__":
    main()
