"""Opt-in: relocatable mode (`cargo-slim --relocate`, Zig only) on stock Cargo.

Every unit, including the workspace binary, its build script and the proc
macro, is reused by a second checkout; restored outputs never name the
first checkout; restored Mach-O binaries keep debug info that lldb resolves
from any directory. Needs a real stock Cargo and the built Zig executables:

  (cd zig && zig build -Drelease)
  CARGO_SLIM_RUN_STOCK_TEST=1 CARGO_SLIM_ZIG_BIN=zig/zig-out/bin python3 -m unittest tests.test_relocate
"""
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
UNITS = ("leaf", "mid", "mac", "app", "build_script_build")


@unittest.skipUnless(os.environ.get("CARGO_SLIM_RUN_STOCK_TEST") == "1" and ZIG_BIN,
                     "set CARGO_SLIM_RUN_STOCK_TEST=1 and CARGO_SLIM_ZIG_BIN")
class RelocateTest(unittest.TestCase):
    setUp = stock.CrossCheckoutCacheTest.setUp
    checkout = stock.CrossCheckoutCacheTest.checkout
    events = stock.CrossCheckoutCacheTest.events

    def cargo(self, root: Path, *args: str, env: dict | None = None) -> subprocess.CompletedProcess:
        command = [str(Path(ZIG_BIN).resolve() / "cargo-slim"), "--cache", "local", "--relocate",
                   "--store", str(self.store), "--", *self.pin, *args, "--offline"]
        result = subprocess.run(command, cwd=root, env=dict(self.env, **(env or {})),
                                capture_output=True, text=True, timeout=300)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertNotIn("cargo-slim: warning", result.stderr)
        return result

    def results(self, events: list[dict]) -> dict[str, set]:
        found: dict[str, set] = {}
        for e in events:
            if e.get("crate") in UNITS:
                found.setdefault(e["crate"], set()).add((e["result"], e["reason"]))
        return found

    def binary(self, root: Path) -> Path:
        return next(p for p in (root / "target" / "debug").glob("app*") if p.is_file() and os.access(p, os.X_OK))

    def test_second_checkout_hits_every_unit(self):
        first, second = self.checkout("first"), self.checkout("second")
        self.cargo(first, "build")
        cold = self.results(self.events())
        self.assertEqual(set(cold), set(UNITS))
        self.assertTrue(all(r == {("miss", "no-entry")} for r in cold.values()), cold)
        self.cargo(second, "build")
        warm = self.results(self.events())
        self.assertTrue(all(r == {("hit", "match")} for r in warm.values()), warm)
        self.assertEqual(subprocess.run([self.binary(second)], capture_output=True, text=True).stdout.strip(),
                         "mid 1 42 false")
        # Nothing restored into the second checkout names the first one.
        needle = str(first).encode()
        for path in (second / "target").rglob("*"):
            if path.is_file() and "incremental" not in path.parts:
                self.assertNotIn(needle, path.read_bytes(), path)

    def test_units_are_stored_after_their_wrapper_returns(self):
        first, second = self.checkout("first"), self.checkout("second")
        self.cargo(first, "build")
        events = [e for e in self.events() if e.get("crate") in UNITS]
        self.assertTrue(all(e.get("stored") for e in events), events)
        # Dependents key on the proc macro's identity, so it is stored in place.
        self.assertEqual({e["crate"] for e in events if e.get("detached")}, set(UNITS) - {"mac"})
        # cargo-slim waited for every store: nothing is left half done.
        self.assertEqual([p.name for p in (self.store / "tmp").iterdir()], [])
        if sys.platform == "darwin":
            # Cargo copied the binary out before the store replaced it: the
            # copy shares the store's compressed blocks all the same.
            self.assertTrue(os.stat(self.binary(first)).st_flags & 0x20, "UF_COMPRESSED")
        self.cargo(second, "build", env={"CARGO_SLIM_DETACH": "0"})
        self.assertTrue(all(r == {("hit", "match")} for r in self.results(self.events()).values()))
        self.store = self.base / "store-in-place"
        self.log = self.store / "log" / "events.jsonl"
        self.cargo(self.checkout("third"), "build", env={"CARGO_SLIM_DETACH": "0"})
        events = [e for e in self.events() if e.get("crate") in UNITS]
        self.assertTrue(events and all(e.get("stored") and not e.get("detached") for e in events), events)

    def test_scanner_check_runs_once_a_day_per_store(self):
        stamp = self.store / "log" / "scan-check"
        root = self.checkout("first")
        self.cargo(root, "build")
        self.assertFalse(stamp.exists())
        # Whether it warns depends on the host; that it ran is recorded.
        command = [str(Path(ZIG_BIN).resolve() / "cargo-slim"), "--cache", "local", "--relocate",
                   "--store", str(self.store), "--", *self.pin, "build", "--offline"]
        env = {k: v for k, v in self.env.items() if k != "CARGO_SLIM_SCAN_CHECK"}
        first = subprocess.run(command, cwd=root, env=env, capture_output=True, text=True, timeout=300)
        self.assertEqual(first.returncode, 0, first.stderr)
        self.assertTrue(stamp.exists())
        self.assertEqual(sorted(p.name for p in (self.store / "tmp").iterdir()), [])
        again = subprocess.run(command, cwd=root, env=env, capture_output=True, text=True, timeout=300)
        self.assertNotIn("cargo-slim: warning", again.stderr)

    def test_unit_whose_input_changed_during_its_compile_is_not_stored(self):
        # A rustc that rewrites the unit's source once it has compiled it:
        # the bytes on disk are no longer the ones the outputs came from.
        source = self.base / "vendor" / "leaf-0.1.0" / "src" / "lib.rs"
        shim = self.base / "rustc-shim"
        shim.write_text('#!/bin/sh\nrustc "$@"\ncode=$?\n'
                        f'case " $* " in *" --crate-name leaf "*) touch "{source}";; esac\nexit $code\n')
        shim.chmod(0o755)
        self.cargo(self.checkout("first"), "build", env={"RUSTC": str(shim)})
        events = {e["crate"]: e for e in self.events() if e.get("crate") in UNITS}
        self.assertEqual((events["leaf"].get("stored"), events["leaf"].get("store_reason")), (False, "input-modified"))
        self.assertTrue(events["mid"].get("stored"), events["mid"])

    def objects(self, root: Path) -> set:
        return {p.name for p in (root / "target").rglob("app.*.rcgu.o")}

    def test_workspace_edit_misses_and_revert_hits(self):
        root = self.checkout("first")
        self.cargo(root, "build")
        self.events()
        built = self.objects(root)
        # rustc keeps a binary's objects for its debug map on macOS only.
        self.assertEqual(bool(built), sys.platform == "darwin")
        main = root / "src" / "main.rs"
        original = main.read_text()
        main.write_text(original.replace('"{}"', '"{} "'))
        self.cargo(root, "build")
        events = self.events()
        self.assertEqual(self.results(events)["app"], {("miss", "input-changed")})
        # The incremental recompile is stored too, reused codegen units and all.
        app = [e for e in events if e.get("crate") == "app"]
        self.assertTrue(app and all(e.get("stored") for e in app), [e.get("store_reason") for e in app])
        main.write_text(original)
        self.cargo(root, "build")
        self.assertEqual(self.results(self.events())["app"], {("hit", "match")})
        self.assertEqual(subprocess.run([self.binary(root)], capture_output=True, text=True).stdout.strip(),
                         "mid 1 42 false")
        # The edit's codegen-unit objects do not outlive the restore.
        self.assertEqual(self.objects(root), built)

    @unittest.skipUnless(sys.platform == "darwin" and shutil.which("lldb"), "macOS with lldb")
    def test_restored_binary_debug_info_resolves_anywhere(self):
        first, second = self.checkout("first"), self.checkout("second")
        self.cargo(first, "build")
        self.cargo(second, "build")
        binary = self.binary(second)
        subprocess.run(["codesign", "-v", binary], check=True)
        lldb = subprocess.run(["lldb", "--batch", "-o", "breakpoint set -n app::main",
                               "-o", "breakpoint set -n mid::describe", binary],
                              cwd=self.base, capture_output=True, text=True, timeout=120)
        self.assertIn("at main.rs:1", lldb.stdout, lldb.stdout + lldb.stderr)
        # A library's lines come from the objects inside its rlib: the loose
        # copies rustc leaves beside it are neither stored nor restored.
        self.assertIn("at lib.rs:2", lldb.stdout, lldb.stdout + lldb.stderr)
        for root in (first, second):
            loose = {p.name.split(".")[0].split("-")[0] for p in (root / "target").rglob("*.rcgu.o")
                     if "incremental" not in p.parts}
            self.assertEqual(loose, {"app"}, root)
        debug_map = subprocess.run(["dsymutil", "--dump-debug-map", binary], cwd=self.base,
                                   capture_output=True, text=True)
        self.assertNotIn("warning", debug_map.stderr)
        self.assertIn(str(second), debug_map.stdout)


if __name__ == "__main__":
    unittest.main()
