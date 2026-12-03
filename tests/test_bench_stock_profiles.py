from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import bench_stock_profiles as profiles


class ProfileSweepTests(unittest.TestCase):
    def test_options_explicit_and_baseline_inherited(self):
        self.assertEqual(profiles.config("baseline"), ([], {}))
        self.assertEqual(profiles.config("split-packed"), (["--config", 'profile.dev.split-debuginfo="packed"'], {}))
        self.assertEqual(profiles.config("cgu-1"), (["--config", "profile.dev.codegen-units=1"], {}))
        self.assertEqual(profiles.config("prefer-dynamic"), ([], {"RUSTFLAGS": "-C prefer-dynamic"}))

    def test_actual_flag_observation_and_required_debug(self):
        def row(crate):
            return f"Running `rustc --crate-name {crate} -C debuginfo=2 -C incremental=/private/path -C codegen-units=1`"
        flags = profiles.codegen_flags("\n".join(row(c) for c in ("slim_bench_lib", "slim_bench_app")))
        self.assertTrue(all(f["incremental"] for f in flags))
        self.assertNotIn("/private/path", str(flags))
        profiles.check_flags("cgu-1", flags)
        with self.assertRaises(RuntimeError):
            profiles.check_flags("cgu-4", flags)
        flags[0]["debuginfo"] = "0"
        with self.assertRaises(RuntimeError):
            profiles.check_flags("cgu-1", flags)


if __name__ == "__main__":
    unittest.main()
