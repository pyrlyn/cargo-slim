Host: Apple M3 Max, 16 CPUs, Darwin-27.0.0-arm64; jobs=8; load (10.35, 9.71, 11.5) → (15.93, 14.97, 13.73).
Toolchain: cargo 1.100.1 (3acc79c0c 2026-11-05); rustc 1.100.1 (20ddd0171 2026-11-25). Tokio 0dfdc6ac2002, lock 4293ba00e3ec, tests sync_mutex, sync_semaphore, sync_mpsc.
Harness commit 0d4b64837f5b; 3 repeats, order alternated. Medians (min–max).

### Time, CPU, memory

| Phase | Variant | Wall s | CPU s | Critical path s | Max process RSS MB | Peak group RSS MB |
|---|---|---|---|---|---|---|
| cold | stock | 7.35 (7.29–7.50) | 30.85 (29.79–31.10) | 6.92 (6.88–7.00) | 510 (510–511) | 1296 (1288–1333) |
| cold | slim | 7.28 (6.96–8.59) | 32.73 (32.15–35.17) | 6.85 (6.70–8.23) | 510 (509–511) | 1333 (1284–1378) |
| cold | slim-reloc | 7.85 (7.82–8.48) | 34.56 (34.48–35.22) | 7.70 (7.66–7.83) | 510 (510–510) | 1305 (1210–1344) |
| cold | forge | 6.43 (6.13–8.02) | 24.31 (23.72–26.22) | 5.95 (5.48–7.10) | 457 (457–457) | 1347 (1312–1444) |
| warm | stock | 0.28 (0.27–0.28) | 0.09 (0.09–0.09) | 0.00 (0.00–0.00) | 67 (66–67) | 2 (2–3) |
| warm | slim | 0.28 (0.28–0.28) | 0.09 (0.09–0.09) | 0.00 (0.00–0.00) | 67 (66–67) | 2 (2–3) |
| warm | slim-reloc | 0.28 (0.28–0.56) | 0.10 (0.09–0.10) | 0.00 (0.00–0.00) | 67 (67–67) | 3 (2–67) |
| warm | forge | 0.28 (0.28–0.29) | 0.14 (0.14–0.15) | 0.00 (0.00–0.00) | 67 (66–67) | 1 (1–2) |
| edit | stock | 1.70 (1.67–1.95) | 2.81 (2.81–2.85) | 1.52 (1.42–1.59) | 444 (444–444) | 560 (486–565) |
| edit | slim | 1.67 (1.67–1.67) | 2.80 (2.76–3.00) | 1.44 (1.36–1.45) | 444 (444–444) | 574 (564–577) |
| edit | slim-reloc | 2.23 (2.23–2.58) | 4.10 (3.91–4.19) | 2.05 (2.03–2.27) | 444 (444–444) | 527 (481–599) |
| edit | forge | 3.65 (3.62–4.21) | 5.17 (5.12–5.42) | 3.84 (3.74–3.91) | 473 (473–475) | 567 (556–572) |
| revert | stock | 1.95 (1.67–1.95) | 2.79 (2.76–2.88) | 1.51 (1.46–1.70) | 442 (442–442) | 565 (502–632) |
| revert | slim | 1.67 (1.66–1.68) | 2.72 (2.72–2.80) | 1.40 (1.40–1.44) | 442 (442–443) | 572 (572–578) |
| revert | slim-reloc | 0.56 (0.55–0.56) | 0.76 (0.72–0.80) | 0.32 (0.27–0.35) | 67 (66–67) | 74 (71–74) |
| revert | forge | 1.95 (1.94–2.22) | 3.06 (3.00–3.13) | 1.69 (1.59–1.80) | 463 (462–463) | 631 (605–632) |
| second-worktree | stock | 7.31 (7.30–9.34) | 31.31 (30.92–32.77) | 7.14 (7.05–8.99) | 510 (509–511) | 1326 (1311–1353) |
| second-worktree | slim | 5.83 (5.57–5.84) | 13.59 (13.53–13.62) | 5.35 (5.16–5.45) | 511 (509–511) | 712 (666–802) |
| second-worktree | slim-reloc | 1.23 (1.10–1.40) | 2.04 (2.03–2.21) | 0.73 (0.37–1.06) | 81 (81–81) | 164 (87–177) |
| second-worktree | forge | 1.11 (1.11–1.11) | 1.76 (1.74–1.86) | 0.70 (0.36–0.77) | 81 (81–81) | 196 (164–198) |

### Storage after each phase (MB, decimal)

| Phase | Variant | Checkout 1 target logical | Checkout 2 target logical | Store logical | All: logical | All: per-file allocated | All: clone-aware physical | Incremental (checkout 1) |
|---|---|---|---|---|---|---|---|---|
| cold | stock | 431.5 | 0.0 | 0.0 | 431.5 | 436.0 | 436.0 | 162.2 |
| cold | slim | 431.5 | 0.0 | 196.8 | 628.3 | 364.4 | 304.0 | 162.2 |
| cold | slim-reloc | 484.3 | 0.0 | 328.4 | 812.7 | 285.6 | 174.3 | 162.0 |
| cold | forge | 227.7 | 0.0 | 227.2 | 454.9 | 459.4 | 232.1 | 0.0 |
| warm | stock | 431.5 | 0.0 | 0.0 | 431.5 | 436.0 | 436.0 | 162.2 |
| warm | slim | 431.5 | 0.0 | 196.8 | 628.3 | 364.4 | 304.0 | 162.2 |
| warm | slim-reloc | 484.3 | 0.0 | 328.4 | 812.7 | 285.6 | 174.3 | 162.0 |
| warm | forge | 227.7 | 0.0 | 227.2 | 454.9 | 459.4 | 232.1 | 0.0 |
| edit | stock | 429.7 | 0.0 | 0.0 | 429.7 | 433.7 | 433.7 | 160.3 |
| edit | slim | 429.7 | 0.0 | 196.8 | 626.5 | 362.1 | 301.7 | 160.3 |
| edit | slim-reloc | 486.7 | 0.0 | 390.2 | 876.9 | 310.2 | 194.1 | 160.2 |
| edit | forge | 338.4 | 0.0 | 227.2 | 565.6 | 574.3 | 385.9 | 119.9 |
| revert | stock | 429.8 | 0.0 | 0.0 | 429.8 | 433.8 | 433.8 | 160.4 |
| revert | slim | 429.8 | 0.0 | 196.8 | 626.6 | 362.2 | 301.8 | 160.4 |
| revert | slim-reloc | 486.9 | 0.0 | 390.3 | 877.2 | 310.2 | 194.2 | 160.2 |
| revert | forge | 344.9 | 0.0 | 227.2 | 572.1 | 581.8 | 393.4 | 119.7 |
| second-worktree | stock | 429.8 | 431.5 | 0.0 | 861.3 | 869.3 | 869.3 | 160.4 |
| second-worktree | slim | 429.8 | 431.5 | 197.3 | 1058.6 | 664.2 | 543.3 | 160.4 |
| second-worktree | slim-reloc | 486.9 | 326.7 | 390.9 | 1204.4 | 418.8 | 201.5 | 160.2 |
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
