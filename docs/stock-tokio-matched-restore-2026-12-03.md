---
title: "Native stock Tokio: matched restore comparisons (2026-12-03)"
tags:
  - cargo-slim
  - research
---

# Native stock Tokio: matched restore comparisons (2026-12-03)

A single pinned native build (Tokio 0dfdc6ac, Rust/Cargo 1.100.0,
LLVM 23.1.5, Apple Silicon, full debug level 2, incremental enabled,
three sync test targets, one build job, offline/locked) created one
verified archive. The previous [[stock-tokio-owned-lifecycle-2026-12-03|owned lifecycle]]
has the stock configuration and safety contract. The matched experiment
used `--matched-repeats 2 --demonstrate-idle --max-bytes 3000000000`;
the [raw validated output](stock-tokio-matched-restore-2026-12-03.json)
records timings, resource measurements and compiler reuse.

The experiment restored the exact same archive four times in ABBA order.
Each restore independently extracted and SHA-256 verified the payload,
verified the complete materialized tree including paths, modes, mtimes,
hardlinks, and verified it again before and after atomic publication to the
same original active path. The optimized variant omits only the additional
inventory hash read during the fsync step, retaining all file/directory fsyncs.
The first three copies were retained in distinct private scratch directories
until factory cleanup; the last active copy remained available for actual
Cargo test execution.

| Restore trial | Mode | Identity (s) | Extraction + verify (s) | Sync (s) | Publication (s) | Total (s) |
|---|---|---:|---:|---:|---:|---:|
| 1 | Baseline | 0.062 | 3.377 | 2.343 | 3.075 | 9.252 |
| 2 | Optimized | 0.061 | 3.447 | 0.689 | 3.080 | 7.657 |
| 3 | Optimized | 0.055 | 2.838 | 0.986 | 2.599 | 6.873 |
| 4 | Baseline | 0.058 | 3.255 | 1.927 | 3.685 | 9.431 |
| Median | Baseline | 0.060 | 3.316 | 2.135 | 3.380 | 9.341 |
| Median | Optimized | 0.058 | 3.142 | 0.838 | 2.840 | 7.265 |

Total includes identity verification and journal/staged-footprint work,
excludes final reporting snapshot. Individual phases need not sum to total.
With the final reporting snapshot, medians were 9.797 and 7.702 s.
User+system CPU seconds were 4.277/3.755/3.544/4.439 across the four trials.
Peak RSS is cumulative (96.32–102.88 MB), not per trial.

Both optimized trials measured faster than both baseline trials here:
median observed total **22.2% lower**, sync 60.8% lower. This is encouraging
evidence of reduced restore work, not a statistically established generalized
speedup. Only two pairs, no controlled cold-cache flushing, variable host
load, retained-copy footprint walks, and changing publication/other phase
times limit inference. Even this optimized restore is slower than the
following edit/revert build; that cost is not a benefit for tight iterations.
The opt-in path remains non-default.

## Storage and correctness

| Metric | Logical decimal bytes | Allocated decimal bytes |
|---|---:|---:|
| One original generation | 433,422,203 | 438,087,680 |
| Archive (ZIP zstd) | 136,348,328 | 151,007,232 |
| Parked archive + manifest + journal + lock + owner record | 136,971,102 | 151,638,016 |
| Whole scratch while parked (includes copied registry and sources) | 308,794,118 | 349,392,896 |
| Four separate materializations + store | 1,870,659,473 | 1,901,309,952 |
| Observed whole-scratch high-water | 2,042,482,986 | 2,099,073,024 |

The archive-only materialization was actually absent while parked; idle
artifact+state is under 200 MB logically and allocated. The active target
is not under 200 MB, and whole idle scratch exceeds 200 MB. Peak measurements
are sampled/stable snapshots, not instantaneous filesystem allocation.
The 3 GB scratch guard was respected. No user target or registry was modified.

All four restores matched the same manifest and archive SHA-256. The final
baseline restore was exercised by the normal unchanged/edit/revert tests:

| Phase | Wall seconds | Units compiled / fresh | Test cases passed |
|---|---:|---:|---:|
| Clean | 37.580 | 84 / 0 | 149 |
| Warm after restores | 0.589 | 0 / 84 | 149 |
| Edit | 3.337 | 6 / 78 | 149 |
| Revert | 3.028 | 6 / 78 | 149 |

596 libtest cases passed. In each edited/reverted build 682/686 work products
retained original inode+SHA-256 and 600 products were actually carried into
different finalized sessions (source witnesses held open).
The Mach-O debug map remained byte-identical (6,725 lines, 308 filenames).
Optimized copies were exact-manifest checked, not separately compiled or
debugger-tested; the synthetic opt-in interruption and integrity tests remain
in the unit suite. Actual debugger variables/breakpoints and production
restart/power-loss adoption are still unverified.
