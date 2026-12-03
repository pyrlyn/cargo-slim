#!/usr/bin/env python3
"""Scratch-only park/restore transaction prototype; not a production cache CLI.

The only factory creates an owned temporary directory. No arbitrary user
target, archive, or resume path is accepted. All child processes and
transactions are coordinated by our own POSIX advisory lock.
"""
from __future__ import annotations

import argparse
from contextlib import ExitStack, contextmanager
try:
    import fcntl
except ImportError:  # POSIX-only experiment; keep module importable elsewhere.
    fcntl = None
import hashlib
import json
import os
import platform
from pathlib import Path
import secrets
import shutil
import signal
import stat
import subprocess
import tempfile
import time
import zipfile

import bench_session_archive as archive
import bench_stock as bench

_FACTORY = object()
LIVE_STATES = {"LIVE", "LIVE_RESTORED", "LIVE_ROLLED_BACK"}


def fsync_dir(path: Path) -> None:
    fd = os.open(path, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0))
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def write_new(path: Path, data: bytes) -> None:
    with path.open("xb") as file:
        file.write(data)
        file.flush()
        os.fsync(file.fileno())


def sync_file(path: Path) -> None:
    with path.open("rb") as file:
        os.fsync(file.fileno())


def sync_artifact_tree(base: Path, verified_entries: list[dict] | None = None) -> None:
    # An immediately preceding stage_restore already hashes and inventories
    # every entry. Reuse that verified list only inside the private owned stage;
    # publish still rechecks the complete inventory before and after rename.
    # Every unique file and directory is still fsynced.
    entries = archive.inventory(base) if verified_entries is None else verified_entries
    for entry in entries:
        if entry["kind"] == "file":
            sync_file(base / archive.safe_path(entry["path"]))
    for entry in reversed(entries):
        if entry["kind"] == "dir":
            fsync_dir(base / archive.safe_path(entry["path"]))
    fsync_dir(base)


def json_bytes(value: dict) -> bytes:
    return json.dumps(value, sort_keys=True, separators=(",", ":")).encode()


def hash_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


class ScratchLifecycle:
    def __init__(self, root: Path, token: object):
        if token is not _FACTORY:
            raise ValueError("lifecycle accepts only factory-created scratch roots")
        if fcntl is None or os.name != "posix":
            raise RuntimeError("scratch lifecycle prototype requires POSIX flock/rename")
        self.root = root.resolve()
        info = self.root.lstat()
        if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid() or stat.S_IMODE(info.st_mode) & 0o077:
            raise ValueError("scratch root ownership mismatch")
        self.root_identity = (info.st_dev, info.st_ino)
        self.nonce = secrets.token_hex(24)
        self.marker = self.root / ".owner.json"
        self.marker_data = json_bytes({
            "version": 1, "nonce": self.nonce, "pid": os.getpid(),
            "uid": os.getuid(), "device": info.st_dev, "inode": info.st_ino,
        })
        write_new(self.marker, self.marker_data)
        self.lock_path = self.root / ".lifecycle.lock"
        self.lock = self.lock_path.open("x+b")
        fcntl.flock(self.lock.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        self.locked = True
        self.busy = False
        self.active = self.root / "active"
        self.donor = self.root / "donor"
        self.store = self.root / "store"
        self.journal_path = self.root / "journal.json"
        self.archive_path = self.store / "generation.zip"
        self.manifest_path = self.store / "manifest.json"
        self.active.mkdir()
        self.store.mkdir()
        self.write_journal("LIVE")

    @classmethod
    @contextmanager
    def owned(cls):
        if fcntl is None or os.name != "posix":
            raise RuntimeError("scratch lifecycle prototype requires POSIX flock/rename")
        with tempfile.TemporaryDirectory(prefix="cargo-slim-lifecycle-") as temp:
            lifecycle = cls(Path(temp), _FACTORY)
            try:
                yield lifecycle
            finally:
                lifecycle.close()

    def close(self) -> None:
        if self.locked:
            self.locked = False
            fcntl.flock(self.lock.fileno(), fcntl.LOCK_UN)
            self.lock.close()

    def assert_owned(self) -> None:
        info = self.root.lstat()
        if (not self.locked or self.lock.closed or not stat.S_ISDIR(info.st_mode)
                or (info.st_dev, info.st_ino) != self.root_identity or info.st_uid != os.getuid()
                or stat.S_IMODE(info.st_mode) & 0o077
                or not stat.S_ISREG(self.marker.lstat().st_mode)
                or self.marker.read_bytes() != self.marker_data):
            raise RuntimeError("scratch ownership/lock marker changed")
        lock_info = self.lock_path.lstat()
        opened = os.fstat(self.lock.fileno())
        if not stat.S_ISREG(lock_info.st_mode) or (lock_info.st_dev, lock_info.st_ino) != (opened.st_dev, opened.st_ino):
            raise RuntimeError("scratch lock path changed")

    def assert_direct_dir(self, path: Path) -> None:
        self.assert_owned()
        info = path.lstat()
        if (path.parent != self.root or not stat.S_ISDIR(info.st_mode)
                or path.resolve() != path or info.st_uid != os.getuid()):
            raise RuntimeError("scratch directory identity mismatch")

    def journal(self) -> dict:
        self.assert_owned()
        if not stat.S_ISREG(self.journal_path.lstat().st_mode):
            raise RuntimeError("scratch journal must be a regular file")
        value = json.loads(self.journal_path.read_bytes())
        if value.get("version") != 1 or value.get("nonce") != self.nonce:
            raise RuntimeError("scratch journal identity mismatch")
        return value

    def write_journal(self, state: str, **fields) -> None:
        self.assert_owned()
        old = self.journal() if self.journal_path.exists() else {
            "version": 1, "nonce": self.nonce, "sequence": 0,
        }
        new = {**old, **fields, "state": state, "sequence": old["sequence"] + 1}
        pending = self.root / (".journal-" + secrets.token_hex(8))
        write_new(pending, json_bytes(new))
        os.replace(pending, self.journal_path)
        fsync_dir(self.root)

    def require_quiescent(self, allowed: set[str]) -> dict:
        value = self.journal()
        if self.busy or value["state"] == "CHILD_RUNNING":
            raise RuntimeError("scratch child process state is live/unverified")
        if value["state"] not in allowed:
            raise RuntimeError(f"unexpected lifecycle state: {value['state']}")
        return value

    def run_child(self, command: list[str], *, cwd: Path, env: dict, timeout: int = 60,
                  monitor=None, on_started=None) -> tuple[str, str, float]:
        value = self.require_quiescent(LIVE_STATES)
        self.assert_direct_dir(self.active)
        if not cwd.resolve().is_relative_to(self.root):
            raise ValueError("child cwd must belong to scratch owner")
        self.write_journal("CHILD_RUNNING")
        self.busy = True
        proc = None
        start = time.perf_counter()
        try:
            # Share our lock descriptor with the controlled child. This is
            # cooperative guard only, not proof against arbitrary outsiders.
            proc = subprocess.Popen(command, cwd=cwd, env=env,
                                    stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                                    pass_fds=(self.lock.fileno(),), start_new_session=True)
            if on_started is not None:
                on_started(proc)
            if monitor is None:
                stdout, stderr = proc.communicate(timeout=timeout)
            else:
                while True:
                    remaining = timeout - (time.perf_counter() - start)
                    if remaining <= 0:
                        raise subprocess.TimeoutExpired(command, timeout)
                    try:
                        stdout, stderr = proc.communicate(timeout=min(2, remaining))
                        break
                    except subprocess.TimeoutExpired:
                        monitor(True)
                monitor(False)
            elapsed = time.perf_counter() - start
            if proc.returncode:
                raise RuntimeError(f"scratch child failed ({proc.returncode}): {stderr[-2000:]}")
        except BaseException:
            if proc is not None and proc.poll() is None:
                try:
                    os.killpg(proc.pid, signal.SIGTERM)
                except ProcessLookupError:
                    pass
                try:
                    proc.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    try:
                        os.killpg(proc.pid, signal.SIGKILL)
                    except ProcessLookupError:
                        pass
                    proc.wait()
            self.busy = False
            self.write_journal("CHILD_FAILED")
            raise
        self.busy = False
        self.write_journal(value["state"])
        return stdout, stderr, elapsed

    def expected_manifest(self) -> list[dict]:
        value = self.journal()
        self.assert_direct_dir(self.store)
        if not stat.S_ISREG(self.manifest_path.lstat().st_mode):
            raise RuntimeError("manifest path is not regular")
        content = self.manifest_path.read_bytes()
        if hash_bytes(content) != value.get("manifest_sha256"):
            raise RuntimeError("trusted manifest digest mismatch")
        manifest = json.loads(content)
        if manifest.get("version") != 1 or not isinstance(manifest.get("entries"), list):
            raise RuntimeError("manifest version/shape mismatch")
        return manifest["entries"]

    def verify_archive_identity(self) -> list[dict]:
        expected = self.expected_manifest()
        if not stat.S_ISREG(self.archive_path.lstat().st_mode) or archive.digest(self.archive_path) != self.journal().get("archive_sha256"):
            raise RuntimeError("archive digest mismatch")
        return expected

    def remove_owned_tree(self, name: str) -> None:
        """Only two disposable factory-created trees; never a caller path."""
        self.assert_owned()
        if name not in {"verify-stage", "donor"}:
            raise ValueError("no permission to release that directory")
        state = self.journal()["state"]
        if (name == "verify-stage" and state != "VERIFICATION_STAGE_READY") or (
            name == "donor" and state != "DONOR_RELEASE_PENDING"
        ):
            raise RuntimeError("disposable removal requires a durable verified release state")
        path = self.root / name
        self.assert_direct_dir(path)
        if archive.inventory(path) != self.verify_archive_identity():
            raise RuntimeError("disposable tree differs from verified durable archive")
        # This removal is explicitly limited to the unique, private fixture
        # we generated. The archive and trusted manifest are durable first.
        shutil.rmtree(path)
        fsync_dir(self.root)

    def footprint(self) -> dict:
        self.assert_owned()
        names = ("active", "donor", "verify-stage", "restore-stage", "store")
        for name in names:
            path = self.root / name
            if path.exists() or path.is_symlink():
                self.assert_direct_dir(path)
        parts = {name: bench.artifact_snapshot([self.root / name]) for name in names}
        recovery = sorted(path for path in self.root.iterdir()
                          if path.name.startswith("recovery-stage-"))
        for path in recovery:
            self.assert_direct_dir(path)
        dirs = [self.root / name for name in names if (self.root / name).is_dir()] + recovery
        combined = bench.artifact_snapshot(dirs)
        metadata = [path.lstat() for path in self.root.iterdir() if path.is_file() and not path.is_symlink()]
        combined["logical_bytes"] += sum(info.st_size for info in metadata)
        combined["unique_regular_files"] += len(metadata)
        if combined["allocated_bytes"] is not None and all(hasattr(info, "st_blocks") for info in metadata):
            combined["allocated_bytes"] += sum(info.st_blocks * 512 for info in metadata)
        else:
            combined["allocated_bytes"] = None
        return {"state": self.journal()["state"], "parts": parts,
                "artifact_store_live_donor_stage_and_state": combined,
                "whole_scratch": bench.artifact_snapshot([self.root])}

    @staticmethod
    def inject(failpoint, name: str) -> None:
        if failpoint:
            failpoint(name)

    def park(self, *, release_donor: bool = False, failpoint=None,
             expected_manifest_sha256: str | None = None) -> dict:
        self.require_quiescent({"LIVE"})
        self.assert_direct_dir(self.active)
        self.assert_direct_dir(self.store)
        if self.archive_path.exists() or self.manifest_path.exists() or self.donor.exists():
            raise RuntimeError("single-generation fixture refuses overwriting prior archive/donor")
        snapshots = {"live": self.footprint()}
        self.write_journal("ARCHIVING", release_donor=release_donor)
        codec = zipfile.ZIP_ZSTANDARD if hasattr(zipfile, "ZIP_ZSTANDARD") else zipfile.ZIP_DEFLATED
        name, level = ("zstd-3", 3) if codec != zipfile.ZIP_DEFLATED else ("deflate-5", 5)
        start = time.perf_counter()
        expected = archive.pack(self.active, self.archive_path, compression=codec, level=level)
        manifest = archive.manifest_bytes(expected)
        if expected_manifest_sha256 is not None and hash_bytes(manifest) != expected_manifest_sha256:
            # A caller may bind a separately verified closed generation.
            # Reject any change before staging, rename or donor release.
            raise RuntimeError("packed manifest differs from previously verified generation")
        archive.verify_payloads(self.archive_path, expected)
        write_new(self.manifest_path, manifest)
        sync_file(self.archive_path)
        fsync_dir(self.store)
        self.write_journal("ARCHIVE_VERIFIED", archive_sha256=archive.digest(self.archive_path),
                           manifest_sha256=hash_bytes(manifest), codec=name)
        pack_s = time.perf_counter() - start
        self.inject(failpoint, "after_archive_verified")
        stage = self.root / "verify-stage"
        start = time.perf_counter()
        archive.stage_restore(self.archive_path, stage, expected)
        sync_artifact_tree(stage)
        verify_stage_s = time.perf_counter() - start
        if archive.inventory(self.active) != expected:
            raise RuntimeError("original active tree changed during stage verification")
        self.write_journal("VERIFICATION_STAGE_READY")
        snapshots["archive_with_verified_stage_and_original"] = self.footprint()
        self.inject(failpoint, "after_verification_stage")
        self.remove_owned_tree("verify-stage")
        self.write_journal("PARKING")
        self.active.rename(self.donor)  # one atomic directory rename for both roots
        fsync_dir(self.root)
        self.inject(failpoint, "after_park_rename")
        self.write_journal("PARKED_WITH_DONOR")
        snapshots["parked_with_donor"] = self.footprint()
        if release_donor:
            if archive.inventory(self.donor) != self.verify_archive_identity():
                raise RuntimeError("donor differs from durable verified archive manifest")
            self.write_journal("DONOR_RELEASE_PENDING")
            self.inject(failpoint, "before_donor_release")
            self.remove_owned_tree("donor")
            self.inject(failpoint, "after_donor_release")
            self.write_journal("PARKED")
            snapshots["parked_archive_only"] = self.footprint()
        return {"codec": name, "pack_verify_sync_s": pack_s,
                "verification_stage_sync_s": verify_stage_s,
                "archive": archive.archive_sizes(self.archive_path, expected),
                "manifest_entries": len(expected), "snapshots": snapshots}

    def publish(self, stage: Path, expected: list[dict], failpoint=None) -> None:
        if self.active.exists() or self.active.is_symlink() or stage.parent != self.root:
            raise RuntimeError("refuse replacing an existing active tree")
        self.assert_direct_dir(stage)
        if archive.inventory(stage) != expected:
            raise RuntimeError("staged tree changed before publication")
        self.write_journal("PUBLISHING")
        stage.rename(self.active)  # target + build appear together
        fsync_dir(self.root)
        self.inject(failpoint, "after_publish_rename")
        if archive.inventory(self.active) != expected:
            raise RuntimeError("published tree differs from trusted manifest")
        self.write_journal("LIVE_RESTORED")

    def restore(self, failpoint=None, *, reuse_verified_inventory: bool = False) -> dict:
        self.require_quiescent({"PARKED", "PARKED_WITH_DONOR"})
        start_total = time.perf_counter()
        expected = self.verify_archive_identity()
        identity_s = time.perf_counter() - start_total
        stage = self.root / "restore-stage"
        self.write_journal("RESTORING")
        start = time.perf_counter()
        archive.stage_restore(self.archive_path, stage, expected)
        stage_s = time.perf_counter() - start
        sync_start = time.perf_counter()
        sync_artifact_tree(stage, expected if reuse_verified_inventory else None)
        sync_s = time.perf_counter() - sync_start
        self.inject(failpoint, "after_restore_stage")
        self.write_journal("STAGED_VERIFIED")
        staged = self.footprint()
        self.inject(failpoint, "after_restore_verified")
        publish_start = time.perf_counter()
        self.publish(stage, expected, failpoint)
        publish_s = time.perf_counter() - publish_start
        return {"restore_verify_sync_publish_s": time.perf_counter() - start,
                "restore_total_before_final_snapshot_s": time.perf_counter() - start_total,
                "restore_phases_s": {"archive_identity": identity_s, "stage_restore_and_verify": stage_s,
                                     "sync": sync_s, "publish": publish_s},
                "reuse_verified_inventory": reuse_verified_inventory,
                "staged": staged, "published": self.footprint()}

    def recover(self) -> str:
        """Same-owner rollback after injected interruption, not public restart API."""
        value = self.journal()
        if self.busy or value["state"] in {"CHILD_RUNNING", "CHILD_FAILED"}:
            raise RuntimeError("child state is unverified; refusing archive recovery")
        state = value["state"]
        if self.active.exists() or self.active.is_symlink():
            self.assert_direct_dir(self.active)
            if state in LIVE_STATES:
                return state
            if state == "PUBLISHING":
                if archive.inventory(self.active) != self.expected_manifest():
                    raise RuntimeError("partially published tree differs from manifest")
                self.write_journal("LIVE_RESTORED")
                return "LIVE_RESTORED"
            if state in {"ARCHIVING", "ARCHIVE_VERIFIED", "VERIFICATION_STAGE_READY", "PARKING"}:
                if "manifest_sha256" in value and archive.inventory(self.active) != self.expected_manifest():
                    raise RuntimeError("original active tree differs from manifest")
                self.write_journal("LIVE_ROLLED_BACK")
                return "LIVE_ROLLED_BACK"
            raise RuntimeError("unexpected active tree; refusing overwrite")
        expected = self.expected_manifest()
        # If an intact donor remains, recover it without trusting the archive.
        intact_donor = False
        if self.donor.is_dir() and not self.donor.is_symlink():
            try:
                self.assert_direct_dir(self.donor)
                intact_donor = archive.inventory(self.donor) == expected
            except (ValueError, OSError, RuntimeError):
                intact_donor = False
        if intact_donor:
            self.donor.rename(self.active)
            fsync_dir(self.root)
        else:
            # A release may have been interrupted partway through our own
            # donor removal. Never trust or delete that partial tree again.
            expected = self.verify_archive_identity()
            stage = self.root / ("recovery-stage-" + secrets.token_hex(8))
            archive.stage_restore(self.archive_path, stage, expected)
            sync_artifact_tree(stage)
            if self.active.exists():
                raise RuntimeError("unexpected active destination during rollback")
            stage.rename(self.active)
            fsync_dir(self.root)
        if archive.inventory(self.active) != expected:
            raise RuntimeError("rollback tree differs from trusted manifest")
        self.write_journal("LIVE_ROLLED_BACK")
        return "LIVE_ROLLED_BACK"


def debug_map(lifecycle: ScratchLifecycle, binary: str, cwd: Path, env: dict) -> dict | None:
    tool = shutil.which("dsymutil") if platform.system() == "Darwin" else None
    if not tool:
        return None
    stdout, _, _ = lifecycle.run_child([tool, "--dump-debug-map", binary], cwd=cwd, env=env)
    if "objects:" not in stdout or not stdout.count("filename:"):
        raise RuntimeError("read-only Mach-O debug-map output missing")
    return {"sha256": hash_bytes(stdout.encode()), "lines": len(stdout.splitlines()),
            "object_filename_entries": stdout.count("filename:")}


def fixture(pin: str, functions: int, demonstrate_idle: bool) -> dict:
    with ScratchLifecycle.owned() as lifecycle:
        root = lifecycle.root
        cargo, rustc = bench.installed_toolchain(pin, root)
        workspace = root / "workspace"
        source = bench.create_workspace(workspace, functions)
        source.write_bytes(archive.session_source(functions, bench.OFFSET))
        original = source.read_bytes()
        target, build = lifecycle.active / "target", lifecycle.active / "build"
        incremental = build / "debug/incremental"
        env = bench.clean_environment(root / "cargo-home", target, rustc)
        env["CARGO_BUILD_BUILD_DIR"] = str(build)
        lifecycle.run_child([str(cargo), "generate-lockfile", "--offline"], cwd=workspace, env=env)
        phases = []
        park_report = restore_report = None
        debug_report = None
        for phase in bench.PHASES:
            if phase == "edit":
                source.write_bytes(archive.session_source(functions, bench.EDIT_OFFSET))
            elif phase == "revert":
                source.write_bytes(original)
            with ExitStack() as stack:
                prior = archive.product_witnesses(incremental, stack) if phase in {"edit", "revert"} else None
                stdout, stderr, elapsed = lifecycle.run_child(
                    [str(cargo), "build", "--offline", "--locked", "--message-format=json", "-vv"],
                    cwd=workspace, env=env,
                )
                units = bench.artifacts(stdout)
                if {unit["target"]["name"] for unit in units} != {"slim_bench_lib", "slim-bench-app"}:
                    raise RuntimeError("missing fixture artifact")
                compiled = sum(not unit["fresh"] for unit in units)
                if compiled != (0 if phase == "warm" else 2):
                    raise RuntimeError(f"unexpected fixture freshness in {phase}")
                if phase != "warm" and ("debuginfo=2" not in stderr or f"incremental={incremental}" not in stderr):
                    raise RuntimeError("fixture full debug/incremental flags missing")
                paths = [unit["executable"] for unit in units if unit.get("executable")]
                if len(paths) != 1:
                    raise RuntimeError("fixture executable missing")
                result, _, _ = lifecycle.run_child([paths[0]], cwd=workspace, env=env)
                expected = archive.expected_checksum(functions, bench.EDIT_OFFSET if phase == "edit" else bench.OFFSET)
                if result.strip() != str(expected):
                    raise RuntimeError("fixture checksum mismatch")
                row = {"phase": phase, "compiled_units": compiled, "wall_s": elapsed, "checksum": expected,
                       "active_artifacts": bench.artifact_snapshot([target, build])}
                if prior is not None:
                    row["work_product_continuity"] = archive.continuity(prior, incremental)
                phases.append(row)
            if phase == "clean":
                before_debug = debug_map(lifecycle, paths[0], workspace, env)
                park_report = lifecycle.park(release_donor=demonstrate_idle)
                restore_report = lifecycle.restore()
                after_debug = debug_map(lifecycle, paths[0], workspace, env)
                if before_debug != after_debug:
                    raise RuntimeError("Mach-O debug map changed after park/restore")
                debug_report = {"before": before_debug, "after": after_debug,
                                "identical": before_debug is not None}
        return {"scope": "factory-owned scratch only, cooperative lock, same-path single-dir publication, not production eviction",
                "cargo": bench.run([str(cargo), "--version"], cwd=root).stdout.strip(),
                "rustc": bench.run([str(rustc), "--version"], cwd=root).stdout.strip(),
                "functions": functions, "demonstrate_idle": demonstrate_idle,
                "park": park_report, "restore": restore_report, "debug_map": debug_report, "phases": phases,
                "final_footprint": lifecycle.footprint()}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--toolchain", required=True, help="already installed native Rust toolchain")
    parser.add_argument("--functions", type=int, choices=range(8, 65), default=16)
    parser.add_argument("--demonstrate-idle", action="store_true",
                        help="release ONLY our disposable verified scratch donor before restoring")
    args = parser.parse_args()
    print(json.dumps(fixture(args.toolchain, args.functions, args.demonstrate_idle), indent=2))


if __name__ == "__main__":
    main()
