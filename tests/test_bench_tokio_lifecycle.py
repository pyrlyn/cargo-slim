from pathlib import Path
import sys
import unittest

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
sys.path.insert(0, str(SCRIPTS))
import bench_tokio_lifecycle as tokio_life
import bench_restore_matched as matched
import bench_session_archive as archive
import scratch_lifecycle as life
from test_scratch_lifecycle import populate


def sizes(logical, allocated=0):
    return {"logical_bytes": logical, "allocated_bytes": allocated, "unique_regular_files": 1}


def footprint(active, scratch, combined=None):
    return {
        "parts": {"active": sizes(active, active), "donor": sizes(0), "verify-stage": sizes(0),
                  "restore-stage": sizes(0), "store": sizes(0)},
        "whole_scratch": sizes(scratch, scratch),
        "artifact_store_live_donor_stage_and_state": sizes(combined if combined is not None else active,
                                                           combined if combined is not None else active),
    }


class TokioLifecycleTests(unittest.TestCase):
    def test_goal_counts_store_and_state_not_only_zip(self):
        park = {"snapshots": {"parked_archive_only": footprint(0, 300_000_000, 160_000_000)}}
        goal = tokio_life.idle_goal(park)
        self.assertTrue(goal["observed"])
        self.assertTrue(goal["logical_below_goal"])
        self.assertTrue(goal["allocated_below_goal"])
        self.assertFalse(goal["active_goal_claimed"])
        self.assertGreater(goal["whole_scratch"]["logical_bytes"], tokio_life.GOAL_BYTES)
        park["snapshots"]["parked_archive_only"]["parts"]["donor"] = sizes(10)
        with self.assertRaisesRegex(RuntimeError, "materialized artifacts"):
            tokio_life.idle_goal(park)
        self.assertFalse(tokio_life.idle_goal({"snapshots": {}})["observed"])

    def test_guard_reserves_additional_archive_and_stage(self):
        guard = tokio_life.ScratchGuard(None, 2_000_000_000)
        guard.reserve_archive_and_stage(footprint(300_000_000, 500_000_000))
        with self.assertRaisesRegex(RuntimeError, "insufficient"):
            guard.reserve_archive_and_stage(footprint(500_000_000, 700_000_000))
        guard.record(footprint(300_000_000, 500_000_000, 400_000_000))
        self.assertEqual(guard.peaks["whole_scratch"]["logical_bytes"], 500_000_000)
        with self.assertRaisesRegex(RuntimeError, "budget exceeded"):
            guard.record(footprint(100, 3_000_000_000))

    def test_matched_schedule_alternates_and_is_bounded(self):
        self.assertEqual(matched.schedule(3), [False, True, True, False, False, True])
        with self.assertRaises(ValueError):
            matched.schedule(4)

    @unittest.skipUnless(life.fcntl is not None, "POSIX scratch")
    def test_matched_restore_same_archive_and_distinct_retained_copies(self):
        with life.ScratchLifecycle.owned() as owner:
            expected = populate(owner)
            owner.park(release_donor=True)
            identity = owner.journal()["archive_sha256"]
            report = matched.compare(owner, 1, 100_000_000)
            self.assertEqual(report["archive_sha256"], identity)
            self.assertEqual(report["retained_generation_count"], 1)
            self.assertEqual([row["reuse_verified_inventory"] for row in report["rows"]], [False, True])
            old = owner.root / "comparison-materialized-00"
            self.assertEqual(archive.inventory(old), expected)
            self.assertEqual(archive.inventory(owner.active), expected)
            self.assertNotEqual((old / "target/debug/work-alias.o").stat().st_ino,
                                (owner.active / "target/debug/work-alias.o").stat().st_ino)
            self.assertEqual(owner.journal()["state"], "LIVE_RESTORED")

    @unittest.skipUnless(life.fcntl is not None, "POSIX scratch")
    def test_matched_budget_refuses_before_restoring(self):
        with life.ScratchLifecycle.owned() as owner:
            populate(owner)
            owner.park(release_donor=True)
            with self.assertRaisesRegex(RuntimeError, "scratch reserve"):
                matched.compare(owner, 3, 100)
            self.assertFalse(owner.active.exists())

    def test_pinned_suites_require_all_expected_tests(self):
        good = {name: {"passed": count, "failed": 0, "ignored": 0, "measured": 0, "filtered_out": 0}
                for name, count in tokio_life.EXPECTED_TEST_COUNTS.items()}
        tokio_life.check_libtest(good)
        good["sync_mpsc"]["passed"] -= 1
        with self.assertRaisesRegex(RuntimeError, "test count"):
            tokio_life.check_libtest(good)


if __name__ == "__main__":
    unittest.main()
