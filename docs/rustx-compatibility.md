---
title: Rustx works with the standard Cargo Slim cache
tags:
  - cargo-slim
  - research
---

# Rustx works with the standard Cargo Slim cache

Rustx uses standard Cargo procedural macros and a build script for .rustx
source. Cargo remains responsible for rebuilding generated and workspace
code. Enable library cache with the ordinary Cargo Slim flags; no alternative
compiler or macro cache is required. This test does not enable --relocate.

Reproduce the opt-in probe using a trusted Rustx checkout containing commit
42e5d14803ecf7a6a2e2385e13327c89537e0257, with dependencies fetched first:

    python3 scripts/probe_rustx_cache.py /path/to/rustx

On Linux x86-64, using Rust and Cargo 1.99.1, all four stages passed: cold,
new empty target against the warm store, edit and revert. The generated
witness was 17, 17, 29 and 17, and the procedural-macro witness passed at every
stage. Six external crates hit on the warm build (unicode-ident, proc-macro2,
quote, syn, prettyplease and anyhow). No workspace/build-script cache hit was
accepted. This is a correctness and reuse result, not a speed benchmark.
