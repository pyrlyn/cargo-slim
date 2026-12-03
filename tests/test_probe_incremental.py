import importlib.util
import hashlib
import os
from pathlib import Path
import tempfile
import unittest

spec = importlib.util.spec_from_file_location(
    "probe_incremental", Path(__file__).resolve().parents[1] / "scripts" / "probe_incremental.py"
)
probe = importlib.util.module_from_spec(spec)
spec.loader.exec_module(probe)


class ProbeIncrementalTest(unittest.TestCase):
    def test_roundtrip_counts_unique_inodes_and_ignores_symlinks(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            a = root / "a"
            b = root / "b"
            a.mkdir()
            b.mkdir()
            # Force multiple streaming reads plus a non-zero tail.
            payload = (b"01234" * 300_000) + b"tail"
            graph = a / "dep-graph.bin"
            graph.write_bytes(payload)
            os.link(graph, b / "dep-graph.bin")
            (a / "query-cache.bin").write_bytes(b"")
            (a / "work-products.bin").symlink_to(graph)
            (b / "object.o").write_bytes(b"ignored")
            (root / "linked").symlink_to(a, target_is_directory=True)
            before = {str(p): p.lstat().st_mtime_ns for p in root.rglob("*")}

            report = probe.probe(root, ["gzip-5", "xz-0"])
            for result in report["results"]:
                counts = result["by_kind"]["total"]
                self.assertEqual(counts["files"], 2)
                self.assertEqual(counts["logical_bytes"], len(payload))
                self.assertLess(counts["packed_bytes"], len(payload))
                digests = {row["sha256"] for row in result["files"]}
                self.assertEqual(digests, {hashlib.sha256(payload).hexdigest(), hashlib.sha256(b"").hexdigest()})
            self.assertEqual(graph.read_bytes(), payload)
            self.assertEqual(before, {str(p): p.lstat().st_mtime_ns for p in root.rglob("*")})

    def test_changed_file_is_rejected(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "dep-graph.bin"
            path.write_bytes(b"before")
            original = path.stat()
            path.write_bytes(b"after change")
            with self.assertRaises(RuntimeError):
                probe.roundtrip(path, original, "gzip-5")

    def test_empty_inventory(self):
        with tempfile.TemporaryDirectory() as temp:
            report = probe.probe(Path(temp), ["gzip-5"])
            self.assertEqual(report["results"][0]["files"], [])


if __name__ == "__main__":
    unittest.main()
