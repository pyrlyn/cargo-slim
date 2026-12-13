"""Internal owned-fixture restart experiment, not an enrollment/adoption CLI.

The test coordinator creates the scratch root with ScratchLifecycle.owned(),
retains a separate capability and passes it privately to independent workers.
A directory marker alone never grants restart permission. No API accepts a
user target or a caller-selected archive. This is not a same-UID adversarial
security boundary or a production durable capability store.
"""
from __future__ import annotations

import json
import os
import re
from pathlib import Path
import stat

import scratch_lifecycle as life


def paths(root: Path) -> dict:
    return {"root": str(root), "source": str(root / "workspace"),
            "build": str(root / "active/build"), "target": str(root / "active/target")}


def capability(owner: life.ScratchLifecycle) -> dict:
    owner.assert_owned()
    lock = os.fstat(owner.lock.fileno())
    return {"version": 1, "paths": paths(owner.root), "root_identity": list(owner.root_identity),
            "lock_identity": [lock.st_dev, lock.st_ino], "marker": owner.marker_data.decode("utf-8")}


def reopen_fixture(value: dict, token: object) -> life.ScratchLifecycle:
    if token is not life._FACTORY or life.fcntl is None or os.name != "posix":
        raise ValueError("restart accepts only internal fixture capability")
    root = Path(value["paths"]["root"])
    if (value.get("version") != 1 or not root.is_absolute() or root.resolve() != root
            or not root.name.startswith("cargo-slim-lifecycle-") or value["paths"] != paths(root)):
        raise RuntimeError("exact fixture path binding mismatch")
    info = root.lstat()
    marker = root / ".owner.json"
    marker_info = marker.lstat()
    marker_data = value["marker"].encode("utf-8")
    marker_value = json.loads(marker_data)
    if (not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077
            or [info.st_dev, info.st_ino] != value["root_identity"]
            or not stat.S_ISREG(marker_info.st_mode) or marker_info.st_uid != os.getuid()
            or marker_info.st_nlink != 1 or marker.read_bytes() != marker_data
            or marker_value.get("version") != 1 or marker_value.get("uid") != os.getuid()
            or [marker_value.get("device"), marker_value.get("inode")] != value["root_identity"]
            or not isinstance(marker_value.get("nonce"), str)
            or re.fullmatch(r"[0-9a-f]{48}", marker_value["nonce"]) is None):
        raise RuntimeError("fixture ownership capability mismatch")
    lock_path = root / ".lifecycle.lock"
    fd = os.open(lock_path, os.O_RDWR | os.O_NOFOLLOW | os.O_CLOEXEC)
    lock = os.fdopen(fd, "r+b")
    try:
        opened = os.fstat(fd)
        if (not stat.S_ISREG(opened.st_mode) or opened.st_uid != os.getuid() or opened.st_nlink != 1
                or [opened.st_dev, opened.st_ino] != value["lock_identity"]):
            raise RuntimeError("fixture lock identity mismatch")
        life.fcntl.flock(fd, life.fcntl.LOCK_EX | life.fcntl.LOCK_NB)
        owner = life.ScratchLifecycle.__new__(life.ScratchLifecycle)
        owner.root = root
        owner.root_identity = (info.st_dev, info.st_ino)
        owner.nonce = marker_value["nonce"]
        owner.marker, owner.marker_data = marker, marker_data
        owner.lock_path, owner.lock = lock_path, lock
        owner.locked, owner.busy = True, False
        owner.active, owner.donor, owner.store = root / "active", root / "donor", root / "store"
        owner.journal_path = root / "journal.json"
        owner.archive_path, owner.manifest_path = owner.store / "generation.zip", owner.store / "manifest.json"
        owner.assert_owned()
        journal = owner.journal()  # reject foreign/truncated journal before returning
        if type(journal.get("sequence")) is not int or journal["sequence"] < 1:
            raise RuntimeError("invalid fixture journal sequence")
        return owner
    except BaseException:
        lock.close()  # closing independent lock releases it on failure
        raise


def observe(owner: life.ScratchLifecycle) -> dict:
    """Read-only observer; no rename, journal write or cleanup."""
    value = owner.journal()
    state = value["state"]
    active = owner.active.exists() or owner.active.is_symlink()
    donor = owner.donor.exists() or owner.donor.is_symlink()
    for path, exists in ((owner.active, active), (owner.donor, donor)):
        if exists:
            owner.assert_direct_dir(path)
    blocked = {"CHILD_RUNNING", "CHILD_FAILED"}
    before_rename = {"ARCHIVING", "ARCHIVE_VERIFIED", "VERIFICATION_STAGE_READY", "PARKING"}
    after_rename = {"PARKING", "PARKED", "PARKED_WITH_DONOR", "DONOR_RELEASE_PENDING",
                    "RESTORING", "STAGED_VERIFIED", "PUBLISHING"}
    if state in blocked:
        action = "blocked_unverified_child"
    elif active and state in life.LIVE_STATES:
        action = "already_live"
    elif active and state == "PUBLISHING":
        action = "verify_published"
    elif active and not donor and state in before_rename:
        action = "verify_original_rollback"
    elif (not active and state in after_rename
          and (state != "PARKED_WITH_DONOR" or donor)
          and (state != "PARKED" or not donor)):
        action = "verify_donor_or_archive_recover"
    else:
        action = "blocked_unexpected_state_or_active"
    return {"state": state, "sequence": value["sequence"], "active_present": active,
            "donor_present": donor, "planned_action": action, "writes": False,
            "paths_bound": True, "requires_integrity_validation": action.startswith("verify"),
            "cooperative_lock_only": True}


def recover_fixture(owner: life.ScratchLifecycle) -> str:
    report = observe(owner)
    if report["planned_action"].startswith("blocked"):
        raise RuntimeError(report["planned_action"])
    return owner.recover()
