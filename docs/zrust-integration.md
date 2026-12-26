---
title: Using ZRust with Cargo Slim
tags:
  - cargo-slim
  - guide
---

# Using ZRust with Cargo Slim

Use the opt-in ZRust driver on a platform it supports (currently native ZRust
Cargo on Apple Silicon). Install a ZRust build with Cargo prepare support,
then use the same arguments and debug policy when preparing and compiling:

    cargo-slim --zrust /path/to/zrust --cache local --store /path/to/owned-cache -- prepare --locked
    cargo-slim --zrust /path/to/zrust --cache local --store /path/to/owned-cache -- build --locked

The Python wrapper accepts the same ZRust flags. Cargo Slim gives ZRust a separate
cargo-slim-zrust directory below the normal or explicit CARGO_TARGET_DIR parent,
including optimized outputs. ZRust owns its deeper native namespace and all
prepared-set IDs, manifest checks, and sidecars. With --cache local its prepared
sets live in zrust-sets-v1 below the supplied Cargo Slim store (or the default
store). It can reuse them in an empty native namespace if ZRust validates a match.
Use --cache off to disable prepared sets without disabling ZRust's own build
behavior. An existing compiler wrapper is refused; no ordinary Cargo Slim unit
cache or relocator is stacked on top. Options after Cargo's -- still go to the test
or application. Set target roots through CARGO_TARGET_DIR, not a forwarded
--target-dir, --build-dir, or --config.

The stock Cargo Slim prune mode intentionally does not delete ZRust's prepared-set
store. Those sets use a distinct format and lifetime. Do not benchmark or prune a
shared user target with the integration smoke test.

## Verified pilot

On Apple Silicon, a minimal binary with the registry dependency itoa 1.0.19
was built with the pinned ZRust toolchain (nightly-2026-11-24). The ZRust driver
binary SHA-256 was 35311c0b105f44970e01e1082c97317d643a62bbef6b1ef1832e65cb35b33553.
Preparing from a new target kept one unit and 10 files; a second empty target
restored those 10 files in 33 ms and Cargo reported Fresh itoa, not Compiling
itoa. Both this binary and stock Rust printed answer=42. The same target parent
held distinct stock and ZRust outputs. The cold build reported 18 native units
and no LLVM activity in the backend audits. A warm build may replay diagnostic
audit lines: the Cargo Fresh report and absence of a compile step prove reuse
here, not a reused audit line. These are functional receipts from one fixture,
not a benchmark or an estimate of general build savings.
