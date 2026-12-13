from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import managed_cargo_orphan as orphan
import scratch_lifecycle as life
import scratch_restart as restart


@unittest.skipUnless(life.fcntl is not None, "POSIX owned fixture")
class OrphanProtocolTests(unittest.TestCase):
    def test_watcher_record_new_only_and_regular(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp).resolve()
            record = root / "result"
            orphan.publish_record(record, {"run_id": "fixture", "returncode": 0})
            self.assertEqual(orphan.read_record(record)["returncode"], 0)
            with self.assertRaises(RuntimeError):
                orphan.publish_record(record, {"returncode": 1})
            alias = root / "alias"
            alias.symlink_to(record)
            with self.assertRaises(RuntimeError):
                orphan.read_record(alias)
            self.assertEqual(orphan.read_record(record)["returncode"], 0)

    def test_watcher_refuses_wrong_inherited_lock_descriptor(self):
        with life.ScratchLifecycle.owned() as owner:
            cap = {"owner": restart.capability(owner)}
            path = owner.root / "foreign-fd"
            with path.open("wb") as stream:
                with self.assertRaisesRegex(RuntimeError, "wrong descriptor"):
                    orphan.watcher(cap, stream.fileno())
            self.assertEqual(owner.journal()["state"], "LIVE")

    def test_validator_refuses_unexpected_journal_or_run_identity(self):
        with life.ScratchLifecycle.owned() as owner:
            cap = {"owner": restart.capability(owner), "run_id": "expected"}
            owner.write_journal("CHILD_RUNNING", controlled_orphan_run_id="different")
            owner.close()
            with self.assertRaisesRegex(RuntimeError, "journal identity"):
                orphan.validate(cap)
            restarted = restart.reopen_fixture(cap["owner"], life._FACTORY)
            try:
                self.assertEqual(restarted.journal()["state"], "CHILD_RUNNING")
            finally:
                restarted.close()

    def test_readiness_wait_is_bounded(self):
        with tempfile.TemporaryDirectory() as temp:
            with self.assertRaisesRegex(RuntimeError, "timed out"):
                orphan.wait_for(Path(temp) / "absent", 0)


if __name__ == "__main__":
    unittest.main()
