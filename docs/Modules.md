---
title: Modules
tags:
  - cargo-slim
  - module
---

# Modules

Paths are relative to the repository root. How the parts fit together is in [[Architecture]].

## patches/

| File | Applies to |
| --- | --- |
| [slim-d2-nightly.patch](../patches/slim-d2-nightly.patch) | rust-lang/cargo at commit `ae8f06eb4`, built with `nightly-2026-11-24` |
| [slim-d2.patch](../patches/slim-d2.patch) | rust-lang/cargo `rust-1.100.0` |

Both change `src/compiler/fingerprint/mod.rs` only. They remain under Cargo's license
(Apache-2.0 OR MIT); the rest of the repository is GPL-3.0-or-later.

## scripts/: unit cache and tools

Python, standard library only. Entry points are run as `python3 scripts/<name>.py`.

| Script | Purpose | Depends on |
| --- | --- | --- |
| [cargo_slim.py](../scripts/cargo_slim.py) | Launcher: per-run debug policy, `--cache local` and the optional `--zrust` driver | `slim_cache`; starts `slim_rustc.py` as `RUSTC_WRAPPER` |
| [slim_rustc.py](../scripts/slim_rustc.py) | Cargo `RUSTC_WRAPPER` | `slim_cache` |
| [slim_cache.py](../scripts/slim_cache.py) | Content-addressed store of completed rustc library units: argument parsing, keys, insert, restore | `slim_clone` |
| [slim_clone.py](../scripts/slim_clone.py) | APFS `clonefile` materialization with a copy fallback; clone-aware size measurement | none |
| [slim_store.py](../scripts/slim_store.py) | `stats`, `verify`, `explain`, `timings`, `prune` on a store | `slim_cache`, `slim_clone` |
| [build_patched_cargo.py](../scripts/build_patched_cargo.py) | Clone, patch and build the D2 Cargo | none |
| [release-version.py](../scripts/release-version.py) | Next version from the list of Git tags; used by the release workflow | none |
| [test_zrust_integration.py](../scripts/test_zrust_integration.py) | Unit tests of the `--zrust` command line and environment ([[zrust-integration]]); not under `tests/`, so run it by itself | `cargo_slim` |

## scripts/: benchmarks

| Script | Measures | Report |
| --- | --- | --- |
| [bench_cache.py](../scripts/bench_cache.py), [report_bench_cache.py](../scripts/report_bench_cache.py) | Stock Cargo versus the unit cache on pinned Tokio; renders the JSON as Markdown | [[stock-vs-slim-2026-12-06]] |
| [bench_cc_cache.py](../scripts/bench_cc_cache.py) | C object cache versus stock Cargo and Forge | [[forge-parity]] |
| [bench_lsp_cache.py](../scripts/bench_lsp_cache.py) | rust-analyzer builds and edit-to-answer time with and without the cache | [[lsp-cache-2026-12-15]] |
| [bench_materialize.py](../scripts/bench_materialize.py) | Restore cost and storage: APFS clone versus copy | [[apfs-clone]] |
| [bench_test_binary_growth.py](../scripts/bench_test_binary_growth.py) | `target/` and D2 store growth over edit, recompile and run cycles | [[test-binary-growth-2026-12-16]] |
| [bench_stock.py](../scripts/bench_stock.py) | Debug modes on a generated dependency-free workspace | [[stock-microfixture-2026-12-03]] |
| [bench_stock_profiles.py](../scripts/bench_stock_profiles.py) | Full-debug profile sweep | [[stock-profile-sweep-2026-12-03]] |
| [bench_tokio_stock.py](../scripts/bench_tokio_stock.py) | Offline pinned Tokio test subset; optional archive and restore | [[stock-tokio-subset-2026-12-03]], [[stock-tokio-archive-2026-12-03]] |
| [bench_tokio_dynamic.py](../scripts/bench_tokio_dynamic.py) | Baseline versus `-C prefer-dynamic` on pinned Tokio (macOS) | [[stock-tokio-dynamic-2026-12-03]] |
| [bench_tokio_lifecycle.py](../scripts/bench_tokio_lifecycle.py) | Pinned Tokio subset through the owned park and restore lifecycle | [[stock-tokio-owned-lifecycle-2026-12-03]] |
| [bench_session_archive.py](../scripts/bench_session_archive.py) | Archive and restore of complete artifact directories of a fixture | [[stock-session-archive-2026-12-03]] |
| [bench_restore_matched.py](../scripts/bench_restore_matched.py) | Matched restores from one archive | [[stock-tokio-matched-restore-2026-12-03]] |
| [bench_restore_phases.py](../scripts/bench_restore_phases.py) | Restore phase profile on a synthetic scratch | [[restore-phases-2026-12-03]] |
| [bench_inventory_stock.py](../scripts/bench_inventory_stock.py) | Tiny stock fixture for the artifact inventory | [[artifact-inventory-2026-12-03]] |
| [bench_managed_fixture_store.py](../scripts/bench_managed_fixture_store.py) | End-to-end check of the generated-fixture CLI | [[managed-fixture-store-2026-12-03]] |

`bench_stock.py` is the shared base: most other harnesses import its fixture and measurement
helpers.

## scripts/: probes and lifecycle experiments

| Script | Purpose | Report |
| --- | --- | --- |
| [probe_incremental.py](../scripts/probe_incremental.py) | Read-only compression probe of finished incremental caches | [[incremental-probe-2026-12-03]] |
| [probe_rustx_cache.py](../scripts/probe_rustx_cache.py) | Opt-in check of the unit cache on a Rustx checkout | [[rustx-compatibility]] |
| [artifact_inventory.py](../scripts/artifact_inventory.py) | Read-only inventory of artifact roots, hard links, debug maps and redundancy | [[artifact-inventory-2026-12-03]] |
| [scratch_lifecycle.py](../scripts/scratch_lifecycle.py) | Park and restore transaction prototype on an owned temporary root | [[scratch-lifecycle-2026-12-03]] |
| [scratch_restart.py](../scripts/scratch_restart.py) | Recovery by an independent process | [[scratch-restart-2026-12-03]] |
| [managed_store.py](../scripts/managed_store.py) | Managed-store scaffold: `init`, `status`, `plan` | [[managed-store-preview]] |
| [managed_fixture_execution.py](../scripts/managed_fixture_execution.py) | Managed stock Cargo execution on a generated fixture | [[managed-fixture-execution-2026-12-03]] |
| [managed_fixture_lifecycle.py](../scripts/managed_fixture_lifecycle.py) | Cargo execution combined with the archive lifecycle | [[managed-fixture-lifecycle-2026-12-03]] |
| [managed_cargo_orphan.py](../scripts/managed_cargo_orphan.py) | Cargo and build-script lock after the controller exits | [[managed-cargo-orphan-2026-12-03]] |
| [managed_fixture_store.py](../scripts/managed_fixture_store.py) | Persistent build and test CLI for one generated fixture | [[managed-fixture-store-2026-12-03]] |

## zig/

Zig package `cargo_slim` 0.1.0 ([build.zig](../zig/build.zig),
[build.zig.zon](../zig/build.zig.zon)). One shared module, `slim`
([src/slim.zig](../zig/src/slim.zig)), and five executables that import it.

| Executable | Root source | Role |
| --- | --- | --- |
| `cargo-slim` | [cli.zig](../zig/src/cli.zig) | Launcher; port of `cargo_slim.py` plus `--relocate`, `--cc-cache`, `--doctor` |
| `cargo-slim-rustc` | [wrapper.zig](../zig/src/wrapper.zig) | `RUSTC_WRAPPER`; port of `slim_rustc.py` |
| `cargo-slim-cc` | [ccwrap.zig](../zig/src/ccwrap.zig) | Stand-in for a C or C++ compiler |
| `cargo-slim-store` | [store_tool.zig](../zig/src/store_tool.zig), [report.zig](../zig/src/report.zig), [budget.zig](../zig/src/budget.zig) | Port of `slim_store.py` plus `du`, `report`, `prune --budget` |
| `cargo-slim-bench` | [bench.zig](../zig/src/bench.zig) | Port of `bench_cache.py` (`run`) and `report_bench_cache.py` (`report`) |

Files of the `slim` module:

| File | Purpose |
| --- | --- |
| [cache.zig](../zig/src/cache.zig) | Unit store: keys, insert, restore; port of `slim_cache.py` |
| [clone.zig](../zig/src/clone.zig) | `fclonefileat` on macOS, `ioctl(FICLONE)` on Linux, verified copy elsewhere |
| [compress.zig](../zig/src/compress.zig) | APFS transparent compression of store blobs (macOS) |
| [native.zig](../zig/src/native.zig) | Cache of C and C++ objects compiled by build scripts |
| [macho.zig](../zig/src/macho.zig) | Rewrites paths in a Mach-O's symbol strings and re-signs it |
| [doctor.zig](../zig/src/doctor.zig) | Checks behind `cargo-slim --doctor` |
| [scan.zig](../zig/src/scan.zig) | Detects a scanner that slows the first read of new files |
| [timing.zig](../zig/src/timing.zig) | Unit data and critical path from Cargo's `--timings` report |
| [json.zig](../zig/src/json.zig) | JSON writer byte-compatible with Python's `json.dumps(sort_keys=True)` |
| [sys.zig](../zig/src/sys.zig) | Thin libc layer for files, stat and processes |

The module links libc, and `libcompression` on Darwin targets.

## tests/

Python `unittest` modules, one per script or feature, named `test_<subject>.py`. Suites that
need a real toolchain or the Zig binaries skip themselves unless the environment variables in
[[Build#Tests]] are set. `test_zig_port.py` checks that the two implementations hit each
other's store entries and print the same JSON.

## Other

| Path | Purpose |
| --- | --- |
| [ci/github.cue](../ci/github.cue), [ci/generate.py](../ci/generate.py) | Source and generator of `.github/workflows/ci.yml` and `ci-command.yml` |
| [.github/workflows/release.yml](../.github/workflows/release.yml) | Manual release of the native binaries; written by hand |
| [examples/](../examples) | Profile and Cargo config snippets for the D2 winner |
| [fixtures/tokio-0dfdc6ac/Cargo.lock](../fixtures/tokio-0dfdc6ac/Cargo.lock) | Lockfile for the pinned Tokio benchmarks |
