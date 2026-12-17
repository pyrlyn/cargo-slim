import importlib.util
import os
from pathlib import Path
import tempfile
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
spec = importlib.util.spec_from_file_location(
    "bench_test_binary_growth",
    Path(__file__).resolve().parents[1] / "scripts" / "bench_test_binary_growth.py",
)
growth = importlib.util.module_from_spec(spec)
spec.loader.exec_module(growth)

SEED = growth.DEFAULT_SEED
ITERATIONS = 12


class GenerationTest(unittest.TestCase):
    def test_generation_and_edits_are_seeded_and_change_one_value(self):
        for count in growth.TEST_COUNTS:
            tests = growth.generate_tests(count, SEED)
            self.assertEqual(tests, growth.generate_tests(count, SEED))
            self.assertEqual(len(tests), count)
            plan = growth.edit_plan([dict(t) for t in tests], ITERATIONS, SEED)
            self.assertEqual(plan, growth.edit_plan([dict(t) for t in tests], ITERATIONS, SEED))
            self.assertEqual(len(plan), ITERATIONS - growth.FIRST_ITERATION)
            self.assertTrue(all(0 <= edit["test"] < count for edit in plan))

    def test_source_holds_every_test_and_matching_expectations(self):
        tests = growth.generate_tests(growth.TEST_COUNTS[0], SEED)
        source = growth.render_source(tests)
        self.assertEqual(source.count("#[test]"), len(tests))
        for test in tests:
            expected = growth.mix(test["seed"], test["value"])
            self.assertIn(f"wrapping_add(value), {expected});", source)

    def test_edited_source_differs_only_in_the_edited_test(self):
        tests = growth.generate_tests(growth.TEST_COUNTS[0], SEED)
        before = growth.render_source(tests).splitlines()
        edit = growth.edit_plan([dict(t) for t in tests], ITERATIONS, SEED)[0]
        tests[edit["test"]]["value"] = edit["value"]
        after = growth.render_source(tests).splitlines()
        changed = [a for a, b in zip(before, after) if a != b]
        lines_per_test = 2  # the value binding and the assertion with its expected value
        self.assertEqual(len(before), len(after))
        self.assertEqual(len(changed), lines_per_test)


class MeasureTest(unittest.TestCase):
    def test_hard_links_between_target_and_store_count_once(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            target, store = root / "target", root / "store"
            (target / "debug").mkdir(parents=True)
            store.mkdir()
            live = target / "debug" / "fixture"
            live.write_bytes(b"x" * 100)
            os.link(live, store / "live")
            (store / "old").write_bytes(b"y" * 40)
            result = growth.measure(target, store)
            self.assertEqual(result["target_bytes"], 100)
            self.assertEqual(result["store_unique_bytes"], 40)
            self.assertEqual(result["total_bytes"], 140)


class SummaryTest(unittest.TestCase):
    @staticmethod
    def rows(totals):
        return [{"total_bytes": t, "binary_bytes": 1, "target_bytes": t, "store_unique_bytes": 0,
                 "allocated_bytes": t, "breakdown": {}} for t in totals]

    def test_verdicts_follow_the_threshold_band(self):
        base = 1000
        cases = {0: "held", 10: "held", 15: "within 10-20% band", 20: "within 10-20% band", 21: "exceeded"}
        for percent, verdict in cases.items():
            rows = self.rows([base, base * (100 + percent) // 100])
            self.assertEqual(growth.summarize(rows)["verdict"], verdict, percent)


if __name__ == "__main__":
    unittest.main()
