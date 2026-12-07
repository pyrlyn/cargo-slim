Host: Apple M3 Max, 16 CPUs, Darwin-27.0.0-arm64; jobs=8; load (18.97, 22.61, 18.69) → (16.11, 16.39, 16.8).
Toolchain: cargo 1.100.1 (3acc79c0c 2026-11-05); rustc 1.100.1 (20ddd0171 2026-11-25). Tokio 0dfdc6ac2002, lock 4293ba00e3ec, tests sync_mutex, sync_semaphore, sync_mpsc.
Harness commit 0232c5812cda; 3 repeats, order alternated. Medians (min–max).

### Time, CPU, memory

| Phase | Variant | Wall s | CPU s | Critical path s | Max process RSS MB | Peak group RSS MB |
|---|---|---|---|---|---|---|
| cold | stock | 7.73 (7.28–8.44) | 31.80 (30.70–32.66) | 7.27 (6.99–7.97) | 511 (510–515) | 1380 (1265–1434) |
| cold | slim | 7.58 (6.92–7.63) | 32.63 (31.60–33.61) | 7.25 (6.54–7.30) | 509 (508–510) | 1321 (1256–1433) |
| cold | slim-reloc | 8.14 (7.79–8.69) | 33.90 (33.88–34.24) | 7.77 (7.40–8.11) | 513 (509–517) | 1343 (1313–1393) |
| cold | forge | 6.94 (6.39–7.11) | 23.93 (23.34–25.60) | 5.88 (5.51–5.99) | 457 (457–457) | 1360 (1336–1486) |
| warm | stock | 0.28 (0.28–0.28) | 0.09 (0.09–0.10) | 0.00 (0.00–0.00) | 67 (66–67) | 2 (2–2) |
| warm | slim | 0.28 (0.28–0.28) | 0.09 (0.08–0.10) | 0.00 (0.00–0.00) | 67 (66–67) | 2 (2–3) |
| warm | slim-reloc | 0.28 (0.28–0.28) | 0.09 (0.08–0.09) | 0.00 (0.00–0.00) | 66 (66–67) | 2 (2–2) |
| warm | forge | 0.28 (0.27–0.28) | 0.13 (0.13–0.13) | 0.00 (0.00–0.00) | 67 (66–67) | 2 (2–2) |
| edit | stock | 1.68 (1.67–2.04) | 2.81 (2.71–2.92) | 1.44 (1.43–1.62) | 444 (444–444) | 544 (516–566) |
| edit | slim | 1.71 (1.66–1.74) | 2.83 (2.74–2.84) | 1.44 (1.32–1.51) | 444 (444–444) | 558 (550–570) |
| edit | slim-reloc | 1.95 (1.68–1.96) | 2.89 (2.84–2.93) | 1.66 (1.53–1.68) | 444 (444–444) | 549 (545–555) |
| edit | forge | 3.61 (3.60–3.95) | 5.04 (5.03–5.25) | 3.69 (3.19–4.01) | 473 (471–474) | 603 (590–630) |
| revert | stock | 1.67 (1.66–1.95) | 2.78 (2.78–2.79) | 1.41 (1.39–1.55) | 442 (442–442) | 522 (501–565) |
| revert | slim | 1.67 (1.67–1.96) | 2.75 (2.69–2.80) | 1.45 (1.39–1.59) | 442 (442–442) | 565 (532–574) |
| revert | slim-reloc | 0.56 (0.56–0.56) | 0.72 (0.71–0.76) | 0.28 (0.27–0.29) | 67 (67–67) | 95 (73–156) |
| revert | forge | 1.94 (1.66–2.50) | 3.10 (3.06–3.13) | 1.62 (1.51–2.08) | 461 (461–462) | 656 (617–691) |
| second-worktree | stock | 7.66 (7.23–7.88) | 31.07 (30.67–33.01) | 7.34 (6.77–7.74) | 510 (510–511) | 1280 (1270–1306) |
| second-worktree | slim | 5.73 (5.70–5.82) | 13.49 (13.40–13.75) | 5.39 (5.31–5.42) | 510 (509–523) | 718 (714–732) |
| second-worktree | slim-reloc | 1.11 (1.10–1.38) | 2.00 (1.99–2.02) | 0.62 (0.42–0.69) | 81 (81–81) | 176 (88–289) |
| second-worktree | forge | 1.11 (0.83–1.15) | 1.74 (1.72–1.83) | 0.37 (0.27–0.97) | 81 (81–81) | 141 (130–157) |

### Storage after each phase (MB, decimal)

| Phase | Variant | Checkout 1 target logical | Checkout 2 target logical | Store logical | All: logical | All: per-file allocated | All: clone-aware physical | Incremental (checkout 1) |
|---|---|---|---|---|---|---|---|---|
| cold | stock | 431.5 | 0.0 | 0.0 | 431.5 | 435.7 | 435.7 | 162.2 |
| cold | slim | 431.5 | 0.0 | 196.8 | 628.3 | 363.9 | 303.5 | 162.2 |
| cold | slim-reloc | 484.3 | 0.0 | 328.4 | 812.7 | 285.5 | 174.2 | 162.0 |
| cold | forge | 227.7 | 0.0 | 227.2 | 454.9 | 459.4 | 232.1 | 0.0 |
| warm | stock | 431.5 | 0.0 | 0.0 | 431.5 | 435.7 | 435.7 | 162.2 |
| warm | slim | 431.5 | 0.0 | 196.8 | 628.3 | 363.9 | 303.5 | 162.2 |
| warm | slim-reloc | 484.3 | 0.0 | 328.4 | 812.7 | 285.5 | 174.2 | 162.0 |
| warm | forge | 227.7 | 0.0 | 227.2 | 454.9 | 459.4 | 232.1 | 0.0 |
| edit | stock | 429.7 | 0.0 | 0.0 | 429.7 | 433.7 | 433.7 | 160.3 |
| edit | slim | 429.7 | 0.0 | 196.8 | 626.5 | 362.1 | 301.6 | 160.3 |
| edit | slim-reloc | 472.0 | 0.0 | 328.4 | 800.5 | 372.0 | 280.5 | 160.2 |
| edit | forge | 338.4 | 0.0 | 227.2 | 565.6 | 574.5 | 386.1 | 119.9 |
| revert | stock | 429.8 | 0.0 | 0.0 | 429.8 | 433.8 | 433.8 | 160.4 |
| revert | slim | 429.8 | 0.0 | 196.8 | 626.6 | 362.2 | 301.7 | 160.4 |
| revert | slim-reloc | 486.9 | 0.0 | 328.5 | 815.4 | 345.7 | 233.4 | 160.2 |
| revert | forge | 344.9 | 0.0 | 227.2 | 572.1 | 581.8 | 393.4 | 119.7 |
| second-worktree | stock | 429.8 | 431.5 | 0.0 | 861.3 | 870.3 | 870.3 | 160.4 |
| second-worktree | slim | 429.8 | 431.5 | 197.3 | 1058.6 | 664.2 | 543.4 | 160.4 |
| second-worktree | slim-reloc | 486.9 | 326.7 | 329.1 | 1142.6 | 454.3 | 240.8 | 160.2 |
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
