---
title: "Stock Cargo microfixture baseline — 2026-12-03"
tags:
  - cargo-slim
  - research
---

# Stock Cargo microfixture baseline — 2026-12-03

This is the first independent **stock Rust/Cargo** measurement, not a
reconstruction of the ZRust Tokio results and not a large-workload claim.

## Reproduce

Use an already installed Rust toolchain with no package downloads:

```sh
python3 scripts/bench_stock.py --toolchain 1.100.0 --repeats 3 --functions 64
```

The [raw report](stock-microfixture-2026-12-03.json) includes all 48 runs,
individual timings, allocation, checksums and Cargo freshness counts.
The script generates a new two-member workspace for every variant/repeat:
a library with 64 non-inlined integer transformations, and a binary that
prints their combined checksum. No registry dependencies. Isolated Cargo
home, source and target per sample. The library's one constant is edited
from 3 to 5, then the file is restored to its exact original bytes. Each
build executes the generated binary and verifies its expected checksum.
Cargo's JSON artifact records must show both fixture targets, with no
compiled units on the warm phase and compilation on the other phases.
The fixture explicitly sets development `incremental=true`, `debug=2`;
`inherit` should therefore match `full` (an important control).

- Stock Cargo 1.100.0 (3acc79c0c), rustc 1.100.0 (0ef1bc386),
  LLVM 23.1.5, aarch64-apple-darwin.
- Apple Silicon macOS, Darwin 27.0.0, 16 logical CPUs. One Cargo job,
  offline/locked, fresh generated lockfile per variant, run at nice 15.
- Three repeats, mode order rotated; four consecutive phases per sample.
- Load averages at start: 6.90 / 11.98 / 13.71; end: 5.51 / 11.24 / 13.39.
  Other activity was present; sub-second differences may be noise.
- Wall time includes invocation of the Python debug wrapper and Cargo,
  but not the subsequent executable verification or storage inventory.
  No CPU/RSS or peak-disk measurement is claimed in this slice.
- Storage is the hardlink-aware sum of logical/allocated bytes of regular
  files in the target after each phase. APFS clones may still be
  double-counted by allocated blocks. There is no persistent auxiliary
  store in this benchmark.

## Timing

Median wall seconds, with per-cell min–max in the raw report:

| Mode | Clean | Warm | Edit | Revert |
| --- | ---: | ---: | ---: | ---: |
| inherit | 0.352 | 0.088 | 0.247 | 0.283 |
| full | 0.331 | 0.089 | 0.269 | 0.258 |
| off | 0.375 | 0.082 | 0.243 | 0.259 |
| line-tables-only | 0.355 | 0.094 | 0.268 | 0.273 |

The first inherited clean run took 1.259 s, versus two at about 0.35 s;
do not interpret the difference between debug modes as an established
speedup. In all 48 runs, the output checksum matched. All 12 warm builds
had zero compiled units, and every clean, edit and exact revert compiled
both units (stock Cargo, no D2 or external compiler cache enabled).
The warm phase is therefore a valid no-op control; stock Cargo did not
skip recompilation on exact source revert.

## Storage

Median logical MB (decimal):

| Mode | Clean | Warm | Edit | Revert |
| --- | ---: | ---: | ---: | ---: |
| inherit | 1.680 | 1.680 | 1.729 | 1.765 |
| full | 1.680 | 1.680 | 1.729 | 1.765 |
| off | 1.519 | 1.519 | 1.533 | 1.533 |
| line-tables-only | 1.602 | 1.602 | 1.642 | 1.668 |

Median revert state, including live incremental cache:

| Mode | Logical bytes | Allocated bytes | Incremental .bin bytes |
| --- | ---: | ---: | ---: |
| inherit | 1,765,195 | 1,867,776 | 507,391 |
| full | 1,765,195 | 1,867,776 | 507,391 |
| off | 1,532,753 | 1,642,496 | 499,439 |
| line-tables-only | 1,668,044 | 1,769,472 | 504,662 |

The inherited and forced-full policies produced identical median sizes.
Disabling debug reduced the full-mode final logical snapshot by 13.2%;
line tables by 5.5%. These are **explicit debug trade-offs**, not
debug-preserving savings. They retained incremental compilation but do
not establish debugger parity. Full debug grew by 85,241 bytes between
clean and revert snapshots, showing that repeated edit/revert storage
needs measuring even on a small workspace.

## Real stock incremental codec check

The first full-debug sample after revert contained six graph/query/work
product files. Reusing the read-only compression probe, all six decoded
files matched their original lengths and SHA-256 for both codecs:

| Kind | Logical bytes | gzip-5 bytes | xz-1 bytes |
| --- | ---: | ---: | ---: |
| Dependency graph (2 files) | 363,263 | 156,361 | 129,552 |
| Query cache (2 files) | 143,368 | 41,922 | 30,692 |
| Work products (2 files) | 760 | 583 | 644 |
| Total | **507,391** | **198,866** | **160,888** |

Compression/verification took 0.0072 s / 0.0010 s with gzip-5 and
0.0152 s / 0.0065 s with xz-1 (single small sample; times include hashing
and temporary stream I/O). Total packed payload was 60.8% and 68.3% smaller
than the original, respectively. These are real stock-rustc **archive
payloads**, not a production storage lifecycle, live-directory savings,
or evidence that a 200 MB goal can be met on Tokio.

Next measure a representative pinned stock Tokio build (when disk/headroom
allow), a workspace with proc macros/build scripts, and multi-cycle new
edits/reverts. Compare exact output restoration plus active incremental
generation integrity before attempting persistent cache compaction.
