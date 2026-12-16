"""Opt-in: a changed build-script input never brings an old artifact back.

The program prints a file and a variable that only its dependency's build
script reads. Every run must print what they hold now: after a change, after
the change is undone, with an empty target directory, in another checkout and
after the store was pruned. On stock Cargo:

  (cd zig && zig build -Drelease)
  CARGO_SLIM_RUN_STOCK_TEST=1 CARGO_SLIM_ZIG_BIN=zig/zig-out/bin python3 -m unittest tests.test_build_inputs

and on ZRust's strict debug entry (Apple Silicon), with the same wrapper and
a store that LLVM builds of the same program filled:

  CARGO_SLIM_TEST_ZRUST=/path/to/zrust CARGO_SLIM_ZIG_BIN=... python3 -m unittest tests.test_build_inputs
"""
from concurrent.futures import ThreadPoolExecutor
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
import unittest

ZIG_BIN = os.environ.get("CARGO_SLIM_ZIG_BIN")
ZRUST = os.environ.get("CARGO_SLIM_TEST_ZRUST")
TOOLCHAIN = os.environ.get("CARGO_SLIM_TEST_TOOLCHAIN")
AUDIT = re.compile(r"zrust-backend-audit-v1: success=1 units=(\d+) native=(\d+) cache=0 "
                   r"llvm_load=0 llvm_compile=0 llvm_helpers=0 llvm_inspect=0 llvm_version=0$")

FILES = {
    "dep/Cargo.toml": '[package]\nname = "dep"\nversion = "0.1.0"\nedition = "2021"\n',
    "dep/build.rs": '''fn main() {
    println!("cargo::rerun-if-changed=input.txt");
    println!("cargo::rerun-if-env-changed=BUILD_INPUT");
    let text = std::fs::read_to_string("input.txt").unwrap();
    let out = std::path::PathBuf::from(std::env::var_os("OUT_DIR").unwrap());
    std::fs::write(out.join("input.rs"), format!("pub const FILE: &str = {:?};", text.trim())).unwrap();
    println!("cargo::rustc-env=SEEN={}", std::env::var("BUILD_INPUT").unwrap_or_default());
}
''',
    "dep/input.txt": "one\n",
    "dep/src/lib.rs": 'include!(concat!(env!("OUT_DIR"), "/input.rs"));\npub const VARIABLE: &str = env!("SEEN");\n',
    "app/Cargo.toml": '[package]\nname = "app"\nversion = "0.1.0"\nedition = "2021"\n[dependencies]\n'
                      'dep = { path = "../dep" }\n[workspace]\nmembers = ["."]\n',
    "app/src/main.rs": 'fn main() { println!("{} {}", dep::FILE, dep::VARIABLE); }\n',
}


class Scenario:
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.base = Path(temporary.name).resolve()
        self.store = self.base / "store"
        self.bin = Path(ZIG_BIN).resolve()
        self.env = {k: v for k, v in os.environ.items()
                    if not k.startswith(("CARGO_", "RUST", "ZRUST_")) or k in ("CARGO_HOME", "RUSTUP_HOME")}

    def checkout(self, name: str) -> Path:
        for path, text in FILES.items():
            target = self.base / name / path
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(text)
        return self.base / name

    def cargo(self, root: Path, value: str) -> str:
        command = [str(self.bin / "cargo-slim"), "--cache", "local", "--store", str(self.store), "--",
                   *([f"+{TOOLCHAIN}"] if TOOLCHAIN else []), "run", "-q", "--offline"]
        return self.output(command, root, dict(self.env, BUILD_INPUT=value)).stdout.strip()

    def output(self, command, root: Path, env: dict) -> subprocess.CompletedProcess:
        result = subprocess.run(command, cwd=root / "app", env=env, capture_output=True, text=True, timeout=300)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        return result

    def events(self) -> list[dict]:
        log = self.store / "log" / "events.jsonl"
        return [json.loads(line) for line in log.read_text().splitlines()] if log.exists() else []

    def check_inputs(self, run) -> None:
        root = self.checkout("first")
        text = root / "dep" / "input.txt"
        self.assertEqual(run(root, "a"), "one a")
        text.write_text("two\n")
        self.assertEqual(run(root, "a"), "two a")
        self.assertEqual(run(root, "b"), "two b")
        text.write_text("one\n")
        self.assertEqual(run(root, "a"), "one a")
        shutil.rmtree(root / "app" / "target")
        self.assertEqual(run(root, "b"), "one b")
        other = self.checkout("second")
        (other / "dep" / "input.txt").write_text("three\n")
        self.assertEqual(run(other, "b"), "three b")


@unittest.skipUnless(os.environ.get("CARGO_SLIM_RUN_STOCK_TEST") == "1" and ZIG_BIN,
                     "set CARGO_SLIM_RUN_STOCK_TEST=1 and CARGO_SLIM_ZIG_BIN")
class StockCargoTest(Scenario, unittest.TestCase):
    def test_inputs(self):
        self.check_inputs(self.cargo)

    def test_inputs_after_a_prune(self):
        self.check_inputs(self.cargo)
        for path in [*self.store.glob("objects/*/*"), *self.store.glob("entries/*/*/*.json")]:
            os.utime(path, (path.stat().st_mtime - 86400,) * 2)
        for path in self.store.glob("entries/*/*/*.json"):
            entry = json.loads(path.read_text())
            path.write_text(json.dumps(dict(entry, created=entry["created"] - 86400)))
        (self.store / "log" / "events.jsonl").unlink()
        self.output([str(self.bin / "cargo-slim-store"), "--store", str(self.store), "prune", "--budget", "1MB", "--apply"],
                    self.base / "first", self.env)
        self.assertEqual(list(self.store.glob("entries/*/*/*.json")), [])
        for name in ("first", "second"):
            shutil.rmtree(self.base / name)
        self.check_inputs(self.cargo)


@unittest.skipUnless(ZRUST and ZIG_BIN, "set CARGO_SLIM_TEST_ZRUST and CARGO_SLIM_ZIG_BIN")
class ZRustTest(Scenario, unittest.TestCase):
    def zrust(self, root: Path, value: str) -> str:
        env = dict(self.env, BUILD_INPUT=value, ZRUST_BACKEND_AUDIT="1", CARGO_SLIM_STORE=str(self.store),
                   RUSTC_WRAPPER=str(self.bin / "cargo-slim-rustc"))
        result = self.output([ZRUST, "cargo", "run", "--offline"], root, env)
        self.audited += [line for line in result.stderr.splitlines() if "zrust-backend-audit-v1:" in line]
        return result.stdout.strip()

    def setUp(self):
        super().setUp()
        self.audited = []

    def check_audit(self) -> None:
        self.assertTrue(self.audited)
        for line in self.audited:
            match = AUDIT.search(line.strip())
            self.assertTrue(match and int(match[1]) == int(match[2]) > 0, f"not native: {line}")

    def test_two_checkouts_with_build_dirs_while_llvm_builds_and_a_prune_run(self):
        roots = {name: self.checkout(name) for name in ("one", "two", "llvm")}
        outside = self.base / "outside"
        outside.mkdir()
        (outside / "kept").write_bytes(b"x" * 100_000)
        for name, root in roots.items():
            (root / "app" / ".cargo").mkdir()
            (root / "app" / ".cargo" / "config.toml").write_text('[build]\nbuild-dir = "intermediate"\n')
            (root / "app" / "target").mkdir()
            (root / "app" / "target" / "away").symlink_to(outside)
        self.cargo(roots["llvm"], "a")
        tool = [str(self.bin / "cargo-slim-store"), "--store", str(self.store)]
        with ThreadPoolExecutor() as pool:
            runs = [pool.submit(self.zrust, roots["one"], "a"), pool.submit(self.zrust, roots["two"], "b"),
                    pool.submit(self.cargo, roots["llvm"], "c")]
            while not all(run.done() for run in runs):
                subprocess.run([*tool, "prune", "--budget", "0", "--apply"], capture_output=True, timeout=60)
            self.assertEqual([run.result() for run in runs], ["one a", "one b", "one c"])
        self.check_audit()
        report = json.loads(self.output([*tool, "report", "--json", *(str(r / "app") for r in roots.values())],
                                        roots["one"], self.env).stdout)
        for found in report["projects"]:
            self.assertEqual(found["build_dir"]["path"], found["path"] + "/intermediate")
            self.assertEqual(found["target_dir"]["symlinks_skipped"], 1)
        self.assertEqual((outside / "kept").stat().st_size, 100_000)

    def test_inputs_beside_an_llvm_store(self):
        self.check_inputs(self.cargo)
        for name in ("first", "second"):
            shutil.rmtree(self.base / name)
        seen = len(self.events())
        self.check_inputs(self.zrust)
        self.check_audit()
        # What LLVM compiled for the same program must not come back here.
        self.assertEqual([e for e in self.events()[seen:] if e["result"] == "hit"], [])


if __name__ == "__main__":
    unittest.main()
