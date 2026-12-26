"""ZRust-driver routing tests; they do not substitute for a real ZJIT build."""
import tempfile
import unittest
from pathlib import Path
from cargo_slim import zrust_command, zrust_environment


class ZRustIntegrationTests(unittest.TestCase):
    def test_prepare_uses_same_debug_profile_as_build(self):
        args = zrust_command("zrust", ["prepare", "--external", "--locked"], "off", "local")
        self.assertEqual(args, ["zrust", "cargo", "prepare", "--external", "--locked",
                                "--config", "profile.dev.debug=0"])
        self.assertEqual(zrust_command("zrust", ["build"], "off", "local")[-1], args[-1])

    def test_separate_target_and_prepared_store(self):
        with tempfile.TemporaryDirectory() as work:
            target = str(Path(work, "target"))
            store = str(Path(work, "store"))
            original = {"CARGO_TARGET_DIR": target, "CARGO_BUILD_BUILD_DIR": "/previous",
                        "ZRUST_CARGO_SETS": "/ambient"}
            env = zrust_environment(original, "local", store)
            self.assertEqual(env["CARGO_TARGET_DIR"], str(Path(target, "cargo-slim-zrust").resolve()))
            self.assertEqual(env["CARGO_BUILD_BUILD_DIR"], env["CARGO_TARGET_DIR"])
            self.assertEqual(env["ZRUST_CARGO_SETS"], str(Path(store, "zrust-sets-v1").resolve()))
            self.assertEqual(env["RUSTC_WRAPPER"], "")
            self.assertEqual(original["ZRUST_CARGO_SETS"], "/ambient")
            self.assertEqual(zrust_environment(original, "off", store)["ZRUST_CARGO_SETS"], "")

    def test_guards_keep_unsafe_overrides_out_of_routing(self):
        for args, mode in [(["prepare"], "off"), (["build", "--build-dir=other"], "local"),
                           (["test", "--config", "example.toml"], "off"), (["check"], "off")]:
            with self.subTest(args=args), self.assertRaises(ValueError):
                zrust_command("zrust", args, "inherit", mode)
        for wrapper in ("RUSTC_WRAPPER", "RUSTC_WORKSPACE_WRAPPER"):
            with self.subTest(wrapper=wrapper), self.assertRaises(ValueError):
                zrust_environment({wrapper: "sccache"}, "local", None)
        self.assertEqual(zrust_command("zrust", ["run", "--", "--target-dir=app-arg"],
                                       "inherit", "off")[-1], "--target-dir=app-arg")


if __name__ == "__main__":
    unittest.main()
