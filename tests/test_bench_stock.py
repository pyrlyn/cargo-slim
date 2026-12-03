import os
from pathlib import Path
import sys
import tempfile
import unittest

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
sys.path.insert(0, str(SCRIPTS))
import bench_stock as bench


class BenchStockTest(unittest.TestCase):
    def test_fixture_and_exact_source_edit(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            source = bench.create_workspace(root, 8)
            initial = source.read_bytes()
            edited = bench.library_source(8, bench.EDIT_OFFSET)
            self.assertNotEqual(initial, edited)
            self.assertEqual(edited, initial.replace(b"OFFSET: u64 = 3", b"OFFSET: u64 = 5"))
            self.assertIn("incremental = true", (root / "Cargo.toml").read_text())
            self.assertIn('path = "../lib"', (root / "app/Cargo.toml").read_text())
            self.assertNotEqual(bench.expected_checksum(8, 3), bench.expected_checksum(8, 5))

    def test_snapshot_deduplicates_hardlinks(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            (root / "a").write_bytes(b"abc")
            os.link(root / "a", root / "b")
            (root / "c").symlink_to(root / "a")
            count = bench.target_snapshot(root)
            self.assertEqual(count["logical_bytes"], 3)
            self.assertEqual(count["unique_regular_files"], 1)

    def test_split_artifact_roots_count_cross_directory_hardlinks_once(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            target, build = root / "target", root / "build"
            target.mkdir()
            build.mkdir()
            (target / "binary").write_bytes(b"abc")
            os.link(target / "binary", build / "binary-alias")
            (build / "object").write_bytes(b"other")
            self.assertEqual(bench.target_snapshot(target)["logical_bytes"], 3)
            self.assertEqual(bench.target_snapshot(build)["logical_bytes"], 8)
            union = bench.artifact_snapshot([target, build])
            self.assertEqual(union["logical_bytes"], 8)
            self.assertEqual(union["unique_regular_files"], 2)

    def test_mode_order_and_artifact_filter(self):
        self.assertEqual(bench.rotate_modes(0), bench.MODES)
        self.assertEqual(bench.rotate_modes(1), bench.MODES[1:] + bench.MODES[:1])
        self.assertEqual(bench.rotate_modes(4), bench.MODES)
        output = '\n'.join(['{"reason":"build-finished"}', '{"reason":"compiler-artifact","fresh":true}'])
        self.assertEqual(bench.artifacts(output), [{"reason": "compiler-artifact", "fresh": True}])


if __name__ == "__main__":
    unittest.main()
