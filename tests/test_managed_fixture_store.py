from pathlib import Path
import os
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch
from types import SimpleNamespace

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
sys.path.insert(0, str(SCRIPTS))
import managed_fixture_store as store
import managed_store as preview


@unittest.skipUnless(preview.fcntl is not None, "POSIX fixture")
class PersistentFixtureTests(unittest.TestCase):
    def create(self, temp):
        base = Path(temp).resolve()
        root, cap = base / "fixture", base / "cap"
        pair = (Path("/fake/bin/cargo"), Path("/fake/bin/rustc"))
        with patch.object(store.fixture, "installed_pair", return_value=pair), patch.object(
                store.fixture, "verify_toolchain", return_value={"release": "1.100.0", "cargo": str(pair[0]), "rustc": str(pair[1])}):
            store.init(root, cap, "1.100.0")
        return root, cap

    def test_existing_workspace_and_preview_capability_refused(self):
        with tempfile.TemporaryDirectory() as temp:
            base = Path(temp).resolve()
            foreign = base / "foreign"
            foreign.mkdir()
            sentinel = foreign / "Cargo.toml"
            sentinel.write_bytes(b"untouched")
            with self.assertRaises(FileExistsError):
                store.init(foreign, base / "cap", "1.100.0")
            self.assertEqual(sentinel.read_bytes(), b"untouched")
            self.assertFalse((base / "cap").exists())
            preview.init(base / "preview", base / "preview.cap")
            with self.assertRaises(RuntimeError):
                store.status(base / "preview.cap")

    def test_persistent_status_and_tampered_source_refused_before_execution(self):
        with tempfile.TemporaryDirectory() as temp:
            root, cap = self.create(temp)
            journal = root / "journal.json"
            before = journal.read_bytes()
            self.assertEqual(store.status(cap)["state"], "READY")
            self.assertEqual(journal.read_bytes(), before)
            (root / "source/src/main.rs").write_bytes(b"unapproved")
            with patch.object(store.subprocess, "run") as child:
                with self.assertRaisesRegex(RuntimeError, "source bytes"):
                    store.execute(cap, "build")
                child.assert_not_called()
            self.assertEqual(journal.read_bytes(), before)

    def test_uncoordinated_artifact_and_symlink_refused(self):
        with tempfile.TemporaryDirectory() as temp:
            root, cap = self.create(temp)
            changed = root / "active/build/unexpected"
            changed.write_bytes(b"untouched")
            with self.assertRaisesRegex(RuntimeError, "state changed"):
                store.status(cap)
            self.assertEqual(changed.read_bytes(), b"untouched")
        with tempfile.TemporaryDirectory() as temp:
            root, cap = self.create(temp)
            foreign = root.parent / "foreign"
            foreign.write_bytes(b"preserve")
            (root / "active/target/link").symlink_to(foreign)
            with self.assertRaises(ValueError):
                store.status(cap)
            self.assertEqual(foreign.read_bytes(), b"preserve")

    def test_concurrent_and_unverified_child_refusal(self):
        with tempfile.TemporaryDirectory() as temp:
            root, cap = self.create(temp)
            with store.open_store(cap) as (_, _, journal, rootfd, _):
                with self.assertRaises(BlockingIOError):
                    store.status(cap)
                store.journal_write(rootfd, journal, "CHILD_RUNNING")
            self.assertEqual(store.status(cap)["state"], "CHILD_RUNNING")
            self.assertFalse(store.status(cap)["execution_enabled"])
            with patch.object(store.subprocess, "run") as child:
                with self.assertRaisesRegex(RuntimeError, "unverified"):
                    store.execute(cap, "test")
                child.assert_not_called()

    def test_ancestor_config_and_failed_child_block_execution(self):
        with tempfile.TemporaryDirectory() as temp:
            root, cap = self.create(temp)
            config = root.parent / ".cargo"
            config.mkdir()
            sentinel = config / "config.toml"
            sentinel.write_bytes(b"not read or applied")
            with patch.object(store.subprocess, "run") as child:
                with self.assertRaisesRegex(RuntimeError, "ancestor Cargo"):
                    store.execute(cap, "build")
                child.assert_not_called()
            self.assertEqual(sentinel.read_bytes(), b"not read or applied")
        with tempfile.TemporaryDirectory() as temp:
            root, cap = self.create(temp)
            with store.open_store(cap) as (_, record, _, _, _):
                tools = record["toolchain"]
            with patch.object(store.fixture, "verify_toolchain", return_value=tools), patch.object(
                    store.subprocess, "run", return_value=SimpleNamespace(returncode=1)):
                with self.assertRaisesRegex(RuntimeError, "Cargo failed"):
                    store.execute(cap, "build")
            self.assertEqual(store.status(cap)["state"], "CHILD_FAILED")
            self.assertFalse(store.status(cap)["execution_enabled"])

    def test_copy_capability_wrong_dir_and_escape_flags_refused(self):
        with tempfile.TemporaryDirectory() as temp:
            root, cap = self.create(temp)
            copied = root.parent / "copied"
            copied.write_bytes(cap.read_bytes())
            copied.chmod(0o600)
            with self.assertRaises(RuntimeError):
                store.status(copied)
            target = root / "active/target"
            target.rename(root / "retained")
            target.mkdir(mode=0o700)
            with self.assertRaises(RuntimeError):
                store.status(cap)
            for args in (("build", "--capability", str(cap), "--target-dir", "/foreign"),
                         ("init", "--root", "/foreign", "--capability", str(cap), "--toolchain", "1.100.0",
                          "--generated-fixture", "--source", "/foreign"),
                         ("park", "--capability", str(cap))):
                proc = subprocess.run([sys.executable, str(SCRIPTS/"managed_fixture_store.py"), *args],
                                      capture_output=True, text=True, timeout=10)
                self.assertEqual(proc.returncode, 2)


if __name__ == "__main__":
    unittest.main()
