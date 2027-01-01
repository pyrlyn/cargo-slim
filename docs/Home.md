---
title: Cargo Slim documentation
tags:
  - cargo-slim
  - moc
---

# Cargo Slim documentation

Map of the vault. Root files: [README](../README.md), [roadmap](roadmap.md),
[LICENSE](../LICENSE).

## Start here

- [[Status|Installation and release status]]: availability of the source and the two wrapper paths.
- [[Overview]]: what the project is and what works today
- [[Architecture]]: the two tracks, the unit cache and the store
- [[Modules]]: every script, Zig source file, patch and test suite
- [[Build]]: toolchains, building, tests and CI
- [[Usage]]: commands, flags and environment variables
- [[roadmap#Remaining work as of 2026-12-31|Remaining work]]: what is still open, by priority

## Design notes

- [[unit-cache]]: cross-checkout unit cache, keys, store layout, safety
- [[apfs-clone]]: copy-on-write materialization and the copy fallback
- [[cache-diagnostics]]: store statistics, verification, explain, timings, prune, benchmark
- [[zig-port]]: native port of the tooling, decisions and limits
- [[forge-parity]]: relocatable mode, C object cache and the comparison with Forge
- [[zrust-integration]]: optional ZRust driver and its separate prepared sets
- [[managed-store-preview]]: managed-store interface preview and safety contract
- [[technical-decision-2026-12-03]]: decision record and backlog for the stock Cargo track

## Measured reports

Unit cache:

- [[stock-vs-slim-2026-12-06]]: stock Cargo versus the unit cache on pinned Tokio
- [[zig-vs-python-2026-12-06]]: Zig wrapper versus Python wrapper
- [[forge-vs-slim-2026-12-07]]: generated benchmark tables for the Forge comparison
- [[lsp-cache-2026-12-15]]: rust-analyzer with and without the unit cache
- [[test-binary-growth-2026-12-16]]: target growth of one test binary under D2 and stock
- [[rustx-compatibility]]: the unit cache under Rustx macros and build scripts

Stock Cargo baselines:

- [[stock-microfixture-2026-12-03]]
- [[stock-profile-sweep-2026-12-03]]
- [[stock-tokio-subset-2026-12-03]]
- [[stock-tokio-dynamic-2026-12-03]]
- [[incremental-probe-2026-12-03]]
- [[artifact-inventory-2026-12-03]]

Archive, park and restore:

- [[stock-session-archive-2026-12-03]]
- [[stock-tokio-archive-2026-12-03]]
- [[stock-tokio-owned-lifecycle-2026-12-03]]
- [[stock-tokio-matched-restore-2026-12-03]]
- [[restore-phases-2026-12-03]]
- [[scratch-lifecycle-2026-12-03]]
- [[scratch-restart-2026-12-03]]

Managed fixture gates:

- [[managed-fixture-execution-2026-12-03]]
- [[managed-fixture-lifecycle-2026-12-03]]
- [[managed-cargo-orphan-2026-12-03]]
- [[managed-fixture-store-2026-12-03]]

The `*.json` files beside the reports in [docs/](.) are the raw results they were written from.

## Review notes

- [[2026-12-27-review-notes]]: findings of the Dec 27 review that are not bugs
