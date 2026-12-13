from pathlib import Path
import json
import sys
import tempfile
import unittest

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
sys.path.insert(0, str(SCRIPTS))
import bench_tokio_stock as tokio


class TokioStockBenchTests(unittest.TestCase):
    def test_bundled_lockfile_matches_pinned_digest(self):
        self.assertEqual(tokio.sha256(tokio.DEFAULT_LOCKFILE.read_bytes()), tokio.LOCK_SHA256)

    def test_edit_anchor_is_exact_and_unambiguous(self):
        source = b"before " + tokio.OLD + b" after"
        self.assertEqual(tokio.checked_edit(source), b"before " + tokio.NEW + b" after")
        for ambiguous in (b"no anchor", tokio.OLD + tokio.OLD):
            with self.assertRaises(ValueError):
                tokio.checked_edit(ambiguous)

    def test_test_summary_must_be_nonempty_unique_success(self):
        good = "test result: ok. 35 passed; 0 failed; 2 ignored; 0 measured; 0 filtered out; finished in 0.01s"
        result = tokio.test_summary(good)
        self.assertEqual(result["passed"], 35)
        self.assertEqual(result["ignored"], 2)
        for bad in (
            "",
            good + "\n" + good,
            good.replace("35 passed", "0 passed"),
            good.replace("0 failed", "1 failed"),
            good.replace("result: ok", "result: FAILED"),
        ):
            with self.assertRaises(ValueError):
                tokio.test_summary(bad)

    def test_registry_does_not_follow_symlinks(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            for name in tokio.REGISTRY_DIRS:
                (root / name).mkdir()
            (root / "cache" / "entry").write_bytes(b"data")
            tokio.assert_regular_registry(root)
            (root / "src" / "linked").symlink_to(root / "cache", target_is_directory=True)
            with self.assertRaisesRegex(ValueError, "symlinks"):
                tokio.assert_regular_registry(root)

    def test_checkpoint_is_durable_jsonl(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "progress.jsonl"
            with path.open("x", encoding="utf-8") as stream:
                tokio.write_checkpoint(stream, "archive_experiment", {"archive_bytes": 42})
                # Verify while the stream is still open, before any later failure.
                self.assertEqual(json.loads(path.read_text()),
                                 {"event": "archive_experiment", "data": {"archive_bytes": 42}})
            with self.assertRaises(FileExistsError):
                path.open("x")

    def test_peak_sample_keeps_each_high_water_mark(self):
        peaks = {}
        tokio.update_peaks(peaks, {"logical_bytes": 50, "allocated_bytes": 70},
                           {"logical_bytes": 100, "allocated_bytes": 120})
        tokio.update_peaks(peaks, {"logical_bytes": 60, "allocated_bytes": 65},
                           {"logical_bytes": 90, "allocated_bytes": 130})
        self.assertEqual(peaks["artifacts"], {"logical_bytes": 60, "allocated_bytes": 70})
        self.assertEqual(peaks["scratch"], {"logical_bytes": 100, "allocated_bytes": 130})


if __name__ == "__main__":
    unittest.main()
