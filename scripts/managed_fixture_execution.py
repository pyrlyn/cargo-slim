#!/usr/bin/env python3
"""Factory-owned synthetic managed stock Cargo execution gate, no user enrollment.

No arbitrary root, source, toolchain binary path, extra Cargo args, park or
delete command. The coordinator generates a dependency-free fixture; each
operation runs in a separately started interpreter holding the fixture lock.
"""
from __future__ import annotations

import argparse
from contextlib import ExitStack
import hashlib
import json
import os
import platform
try:
    import pwd
except ImportError:
    pwd = None
from pathlib import Path
import re
import stat
import subprocess
import sys
import tempfile

import bench_stock as bench
import bench_session_archive as archive
import scratch_lifecycle as life
import scratch_restart as restart

MANIFEST = b'''[package]
name = "managed_fixture"
version = "0.1.0"
edition = "2021"
[profile.dev]
debug = 2
incremental = true
[profile.test]
debug = 2
incremental = true
'''
LOCK = b'''version = 4
[[package]]
name = "managed_fixture"
version = "0.1.0"
'''
PHASES = ("clean", "warm", "edit", "revert", "test")


def source(value: int) -> bytes:
    return (f"fn number() -> u64 {{ {value} }}\n"
            'fn main() { println!("{}", number()); }\n'
            f"#[test] fn checksum() {{ assert_eq!(number(), {value}); }}\n").encode()


def sha(path: Path) -> str:
    with path.open("rb") as file:
        return hashlib.file_digest(file, "sha256").hexdigest()


def ensure_private_directory(path: Path) -> tuple[int, int]:
    info = path.lstat()
    if (not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid()
            or info.st_mode & 0o077 or path.resolve() != path):
        raise RuntimeError("fixture directory identity/permissions mismatch")
    return info.st_dev, info.st_ino


def fixture_dirs(root: Path) -> dict[str, Path]:
    return {"source": root / "workspace", "source_src": root / "workspace/src",
            "build": root / "active/build", "target": root / "active/target",
            "cargo_home": root / "cargo-home", "home": root / "home", "tmp": root / "tmp"}


def fixed_env(root: Path, rustc: Path) -> dict[str, str]:
    dirs = fixture_dirs(root)
    return {"PATH": "/usr/bin:/bin:/usr/sbin:/sbin", "HOME": str(dirs["home"]),
            "TMPDIR": str(dirs["tmp"]), "LANG": "C", "LC_ALL": "C",
            "CARGO_HOME": str(dirs["cargo_home"]), "CARGO_TARGET_DIR": str(dirs["target"]),
            "CARGO_BUILD_BUILD_DIR": str(dirs["build"]), "CARGO_NET_OFFLINE": "true",
            "CARGO_BUILD_JOBS": "1", "RUSTC": str(rustc)}


def installed_pair(pin: str) -> tuple[Path, Path]:
    if pwd is None:
        raise RuntimeError("POSIX account lookup required")
    if re.fullmatch(r"1\.\d+\.\d+", pin) is None:
        raise ValueError("select an already installed stable numeric Rust release")
    arch = {"arm64": "aarch64", "aarch64": "aarch64", "x86_64": "x86_64"}.get(platform.machine())
    os_part = {"Darwin": "apple-darwin", "Linux": "unknown-linux-gnu"}.get(platform.system())
    if not arch or not os_part:
        raise RuntimeError("fixture toolchain lookup not supported on this host")
    # No ambient PATH, HOME, RUSTUP_HOME or rustup invocation. Use the
    # existing conventional per-account native installation; no install.
    home = Path(pwd.getpwuid(os.getuid()).pw_dir).resolve()
    binary_dir = home / ".rustup/toolchains" / f"{pin}-{arch}-{os_part}" / "bin"
    cargo, rustc = binary_dir / "cargo", binary_dir / "rustc"
    if not all(p.is_file() and p.resolve() == p for p in (cargo, rustc)):
        raise RuntimeError("already installed native stock toolchain not found")
    return cargo, rustc


def verify_toolchain(cargo: Path, rustc: Path, pin: str, root: Path) -> dict:
    if (cargo, rustc) != installed_pair(pin):
        raise RuntimeError("toolchain paths do not match existing native installation")
    if (not cargo.is_absolute() or not rustc.is_absolute() or cargo.parent != rustc.parent
            or cargo.name != "cargo" or rustc.name != "rustc"
            or cargo.parent.name != "bin" or cargo.resolve() != cargo or rustc.resolve() != rustc):
        raise RuntimeError("expected installed native stock toolchain pair")
    env = fixed_env(root, rustc)
    cargo_version = bench.run([str(cargo), "--version"], cwd=root, env=env).stdout.strip()
    rustc_version = bench.run([str(rustc), "--version", "--verbose"], cwd=root, env=env).stdout.strip()
    sysroot = Path(bench.run([str(rustc), "--print", "sysroot"], cwd=root, env=env).stdout.strip()).resolve()
    if (not cargo_version.startswith(f"cargo {pin} ") or not rustc_version.startswith(f"rustc {pin} ")
            or sysroot != cargo.parent.parent):
        raise RuntimeError("toolchain version/sysroot mismatch")
    return {"release": pin, "cargo": str(cargo), "rustc": str(rustc),
            "cargo_sha256": sha(cargo), "rustc_sha256": sha(rustc),
            "cargo_version": cargo_version, "rustc_version": rustc_version}


def create_fixture(owner: life.ScratchLifecycle, pin: str) -> dict:
    owner.require_quiescent({"LIVE"})
    dirs = fixture_dirs(owner.root)
    for path in dirs.values():
        path.mkdir(mode=0o700, exist_ok=False)
    (dirs["source"] / "Cargo.toml").write_bytes(MANIFEST)
    (dirs["source"] / "Cargo.lock").write_bytes(LOCK)
    (dirs["source_src"] / "main.rs").write_bytes(source(42))
    cargo, rustc = installed_pair(pin)
    tools = verify_toolchain(cargo.resolve(), rustc.resolve(), pin, owner.root)
    owner.write_journal("LIVE", fixture_next_phase=PHASES[0])
    return {"owner": restart.capability(owner),
            "directories": {k: list(ensure_private_directory(p)) for k, p in dirs.items()},
            "toolchain": tools}


def command_for(phase: str, cargo: Path, root: Path) -> list[str]:
    if phase not in PHASES:
        raise ValueError("only fixed build/test fixture phases")
    operation = "test" if phase == "test" else "build"
    return [str(cargo), operation, "--offline", "--locked", "--manifest-path",
            str(fixture_dirs(root)["source"] / "Cargo.toml"), "--message-format=json", "-vv"]


def verify_source_paths(root: Path) -> None:
    dirs = fixture_dirs(root)
    src = dirs["source"]
    if set(p.name for p in src.iterdir()) != {"Cargo.toml", "Cargo.lock", "src"}:
        raise RuntimeError("fixture source changed or contains unapproved configuration")
    if set(p.name for p in dirs["source_src"].iterdir()) != {"main.rs"}:
        raise RuntimeError("fixture source tree changed")
    for file, expected in ((src / "Cargo.toml", MANIFEST), (src / "Cargo.lock", LOCK)):
        check_regular(file)
        if file.read_bytes() != expected:
            raise RuntimeError("fixture manifest or lock changed")
    check_regular(dirs["source_src"] / "main.rs")
    # Cargo discovers ancestor config independently of CARGO_HOME. Never
    # inspect contents or inherit such config in this fixture.
    for parent in (src, *src.parents, dirs["cargo_home"]):
        for name in ("config", "config.toml"):
            path = parent / ".cargo" / name if parent != dirs["cargo_home"] else parent / name
            if path.exists() or path.is_symlink():
                raise RuntimeError("unexpected Cargo configuration")
    for path in (dirs["cargo_home"] / "config", dirs["cargo_home"] / "config.toml"):
        if path.exists() or path.is_symlink():
            raise RuntimeError("unexpected private Cargo configuration")


def check_regular(path: Path) -> None:
    info = path.lstat()
    if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid()
            or info.st_nlink != 1 or path.resolve() != path):
        raise RuntimeError("fixture file is not a private regular file")


def validate_outputs(units: list[dict], root: Path) -> None:
    dirs = fixture_dirs(root)
    for unit in units:
        for value in [*unit.get("filenames", []), unit.get("executable")]:
            if value is None:
                continue
            path = Path(value)
            if (not path.is_absolute() or not path.exists()
                    or not any(path.resolve().is_relative_to(dirs[k]) for k in ("build", "target"))):
                raise RuntimeError("compiler artifact path escapes managed roots")


def probe_actual_child_lock(owner: life.ScratchLifecycle, proc: subprocess.Popen) -> bool:
    # A separate interpreter opens the same inode with an independent FD
    # while the actual Cargo process is running. No inherited lock in the
    # observer. This proves cooperative controller exclusion, not Cargo's
    # behavior after the controller itself dies.
    if proc.poll() is not None:
        raise RuntimeError("Cargo process ended before lock observation")
    script = (
        "import fcntl,sys; f=open(sys.argv[1],'rb'); "
        "\ntry: fcntl.flock(f.fileno(),fcntl.LOCK_EX|fcntl.LOCK_NB)"
        "\nexcept BlockingIOError: sys.exit(0)"
        "\nelse: sys.exit(3)"
    )
    result = subprocess.run([sys.executable, "-c", script, str(owner.lock_path)],
                            capture_output=True, text=True, timeout=5, close_fds=True)
    if result.returncode != 0 or proc.poll() is not None:
        raise RuntimeError("independent live Cargo lock observation failed")
    return True


def execute_phase(cap: dict, phase: str) -> dict:
    if phase not in PHASES:
        raise ValueError("unsupported fixture operation")
    owner = restart.reopen_fixture(cap["owner"], life._FACTORY)
    try:
        journal = owner.require_quiescent(life.LIVE_STATES)
        if journal.get("fixture_next_phase") != phase:
            raise RuntimeError("fixture phase out of order")
        dirs = fixture_dirs(owner.root)
        if {k: list(ensure_private_directory(p)) for k, p in dirs.items()} != cap["directories"]:
            raise RuntimeError("fixture path identity changed")
        verify_source_paths(owner.root)
        tools = cap["toolchain"]
        cargo, rustc = Path(tools["cargo"]), Path(tools["rustc"])
        if verify_toolchain(cargo, rustc, tools["release"], owner.root) != tools:
            raise RuntimeError("installed toolchain changed")
        main = dirs["source_src"] / "main.rs"
        expected_before = source(43 if phase == "revert" else 42)
        if main.read_bytes() != expected_before:
            raise RuntimeError("fixture source differs from expected phase")
        if phase == "edit":
            main.write_bytes(source(43))
        elif phase == "revert":
            main.write_bytes(source(42))
        env = fixed_env(owner.root, rustc)
        command = command_for(phase, cargo, owner.root)
        observed_lock = None
        def started(proc):
            nonlocal observed_lock
            observed_lock = probe_actual_child_lock(owner, proc)
        incremental = dirs["build"] / "debug/incremental"
        with ExitStack() as stack:
            prior = archive.product_witnesses(incremental, stack) if cap.get("observe_products") and phase in {"edit", "revert"} else None
            out, err, wall = owner.run_child(command, cwd=dirs["source"], env=env, timeout=60,
                                             on_started=started if phase == "clean" and cap.get("observe_live_cargo_lock") else None)
            continuity = archive.continuity(prior, incremental) if prior is not None else None
        units = bench.artifacts(out)
        if len(units) != 1 or units[0]["target"]["name"] != "managed_fixture":
            raise RuntimeError("unexpected fixture artifacts")
        validate_outputs(units, owner.root)
        unit = units[0]
        if bool(unit["fresh"]) != (phase == "warm") or unit["profile"]["debuginfo"] != 2:
            raise RuntimeError("unexpected fixture profile/freshness")
        rustc_observed = None if phase == "warm" else ("debuginfo=2" in err and
                           f"incremental={dirs['build'] / 'debug/incremental'}" in err)
        if rustc_observed is False:
            raise RuntimeError("full debug/incremental compiler flags missing")
        if phase == "test":
            if "test result: ok. 1 passed; 0 failed;" not in out:
                raise RuntimeError("fixture libtest result missing")
            checksum = None
        else:
            runtime, _, _ = owner.run_child([unit["executable"]], cwd=dirs["source"], env=env)
            checksum = 43 if phase == "edit" else 42
            if runtime.strip() != str(checksum):
                raise RuntimeError("managed fixture checksum mismatch")
        verify_source_paths(owner.root)
        next_index = PHASES.index(phase) + 1
        fields = {"fixture_next_phase": PHASES[next_index] if next_index < len(PHASES) else "complete"}
        clean_manifest_sha256 = None
        if phase == "clean" and cap.get("observe_products"):
            clean_manifest_sha256 = life.hash_bytes(archive.manifest_bytes(archive.inventory(owner.active)))
            fields["fixture_clean_manifest_sha256"] = clean_manifest_sha256
        owner.write_journal("LIVE", **fields)
        return {"phase": phase, "compiled": not unit["fresh"], "wall_s": wall,
                "full_debug_incremental_flags_observed": rustc_observed,
                "checksum": checksum, "test_passed": phase == "test",
                "artifact_paths_within_bound_roots": True,
                "independent_lock_refused_while_actual_cargo_running": observed_lock,
                "work_product_continuity": continuity,
                "clean_manifest_sha256": clean_manifest_sha256,
                "artifact_union": bench.artifact_snapshot([dirs["build"], dirs["target"]]),
                "journal_state": owner.journal()["state"]}
    except BaseException:
        # A verified fixture that fails a validation must not be treated as
        # a usable next-phase generation. Existing unverified child journal
        # state is left intact.
        if owner.journal()["state"] in life.LIVE_STATES:
            owner.write_journal("CHILD_FAILED", fixture_validation_failed=True)
        raise
    finally:
        owner.close()


def worker(cap: dict, phase: str) -> dict:
    result = subprocess.run([sys.executable, str(Path(__file__).resolve()), "--fixture-worker", phase],
                            input=json.dumps(cap), text=True, capture_output=True,
                            timeout=120, close_fds=True)
    if result.returncode:
        raise RuntimeError("independent fixture worker failed: " + result.stderr[-1000:])
    return json.loads(result.stdout)


def run_fixture(pin: str) -> dict:
    # No arbitrary root; retain only our newly generated scratch on failure.
    # In particular, a controller timeout must not clean a possibly live
    # orphan child tree. Successful factory cleanup requires fresh lock
    # and final durable journal confirmation.
    temp = tempfile.TemporaryDirectory(prefix="cargo-slim-lifecycle-", delete=False)
    owner = life.ScratchLifecycle(Path(temp.name), life._FACTORY)
    try:
        cap = create_fixture(owner, pin)
        owner.close()
        rows = [worker(cap, phase) for phase in PHASES]
        with ExitStack() as stack:
            final = restart.reopen_fixture(cap["owner"], life._FACTORY)
            stack.callback(final.close)
            state = final.require_quiescent({"LIVE"})
            if state.get("fixture_next_phase") != "complete":
                raise RuntimeError("fixture completion is not verified")
            final.assert_owned()
        temp.cleanup()
        return {"scope": "factory-owned synthetic source only, no managed user execution or archive",
                "toolchain": {k: v for k, v in cap["toolchain"].items() if k not in {"cargo", "rustc"}},
                "phases": rows, "independent_process_per_phase": True,
                "ambient_environment_inherited": False, "park_enabled": False,
                "final_independent_lock_and_journal_verified": True}
    finally:
        owner.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--toolchain")
    parser.add_argument("--fixture-worker", choices=PHASES, help=argparse.SUPPRESS)
    args = parser.parse_args()
    if args.fixture_worker:
        if args.toolchain:
            parser.error("worker uses only coordinator-bound toolchain")
        print(json.dumps(execute_phase(json.load(sys.stdin), args.fixture_worker)))
    elif args.toolchain:
        print(json.dumps(run_fixture(args.toolchain), indent=2))
    else:
        parser.error("explicit already installed --toolchain required")
