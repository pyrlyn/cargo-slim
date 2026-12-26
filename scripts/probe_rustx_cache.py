"""Run an opt-in Rustx compatibility probe with a private temporary cache.

Pass a Rustx Git checkout. Cargo dependencies must already be downloaded.
Uses conventional Cargo and the Python Cargo Slim wrapper in this checkout.
"""
import argparse
import json
import os
from pathlib import Path
import subprocess
import sys
import tarfile
import tempfile
import time

PIN = "42e5d14803ecf7a6a2e2385e13327c89537e0257"
WRAPPER = Path(__file__).resolve().with_name("cargo_slim.py")
WITNESS = """
rustx::sugar! {
    fn macro_witness() -> i32 {
        var n = 2;
        n += 3;
        n
    }
}

#[test]
fn cache_probe_checks_generated_and_macro_code() {
    assert_eq!(macro_witness(), 5);
    assert_eq!(rustx_example_build_rs::cache_probe_value().to_string(),
               std::env::var("RUSTX_CACHE_EXPECTED").unwrap());
}
"""


def probe(repo: Path) -> None:
    env = os.environ.copy()
    for key in ("RUSTC_WRAPPER", "RUSTC_WORKSPACE_WRAPPER", "CARGO_BUILD_BUILD_DIR"):
        env.pop(key, None)
    with tempfile.TemporaryDirectory(prefix="cargo-slim-rustx-") as root:
        work = Path(root)
        src = work / "source"
        src.mkdir()
        store = work / "store"
        with tempfile.TemporaryFile() as archive:
            subprocess.run(["git", "-C", repo, "archive", PIN], stdout=archive, check=True)
            archive.seek(0)
            with tarfile.open(fileobj=archive) as tar:
                tar.extractall(src, filter="data")
        example = src / "examples" / "build-rs"
        (example / "tests" / "cache_probe.rs").write_text(WITNESS)
        payload = example / "src" / "stats.rustx"
        original = payload.read_text()
        log = store / "log" / "events.jsonl"
        offset = 0
        for label, target, value in [
            ("cold", "first", 17),
            ("empty-target warm-store", "second", 17),
            ("edit", "second", 29),
            ("revert", "second", 17),
        ]:
            payload.write_text(original + f"\npub fn cache_probe_value() -> i32 {{ {value} }}\n")
            started = time.monotonic()
            subprocess.run(
                [sys.executable, WRAPPER, "--cache", "local", "--store", store,
                 "--", "test", "--offline", "--locked", "-j", "2",
                 "-p", "rustx-example-build-rs", "--test", "cache_probe"],
                cwd=src,
                env={**env, "RUSTX_CACHE_EXPECTED": str(value),
                     "CARGO_TARGET_DIR": str(work / target)},
                check=True,
            )
            with log.open() as handle:
                handle.seek(offset)
                events = [json.loads(line) for line in handle]
                offset = handle.tell()
            hits = [event.get("crate") for event in events if event.get("result") == "hit"]
            if any(name and (name.startswith("rustx") or name == "build_script_build") for name in hits):
                raise AssertionError(f"workspace or build-script cache hit: {hits}")
            if label == "empty-target warm-store" and not hits:
                raise AssertionError("no dependency hits from the warm store")
            print(json.dumps({"phase": label, "seconds": round(time.monotonic() - started, 3),
                              "hits": hits, "expected_generated_value": value}), flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("rustx", type=Path)
    probe(parser.parse_args().rustx.resolve())
