#!/usr/bin/env python3
"""Combined independent-controller stock Cargo + owned scratch archive gate.

No caller-chosen directory, source, archive or arbitrary Cargo arguments.
The optional interruption exits a fixture worker after atomic publication,
then another independently locked worker verifies recovery.
"""
from __future__ import annotations

import argparse
import json
import os
import platform
from pathlib import Path
import subprocess
import sys
import tempfile
import time

import bench_session_archive as archive
import managed_fixture_execution as fixture
import scratch_lifecycle as life
import scratch_restart as restart


def verify_bound_static(cap: dict, owner: life.ScratchLifecycle, *, active: bool) -> dict:
    dirs = fixture.fixture_dirs(owner.root)
    for key, path in dirs.items():
        if key in {"build", "target"} and not active:
            if path.exists() or path.is_symlink():
                raise RuntimeError("parked artifact destination unexpectedly exists")
            continue
        if list(fixture.ensure_private_directory(path)) != cap["directories"][key]:
            raise RuntimeError("bound fixture directory changed")
    fixture.verify_source_paths(owner.root)
    if (dirs["source_src"] / "main.rs").read_bytes() != fixture.source(42):
        raise RuntimeError("fixture source changed during lifecycle")
    tools = cap["toolchain"]
    if fixture.verify_toolchain(Path(tools["cargo"]), Path(tools["rustc"]), tools["release"], owner.root) != tools:
        raise RuntimeError("bound toolchain changed")
    return dirs


def verify_static_after_restore(cap: dict, owner: life.ScratchLifecycle) -> dict:
    dirs = fixture.fixture_dirs(owner.root)
    actual = {k: list(fixture.ensure_private_directory(p)) for k, p in dirs.items()}
    if any(actual[key] != cap["directories"][key] for key in dirs if key not in {"build", "target"}):
        raise RuntimeError("non-artifact fixture identity changed")
    # Artifact root identities are permitted to change only after full
    # archive verification. Caller receives newly verified identities,
    # still at the exact same capability-bound source/build/target paths.
    updated = {**cap, "directories": actual}
    verify_bound_static(updated, owner, active=True)
    return actual


def debug_map(cap: dict, owner: life.ScratchLifecycle) -> dict | None:
    dirs = fixture.fixture_dirs(owner.root)
    env = fixture.fixed_env(owner.root, Path(cap["toolchain"]["rustc"]))
    tool = Path("/usr/bin/dsymutil")
    if platform.system() != "Darwin" or not tool.is_file():
        return None
    out, _, _ = owner.run_child([str(tool), "--dump-debug-map", str(dirs["target"] / "debug/managed_fixture")],
                                cwd=dirs["source"], env=env, timeout=30)
    if "objects:" not in out or not out.count("filename:"):
        raise RuntimeError("fixture debug map missing")
    return {"sha256": life.hash_bytes(out.encode()), "lines": len(out.splitlines()),
            "object_filename_entries": out.count("filename:")}


def transition(cap: dict, action: str) -> dict:
    owner = restart.reopen_fixture(cap["owner"], life._FACTORY)
    try:
        journal = owner.journal()
        if journal.get("fixture_next_phase") != "warm":
            raise RuntimeError("archive transitions only allowed after verified clean fixture")
        expected_clean = cap.get("clean_manifest_sha256")
        if not expected_clean or journal.get("fixture_clean_manifest_sha256") != expected_clean:
            raise RuntimeError("verified clean manifest capability mismatch")
        if action != "park" and journal.get("manifest_sha256") != expected_clean:
            raise RuntimeError("archive does not match clean fixture manifest")
        if action == "park":
            owner.require_quiescent({"LIVE"})
            verify_bound_static(cap, owner, active=True)
            def verify_clean():
                if life.hash_bytes(archive.manifest_bytes(archive.inventory(owner.active))) != expected_clean:
                    raise RuntimeError("clean fixture artifact tree changed before park")
            verify_clean()
            before = debug_map(cap, owner)
            verify_clean()
            report = owner.park(release_donor=True, expected_manifest_sha256=expected_clean)
            if owner.journal()["manifest_sha256"] != expected_clean:
                raise RuntimeError("parked manifest differs from verified clean fixture")
            if any(path.exists() or path.is_symlink() for path in (owner.active, owner.donor,
                  owner.root / "verify-stage", owner.root / "restore-stage")):
                raise RuntimeError("own parked fixture still materialized")
            return {"park": report, "debug_map_before": before,
                    "manifest_sha256": owner.journal()["manifest_sha256"],
                    "state": owner.journal()["state"]}
        if action in {"restore", "crash-publish"}:
            owner.require_quiescent({"PARKED"})
            if owner.active.exists() or owner.active.is_symlink():
                raise RuntimeError("unexpected active destination")
            verify_bound_static(cap, owner, active=False)
            def crash(step):
                if action == "crash-publish" and step == "after_publish_rename":
                    os._exit(75)
            report = owner.restore(failpoint=crash, reuse_verified_inventory=True)
            if action == "crash-publish":
                raise RuntimeError("expected injected process exit")
            result = {"restore": report, "recovered_after_interruption": False}
        elif action == "recover-publish":
            owner.require_quiescent({"PUBLISHING"})
            # Recover from actual process exit, requiring exact full
            # manifest verification, not merely a successful rename.
            started = time.perf_counter()
            state = restart.recover_fixture(owner)
            if state != "LIVE_RESTORED":
                raise RuntimeError("unexpected recovery result")
            result = {"recover_s": time.perf_counter() - started,
                      "recovered_after_interruption": True, "restore": None}
        else:
            raise ValueError("unknown fixture transition")
        expected = owner.verify_archive_identity()
        if archive.inventory(owner.active) != expected:
            raise RuntimeError("published full manifest mismatch")
        identities = verify_static_after_restore(cap, owner)
        result.update({"updated_directory_identities": identities,
                       "manifest_sha256": owner.journal()["manifest_sha256"],
                       "full_manifest_match": True, "debug_map_after": debug_map(cap, owner),
                       "state": owner.journal()["state"], "footprint": owner.footprint()})
        return result
    finally:
        owner.close()


def transition_worker(cap: dict, action: str) -> dict:
    start = time.perf_counter()
    child = subprocess.run([sys.executable, str(Path(__file__).resolve()), "--fixture-transition", action],
                           input=json.dumps(cap), text=True, capture_output=True, timeout=120, close_fds=True)
    elapsed = time.perf_counter() - start
    if action == "crash-publish":
        if child.returncode != 75:
            raise RuntimeError("fixture worker did not reach expected interruption")
        return {"exit_code": 75, "worker_wall_s": elapsed}
    if child.returncode:
        raise RuntimeError("independent transition failed: " + child.stderr[-1000:])
    result = json.loads(child.stdout)
    result["worker_wall_s"] = elapsed
    return result


def run_fixture(pin: str, interrupt: bool) -> dict:
    temp = tempfile.TemporaryDirectory(prefix="cargo-slim-lifecycle-", delete=False)
    owner = life.ScratchLifecycle(Path(temp.name), life._FACTORY)
    try:
        cap = fixture.create_fixture(owner, pin)
        cap.update(observe_live_cargo_lock=True, observe_products=True)
        owner.close()
        clean = fixture.worker(cap, "clean")
        if not clean["independent_lock_refused_while_actual_cargo_running"]:
            raise RuntimeError("actual Cargo lock observation missing")
        cap["clean_manifest_sha256"] = clean["clean_manifest_sha256"]
        parked = transition_worker(cap, "park")
        crashed = transition_worker(cap, "crash-publish") if interrupt else None
        restored = transition_worker(cap, "recover-publish" if interrupt else "restore")
        if parked["manifest_sha256"] != restored["manifest_sha256"] or not restored["full_manifest_match"]:
            raise RuntimeError("archive/restored manifest changed")
        if parked["debug_map_before"] != restored["debug_map_after"]:
            raise RuntimeError("restored selected debug map differs")
        cap["directories"] = restored.pop("updated_directory_identities")
        rows = [clean] + [fixture.worker(cap, phase) for phase in fixture.PHASES[1:]]
        final = restart.reopen_fixture(cap["owner"], life._FACTORY)
        try:
            if final.require_quiescent({"LIVE"}).get("fixture_next_phase") != "complete":
                raise RuntimeError("combined gate completion is not verified")
            final.assert_owned()
        finally:
            final.close()
        temp.cleanup()
        return {"scope": "same generated synthetic stock fixture, independent park/restore controllers; no user root or production adoption",
                "toolchain": {k: v for k, v in cap["toolchain"].items() if k not in {"cargo", "rustc"}},
                "interrupt_after_publish": interrupt, "phases": rows, "park": parked,
                "interrupted_worker": crashed, "restore": restored,
                "final_independent_lock_and_journal_verified": True,
                "actual_cargo_descendant_lock_after_controller_death_proven": False}
    finally:
        owner.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--toolchain")
    parser.add_argument("--interrupt-after-publish", action="store_true")
    parser.add_argument("--fixture-transition", choices=("park", "restore", "crash-publish", "recover-publish"),
                        help=argparse.SUPPRESS)
    args = parser.parse_args()
    if args.fixture_transition:
        if args.toolchain or args.interrupt_after_publish:
            parser.error("internal worker uses coordinator fixture capability")
        print(json.dumps(transition(json.load(sys.stdin), args.fixture_transition)))
    elif args.toolchain:
        print(json.dumps(run_fixture(args.toolchain, args.interrupt_after_publish), indent=2))
    else:
        parser.error("explicit installed --toolchain required")
