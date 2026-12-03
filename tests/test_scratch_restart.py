"""Independent worker processes, only factory-owned synthetic artifacts."""
import copy
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
sys.path.insert(0, str(SCRIPTS))
import scratch_lifecycle as life
import scratch_restart as restart
import bench_session_archive as archive
from test_scratch_lifecycle import populate

WORKER = r"""
import json, os, sys
sys.path.insert(0, sys.argv[1])
import scratch_restart as restart
import scratch_lifecycle as life
mode = sys.argv[2]
try:
    owner = restart.reopen_fixture(json.load(sys.stdin), life._FACTORY)
    try:
        if mode == "observe":
            print(json.dumps(restart.observe(owner)))
        elif mode == "recover":
            print(json.dumps({"state": restart.recover_fixture(owner)}))
        elif mode == "crash-park":
            def crash(step):
                if step == "after_park_rename":
                    os._exit(73)
            owner.park(failpoint=crash)
        elif mode == "crash-restore":
            def crash(step):
                if step == "after_publish_rename":
                    os._exit(74)
            owner.restore(failpoint=crash, reuse_verified_inventory=True)
        else:
            raise RuntimeError("unknown test worker mode")
    finally:
        owner.close()
except (RuntimeError, ValueError, OSError, KeyError) as exc:
    print(type(exc).__name__, str(exc), file=sys.stderr)
    sys.exit(2)
"""


def worker(capability, mode):
    # Separate interpreter, independent open/flock; no inherited parent FD.
    return subprocess.run([sys.executable, "-c", WORKER, str(SCRIPTS), mode],
                          input=json.dumps(capability), text=True,
                          capture_output=True, timeout=15, close_fds=True)


@unittest.skipUnless(os.name == "posix" and life.fcntl is not None, "POSIX fixture")
class RestartTests(unittest.TestCase):
    def test_independent_crash_after_park_rename_and_recovery(self):
        with life.ScratchLifecycle.owned() as owner:
            expected = populate(owner)
            cap = restart.capability(owner)
            owner.close()
            crash = worker(cap, "crash-park")
            self.assertEqual(crash.returncode, 73, crash.stderr)
            self.assertFalse(owner.active.exists())
            before = owner.journal_path.read_bytes()
            observe = worker(cap, "observe")
            self.assertEqual(observe.returncode, 0, observe.stderr)
            self.assertEqual(json.loads(observe.stdout)["planned_action"], "verify_donor_or_archive_recover")
            self.assertEqual(owner.journal_path.read_bytes(), before)
            result = worker(cap, "recover")
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(json.loads(result.stdout)["state"], "LIVE_ROLLED_BACK")
            self.assertEqual(archive.inventory(owner.active), expected)

    def test_independent_crash_after_publish_rename_and_recovery(self):
        with life.ScratchLifecycle.owned() as owner:
            expected = populate(owner)
            owner.park(release_donor=True)
            cap = restart.capability(owner)
            owner.close()
            crash = worker(cap, "crash-restore")
            self.assertEqual(crash.returncode, 74, crash.stderr)
            report = worker(cap, "observe")
            self.assertEqual(report.returncode, 0, report.stderr)
            self.assertEqual(json.loads(report.stdout)["planned_action"], "verify_published")
            result = worker(cap, "recover")
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(json.loads(result.stdout)["state"], "LIVE_RESTORED")
            self.assertEqual(archive.inventory(owner.active), expected)

    def test_concurrent_lock_blocks_independent_reopen(self):
        with life.ScratchLifecycle.owned() as owner:
            populate(owner)
            cap = restart.capability(owner)
            before = owner.journal_path.read_bytes()
            result = worker(cap, "observe")
            self.assertEqual(result.returncode, 2)
            self.assertIn("BlockingIOError", result.stderr)
            self.assertEqual(owner.journal_path.read_bytes(), before)

    def test_foreign_path_and_capability_refused_without_writes(self):
        with tempfile.TemporaryDirectory() as outside, life.ScratchLifecycle.owned() as owner:
            sentinel = Path(outside) / "sentinel"
            sentinel.write_bytes(b"untouched")
            cap = restart.capability(owner)
            owner.close()
            foreign = copy.deepcopy(cap)
            foreign["paths"] = restart.paths(Path(outside).resolve())
            self.assertEqual(worker(foreign, "recover").returncode, 2)
            wrong_path = copy.deepcopy(cap)
            wrong_path["paths"]["build"] = str(Path(outside))
            self.assertEqual(worker(wrong_path, "recover").returncode, 2)
            wrong_nonce = copy.deepcopy(cap)
            wrong_nonce["marker"] = wrong_nonce["marker"].replace(owner.nonce, "0" * 48)
            self.assertEqual(worker(wrong_nonce, "recover").returncode, 2)
            self.assertEqual(sentinel.read_bytes(), b"untouched")

    def test_bypass_unexpected_active_blocks_recovery(self):
        with life.ScratchLifecycle.owned() as owner:
            populate(owner)
            owner.park()
            cap = restart.capability(owner)
            owner.close()
            # Model an uncoordinated writer during parked state, not
            # real Cargo or any user's cache.
            owner.active.mkdir()
            marker = owner.active / "foreign-write"
            marker.write_bytes(b"untouched")
            observe = worker(cap, "observe")
            self.assertEqual(observe.returncode, 0, observe.stderr)
            self.assertEqual(json.loads(observe.stdout)["planned_action"], "blocked_unexpected_state_or_active")
            self.assertEqual(worker(cap, "recover").returncode, 2)
            self.assertEqual(marker.read_bytes(), b"untouched")
            self.assertTrue(owner.donor.exists())

    def test_unverified_child_and_corrupt_archive_fail_closed(self):
        with life.ScratchLifecycle.owned() as owner:
            populate(owner)
            owner.write_journal("CHILD_RUNNING")
            cap = restart.capability(owner)
            owner.close()
            self.assertEqual(worker(cap, "recover").returncode, 2)
            self.assertTrue(owner.active.exists())
        with life.ScratchLifecycle.owned() as owner:
            populate(owner)
            owner.park(release_donor=True)
            cap = restart.capability(owner)
            owner.close()
            with owner.archive_path.open("ab") as out:
                out.write(b"corruption")
            result = worker(cap, "recover")
            self.assertEqual(result.returncode, 2)
            self.assertIn("archive digest", result.stderr)
            self.assertFalse(owner.active.exists())
            self.assertTrue(owner.archive_path.is_file())

    def test_replaced_lock_and_corrupt_journal_refused(self):
        with life.ScratchLifecycle.owned() as owner:
            populate(owner)
            cap = restart.capability(owner)
            owner.close()
            owner.lock_path.rename(owner.root / "old-lock")
            owner.lock_path.touch()
            self.assertEqual(worker(cap, "observe").returncode, 2)
        with life.ScratchLifecycle.owned() as owner:
            populate(owner)
            cap = restart.capability(owner)
            owner.close()
            owner.journal_path.write_bytes(b"{")
            self.assertEqual(worker(cap, "recover").returncode, 2)
            self.assertTrue(owner.active.exists())


if __name__ == "__main__":
    unittest.main()
