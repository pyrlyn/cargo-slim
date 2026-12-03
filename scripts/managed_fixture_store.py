#!/usr/bin/env python3
"""Persistent managed build/test CLI for one explicitly generated fixture only.

No user source enrollment, arbitrary Cargo flags, run, park, restore or delete.
The empty managed_store.py preview remains separate and unchanged.
"""
from __future__ import annotations

import argparse
from contextlib import contextmanager, ExitStack
import json
import os
from pathlib import Path
import stat
import subprocess
import sys
import time

import bench_session_archive as archive
import bench_stock as bench
import managed_fixture_execution as fixture
import managed_store as managed
import scratch_lifecycle as life

KIND = "generated_fixture_v1"
FILES = {"Cargo.toml": fixture.MANIFEST, "Cargo.lock": fixture.LOCK, "src/main.rs": fixture.source(42)}
DIRS = {"source": "source", "source_src": "source/src", "active": "active",
        "build": "active/build", "target": "active/target",
        "cargo_home": "cargo-home", "home": "home", "tmp": "tmp"}
MAX_BYTES = 32_000_000
MAX_FILES = 4096


def binding(root: Path, cap: Path) -> dict:
    return {"root": str(root), "capability": str(cap),
            **{key: str(root / relative) for key, relative in DIRS.items()}}


def write_bytes(name: str, data: bytes, fd: int) -> None:
    output = os.open(name, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=fd)
    with os.fdopen(output, "wb") as f:
        f.write(data)
        f.flush()
        os.fsync(f.fileno())


def check_source(root: Path) -> None:
    source = root / "source"
    if set(p.name for p in source.iterdir()) != {"Cargo.toml", "Cargo.lock", "src"}:
        raise RuntimeError("generated source content changed")
    if set(p.name for p in (source / "src").iterdir()) != {"main.rs"}:
        raise RuntimeError("generated source tree changed")
    for relative, expected in FILES.items():
        path = source / relative
        fixture.check_regular(path)
        if path.stat().st_size != len(expected) or path.read_bytes() != expected:
            raise RuntimeError("generated source bytes changed")
    # Presence only: never read or execute ancestor Cargo config. A new
    # fixture under a configured workspace is not an eligible execution root.
    for parent in (source, *source.parents):
        for name in ("config", "config.toml"):
            path = parent / ".cargo" / name
            if path.exists() or path.is_symlink():
                raise RuntimeError("ancestor Cargo configuration refused")
    for name in ("config", "config.toml"):
        path = root / "cargo-home" / name
        if path.exists() or path.is_symlink():
            raise RuntimeError("private Cargo configuration refused")


def tree_manifest(root: Path) -> str:
    """Bounded private fixture state hash; no arbitrary external paths."""
    entries = []
    total = 0
    # Reject an oversized unexpected active tree before reading payloads.
    preflight = bench.artifact_snapshot([root / "active"])
    if preflight["logical_bytes"] > MAX_BYTES or preflight["unique_regular_files"] > MAX_FILES:
        raise RuntimeError("fixture artifact bound exceeded")
    # Existing archive inventory verifies aliases and contents in both roots.
    for entry in archive.inventory(root / "active"):
        entries.append({"area": "active", **entry})
        total += entry.get("bytes", 0)
    for area in ("cargo-home", "home", "tmp"):
        base = root / area
        for directory, dirs, files in os.walk(base, followlinks=False):
            directory = Path(directory)
            for name in sorted([*dirs, *files]):
                path = directory / name
                info = path.lstat()
                relative = path.relative_to(base).as_posix()
                if stat.S_ISDIR(info.st_mode):
                    entries.append({"area": area, "path": relative, "kind": "dir",
                                    "mode": stat.S_IMODE(info.st_mode)})
                elif stat.S_ISREG(info.st_mode) and info.st_nlink == 1 and info.st_uid == os.getuid():
                    total += info.st_size
                    if total > MAX_BYTES:
                        raise RuntimeError("fixture byte bound exceeded")
                    entries.append({"area": area, "path": relative, "kind": "file",
                                    "mode": stat.S_IMODE(info.st_mode), "bytes": info.st_size,
                                    "sha256": fixture.sha(path)})
                else:
                    raise RuntimeError("unexpected private fixture state")
                if len(entries) > MAX_FILES:
                    raise RuntimeError("fixture file bound exceeded")
    if total > MAX_BYTES or len(entries) > MAX_FILES:
        raise RuntimeError("fixture state bound exceeded")
    return life.hash_bytes(managed.encode({"entries": sorted(entries, key=lambda e: (e["area"], e["path"]))}))


def init(root: Path, cap: Path, pin: str) -> dict:
    managed.supported()
    root, cap = managed.canonical(root, existing=False), managed.canonical(cap, existing=False)
    if root == cap or root in cap.parents or cap in root.parents:
        raise ValueError("separate external capability required")
    if any(p.exists() or p.is_symlink() for p in (root, cap)):
        raise FileExistsError("only new root and capability allowed")
    cargo, rustc = fixture.installed_pair(pin)  # no install; check before creating
    with ExitStack() as stack:
        parent = os.open(root.parent, managed.DIR_FLAGS); stack.callback(os.close, parent)
        cap_parent = os.open(cap.parent, managed.DIR_FLAGS); stack.callback(os.close, cap_parent)
        os.mkdir(root.name, 0o700, dir_fd=parent)
        rootfd = managed.open_dir(stack, root.name, dir_fd=parent)
        opened = {"root": rootfd}
        for key, relative in DIRS.items():
            path = Path(relative)
            pfd = rootfd if len(path.parts) == 1 else opened["source" if path.parts[0] == "source" else "active"]
            os.mkdir(path.name, 0o700, dir_fd=pfd)
            opened[key] = managed.open_dir(stack, path.name, dir_fd=pfd)
        write_bytes("Cargo.toml", FILES["Cargo.toml"], opened["source"])
        write_bytes("Cargo.lock", FILES["Cargo.lock"], opened["source"])
        write_bytes("main.rs", FILES["src/main.rs"], opened["source_src"])
        lock = os.open(".lock", os.O_RDWR|os.O_CREAT|os.O_EXCL|os.O_NOFOLLOW, 0o600, dir_fd=rootfd)
        stack.callback(os.close, lock)
        managed.fcntl.flock(lock, managed.fcntl.LOCK_EX|managed.fcntl.LOCK_NB)
        os.fsync(lock)
        check_source(root)
        tools = fixture.verify_toolchain(cargo, rustc, pin, root)
        record = {"version": 1, "kind": KIND, "uid": os.getuid(), "nonce": life.secrets.token_hex(32),
                  "paths": binding(root, cap), "toolchain": tools,
                  "identities": {key: managed.private_directory(fd) for key, fd in opened.items()},
                  "lock_identity": managed.private_file(lock)}
        journal = {"version": 1, "nonce": record["nonce"], "state": "READY", "sequence": 1,
                   "manifest_sha256": tree_manifest(root)}
        managed.create_json(".owner.json", record, dir_fd=rootfd)
        managed.create_json("journal.json", journal, dir_fd=rootfd)
        for fd in reversed(list(opened.values())):
            os.fsync(fd)
        os.fsync(parent)
        managed.create_json(cap.name, {"record": record, "owner_sha256": life.hash_bytes(managed.encode(record))},
                            dir_fd=cap_parent)
        os.fsync(cap_parent)
    return {"state": "READY", "kind": KIND, "created": True, "source_generated": True,
            "user_workspace_enrollment": False, "park_enabled": False}


@contextmanager
def open_store(cap: Path):
    managed.supported()
    cap = managed.canonical(cap, existing=True)
    value, _ = managed.read_json(cap)
    record = value["record"]
    root = managed.canonical(Path(record["paths"]["root"]), existing=True)
    if (record.get("version") != 1 or record.get("kind") != KIND or record.get("uid") != os.getuid()
            or record["paths"] != binding(root, cap) or root in cap.parents or root == cap):
        raise RuntimeError("foreign fixture capability")
    with ExitStack() as stack:
        rootfd = managed.open_dir(stack, root)
        opened = {"root": rootfd}
        if managed.private_directory(rootfd) != record["identities"]["root"]:
            raise RuntimeError("root identity changed")
        lock = os.open(".lock", managed.FILE_FLAGS|os.O_NONBLOCK, dir_fd=rootfd)
        stack.callback(os.close, lock)
        if managed.private_file(lock) != record["lock_identity"]:
            raise RuntimeError("lock identity changed")
        managed.fcntl.flock(lock, managed.fcntl.LOCK_EX|managed.fcntl.LOCK_NB)
        lock_check = os.stat(".lock", dir_fd=rootfd, follow_symlinks=False)
        if [lock_check.st_dev, lock_check.st_ino] != record["lock_identity"]:
            raise RuntimeError("lock path changed")
        marker, raw = managed.read_json(".owner.json", dir_fd=rootfd)
        if marker != record or life.hash_bytes(raw) != value["owner_sha256"]:
            raise RuntimeError("fixture marker mismatch")
        journal, _ = managed.read_json("journal.json", dir_fd=rootfd)
        if (journal.get("version") != 1 or journal.get("nonce") != record["nonce"]
                or type(journal.get("sequence")) is not int or journal["sequence"] < 1
                or journal["state"] not in {"READY", "CHILD_RUNNING", "CHILD_FAILED"}):
            raise RuntimeError("fixture journal mismatch")
        for key, relative in DIRS.items():
            path = Path(relative)
            pfd = rootfd if len(path.parts) == 1 else opened["source" if path.parts[0] == "source" else "active"]
            opened[key] = managed.open_dir(stack, path.name, dir_fd=pfd)
            if managed.private_directory(opened[key]) != record["identities"][key]:
                raise RuntimeError("fixture directory identity changed")
        if set(os.listdir(rootfd)) != {".owner.json", ".lock", "journal.json", "source", "active", "cargo-home", "home", "tmp"}:
            raise RuntimeError("unexpected fixture root contents")
        if set(os.listdir(opened["active"])) != {"build", "target"}:
            raise RuntimeError("unexpected active root contents")
        yield root, record, journal, rootfd, lock


def verify_bound_paths(root: Path, record: dict) -> None:
    expected = record["identities"]
    if list(fixture.ensure_private_directory(root)) != expected["root"]:
        raise RuntimeError("fixture root path identity changed")
    for key, relative in DIRS.items():
        if list(fixture.ensure_private_directory(root / relative)) != expected[key]:
            raise RuntimeError("fixture path identity changed")
    lock = (root / ".lock").lstat()
    if [lock.st_dev, lock.st_ino] != record["lock_identity"]:
        raise RuntimeError("fixture lock path changed")


def checked_ready(root: Path, journal: dict) -> None:
    if journal["state"] != "READY":
        raise RuntimeError("fixture child state is unverified")
    check_source(root)
    if tree_manifest(root) != journal["manifest_sha256"]:
        raise RuntimeError("fixture state changed outside managed command")


def journal_write(rootfd: int, journal: dict, state: str, **fields) -> dict:
    new = {**journal, **fields, "state": state, "sequence": journal["sequence"] + 1}
    pending = ".journal-" + life.secrets.token_hex(8)
    managed.create_json(pending, new, dir_fd=rootfd)
    os.replace(pending, "journal.json", src_dir_fd=rootfd, dst_dir_fd=rootfd)
    os.fsync(rootfd)
    return new


def status(cap: Path) -> dict:
    with open_store(cap) as (root, _, journal, _, _):
        if journal["state"] == "READY":
            checked_ready(root, journal)
        return {"kind": KIND, "state": journal["state"], "sequence": journal["sequence"],
                "execution_enabled": journal["state"] == "READY", "execution_requires_toolchain_recheck": True,
                "writes": False,
                "user_workspace_enrollment": False, "park_enabled": False}


def execute(cap: Path, operation: str) -> dict:
    if operation not in {"build", "test"}:
        raise ValueError("fixed build/test only")
    with open_store(cap) as (root, record, journal, rootfd, lock):
        checked_ready(root, journal)
        tools = record["toolchain"]
        cargo, rustc = Path(tools["cargo"]), Path(tools["rustc"])
        if fixture.verify_toolchain(cargo, rustc, tools["release"], root) != tools:
            raise RuntimeError("bound toolchain changed")
        verify_bound_paths(root, record)
        env = fixture.fixed_env(root, rustc)
        command = [str(cargo), operation, "--offline", "--locked", "--manifest-path",
                   str(root/"source/Cargo.toml"), "--message-format=json", "-vv"]
        journal = journal_write(rootfd, journal, "CHILD_RUNNING", operation=operation)
        start = time.perf_counter()
        try:
            child = subprocess.run(command, cwd=root/"source", env=env, pass_fds=(lock,),
                                   capture_output=True, text=True, timeout=60)
            if child.returncode:
                raise RuntimeError("managed fixture Cargo failed")
            verify_bound_paths(root, record)
            units = bench.artifacts(child.stdout)
            if len(units) != 1 or units[0]["target"]["name"] != "managed_fixture":
                raise RuntimeError("unexpected compiler artifacts")
            fixture.validate_outputs(units, root)
            unit = units[0]
            if unit["profile"]["debuginfo"] != 2:
                raise RuntimeError("full debug profile missing")
            observed = None if unit["fresh"] else ("debuginfo=2" in child.stderr and
                f"incremental={root/'active/build/debug/incremental'}" in child.stderr)
            if observed is False:
                raise RuntimeError("full debug/incremental compiler invocation missing")
            if operation == "test":
                if "test result: ok. 1 passed; 0 failed;" not in child.stdout:
                    raise RuntimeError("fixture test result missing")
                checksum = None
            else:
                binary = subprocess.run([unit["executable"]], cwd=root/"source", env=env,
                                        pass_fds=(lock,), capture_output=True, text=True, timeout=15)
                if binary.returncode or binary.stdout.strip() != "42":
                    raise RuntimeError("managed fixture runtime checksum failed")
                checksum = 42
            verify_bound_paths(root, record)
            check_source(root)
            digest = tree_manifest(root)
            journal_write(rootfd, journal, "READY", manifest_sha256=digest, completed_operation=operation)
            return {"kind": KIND, "state": "READY", "operation": operation, "compiled": not unit["fresh"],
                    "full_debug_incremental_flags_observed": observed,
                    "artifact_paths_within_bound_roots": True, "checksum": checksum,
                    "test_passed": operation == "test", "wall_s": time.perf_counter()-start,
                    "artifact_union": bench.artifact_snapshot([root/"active/build", root/"active/target"]),
                    "ambient_environment_inherited": False, "park_enabled": False}
        except BaseException:
            journal_write(rootfd, journal, "CHILD_FAILED")
            raise


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    sub = parser.add_subparsers(dest="command", required=True)
    for name in ("init", "status", "build", "test"):
        p = sub.add_parser(name, allow_abbrev=False)
        p.add_argument("--capability", type=Path, required=True)
        if name == "init":
            p.add_argument("--root", type=Path, required=True)
            p.add_argument("--toolchain", required=True)
            p.add_argument("--generated-fixture", action="store_true", required=True)
    args = parser.parse_args()
    try:
        result = (init(args.root, args.capability, args.toolchain) if args.command == "init"
                  else status(args.capability) if args.command == "status"
                  else execute(args.capability, args.command))
    except (ValueError, RuntimeError, OSError, KeyError, TypeError, subprocess.SubprocessError):
        print(json.dumps({"status": "refused", "reason": "fixture ownership, state, toolchain or execution check failed"}))
        return 2
    print(json.dumps(result, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
