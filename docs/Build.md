---
title: Build and test
tags:
  - cargo-slim
  - guide
---

# Build and test

## Toolchains

The versions are pinned in these files:

| Tool | Pinned in |
| --- | --- |
| Python, Zig, CUE | [mise.toml](../mise.toml); Zig also as `minimum_zig_version` in [build.zig.zon](../zig/build.zig.zon) |
| Rust nightly for the nightly D2 Cargo | [rust-toolchain.toml](../rust-toolchain.toml) |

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
| `CARGO_SLIM_TEST_TARGET` | A target whose standard library is installed, for example `wasm32-unknown-unknown`, for the target-change test |
| `CARGO_SLIM_ZIG_BIN=zig/zig-out/bin` | Run the Zig-only suites (`test_zig_port`, `test_budget`, `test_report`, `test_cc_cache`, `test_build_inputs`) |
| `CARGO_SLIM_TEST_CLI`, `CARGO_SLIM_TEST_STORE_TOOL` | Run the stock and store suites against another implementation of the launcher or the store tool |
| `CARGO_SLIM_TEST_REFLINK=1` | Require a real clone in the clone tests |
| `CARGO_SLIM_TEST_ZRUST` | Path to a ZRust binary for the ZRust case in `test_build_inputs` |

```sh
CARGO_SLIM_RUN_STOCK_TEST=1 CARGO_SLIM_TEST_TOOLCHAIN=1.100.0 python3 -m unittest discover -s tests -v
CARGO_SLIM_RUN_STOCK_TEST=1 CARGO_SLIM_ZIG_BIN=zig/zig-out/bin python3 -m unittest tests.test_zig_port
```

## CI

[.github/workflows/ci.yml](../.github/workflows/ci.yml) runs once when a pull request is opened,
reopened or marked ready for review (drafts and later pushes start nothing), on a comment handled
by [ci-command.yml](../.github/workflows/ci-command.yml), and on manual dispatch. All workflow
files are generated from [ci/cue](../ci/cue) by [gen.sh](../ci/cue/gen.sh), with the shared rules of
[pyrlyn/ci](https://github.com/pyrlyn/ci), and are not edited by hand. A failed job stops the rest.

| Order | Jobs | Commands |
| --- | --- | --- |
| 1 | `ci-config`, `python-syntax` | `bash ci/cue/gen.sh check` (fails when a workflow is stale), `python3 -m compileall -q scripts` |
| 2 | `python-tests` and `zig` on Ubuntu | `python3 -m unittest discover -s tests -v`; `zig build`, `zig build test` in `zig/`, then `tests/test_slim_store.py` against the built `cargo-slim-store` |
| 2 | `stock-cargo` on Ubuntu | `tests/test_slim_cache_stock.py` against the Python and the Zig wrapper, `tests/test_zig_port.py` and `tests/test_relocate.py`, with two pinned Rust toolchains |
| 3 | `python-tests` and `zig` on macOS | the same |

Tools are installed with mise, and every command runs through `mise exec --`. The other
real-toolchain suites (`test_stock_cargo`, `test_budget`, `test_report`, `test_cc_cache` and
`test_build_inputs`) are skipped there: run them by hand.

After changing `ci/cue`, regenerate the workflows with `bash ci/cue/gen.sh` and commit all of them.
`bash ci/cue/gen.sh update` takes the newest pyrlyn/ci first.

## Release

[release.yml](../.github/workflows/release.yml) is started by hand on the default branch. It takes
the next version from the Git tags ([release-version.py](../scripts/release-version.py)), builds,
tests and packages the native binaries, checks the archives, and publishes a GitHub release only
when `publish` is ticked.
