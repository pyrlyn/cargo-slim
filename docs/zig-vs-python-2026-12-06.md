---
title: "Zig wrapper vs Python wrapper on pinned Tokio (2026-12-06)"
tags:
  - cargo-slim
  - research
---

# Zig wrapper vs Python wrapper on pinned Tokio (2026-12-06)

Same inputs as [[stock-vs-slim-2026-12-06]]:
Tokio `0dfdc6ac`, bundled lockfile, a registry snapshot fetched with
`cargo fetch --locked`, toolchain 1.100.0, profile `test`, `debug=2`,
incremental on, `-p tokio --features full`, three sync test suites (149 tests).
`slim` is the Zig wrapper (`zig build -Drelease`, ReleaseSafe), `slim-py` the
Python wrapper on the same store format.

```sh
zig/zig-out/bin/cargo-slim-bench run --source-repo <tokio checkout> --registry <registry snapshot> \
  --toolchain 1.100.0 --repeats 3 --jobs 8 --variants stock,slim,slim-py \
  --python-wrapper scripts/slim_rustc.py --scratch <dir> --output docs/zig-vs-python-2026-12-06.json
zig/zig-out/bin/cargo-slim-bench report docs/zig-vs-python-2026-12-06.json
```

Raw runs: [zig-vs-python-2026-12-06.json](zig-vs-python-2026-12-06.json).

## Summary

- **Cold build overhead** (CPU, median): stock 31.05 s, Zig 32.59 s (+5.0%),
  Python 35.66 s (+14.8%). Wall: 7.23 s, 7.54 s (+4.3%), 8.09 s (+11.9%).
  The remaining Zig cost is hashing inputs and writing the store, not start-up.
- **Second worktree** (entries reused): stock 31.07 s CPU, Zig 14.75 s,
  Python 17.57 s; wall 7.26 s, 6.01 s, 6.16 s. Peak process-group RSS
  1264 MB, 691 MB, 789 MB.
- Storage, cache events and correctness are identical between the two
  wrappers: the same 64 hits, store `verify` clean, dependency outputs
  byte-identical across all variants, 149 tests pass, the debug map resolves.
- Three repeats on a loaded laptop (load average 6–12); the first `slim-py`
  cold run (10.38 s) is an outlier and medians are used throughout.

## Wrapper start-up

hyperfine 1.20.0, 200 runs (`/usr/bin/true`) and 40 runs (`rustc -vV`), same
host. Every rustc invocation in a build pays this once.

| Command | Mean ms | σ ms |
|---|---|---|
| `/usr/bin/true` | 2.0 | 1.4 |
| `cargo-slim-rustc /usr/bin/true` | 4.7 | 1.2 |
| `python3 scripts/slim_rustc.py /usr/bin/true` | 31.9 | 7.4 |
| `rustc -vV` | 28.0 | 3.1 |
| `cargo-slim-rustc rustc -vV` | 33.9 | 6.5 |
| `python3 scripts/slim_rustc.py rustc -vV` | 58.8 | 8.2 |

## Report

Host: Apple M3 Max, 16 CPUs, Darwin-27.0.0-arm64; jobs=8; load (6.46, 7.8, 8.44) → (12.16, 10.64, 9.58).
Toolchain: cargo 1.100.0 (3acc79c0c 2026-11-05); rustc 1.100.0 (0ef1bc386 2026-11-09). Tokio 0dfdc6ac2002, lock 4293ba00e3ec, tests sync_mutex, sync_semaphore, sync_mpsc.
Harness commit 121a6fc5b35d; 3 repeats, order alternated. Medians (min–max).

### Time, CPU, memory

| Phase | Variant | Wall s | CPU s | Critical path s | Max process RSS MB | Peak group RSS MB |
|---|---|---|---|---|---|---|
| cold | stock | 7.23 (7.00–7.31) | 31.05 (30.78–31.44) | 6.93 (6.84–7.03) | 509 (509–513) | 1294 (1241–1325) |
| cold | slim | 7.54 (6.99–7.56) | 32.59 (32.11–32.62) | 7.10 (6.89–7.11) | 511 (509–512) | 1286 (1246–1345) |
| cold | slim-py | 8.09 (7.81–10.38) | 35.66 (35.18–35.88) | 7.42 (7.35–8.58) | 509 (506–510) | 1412 (1359–1490) |
| warm | stock | 0.28 (0.28–0.28) | 0.09 (0.09–0.11) | 0.00 (0.00–0.00) | 67 (67–67) | 2 (0–3) |
| warm | slim | 0.28 (0.28–0.28) | 0.09 (0.09–0.09) | 0.00 (0.00–0.00) | 67 (67–67) | 2 (0–2) |
| warm | slim-py | 0.28 (0.28–0.28) | 0.09 (0.09–0.10) | 0.00 (0.00–0.00) | 67 (67–67) | 2 (2–3) |
| edit | stock | 1.95 (1.95–2.78) | 3.02 (3.00–3.19) | 1.64 (1.55–2.24) | 443 (443–443) | 566 (530–603) |
| edit | slim | 1.95 (1.66–1.97) | 3.06 (3.06–3.09) | 1.54 (1.49–1.59) | 443 (443–443) | 531 (501–556) |
| edit | slim-py | 1.68 (1.68–1.96) | 3.17 (3.17–3.21) | 1.55 (1.45–1.58) | 443 (443–443) | 504 (493–525) |
| revert | stock | 1.67 (1.67–1.67) | 3.03 (2.99–3.04) | 1.45 (1.44–1.48) | 441 (441–442) | 580 (559–590) |
| revert | slim | 1.97 (1.95–2.35) | 3.02 (3.02–3.11) | 1.58 (1.52–2.10) | 441 (441–442) | 566 (497–666) |
| revert | slim-py | 1.95 (1.67–1.95) | 3.21 (3.11–3.26) | 1.56 (1.44–1.57) | 441 (441–442) | 498 (494–509) |
| second-worktree | stock | 7.26 (6.98–7.30) | 31.07 (31.05–31.21) | 6.96 (6.80–6.97) | 510 (510–512) | 1264 (1256–1322) |
| second-worktree | slim | 6.01 (5.56–6.15) | 14.75 (14.62–14.82) | 5.63 (5.28–5.82) | 510 (507–510) | 691 (685–693) |
| second-worktree | slim-py | 6.16 (6.15–6.41) | 17.57 (17.46–17.71) | 5.70 (5.68–5.79) | 509 (508–509) | 789 (747–839) |

### Storage after each phase (MB, decimal)

| Phase | Variant | Checkout 1 target logical | Checkout 2 target logical | Store logical | All: logical | All: per-file allocated | All: clone-aware physical | Incremental (checkout 1) |
|---|---|---|---|---|---|---|---|---|
| cold | stock | 431.7 | 0.0 | 0.0 | 431.7 | 436.6 | 436.6 | 162.0 |
| cold | slim | 431.7 | 0.0 | 197.2 | 628.9 | 634.5 | 438.9 | 162.0 |
| cold | slim-py | 431.7 | 0.0 | 197.2 | 628.9 | 634.5 | 438.9 | 162.0 |
| warm | stock | 431.7 | 0.0 | 0.0 | 431.7 | 436.6 | 436.6 | 162.0 |
| warm | slim | 431.7 | 0.0 | 197.2 | 628.9 | 634.5 | 438.9 | 162.0 |
| warm | slim-py | 431.7 | 0.0 | 197.2 | 628.9 | 634.5 | 438.9 | 162.0 |
| edit | stock | 430.0 | 0.0 | 0.0 | 430.0 | 434.0 | 434.0 | 160.2 |
| edit | slim | 430.0 | 0.0 | 197.2 | 627.1 | 632.2 | 436.6 | 160.2 |
| edit | slim-py | 430.0 | 0.0 | 197.2 | 627.1 | 632.2 | 436.6 | 160.2 |
| revert | stock | 430.0 | 0.0 | 0.0 | 430.0 | 434.0 | 434.0 | 160.2 |
| revert | slim | 430.0 | 0.0 | 197.2 | 627.2 | 632.3 | 436.7 | 160.2 |
| revert | slim-py | 430.0 | 0.0 | 197.2 | 627.2 | 632.3 | 436.7 | 160.2 |
| second-worktree | stock | 430.0 | 431.7 | 0.0 | 861.8 | 870.0 | 870.0 | 160.2 |
| second-worktree | slim | 430.0 | 431.7 | 197.6 | 1059.4 | 1068.8 | 677.6 | 160.2 |
| second-worktree | slim-py | 430.0 | 431.7 | 197.6 | 1059.4 | 1069.3 | 678.2 | 160.2 |

### Cache events (last repeat)

| Phase | Variant | Events |
|---|---|---|
| cold | slim | miss:no-entry 64, observe:proc-macro 4, pass:incremental 7, pass:linked-crate-type 9, pass:not-a-cargo-unit 3 |
| cold | slim-py | miss:no-entry 64, observe:proc-macro 4, pass:incremental 7, pass:linked-crate-type 9, pass:not-a-cargo-unit 3 |
| edit | slim | pass:incremental 6 |
| edit | slim-py | pass:incremental 6 |
| revert | slim | pass:incremental 6 |
| revert | slim-py | pass:incremental 6 |
| second-worktree | slim | hit:match 64, observe:proc-macro 4, pass:incremental 7, pass:linked-crate-type 9, pass:not-a-cargo-unit 3 |
| second-worktree | slim-py | hit:match 64, observe:proc-macro 4, pass:incremental 7, pass:linked-crate-type 9, pass:not-a-cargo-unit 3 |

### Correctness

Dependency outputs identical across all variants and repeats: cold yes, edit yes, revert yes, second-worktree yes, warm yes.
- stock: tests passed [149]; checkouts identical [True]; debug map ['{"available": true, "binaries": 3, "objects": 985, "unresolved": 0}']
- slim: tests passed [149]; checkouts identical [True]; debug map ['{"available": true, "binaries": 3, "objects": 985, "unresolved": 0}']; store verify [True]
- slim-py: tests passed [149]; checkouts identical [True]; debug map ['{"available": true, "binaries": 3, "objects": 985, "unresolved": 0}']; store verify [True]
