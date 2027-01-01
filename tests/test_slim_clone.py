"""Copy-on-write materialization, fallback and failure cleanup (issue #4).

Clone tests run only where clonefile works on the temporary directory's
volume (APFS); everything else exercises the portable copy path.
"""
from concurrent.futures import ThreadPoolExecutor
import errno
import fcntl
import hashlib
import importlib.util
import io
import os
from pathlib import Path
import sys
import tempfile
import time
import unittest
from unittest import mock

TESTS = Path(__file__).resolve().parent
SCRIPTS = TESTS.parent / "scripts"
sys.path.insert(0, str(SCRIPTS))


def load(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


clone = load("slim_clone", SCRIPTS / "slim_clone.py")
cache_tests = load("test_slim_cache_shared", TESTS / "test_slim_cache.py")
cache = cache_tests.cache


def digest(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def clones_here(directory: Path) -> bool:
    source, dest = directory / ".probe-src", directory / ".probe-dst"
    source.write_bytes(b"x" * 4096)
    try:
        return clone.clone_file(source, dest)
    finally:
        for path in (source, dest):
            if path.exists():
                path.unlink()


class MaterializeTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name).resolve()
        self.source = self.root / "blob"
        self.source.write_bytes(os.urandom(3 * 1024 * 1024 + 17))
        os.chmod(self.source, 0o444)

    def test_both_methods_are_byte_identical_and_isolated(self):
        modes = ["copy"] + (["auto"] if clones_here(self.root) else [])
        for mode in modes:
            with self.subTest(mode=mode), mock.patch.dict(os.environ, {clone.MODE_ENV: mode}):
                dest = self.root / f"out-{mode}"
                method = clone.materialize(self.source, dest)
                self.assertEqual(method, "clone" if mode == "auto" else "copy")
                self.assertEqual(dest.read_bytes(), self.source.read_bytes())
                self.assertNotEqual(dest.stat().st_ino, self.source.stat().st_ino)
                self.assertEqual(self.source.stat().st_nlink, 1)
                before = digest(self.source)
                os.chmod(dest, 0o644)
                with open(dest, "r+b") as handle:  # in-place write, like a rogue tool
                    handle.seek(1024 * 1024)
                    handle.write(b"MUTATED")
                with open(dest, "ab") as handle:
                    handle.write(b"tail")
                self.assertEqual(digest(self.source), before)

    def test_clone_shares_blocks_until_written(self):
        if not clones_here(self.root):
            self.skipTest("volume does not support clonefile")
        dest = self.root / "clone"
        self.assertEqual(clone.materialize(self.source, dest), "clone")
        self.assertEqual(clone.private_size(dest), 0)
        report = clone.space([self.root])
        self.assertTrue(report["private_sizes_known"])
        self.assertEqual(report["logical_bytes"], 2 * self.source.stat().st_size)
        # Two files, one set of blocks.
        self.assertLess(report["physical_bytes"], 1.1 * self.source.stat().st_blocks * 512)
        copied = self.root / "copy"
        clone.copy_file(self.source, copied)
        self.assertEqual(clone.private_size(copied), copied.stat().st_blocks * 512)

    @unittest.skipUnless(sys.platform == "linux", "FIEMAP is Linux only")
    def test_linux_shared_extents_are_counted_once(self):
        os.sync()  # Extents exist once the data is on disk.
        blocks = self.source.stat().st_blocks * 512
        if clone.private_size(self.source) is None:
            self.skipTest("file system without FIEMAP")
        self.assertEqual(clone.private_size(self.source), blocks)
        self.assertEqual(clone.space([self.root])["physical_bytes"], blocks)
        dest = self.root / "clone"
        with open(self.source, "rb") as source, open(dest, "xb") as out:
            try:
                fcntl.ioctl(out, 0x40049409, source.fileno())  # FICLONE
            except OSError:
                self.skipTest("file system without reflink")
        self.assertEqual((clone.private_size(self.source), clone.private_size(dest)), (0, 0))
        report = clone.space([self.root])
        self.assertTrue(report["private_sizes_known"])
        self.assertEqual((report["allocated_bytes"], report["physical_bytes"]), (2 * blocks, blocks))
        # A write to one block gives the clone its own copy of that block only.
        with open(dest, "r+b") as handle:
            handle.write(b"y" * 4096)
            handle.flush()
            os.fsync(handle.fileno())
        self.assertGreaterEqual(clone.private_size(dest), 4096)
        physical = clone.space([self.root])["physical_bytes"]
        self.assertTrue(blocks + 4096 <= physical < 1.5 * blocks, physical)

    @unittest.skipUnless(sys.platform == "linux", "FIEMAP is Linux only")
    def test_fiemap_answers_are_read_to_the_last_extent(self):
        shared, last = clone.FIEMAP_EXTENT_SHARED, clone.FIEMAP_EXTENT_LAST
        # More extents than one answer holds: every second one is shared.
        extents = [(i * 4096, 10 ** 6 + i * 8192, 4096, shared if i % 2 else 0) for i in range(clone.FIEMAP_BATCH + 3)]
        extents[-1] = (*extents[-1][:3], last)

        def answer(_fd, _request, buffer):
            start = clone.FIEMAP_HEADER.unpack_from(buffer)[0]
            batch = [e for e in extents if e[0] >= start][:clone.FIEMAP_BATCH]
            clone.FIEMAP_HEADER.pack_into(buffer, 0, start, 0, 0, len(batch), clone.FIEMAP_BATCH, 0)
            for i, extent in enumerate(batch):
                clone.FIEMAP_EXTENT.pack_into(buffer, clone.FIEMAP_HEADER.size + i * clone.FIEMAP_EXTENT.size, *extent)
            return 0

        with mock.patch.object(fcntl, "ioctl", answer):
            found = clone.shared_ranges(self.source)
            self.assertEqual(found, [(p, p + n) for _, p, n, flags in extents if flags == shared])
            # A compressed extent gives the length of its data, not of the disk it takes.
            extents[1] = (*extents[1][:3], shared | clone.FIEMAP_EXTENT_ENCODED)
            self.assertIsNone(clone.shared_ranges(self.source))
        # The original, its clone after a write to the first block, and a neighbour.
        self.assertEqual(clone.covered([(4096, 12288), (8192, 12288), (4096, 12288), (12288, 16384)]), 12288)

    def test_unsupported_or_cross_volume_falls_back_to_copy(self):
        for code in (errno.ENOTSUP, errno.EXDEV):
            with self.subTest(code=code), mock.patch.object(clone, "clone_file", return_value=False):
                dest = self.root / f"fallback-{code}"
                self.assertEqual(clone.materialize(self.source, dest), "copy")
                self.assertEqual(dest.read_bytes(), self.source.read_bytes())

    def test_unexpected_clone_error_is_raised_not_hidden(self):
        if sys.platform != "darwin":
            self.skipTest("clonefile is macOS only")
        dest = self.root / "exists"
        dest.write_bytes(b"")
        with self.assertRaises(OSError) as raised:
            clone.clone_file(self.source, dest)
        self.assertEqual(raised.exception.errno, errno.EEXIST)

    def test_disk_full_and_cancel_leave_no_partial_file(self):
        for error in (OSError(errno.ENOSPC, "No space left on device"), KeyboardInterrupt()):
            dest = self.root / f"partial-{type(error).__name__}"
            real_open = open

            def failing_open(path, mode="r", *args, **kwargs):
                handle = real_open(path, mode, *args, **kwargs)
                if "x" in mode:
                    def write(_data):
                        raise error
                    handle.write = write
                return handle

            with self.subTest(error=type(error).__name__), \
                    mock.patch.object(clone, "clone_file", return_value=False), \
                    mock.patch("builtins.open", failing_open):
                with self.assertRaises(type(error)):
                    clone.materialize(self.source, dest)
            self.assertFalse(dest.exists())


class VerifiedMaterializeTest(MaterializeTest):
    def test_verified_methods_and_mismatch_cleanup(self):
        good = digest(self.source)
        modes = ["copy"] + (["auto"] if clones_here(self.root) else [])
        for mode in modes:
            with self.subTest(mode=mode), mock.patch.dict(os.environ, {clone.MODE_ENV: mode}):
                dest = self.root / f"verified-{mode}"
                method = clone.materialize_verified(self.source, dest, good)
                self.assertEqual(method, "clone" if mode == "auto" else "copy")
                self.assertEqual(digest(dest), good)
                bad = self.root / f"bad-{mode}"
                with self.assertRaises(clone.DigestMismatch):
                    clone.materialize_verified(self.source, bad, "0" * 64)
                self.assertFalse(bad.exists())

    def test_source_changed_during_clone_is_detected(self):
        if not clones_here(self.root):
            self.skipTest("volume does not support clonefile")
        good = digest(self.source)
        real = clone._fclone

        def clone_then_tamper(fd, dest):
            result = real(fd, dest)
            os.chmod(self.source, 0o644)
            with open(self.source, "r+b") as handle:
                handle.write(b"Z")
            return result

        with mock.patch.object(clone, "_fclone", clone_then_tamper):
            with self.assertRaises(clone.DigestMismatch):
                clone.materialize_verified(self.source, self.root / "raced", good)
        self.assertFalse((self.root / "raced").exists())


class RestoreTest(cache_tests.Fixture):
    def populate(self):
        decision = self.decide()
        info = self.store_miss(decision)
        for path in self.out.iterdir():
            path.unlink()
        return info

    def test_insert_clones_target_outputs_into_store(self):
        info = self.populate()
        if not clones_here(self.root):
            self.assertNotIn("clone", info["methods"])
            return
        self.assertIn("clone", info["methods"])
        hit = self.decide()
        result = cache.restore(hit.store, hit, out=io.BytesIO(), err=io.BytesIO())
        self.assertEqual(result["methods"], {"clone": 3})
        rlib = self.out / "libdep-0123.rlib"
        blob = hit.store.object_path(digest(rlib))
        self.assertEqual(oct(blob.stat().st_mode & 0o777), "0o444")
        self.assertEqual(rlib.stat().st_mode & 0o777, 0o644)
        os.chmod(rlib, 0o644)
        with open(rlib, "r+b") as handle:
            handle.write(b"X")
        self.assertEqual(hashlib.sha256(blob.read_bytes()).hexdigest(), blob.name)

    def test_forced_copy_restores_identical_bytes(self):
        self.populate()
        expected = None
        for mode in ("copy", "auto"):
            with mock.patch.dict(os.environ, {clone.MODE_ENV: mode}):
                hit = self.decide()
                result = cache.restore(hit.store, hit, out=io.BytesIO(), err=io.BytesIO())
                files = {p.name: p.read_bytes() for p in self.out.iterdir()}
                expected = expected or files
                self.assertEqual(files, expected)
                if mode == "copy":
                    self.assertEqual(result["methods"], {"copy": 3})
                for path in self.out.iterdir():
                    path.unlink()

    def test_failure_midway_publishes_nothing(self):
        self.populate()
        calls = {"n": 0}
        real = cache.MATERIALIZE

        def flaky(source, dest, digest):
            calls["n"] += 1
            if calls["n"] == 2:
                raise OSError(errno.ENOSPC, "No space left on device")
            return real(source, dest, digest)

        hit = self.decide()
        with mock.patch.object(cache, "MATERIALIZE", flaky):
            with self.assertRaises(cache.Ineligible) as raised:
                cache.restore(hit.store, hit, out=io.BytesIO(), err=io.BytesIO())
        self.assertEqual(str(raised.exception), "disk-full")
        self.assertEqual(list(self.out.iterdir()), [])
        calls["n"] = 0

        def cancelled(source, dest, digest):
            calls["n"] += 1
            if calls["n"] == 2:
                raise KeyboardInterrupt
            return real(source, dest, digest)

        with mock.patch.object(cache, "MATERIALIZE", cancelled):
            with self.assertRaises(KeyboardInterrupt):
                cache.restore(hit.store, hit, out=io.BytesIO(), err=io.BytesIO())
        self.assertEqual(list(self.out.iterdir()), [])

    def test_concurrent_restores_are_complete_and_verified(self):
        self.populate()
        hit = self.decide()
        others = []
        for i in range(6):
            root = self.root / f"wt{i}"
            out = root / "target" / "debug" / "build" / "dep" / "0123" / "out"
            out.mkdir(parents=True)
            (root / "target" / "CACHEDIR.TAG").write_text("x")
            others.append(out)

        def run(out_dir):
            argv = [a.replace(str(self.root / "target"), str(out_dir.parents[4]))
                    for a in cache_tests.unit_args(self.root)]
            decision = cache.decide(argv, self.env, str(self.root), self.store_root)
            assert decision.kind == "hit", decision.reason
            return cache.restore(decision.store, decision, out=io.BytesIO(), err=io.BytesIO())

        targets = others + [self.out] * 6  # the same out dir raced six times too
        with ThreadPoolExecutor(max_workers=12) as pool:
            results = list(pool.map(run, targets))
        self.assertEqual(len(results), 12)
        names = {o["name"]: o["sha256"] for o in hit.entry["outputs"] if not o.get("template")}
        for out in others + [self.out]:
            for name, expected in names.items():
                self.assertEqual(digest(out / name), expected)
            self.assertEqual(sorted(p.name for p in out.iterdir() if p.name.startswith(".")), [])
            self.assertIn(str(out), (out / "dep-0123.d").read_text())
        self.assertGreater((self.out / "libdep-0123.rlib").stat().st_mtime, time.time() - 60)


if __name__ == "__main__":
    unittest.main()
