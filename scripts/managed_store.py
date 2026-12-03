#!/usr/bin/env python3
"""Experimental empty managed-store scaffold: init/status/plan only.

No Cargo invocation, enrollment of existing workspaces, archival, restore,
or deletion. A capability is stored separately from the private root.
This is not protection against adversarial processes running as the same UID.
"""
from __future__ import annotations

import argparse
from contextlib import ExitStack
import hashlib
import json
import os
from pathlib import Path
import secrets
import stat
import sys
try:
    import fcntl
except ImportError:
    fcntl = None

VERSION = 1
LIMIT = 16_384
STATE = "INITIALIZED_EMPTY"
CARGO_OPERATIONS = ("build", "run")
PROFILES = ("dev", "release")
DEBUG_MODES = ("inherit", "full", "off", "line-tables-only")
DEBUG_VALUES = {"full": 2, "off": 0, "line-tables-only": "line-tables-only"}

DIR_FLAGS = os.O_RDONLY | getattr(os, "O_DIRECTORY", 0) | getattr(os, "O_NOFOLLOW", 0)
FILE_FLAGS = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)


def supported() -> None:
    if os.name != "posix" or fcntl is None or not hasattr(os, "O_NOFOLLOW"):
        raise RuntimeError("experimental managed-store scaffold requires POSIX no-follow/flock")


def canonical(path: Path, *, existing: bool) -> Path:
    # Reject alternate spellings (including parent symlinks), rather than
    # silently moving a generation to another path.
    if not path.is_absolute() or path.resolve(strict=existing) != path:
        raise ValueError("use an exact canonical absolute path")
    if not path.parent.is_dir() or path == path.parent:
        raise ValueError("existing parent directory required")
    return path


def binding(root: Path, capability: Path) -> dict:
    return {"root": str(root), "source": str(root / "source"),
            "build": str(root / "active/build"), "target": str(root / "active/target"),
            "capability": str(capability)}


def private_directory(fd: int) -> list[int]:
    info = os.fstat(fd)
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
        raise RuntimeError("private directory ownership or permissions mismatch")
    return [info.st_dev, info.st_ino]


def private_file(fd: int) -> list[int]:
    info = os.fstat(fd)
    if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid()
            or info.st_mode & 0o077 or info.st_nlink != 1):
        raise RuntimeError("private file ownership, permissions or link mismatch")
    return [info.st_dev, info.st_ino]


def encode(obj: dict) -> bytes:
    return json.dumps(obj, sort_keys=True, separators=(",", ":")).encode()


def create_json(name, value: dict, *, dir_fd=None) -> None:
    raw = encode(value)
    if len(raw) > LIMIT:
        raise RuntimeError("managed-store record is too large")
    fd = os.open(name, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=dir_fd)
    with os.fdopen(fd, "wb") as stream:
        stream.write(raw)
        stream.flush()
        os.fsync(stream.fileno())


def read_json(name, *, dir_fd=None) -> tuple[dict, bytes]:
    fd = os.open(name, FILE_FLAGS | os.O_NONBLOCK, dir_fd=dir_fd)
    with os.fdopen(fd, "rb") as stream:
        private_file(fd)
        raw = stream.read(LIMIT + 1)
    if len(raw) > LIMIT:
        raise RuntimeError("managed-store record is too large")
    value = json.loads(raw)
    if not isinstance(value, dict):
        raise RuntimeError("invalid managed-store record")
    return value, raw


def open_dir(stack: ExitStack, name, *, dir_fd=None) -> int:
    fd = os.open(name, DIR_FLAGS, dir_fd=dir_fd)
    stack.callback(os.close, fd)
    private_directory(fd)
    return fd


def init(root: Path, cap_path: Path) -> dict:
    supported()
    root, cap_path = canonical(root, existing=False), canonical(cap_path, existing=False)
    if root == cap_path or root in cap_path.parents or cap_path in root.parents:
        raise ValueError("capability must be separately stored outside root")
    # Both names must be new; O_EXCL/mkdir below handle a competing creator.
    if root.exists() or root.is_symlink() or cap_path.exists() or cap_path.is_symlink():
        raise FileExistsError("root and capability must both be new")
    with ExitStack() as stack:
        # Relative creation from pinned existing parent directories, no
        # recursive creation or removal of arbitrary paths.
        parent = os.open(root.parent, DIR_FLAGS)
        stack.callback(os.close, parent)
        cap_parent = os.open(cap_path.parent, DIR_FLAGS)
        stack.callback(os.close, cap_parent)
        os.mkdir(root.name, mode=0o700, dir_fd=parent)
        rootfd = open_dir(stack, root.name, dir_fd=parent)
        os.mkdir("source", 0o700, dir_fd=rootfd)
        os.mkdir("active", 0o700, dir_fd=rootfd)
        source = open_dir(stack, "source", dir_fd=rootfd)
        active = open_dir(stack, "active", dir_fd=rootfd)
        os.mkdir("build", 0o700, dir_fd=active)
        os.mkdir("target", 0o700, dir_fd=active)
        build = open_dir(stack, "build", dir_fd=active)
        target = open_dir(stack, "target", dir_fd=active)
        lock = os.open(".lock", os.O_RDWR | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=rootfd)
        stack.callback(os.close, lock)
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        os.fsync(lock)
        record = {"version": VERSION, "uid": os.getuid(), "nonce": secrets.token_hex(32),
                  "paths": binding(root, cap_path),
                  "identities": {name: private_directory(fd) for name, fd in
                                 (("root", rootfd), ("source", source), ("active", active),
                                  ("build", build), ("target", target))},
                  "lock_identity": private_file(lock)}
        create_json(".owner.json", record, dir_fd=rootfd)
        create_json("journal.json", {"version": VERSION, "nonce": record["nonce"],
                                     "state": STATE, "sequence": 1}, dir_fd=rootfd)
        for fd in (build, target, active, source, rootfd, parent):
            os.fsync(fd)
        # Capability is published last. A failure leaves only new isolated
        # records for diagnosis; no data is deleted or overwritten.
        create_json(cap_path.name, {"record": record, "owner_sha256": hashlib.sha256(encode(record)).hexdigest()},
                    dir_fd=cap_parent)
        os.fsync(cap_parent)
    return {"state": STATE, "created": True, "managed_store_preview": True,
            "cargo_enabled": False, "park_enabled": False, "restore_enabled": False}


def status(cap_path: Path) -> dict:
    supported()
    cap_path = canonical(cap_path, existing=True)
    cap, _ = read_json(cap_path)
    record = cap["record"]
    root = canonical(Path(record["paths"]["root"]), existing=True)
    if (record.get("version") != VERSION or record.get("uid") != os.getuid()
            or record["paths"] != binding(root, cap_path)
            or not isinstance(record.get("nonce"), str) or len(record["nonce"]) != 64
            or root in cap_path.parents or root == cap_path):
        raise RuntimeError("managed-store capability path or identity mismatch")
    with ExitStack() as stack:
        rootfd = open_dir(stack, root)
        if private_directory(rootfd) != record["identities"]["root"]:
            raise RuntimeError("managed-store root identity mismatch")
        lock = os.open(".lock", FILE_FLAGS | os.O_NONBLOCK, dir_fd=rootfd)
        stack.callback(os.close, lock)
        if private_file(lock) != record["lock_identity"]:
            raise RuntimeError("managed-store lock identity mismatch")
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        lock_check = os.stat(".lock", dir_fd=rootfd, follow_symlinks=False)
        if [lock_check.st_dev, lock_check.st_ino] != record["lock_identity"]:
            raise RuntimeError("managed-store lock path changed")
        marker, marker_raw = read_json(".owner.json", dir_fd=rootfd)
        if marker != record or hashlib.sha256(marker_raw).hexdigest() != cap["owner_sha256"]:
            raise RuntimeError("managed-store owner marker mismatch")
        journal, _ = read_json("journal.json", dir_fd=rootfd)
        if journal != {"version": VERSION, "nonce": record["nonce"], "state": STATE, "sequence": 1}:
            raise RuntimeError("unknown managed-store journal state")
        source = open_dir(stack, "source", dir_fd=rootfd)
        active = open_dir(stack, "active", dir_fd=rootfd)
        build = open_dir(stack, "build", dir_fd=active)
        target = open_dir(stack, "target", dir_fd=active)
        for name, fd in (("source", source), ("active", active), ("build", build), ("target", target)):
            if private_directory(fd) != record["identities"][name]:
                raise RuntimeError("managed-store directory identity mismatch")
        contents = {"source": len(os.listdir(source)), "build": len(os.listdir(build)),
                    "target": len(os.listdir(target)),
                    "unexpected_root": len(set(os.listdir(rootfd)) -
                                           {".lock", ".owner.json", "journal.json", "source", "active"}),
                    "unexpected_active": len(set(os.listdir(active)) - {"build", "target"})}
        # No recursion or artifact content reads. Any new content signals an
        # uncoordinated writer; never try adopting, clearing or archiving it.
        unexpected = any(contents.values())
        return {"state": "BLOCKED_UNEXPECTED_CONTENT" if unexpected else STATE,
                "contents_counts": contents, "ownership_checked": True,
                "cooperative_lock_only": True, "writes": False,
                "cargo_enabled": False, "park_enabled": False, "restore_enabled": False}


def conflicting_environment_names(environ) -> list[str]:
    # Never print values. The preview doesn't inherit these overrides and
    # cannot authorize execution when they could alter paths, compiler,
    # wrappers, configuration, runtime loader or codegen flags.
    exact = {"CARGO", "RUSTC", "RUSTDOC", "RUSTFLAGS", "RUSTDOCFLAGS",
             "RUSTUP_HOME", "RUSTUP_TOOLCHAIN", "BASH_ENV", "ENV"}
    return sorted(key for key in environ if key in exact or key.startswith(
        ("CARGO_", "RUSTC_", "RUSTDOC_", "RUSTUP_", "DYLD_", "LD_")))


def cargo_preview(operation: str, profile: str, debug: str, environ) -> dict:
    if operation not in CARGO_OPERATIONS or profile not in PROFILES or debug not in DEBUG_MODES:
        raise ValueError("unsupported managed Cargo preview")
    # Symbolic placeholders intentionally never render absolute paths or
    # resolve ambient PATH. A later implementation must construct absolute
    # arguments from the validated capability inside the held lock.
    argv = ["<verified-stock-cargo>", operation, "--offline", "--locked",
            "--manifest-path", "<owned-source>/Cargo.toml", "--profile", profile]
    if debug != "inherit":
        argv.extend(("--config", f"profile.{profile}.debug={json.dumps(DEBUG_VALUES[debug])}"))
    return {"argv_template": argv, "working_directory": "<owned-source>",
            "environment_template": {"CARGO_TARGET_DIR": "<owned-target>",
                                     "CARGO_BUILD_BUILD_DIR": "<owned-build>",
                                     "CARGO_HOME": "<future-private-managed-home>",
                                     "CARGO_NET_OFFLINE": "true",
                                     "RUSTC": "<verified-stock-rustc>"},
            "profile": profile, "debug": debug,
            "incremental_override": False, "ambient_environment_inherited": False,
            "rejected_environment_names": conflicting_environment_names(environ),
            "lock_required_through_child_exit": True,
            "executed": False}


def plan(cap_path: Path, operation: str, *, profile: str | None = None,
         debug: str | None = None, environ=None) -> dict:
    if operation not in {"park", "restore", *CARGO_OPERATIONS}:
        raise ValueError("unknown operation")
    if operation not in CARGO_OPERATIONS and (profile is not None or debug is not None):
        raise ValueError("profile/debug only accepted for managed Cargo preview")
    observed = status(cap_path)
    reason = ("unexpected content; no adoption or modification" if observed["state"] != STATE
              else "preview only: no enrolled Cargo generation or production lifecycle")
    result = {"operation": operation, "status": "blocked", "reason": reason,
              "observed": observed, "writes": False, "deletes": False}
    if operation in CARGO_OPERATIONS:
        preview = cargo_preview(operation, profile or "dev", debug or "inherit",
                                 os.environ if environ is None else environ)
        result["cargo_preview"] = preview
        if preview["rejected_environment_names"] and observed["state"] == STATE:
            result["reason"] = "untrusted ambient Cargo/compiler/loader override; no execution"
    return result


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    sub = parser.add_subparsers(dest="command", required=True)
    for command in ("init", "status", "plan"):
        child = sub.add_parser(command, allow_abbrev=False)
        child.add_argument("--capability", type=Path, required=True)
        if command == "init":
            child.add_argument("--root", type=Path, required=True)
        if command == "plan":
            child.add_argument("operation", choices=("park", "restore", *CARGO_OPERATIONS))
            child.add_argument("--profile", choices=PROFILES)
            child.add_argument("--debug", choices=DEBUG_MODES)
    args = parser.parse_args()
    try:
        if args.command == "init":
            result = init(args.root, args.capability)
        elif args.command == "status":
            result = status(args.capability)
        else:
            result = plan(args.capability, args.operation, profile=args.profile, debug=args.debug)
    except (ValueError, RuntimeError, OSError, KeyError, TypeError):
        # Do not print credentials, path values or arbitrary file contents.
        print(json.dumps({"status": "refused", "reason": "path, ownership, lock or record check failed"}))
        return 2
    print(json.dumps(result, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
