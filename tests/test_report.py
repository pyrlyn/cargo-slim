"""Opt-in: `cargo-slim-store report` (Zig only) on stock Cargo projects.

The report must name where space goes for exactly the projects it is given:
no build, no write, nothing behind a symlink, nothing counted twice, and
unknown values left unknown. Needs a stock Cargo and the Zig executables:

  (cd zig && zig build -Drelease)
  CARGO_SLIM_RUN_STOCK_TEST=1 CARGO_SLIM_ZIG_BIN=zig/zig-out/bin python3 -m unittest tests.test_report
"""
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import unittest

TESTS = Path(__file__).resolve().parent
sys.path.insert(0, str(TESTS.parent))
from tests import test_slim_cache_stock as stock  # noqa: E402

ZIG_BIN = os.environ.get("CARGO_SLIM_ZIG_BIN")


def snapshot(root: Path) -> dict[str, tuple]:
    """Everything a command that only reads must leave alone, atimes aside."""
    found = {}
    for path in sorted(root.rglob("*")):
        info = path.lstat()
        digest = hashlib.sha256(path.read_bytes()).hexdigest() if path.is_file() and not path.is_symlink() else None
        found[str(path.relative_to(root))] = (info.st_mode, info.st_size, info.st_mtime_ns, info.st_ino, digest)
    return found


@unittest.skipUnless(os.environ.get("CARGO_SLIM_RUN_STOCK_TEST") == "1" and ZIG_BIN,
                     "set CARGO_SLIM_RUN_STOCK_TEST=1 and CARGO_SLIM_ZIG_BIN")
class ReportTest(unittest.TestCase):
    setUp = stock.CrossCheckoutCacheTest.setUp
    checkout = stock.CrossCheckoutCacheTest.checkout

    def cargo(self, root: Path, *args: str) -> None:
        command = [str(Path(ZIG_BIN).resolve() / "cargo-slim"), "--cache", "local",
                   "--store", str(self.store), "--", *self.pin, *args, "--offline"]
        result = subprocess.run(command, cwd=root, env=self.env, capture_output=True, text=True, timeout=300)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def tool(self, *args, code: int = 0) -> subprocess.CompletedProcess:
        command = [str(Path(ZIG_BIN).resolve() / "cargo-slim-store"), "--store", str(self.store), *map(str, args)]
        result = subprocess.run(command, cwd=self.base, env=self.env, capture_output=True, text=True, timeout=120)
        self.assertEqual(result.returncode, code, result.stdout + result.stderr)
        return result

    def report(self, *projects) -> dict:
        return json.loads(self.tool("report", "--json", *projects).stdout)

    def with_build_dir(self, root: Path, build_dir) -> Path:
        config = root / ".cargo" / "config.toml"
        config.write_text(config.read_text() + f'[build]\nbuild-dir = "{build_dir}"\n')
        return root

    def test_two_checkouts_and_a_separate_build_dir(self):
        first = self.checkout("first")
        second = self.with_build_dir(self.checkout("second"), "intermediate")
        self.cargo(first, "build")
        self.cargo(second, "build")
        before = snapshot(self.base)
        report = self.report(first, second)
        self.assertEqual(self.report(first, second), report)
        text = self.tool("report", first, second).stdout
        self.assertEqual(snapshot(self.base), before, "the report wrote something")

        one, two = report["projects"]
        self.assertEqual(report["schema"], 1)
        self.assertEqual([one["error"], two["error"], report["store"]["error"]], [None] * 3)
        self.assertIsNone(one["build_dir"])
        self.assertEqual(two["build_dir"]["path"], str(second / "intermediate"))
        self.assertFalse(two["build_dir"]["outside_project"])
        for found in (one["target_dir"], two["target_dir"], two["build_dir"], report["store"]):
            self.assertGreater(found["files"], 0)
            self.assertGreater(found["allocated_bytes"], 0)
            self.assertGreaterEqual(found["freed_max_bytes"], found["freed_min_bytes"] or 0)
        # Each checkout is told apart by its own build directory.
        self.assertEqual(one["cache"]["hits"], 0)
        self.assertGreater(one["cache"]["misses"], 0)
        self.assertGreater(two["cache"]["hits"], 0)
        self.assertGreater(two["cache"]["rebuild_ms_avoided"], 0)
        self.assertIsNone(two["cache"]["uncached"])
        self.assertEqual(report["store"]["events"]["hits"], two["cache"]["hits"])
        self.assertEqual(report["store"]["entries"], len(report["store"]["units"]))
        self.assertEqual(sum(u["hits"] for u in report["store"]["units"]), two["cache"]["hits"])
        for unit in report["store"]["units"]:
            self.assertGreater(unit["rebuild_ms"], 0)
            self.assertEqual(unit["restore_ms_mean"] is None, unit["hits"] == 0)
        for expected in (str(first), str(second / "intermediate"), "same as target", "most time saved", "Together"):
            self.assertIn(expected, text)

    def test_python_events_and_older_logs(self):
        first, second = self.checkout("first"), self.checkout("second")
        result = subprocess.run([sys.executable, str(stock.WRAPPER), "--cache", "local", "--store", str(self.store), "--",
                                 *self.pin, "build", "--offline"], cwd=first, env=self.env, capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.cargo(second, "build")
        one, two = self.report(first, second)["projects"]
        self.assertGreater(one["cache"]["misses"], 0)
        self.assertGreater(two["cache"]["hits"], 0)
        # A log from before events named their build directory stays readable:
        # its uses are counted for the store and claimed for no project.
        events = [json.loads(line) for line in self.log.read_text().splitlines()]
        self.log.write_text("".join(json.dumps({k: v for k, v in e.items() if k != "build"}) + "\n" for e in events))
        report = self.report(first, second)
        self.assertEqual([p["cache"] for p in report["projects"]], [None, None])
        self.assertEqual(report["store"]["unattributed_events"], len(events))
        self.assertEqual(report["store"]["events"]["hits"], two["cache"]["hits"])

    def test_symlinks_are_not_followed(self):
        outside = self.base / "outside"
        outside.mkdir()
        (outside / "big").write_bytes(os.urandom(1 << 20))
        linked = self.checkout("linked")
        (linked / "target").symlink_to(outside)
        inner = self.checkout("inner")
        (inner / "target").mkdir()
        (inner / "target" / "own").write_bytes(b"x" * 5000)
        (inner / "target" / "away").symlink_to(outside)
        through = self.with_build_dir(self.checkout("through"), "away/build")
        (through / "away").symlink_to(outside)
        (outside / "build").mkdir()
        a, b, c = self.report(linked, inner, through)["projects"]
        self.assertEqual(a["target_dir"]["not_measured"], "symlink: not followed")
        self.assertIsNone(a["target_dir"]["allocated_bytes"])
        self.assertEqual((b["target_dir"]["files"], b["target_dir"]["logical_bytes"], b["target_dir"]["symlinks_skipped"]),
                         (1, 5000, 1))
        self.assertEqual(c["build_dir"]["not_measured"], "reached through a symlink: not followed")

    def test_shared_directories_and_hard_links_count_once(self):
        first, second = (self.with_build_dir(self.checkout(n), self.base / "shared") for n in ("first", "second"))
        (self.base / "shared").mkdir()
        (self.base / "shared" / "blob").write_bytes(os.urandom(100_000))
        (first / "target").mkdir()
        os.link(self.base / "shared" / "blob", first / "target" / "blob")
        os.link(self.base / "shared" / "blob", first / "target" / "again")
        report = self.report(first, second, first)
        one, two, _ = report["projects"]
        self.assertTrue(one["build_dir"]["outside_project"])
        self.assertEqual(one["target_dir"]["files"], 1)
        self.assertEqual(one["target_dir"]["logical_bytes"], 100_000)
        # Another name keeps the bytes: removing this directory frees nothing for sure.
        self.assertIn(one["target_dir"]["freed_min_bytes"], (0, None))
        self.assertEqual(two["build_dir"]["logical_bytes"], 100_000)
        self.assertEqual((report["total"]["files"], report["total"]["logical_bytes"]), (1, 100_000))

    def test_unknown_stays_unknown(self):
        root = self.checkout("first")
        (self.base / "plain").mkdir()
        report = self.report(root, self.base / "plain", self.base / "missing")
        ok, plain, missing = report["projects"]
        self.assertEqual(ok["target_dir"]["not_measured"], "absent")
        self.assertIsNone(ok["target_dir"]["files"])
        self.assertIsNone(ok["cache"])
        self.assertEqual(plain["error"], "no Cargo.toml")
        self.assertEqual(missing["error"], "no such directory")
        self.assertIsNotNone(report["store"]["error"])
        self.assertIsNone(report["store"]["allocated_bytes"])
        self.assertFalse(self.store.exists(), "a report must not create the store")
        self.assertFalse((root / "target").exists())
        self.assertIn("not measured", self.tool("report", root).stdout)
        self.assertIn("at least one project", self.tool("report", code=2).stderr)

    def test_a_target_directory_around_the_sources_is_refused(self):
        root = self.checkout("first")
        config = root / ".cargo" / "config.toml"
        config.write_text(config.read_text() + '[build]\ntarget-dir = "."\n')
        (found,) = self.report(root)["projects"]
        self.assertEqual(found["target_dir"]["not_measured"], "contains the project itself")

    @unittest.skipUnless(sys.platform == "darwin", "APFS clones")
    def test_clones_are_not_counted_twice(self):
        root = self.checkout("first")
        (root / "target").mkdir()
        one = root / "target" / "one"
        one.write_bytes(os.urandom(4 << 20))
        subprocess.run(["cp", "-c", one, root / "target" / "two"], check=True)
        (found,) = self.report(root)["projects"]
        space = found["target_dir"]
        self.assertGreaterEqual(space["allocated_bytes"], 8 << 20)
        self.assertLess(space["physical_bytes"], 5 << 20)
        # A third clone elsewhere keeps the blocks.
        shutil.move(root / "target" / "two", self.base / "two")
        (found,) = self.report(root)["projects"]
        self.assertEqual(found["target_dir"]["freed_min_bytes"], 0)


if __name__ == "__main__":
    unittest.main()
