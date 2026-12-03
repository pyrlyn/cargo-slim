import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
sys.path.insert(0, str(SCRIPTS))
import managed_fixture_execution as fixture
import scratch_lifecycle as life
import scratch_restart as restart

ORPHAN_WORKER = r"""
import json,os,subprocess,sys,time
from pathlib import Path
sys.path.insert(0,sys.argv[1])
import scratch_lifecycle as life
import scratch_restart as restart
owner=restart.reopen_fixture(json.load(sys.stdin),life._FACTORY)
owner.write_journal("CHILD_RUNNING")
child_code = '''
import os,sys,time
from pathlib import Path
root=Path(sys.argv[1])
fd=int(sys.argv[2])
assert os.fstat(fd).st_ino==os.stat(root/".lifecycle.lock").st_ino
(root/"child-ready").touch()
until=time.monotonic()+5
while not (root/"child-release").exists() and time.monotonic()<until:
    time.sleep(.02)
os.close(fd)
(root/"child-done").touch()
'''
subprocess.Popen([sys.executable,"-c",child_code,str(owner.root),str(owner.lock.fileno())],
                 stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                 pass_fds=(owner.lock.fileno(),),start_new_session=True)
until=time.monotonic()+3
while not (owner.root/"child-ready").exists() and time.monotonic()<until:
    time.sleep(.02)
os._exit(73 if (owner.root/"child-ready").exists() else 99)
"""


class FixtureCommandTests(unittest.TestCase):
    def test_fixed_arguments_and_environment_no_escape(self):
        root = Path("/owned")
        rustc = Path("/verified/bin/rustc")
        env = fixture.fixed_env(root, rustc)
        self.assertEqual(env["CARGO_TARGET_DIR"], "/owned/active/target")
        self.assertEqual(env["CARGO_BUILD_BUILD_DIR"], "/owned/active/build")
        self.assertEqual(env["CARGO_HOME"], "/owned/cargo-home")
        self.assertEqual(env["HOME"], "/owned/home")
        self.assertNotIn("RUSTFLAGS", env)
        self.assertNotIn("RUSTC_WRAPPER", env)
        self.assertNotIn("DYLD_LIBRARY_PATH", env)
        self.assertIn("--locked", fixture.command_for("test", Path("/verified/bin/cargo"), root))
        self.assertIn("build", fixture.command_for("clean", Path("/verified/bin/cargo"), root))
        with self.assertRaises(ValueError):
            fixture.command_for("run --target-dir /foreign", Path("/verified/bin/cargo"), root)

    def test_output_path_validation_rejects_foreign_or_symlink(self):
        with tempfile.TemporaryDirectory() as temp:
            base = Path(temp).resolve()
            root = base / "owned"
            target = root / "active/target"
            target.mkdir(parents=True)
            good = target / "good"
            good.touch()
            foreign = base / "foreign"
            foreign.write_bytes(b"untouched")
            fixture.validate_outputs([{"filenames": [str(good)]}], root)
            for bad in (foreign, target / "link"):
                if bad.name == "link":
                    bad.symlink_to(foreign)
                with self.assertRaises(RuntimeError):
                    fixture.validate_outputs([{"executable": str(bad)}], root)
            self.assertEqual(foreign.read_bytes(), b"untouched")

    def test_arbitrary_inherited_toolchain_or_extra_cli_arguments_rejected(self):
        result = subprocess.run([sys.executable, str(SCRIPTS/"managed_fixture_execution.py"),
                                 "--toolchain", "1.100.0", "--target-dir", "/foreign"],
                                capture_output=True, text=True, timeout=10)
        self.assertEqual(result.returncode, 2)
        with self.assertRaises(ValueError):
            fixture.installed_pair("nightly")

    @unittest.skipUnless(life.fcntl is not None, "POSIX private lock")
    def test_controller_exit_child_keeps_lock_and_restart_refuses(self):
        with life.ScratchLifecycle.owned() as owner:
            cap = restart.capability(owner)
            owner.close()
            result = subprocess.run([sys.executable, "-c", ORPHAN_WORKER, str(SCRIPTS)],
                                    input=json.dumps(cap), capture_output=True, text=True, timeout=10)
            self.assertEqual(result.returncode, 73, result.stderr)
            try:
                with self.assertRaises(BlockingIOError):
                    restart.reopen_fixture(cap, life._FACTORY)
            finally:
                (owner.root/"child-release").touch()
            deadline = time.monotonic() + 5
            while not (owner.root/"child-done").exists() and time.monotonic() < deadline:
                time.sleep(.02)
            self.assertTrue((owner.root/"child-done").exists())
            restarted = restart.reopen_fixture(cap, life._FACTORY)
            try:
                self.assertEqual(restart.observe(restarted)["planned_action"], "blocked_unverified_child")
                with self.assertRaisesRegex(RuntimeError, "child process state"):
                    restarted.require_quiescent({"LIVE"})
            finally:
                restarted.close()


if __name__ == "__main__":
    unittest.main()
