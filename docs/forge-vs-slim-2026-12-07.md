Host: Apple M3 Max, 16 CPUs, Darwin-27.0.0-arm64; jobs=8; load (8.52, 11.06, 19.6) → (17.45, 16.31, 19.27).
Toolchain: cargo 1.100.1 (3acc79c0c 2026-11-05); rustc 1.100.1 (20ddd0171 2026-11-25). Tokio 0dfdc6ac2002, lock 4293ba00e3ec, tests sync_mutex, sync_semaphore, sync_mpsc.
Harness commit 13b47a9dad9e; 3 repeats, order alternated. Medians (min–max).

### Time, CPU, memory

| Phase | Variant | Wall s | CPU s | Critical path s | Max process RSS MB | Peak group RSS MB |
|---|---|---|---|---|---|---|
| cold | stock | 7.27 (7.06–7.38) | 30.80 (30.77–31.08) | 7.07 (6.90–7.21) | 512 (508–512) | 1296 (1267–1303) |
| cold | slim | 7.55 (7.43–12.87) | 33.57 (32.33–36.60) | 7.41 (7.25–13.03) | 507 (489–510) | 1321 (1296–1517) |
| cold | slim-reloc | 8.32 (8.08–8.64) | 36.06 (34.47–36.99) | 8.16 (7.92–8.52) | 510 (510–513) | 1432 (1340–1437) |
| cold | forge | 6.87 (6.72–7.53) | 26.10 (24.36–27.05) | 6.25 (6.19–7.33) | 458 (458–466) | 1414 (1365–1422) |
| warm | stock | 0.12 (0.12–0.18) | 0.10 (0.09–0.10) | 0.00 (0.00–0.00) | 67 (66–67) | 2 (2–2) |
| warm | slim | 0.18 (0.14–0.64) | 0.09 (0.09–0.14) | 0.00 (0.00–0.00) | 67 (67–67) | 2 (0–68) |
| warm | slim-reloc | 0.17 (0.12–0.21) | 0.10 (0.09–0.10) | 0.00 (0.00–0.00) | 67 (66–67) | 2 (0–2) |
| warm | forge | 0.19 (0.17–0.23) | 0.13 (0.13–0.14) | 0.00 (0.00–0.00) | 67 (67–67) | 2 (2–3) |
| edit | stock | 1.66 (1.59–1.71) | 2.81 (2.75–2.92) | 1.48 (1.42–1.54) | 444 (444–444) | 543 (493–543) |
| edit | slim | 1.55 (1.49–1.80) | 2.77 (2.71–2.78) | 1.44 (1.36–1.62) | 444 (443–444) | 565 (551–565) |
| edit | slim-reloc | 2.15 (1.95–2.25) | 3.93 (3.86–3.94) | 2.05 (1.83–2.12) | 444 (444–444) | 552 (547–597) |
| edit | forge | 3.69 (3.59–3.84) | 5.27 (5.19–5.30) | 3.95 (3.75–4.17) | 472 (471–475) | 598 (569–622) |
| revert | stock | 1.60 (1.53–1.74) | 2.83 (2.75–2.83) | 1.44 (1.41–1.55) | 442 (442–443) | 522 (499–610) |
| revert | slim | 1.64 (1.50–1.72) | 2.79 (2.75–2.83) | 1.49 (1.38–1.55) | 442 (442–443) | 545 (541–564) |
| revert | slim-reloc | 0.38 (0.37–0.47) | 0.49 (0.48–0.51) | 0.26 (0.21–0.26) | 67 (67–67) | 180 (73–181) |
| revert | forge | 1.98 (1.91–2.02) | 3.07 (3.00–3.11) | 1.75 (1.69–1.76) | 461 (461–461) | 667 (594–694) |
| second-worktree | stock | 7.33 (7.03–7.46) | 30.76 (30.74–30.81) | 7.12 (6.80–7.24) | 509 (509–509) | 1314 (1268–1439) |
| second-worktree | slim | 5.97 (5.86–6.13) | 13.86 (13.56–14.52) | 5.65 (5.58–5.81) | 510 (510–511) | 719 (685–804) |
| second-worktree | slim-reloc | 0.96 (0.93–1.44) | 1.85 (1.80–1.87) | 0.67 (0.36–1.12) | 81 (81–81) | 150 (116–181) |
| second-worktree | forge | 1.03 (1.01–1.05) | 1.80 (1.78–1.84) | 0.75 (0.33–0.85) | 81 (81–81) | 158 (125–159) |

### Storage after each phase (MB, decimal)

| Phase | Variant | Checkout 1 target logical | Checkout 2 target logical | Store logical | All: logical | All: per-file allocated | All: clone-aware physical | Incremental (checkout 1) |
|---|---|---|---|---|---|---|---|---|
| cold | stock | 431.5 | 0.0 | 0.0 | 431.5 | 435.7 | 435.7 | 162.2 |
| cold | slim | 397.0 | 0.0 | 162.3 | 559.3 | 345.2 | 294.2 | 162.2 |
| cold | slim-reloc | 426.0 | 0.0 | 267.3 | 693.2 | 248.0 | 164.6 | 162.0 |
| cold | forge | 227.7 | 0.0 | 227.2 | 454.9 | 459.4 | 232.1 | 0.0 |
| warm | stock | 431.5 | 0.0 | 0.0 | 431.5 | 435.7 | 435.7 | 162.2 |
| warm | slim | 397.0 | 0.0 | 162.3 | 559.3 | 345.2 | 294.2 | 162.2 |
| warm | slim-reloc | 426.0 | 0.0 | 267.3 | 693.2 | 248.0 | 164.6 | 162.0 |
| warm | forge | 227.7 | 0.0 | 227.2 | 454.9 | 459.4 | 232.1 | 0.0 |
| edit | stock | 429.7 | 0.0 | 0.0 | 429.7 | 433.7 | 433.7 | 160.3 |
| edit | slim | 395.3 | 0.0 | 162.3 | 557.6 | 343.1 | 292.0 | 160.3 |
| edit | slim-reloc | 425.7 | 0.0 | 329.0 | 754.7 | 269.4 | 184.2 | 160.2 |
| edit | forge | 338.4 | 0.0 | 227.2 | 565.6 | 573.9 | 385.5 | 119.9 |
| revert | stock | 429.8 | 0.0 | 0.0 | 429.8 | 433.8 | 433.8 | 160.4 |
| revert | slim | 395.3 | 0.0 | 162.3 | 557.6 | 343.1 | 292.1 | 160.4 |
| revert | slim-reloc | 425.9 | 0.0 | 329.0 | 754.9 | 269.5 | 184.3 | 160.2 |
| revert | forge | 344.9 | 0.0 | 227.2 | 572.1 | 581.8 | 393.4 | 119.7 |
| second-worktree | stock | 429.8 | 431.5 | 0.0 | 861.3 | 869.9 | 869.9 | 160.4 |
| second-worktree | slim | 395.3 | 397.0 | 162.8 | 955.1 | 636.5 | 534.4 | 160.4 |
| second-worktree | slim-reloc | 425.9 | 265.7 | 329.6 | 1021.2 | 357.9 | 191.6 | 160.2 |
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
