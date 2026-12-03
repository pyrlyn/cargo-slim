from pathlib import Path
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import managed_fixture_lifecycle as combined
import scratch_lifecycle as life
import scratch_restart as restart
import bench_session_archive as archive
from test_scratch_lifecycle import populate


@unittest.skipUnless(life.fcntl is not None, "POSIX fixture")
class CombinedFixtureTests(unittest.TestCase):
    def test_archive_transition_refuses_unverified_child(self):
        with life.ScratchLifecycle.owned() as owner:
            expected = populate(owner)
            digest = life.hash_bytes(archive.manifest_bytes(expected))
            owner.write_journal("CHILD_RUNNING", fixture_next_phase="warm",
                                fixture_clean_manifest_sha256=digest)
            cap = {"owner": restart.capability(owner), "clean_manifest_sha256": digest}
            owner.close()
            with self.assertRaisesRegex(RuntimeError, "child process state"):
                combined.transition(cap, "park")
            self.assertEqual(archive.inventory(owner.active), expected)
            self.assertFalse(owner.archive_path.exists())

    def test_clean_manifest_change_blocks_park_before_archive(self):
        with life.ScratchLifecycle.owned() as owner:
            expected = populate(owner)
            digest = life.hash_bytes(archive.manifest_bytes(expected))
            owner.write_journal("LIVE", fixture_next_phase="warm", fixture_clean_manifest_sha256=digest)
            cap = {"owner": restart.capability(owner), "clean_manifest_sha256": digest}
            changed = owner.active / "target/debug/uncoordinated"
            changed.write_bytes(b"preserve")
            owner.close()
            with patch.object(combined, "verify_bound_static"):
                with self.assertRaisesRegex(RuntimeError, "artifact tree changed"):
                    combined.transition(cap, "park")
            self.assertEqual(changed.read_bytes(), b"preserve")
            self.assertFalse(owner.archive_path.exists())

    def test_expected_manifest_check_inside_park_before_release(self):
        with life.ScratchLifecycle.owned() as owner:
            expected = populate(owner)
            with self.assertRaisesRegex(RuntimeError, "packed manifest differs"):
                owner.park(release_donor=True, expected_manifest_sha256="0" * 64)
            self.assertEqual(archive.inventory(owner.active), expected)
            self.assertFalse(owner.donor.exists())
            self.assertFalse((owner.root / "verify-stage").exists())

    def test_parked_unexpected_active_never_overwritten(self):
        with life.ScratchLifecycle.owned() as owner:
            expected = populate(owner)
            digest = life.hash_bytes(archive.manifest_bytes(expected))
            owner.write_journal("LIVE", fixture_next_phase="warm", fixture_clean_manifest_sha256=digest)
            owner.park(release_donor=True)
            cap = {"owner": restart.capability(owner), "clean_manifest_sha256": digest}
            owner.active.mkdir()
            sentinel = owner.active / "unexpected"
            sentinel.write_bytes(b"preserve")
            owner.close()
            with self.assertRaisesRegex(RuntimeError, "unexpected active"):
                combined.transition(cap, "restore")
            self.assertEqual(sentinel.read_bytes(), b"preserve")
            self.assertTrue(owner.archive_path.exists())


if __name__ == "__main__":
    unittest.main()
