import os
from contextlib import ExitStack
from pathlib import Path
import sys
import tempfile
import unittest
import zipfile

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
sys.path.insert(0, str(SCRIPTS))
import bench_session_archive as session


class SessionArchiveTest(unittest.TestCase):
    def fixture(self, base):
        cache = base / "build" / "debug" / "incremental" / "crate-abc"
        finalized = cache / "s-abc-def-ghi"
        finalized.mkdir(parents=True)
        for name in sorted(session.CACHE_FILES):
            (finalized / name).write_bytes(name.encode())
        lock = cache / "s-abc-def.lock"
        lock.write_bytes(b"")
        product = finalized / "product.o"
        product.write_bytes(b"work product")
        product.chmod(0o750)
        os.utime(product, ns=(1780000000123456789, 1780000000123456789))
        (base / "target" / "debug").mkdir(parents=True)
        os.link(product, base / "target" / "debug" / "product-alias.o")
        return finalized, lock

    def test_complete_verified_roundtrip_cross_root_hardlinks(self):
        with tempfile.TemporaryDirectory() as temp:
            base = Path(temp)
            self.fixture(base)
            before = session.inventory(base)
            archive = base / "snapshot.zip"
            self.assertEqual(session.pack(base, archive), before)
            stage = base / "stage"
            session.stage_restore(archive, stage, before)
            self.assertEqual(session.inventory(stage), before)
            names = session.finalized_sessions(stage / "build/debug/incremental")
            self.assertEqual(names["sessions"], ["crate-abc/s-abc-def-ghi"])
            self.assertEqual(names["locks"], ["crate-abc/s-abc-def.lock"])
            restored = stage / "build/debug/incremental/crate-abc/s-abc-def-ghi/product.o"
            alias = stage / "target/debug/product-alias.o"
            self.assertEqual(restored.stat().st_ino, alias.stat().st_ino)
            self.assertNotEqual(restored.stat().st_ino,
                                (base / "target/debug/product-alias.o").stat().st_ino)
            self.assertEqual(restored.stat().st_mtime_ns, 1780000000123456789)
            self.assertEqual(restored.stat().st_mode & 0o777, 0o750)
            self.assertEqual(session.inventory(base), before)

    def test_archive_payload_attribution_follows_incremental_hardlink_alias(self):
        with tempfile.TemporaryDirectory() as temp:
            base = Path(temp)
            finalized, _ = self.fixture(base)
            earlier = base / "build" / "debug" / "build"
            earlier.mkdir()
            os.link(finalized / "product.o", earlier / "earlier.o")
            archive = base / "snapshot.zip"
            manifest = session.pack(base, archive)
            session.verify_payloads(archive, manifest)
            stats = session.archive_sizes(archive, manifest)
            bin_bytes = sum(len(name.encode()) for name in session.CACHE_FILES)
            # The canonical product lies outside incremental/ but is reachable
            # by an alias inside it, so its unique payload must be attributed.
            self.assertEqual(stats["incremental_logical_bytes"], bin_bytes + len(b"work product"))
            self.assertEqual(stats["incremental_bin_logical_bytes"], bin_bytes)
            self.assertGreater(stats["incremental_packed_member_bytes"], 0)
            self.assertEqual(stats["archive_bytes"], archive.stat().st_size)
            self.assertEqual(stats["archive_bytes"],
                             stats["all_packed_member_bytes"] + stats["manifest_and_container_bytes"])

    @unittest.skipUnless(hasattr(zipfile, "ZIP_ZSTANDARD"), "requires Python ZIP zstd")
    def test_optional_zstd_archive_roundtrip(self):
        with tempfile.TemporaryDirectory() as temp:
            base = Path(temp)
            self.fixture(base)
            archive = base / "zstd.zip"
            manifest = session.pack(base, archive, compression=zipfile.ZIP_ZSTANDARD, level=3)
            session.verify_payloads(archive, manifest)
            stage = base / "stage"
            session.stage_restore(archive, stage, manifest)
            self.assertEqual(session.inventory(stage), manifest)

    def test_shared_work_product_across_finalized_sessions_is_counted_once(self):
        with tempfile.TemporaryDirectory() as temp:
            base = Path(temp)
            final, _ = self.fixture(base)
            second = final.with_name("s-abc-xyz-ghi")
            second.mkdir()
            second.with_name("s-abc-xyz.lock").write_bytes(b"")
            for name in sorted(session.CACHE_FILES):
                (second / name).write_bytes(name.encode())
            os.link(final / "product.o", second / "product.o")
            root = base / "build/debug/incremental"
            self.assertEqual(len(session.product_paths(root)), 1)

    def test_work_product_carried_to_new_session_is_distinguished(self):
        with tempfile.TemporaryDirectory() as temp:
            base = Path(temp)
            final, _ = self.fixture(base)
            root = base / "build/debug/incremental"
            with ExitStack() as stack:
                prior = session.product_witnesses(root, stack)
                second = final.with_name("s-abc-xyz-ghi")
                second.mkdir()
                second.with_name("s-abc-xyz.lock").write_bytes(b"")
                for name in sorted(session.CACHE_FILES):
                    (second / name).write_bytes(name.encode())
                os.link(final / "product.o", second / "product.o")
                result = session.continuity(prior, root)
            self.assertEqual(result["retained_inode_and_content"], 1)
            self.assertEqual(result["retained_into_different_session"], 1)
            with ExitStack() as stack:
                same = session.product_witnesses(root, stack)
                unchanged = session.continuity(same, root)
            self.assertEqual(unchanged["retained_into_different_session"], 0)

    def test_refuses_unfinalized_or_missing_lock(self):
        with tempfile.TemporaryDirectory() as temp:
            base = Path(temp)
            final, lock = self.fixture(base)
            lock.unlink()
            with self.assertRaisesRegex(ValueError, "missing original sibling lock"):
                session.finalized_sessions(base / "build/debug/incremental")
            with self.assertRaisesRegex(ValueError, "missing original sibling lock"):
                session.pack(base, base / "bad.zip")
            self.assertFalse((base / "bad.zip").exists())
            lock.write_bytes(b"")
            final.rename(final.with_name("s-abc-def-working"))
            with self.assertRaisesRegex(ValueError, "not a finalized session"):
                session.finalized_sessions(base / "build/debug/incremental")

    def test_refuses_symlinks_and_outside_hardlinks(self):
        with tempfile.TemporaryDirectory() as temp:
            base = Path(temp)
            final, _ = self.fixture(base)
            link = base / "target" / "symlink"
            link.symlink_to(final / "product.o")
            with self.assertRaisesRegex(ValueError, "symbolic artifact"):
                session.inventory(base)
            link.unlink()
            os.link(final / "product.o", base / "outside-alias")
            with self.assertRaisesRegex(ValueError, "outside selected"):
                session.inventory(base)

    def test_existing_destination_and_malformed_member_are_rejected(self):
        with tempfile.TemporaryDirectory() as temp:
            base = Path(temp)
            self.fixture(base)
            archive = base / "snapshot.zip"
            manifest = session.pack(base, archive)
            existing = base / "existing"
            existing.mkdir()
            marker = existing / "marker"
            marker.write_text("untouched")
            with self.assertRaises(FileExistsError):
                session.stage_restore(archive, existing, manifest)
            self.assertEqual(marker.read_text(), "untouched")
            with zipfile.ZipFile(archive, "a") as bad:
                bad.writestr("payload/../../unwanted", b"bad")
            fresh = base / "new"
            with self.assertRaisesRegex(ValueError, "member set"):
                session.stage_restore(archive, fresh, manifest)
            self.assertFalse(fresh.exists())
            self.assertFalse((base / "unwanted").exists())

    def test_same_length_corruption_is_detected(self):
        with tempfile.TemporaryDirectory() as temp:
            base = Path(temp)
            self.fixture(base)
            archive = base / "snapshot.zip"
            manifest = session.pack(base, archive)
            corrupted = base / "corrupt.zip"
            with zipfile.ZipFile(archive) as read, zipfile.ZipFile(corrupted, "x") as write:
                for name in read.namelist():
                    content = read.read(name)
                    if name.endswith("product.o"):
                        content = bytes([content[0] ^ 1]) + content[1:]
                    write.writestr(name, content)
            with self.assertRaisesRegex(ValueError, "hash mismatch"):
                session.verify_payloads(corrupted, manifest)
            with self.assertRaisesRegex(ValueError, "hash mismatch"):
                session.stage_restore(corrupted, base / "stage", manifest)
            self.assertEqual(session.inventory(base), manifest)


if __name__ == "__main__":
    unittest.main()
