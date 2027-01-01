"""Opt-in real stock Cargo tests for the cross-checkout unit cache.

A vendored directory source stands in for the registry: like crates.io
packages it lives outside every checkout, is compiled without incremental,
and has a build script, a proc macro and a feature. Every run uses fresh
temporary directories; no user cache, config or toolchain is touched.
"""
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
WRAPPER = ROOT / "scripts" / "cargo_slim.py"
TOOLCHAIN = os.environ.get("CARGO_SLIM_TEST_TOOLCHAIN")
OLD_TOOLCHAIN = os.environ.get("CARGO_SLIM_TEST_OLD_TOOLCHAIN")
TARGET = os.environ.get("CARGO_SLIM_TEST_TARGET")
# CARGO_SLIM_TEST_CLI runs the same tests against another implementation of
# cargo_slim.py, such as the Zig `cargo-slim` executable.
LAUNCH = [os.environ["CARGO_SLIM_TEST_CLI"]] if os.environ.get("CARGO_SLIM_TEST_CLI") else [sys.executable, str(WRAPPER)]

CRATES = {
    "leaf": {
        "Cargo.toml": '[package]\nname = "leaf"\nversion = "0.1.0"\nedition = "2021"\nbuild = "build.rs"\n',
        "build.rs": 'fn main() {\n'
                    '    println!("cargo::rustc-check-cfg=cfg(leaf_two)");\n'
                    '    println!("cargo::rerun-if-env-changed=LEAF_MODE");\n'
                    '    if std::env::var("LEAF_MODE").as_deref() == Ok("2") { println!("cargo::rustc-cfg=leaf_two"); }\n'
                    '}\n',
        "src/lib.rs": 'pub fn mode() -> u32 { if cfg!(leaf_two) { 2 } else { 1 } }\n',
    },
    "mac": {
        "Cargo.toml": '[package]\nname = "mac"\nversion = "0.1.0"\nedition = "2021"\n[lib]\nproc-macro = true\n',
        "src/lib.rs": 'use proc_macro::TokenStream;\n'
                      '#[proc_macro]\npub fn answer(_: TokenStream) -> TokenStream { "42u32".parse().unwrap() }\n',
    },
    "mid": {
        "Cargo.toml": '[package]\nname = "mid"\nversion = "0.1.0"\nedition = "2021"\n'
                      '[dependencies]\nleaf = "0.1"\nmac = "0.1"\n[features]\nextra = []\n',
        "src/lib.rs": 'pub fn describe() -> String {\n'
                      '    format!("{} {} {} {}", env!("CARGO_PKG_NAME"), leaf::mode(), mac::answer!(), cfg!(feature = "extra"))\n'
                      '}\n',
    },
}
APP = {
    "Cargo.toml": '[package]\nname = "app"\nversion = "0.1.0"\nedition = "2021"\n'
                  '[dependencies]\nmid = "0.1"\n[features]\nextra = ["mid/extra"]\n',
    "src/main.rs": 'fn main() { println!("{}", mid::describe()); }\n'
                   '#[test]\nfn described() { assert!(mid::describe().starts_with("mid")); }\n',
}


def write_tree(root: Path, files: dict) -> None:
    for name, text in files.items():
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)


def outputs(target: Path) -> dict[str, bytes]:
    """Vendored units' artifacts, keyed by path below the target root.

    Cargo keeps them in ``debug/build/<package>``, or in ``debug/deps`` before
    it changed the layout of the build directory. None at all is an error:
    two empty results would compare as equal.
    """
    found = {}
    for path in (target / "debug").rglob("*"):
        rel = path.relative_to(target)
        unit = rel.parts[2] if rel.parts[1] == "build" and len(rel.parts) > 3 else path.name.removeprefix("lib").split("-")[0]
        if rel.parts[1] in ("build", "deps") and unit in CRATES and path.is_file() \
                and path.suffix in (".rlib", ".rmeta", ".o"):
            found[str(rel)] = path.read_bytes()
    if not found:
        raise AssertionError("no artifacts of the vendored crates in the target directory")
    return found


@unittest.skipUnless(os.environ.get("CARGO_SLIM_RUN_STOCK_TEST") == "1", "set CARGO_SLIM_RUN_STOCK_TEST=1")
class CrossCheckoutCacheTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="cargo-slim-cache-")
        self.addCleanup(self.temp.cleanup)
        self.base = Path(self.temp.name).resolve()
        vendor = self.base / "vendor"
        for name, files in CRATES.items():
            write_tree(vendor / f"{name}-0.1.0", files)
            (vendor / f"{name}-0.1.0" / ".cargo-checksum.json").write_text('{"files":{}}')
        self.store = self.base / "store"
        self.log = self.store / "log" / "events.jsonl"
        env = {k: v for k, v in os.environ.items()
               if not k.startswith(("CARGO_", "RUSTC")) and k not in ("RUSTFLAGS", "RUSTDOCFLAGS")}
        # The scanner check warns on hosts that run one: not what is tested here.
        env.update(CARGO_HOME=str(self.base / "cargo-home"), CARGO_NET_OFFLINE="true",
                   CARGO_INCREMENTAL="1", PATH=os.environ["PATH"], CARGO_SLIM_SCAN_CHECK="0")
        self.env = env
        self.pin = ["+" + TOOLCHAIN] if TOOLCHAIN else []

    def checkout(self, name: str) -> Path:
        root = self.base / name
        write_tree(root, APP)
        write_tree(root, {".cargo/config.toml":
                          '[source.crates-io]\nreplace-with = "vendored"\n'
                          f'[source.vendored]\ndirectory = "{self.base / "vendor"}"\n'})
        return root

    def cargo(self, root: Path, *args: str, slim: bool = True, env: dict | None = None,
              pin: list | None = None) -> subprocess.CompletedProcess:
        command = [*LAUNCH, "--cache", "local" if slim else "off",
                   "--store", str(self.store), "--", *(self.pin if pin is None else pin), *args, "--offline"]
        result = subprocess.run(command, cwd=root, env=dict(self.env, **(env or {})),
                                capture_output=True, text=True, timeout=300)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertNotIn("cargo-slim: warning", result.stderr)
        return result

    def events(self) -> list[dict]:
        if not self.log.exists():
            return []
        lines = self.log.read_text().splitlines()
        self.log.write_text("")
        return [json.loads(line) for line in lines]

    def results(self, events: list[dict]) -> dict[str, tuple[str, str]]:
        return {e["crate"]: (e["result"], e["reason"]) for e in events if e.get("crate") in ("leaf", "mid", "mac", "app")}

    def run_app(self, root: Path, *args: str) -> str:
        return self.cargo(root, "run", "-q", *args).stdout.strip()

    def test_second_checkout_reuses_units_with_stock_identical_outputs(self):
        stock = self.checkout("stock")
        self.cargo(stock, "build", slim=False)
        first, second = self.checkout("first"), self.checkout("second")
        self.cargo(first, "build")
        cold = self.results(self.events())
        self.assertEqual(cold["leaf"], ("miss", "no-entry"))
        self.assertEqual(cold["mac"], ("observe", "proc-macro"))
        self.assertEqual(cold["app"], ("pass", "incremental"))
        self.cargo(second, "build")
        warm = self.results(self.events())
        self.assertEqual(warm["leaf"], ("hit", "match"))
        self.assertEqual(warm["mid"], ("hit", "match"))  # through the proc-macro identity
        self.assertEqual(warm["app"], ("pass", "incremental"))
        # Byte-identical to a stock compile at another path, objects included.
        self.assertEqual(outputs(second / "target"), outputs(stock / "target"))
        self.assertEqual(self.run_app(second), "mid 1 42 false")
        self.assertTrue(any((second / "target" / "debug" / "incremental").iterdir()))
        # Debug maps are a Mach-O matter; LLVM ships dsymutil on Linux too, where it refuses an ELF file.
        if sys.platform == "darwin" and shutil.which("dsymutil"):
            binary = second / "target" / "debug" / "app"
            debug_map = subprocess.run(["dsymutil", "--dump-debug-map", str(binary)],
                                       capture_output=True, text=True, check=True).stdout
            objects = [line.split("filename:", 1)[1].strip().strip("'") for line in debug_map.splitlines()
                       if "filename:" in line]
            self.assertTrue(any("/leaf/" in path for path in objects))
            self.assertFalse(any(str(first) in path for path in objects))
            for path in objects:
                self.assertTrue(Path(path.split("(")[0]).exists(), path)
        # A no-op rebuild stays fresh in Cargo: rustc is not invoked at all.
        self.cargo(second, "build")
        self.assertEqual(self.results(self.events()), {})

    def test_edit_revert_features_env_flags_and_build_scripts(self):
        first = self.checkout("first")
        self.cargo(first, "build")
        self.events()
        main = first / "src" / "main.rs"
        original = main.read_text()
        main.write_text(original.replace('"{}"', '"edited {}"'))
        self.assertEqual(self.run_app(first), "edited mid 1 42 false")
        main.write_text(original)
        self.assertEqual(self.run_app(first), "mid 1 42 false")
        rebuilt = self.results(self.events())
        self.assertEqual(set(rebuilt), {"app"})  # deps untouched by an app edit
        self.assertEqual(self.run_app(first, "--features", "extra"), "mid 1 42 true")
        self.assertEqual(self.results(self.events())["mid"], ("miss", "no-entry"))
        # The build script reruns and emits a different --cfg: a new key.
        self.assertEqual(self.cargo(first, "run", "-q", env={"LEAF_MODE": "2"}).stdout.strip(), "mid 2 42 false")
        changed = self.results(self.events())
        self.assertEqual(changed["leaf"], ("miss", "no-entry"))
        # Back to the original inputs in a fresh checkout: everything hits again.
        second = self.checkout("second")
        self.assertEqual(self.run_app(second), "mid 1 42 false")
        self.assertEqual(self.results(self.events())["leaf"], ("hit", "match"))
        third = self.checkout("third")
        self.cargo(third, "build", env={"RUSTFLAGS": "-C debug-assertions=off"})
        self.assertEqual(self.results(self.events())["leaf"][0], "miss")

    def test_changed_dependency_source_is_a_negative_hit(self):
        first = self.checkout("first")
        self.cargo(first, "build")
        self.events()
        source = self.base / "vendor" / "leaf-0.1.0" / "src" / "lib.rs"
        source.write_text(source.read_text().replace("{ 1 }", "{ 7 }"))
        second = self.checkout("second")
        self.assertEqual(self.run_app(second), "mid 7 42 false")
        self.assertEqual(self.results(self.events())["leaf"], ("miss", "input-changed"))

    @unittest.skipUnless(OLD_TOOLCHAIN, "set CARGO_SLIM_TEST_OLD_TOOLCHAIN to a second installed toolchain")
    def test_toolchain_change_never_hits(self):
        self.cargo(self.checkout("first"), "build")
        self.events()
        self.cargo(self.checkout("second"), "build", pin=["+" + OLD_TOOLCHAIN])
        results = self.results(self.events())
        self.assertEqual(results["leaf"], ("miss", "no-entry"))
        self.assertEqual(results["mid"], ("miss", "no-entry"))

    @unittest.skipUnless(TARGET, "set CARGO_SLIM_TEST_TARGET to a target whose standard library is installed")
    def test_target_change_never_hits(self):
        stock, first, second = self.checkout("stock"), self.checkout("first"), self.checkout("second")
        cross = ("build", "--target", TARGET)
        self.cargo(stock, *cross, slim=False)
        self.cargo(first, "build")
        self.events()
        self.cargo(first, *cross)
        results = self.results(self.events())
        self.assertEqual(results["leaf"], ("miss", "no-entry"))
        self.assertEqual(results["mid"], ("miss", "no-entry"))
        # The units of both targets stay in the store, and each build gets its own.
        self.cargo(second, *cross)
        self.assertEqual(self.results(self.events())["mid"], ("hit", "match"))
        self.assertEqual(outputs(second / "target" / TARGET), outputs(stock / "target" / TARGET))
        self.assertEqual(self.run_app(second), "mid 1 42 false")
        self.assertEqual(self.results(self.events())["mid"], ("hit", "match"))

    def test_corrupted_store_falls_back_to_rustc(self):
        self.cargo(self.checkout("first"), "build")
        self.events()
        for blob in (self.store / "objects").rglob("*"):
            if blob.is_file() and blob.stat().st_size > 1000:
                os.chmod(blob, 0o644)
                data = bytearray(blob.read_bytes())
                data[len(data) // 2] ^= 0xFF
                blob.write_bytes(bytes(data))
        second = self.checkout("second")
        self.assertEqual(self.run_app(second), "mid 1 42 false")
        events = self.events()
        self.assertTrue(any(e["reason"] == "corrupt-blob" for e in events))
        self.assertTrue(any((self.store / "quarantine").iterdir()))
        self.assertEqual(outputs(second / "target").keys(), outputs(self.base / "first" / "target").keys())

    def test_concurrent_cold_builds_share_one_store(self):
        roots = [self.checkout(f"c{i}") for i in range(3)]
        command = [*LAUNCH, "--cache", "local", "--store", str(self.store), "--",
                   *self.pin, "build", "--offline"]
        procs = [subprocess.Popen(command, cwd=root, env=self.env, stdout=subprocess.PIPE,
                                  stderr=subprocess.PIPE, text=True) for root in roots]
        for proc in procs:
            out, err = proc.communicate(timeout=300)
            self.assertEqual(proc.returncode, 0, out + err)
            self.assertNotIn("cargo-slim: warning", err)
        reference = outputs(roots[0] / "target")
        for root in roots[1:]:
            self.assertEqual(outputs(root / "target"), reference)
        self.assertEqual(list((self.store / "tmp").iterdir()), [])
        for blob in (self.store / "objects").rglob("*"):
            if blob.is_file():
                import hashlib
                self.assertEqual(hashlib.sha256(blob.read_bytes()).hexdigest(), blob.name)

    def test_copy_fallback_matches_clone_restore(self):
        self.cargo(self.checkout("first"), "build")
        self.events()
        cloned, copied = self.checkout("cloned"), self.checkout("copied")
        self.cargo(cloned, "build")
        clone_events = [e for e in self.events() if e["result"] == "hit"]
        self.cargo(copied, "build", env={"CARGO_SLIM_MATERIALIZE": "copy"})
        copy_events = [e for e in self.events() if e["result"] == "hit"]
        self.assertTrue(copy_events)
        self.assertTrue(all(set(e["methods"]) == {"copy"} for e in copy_events))
        # Linux clones only on reflink filesystems, so the caller says when to expect it.
        if sys.platform == "darwin" or os.environ.get("CARGO_SLIM_TEST_REFLINK") == "1":
            self.assertTrue(all(set(e["methods"]) == {"clone"} for e in clone_events))
        self.assertEqual(outputs(copied / "target"), outputs(cloned / "target"))
        self.assertEqual(self.run_app(copied), "mid 1 42 false")

    def test_target_dir_outside_checkout(self):
        self.cargo(self.checkout("first"), "build", env={"CARGO_TARGET_DIR": str(self.base / "t1")})
        self.events()
        second = self.checkout("second")
        self.cargo(second, "build", env={"CARGO_TARGET_DIR": str(self.base / "elsewhere" / "t2")})
        self.assertEqual(self.results(self.events())["leaf"], ("hit", "match"))
        self.assertEqual(outputs(self.base / "elsewhere" / "t2"), outputs(self.base / "t1"))


if __name__ == "__main__":
    unittest.main()
