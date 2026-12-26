---
title: Overview
tags:
  - cargo-slim
  - overview
---

# Overview

Cargo Slim is a research project on making Rust builds faster and smaller on disk. It is for
developers who rebuild the same dependencies in several checkouts or worktrees, or who edit and
revert often. It contains two independent tracks and the measurements behind them.

## The two tracks

**D2, a patch to Cargo.** [patches/](../patches) changes one file of rust-lang/cargo
(`src/compiler/fingerprint/mod.rs`): fingerprints become hashes of source contents instead of
mtimes, and a generation store keeps earlier outputs per unit, hard-linked with `target/`. When
a file returns to content that was already compiled, the stored artifacts are restored and rustc
does not run. The patch needs a custom Cargo build and is off unless `CARGO_SLIM_D=1` and
`CARGO_SLIM_D_STORE` are both set. The root [README](../README.md) records the measured winner:
nightly D2 with `incremental = false` and `debug = 0`.

**The stock Cargo track.** Everything else works with unmodified Cargo and rustc:

- a wrapper that sets the debug level for one invocation without editing configuration;
- an opt-in unit cache that reuses completed compilation units between checkouts through
  Cargo's `RUSTC_WRAPPER` ([[unit-cache]]);
- a store tool for statistics, verification, miss explanation and pruning
  ([[cache-diagnostics]]);
- benchmark harnesses and one-off experiments on archiving, parking and restoring build
  artifacts.

## Current state

| Part | State |
| --- | --- |
| D2 patches (nightly `ae8f06eb4`, `rust-1.100.0`) | Working research patch, not an upstream Cargo feature |
| Python wrapper, unit cache and store tool (`scripts/`) | Working; the reference implementation |
| Native Zig binaries (`zig/`) | Working on macOS and Linux; share the store with the Python tools |
| Relocatable mode, C object cache, `--doctor`, `du`, `report`, `prune --budget`, APFS compression | Zig only |
| Managed store (`scripts/managed_store.py`) | Preview: `init`, `status`, `plan` on new empty private roots; no real-workspace enrollment ([[managed-store-preview]]) |
| Park and restore lifecycle scripts | Scratch-only experiments on generated or pinned fixtures, not a cache eviction tool |

The measurements were taken on an Apple M3 Max under macOS; the Zig port was also checked on
aarch64 Linux ([[zig-port#Results]]). Open work is listed in the [roadmap](roadmap.md) and in
[[technical-decision-2026-12-03]].

## Relation to other projects

- The D2 research, its benches and the discarded alternatives came from
  [pyrlyn/tools#18](https://github.com/pyrlyn/tools/pull/18) and
  [pyrlyn/tools#17](https://github.com/pyrlyn/tools/pull/17).
- Nothing here depends on another pyrlyn repository at build time. The launcher can use the
  ZRust Cargo driver instead of Cargo when asked ([[zrust-integration]]). Some optional tests and
  reports run the unit cache under ZRust ([[lsp-cache-2026-12-15]]); they are skipped unless a
  ZRust binary is named.
- [Forge](https://github.com/0xtlt/forge) is an external reference the unit cache is compared
  with ([[forge-parity]]).
