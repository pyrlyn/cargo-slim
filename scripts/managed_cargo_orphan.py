#!/usr/bin/env python3
"""Controlled real Cargo controller-exit experiment, factory scratch only.

A dedicated watcher launches Cargo with the inherited lock FD, closes its
own copy without unlocking, and waits for Cargo's actual result. The
controller exits only when our generated build.rs has signalled readiness.
No arbitrary paths, user processes, compilation targets or archive actions.
"""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import secrets
import subprocess
import sys
import tempfile
import time

import bench_stock as bench
import managed_fixture_execution as fixture
import scratch_lifecycle as life
import scratch_restart as restart

BUILD_RS = b'''
use std::{env, fs, mem::ManuallyDrop, os::{fd::FromRawFd, unix::fs::MetadataExt},
          path::PathBuf, process, thread, time::{Duration, Instant}};
unsafe extern "C" { fn fcntl(fd: i32, cmd: i32, ...) -> i32; }
fn inherited_exact_fd() -> bool {
    let fd: i32 = env::var("SLIM_FIXTURE_LOCK_FD").unwrap().parse().unwrap();
    let dev: u64 = env::var("SLIM_FIXTURE_LOCK_DEV").unwrap().parse().unwrap();
    let ino: u64 = env::var("SLIM_FIXTURE_LOCK_INO").unwrap().parse().unwrap();
    // F_GETFD=1 on the supported Darwin/Linux native hosts. Inspect only;
    // do not acquire, duplicate, unlock or close the inherited descriptor.
    if unsafe { fcntl(fd, 1) } < 0 { return false; }
    let file = ManuallyDrop::new(unsafe { fs::File::from_raw_fd(fd) });
    file.metadata().map(|m| m.dev() == dev && m.ino() == ino).unwrap_or(false)
}
fn main() {
    let root = PathBuf::from(env::var_os("TMPDIR").expect("private TMPDIR"));
    fs::write(root.join("orphan-build-ready"), format!("{} {}", process::id(), inherited_exact_fd())).unwrap();
    let until = Instant::now() + Duration::from_secs(10);
    while !root.join("orphan-build-release").exists() {
        assert!(Instant::now() < until, "controlled build script wait timed out");
        thread::sleep(Duration::from_millis(20));
    }
    fs::write(root.join("orphan-build-done"), b"done").unwrap();
}
'''


def paths(root: Path) -> dict:
    tmp = fixture.fixture_dirs(root)["tmp"]
    return {name: tmp / name for name in ("orphan-build-ready", "orphan-build-release",
            "orphan-build-done", "orphan-watcher-started", "orphan-watcher-result",
            "orphan-cargo-out", "orphan-cargo-err")}


def wait_for(path: Path, seconds: float, process=None) -> None:
    until = time.monotonic() + seconds
    while not path.exists():
        if process is not None and process.poll() is not None:
            raise RuntimeError("controlled worker exited before readiness")
        if time.monotonic() >= until:
            raise RuntimeError("controlled fixture readiness timed out")
        time.sleep(.02)


def verify(cap: dict, root: Path) -> tuple[Path, Path]:
    dirs = fixture.fixture_dirs(root)
    if {k: list(fixture.ensure_private_directory(p)) for k, p in dirs.items()} != cap["directories"]:
        raise RuntimeError("bound fixture directories changed")
    source = dirs["source"]
    if set(p.name for p in source.iterdir()) != {"Cargo.toml", "Cargo.lock", "src", "build.rs"}:
        raise RuntimeError("unexpected fixture source contents")
    if set(p.name for p in dirs["source_src"].iterdir()) != {"main.rs"}:
        raise RuntimeError("unexpected fixture source tree")
    for path, value in ((source/"Cargo.toml", fixture.MANIFEST), (source/"Cargo.lock", fixture.LOCK),
                         (source/"build.rs", BUILD_RS), (dirs["source_src"]/"main.rs", fixture.source(42))):
        fixture.check_regular(path)
        if path.read_bytes() != value:
            raise RuntimeError("controlled fixture source changed")
    for parent in (source, *source.parents, dirs["cargo_home"]):
        for name in ("config", "config.toml"):
            path = parent / ".cargo" / name if parent != dirs["cargo_home"] else parent / name
            if path.exists() or path.is_symlink():
                raise RuntimeError("ambient Cargo config refused")
    tools = cap["toolchain"]
    cargo, rustc = Path(tools["cargo"]), Path(tools["rustc"])
    if fixture.verify_toolchain(cargo, rustc, tools["release"], root) != tools:
        raise RuntimeError("bound native toolchain changed")
    return cargo, rustc


def read_record(path: Path) -> dict:
    fixture.check_regular(path)
    return json.loads(path.read_bytes())


def publish_record(path: Path, value: dict) -> None:
    pending = path.with_name(path.name + ".pending")
    if path.exists() or path.is_symlink():
        raise RuntimeError("watcher result already exists")
    life.write_new(pending, life.json_bytes(value))
    os.rename(pending, path)
    life.fsync_dir(path.parent)


def watcher(cap: dict, fd: int) -> None:
    # This process must not retain the lock itself after launching Cargo.
    root = Path(cap["owner"]["paths"]["root"])
    if (not root.name.startswith("cargo-slim-lifecycle-") or cap["owner"]["paths"] != restart.paths(root)
            or list(fixture.ensure_private_directory(root)) != cap["owner"]["root_identity"]):
        raise RuntimeError("watcher fixture root identity mismatch")
    lock = root / ".lifecycle.lock"
    identity = os.fstat(fd)
    if [identity.st_dev, identity.st_ino] != cap["owner"]["lock_identity"]:
        raise RuntimeError("watcher inherited wrong descriptor")
    current = lock.lstat()
    if (current.st_dev, current.st_ino) != (identity.st_dev, identity.st_ino):
        raise RuntimeError("watcher lock path changed")
    if (root / ".owner.json").read_bytes() != cap["owner"]["marker"].encode():
        raise RuntimeError("watcher owner marker changed")
    cargo, rustc = verify(cap, root)
    p = paths(root)
    env = fixture.fixed_env(root, rustc)
    env.update(SLIM_FIXTURE_LOCK_FD=str(fd), SLIM_FIXTURE_LOCK_DEV=str(identity.st_dev),
               SLIM_FIXTURE_LOCK_INO=str(identity.st_ino))
    child = subprocess.Popen(fixture.command_for("clean", cargo, root), cwd=fixture.fixture_dirs(root)["source"],
                             env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                             pass_fds=(fd,), start_new_session=True)
    os.close(fd)  # no LOCK_UN; Cargo now owns its inherited copy if retained
    publish_record(p["orphan-watcher-started"], {"run_id": cap["run_id"],
                  "cargo_pid": child.pid, "watcher_lock_copy_closed": True})
    # Controlled build.rs has a bounded wait. If the process unexpectedly
    # hangs, retain scratch and don't certify completion.
    stdout, stderr = child.communicate(timeout=45)
    life.write_new(p["orphan-cargo-out"], stdout)
    life.write_new(p["orphan-cargo-err"], stderr)
    publish_record(p["orphan-watcher-result"], {"run_id": cap["run_id"],
                   "returncode": child.returncode, "stdout_sha256": life.hash_bytes(stdout),
                   "stderr_sha256": life.hash_bytes(stderr), "cargo_pid": child.pid,
                   "watcher_lock_copy_closed": True})


def controller(cap: dict) -> None:
    owner = restart.reopen_fixture(cap["owner"], life._FACTORY)
    owner.require_quiescent({"LIVE"})
    verify(cap, owner.root)
    owner.write_journal("CHILD_RUNNING", controlled_orphan_run_id=cap["run_id"])
    launch = subprocess.Popen([sys.executable, str(Path(__file__).resolve()), "--watcher-fd", str(owner.lock.fileno())],
                              stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                              pass_fds=(owner.lock.fileno(),), start_new_session=True)
    launch.stdin.write(life.json_bytes(cap))
    launch.stdin.close()
    p = paths(owner.root)
    wait_for(p["orphan-watcher-started"], 10, launch)
    wait_for(p["orphan-build-ready"], 10, launch)
    if p["orphan-build-done"].exists() or p["orphan-build-release"].exists() or launch.poll() is not None:
        raise RuntimeError("controlled build not waiting at exit boundary")
    # Exit only this owned controller, no signal to Cargo or user processes.
    os._exit(76)


def validate(cap: dict) -> dict:
    owner = restart.reopen_fixture(cap["owner"], life._FACTORY)
    try:
        state = owner.journal()
        if state["state"] != "CHILD_RUNNING" or state.get("controlled_orphan_run_id") != cap["run_id"]:
            raise RuntimeError("orphan journal identity mismatch")
        # A regular restart must still refuse while completion is unverified.
        if restart.observe(owner)["planned_action"] != "blocked_unverified_child":
            raise RuntimeError("unverified child was not blocked")
        cargo, rustc = verify(cap, owner.root)
        del cargo
        p = paths(owner.root)
        done = read_record(p["orphan-watcher-result"])
        started = read_record(p["orphan-watcher-started"])
        if (done["run_id"] != cap["run_id"] or started["run_id"] != cap["run_id"]
                or done["cargo_pid"] != started["cargo_pid"] or done["returncode"] != 0
                or not done["watcher_lock_copy_closed"] or not p["orphan-build-done"].is_file()):
            raise RuntimeError("controlled Cargo completion not verified")
        stdout, stderr = p["orphan-cargo-out"].read_bytes(), p["orphan-cargo-err"].read_bytes()
        if life.hash_bytes(stdout) != done["stdout_sha256"] or life.hash_bytes(stderr) != done["stderr_sha256"]:
            raise RuntimeError("watcher output changed")
        units = bench.artifacts(stdout.decode())
        fixture.validate_outputs(units, owner.root)
        script_outputs = [event["out_dir"] for line in stdout.decode().splitlines() if line.startswith("{")
                          if (event := json.loads(line)).get("reason") == "build-script-executed"]
        if len(script_outputs) != 1:
            raise RuntimeError("expected one controlled build-script result")
        fixture.validate_outputs([{"filenames": script_outputs}], owner.root)
        actual = [u for u in units if u.get("executable") and u["target"]["name"] == "managed_fixture"]
        if len(actual) != 1 or actual[0]["profile"]["debuginfo"] != 2 or actual[0]["fresh"]:
            raise RuntimeError("unexpected managed Cargo artifact")
        dirs = fixture.fixture_dirs(owner.root)
        lines = [line for line in stderr.decode().splitlines() if "--crate-name managed_fixture " in line]
        if not any("debuginfo=2" in line and f"incremental={dirs['build']/'debug/incremental'}" in line for line in lines):
            raise RuntimeError("full debug/incremental invocation missing")
        # Verify the known generated binary while the newly acquired lock
        # is held; normal recovery remains unavailable on uncertain state.
        child = subprocess.run([actual[0]["executable"]], cwd=dirs["source"],
                               env=fixture.fixed_env(owner.root, rustc), pass_fds=(owner.lock.fileno(),),
                               capture_output=True, text=True, timeout=15)
        if child.returncode or child.stdout.strip() != "42":
            raise RuntimeError("controlled orphan artifact checksum failed")
        # Only this special fixture protocol, with trusted watcher result
        # and positive lock observation, can advance its own journal.
        if cap["live_lock_refused"] and cap["build_script_inherited_exact_lock_fd"]:
            owner.write_journal("LIVE", controlled_orphan_verified=True)
        return {"cargo_exit": done["returncode"], "artifact_units": len(units),
                "full_debug_incremental": True, "all_artifact_paths_bound": True,
                "checksum": 42, "regular_restart_refused_unverified_child": True,
                "journal_state": owner.journal()["state"],
                "artifact_union": bench.artifact_snapshot([dirs["build"], dirs["target"]])}
    finally:
        owner.close()


def invoke(cap: dict, mode: str, expected: int) -> dict | None:
    result = subprocess.run([sys.executable, str(Path(__file__).resolve()), "--worker", mode],
                            input=json.dumps(cap), text=True, capture_output=True, timeout=25, close_fds=True)
    if result.returncode != expected:
        raise RuntimeError("controlled worker did not reach expected state: " + result.stderr[-1000:])
    return json.loads(result.stdout) if expected == 0 else None


def run(pin: str) -> dict:
    temp = tempfile.TemporaryDirectory(prefix="cargo-slim-lifecycle-", delete=False)
    owner = life.ScratchLifecycle(Path(temp.name), life._FACTORY)
    try:
        cap = fixture.create_fixture(owner, pin)
        dirs = fixture.fixture_dirs(owner.root)
        (dirs["source"] / "build.rs").write_bytes(BUILD_RS)
        cap["run_id"] = secrets.token_hex(16)
        owner.close()
        invoke(cap, "controller", 76)
        p = paths(owner.root)
        started = read_record(p["orphan-watcher-started"])
        if (started["run_id"] != cap["run_id"] or not started["watcher_lock_copy_closed"]
                or p["orphan-build-done"].exists() or p["orphan-watcher-result"].exists()):
            raise RuntimeError("live orphan observation boundary missing")
        # Read-only process existence checks for our own generated PIDs;
        # no signal is delivered (signal 0), no user processes touched.
        build_pid, inherited = p["orphan-build-ready"].read_text().split()
        if inherited not in {"true", "false"}:
            raise RuntimeError("invalid build-script descriptor observation")
        os.kill(started["cargo_pid"], 0)
        os.kill(int(build_pid), 0)
        refused = False
        try:
            competing = restart.reopen_fixture(cap["owner"], life._FACTORY)
        except BlockingIOError:
            refused = True
        else:
            try:
                if restart.observe(competing)["planned_action"] != "blocked_unverified_child":
                    raise RuntimeError("unverified child not blocked despite missing lock")
            finally:
                competing.close()
        if p["orphan-build-done"].exists() or p["orphan-watcher-result"].exists():
            raise RuntimeError("controlled process exited before lock observation finished")
        cap["live_lock_refused"] = refused
        cap["build_script_inherited_exact_lock_fd"] = inherited == "true"
        life.write_new(p["orphan-build-release"], b"release")
        wait_for(p["orphan-watcher-result"], 30)
        validated = invoke(cap, "validate", 0)
        verified_lock = refused and inherited == "true"
        if verified_lock:
            final = restart.reopen_fixture(cap["owner"], life._FACTORY)
            try:
                final.require_quiescent({"LIVE"})
            finally:
                final.close()
            temp.cleanup()
        return {"scope": "controlled factory-only actual Cargo/build.rs; no user workspace or production recovery",
                "toolchain": {k: v for k, v in cap["toolchain"].items() if k not in {"cargo", "rustc"}},
                "controller_exit_code": 76, "watcher_lock_copy_closed": True,
                "actual_cargo_and_build_script_alive_at_observation": True,
                "independent_lock_refused_after_controller_exit": refused,
                "build_script_inherited_exact_lock_fd": inherited == "true",
                "validated": validated, "factory_cleanup_after_verified_success": verified_lock,
                "production_descendant_quiescence_proven": False}
    finally:
        owner.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--toolchain")
    parser.add_argument("--worker", choices=("controller", "validate"), help=argparse.SUPPRESS)
    parser.add_argument("--watcher-fd", type=int, help=argparse.SUPPRESS)
    args = parser.parse_args()
    if args.watcher_fd is not None:
        if args.toolchain or args.worker:
            parser.error("internal watcher capability only")
        watcher(json.load(sys.stdin), args.watcher_fd)
    elif args.worker:
        if args.toolchain:
            parser.error("internal controller capability only")
        cap = json.load(sys.stdin)
        if args.worker == "controller":
            controller(cap)
        else:
            print(json.dumps(validate(cap)))
    elif args.toolchain:
        print(json.dumps(run(args.toolchain), indent=2))
    else:
        parser.error("explicit installed --toolchain required")
