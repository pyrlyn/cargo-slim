---
title: Build and test
tags:
  - cargo-slim
  - guide
---

# Build and test

## Toolchains

| Tool | Version | Source |
| --- | --- | --- |
| Python | 3.14 | [mise.toml](../mise.toml) |
| Zig | 0.17.1 | [mise.toml](../mise.toml), `minimum_zig_version` in [build.zig.zon](../zig/build.zig.zon) |
| CUE | 0.18.0 | [mise.toml](../mise.toml) |
| Rust | `nightly-2026-11-24` | [rust-toolchain.toml](../rust-toolchain.toml); used to build the nightly D2 Cargo |

The Python scripts use the standard library only. The benchmarks and the opt-in tests use Rust
toolchains that are already installed (the reports use 1.100.0); nothing installs one.

## Zig binaries

```sh
(cd zig && zig build -Drelease)          # zig/zig-out/bin/
(cd zig && zig build test)
```

`zig build` installs `cargo-slim`, `cargo-slim-rustc`, `cargo-slim-cc`, `cargo-slim-store` and
`cargo-slim-bench` into `zig/zig-out/bin/`. The preferred release mode is ReleaseSafe.

## Patched Cargo (D2)

```sh
python3 scripts/build_patched_cargo.py --src ~/Grok/cargo-slim-src --out ~/Grok/cargo-slim-bin/cargo
```

The helper clones rust-lang/cargo at the pinned revision if needed, applies the patch and
copies the binary out. `--channel 1.100` builds the Cargo 1.100 variant instead of the nightly
one. Point `--src` at a dedicated checkout; the script refuses a dirty tree. The manual steps
are in the root [README](../README.md).

## Tests

```sh
python3 -m unittest discover -s tests -v
```

Without extra variables this runs the suites that need no compiler. Opt-in suites:

| Variable | Effect |
| --- | --- |
| `CARGO_SLIM_RUN_STOCK_TEST=1` | Run the suites that invoke a real Cargo and rustc |
| `CARGO_SLIM_TEST_TOOLCHAIN` | Installed toolchain to use, for example `1.100.0` |
| `CARGO_SLIM_TEST_OLD_TOOLCHAIN` | A second installed toolchain, for the toolchain-change test |
| `CARGO_SLIM_ZIG_BIN=zig/zig-out/bin` | Run the Zig-only suites (`test_zig_port`, `test_budget`, `test_report`, `test_cc_cache`, `test_build_inputs`) |
| `CARGO_SLIM_TEST_CLI`, `CARGO_SLIM_TEST_STORE_TOOL` | Run the stock and store suites against another implementation of the launcher or the store tool |
| `CARGO_SLIM_TEST_REFLINK=1` | Require a real clone in the clone tests |
| `CARGO_SLIM_TEST_ZRUST` | Path to a ZRust binary for the ZRust case in `test_build_inputs` |

```sh
CARGO_SLIM_RUN_STOCK_TEST=1 CARGO_SLIM_TEST_TOOLCHAIN=1.100.0 python3 -m unittest discover -s tests -v
CARGO_SLIM_RUN_STOCK_TEST=1 CARGO_SLIM_ZIG_BIN=zig/zig-out/bin python3 -m unittest tests.test_zig_port
```

## CI

[.github/workflows/ci.yml](../.github/workflows/ci.yml) runs on pull requests and on manual
dispatch. It is generated from [ci/github.cue](../ci/github.cue) by
[ci/generate.py](../ci/generate.py) and is not edited by hand.

| Job | Runs on | Commands |
| --- | --- | --- |
| `ci-config` | Ubuntu | `python3 ci/generate.py --check` (fails when the workflow is stale) |
| `python-tests` | Ubuntu, macOS | `python3 -m compileall -q scripts`, `python3 -m unittest discover -s tests -v` |
| `zig` | Ubuntu, macOS | `zig build`, `zig build test` in `zig/` |

Tools are installed with mise, and every command runs through `mise exec --`. CI does not set
the opt-in variables above, so the real-toolchain suites are skipped there.

After changing `ci/github.cue`, regenerate the workflow with `python3 ci/generate.py` and commit
both files.
