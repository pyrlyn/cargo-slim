---
title: "Test-binary target growth over edit, recompile and run cycles (2026-12-16)"
tags:
  - cargo-slim
  - research
---

# Test-binary target growth over edit, recompile and run cycles (2026-12-16)

Question: when one crate's unit tests are linked into a single test binary and
the sources are edited and rebuilt many times, does `target/` (plus the D2
generation store) grow by more than 10-20%?

## How it works

`scripts/bench_test_binary_growth.py` generates a dependency-free library crate
with 20 or 50 unit tests in one `#[cfg(test)]` module, so `cargo test --no-run
--lib` links all of them into one test binary. Tests and edits come from a
seeded `random.Random`, so a run is reproducible; the edit plan is stored in
the JSON.

Iteration 1 is the clean build. Every later iteration changes one small value
in one randomly chosen test body (and the matching expected value, so the test
still passes), recompiles with `cargo test --no-run --lib`, and runs the
resulting test binary directly, checking that its `test result: ok` line
reports every test passed. After each iteration it records:

- `target_bytes`: logical bytes of the target directory;
- `store_unique_bytes`: logical bytes of the D2 store that are not hard-linked
  from `target/` (each inode counted once across both roots);
- `total_bytes`: the sum of the two, the number used for the threshold;
- `allocated_bytes`: allocated blocks of the same unique files;
- `binary_bytes`: size of the test binary;
- `breakdown`: bytes per directory, three levels deep, labelled `target/...`
  or `store/...`.

Two arms run per fixture: `d2` is the documented winner (patched nightly D2
Cargo with `CARGO_SLIM_D=1` and a dedicated store, `incremental = false`,
`debug = 0`); `stock` is the same toolchain's unmodified Cargo with the same
profile. Each arm gets a fresh workspace, target, store and `CARGO_HOME` under
the scratch directory. Growth is `total_bytes` at the last iteration relative
to iteration 1: at most 10% is `held`, above 10% and at most 20% is
`within 10-20% band`, above 20% is `exceeded`.

## How to run

```sh
python3 scripts/build_patched_cargo.py --src ~/Grok/cargo-slim-src --out ~/Grok/cargo-slim-bin/cargo
nice -n 15 python3 scripts/bench_test_binary_growth.py \
  --scratch ~/Grok/cargo-slim-growth/run \
  --patched-cargo ~/Grok/cargo-slim-bin/cargo \
  --iterations 100 \
  --output docs/test-binary-growth-2026-12-16.json
```

`--scratch` must not exist yet. `--tests 20` or `--tests 50` and `--arm d2` or
`--arm stock` restrict the run; `--seed` changes the generated tests and edits;
`--toolchain` selects another installed toolchain (default `nightly-2026-11-24`).
The unit tests of the generator and measurement run with
`python3 -m unittest discover -s tests`.

## Results (M3 Max, macOS 27, nightly-2026-11-24, 100 iterations, seed 20261216)

Cells are total MB / test binary MB (decimal MB). Raw data:
[JSON](test-binary-growth-2026-12-16.json).

| Arm | Tests | Iter 1 | Iter 10 | Iter 25 | Iter 50 | Iter 100 | Min | Max | Growth 1 to 100 | Verdict |
| --- | ---: | --- | --- | --- | --- | --- | ---: | ---: | ---: | --- |
| d2 | 20 | 1.020 / 1.015 | 4.070 / 1.015 | 4.071 / 1.015 | 4.074 / 1.015 | 4.079 / 1.015 | 1.020 | 4.079 | 299.91% | exceeded |
| stock | 20 | 1.019 / 1.015 | 1.019 / 1.015 | 1.019 / 1.015 | 1.019 / 1.015 | 1.019 / 1.015 | 1.019 | 1.019 | 0.00% | held |
| d2 | 50 | 1.049 / 1.045 | 4.188 / 1.045 | 4.189 / 1.045 | 4.192 / 1.045 | 4.197 / 1.045 | 1.049 | 4.197 | 299.92% | exceeded |
| stock | 50 | 1.049 / 1.045 | 1.049 / 1.045 | 1.049 / 1.045 | 1.049 / 1.045 | 1.049 / 1.045 | 1.049 | 1.049 | 0.00% | held |

Every run of the test binary passed (20 or 50 tests). The test binary size did
not change, and `target/` itself stayed constant in every arm (1,019,120 bytes
for 20 tests and 1,048,656 bytes for 50 tests with D2). With D2 the total rises
by one test binary per iteration for iterations 2 to 4 and then stays flat
apart from about 98 bytes per iteration.

## Root cause

The growth is entirely in the D2 generation store. Each edit produces a new
generation of the test unit. The live generation is hard-linked with `target/`
and costs nothing extra, but superseded generations stay in the store as
store-unique copies of the whole test binary (link count 1). The default
`CARGO_SLIM_D_UNIT_KEEP=4` keeps up to four generations per unit, so the store
holds three old copies of the test binary, about three times its size: the
total settles near four times the first iteration. The store log
`EVENTS.log` adds about 98 bytes per iteration (9.5 KB after 100 iterations),
which is the slow drift after iteration 4. Stock Cargo overwrites the test
binary in place and does not grow.

## Reduction proposals (not applied; cargo-slim core unchanged)

1. Use `CARGO_SLIM_D_UNIT_KEEP=1` when disk matters more than restoring older
   generations. A 10-iteration probe gave 1.020 MB to 1.021 MB for 20 tests
   and 1.049 MB to 1.050 MB for 50 tests, well inside the threshold. The cost
   is that only the current generation can be restored on a revert.
2. `CARGO_SLIM_D_UNIT_KEEP=2` keeps one previous generation and doubles the
   total (about +100%), still above the 20% limit.
3. Set `CARGO_SLIM_D_STORE_MAX_BYTES` below the size of one old test binary so
   the byte budget evicts superseded linked outputs.
4. Possible core changes for later, if wanted: count only generations that a
   revert can realistically reach, store linked binaries as deltas or
   compressed blobs, or rotate `EVENTS.log`.

## Limitations

- Tiny synthetic fixture with no dependencies; real projects have many units,
  and dependency units that do not change are not re-stored.
- Measured on macOS arm64 only; sizes are logical bytes with hard links
  counted once, not peak disk use during a build.
- Edits always change content to a new value, so no revert/restore happens;
  retained generations are never reused in this workload.
- Timings are recorded but are not the subject of this measurement.
