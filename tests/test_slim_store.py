"""Store diagnostics: stats, read-only verify, explain, timings, prune (issue #5)."""
import contextlib
import hashlib
import importlib.util
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import time
import unittest

TESTS = Path(__file__).resolve().parent
SCRIPTS = TESTS.parent / "scripts"
sys.path.insert(0, str(SCRIPTS))


def load(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


cache_tests = load("test_slim_cache_for_store", TESTS / "test_slim_cache.py")
cache = cache_tests.cache
tool = load("slim_store", SCRIPTS / "slim_store.py")
# CARGO_SLIM_TEST_STORE_TOOL runs the same tests against another
# implementation of slim_store.py, such as the Zig `cargo-slim-store`.
STORE_TOOL = os.environ.get("CARGO_SLIM_TEST_STORE_TOOL")


def snapshot(root: Path) -> dict:
    found = {}
    for parent, dirs, names in os.walk(root, followlinks=False):
        for name in dirs + names:
            path = Path(parent) / name
            info = path.lstat()
            data = path.read_bytes() if path.is_file() and not path.is_symlink() else b""
            found[str(path)] = (info.st_mode, info.st_size, info.st_mtime_ns, hashlib.sha256(data).hexdigest())
    return found


class StoreToolTest(cache_tests.Fixture):
    def populate(self, env=None):
        decision = self.decide(env=env)
        started = time.time_ns() - 1_000_000_000
        self.compile_outputs()
        cache.insert(decision, b"", b"", env or self.env, str(self.root), started, 12.5)
        return decision

    def event(self, decision, result, reason, **extra):
        event = {"ts": time.time(), "result": result, "reason": reason, "crate": decision.inv.crate_name,
                 "unit": decision.inv.unit, "l1": decision.key.l1[:16], "package": "dep", "version": "0.1.0",
                 "dims": cache.short_dims(decision.key.dims), "arg_labels": cache.arg_labels(decision.inv.args),
                 **extra}
        decision.store.log(event)
        return event

    def run_tool(self, *args):
        if STORE_TOOL:
            result = subprocess.run([STORE_TOOL, "--store", str(self.store_root), *args],
                                    capture_output=True, text=True, timeout=120)
            self.assertIn(result.returncode, (0, 1), result.stderr)
            return result.returncode, json.loads(result.stdout)
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = tool.main(["--store", str(self.store_root), *args])
        return code, json.loads(out.getvalue())

    def test_stats_counts_entries_objects_and_events(self):
        decision = self.populate()
        hit = self.decide()
        self.event(hit, "hit", "match", variant=next(cache.Store(self.store_root).entry_dir(hit.key.l1).glob("*")).stem,
                   bytes=10, wall_ms=3.0, methods={"clone": 3})
        self.event(decision, "pass", "incremental")
        code, report = self.run_tool("stats")
        self.assertEqual(code, 0)
        self.assertEqual(report["entries"], 1)
        self.assertEqual(report["objects"]["files"], 4)  # rlib, rmeta, object, dep-info
        self.assertEqual(report["events"]["by_result"], {"hit": 1, "pass": 1})
        self.assertEqual(report["events"]["original_rustc_ms_of_hits"], 12.5)
        _, again = self.run_tool("stats")
        self.assertEqual(again, report)  # deterministic

    def test_verify_is_read_only_and_finds_damage(self):
        self.populate()
        outside = self.root / "user-file.txt"
        outside.write_text("precious")
        code, report = self.run_tool("verify")
        self.assertEqual((code, report["ok"], report["problems"]), (0, True, []))
        objects = sorted(p for p in (self.store_root / "objects").rglob("*") if p.is_file())
        os.chmod(objects[0], 0o644)
        objects[0].write_bytes(b"corrupt")
        objects[1].unlink()
        (self.store_root / "objects" / "zz").mkdir()
        os.symlink(outside, self.store_root / "objects" / "zz" / "link")
        entry_dir = self.store_root / "entries" / "ab" / ("ab" + "0" * 62)
        entry_dir.mkdir(parents=True)
        (entry_dir / "bad.json").write_text("{")
        stale = self.store_root / "tmp" / "left.1.x"
        stale.write_bytes(b"x")
        os.utime(stale, (time.time() - 7200, time.time() - 7200))
        before = snapshot(self.store_root)
        code, report = self.run_tool("verify")
        self.assertEqual(snapshot(self.store_root), before)
        self.assertEqual(outside.read_text(), "precious")
        self.assertEqual(code, 1)
        text = "\n".join(report["problems"])
        for needle in ("does not match its digest", "writable blob", "missing or invalid blob",
                       "not a regular file", "unreadable or unknown schema", "stale temporary file"):
            self.assertIn(needle, text)

    def test_json_that_is_not_an_object_is_skipped_not_fatal(self):
        decision = self.populate()
        entry_dir = self.store_root / "entries" / "ab" / ("ab" + "0" * 62)
        entry_dir.mkdir(parents=True)
        (entry_dir / "list.json").write_text("[1, 2]")
        with open(self.store_root / "log" / "events.jsonl", "a") as log:
            log.write('[1]\n"text"\n3\n')
        self.event(decision, "miss", "no-entry")
        code, report = self.run_tool("stats")
        self.assertEqual((code, report["entries"], report["unreadable_entries"]), (0, 2, 1))
        self.assertEqual(report["events"]["total"], 1)
        code, report = self.run_tool("verify")
        self.assertEqual(code, 1)
        self.assertEqual(report["problems"], ["entries/ab/" + entry_dir.name + "/list.json: unreadable or unknown schema"])
        for command in (["explain"], ["timings"], ["prune", "--crate", "dep"]):
            self.assertEqual(self.run_tool(*command)[0], 0, command)

    def test_object_without_the_usual_fields_is_not_fatal(self):
        # A damaged entry can still be a JSON object; cargo-slim-store reads its missing or
        # mistyped fields as empty, and the Python tool used to stop with KeyError or TypeError.
        decision = self.populate()
        entry_dir = self.store_root / "entries" / "ab" / ("ab" + "0" * 62)
        entry_dir.mkdir(parents=True)
        (entry_dir / ("0" * 32 + ".json")).write_text(json.dumps(
            {"crate": "dep", "created": "yesterday", "dims": [], "outputs": [1, {"sha256": 7}]}))
        with open(self.store_root / "log" / "events.jsonl", "a") as log:
            log.write(json.dumps({"result": "miss", "crate": "dep", "dims": {"args": []}}) + "\n")
        self.event(decision, "miss", "no-entry")
        code, report = self.run_tool("stats")
        self.assertEqual((code, report["entries"], report["unreadable_entries"]), (0, 2, 0))
        code, report = self.run_tool("explain")
        self.assertEqual(code, 0)
        self.assertEqual(len(report["events"]), 2)
        self.assertEqual(self.run_tool("timings")[0], 0)
        before = snapshot(self.store_root)
        for command in (["prune", "--crate", "dep"], ["prune", "--older-than-days", "0"]):
            code, plan = self.run_tool(*command)
            self.assertEqual(code, 0, command)
            self.assertEqual(len(plan["entries"]), 2, command)
        self.assertEqual(snapshot(self.store_root), before)

    def test_log_line_with_a_wrong_type_is_not_fatal(self):
        decision = self.populate()
        self.event(decision, "hit", "match", bytes=10, wall_ms=3.0, methods={"clone": 3})
        lines = [{"result": "hit", "reason": "match", key: value} for key, value in (
            ("ts", "now"), ("ts", True), ("bytes", "10"), ("bytes", None), ("bytes", True), ("wall_ms", [3.0]), ("wall_ms", {}),
            ("methods", ["clone"]), ("methods", "clone"), ("methods", {"clone": "3", "copy": None, "link": -1}),
            ("l1", ["a"]), ("variant", {"a": 1}))]
        lines += [{"result": None}, {"result": ["hit"], "reason": {"b": 1, "a": 2}}, {"result": True, "reason": 1}, {}]
        with open(self.store_root / "log" / "events.jsonl", "a") as log:
            log.writelines(json.dumps(line) + "\n" for line in lines)
        code, report = self.run_tool("stats")
        self.assertEqual(code, 0)
        events = report["events"]
        self.assertEqual((events["restored_bytes"], events["restore_wall_ms"], events["methods"]), (10, 3.0, {"clone": 3}))
        self.assertEqual(events["by_result"], {"hit": 13, "None": 2, '["hit"]': 1, "True": 1})
        self.assertEqual(events["by_reason"], {
            "hit:match": 13, "None:None": 2, '["hit"]:{"a":2,"b":1}': 1, "True:1": 1})
        # A time that is not a number is no time: --since leaves the line out.
        for command in ("stats", "explain", "timings"):
            code, report = self.run_tool(command, "--since", "1")
            self.assertEqual(code, 0, command)
            if command == "stats":
                self.assertEqual(report["events"]["by_result"], {"hit": 1})

    def test_explain_names_changed_dimensions_without_values(self):
        self.populate()
        env = dict(self.env, RUSTFLAGS="-C secret-ish-value", CARGO_PKG_NAME="dep")
        argv = cache_tests.unit_args(self.root, "--cfg", 'feature="extra"')
        miss = self.decide(argv=argv, env=env)
        self.assertEqual(miss.kind, "miss")
        self.event(miss, "miss", miss.reason)
        _, report = self.run_tool("explain", "--crate", "dep")
        diff = report["events"][-1]["closest_entry_differs_in"]
        self.assertEqual(diff["env"]["added"], ["RUSTFLAGS"])
        self.assertIn("--cfg", [a["option"] for a in diff["args"]])
        self.assertNotIn("secret-ish-value", json.dumps(report))
        self.assertNotIn("extra", json.dumps(report))

    def test_unused_prune_preserves_recent_hits_pins_shared_blobs_and_foreign_trees(self):
        def old_entry(label, pinned=False):
            decision = self.populate(env={**self.env, "STALE_CASE": label})
            path = next(cache.Store(self.store_root).entry_dir(decision.key.l1).glob("*.json"))
            old = time.time() - 40 * 86400
            data = json.loads(path.read_text())
            if pinned:
                data["pinned"] = ["fixture"]
            data["created"] = old
            path.chmod(0o644)
            path.write_text(json.dumps(data))
            os.utime(path, (old, old))
            return decision, path

        unused, victim = old_entry("unused")
        recent, kept = old_entry("recent")
        _, pinned = old_entry("pinned", pinned=True)
        self.event(unused, "hit", "match", variant=victim.stem, ts=time.time() - 35 * 86400)
        self.event(recent, "hit", "match", variant=kept.stem)
        foreign = self.store_root / "zrust-sets-v1" / "store-marker"
        foreign.parent.mkdir()
        foreign.write_text("zrust")
        target = self.root / "target" / "live-marker"
        target.parent.mkdir(exist_ok=True)
        target.write_text("target")
        old = time.time() - 3600
        for blob in (self.store_root / "objects").rglob("*"):
            if blob.is_file():
                os.utime(blob, (old, old))
        before = snapshot(self.store_root)
        code, plan = self.run_tool("prune", "--unused-for-days", "30")
        self.assertEqual(code, 0)
        self.assertEqual(snapshot(self.store_root), before)
        self.assertEqual(len(plan["entries"]), 1)
        self.assertIn(victim.name, str(plan["entries"][0]))
        self.assertIn("last_used", plan["entries"][0])
        code, applied = self.run_tool("prune", "--unused-for-days", "30", "--apply")
        self.assertEqual(code, 0)
        self.assertEqual(applied["blobs"], 0)
        self.assertFalse(victim.exists())
        self.assertTrue(kept.exists())
        self.assertTrue(pinned.exists())
        self.assertEqual(foreign.read_text(), "zrust")
        self.assertEqual(target.read_text(), "target")

    def test_prune_previews_then_applies_only_the_selection(self):
        self.populate()
        other_env = dict(self.env, EXTRA_KEY="1")
        self.populate(env=other_env)  # second entry shares most blobs
        for path in (self.store_root / "objects").rglob("*"):
            if path.is_file():
                os.utime(path, (time.time() - 3600, time.time() - 3600))
        if STORE_TOOL:
            refused = subprocess.run([STORE_TOOL, "--store", str(self.store_root), "prune"],
                                     capture_output=True, text=True, timeout=120)
            self.assertEqual(refused.returncode, 2)
        else:
            with self.assertRaises(SystemExit):
                with contextlib.redirect_stderr(io.StringIO()):
                    tool.main(["--store", str(self.store_root), "prune"])
        before = snapshot(self.store_root)
        _, preview = self.run_tool("prune", "--crate", "dep")
        self.assertFalse(preview["apply"])
        self.assertEqual(len(preview["entries"]), 2)
        self.assertEqual(snapshot(self.store_root), before)
        _, none = self.run_tool("prune", "--crate", "other")
        self.assertEqual(none["entries"], [])
        # Removing one of two entries keeps every blob the other still needs.
        first = sorted((self.store_root / "entries").rglob("*.json"))[0]
        created = json.loads(first.read_text())["created"]
        data = json.loads(first.read_text())
        data["created"] = created - 30 * 86400
        os.chmod(first, 0o600)
        first.write_text(json.dumps(data))
        _, applied = self.run_tool("prune", "--older-than-days", "7", "--apply")
        self.assertEqual(len(applied["entries"]), 1)
        self.assertEqual(applied["blobs"], 0)
        self.assertFalse(first.exists())
        _, report = self.run_tool("verify")
        self.assertTrue(report["ok"], report)
        _, applied = self.run_tool("prune", "--crate", "dep", "--apply")
        self.assertGreater(applied["blobs"], 0)
        self.assertEqual(list((self.store_root / "entries").rglob("*.json")), [])

    def test_prune_refuses_an_age_that_is_not_a_finite_number_of_zero_or_more(self):
        self.populate()
        before = snapshot(self.store_root)
        malformed, out_of_range = "invalid float value", "requires a finite number of zero or more"
        for value, why in (("nan", malformed), ("-nan", malformed), ("soon", malformed),
                           ("-1", out_of_range), ("-0.5", out_of_range), ("inf", out_of_range), ("-inf", out_of_range),
                           ("1e999", out_of_range)):
            command = ["--store", str(self.store_root), "prune", f"--older-than-days={value}", "--apply"]
            if STORE_TOOL:
                refused = subprocess.run([STORE_TOOL, *command], capture_output=True, text=True, timeout=120)
                code, said = refused.returncode, refused.stderr
            else:
                said = io.StringIO()
                with self.assertRaises(SystemExit) as stopped, contextlib.redirect_stderr(said):
                    tool.main(command)
                code, said = stopped.exception.code, said.getvalue()
            self.assertEqual(code, 2, value)
            self.assertIn(f"argument --older-than-days: {why}: '{value}'", said)
            self.assertEqual(snapshot(self.store_root), before, value)

    def test_timings_critical_path(self):
        units = [
            {"i": 0, "name": "app", "version": "0.1.0", "target": "", "mode": "todo", "start": 3.0,
             "duration": 2.0, "unblocked_units": [], "unblocked_rmeta_units": []},
            {"i": 1, "name": "dep", "version": "0.1.0", "target": "", "mode": "todo", "start": 0.0,
             "duration": 3.0, "unblocked_units": [0], "unblocked_rmeta_units": []},
            {"i": 2, "name": "small", "version": "1.0.0", "target": "", "mode": "todo", "start": 0.0,
             "duration": 0.5, "unblocked_units": [0], "unblocked_rmeta_units": []},
        ]
        html = self.root / "timing.html"
        html.write_text("<script>\nconst UNIT_DATA = " + json.dumps(units) + ";\nconst X = 1;\n</script>")
        decision = self.populate()
        self.event(decision, "hit", "match", wall_ms=4.0)
        _, report = self.run_tool("timings", "--cargo-timings", str(html))
        self.assertEqual([u["package"] for u in report["critical_path"]], ["dep", "app"])
        self.assertEqual(report["critical_path"][0]["cache"], ["hit:match"])
        self.assertEqual(report["build_s"], 5.0)


if __name__ == "__main__":
    unittest.main()
