"""Opt-in real compiler smoke test: no network, dependencies, or user config changes."""
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

WRAPPER = Path(__file__).resolve().parents[1] / "scripts" / "cargo_slim.py"


@unittest.skipUnless(os.environ.get("CARGO_SLIM_RUN_STOCK_TEST") == "1", "set CARGO_SLIM_RUN_STOCK_TEST=1")
class StockCargoDebugTest(unittest.TestCase):
    def test_real_rustc_flags_for_build_and_test(self):
        cargo = shutil.which("cargo")
        self.assertIsNotNone(cargo)
        toolchain = os.environ.get("CARGO_SLIM_TEST_TOOLCHAIN")
        pin = ["+" + toolchain] if toolchain else []
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            (root / "src").mkdir()
            (root / "Cargo.toml").write_text(
                '[package]\nname = "slim_debug_fixture"\nversion = "0.1.0"\nedition = "2021"\n'
                '[profile.dev]\ndebug = 0\nincremental = true\n'
                '[profile.test]\ndebug = 0\nincremental = true\n'
                '[profile.custom]\ninherits = "dev"\ndebug = 0\n'
            )
            (root / "src" / "main.rs").write_text(
                'fn main() { println!("hello"); }\n#[test] fn works() { assert_eq!(2+2,4); }\n'
            )
            env = os.environ.copy()
            for key in list(env):
                if (key.startswith("CARGO_PROFILE_") or key in
                    {"RUSTFLAGS", "CARGO_ENCODED_RUSTFLAGS", "RUSTC", "RUSTC_WRAPPER",
                     "RUSTC_WORKSPACE_WRAPPER", "CARGO_BUILD_RUSTFLAGS", "CARGO_BUILD_TARGET"}):
                    env.pop(key)
            env.update(CARGO_HOME=str(root / "cargo-home"), CARGO_INCREMENTAL="1", CARGO_BUILD_JOBS="1")
            scenarios = [
                ("inherit", ["build"], None),
                ("full", ["build"], "2"),
                ("inherit", ["build", "--config", "profile.dev.debug=2"], "2"),
                ("off", ["build", "--config", "profile.dev.debug=2"], None),
                ("line-tables-only", ["build"], "line-tables-only"),
                ("full", ["test", "--no-run"], "2"),
                ("full", ["build", "--profile", "custom"], "2"),
                ("full", ["build", "--release"], "2"),
            ]
            for i, (mode, command, expected) in enumerate(scenarios):
                with self.subTest(mode=mode, command=command):
                    env["CARGO_TARGET_DIR"] = str(root / f"target-{i}")
                    result = subprocess.run(
                        [sys.executable, str(WRAPPER), "--cargo", cargo, "--debug", mode, "--",
                         *pin, *command, "--offline", "-vv"],
                        cwd=root, env=env, text=True, capture_output=True,
                    )
                    self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                    rustc = next(line for line in result.stderr.splitlines()
                                 if "Running" in line and "--crate-name slim_debug_fixture" in line)
                    if expected is None:
                        self.assertNotIn("debuginfo=2", rustc)
                        self.assertNotIn("debuginfo=1", rustc)
                        self.assertNotIn("debuginfo=line-tables-only", rustc)
                    else:
                        self.assertIn("debuginfo=" + expected, rustc)
                    if "--release" not in command:
                        self.assertIn("incremental=", rustc)


if __name__ == "__main__":
    unittest.main()
