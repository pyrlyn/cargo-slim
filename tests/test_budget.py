"""Opt-in: `cargo-slim-store prune --budget` (Zig only).

Synthetic stores pin what is chosen and what is never touched; the stock
Cargo tests prove that a removed unit is rebuilt correctly and that builds,
restores and prunes can run at the same time. Needs the Zig executables, and
for the second part a stock Cargo:

  (cd zig && zig build -Drelease)
  CARGO_SLIM_RUN_STOCK_TEST=1 CARGO_SLIM_ZIG_BIN=zig/zig-out/bin python3 -m unittest tests.test_budget
"""
import fcntl
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import unittest

TESTS = Path(__file__).resolve().parent
sys.path.insert(0, str(TESTS.parent))
sys.path.insert(0, str(TESTS.parent / "scripts"))
from scripts import slim_cache as cache  # noqa: E402
from tests import test_slim_cache_stock as stock  # noqa: E402
from tests.test_report import snapshot  # noqa: E402

ZIG_BIN = os.environ.get("CARGO_SLIM_ZIG_BIN")
DAY = 86400
KB = 1024
# The VERSION file alone takes a block, and no plan removes it.
EMPTY = "4KiB"


def prune(store: Path, *args, env=None) -> subprocess.CompletedProcess:
    command = [str(Path(ZIG_BIN).resolve() / "cargo-slim-store"), "--store", str(store), "prune", *map(str, args)]
    return subprocess.run(command, env=env, capture_output=True, text=True, timeout=120)


def allocated(root: Path) -> int:
    return sum(p.lstat().st_blocks * 512 for p in root.rglob("*") if p.is_file() and not p.is_symlink())


@unittest.skipUnless(ZIG_BIN, "set CARGO_SLIM_ZIG_BIN")
class PlanTest(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.base = Path(temporary.name).resolve()
        self.root = self.base / "store"
        self.store = cache.Store(self.root).open()
        self.now = time.time()

    def blob(self, size: int, age: float = 30 * DAY) -> str:
        data = os.urandom(size)
        digest = hashlib.sha256(data).hexdigest()
        self.store.put_blob(data, digest)
        os.utime(self.store.object_path(digest), (self.now - age,) * 2)
        return digest

    def unit(self, name: str, blobs: list[str], age: float = 30 * DAY, rebuild_ms: float | None = 1000) -> Path:
        l1 = hashlib.sha256(name.encode()).hexdigest()
        path = self.store.entry_dir(l1) / ("0" * 32 + ".json")
        path.parent.mkdir(parents=True)
        entry = {"schema": 1, "l1": l1, "crate": name, "extra": "", "created": self.now - age,
                 "outputs": [{"name": d[:8], "sha256": d, "size": 1, "mode": 420} for d in blobs]}
        if rebuild_ms is not None:
            entry["rustc_ms"] = rebuild_ms
        path.write_text(json.dumps(entry))
        return path

    def hit(self, path: Path, age: float) -> None:
        self.store.log({"ts": self.now - age, "result": "hit", "l1": path.parent.name[:16], "variant": path.stem, "wall_ms": 3})

    def plan(self, budget, *args, code: int = 0) -> dict:
        result = prune(self.root, "--budget", budget, "--json", *args)
        self.assertEqual(result.returncode, code, result.stdout + result.stderr)
        return json.loads(result.stdout)

    def names(self, plan: dict) -> list[str]:
        return [c.get("unit") or c["kind"] for c in plan["candidates"]]

    def test_old_and_cheap_goes_first_and_only_with_apply(self):
        cheap_old = self.unit("cheap_old", [self.blob(200 * KB)], rebuild_ms=100)
        costly_old = self.unit("costly_old", [self.blob(200 * KB)], rebuild_ms=60000)
        unknown_old = self.unit("unknown_old", [self.blob(200 * KB)], rebuild_ms=None)
        useful = self.unit("useful", [self.blob(200 * KB)], rebuild_ms=100)
        self.hit(useful, age=DAY)
        before = snapshot(self.root)
        self.assertEqual(self.names(self.plan("700KiB")), ["cheap_old"])
        self.assertEqual(self.names(self.plan("500KiB")), ["cheap_old", "useful"])
        self.assertEqual(self.names(self.plan("300KiB")), ["cheap_old", "useful", "costly_old"])
        self.assertEqual(self.names(self.plan("1GB")), [])
        self.assertIn("Nothing was deleted", prune(self.root, "--budget", "500KiB").stdout)
        self.assertEqual(snapshot(self.root), before, "a preview wrote something")

        plan = self.plan("500KiB", "--apply")
        self.assertTrue(plan["met"])
        self.assertEqual(plan["after_bytes"], allocated(self.root))
        self.assertLessEqual(plan["after_bytes"], 500 * KB)
        self.assertEqual(plan["after_bytes"], plan["planned_bytes"])
        self.assertEqual([p.exists() for p in (cheap_old, useful, costly_old, unknown_old)], [False, False, True, True])
        self.assertEqual(len(list((self.root / "objects").rglob("*/*"))), 2)

    def test_small_units_stay_when_a_later_one_makes_enough_room(self):
        self.unit("small", [self.blob(8 * KB)], rebuild_ms=10)
        self.unit("large", [self.blob(900 * KB)], rebuild_ms=1000)
        self.assertEqual(self.names(self.plan("100KiB")), ["large"])

    def test_a_shared_blob_goes_with_its_last_unit(self):
        shared = self.blob(400 * KB)
        first = self.unit("first", [shared, self.blob(100 * KB)], rebuild_ms=10)
        second = self.unit("second", [shared, self.blob(100 * KB)], rebuild_ms=10000)
        plan = self.plan("530KiB", "--apply")
        self.assertEqual(self.names(plan), ["first"])
        self.assertTrue(self.store.object_path(shared).exists())
        self.assertLess(plan["freed_max_bytes"], 200 * KB)
        self.assertEqual((first.exists(), second.exists()), (False, True))
        self.plan(EMPTY, "--apply")
        self.assertFalse(self.store.object_path(shared).exists())

    def test_recent_units_and_unfinished_writes_stay(self):
        fresh = self.unit("fresh", [self.blob(300 * KB)], age=60, rebuild_ms=1)
        used = self.unit("used", [self.blob(300 * KB)], rebuild_ms=1)
        self.hit(used, age=60)
        in_flight = self.blob(100 * KB, age=5)
        orphan = self.blob(100 * KB)
        tmp = self.root / "tmp"
        leftover, young, pending, lock = (tmp / n for n in (
            f"{orphan}.4711.0123456789ab", f"{orphan}.4712.0123456789ab", "pending.4711.0123456789ab", "unit-0123.lock"))
        for path in (leftover, young, pending, lock):
            path.write_bytes(b"x" * 50 * KB)
        for path in (leftover, pending, lock):
            os.utime(path, (self.now - DAY,) * 2)
        plan = self.plan("100KiB", "--apply", code=1)
        self.assertEqual(sorted(self.names(plan)), ["blob", "temporary file"])
        self.assertFalse(plan["met"])
        self.assertEqual(plan["over_budget_bytes"], allocated(self.root) - 100 * KB)
        self.assertEqual(sum(k["bytes"] for k in plan["not_freed"]), plan["after_bytes"])
        reasons = " ".join(k["reason"] for k in plan["not_freed"])
        self.assertIn("2 units stored or used in the last 10 minutes", reasons)
        self.assertIn("blobs written in the last 10 minutes", reasons)
        for path in (fresh, used, young, pending, lock, self.store.object_path(in_flight)):
            self.assertTrue(path.exists(), path)
        for path in (leftover, self.store.object_path(orphan)):
            self.assertFalse(path.exists(), path)
        self.assertIn("over the budget", prune(self.root, "--budget", "100KiB").stdout)

    def test_quarantine_only_when_asked(self):
        bad = self.root / "quarantine" / "1-blob-x"
        bad.write_bytes(b"x" * 100 * KB)
        self.assertIn("--quarantine", self.plan(EMPTY)["not_freed"][0]["reason"])
        self.assertEqual(self.names(self.plan(EMPTY, "--quarantine")), ["quarantined file"])

    def test_nothing_outside_the_store_is_touched(self):
        outside = self.base / "outside"
        outside.mkdir()
        digest = "ab" + "0" * 62
        (outside / digest).write_bytes(b"x" * 300 * KB)
        (outside / "left.1.0123456789ab").write_bytes(b"x" * 300 * KB)
        for path in outside.iterdir():
            os.utime(path, (self.now - DAY,) * 2)
        (self.root / "objects" / "ab").symlink_to(outside)
        (self.root / "tmp" / "away").symlink_to(outside)
        self.unit("linked", [digest])
        before = snapshot(outside)
        self.plan(EMPTY, "--apply", "--quarantine")
        self.assertEqual(snapshot(outside), before)
        self.assertTrue((self.root / "objects" / "ab").is_symlink())

    def test_an_unreadable_entry_protects_every_blob(self):
        hidden = self.unit("hidden", [self.blob(100 * KB)])
        self.unit("plain", [self.blob(100 * KB)])
        self.blob(100 * KB)
        hidden.chmod(0)
        plan = self.plan(EMPTY, "--apply", code=1)
        self.assertEqual(plan["candidates"], [])
        self.assertIn("could not be read", plan["not_freed"][0]["reason"])
        hidden.chmod(0o600)
        hidden.write_text("{torn")
        self.assertIn("corrupt entry", self.names(self.plan(EMPTY, "--apply")))
        self.assertEqual([p for p in (self.root / "objects").rglob("*") if p.is_file()], [])

    def test_waits_for_the_lock_and_then_gives_up(self):
        path = self.unit("old", [self.blob(100 * KB)])
        with self.store.hold():
            result = prune(self.root, "--budget", EMPTY, "--apply")
            self.assertEqual(result.returncode, 1)
            self.assertIn("the store is busy", result.stderr)
            self.assertTrue(path.exists())
            # A preview needs no lock.
            self.assertEqual(self.names(self.plan(EMPTY)), ["old"])
        with open(self.root / cache.PRUNE_LOCK, "w") as held:
            fcntl.flock(held, fcntl.LOCK_SH)
            threading.Timer(0.5, lambda: fcntl.flock(held, fcntl.LOCK_UN)).start()
            self.assertEqual(self.names(self.plan(EMPTY, "--apply")), ["old"])

    def test_arguments(self):
        for args in (["--budget", "lots"], ["--budget", "-1"], ["--budget", "1GB", "--crate", "x"],
                     ["--budget", "1GB", "--older-than-days", "3"], []):
            self.assertEqual(prune(self.root, *args).returncode, 2, args)
        missing = prune(self.base / "none", "--budget", "0")
        self.assertEqual(missing.returncode, 1)
        self.assertFalse((self.base / "none").exists())


@unittest.skipUnless(os.environ.get("CARGO_SLIM_RUN_STOCK_TEST") == "1" and ZIG_BIN,
                     "set CARGO_SLIM_RUN_STOCK_TEST=1 and CARGO_SLIM_ZIG_BIN")
class StockCargoTest(unittest.TestCase):
    setUp = stock.CrossCheckoutCacheTest.setUp
    checkout = stock.CrossCheckoutCacheTest.checkout
    events = stock.CrossCheckoutCacheTest.events
    results = stock.CrossCheckoutCacheTest.results

    def cargo(self, root: Path, *args: str, python: bool = False) -> str:
        launch = [sys.executable, str(stock.WRAPPER)] if python else [str(Path(ZIG_BIN).resolve() / "cargo-slim")]
        command = [*launch, "--cache", "local",
                   "--store", str(self.store), "--", *self.pin, *args, "--offline"]
        result = subprocess.run(command, cwd=root, env=self.env, capture_output=True, text=True, timeout=300)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertNotIn("cargo-slim: warning", result.stderr)
        return result.stdout.strip()

    def age_store(self, seconds: int = DAY) -> None:
        """Move everything the plan judges by into the past."""
        for path in [*self.store.glob("objects/*/*"), *self.store.glob("entries/*/*/*.json")]:
            info = path.stat()
            os.utime(path, (info.st_mtime - seconds,) * 2)
        for path in self.store.glob("entries/*/*/*.json"):
            entry = json.loads(path.read_text())
            entry["created"] -= seconds
            path.write_text(json.dumps(entry, sort_keys=True, separators=(",", ":")))
        if self.log.exists():
            events = [json.loads(line) for line in self.log.read_text().splitlines()]
            self.log.write_text("".join(json.dumps(dict(e, ts=e["ts"] - seconds)) + "\n" for e in events))

    def check_references(self) -> None:
        for path in self.store.glob("entries/*/*/*.json"):
            for output in json.loads(path.read_text())["outputs"]:
                digest = output["sha256"]
                self.assertTrue((self.store / "objects" / digest[:2] / digest).exists(), f"{path} lost {digest}")

    def test_a_removed_unit_is_rebuilt(self):
        first = self.checkout("first")
        expected = self.cargo(first, "run", "-q")
        self.age_store()
        applied = prune(self.store, "--budget", "0", "--apply", "--json")
        self.assertGreater(len(json.loads(applied.stdout)["candidates"]), 0)
        self.assertEqual(list(self.store.glob("entries/*/*/*.json")), [])
        # The first checkout's own outputs do not depend on the store.
        self.assertEqual(self.cargo(first, "run", "-q"), expected)
        self.events()
        second = self.checkout("second")
        self.assertEqual(self.cargo(second, "run", "-q"), expected)
        self.assertEqual(self.results(self.events())["leaf"], ("miss", "no-entry"))
        third = self.checkout("third")
        self.assertEqual(self.cargo(third, "run", "-q"), expected)
        self.assertEqual(self.results(self.events())["leaf"], ("hit", "match"))
        self.check_references()

    def test_a_build_stores_and_restores_only_between_prunes(self):
        for python in (False, True):
            with self.subTest(python=python):
                self.store = self.base / f"store-{python}"
                self.log = self.store / "log" / "events.jsonl"
                cache.Store(self.store).open()
                for name, expected in (("miss", "miss"), ("hit", "hit")):
                    root = self.checkout(f"{name}-{python}")
                    build = threading.Thread(target=self.cargo, args=(root, "build"), kwargs={"python": python})
                    with open(self.store / cache.PRUNE_LOCK, "w") as held:
                        fcntl.flock(held, fcntl.LOCK_EX)
                        before = sorted(self.store.glob("entries/*/*/*.json"))
                        build.start()
                        time.sleep(3)
                        self.assertTrue(build.is_alive())
                        self.assertEqual(sorted(self.store.glob("entries/*/*/*.json")), before)
                        self.assertEqual([p for p in (root / "target").rglob("libleaf*") if expected == "hit"], [])
                    build.join()
                    self.assertEqual(self.results(self.events())["leaf"][0], expected)

    def test_builds_restores_and_prunes_at_the_same_time(self):
        expected = self.cargo(self.checkout("warm"), "run", "-q")
        stop, problems, rounds = threading.Event(), [], []

        def prune_on():
            # Ages the store under the builds' feet, so every round has
            # something to delete: far harsher than any real schedule.
            while not stop.is_set():
                with open(self.store / cache.PRUNE_LOCK) as lock:
                    fcntl.flock(lock, fcntl.LOCK_EX)
                    try:
                        self.age_store()
                    except Exception as error:  # noqa: BLE001
                        problems.append(error)
                result = prune(self.store, "--budget", "0", "--apply", "--json")
                if "the store is busy" in result.stderr:
                    continue
                try:
                    rounds.append(len(json.loads(result.stdout)["candidates"]))
                except ValueError:
                    problems.append(result.stderr)

        def build(number: int):
            try:
                for turn in range(3):
                    root = self.checkout(f"parallel-{number}-{turn}")
                    # Both wrappers share the store, and so the lock.
                    out = self.cargo(root, "run", "-q", python=number == 0)
                    if out != expected:
                        problems.append(out)
                    shutil.rmtree(root / "target")
                    if self.cargo(root, "run", "-q") != expected:
                        problems.append("second run differs")
            except BaseException as error:  # noqa: BLE001
                problems.append(error)

        pruner = threading.Thread(target=prune_on)
        builders = [threading.Thread(target=build, args=(n,)) for n in range(4)]
        for thread in [pruner, *builders]:
            thread.start()
        for thread in builders:
            thread.join()
        stop.set()
        pruner.join()
        self.assertEqual(problems, [])
        self.assertGreater(sum(rounds), 0, "no prune removed anything")
        self.check_references()


if __name__ == "__main__":
    unittest.main()
