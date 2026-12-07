Host: Apple M3 Max, 16 CPUs, Darwin-27.0.0-arm64; jobs=8; load (8.76, 7.54, 6.28) → (10.93, 10.04, 7.97).
Toolchain: cargo 1.100.1 (3acc79c0c 2026-11-05); rustc 1.100.1 (20ddd0171 2026-11-25). Tokio 0dfdc6ac2002, lock 4293ba00e3ec, tests sync_mutex, sync_semaphore, sync_mpsc.
Harness commit ef59c9b35e84; 3 repeats, order alternated. Medians (min–max).

### Time, CPU, memory

| Phase | Variant | Wall s | CPU s | Critical path s | Max process RSS MB | Peak group RSS MB |
|---|---|---|---|---|---|---|
| cold | stock | 6.69 (6.67–7.00) | 29.36 (29.12–29.64) | 6.39 (6.29–6.73) | 509 (509–510) | 1308 (1263–1382) |
| cold | slim | 6.94 (6.65–7.11) | 30.90 (30.08–32.22) | 6.63 (6.48–6.91) | 510 (510–511) | 1306 (1280–1354) |
| cold | slim-reloc | 7.21 (6.97–7.25) | 31.02 (30.31–31.76) | 6.82 (6.64–6.88) | 512 (509–514) | 1325 (1274–1517) |
| cold | forge | 6.12 (6.11–10.61) | 23.27 (22.73–27.67) | 5.33 (4.89–5.34) | 457 (457–458) | 1304 (1278–1412) |
| warm | stock | 0.28 (0.27–0.28) | 0.08 (0.08–0.08) | 0.00 (0.00–0.00) | 66 (66–67) | 2 (0–2) |
| warm | slim | 0.28 (0.28–0.55) | 0.09 (0.09–0.10) | 0.00 (0.00–0.00) | 66 (66–67) | 2 (2–3) |
| warm | slim-reloc | 0.28 (0.27–0.28) | 0.08 (0.08–0.09) | 0.00 (0.00–0.00) | 67 (66–67) | 2 (2–2) |
| warm | forge | 0.28 (0.28–0.28) | 0.12 (0.11–0.13) | 0.00 (0.00–0.00) | 66 (66–67) | 2 (2–2) |
| edit | stock | 1.67 (1.67–1.68) | 2.75 (2.74–2.81) | 1.44 (1.35–1.45) | 444 (444–444) | 567 (565–584) |
| edit | slim | 1.69 (1.67–2.21) | 2.77 (2.76–2.86) | 1.37 (1.33–1.93) | 444 (444–444) | 577 (521–583) |
| edit | slim-reloc | 1.67 (1.65–1.68) | 2.85 (2.80–2.91) | 1.45 (1.36–1.52) | 444 (444–444) | 579 (554–602) |
| edit | forge | 3.33 (3.32–3.33) | 4.98 (4.91–5.01) | 3.52 (3.07–3.71) | 472 (472–473) | 660 (584–682) |
| revert | stock | 1.67 (1.66–1.98) | 2.77 (2.65–2.87) | 1.32 (1.31–1.82) | 442 (442–442) | 538 (536–561) |
| revert | slim | 1.66 (1.66–1.67) | 2.77 (2.74–2.79) | 1.34 (1.29–1.35) | 442 (442–442) | 566 (551–580) |
| revert | slim-reloc | 0.56 (0.55–0.56) | 0.70 (0.67–0.74) | 0.28 (0.27–0.30) | 67 (67–67) | 129 (69–136) |
| revert | forge | 1.94 (1.67–1.98) | 3.02 (2.98–3.02) | 1.55 (1.51–1.63) | 461 (461–461) | 610 (603–653) |
| second-worktree | stock | 6.96 (6.71–7.03) | 29.78 (29.72–30.26) | 6.79 (6.55–6.80) | 512 (510–512) | 1295 (1292–1325) |
| second-worktree | slim | 5.58 (5.54–5.59) | 13.13 (13.02–13.32) | 5.18 (5.06–5.27) | 512 (510–512) | 694 (690–697) |
| second-worktree | slim-reloc | 1.10 (0.83–1.11) | 2.05 (1.94–2.12) | 0.54 (0.49–0.76) | 81 (81–81) | 143 (105–148) |
| second-worktree | forge | 1.13 (1.12–3.40) | 1.73 (1.62–1.90) | 0.71 (0.69–2.97) | 81 (81–81) | 151 (144–172) |

### Storage after each phase (MB, decimal)

| Phase | Variant | Checkout 1 target logical | Checkout 2 target logical | Store logical | All: logical | All: per-file allocated | All: clone-aware physical | Incremental (checkout 1) |
|---|---|---|---|---|---|---|---|---|
| cold | stock | 431.5 | 0.0 | 0.0 | 431.5 | 435.7 | 435.7 | 162.2 |
| cold | slim | 431.5 | 0.0 | 196.8 | 628.3 | 633.9 | 438.7 | 162.2 |
| cold | slim-reloc | 431.2 | 0.0 | 328.4 | 759.6 | 767.4 | 475.4 | 162.0 |
| cold | forge | 227.7 | 0.0 | 227.2 | 454.9 | 459.4 | 232.1 | 0.0 |
| warm | stock | 431.5 | 0.0 | 0.0 | 431.5 | 435.7 | 435.7 | 162.2 |
| warm | slim | 431.5 | 0.0 | 196.8 | 628.3 | 633.9 | 438.7 | 162.2 |
| warm | slim-reloc | 431.2 | 0.0 | 328.4 | 759.6 | 767.4 | 475.4 | 162.0 |
| warm | forge | 227.7 | 0.0 | 227.2 | 454.9 | 459.4 | 232.1 | 0.0 |
| edit | stock | 429.7 | 0.0 | 0.0 | 429.7 | 433.7 | 433.7 | 160.3 |
| edit | slim | 429.7 | 0.0 | 196.8 | 626.5 | 632.0 | 436.9 | 160.3 |
| edit | slim-reloc | 429.4 | 0.0 | 328.4 | 757.9 | 764.9 | 521.7 | 160.2 |
| edit | forge | 338.4 | 0.0 | 227.2 | 565.6 | 574.5 | 386.1 | 119.9 |
| revert | stock | 429.8 | 0.0 | 0.0 | 429.8 | 433.8 | 433.8 | 160.4 |
| revert | slim | 429.8 | 0.0 | 196.8 | 626.6 | 632.1 | 436.9 | 160.4 |
| revert | slim-reloc | 486.9 | 0.0 | 328.5 | 815.4 | 826.7 | 486.8 | 160.2 |
| revert | forge | 344.9 | 0.0 | 227.2 | 572.1 | 581.8 | 393.4 | 119.7 |
| second-worktree | stock | 429.8 | 431.5 | 0.0 | 861.3 | 870.2 | 870.2 | 160.4 |
| second-worktree | slim | 429.8 | 431.5 | 197.3 | 1058.6 | 1068.6 | 678.2 | 160.4 |
| second-worktree | slim-reloc | 486.9 | 326.7 | 329.1 | 1142.6 | 1161.1 | 506.2 | 160.2 |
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
