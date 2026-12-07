Host: Apple M3 Max, 16 CPUs, Darwin-27.0.0-arm64; jobs=8; load (13.06, 10.42, 9.5) → (9.98, 9.86, 9.53).
Toolchain: cargo 1.100.1 (3acc79c0c 2026-11-05); rustc 1.100.1 (20ddd0171 2026-11-25). Tokio 0dfdc6ac2002, lock 4293ba00e3ec, tests sync_mutex, sync_semaphore, sync_mpsc.
Harness commit 8e61436537f3; 3 repeats, order alternated. Medians (min–max).

### Time, CPU, memory

| Phase | Variant | Wall s | CPU s | Critical path s | Max process RSS MB | Peak group RSS MB |
|---|---|---|---|---|---|---|
| cold | stock | 7.01 (6.80–7.58) | 30.40 (29.86–30.74) | 6.67 (6.59–7.05) | 509 (508–512) | 1280 (1270–1412) |
| cold | slim | 6.73 (6.71–7.00) | 30.51 (29.89–30.96) | 6.46 (6.32–6.49) | 510 (509–510) | 1338 (1336–1351) |
| cold | slim-reloc | 6.96 (6.94–7.81) | 30.99 (30.86–31.82) | 6.70 (6.59–7.49) | 510 (509–511) | 1354 (1335–1389) |
| cold | forge | 6.44 (5.83–6.74) | 23.29 (23.03–23.96) | 5.60 (5.23–5.63) | 458 (458–459) | 1336 (1266–1343) |
| warm | stock | 0.28 (0.28–0.28) | 0.09 (0.08–0.09) | 0.00 (0.00–0.00) | 66 (66–67) | 2 (0–3) |
| warm | slim | 0.28 (0.28–0.28) | 0.09 (0.08–0.09) | 0.00 (0.00–0.00) | 66 (66–66) | 2 (2–2) |
| warm | slim-reloc | 0.28 (0.28–0.28) | 0.08 (0.08–0.09) | 0.00 (0.00–0.00) | 66 (66–66) | 2 (2–3) |
| warm | forge | 0.28 (0.27–0.28) | 0.12 (0.11–0.12) | 0.00 (0.00–0.00) | 66 (66–66) | 2 (2–2) |
| edit | stock | 1.67 (1.67–1.67) | 2.88 (2.78–2.92) | 1.48 (1.36–1.53) | 444 (444–444) | 573 (543–577) |
| edit | slim | 1.66 (1.65–1.67) | 2.77 (2.73–2.79) | 1.28 (1.24–1.42) | 444 (444–444) | 589 (566–595) |
| edit | slim-reloc | 1.66 (1.66–1.95) | 2.88 (2.82–2.93) | 1.39 (1.37–1.67) | 444 (444–444) | 566 (502–587) |
| edit | forge | 3.35 (3.32–3.62) | 5.01 (4.92–5.12) | 3.58 (3.45–3.73) | 474 (473–474) | 656 (572–670) |
| revert | stock | 1.67 (1.65–1.68) | 2.78 (2.75–2.86) | 1.38 (1.31–1.40) | 442 (442–442) | 547 (528–593) |
| revert | slim | 1.66 (1.66–1.67) | 2.82 (2.80–2.85) | 1.39 (1.31–1.41) | 442 (442–442) | 574 (543–579) |
| revert | slim-reloc | 0.56 (0.56–0.56) | 0.64 (0.62–0.67) | 0.25 (0.19–0.25) | 67 (66–67) | 74 (3–132) |
| revert | forge | 1.94 (1.66–1.95) | 3.01 (2.90–3.07) | 1.50 (1.50–1.59) | 462 (460–462) | 568 (530–578) |
| second-worktree | stock | 7.01 (6.42–7.26) | 29.83 (28.50–30.09) | 6.82 (6.24–7.01) | 509 (509–511) | 1223 (1213–1326) |
| second-worktree | slim | 5.29 (5.27–5.58) | 13.04 (12.93–13.68) | 4.89 (4.84–5.23) | 510 (510–511) | 756 (692–807) |
| second-worktree | slim-reloc | 1.11 (1.10–1.39) | 2.32 (2.18–2.34) | 0.69 (0.64–0.99) | 81 (81–81) | 144 (134–147) |
| second-worktree | forge | 1.10 (0.84–1.17) | 1.70 (1.69–1.72) | 0.68 (0.65–0.77) | 81 (81–81) | 183 (135–195) |

### Storage after each phase (MB, decimal)

| Phase | Variant | Checkout 1 target logical | Checkout 2 target logical | Store logical | All: logical | All: per-file allocated | All: clone-aware physical | Incremental (checkout 1) |
|---|---|---|---|---|---|---|---|---|
| cold | stock | 431.5 | 0.0 | 0.0 | 431.5 | 435.7 | 435.7 | 162.2 |
| cold | slim | 431.5 | 0.0 | 196.8 | 628.3 | 634.1 | 439.0 | 162.2 |
| cold | slim-reloc | 431.2 | 0.0 | 328.0 | 759.2 | 766.7 | 474.7 | 162.0 |
| cold | forge | 227.7 | 0.0 | 227.2 | 454.9 | 459.4 | 232.1 | 0.0 |
| warm | stock | 431.5 | 0.0 | 0.0 | 431.5 | 435.7 | 435.7 | 162.2 |
| warm | slim | 431.5 | 0.0 | 196.8 | 628.3 | 634.1 | 439.0 | 162.2 |
| warm | slim-reloc | 431.2 | 0.0 | 328.0 | 759.2 | 766.7 | 474.7 | 162.0 |
| warm | forge | 227.7 | 0.0 | 227.2 | 454.9 | 459.4 | 232.1 | 0.0 |
| edit | stock | 429.7 | 0.0 | 0.0 | 429.7 | 433.7 | 433.7 | 160.3 |
| edit | slim | 429.7 | 0.0 | 196.8 | 626.5 | 632.0 | 436.8 | 160.3 |
| edit | slim-reloc | 429.4 | 0.0 | 328.1 | 757.5 | 764.5 | 521.3 | 160.2 |
| edit | forge | 338.4 | 0.0 | 227.2 | 565.6 | 574.1 | 385.7 | 119.9 |
| revert | stock | 429.8 | 0.0 | 0.0 | 429.8 | 433.8 | 433.8 | 160.4 |
| revert | slim | 429.8 | 0.0 | 196.8 | 626.6 | 632.1 | 436.9 | 160.4 |
| revert | slim-reloc | 486.6 | 0.0 | 328.1 | 814.7 | 823.0 | 483.0 | 160.2 |
| revert | forge | 344.9 | 0.0 | 227.2 | 572.1 | 581.8 | 393.4 | 119.7 |
| second-worktree | stock | 429.8 | 431.5 | 0.0 | 861.3 | 870.1 | 870.1 | 160.4 |
| second-worktree | slim | 429.8 | 431.5 | 197.3 | 1058.6 | 1069.2 | 678.8 | 160.4 |
| second-worktree | slim-reloc | 486.6 | 326.3 | 328.7 | 1141.6 | 1153.9 | 521.9 | 160.2 |
| second-worktree | forge | 344.9 | 227.7 | 227.2 | 799.8 | 813.2 | 397.5 | 119.7 |

### Cache events (last repeat)

| Phase | Variant | Events |
|---|---|---|
| cold | slim | miss:no-entry 64, observe:proc-macro 4, pass:incremental 7, pass:linked-crate-type 9, pass:not-a-cargo-unit 3 |
| cold | slim-reloc | miss:no-entry 84, pass:not-a-cargo-unit 3 |
| edit | slim | pass:incremental 6 |
| edit | slim-reloc | miss:input-changed 1, miss:no-entry 5 |
| revert | slim | pass:incremental 6 |
| revert | slim-reloc | hit:match 6 |
| second-worktree | slim | hit:match 64, observe:proc-macro 4, pass:incremental 7, pass:linked-crate-type 9, pass:not-a-cargo-unit 3 |
| second-worktree | slim-reloc | hit:match 84, pass:not-a-cargo-unit 3 |

### Correctness

Dependency outputs identical across all variants and repeats: cold NO, edit NO, revert NO, second-worktree NO, warm NO.
- stock: tests passed [149]; checkouts identical [True]; debug map ['{"available": true, "binaries": 3, "line_info_binaries": 3, "objects": 974, "unresolved": 0}']
- slim: tests passed [149]; checkouts identical [True]; debug map ['{"available": true, "binaries": 3, "line_info_binaries": 3, "objects": 974, "unresolved": 0}']; store verify [True]
- slim-reloc: tests passed [149]; checkouts identical [False]; debug map ['{"available": true, "binaries": 3, "line_info_binaries": 3, "objects": 974, "unresolved": 0}']; store verify [True]
- forge: tests passed [149]; checkouts identical [False]; debug map ['{"available": true, "binaries": 3, "line_info_binaries": 0, "objects": 31, "unresolved": 0}']; store verify [True]
