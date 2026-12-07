Host: Apple M3 Max, 16 CPUs, Darwin-27.0.0-arm64; jobs=8; load (14.73, 15.54, 16.97) → (16.74, 16.6, 16.87).
Toolchain: cargo 1.100.1 (3acc79c0c 2026-11-05); rustc 1.100.1 (20ddd0171 2026-11-25). Tokio 0dfdc6ac2002, lock 4293ba00e3ec, tests sync_mutex, sync_semaphore, sync_mpsc.
Harness commit 7822aaef83d1; 3 repeats, order alternated. Medians (min–max).

### Time, CPU, memory

| Phase | Variant | Wall s | CPU s | Critical path s | Max process RSS MB | Peak group RSS MB |
|---|---|---|---|---|---|---|
| cold | stock | 9.90 (9.47–11.31) | 45.39 (42.75–51.49) | 9.57 (9.34–11.20) | 510 (509–515) | 1372 (1351–1426) |
| cold | slim | 10.35 (9.65–11.64) | 48.05 (45.69–51.90) | 9.95 (9.50–11.30) | 509 (508–510) | 1323 (1295–1415) |
| cold | slim-reloc | 11.13 (10.98–12.25) | 50.68 (49.58–52.41) | 10.88 (10.84–11.85) | 510 (509–510) | 1331 (1320–1377) |
| cold | forge | 9.75 (8.58–10.09) | 38.01 (35.05–38.29) | 9.11 (8.16–9.14) | 458 (457–458) | 1405 (1362–1513) |
| warm | stock | 0.18 (0.17–0.24) | 0.10 (0.10–0.12) | 0.00 (0.00–0.00) | 67 (67–67) | 2 (1–3) |
| warm | slim | 0.25 (0.19–0.27) | 0.14 (0.11–0.14) | 0.00 (0.00–0.00) | 67 (67–67) | 2 (2–2) |
| warm | slim-reloc | 0.19 (0.14–0.26) | 0.10 (0.10–0.13) | 0.00 (0.00–0.00) | 67 (66–67) | 2 (2–2) |
| warm | forge | 0.29 (0.22–0.47) | 0.18 (0.15–0.23) | 0.00 (0.00–0.00) | 67 (67–67) | 75 (3–81) |
| edit | stock | 1.78 (1.57–2.01) | 3.44 (3.16–3.46) | 1.64 (1.45–1.81) | 444 (444–444) | 583 (487–599) |
| edit | slim | 1.85 (1.75–2.61) | 3.46 (3.42–3.71) | 1.70 (1.61–2.46) | 444 (444–444) | 595 (495–608) |
| edit | slim-reloc | 2.26 (1.97–2.86) | 3.96 (3.67–4.53) | 2.10 (1.86–2.70) | 444 (444–444) | 576 (571–584) |
| edit | forge | 4.64 (3.54–4.82) | 6.86 (5.49–6.91) | 5.23 (3.79–5.28) | 473 (473–474) | 633 (590–648) |
| revert | stock | 1.79 (1.64–2.17) | 3.36 (3.26–3.73) | 1.63 (1.52–2.03) | 442 (442–442) | 557 (554–562) |
| revert | slim | 1.72 (1.70–1.91) | 3.39 (3.26–3.40) | 1.59 (1.55–1.71) | 442 (442–442) | 497 (484–601) |
| revert | slim-reloc | 0.48 (0.34–0.60) | 0.55 (0.53–0.74) | 0.27 (0.21–0.29) | 67 (67–67) | 105 (72–189) |
| revert | forge | 2.16 (2.05–2.95) | 3.93 (3.82–4.38) | 1.92 (1.90–2.67) | 461 (461–461) | 619 (599–667) |
| second-worktree | stock | 10.08 (9.63–10.36) | 46.53 (45.72–47.96) | 10.01 (9.57–10.24) | 511 (511–511) | 1343 (1314–1408) |
| second-worktree | slim | 7.14 (6.44–8.00) | 18.95 (17.99–20.32) | 6.82 (6.19–7.63) | 513 (511–515) | 720 (710–734) |
| second-worktree | slim-reloc | 1.28 (1.18–1.48) | 2.38 (2.24–2.78) | 0.92 (0.86–0.97) | 81 (81–81) | 163 (79–268) |
| second-worktree | forge | 1.21 (1.10–1.29) | 2.49 (2.46–2.58) | 1.00 (0.86–1.04) | 81 (81–81) | 168 (150–225) |

### Storage after each phase (MB, decimal)

| Phase | Variant | Checkout 1 target logical | Checkout 2 target logical | Store logical | All: logical | All: per-file allocated | All: clone-aware physical | Incremental (checkout 1) |
|---|---|---|---|---|---|---|---|---|
| cold | stock | 431.5 | 0.0 | 0.0 | 431.5 | 436.3 | 436.3 | 162.2 |
| cold | slim | 397.0 | 0.0 | 162.3 | 559.3 | 346.3 | 295.3 | 162.2 |
| cold | slim-reloc | 426.0 | 0.0 | 267.3 | 693.2 | 300.0 | 216.6 | 162.0 |
| cold | forge | 227.7 | 0.0 | 227.2 | 454.9 | 459.4 | 232.1 | 0.0 |
| warm | stock | 431.5 | 0.0 | 0.0 | 431.5 | 436.3 | 436.3 | 162.2 |
| warm | slim | 397.0 | 0.0 | 162.3 | 559.3 | 346.3 | 295.3 | 162.2 |
| warm | slim-reloc | 426.0 | 0.0 | 267.3 | 693.2 | 300.0 | 216.6 | 162.0 |
| warm | forge | 227.7 | 0.0 | 227.2 | 454.9 | 459.4 | 232.1 | 0.0 |
| edit | stock | 429.7 | 0.0 | 0.0 | 429.7 | 433.7 | 433.7 | 160.3 |
| edit | slim | 395.3 | 0.0 | 162.3 | 557.6 | 343.0 | 292.0 | 160.3 |
| edit | slim-reloc | 425.7 | 0.0 | 329.0 | 754.7 | 319.7 | 234.5 | 160.2 |
| edit | forge | 338.4 | 0.0 | 227.2 | 565.6 | 573.8 | 385.4 | 119.9 |
| revert | stock | 429.8 | 0.0 | 0.0 | 429.8 | 433.8 | 433.8 | 160.4 |
| revert | slim | 395.4 | 0.0 | 162.3 | 557.6 | 343.1 | 292.1 | 160.4 |
| revert | slim-reloc | 425.9 | 0.0 | 329.0 | 754.9 | 319.8 | 234.6 | 160.2 |
| revert | forge | 344.9 | 0.0 | 227.2 | 572.1 | 582.8 | 394.3 | 119.7 |
| second-worktree | stock | 429.8 | 431.5 | 0.0 | 861.3 | 870.5 | 870.5 | 160.4 |
| second-worktree | slim | 395.4 | 397.0 | 162.8 | 955.1 | 635.6 | 533.5 | 160.4 |
| second-worktree | slim-reloc | 425.9 | 265.7 | 329.6 | 1021.2 | 408.2 | 241.9 | 160.2 |
| second-worktree | forge | 344.9 | 227.7 | 227.2 | 799.8 | 814.2 | 398.4 | 119.7 |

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
