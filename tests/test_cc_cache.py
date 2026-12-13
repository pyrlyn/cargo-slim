"""Opt-in: the C object cache (`cargo-slim --cc-cache`, Zig only) on stock Cargo.

A vendored crate compiles C in its build script, as a `-sys` crate from the
registry does. A second checkout runs that build script again; its compile
is answered from the store, warnings included. Needs a real stock Cargo, a
C compiler, `ar`, and the built Zig executables:

  (cd zig && zig build -Drelease)
  CARGO_SLIM_RUN_STOCK_TEST=1 CARGO_SLIM_ZIG_BIN=zig/zig-out/bin python3 -m unittest tests.test_cc_cache
"""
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
NAMES = ("c++", "cc", "clang", "clang++", "g++", "gcc")

CSYS = {
    "Cargo.toml": '[package]\nname = "csys"\nversion = "0.1.0"\nedition = "2021"\nbuild = "build.rs"\nlinks = "csys"\n',
    # `dep.c` is compiled with a dependency file: a second output, which the
    # cache does not store, so that compile goes to the compiler untouched.
    "build.rs": 'use std::{env, path::PathBuf, process::Command};\n'
                'fn main() {\n'
                '    let out = PathBuf::from(env::var("OUT_DIR").unwrap());\n'
                '    println!("cargo::rerun-if-changed=c");\n'
                '    let mut objects = Vec::new();\n'
                '    for (name, extra) in [("answer", &[][..]), ("dep", &["-MD"][..])] {\n'
                '        let object = out.join(format!("{name}.o"));\n'
                '        let status = Command::new("cc").args(["-O1", "-g", "-Wall", "-Ic", "-DBASE=4", "-c"]).args(extra)\n'
                '            .arg(format!("c/{name}.c")).arg("-o").arg(&object).status().unwrap();\n'
                '        assert!(status.success());\n'
                '        objects.push(object);\n'
                '    }\n'
                '    let lib = out.join("libcsys.a");\n'
                '    let _ = std::fs::remove_file(&lib);\n'
                '    assert!(Command::new("ar").arg("crs").arg(&lib).args(&objects).status().unwrap().success());\n'
                '    println!("cargo::rustc-link-search=native={}", out.display());\n'
                '    println!("cargo::rustc-link-lib=static=csys");\n'
                '}\n',
    "c/answer.h": '#define ANSWER (BASE + 3)\n',
    "c/answer.c": '#include "answer.h"\nint csys_answer(void) { int unused; return ANSWER; }\n',
    "c/dep.c": 'int csys_dep(void) { return 1; }\n',
    "src/lib.rs": 'extern "C" { fn csys_answer() -> i32; fn csys_dep() -> i32; }\n'
                  'pub fn answer() -> i32 { unsafe { csys_answer() + csys_dep() - 1 } }\n',
}
APP = {
    "Cargo.toml": '[package]\nname = "app"\nversion = "0.1.0"\nedition = "2021"\n'
                  '[dependencies]\ncsys = "0.1"\nleaf = "0.1"\n',
    "src/main.rs": 'fn main() { println!("{} {}", csys::answer(), leaf::mode()); }\n',
}


@unittest.skipUnless(os.environ.get("CARGO_SLIM_RUN_STOCK_TEST") == "1" and ZIG_BIN and shutil.which("cc") and shutil.which("ar"),
                     "set CARGO_SLIM_RUN_STOCK_TEST=1 and CARGO_SLIM_ZIG_BIN; needs cc and ar")
class CcCacheTest(unittest.TestCase):
    events = stock.CrossCheckoutCacheTest.events

    def setUp(self):
        stock.CrossCheckoutCacheTest.setUp(self)
        self.csys = self.base / "vendor" / "csys-0.1.0"
        stock.write_tree(self.csys, CSYS)
        (self.csys / ".cargo-checksum.json").write_text('{"files":{}}')

    def checkout(self, name: str) -> Path:
        root = stock.CrossCheckoutCacheTest.checkout(self, name)
        stock.write_tree(root, APP)
        return root

    def cargo(self, root: Path, *args: str, cc_cache: bool = True) -> subprocess.CompletedProcess:
        command = [str(Path(ZIG_BIN).resolve() / "cargo-slim"), "--cache", "local", *(["--cc-cache"] if cc_cache else []),
                   "--store", str(self.store), "--", *self.pin, *args, "--offline"]
        result = subprocess.run(command, cwd=root, env=self.env, capture_output=True, text=True, timeout=300)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertNotIn("cargo-slim: warning", result.stderr)
        return result

    def compiles(self, events: list[dict]) -> dict[str, tuple]:
        return {e.get("source"): (e["result"], e["reason"]) for e in events if e["result"].startswith("cc-")}

    def run_app(self, root: Path) -> str:
        return subprocess.run([root / "target" / "debug" / "app"], capture_output=True, text=True, check=True).stdout.strip()

    def test_second_checkout_reuses_the_object_and_its_warnings(self):
        first, second = self.checkout("first"), self.checkout("second")
        cold = self.cargo(first, "build", "-vv")
        self.assertIn("unused variable", cold.stderr)
        events = self.events()
        self.assertEqual(self.compiles(events), {"answer.c": ("cc-miss", "no-entry"), None: ("cc-pass", "unsupported-arg")})
        misses = [e for e in events if e["result"] == "cc-miss"]
        self.assertTrue(all(e["stored"] for e in misses), events)
        # Nothing like it was stored before, so on macOS the compiler was
        # started at once and the key worked out beside it.
        self.assertEqual([bool(e.get("speculated")) for e in misses], [sys.platform == "darwin"])
        self.assertEqual(self.run_app(first), "7 1")
        self.assertEqual(sorted(p.name for p in (self.store / "shims").iterdir()), sorted(NAMES))
        warm = self.cargo(second, "build", "-vv")
        events = self.events()
        self.assertEqual(self.compiles(events)["answer.c"], ("cc-hit", "match"))
        # What the compiler said is part of what it produced.
        self.assertIn("unused variable", warm.stderr)
        self.assertEqual(self.run_app(second), "7 1")
        objects = [next((root / "target").rglob("answer.o")).read_bytes() for root in (first, second)]
        self.assertEqual(objects[0], objects[1])
        verify = subprocess.run([str(Path(ZIG_BIN).resolve() / "cargo-slim-store"), "--store", str(self.store), "verify"],
                                capture_output=True, text=True)
        self.assertTrue(json.loads(verify.stdout)["ok"], verify.stdout)

    def test_a_changed_header_or_macro_is_compiled_again(self):
        self.cargo(self.checkout("first"), "build")
        self.events()
        header = self.csys / "c" / "answer.h"
        original = header.read_text()
        header.write_text(original.replace("+ 3", "+ 5"))
        second = self.checkout("second")
        self.cargo(second, "build")
        events = self.events()
        self.assertEqual(self.compiles(events)["answer.c"], ("cc-miss", "no-entry"))
        # The same source was stored once: the key is looked up first.
        self.assertEqual([(e.get("speculated"), e["stored"]) for e in events if e["result"] == "cc-miss"], [(None, True)])
        self.assertEqual(self.run_app(second), "9 1")
        # A macro given on the command line is not in the key by name, only
        # by what it does to the preprocessed text.
        header.write_text(original)
        build = self.csys / "build.rs"
        build.write_text(build.read_text().replace("-DBASE=4", "-DBASE=10"))
        third = self.checkout("third")
        self.cargo(third, "build")
        self.assertEqual(self.compiles(self.events())["answer.c"], ("cc-miss", "no-entry"))
        self.assertEqual(self.run_app(third), "13 1")
        build.write_text(build.read_text().replace("-DBASE=10", "-DBASE=4"))
        fourth = self.checkout("fourth")
        self.cargo(fourth, "build")
        self.assertEqual(self.compiles(self.events())["answer.c"], ("cc-hit", "match"))
        self.assertEqual(self.run_app(fourth), "7 1")

    def test_rustc_units_have_the_same_key_with_and_without_it(self):
        # The links are first on PATH for build scripts only: a unit's key
        # holds the PATH the user set, so turning the C cache on or off
        # does not empty the unit cache.
        self.cargo(self.checkout("first"), "build")
        self.events()
        self.cargo(self.checkout("second"), "build", cc_cache=False)
        events = self.events()
        self.assertEqual({e["crate"]: (e["result"], e["reason"]) for e in events if e.get("crate") == "leaf"},
                         {"leaf": ("hit", "match")})
        self.assertEqual(self.compiles(events), {})


if __name__ == "__main__":
    unittest.main()
