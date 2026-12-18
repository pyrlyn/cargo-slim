---
title: "Stock Cargo vs Cargo Slim unit cache on pinned Tokio (2026-12-06)"
tags:
  - cargo-slim
  - research
---

# Stock Cargo vs Cargo Slim unit cache on pinned Tokio (2026-12-06)

Command (same host, inputs read only, scratch removed per variant):

```sh
python3 scripts/bench_cache.py --source-repo <tokio checkout> --registry <registry snapshot> \
  --toolchain 1.100.0 --repeats 5 --jobs 8 --scratch <dir> --output docs/stock-vs-slim-2026-12-06.json
python3 scripts/report_bench_cache.py docs/stock-vs-slim-2026-12-06.json
```

Raw runs: [stock-vs-slim-2026-12-06.json](stock-vs-slim-2026-12-06.json). Profile `test`, `debug=2`,
incremental on, `-p tokio --features full`, three sync test suites (149 tests).
The host was shared and heavily loaded (load average 17–24) and drifted
faster over the run: repeat 0 took 12–15 s per cold build, repeat 4 took
7–8 s. Absolute medians therefore mix load levels. The paired table compares
variants within the same repeat, where the order alternated.

## Paired comparison (slim ÷ stock, same repeat)

| Phase | Variant | Wall ratio per repeat | Median | Slim faster | CPU ratio (median) |
|---|---|---|---|---|---|
| cold | slim | 1.28, 1.02, 0.87, 1.19, 1.13 | 1.13 | 1/5 | 1.16 |
| cold | slim-copy | 1.23, 1.27, 0.76, 1.22, 1.04 | 1.22 | 1/5 | 1.20 |
| edit | slim | 1.00, 0.99, 0.81, 1.16, 0.99 | 1.00 | 3/5 | 1.06 |
| revert | slim | 1.15, 1.02, 0.86, 1.00, 1.02 | 1.02 | 1/5 | 1.07 |
| second checkout | slim | 0.78, 0.89, 0.64, 0.87, 0.88 | 0.87 | 5/5 | 0.56 |
| second checkout | slim-copy | 0.79, 0.83, 0.67, 0.96, 0.88 | 0.83 | 5/5 | 0.57 |

What this shows, and no more:

- **Second independent checkout:** 64 of 64 library units hit. Wall time is
  ~13% lower in every pair and descendant CPU is ~44% lower. Wall time drops
  far less than CPU because the critical path runs through units that are
  never cached: build scripts, the `tokio-macros` proc macro, incremental
  `tokio` and the test binaries.
- **Cold build with an empty store:** ~13% slower wall and ~16% more CPU. This
  is the cost of a Python wrapper process per rustc call (≈45 ms each) plus
  hashing, path scanning and fsynced store writes.
- **Edit/revert:** within noise. Workspace members pass straight to rustc,
  incrementally, exactly as stock.
- The clone/copy difference in wall time is within noise here. The large
  difference is in storage (below) and in restore cost alone
  ([[apfs-clone]]: 0.28 s vs 0.79 s).

## Storage (clone-aware, after the second checkout)

| Variant | Targets logical | Store logical | All logical | All per-file allocated | All physical (clone-aware) |
|---|---|---|---|---|---|
| stock | 430.0 + 431.6 | — | 861.6 | 869.9 | **869.9** |
| slim (APFS clone) | 430.0 + 431.6 | 197.6 | 1059.1 | 1068.9 | **677.8** |
| slim-copy (fallback) | 430.0 + 431.7 | 197.6 | 1059.2 | 1068.8 | **1068.8** |

- With clones, the store adds about 2 MB physical to one checkout
  (438.7 vs 436.6 MB). The second checkout adds 239 MB instead of 433 MB:
  −192 MB (−22%) overall. Per-file allocated bytes (`st_blocks`) cannot see
  this.
- The copy fallback costs +199 MB over stock. No saving is claimed without
  copy-on-write.
- **The 200 MB goal is not met by this work.** One active checkout is
  still 430 MB logical with full debug info and incremental (160 MB of it
  incremental state). The cache shares dependency bytes across checkouts; it
  does not shrink one checkout. Debug info and incremental were not reduced
  to get closer.

## Correctness (all 15 runs)

- Every dependency output (rlib, rmeta and objects; dep-info and proc-macro
  dylibs excluded because they name their checkout path by design) was
  byte-identical across checkouts, variants and repeats in every phase.
- 149 tests passed in every run.
- The debug maps of the three test binaries listed 985 objects in every
  variant, with 0 unresolved.
- `slim_store.py verify` passed for every slim store.
- Incremental bytes and sessions were the same as stock in every phase.

Host: Apple M3 Max, 16 CPUs, macOS-27.0.1-arm64-arm-64bit; jobs=8; load (23.54, 21.39, 18.72) → (17.24, 21.61, 20.82).
Toolchain: cargo 1.100.0 (3acc79c0c 2026-11-05); rustc 1.100.0 (0ef1bc386 2026-11-09). Tokio 0dfdc6ac2002, lock 4293ba00e3ec, tests sync_mutex, sync_semaphore, sync_mpsc.
Harness commit 526f2e0c70b9; 5 repeats, order alternated. Medians (min–max).

## Full tables: Time, CPU, memory

| Phase | Variant | Wall s | CPU s | Critical path s | Max process RSS MB | Peak group RSS MB |
|---|---|---|---|---|---|---|
| cold | stock | 10.06 (7.08–12.16) | 38.66 (31.27–42.71) | 9.76 (6.70–11.51) | 508 (503–511) | 1345 (1286–1478) |
| cold | slim | 8.74 (8.01–15.53) | 39.67 (36.49–49.48) | 8.36 (7.63–11.78) | 508 (506–511) | 1432 (1372–1608) |
| cold | slim-copy | 8.68 (7.41–14.93) | 38.34 (35.63–51.30) | 8.17 (7.22–14.11) | 509 (509–511) | 1447 (1360–1526) |
| warm | stock | 0.29 (0.29–0.30) | 0.10 (0.09–0.13) | 0.00 (0.00–0.00) | 67 (67–67) | 10 (7–15) |
| warm | slim | 0.28 (0.28–0.59) | 0.10 (0.09–0.15) | 0.00 (0.00–0.00) | 67 (67–67) | 7 (3–83) |
| warm | slim-copy | 0.29 (0.28–0.56) | 0.10 (0.09–0.12) | 0.00 (0.00–0.00) | 67 (67–67) | 7 (7–84) |
| edit | stock | 2.08 (1.70–2.66) | 3.27 (2.89–3.65) | 1.79 (1.41–2.31) | 443 (443–443) | 617 (569–625) |
| edit | slim | 1.96 (1.69–2.66) | 3.13 (3.05–3.82) | 1.51 (1.43–2.55) | 443 (443–443) | 541 (488–620) |
| edit | slim-copy | 1.98 (1.70–2.26) | 3.18 (3.16–3.42) | 1.61 (1.46–1.79) | 443 (443–444) | 546 (481–584) |
| revert | stock | 2.31 (1.68–2.33) | 3.24 (2.99–3.51) | 1.87 (1.34–1.99) | 442 (441–442) | 600 (584–639) |
| revert | slim | 1.98 (1.70–2.67) | 3.24 (3.14–3.94) | 1.58 (1.46–2.45) | 441 (441–442) | 523 (511–597) |
| revert | slim-copy | 1.72 (1.69–2.95) | 3.22 (3.12–3.92) | 1.78 (1.50–2.53) | 441 (441–442) | 537 (505–606) |
| second-worktree | stock | 9.74 (7.11–13.55) | 38.08 (31.12–44.18) | 9.35 (6.68–13.02) | 509 (503–511) | 1269 (1187–1425) |
| second-worktree | slim | 6.28 (6.20–10.62) | 17.64 (17.58–24.46) | 5.75 (5.59–9.79) | 510 (508–512) | 947 (820–978) |
| second-worktree | slim-copy | 6.86 (6.25–10.69) | 18.87 (17.57–25.25) | 6.31 (5.69–9.77) | 511 (508–513) | 825 (737–1005) |

## Full tables: Storage after each phase (MB, decimal)

| Phase | Variant | Checkout 1 target logical | Checkout 2 target logical | Store logical | All: logical | All: per-file allocated | All: clone-aware physical | Incremental (checkout 1) |
|---|---|---|---|---|---|---|---|---|
| cold | stock | 431.6 | 0.0 | 0.0 | 431.6 | 436.6 | 436.6 | 162.0 |
| cold | slim | 431.6 | 0.0 | 197.1 | 628.8 | 634.2 | 438.7 | 162.0 |
| cold | slim-copy | 431.7 | 0.0 | 197.1 | 628.8 | 634.6 | 634.6 | 162.0 |
| warm | stock | 431.6 | 0.0 | 0.0 | 431.6 | 436.6 | 436.6 | 162.0 |
| warm | slim | 431.6 | 0.0 | 197.1 | 628.8 | 634.2 | 438.7 | 162.0 |
| warm | slim-copy | 431.7 | 0.0 | 197.1 | 628.8 | 634.6 | 634.6 | 162.0 |
| edit | stock | 429.9 | 0.0 | 0.0 | 429.9 | 433.9 | 433.9 | 160.2 |
| edit | slim | 429.9 | 0.0 | 197.1 | 627.0 | 632.0 | 436.5 | 160.2 |
| edit | slim-copy | 429.9 | 0.0 | 197.1 | 627.0 | 632.0 | 632.0 | 160.2 |
| revert | stock | 430.0 | 0.0 | 0.0 | 430.0 | 434.0 | 434.0 | 160.2 |
| revert | slim | 430.0 | 0.0 | 197.1 | 627.1 | 632.1 | 436.6 | 160.2 |
| revert | slim-copy | 430.0 | 0.0 | 197.1 | 627.1 | 632.1 | 632.1 | 160.2 |
| second-worktree | stock | 430.0 | 431.6 | 0.0 | 861.6 | 869.9 | 869.9 | 160.2 |
| second-worktree | slim | 430.0 | 431.6 | 197.6 | 1059.1 | 1068.9 | 677.8 | 160.2 |
| second-worktree | slim-copy | 430.0 | 431.7 | 197.6 | 1059.2 | 1068.8 | 1068.8 | 160.2 |

## Full tables: Cache events (last repeat)

| Phase | Variant | Events |
|---|---|---|
| cold | slim | miss:no-entry 64, observe:proc-macro 4, pass:incremental 7, pass:linked-crate-type 9, pass:not-a-cargo-unit 3 |
| cold | slim-copy | miss:no-entry 64, observe:proc-macro 4, pass:incremental 7, pass:linked-crate-type 9, pass:not-a-cargo-unit 3 |
| edit | slim | pass:incremental 6 |
| edit | slim-copy | pass:incremental 6 |
| revert | slim | pass:incremental 6 |
| revert | slim-copy | pass:incremental 6 |
| second-worktree | slim | hit:match 64, observe:proc-macro 4, pass:incremental 7, pass:linked-crate-type 9, pass:not-a-cargo-unit 3 |
| second-worktree | slim-copy | hit:match 64, observe:proc-macro 4, pass:incremental 7, pass:linked-crate-type 9, pass:not-a-cargo-unit 3 |

## Full tables: Correctness

Dependency outputs identical across all variants and repeats: cold yes, edit yes, revert yes, second-worktree yes, warm yes.
- stock: tests passed [149]; checkouts identical [True]; debug map ['{"available": true, "binaries": 3, "objects": 985, "unresolved": 0}']
- slim: tests passed [149]; checkouts identical [True]; debug map ['{"available": true, "binaries": 3, "objects": 985, "unresolved": 0}']; store verify [True]
- slim-copy: tests passed [149]; checkouts identical [True]; debug map ['{"available": true, "binaries": 3, "objects": 985, "unresolved": 0}']; store verify [True]
