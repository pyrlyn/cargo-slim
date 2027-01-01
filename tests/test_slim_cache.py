"""Unit tests for the unit cache: parsing, keys, templates, store safety.

No compiler is invoked; a fake rustc identity is injected where needed.
"""
import importlib.util
import io
import json
import os
from pathlib import Path
import sys
import tempfile
import time
import unittest
from unittest import mock

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
sys.path.insert(0, str(SCRIPTS))
spec = importlib.util.spec_from_file_location("slim_cache", SCRIPTS / "slim_cache.py")
cache = importlib.util.module_from_spec(spec)
sys.modules["slim_cache"] = cache
spec.loader.exec_module(cache)


def unit_args(root: Path, *extra: str, crate_type: str = "lib") -> list[str]:
    out = root / "target" / "debug" / "build" / "dep" / "0123" / "out"
    return ["/toolchain/bin/rustc", "--crate-name", "dep", "--edition=2021", str(root / "src" / "lib.rs"),
            "--error-format=json", "--json=diagnostic-rendered-ansi,artifacts", "--crate-type", crate_type,
            "--emit=dep-info,metadata,link", "-C", "debuginfo=2", "-C", "metadata=abc",
            "-C", "extra-filename=-0123", "--out-dir", str(out), "--cap-lints", "allow", *extra]


class Fixture(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name).resolve()
        (self.root / "src").mkdir()
        (self.root / "src" / "lib.rs").write_text("pub fn f() {}\n")
        out = self.root / "target" / "debug" / "build" / "dep" / "0123" / "out"
        out.mkdir(parents=True)
        (self.root / "target" / "CACHEDIR.TAG").write_text("Signature: 8a477f597d28d172789f06886806bc55\n")
        self.out = out
        self.store_root = self.root / "store"
        patcher = mock.patch.object(cache, "toolchain_id", return_value="t" * 64)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.addCleanup(self.temp.cleanup)
        self.env = {"PATH": "/usr/bin", "CARGO_PKG_NAME": "dep", "CARGO_MAKEFLAGS": "-j --jobserver-fds=3,4"}

    def decide(self, argv=None, env=None, cwd=None):
        return cache.decide(argv or unit_args(self.root), env or self.env, cwd or str(self.root),
                            self.store_root)

    def compile_outputs(self, body=b"RLIB"):
        stem = "dep-0123"
        (self.out / f"lib{stem}.rlib").write_bytes(body)
        (self.out / f"lib{stem}.rmeta").write_bytes(b"RMETA")
        (self.out / f"{stem}.dep.cgu.0.rcgu.o").write_bytes(b"OBJECT")
        src = self.root / "src" / "lib.rs"
        (self.out / f"{stem}.d").write_text(
            f"{self.out}/lib{stem}.rlib {self.out}/{stem}.d: {src}\n\n{src}:\n\n# env-dep:CARGO_PKG_NAME=dep\n")

    def store_miss(self, decision, stderr=b""):
        started = time.time_ns() - 1_000_000_000
        self.compile_outputs()
        return cache.insert(decision, b"", stderr, self.env, str(self.root), started, 1.0)


class ToolchainTest(unittest.TestCase):
    def test_bare_rustc_resolves_through_path(self):
        # Cargo without rustup passes "rustc" itself, not a path.
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp).resolve()
            (root / "bin").mkdir()
            (root / "sysroot" / "lib").mkdir(parents=True)
            rustc = root / "bin" / "rustc"
            rustc.write_text(f'#!/bin/sh\n[ "$1" = -vV ] && echo "rustc 0.0.0" || echo {root / "sysroot"}\n')
            rustc.chmod(0o755)
            store = cache.Store(root / "store").open()
            env = {"PATH": str(root / "bin")}
            self.assertEqual(cache.toolchain_id(store, "rustc", env), cache.toolchain_id(store, str(rustc), env))
            with self.assertRaises(FileNotFoundError):
                cache.toolchain_id(store, "rustc", {"PATH": str(root / "sysroot")})


class ParseTest(unittest.TestCase):
    def test_cargo_lib_unit_is_eligible(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            (root / "src").mkdir()
            (root / "src" / "lib.rs").write_text("")
            inv = cache.parse(unit_args(root))
            cache.check_eligible(inv)
            self.assertEqual((inv.crate_name, inv.extra, inv.crate_types), ("dep", "-0123", ["lib"]))

    def test_conservative_passthrough(self):
        root = Path("/nonexistent")
        cases = {
            "incremental": unit_args(root, "-C", "incremental=/x"),
            "linked-crate-type": unit_args(root, crate_type="bin"),
            "native-link-inputs": unit_args(root, "-l", "static=foo"),
            "argfile": unit_args(root, "@args"),
            "unknown-option:--mystery": unit_args(root, "--mystery=secret-value"),
            "foreign-wrapper": ["/usr/bin/sccache", "rustc", "-vV"],
            "not-a-unit": ["/toolchain/bin/rustc", "-vV"],
        }
        for reason, argv in cases.items():
            with self.subTest(reason=reason):
                with self.assertRaises(cache.Ineligible) as raised:
                    cache.check_eligible(cache.parse(argv))
                self.assertEqual(str(raised.exception), reason)
                self.assertNotIn("secret-value", str(raised.exception))

    def test_dep_info_inputs_and_env(self):
        text = "out.rlib: a.rs b\\ c.rs\n\na.rs:\nb\\ c.rs:\n\n# env-dep:FOO=1\n# env-dep:BAR\n"
        inputs, env = cache.parse_dep_info(text)
        self.assertEqual(inputs, ["a.rs", "b c.rs"])
        self.assertEqual(env, {"FOO": "1", "BAR": None})

    def test_dep_info_keeps_every_input_name_as_rustc_writes_it(self):
        # As written by rustc 1.100: only spaces are escaped; backslashes,
        # colons and '#' are left as they are. Dropping or misreading any of
        # these inputs would let a later change restore a stale cached unit.
        text = (
            "lib.d: lib.rs #hash.rs w.rs\\ p\\ q.rs t\\.rs d\\\\x.rs r:s.rs b\\\\ c.rs\n\n"
            "lib.rs:\n#hash.rs:\nw.rs\\:\np\\ q.rs:\nt\\.rs:\nd\\\\x.rs:\nr:s.rs:\nb\\\\ c.rs:\n\n"
            "# env-dep:FOO=1\n"
        )
        inputs, env = cache.parse_dep_info(text)
        self.assertEqual(inputs, ["lib.rs", "#hash.rs", "w.rs\\", "p q.rs", "t\\.rs",
                                  "d\\\\x.rs", "r:s.rs", "b\\ c.rs"])
        self.assertEqual(env, {"FOO": "1"})

    def test_template_round_trip_and_collision(self):
        roots = {"BUILD": "/w/a/target"}
        data = b'{"artifact":"/w/a/target/debug/x.rmeta"}'
        templated = cache.template_bytes(data, roots)
        self.assertNotIn(b"/w/a", templated)
        self.assertEqual(cache.render_bytes(templated, {"BUILD": "/w/b/target"}),
                         b'{"artifact":"/w/b/target/debug/x.rmeta"}')
        with self.assertRaises(cache.Ineligible):
            cache.template_bytes(cache.TOKENS["BUILD"].encode(), roots)
        with self.assertRaises(cache.Ineligible):
            cache.template_bytes(b"x", {"BUILD": '/w/"quoted"'})


class StoreTest(Fixture):
    def test_miss_then_hit_restores_identical_outputs(self):
        decision = self.decide()
        self.assertEqual((decision.kind, decision.reason), ("miss", "no-entry"))
        stderr = f'{{"$message_type":"artifact","artifact":"{self.out}/libdep-0123.rmeta"}}\n'.encode()
        self.store_miss(decision, stderr)
        expected = {p.name: p.read_bytes() for p in self.out.iterdir()}
        for path in self.out.iterdir():
            path.unlink()
        hit = self.decide()
        self.assertEqual(hit.kind, "hit")
        err = io.BytesIO()
        cache.restore(hit.store, hit, out=io.BytesIO(), err=err)
        self.assertEqual({p.name: p.read_bytes() for p in self.out.iterdir()}, expected)
        self.assertEqual(err.getvalue(), stderr)

    def test_relocated_root_hits_only_when_outputs_are_path_free(self):
        self.store_miss(self.decide())
        other = self.root / "elsewhere"
        other_out = other / "target" / "debug" / "build" / "dep" / "0123" / "out"
        other_out.mkdir(parents=True)
        (other / "target" / "CACHEDIR.TAG").write_text("x")
        argv = [a.replace(str(self.root / "target"), str(other / "target")) for a in unit_args(self.root)]
        relocated = self.decide(argv)
        self.assertEqual(relocated.kind, "hit")
        cache.restore(relocated.store, relocated, out=io.BytesIO(), err=io.BytesIO())
        self.assertIn(str(other_out), (other_out / "dep-0123.d").read_text())
        self.assertNotIn(str(self.out), (other_out / "dep-0123.d").read_text())

    def test_units_for_another_target_share_the_root_of_the_host_units(self):
        cross = self.root / "target" / "wasm32-unknown-unknown"
        out = cross / "debug" / "deps"
        out.mkdir(parents=True)
        (cross / "CACHEDIR.TAG").write_text("x")
        for target, root in (("wasm32-unknown-unknown", self.root / "target"),
                             ("/specs/wasm32-unknown-unknown.json", self.root / "target"),
                             # A target directory of its own inside another one.
                             ("x86_64-unknown-linux-gnu", cross)):
            with self.subTest(target=target):
                inv = cache.parse(unit_args(self.root, "--target", target))
                inv.out_dir = out
                self.assertEqual(cache.build_root(inv), root)

    def test_embedded_build_root_pins_entry(self):
        decision = self.decide()
        started = time.time_ns() - 1_000_000_000
        self.compile_outputs(body=b"debug path " + str(self.out).encode())
        info = cache.insert(decision, b"", b"", self.env, str(self.root), started, 1.0)
        self.assertEqual(info["pinned"], ["BUILD"])
        other = self.root / "elsewhere"
        (other / "target" / "debug" / "build" / "dep" / "0123" / "out").mkdir(parents=True)
        (other / "target" / "CACHEDIR.TAG").write_text("x")
        argv = [a.replace(str(self.root / "target"), str(other / "target")) for a in unit_args(self.root)]
        self.assertEqual(self.decide(argv).reason, "path-pinned:BUILD")
        self.assertEqual(self.decide().kind, "hit")

    def test_key_dimensions_cause_misses(self):
        self.store_miss(self.decide())
        changed = {
            "args": (unit_args(self.root, "--cfg", "feature=\"x\""), self.env),
            "env": (None, dict(self.env, RUSTFLAGS_EXTRA="1")),
            "env-dep": (None, dict(self.env, CARGO_PKG_NAME="other")),
        }
        for name, (argv, env) in changed.items():
            with self.subTest(name=name):
                self.assertNotEqual(self.decide(argv, env).kind, "hit")
        self.assertEqual(self.decide(env=dict(self.env, CARGO_MAKEFLAGS="-j --jobserver-fds=7,8")).kind, "hit")
        (self.root / "src" / "lib.rs").write_text("pub fn g() {}\n")
        self.assertEqual(self.decide().reason, "input-changed")

    def test_corrupt_blob_is_quarantined_and_nothing_published(self):
        self.store_miss(self.decide())
        for path in self.out.iterdir():
            path.unlink()
        hit = self.decide()
        rlib = next(o for o in hit.entry["outputs"] if o["name"].endswith(".rlib"))
        blob = hit.store.object_path(rlib["sha256"])
        os.chmod(blob, 0o644)
        blob.write_bytes(b"TAMPERED")
        with self.assertRaises(cache.Ineligible):
            cache.restore(hit.store, hit, out=io.BytesIO(), err=io.BytesIO())
        self.assertEqual(list(self.out.iterdir()), [])
        self.assertFalse(blob.exists())
        self.assertTrue(any((self.store_root / "quarantine").iterdir()))

    def test_corrupt_entry_is_quarantined(self):
        decision = self.decide()
        self.store_miss(decision)
        entry = next(cache.Store(self.store_root).entry_dir(decision.key.l1).glob("*.json"))
        entry.write_text("{not json")
        self.assertEqual(self.decide().reason, "corrupt-entry")
        self.assertFalse(entry.exists())

    def test_store_holds_no_environment_values(self):
        env = dict(self.env, API_TOKEN="hunter2-very-secret")
        decision = self.decide(env=env)
        started = time.time_ns() - 1_000_000_000
        self.compile_outputs()
        cache.insert(decision, b"", b"", env, str(self.root), started, 1.0)
        for path in self.store_root.rglob("*"):
            if path.is_file() and path.name != "secret":
                self.assertNotIn(b"hunter2", path.read_bytes(), path)

    def test_unsafe_store_is_refused(self):
        self.store_root.mkdir(mode=0o755)
        os.chmod(self.store_root, 0o755)
        self.assertEqual(self.decide().reason, "unsafe-store")

    def test_interrupted_writes_leave_no_partial_objects(self):
        decision = self.decide()
        with mock.patch.object(cache.os, "replace", side_effect=OSError(28, "No space left")):
            with self.assertRaises(OSError):
                self.store_miss(decision)
        self.assertEqual(list((self.store_root / "tmp").iterdir()), [])
        self.assertEqual(list((self.store_root / "objects").rglob("*.*")), [])
        self.assertEqual(self.decide().reason, "no-entry")


if __name__ == "__main__":
    unittest.main()
