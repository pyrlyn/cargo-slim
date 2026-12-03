from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import bench_tokio_dynamic as dynamic


class DynamicTokioTests(unittest.TestCase):
    def test_dynamic_probe_at_most_one_clean_executable(self):
        probes = [(phase, test) for phase in dynamic.bench.PHASES for test in dynamic.tokio.TESTS
                  if dynamic.should_probe_direct("prefer-dynamic", phase, test)]
        self.assertEqual(probes, [("clean", "sync_mutex")])
        self.assertTrue(dynamic.should_probe_direct("baseline", "revert", "sync_mpsc"))

    def test_parse_dylib_output(self):
        text = "binary:\n  @rpath/libstd-x.dylib (compatibility version 1.0.0, current version 1.0.0)\n"
        self.assertEqual(dynamic.dylib_names(text), ["@rpath/libstd-x.dylib"])

    def test_recursive_toolchain_dependencies_deduplicated_and_unknown_refused(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            libdir = base / "lib"
            libdir.mkdir()
            std = libdir / "libstd-x.dylib"
            std.write_bytes(b"abcd")
            exe1, exe2 = base / "t1", base / "t2"
            suffix = " (compatibility version 1.0.0, current version 1.0.0)"
            def fake_run(command, **kwargs):
                if Path(command[-1]) == std:
                    names = ["@rpath/libstd-x.dylib", "/usr/lib/libSystem.B.dylib"]
                else:
                    names = ["@rpath/libstd-x.dylib", "/private/unknown.dylib"]
                return SimpleNamespace(stdout="\n".join("  " + n + suffix for n in names))
            with patch.object(dynamic.bench, "run", side_effect=fake_run):
                report = dynamic.linkage({"a": exe1, "b": exe2}, base, libdir)
            self.assertEqual(report["toolchain_dylib_logical_bytes"], 4)
            self.assertEqual(report["unresolved_non_system"], ["unknown.dylib"])
            self.assertFalse(report["complete_non_system_inventory"])
            self.assertNotIn("/private", str(report))


if __name__ == "__main__":
    unittest.main()
