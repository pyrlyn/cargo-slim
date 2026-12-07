Host: Apple M3 Max, 16 CPUs, Darwin-27.0.0-arm64; jobs=8; load (12.09, 17.16, 15.06) → (12.03, 15.56, 15.18).
Toolchain: cargo 1.100.1 (3acc79c0c 2026-11-05); rustc 1.100.1 (20ddd0171 2026-11-25). Tokio 0dfdc6ac2002, lock 4293ba00e3ec, tests sync_mutex, sync_semaphore, sync_mpsc.
Harness commit 1b5261e981b5; 3 repeats, order alternated. Medians (min–max).

### Time, CPU, memory

| Phase | Variant | Wall s | CPU s | Critical path s | Max process RSS MB | Peak group RSS MB |
|---|---|---|---|---|---|---|
| cold | stock | 7.69 (6.78–8.47) | 30.16 (29.47–30.31) | 7.40 (6.55–7.96) | 511 (511–515) | 1261 (1246–1302) |
| cold | slim | 7.37 (7.33–7.37) | 32.60 (32.37–33.27) | 6.96 (6.87–7.08) | 510 (510–511) | 1333 (1325–1451) |
| cold | slim-reloc | 8.31 (8.02–8.55) | 36.21 (35.65–36.49) | 7.97 (7.90–8.22) | 513 (511–518) | 1359 (1250–1396) |
| cold | forge | 6.77 (6.46–7.09) | 23.59 (23.52–23.98) | 5.75 (5.64–6.14) | 458 (457–458) | 1267 (1146–1328) |
| warm | stock | 0.28 (0.27–0.29) | 0.09 (0.08–0.09) | 0.00 (0.00–0.00) | 67 (66–67) | 2 (1–2) |
| warm | slim | 0.28 (0.28–0.28) | 0.09 (0.09–0.10) | 0.00 (0.00–0.00) | 66 (66–66) | 2 (2–2) |
| warm | slim-reloc | 0.28 (0.28–0.56) | 0.09 (0.09–0.11) | 0.00 (0.00–0.00) | 67 (66–67) | 2 (2–67) |
| warm | forge | 0.28 (0.28–0.28) | 0.12 (0.12–0.12) | 0.00 (0.00–0.00) | 66 (66–67) | 2 (2–2) |
| edit | stock | 1.69 (1.68–2.26) | 2.90 (2.76–2.95) | 1.46 (1.40–1.81) | 444 (444–444) | 516 (497–568) |
| edit | slim | 1.70 (1.69–1.95) | 2.88 (2.87–2.90) | 1.52 (1.49–1.52) | 444 (444–444) | 503 (480–569) |
| edit | slim-reloc | 2.26 (1.99–3.93) | 3.02 (2.90–3.17) | 2.09 (1.86–3.54) | 444 (444–444) | 544 (510–556) |
| edit | forge | 3.66 (3.65–3.66) | 5.02 (4.91–5.07) | 3.82 (3.75–3.92) | 472 (472–475) | 614 (557–669) |
| revert | stock | 1.97 (1.70–2.00) | 2.79 (2.78–2.85) | 1.55 (1.39–1.63) | 442 (442–442) | 522 (501–595) |
| revert | slim | 1.70 (1.69–1.70) | 2.84 (2.83–2.87) | 1.49 (1.42–1.53) | 442 (442–442) | 572 (535–577) |
| revert | slim-reloc | 0.56 (0.56–0.57) | 0.76 (0.75–0.77) | 0.30 (0.29–0.30) | 67 (67–67) | 70 (68–72) |
| revert | forge | 2.24 (1.96–2.25) | 3.15 (3.04–3.16) | 1.74 (1.65–1.85) | 461 (461–461) | 627 (603–666) |
| second-worktree | stock | 7.17 (7.08–7.37) | 30.04 (29.95–30.28) | 6.85 (6.72–6.95) | 512 (509–512) | 1271 (1254–1343) |
| second-worktree | slim | 5.86 (5.65–5.90) | 13.66 (13.29–13.87) | 5.42 (5.38–5.50) | 509 (509–514) | 712 (706–712) |
| second-worktree | slim-reloc | 1.13 (1.11–1.14) | 2.02 (2.01–2.08) | 0.71 (0.63–0.83) | 81 (81–81) | 172 (167–189) |
| second-worktree | forge | 1.11 (1.11–1.12) | 1.75 (1.71–1.75) | 0.33 (0.30–0.83) | 81 (81–81) | 143 (138–176) |

### Storage after each phase (MB, decimal)

| Phase | Variant | Checkout 1 target logical | Checkout 2 target logical | Store logical | All: logical | All: per-file allocated | All: clone-aware physical | Incremental (checkout 1) |
|---|---|---|---|---|---|---|---|---|
| cold | stock | 431.5 | 0.0 | 0.0 | 431.5 | 435.5 | 435.5 | 162.2 |
| cold | slim | 431.5 | 0.0 | 196.8 | 628.3 | 362.2 | 302.6 | 162.2 |
| cold | slim-reloc | 484.3 | 0.0 | 328.4 | 812.7 | 275.8 | 167.5 | 162.0 |
| cold | forge | 227.7 | 0.0 | 227.2 | 454.9 | 459.4 | 232.1 | 0.0 |
| warm | stock | 431.5 | 0.0 | 0.0 | 431.5 | 435.5 | 435.5 | 162.2 |
| warm | slim | 431.5 | 0.0 | 196.8 | 628.3 | 362.2 | 302.6 | 162.2 |
| warm | slim-reloc | 484.3 | 0.0 | 328.4 | 812.7 | 275.8 | 167.5 | 162.0 |
| warm | forge | 227.7 | 0.0 | 227.2 | 454.9 | 459.4 | 232.1 | 0.0 |
| edit | stock | 429.7 | 0.0 | 0.0 | 429.7 | 433.7 | 433.7 | 160.3 |
| edit | slim | 429.7 | 0.0 | 196.8 | 626.5 | 360.5 | 300.8 | 160.3 |
| edit | slim-reloc | 472.0 | 0.0 | 328.4 | 800.5 | 366.9 | 277.4 | 160.2 |
| edit | forge | 338.4 | 0.0 | 227.2 | 565.6 | 573.7 | 385.2 | 119.9 |
| revert | stock | 429.8 | 0.0 | 0.0 | 429.8 | 433.8 | 433.8 | 160.4 |
| revert | slim | 429.8 | 0.0 | 196.8 | 626.6 | 360.5 | 300.9 | 160.4 |
| revert | slim-reloc | 486.9 | 0.0 | 328.5 | 815.4 | 339.6 | 230.1 | 160.2 |
| revert | forge | 344.9 | 0.0 | 227.2 | 572.1 | 581.8 | 393.4 | 119.7 |
| second-worktree | stock | 429.8 | 431.5 | 0.0 | 861.3 | 869.3 | 869.3 | 160.4 |
| second-worktree | slim | 429.8 | 431.5 | 197.3 | 1058.6 | 661.2 | 541.9 | 160.4 |
| second-worktree | slim-reloc | 486.9 | 326.7 | 329.1 | 1142.6 | 445.5 | 237.2 | 160.2 |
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
