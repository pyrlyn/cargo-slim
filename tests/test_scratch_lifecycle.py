try:
    import fcntl
except ImportError:
    fcntl = None
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
sys.path.insert(0, str(SCRIPTS))
import scratch_lifecycle as life
import bench_session_archive as archive


class Interrupted(RuntimeError):
    pass


def interrupt_at(name):
    def callback(step):
        if step == name:
            raise Interrupted(step)
    return callback


def populate(owner):
    cache = owner.active / "build/debug/incremental/crate-abc"
    session = cache / "s-abc-def-ghi"
    session.mkdir(parents=True)
    for name in archive.CACHE_FILES:
        (session / name).write_bytes((name * 20).encode())
    (cache / "s-abc-def.lock").write_bytes(b"")
    product = session / "work.o"
    product.write_bytes(b"reusable work product" * 200)
    product.chmod(0o750)
    (owner.active / "target/debug").mkdir(parents=True)
    os.link(product, owner.active / "target/debug/work-alias.o")
    return archive.inventory(owner.active)


@unittest.skipUnless(os.name == 'posix' and fcntl is not None, 'POSIX scratch lifecycle only')
class ScratchLifecycleTests(unittest.TestCase):
    def assert_exact_live(self, owner, expected):
        self.assertTrue(owner.active.is_dir())
        self.assertEqual(archive.inventory(owner.active), expected)
        sessions = archive.finalized_sessions(owner.active / "build/debug/incremental")
        self.assertEqual(sessions["sessions"], ["crate-abc/s-abc-def-ghi"])
        self.assertEqual(sessions["locks"], ["crate-abc/s-abc-def.lock"])

    def test_default_park_retains_donor_and_atomic_restore(self):
        with life.ScratchLifecycle.owned() as owner:
            expected = populate(owner)
            park = owner.park()
            self.assertFalse(owner.active.exists())
            self.assertTrue(owner.donor.is_dir())
            self.assertEqual(archive.inventory(owner.donor), expected)
            self.assertEqual(owner.journal()["state"], "PARKED_WITH_DONOR")
            self.assertNotIn("parked_archive_only", park["snapshots"])
            restore = owner.restore()
            self.assertEqual(owner.journal()["state"], "LIVE_RESTORED")
            self.assert_exact_live(owner, expected)
            self.assertEqual(archive.inventory(owner.donor), expected)
            self.assertGreater(restore["published"]["parts"]["store"]["logical_bytes"], 0)

    def test_explicit_idle_releases_only_owned_donor(self):
        with tempfile.TemporaryDirectory() as outside:
            sentinel = Path(outside) / "user-like-file"
            sentinel.write_bytes(b"untouched")
            with life.ScratchLifecycle.owned() as owner:
                expected = populate(owner)
                report = owner.park(release_donor=True)
                self.assertFalse(owner.active.exists())
                self.assertFalse(owner.donor.exists())
                self.assertFalse((owner.root / "verify-stage").exists())
                self.assertEqual(owner.journal()["state"], "PARKED")
                self.assertIn("parked_archive_only", report["snapshots"])
                idle = report["snapshots"]["parked_archive_only"]
                self.assertEqual(idle["parts"]["active"]["logical_bytes"], 0)
                self.assertEqual(idle["parts"]["donor"]["logical_bytes"], 0)
                owner.restore()
                self.assert_exact_live(owner, expected)
            self.assertEqual(sentinel.read_bytes(), b"untouched")

    def test_park_interrupt_before_rename_rolls_back_live(self):
        with life.ScratchLifecycle.owned() as owner:
            expected = populate(owner)
            with self.assertRaises(Interrupted):
                owner.park(failpoint=interrupt_at("after_archive_verified"))
            self.assertTrue(owner.active.exists())
            self.assertEqual(owner.recover(), "LIVE_ROLLED_BACK")
            self.assert_exact_live(owner, expected)

    def test_park_interrupt_after_atomic_rename_recovers_donor(self):
        with life.ScratchLifecycle.owned() as owner:
            expected = populate(owner)
            with self.assertRaises(Interrupted):
                owner.park(failpoint=interrupt_at("after_park_rename"))
            self.assertEqual(owner.journal()["state"], "PARKING")
            self.assertFalse(owner.active.exists())
            self.assertTrue(owner.donor.exists())
            self.assertEqual(owner.recover(), "LIVE_ROLLED_BACK")
            self.assert_exact_live(owner, expected)

    def test_release_interrupt_after_donor_removal_restores_archive(self):
        with life.ScratchLifecycle.owned() as owner:
            expected = populate(owner)
            with self.assertRaises(Interrupted):
                owner.park(release_donor=True, failpoint=interrupt_at("after_donor_release"))
            self.assertFalse(owner.donor.exists())
            self.assertFalse(owner.active.exists())
            self.assertEqual(owner.journal()["state"], "DONOR_RELEASE_PENDING")
            self.assertEqual(owner.recover(), "LIVE_ROLLED_BACK")
            self.assert_exact_live(owner, expected)

    def test_partial_owned_donor_release_does_not_trust_partial_tree(self):
        with life.ScratchLifecycle.owned() as owner:
            expected = populate(owner)
            def partial(step):
                if step == "before_donor_release":
                    # Simulate an interrupted removal, only on our own fixture.
                    (owner.donor / "target/debug/work-alias.o").unlink()
                    raise Interrupted(step)
            with self.assertRaises(Interrupted):
                owner.park(release_donor=True, failpoint=partial)
            self.assertTrue(owner.donor.exists())
            self.assertEqual(owner.recover(), "LIVE_ROLLED_BACK")
            self.assert_exact_live(owner, expected)
            self.assertTrue(owner.donor.exists(), "partial donor retained for diagnosis")

    def test_restore_interrupt_before_publish_keeps_stage_and_rolls_back(self):
        with life.ScratchLifecycle.owned() as owner:
            expected = populate(owner)
            owner.park()
            with self.assertRaises(Interrupted):
                owner.restore(failpoint=interrupt_at("after_restore_verified"))
            self.assertFalse(owner.active.exists())
            self.assertTrue((owner.root / "restore-stage").exists())
            self.assertEqual(owner.recover(), "LIVE_ROLLED_BACK")
            self.assert_exact_live(owner, expected)
            self.assertTrue((owner.root / "restore-stage").exists())

    def test_restore_interrupt_after_publish_finalizes_verified_active(self):
        with life.ScratchLifecycle.owned() as owner:
            expected = populate(owner)
            owner.park(release_donor=True)
            with self.assertRaises(Interrupted):
                owner.restore(failpoint=interrupt_at("after_publish_rename"))
            self.assertEqual(owner.journal()["state"], "PUBLISHING")
            self.assertEqual(owner.recover(), "LIVE_RESTORED")
            self.assert_exact_live(owner, expected)

    def test_corrupt_archive_retains_intact_donor_for_rollback(self):
        with life.ScratchLifecycle.owned() as owner:
            expected = populate(owner)
            owner.park()
            with owner.archive_path.open("ab") as output:
                output.write(b"corruption")
            with self.assertRaisesRegex(RuntimeError, "archive digest"):
                owner.restore()
            self.assertFalse(owner.active.exists())
            self.assertEqual(owner.recover(), "LIVE_ROLLED_BACK")
            self.assert_exact_live(owner, expected)

    def test_corrupt_archive_after_explicit_release_fails_closed(self):
        with life.ScratchLifecycle.owned() as owner:
            populate(owner)
            owner.park(release_donor=True)
            with owner.archive_path.open("ab") as output:
                output.write(b"corruption")
            with self.assertRaisesRegex(RuntimeError, "archive digest"):
                owner.recover()
            self.assertFalse(owner.active.exists())
            self.assertTrue(owner.archive_path.is_file())

    def test_arbitrary_root_and_concurrent_lock_rejected(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            with self.assertRaisesRegex(ValueError, "factory-created"):
                life.ScratchLifecycle(root, None)
            self.assertEqual(list(root.iterdir()), [])
        with life.ScratchLifecycle.owned() as owner:
            with owner.lock_path.open("rb") as competing:
                with self.assertRaises(BlockingIOError):
                    fcntl.flock(competing.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)

    def test_child_inherits_lock_and_competing_lock_fails(self):
        with life.ScratchLifecycle.owned() as owner:
            populate(owner)
            script = (
                "import fcntl,os,sys; fd=int(sys.argv[1]); path=sys.argv[2]; "
                "assert os.fstat(fd).st_ino==os.stat(path).st_ino; "
                "other=open(path,'rb'); "
                "\ntry: fcntl.flock(other.fileno(),fcntl.LOCK_EX|fcntl.LOCK_NB)"
                "\nexcept BlockingIOError: print('lock-held')"
                "\nelse: raise RuntimeError('unexpected concurrent lock')"
            )
            result, _, _ = owner.run_child(
                [sys.executable, "-c", script, str(owner.lock.fileno()), str(owner.lock_path)],
                cwd=owner.root, env=os.environ.copy(),
            )
            self.assertEqual(result.strip(), "lock-held")
            self.assertEqual(owner.journal()["state"], "LIVE")

    def test_monitored_child_samples_and_restores_live_state(self):
        with life.ScratchLifecycle.owned() as owner:
            populate(owner)
            samples = []
            result, _, _ = owner.run_child(
                [sys.executable, "-c", "print('completed')"],
                cwd=owner.root, env=os.environ.copy(), monitor=lambda active: samples.append(active),
            )
            self.assertEqual(result.strip(), "completed")
            self.assertEqual(samples[-1], False)
            self.assertEqual(owner.journal()["state"], "LIVE")

    def test_monitor_timeout_poll_preserves_child_output(self):
        with life.ScratchLifecycle.owned() as owner:
            populate(owner)
            samples = []
            result, _, _ = owner.run_child(
                [sys.executable, "-c", "import time; print('first',flush=True); time.sleep(2.1); print('last')"],
                cwd=owner.root, env=os.environ.copy(), timeout=10,
                monitor=lambda active: samples.append(active),
            )
            self.assertEqual(result.splitlines(), ["first", "last"])
            self.assertIn(True, samples)
            self.assertEqual(samples[-1], False)
            self.assertEqual(owner.journal()["state"], "LIVE")

    def test_unverified_child_state_refuses_park_and_recovery(self):
        with life.ScratchLifecycle.owned() as owner:
            populate(owner)
            owner.write_journal("CHILD_RUNNING")
            with self.assertRaisesRegex(RuntimeError, "child process state"):
                owner.park()
            with self.assertRaisesRegex(RuntimeError, "child state"):
                owner.recover()
            self.assertTrue(owner.active.exists())

    def test_unexpected_active_destination_is_never_replaced(self):
        with life.ScratchLifecycle.owned() as owner:
            populate(owner)
            owner.park()
            owner.active.mkdir()
            marker = owner.active / "unexpected"
            marker.write_bytes(b"untouched")
            with self.assertRaisesRegex(RuntimeError, "existing active"):
                owner.restore()
            self.assertEqual(marker.read_bytes(), b"untouched")
            self.assertTrue(owner.donor.is_dir())

    def test_opt_in_inventory_reuse_still_rejects_changed_stage(self):
        with life.ScratchLifecycle.owned() as owner:
            expected = populate(owner)
            owner.park(release_donor=True)
            def changed(step):
                if step == "after_restore_verified":
                    (owner.root / "restore-stage/target/debug/work-alias.o").write_bytes(b"changed")
            with self.assertRaisesRegex(RuntimeError, "staged tree changed"):
                owner.restore(failpoint=changed, reuse_verified_inventory=True)
            self.assertFalse(owner.active.exists())
            self.assertEqual(owner.recover(), "LIVE_ROLLED_BACK")
            self.assert_exact_live(owner, expected)

    def test_opt_in_inventory_reuse_exact_restore(self):
        with life.ScratchLifecycle.owned() as owner:
            expected = populate(owner)
            owner.park(release_donor=True)
            report = owner.restore(reuse_verified_inventory=True)
            self.assertTrue(report["reuse_verified_inventory"])
            self.assertGreater(report["restore_phases_s"]["sync"], 0)
            self.assert_exact_live(owner, expected)

    @unittest.skipUnless(hasattr(os, "fork"), "requires controlled POSIX fork")
    def test_actual_child_exit_after_publish_rename(self):
        # The parent retains the original cooperative lock and ownership
        # capability; this intentionally does not implement restart adoption.
        with life.ScratchLifecycle.owned() as owner:
            expected = populate(owner)
            owner.park(release_donor=True)
            pid = os.fork()
            if pid == 0:
                try:
                    def crash(step):
                        if step == "after_publish_rename":
                            os._exit(77)
                    owner.restore(failpoint=crash, reuse_verified_inventory=True)
                except BaseException:
                    os._exit(99)
                os._exit(98)
            _, status = os.waitpid(pid, 0)
            self.assertEqual(os.waitstatus_to_exitcode(status), 77)
            self.assertEqual(owner.journal()["state"], "PUBLISHING")
            self.assertEqual(owner.recover(), "LIVE_RESTORED")
            self.assert_exact_live(owner, expected)

    def test_modified_owner_marker_refuses_operation(self):
        with life.ScratchLifecycle.owned() as owner:
            populate(owner)
            owner.marker.write_bytes(b"changed")
            with self.assertRaisesRegex(RuntimeError, "ownership/lock marker"):
                owner.park()
            self.assertTrue(owner.active.is_dir())

    def test_remove_rejects_unverified_or_arbitrary_path(self):
        with life.ScratchLifecycle.owned() as owner:
            populate(owner)
            with self.assertRaises(ValueError):
                owner.remove_owned_tree("active")
            with self.assertRaisesRegex(RuntimeError, "durable verified release"):
                owner.remove_owned_tree("donor")
            self.assertTrue(owner.active.exists())


if __name__ == "__main__":
    unittest.main()
