import importlib.util
from pathlib import Path
import unittest

spec = importlib.util.spec_from_file_location(
    "cargo_slim", Path(__file__).resolve().parents[1] / "scripts" / "cargo_slim.py"
)
slim = importlib.util.module_from_spec(spec)
spec.loader.exec_module(slim)


class DebugCommandTest(unittest.TestCase):
    def test_inherit_is_exact_passthrough(self):
        args = ["+stable", "custom-command", "--", "--release"]
        self.assertEqual(slim.debug_command("stock-cargo", args, "inherit"), ["stock-cargo", *args])

    def test_profiles_and_debug_modes(self):
        for args, profile, mode, value in [
            (["build"], "dev", "full", "2"),
            (["test"], "test", "off", "0"),
            (["bench"], "bench", "full", "2"),
            (["build", "--release"], "release", "off", "0"),
            (["build", "-r"], "release", "off", "0"),
            (["build", "-vr"], "release", "off", "0"),
            (["test", "--profile=custom-debug"], "custom-debug", "line-tables-only", '"line-tables-only"'),
            (["+nightly", "check", "--profile", "custom"], "custom", "full", "2"),
        ]:
            with self.subTest(args=args):
                self.assertEqual(
                    slim.debug_command("cargo", args, mode),
                    ["cargo", *args, "--config", f"profile.{profile}.debug={value}"],
                )

    def test_forwarded_test_or_executable_flags_are_not_profile_flags(self):
        args = ["test", "--", "--release"]
        self.assertEqual(
            slim.debug_command("cargo", args, "full"),
            ["cargo", "test", "--config", "profile.test.debug=2", "--", "--release"],
        )

    def test_invalid_or_ambiguous_is_rejected(self):
        for args in (["run", "--profile"], ["build", "--release", "--profile=custom"],
                     ["build", "--profile=bad.profile"], ["clippy"], []):
            with self.subTest(args=args), self.assertRaises(ValueError):
                slim.debug_command("cargo", args, "off")


if __name__ == "__main__":
    unittest.main()
