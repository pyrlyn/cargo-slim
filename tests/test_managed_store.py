import json
import os
from pathlib import Path
import stat
import subprocess
import sys
import tempfile
import unittest

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
sys.path.insert(0, str(SCRIPTS))
import managed_store as managed


@unittest.skipUnless(os.name == "posix" and managed.fcntl is not None, "POSIX scaffold")
class ManagedStoreTests(unittest.TestCase):
    def setup_paths(self, temporary):
        base = Path(temporary).resolve()
        return base / "new-root", base / "new-capability.json"

    def cli(self, *args):
        result = subprocess.run([sys.executable, str(SCRIPTS / "managed_store.py"), *map(str, args)],
                                capture_output=True, text=True, timeout=10)
        return result, json.loads(result.stdout)

    def test_separate_process_init_status_plan_no_write(self):
        with tempfile.TemporaryDirectory() as temp:
            root, cap = self.setup_paths(temp)
            result, report = self.cli("init", "--root", root, "--capability", cap)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(report["state"], managed.STATE)
            self.assertEqual(stat.S_IMODE(root.stat().st_mode), 0o700)
            self.assertEqual(stat.S_IMODE(cap.stat().st_mode), 0o600)
            original = {p: p.read_bytes() for p in (cap, root / ".owner.json", root / "journal.json", root / ".lock")}
            for command in (("status",), ("plan", "park"), ("plan", "restore")):
                result, report = self.cli(*command, "--capability", cap)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertFalse(report["writes"])
                self.assertNotIn(str(root), result.stdout)
                self.assertNotIn(json.loads(original[cap])["record"]["nonce"], result.stdout)
                if command[0] == "plan":
                    self.assertEqual(report["status"], "blocked")
                    self.assertFalse(report["deletes"])
            self.assertEqual({p: p.read_bytes() for p in original}, original)

    def test_existing_root_or_capability_rejected_without_changes(self):
        with tempfile.TemporaryDirectory() as temp:
            root, cap = self.setup_paths(temp)
            root.mkdir()
            sentinel = root / "user-like"
            sentinel.write_bytes(b"untouched")
            result, _ = self.cli("init", "--root", root, "--capability", cap)
            self.assertEqual(result.returncode, 2)
            self.assertEqual(sentinel.read_bytes(), b"untouched")
            self.assertFalse(cap.exists())
            cap.write_bytes(b"existing")
            other = root.parent / "other-root"
            result, _ = self.cli("init", "--root", other, "--capability", cap)
            self.assertEqual(result.returncode, 2)
            self.assertFalse(other.exists())
            self.assertEqual(cap.read_bytes(), b"existing")

    def test_modified_capability_marker_or_path_refused(self):
        with tempfile.TemporaryDirectory() as temp:
            root, cap = self.setup_paths(temp)
            managed.init(root, cap)
            record = json.loads(cap.read_bytes())
            record["record"]["paths"]["build"] = str(root.parent / "foreign")
            cap.write_text(json.dumps(record))
            result, report = self.cli("status", "--capability", cap)
            self.assertEqual(result.returncode, 2)
            self.assertEqual(report["status"], "refused")
        with tempfile.TemporaryDirectory() as temp:
            root, cap = self.setup_paths(temp)
            managed.init(root, cap)
            marker = root / ".owner.json"
            marker.write_bytes(b"{}")
            self.assertEqual(self.cli("plan", "park", "--capability", cap)[0].returncode, 2)

    def test_capability_copy_and_symlink_refused(self):
        with tempfile.TemporaryDirectory() as temp:
            root, cap = self.setup_paths(temp)
            managed.init(root, cap)
            copied = root.parent / "copied.json"
            copied.write_bytes(cap.read_bytes())
            copied.chmod(0o600)
            self.assertEqual(self.cli("status", "--capability", copied)[0].returncode, 2)
            linked = root.parent / "linked"
            linked.symlink_to(cap)
            self.assertEqual(self.cli("status", "--capability", linked)[0].returncode, 2)

    def test_concurrent_lock_and_replaced_build_refused(self):
        with tempfile.TemporaryDirectory() as temp:
            root, cap = self.setup_paths(temp)
            managed.init(root, cap)
            with (root / ".lock").open("rb") as lock:
                managed.fcntl.flock(lock, managed.fcntl.LOCK_EX | managed.fcntl.LOCK_NB)
                self.assertEqual(self.cli("status", "--capability", cap)[0].returncode, 2)
            build = root / "active/build"
            build.rename(root / "retained-build")
            build.mkdir(mode=0o700)
            self.assertEqual(self.cli("status", "--capability", cap)[0].returncode, 2)
            self.assertTrue((root / "retained-build").is_dir())

    def test_unexpected_content_only_counts_and_never_modifies(self):
        with tempfile.TemporaryDirectory() as temp:
            root, cap = self.setup_paths(temp)
            managed.init(root, cap)
            artifact = root / "active/build" / "sensitive-looking-name"
            artifact.write_bytes(b"no read or modification")
            result, report = self.cli("status", "--capability", cap)
            self.assertEqual(result.returncode, 0)
            self.assertEqual(report["state"], "BLOCKED_UNEXPECTED_CONTENT")
            self.assertEqual(report["contents_counts"]["build"], 1)
            self.assertNotIn(artifact.name, result.stdout)
            self.assertEqual(self.cli("plan", "restore", "--capability", cap)[1]["status"], "blocked")
            self.assertEqual(artifact.read_bytes(), b"no read or modification")

    def test_managed_build_run_preview_no_environment_or_path_leak(self):
        with tempfile.TemporaryDirectory() as temp:
            root, cap = self.setup_paths(temp)
            managed.init(root, cap)
            before = (root / "journal.json").read_bytes()
            for op in ("build", "run"):
                result, report = self.cli("plan", op, "--capability", cap,
                                          "--profile", "release", "--debug", "full")
                self.assertEqual(result.returncode, 0)
                self.assertEqual(report["status"], "blocked")
                preview = report["cargo_preview"]
                self.assertFalse(preview["executed"])
                self.assertFalse(preview["ambient_environment_inherited"])
                self.assertTrue(preview["lock_required_through_child_exit"])
                self.assertIn("profile.release.debug=2", preview["argv_template"])
                self.assertEqual(preview["environment_template"]["CARGO_TARGET_DIR"], "<owned-target>")
                self.assertEqual(preview["environment_template"]["CARGO_BUILD_BUILD_DIR"], "<owned-build>")
                self.assertNotIn(str(root), result.stdout)
            report = managed.plan(cap, "build", environ={})
            self.assertNotIn("--config", report["cargo_preview"]["argv_template"])
            self.assertFalse(report["cargo_preview"]["incremental_override"])
            self.assertEqual((root / "journal.json").read_bytes(), before)
            self.assertEqual(list((root / "source").iterdir()), [])

    def test_external_environment_override_names_only_and_no_execution(self):
        with tempfile.TemporaryDirectory() as temp:
            root, cap = self.setup_paths(temp)
            managed.init(root, cap)
            sentinel = root.parent / "external"
            sentinel.write_bytes(b"untouched")
            env = {**os.environ, "CARGO_TARGET_DIR": str(sentinel), "RUSTC_WRAPPER": "secret-value",
                   "DYLD_LIBRARY_PATH": "other-secret", "RUSTFLAGS": "-C secret-flag"}
            result = subprocess.run([sys.executable, str(SCRIPTS / "managed_store.py"), "plan", "run",
                                     "--capability", str(cap)], env=env, capture_output=True,
                                    text=True, timeout=10)
            self.assertEqual(result.returncode, 0, result.stderr)
            report = json.loads(result.stdout)
            rejected = report["cargo_preview"]["rejected_environment_names"]
            self.assertTrue({"CARGO_TARGET_DIR", "RUSTC_WRAPPER", "DYLD_LIBRARY_PATH", "RUSTFLAGS"} <= set(rejected))
            self.assertFalse(report["cargo_preview"]["executed"])
            self.assertNotIn(str(sentinel), result.stdout)
            self.assertNotIn("secret-value", result.stdout)
            self.assertEqual(sentinel.read_bytes(), b"untouched")

    def test_arbitrary_cargo_arguments_rejected(self):
        with tempfile.TemporaryDirectory() as temp:
            root, cap = self.setup_paths(temp)
            managed.init(root, cap)
            for args in (("--target-dir", "/foreign"), ("--manifest-path", "/foreign/Cargo.toml"),
                         ("--config", "build.target-dir='/foreign'"), ("--", "/foreign"),
                         ("--profile", "custom"), ("--debug", "malformed")):
                result = subprocess.run([sys.executable, str(SCRIPTS / "managed_store.py"),
                                         "plan", "run", "--capability", str(cap), *args],
                                        capture_output=True, text=True, timeout=10)
                self.assertEqual(result.returncode, 2)
            result, report = self.cli("plan", "park", "--capability", cap, "--debug", "full")
            self.assertEqual(result.returncode, 2)
            self.assertEqual(report["status"], "refused")

    def test_wrong_nonce_journal_and_replaced_lock_refused(self):
        with tempfile.TemporaryDirectory() as temp:
            root, cap = self.setup_paths(temp)
            managed.init(root, cap)
            journal = root / "journal.json"
            record = json.loads(journal.read_bytes())
            record["nonce"] = "0" * 64
            journal.write_text(json.dumps(record))
            self.assertEqual(self.cli("status", "--capability", cap)[0].returncode, 2)
        with tempfile.TemporaryDirectory() as temp:
            root, cap = self.setup_paths(temp)
            managed.init(root, cap)
            (root / ".lock").rename(root / "retained-lock")
            (root / ".lock").touch(mode=0o600)
            self.assertEqual(self.cli("status", "--capability", cap)[0].returncode, 2)


if __name__ == "__main__":
    unittest.main()
