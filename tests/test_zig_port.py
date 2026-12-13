"""Opt-in: the Zig port shares one store with the Python implementation.

An entry inserted by either implementation is hit by the other, both compute
the same keys, and the store tools print byte-identical JSON over the same
store. Needs a real stock Cargo and the built Zig executables:

  (cd zig && zig build -Drelease)
  CARGO_SLIM_RUN_STOCK_TEST=1 CARGO_SLIM_ZIG_BIN=zig/zig-out/bin python3 -m unittest tests.test_zig_port
"""
import json
import os
from pathlib import Path
import subprocess
import sys
import unittest

TESTS = Path(__file__).resolve().parent
sys.path.insert(0, str(TESTS.parent))
from tests import test_slim_cache_stock as stock  # noqa: E402

ROOT = TESTS.parent
ZIG_BIN = os.environ.get("CARGO_SLIM_ZIG_BIN")
PYTHON = [sys.executable, str(ROOT / "scripts" / "cargo_slim.py")]


@unittest.skipUnless(os.environ.get("CARGO_SLIM_RUN_STOCK_TEST") == "1" and ZIG_BIN,
                     "set CARGO_SLIM_RUN_STOCK_TEST=1 and CARGO_SLIM_ZIG_BIN")
class SharedStoreTest(unittest.TestCase):
    setUp = stock.CrossCheckoutCacheTest.setUp
    checkout = stock.CrossCheckoutCacheTest.checkout
    events = stock.CrossCheckoutCacheTest.events
    results = stock.CrossCheckoutCacheTest.results

    def zig(self, name: str) -> str:
        return str(Path(ZIG_BIN).resolve() / name)

    def cargo(self, launch: list, root: Path, *args: str) -> None:
        command = [*launch, "--cache", "local", "--store", str(self.store), "--", *self.pin, *args, "--offline"]
        result = subprocess.run(command, cwd=root, env=self.env, capture_output=True, text=True, timeout=300)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertNotIn("cargo-slim: warning", result.stderr)

    def keys(self, events: list[dict]) -> dict[str, str]:
        return {e["crate"]: e["l1"] for e in events if e.get("l1") and e["crate"] in ("leaf", "mid", "mac")}

    def test_each_implementation_hits_the_others_entries(self):
        for first, second in ((PYTHON, [self.zig("cargo-slim")]), ([self.zig("cargo-slim")], PYTHON)):
            with self.subTest(first=first[-1], second=second[-1]):
                for path in (self.store / "entries", self.store / "ident"):
                    if path.exists():
                        subprocess.run(["rm", "-rf", str(path)], check=True)
                tag = Path(first[-1]).name
                self.cargo(first, self.checkout(f"a-{tag}"), "build")
                inserted = self.events()
                self.assertEqual(self.results(inserted)["leaf"], ("miss", "no-entry"))
                self.cargo(second, self.checkout(f"b-{tag}"), "build")
                reused = self.events()
                results = self.results(reused)
                self.assertEqual(results["leaf"], ("hit", "match"))
                self.assertEqual(results["mid"], ("hit", "match"))  # proc-macro identity shared too
                self.assertEqual(self.keys(inserted), self.keys(reused))

    def test_store_tools_print_identical_json(self):
        self.cargo(PYTHON, self.checkout("a"), "build")
        second = self.checkout("b")
        self.cargo([self.zig("cargo-slim")], second, "build", "--timings")
        report = next((second / "target" / "cargo-timings").glob("cargo-timing-*.html"))
        commands = [["stats"], ["verify"], ["explain"], ["explain", "--crate", "leaf"],
                    ["timings", "--cargo-timings", str(report)]]
        for args in commands:
            with self.subTest(args=args):
                python = subprocess.run([sys.executable, str(ROOT / "scripts" / "slim_store.py"),
                                         "--store", str(self.store), *args], capture_output=True, text=True)
                zig = subprocess.run([self.zig("cargo-slim-store"), "--store", str(self.store), *args],
                                     capture_output=True, text=True)
                self.assertEqual((zig.returncode, zig.stdout), (python.returncode, python.stdout), zig.stderr)
        self.assertTrue(json.loads(zig.stdout)["critical_path"])


if __name__ == "__main__":
    unittest.main()
