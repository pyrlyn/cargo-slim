---
title: "Native stock Tokio dynamic-linking comparison (2026-12-03)"
tags:
  - cargo-slim
  - research
---

# Native stock Tokio dynamic-linking comparison (2026-12-03)

One paired experiment, baseline then `-C prefer-dynamic`:
pinned Tokio 0dfdc6ac, bundled lock, Rust/Cargo 1.100.0/LLVM 23.1.5,
Apple Silicon, full debug 2 and incremental on, one low-priority Cargo job,
offline/locked, separate build/target roots and temporary registry copy.
The same pinned mutex, semaphore and MPSC integration suites were built
clean, unchanged, edited and exactly reverted with each flag. Each phase
compiled the expected number of units (84/0/6/6, other units fresh);
all 149 expected tests passed each time, 1,192 total across both variants.
Actual verbose compiler flags and complete incremental output were witnessed.

[Raw JSON](stock-tokio-dynamic-2026-12-03.json) contains observations.
The [[stock-profile-sweep-2026-12-03|profile harness]] explains invocation.
Only local active artifact union is measured, not compressed storage.

| Mode | Clean MB | Revert MB | Revert allocated MB | Revert incremental MB |
|---|---:|---:|---:|---:|
| Baseline | 433.482 | 431.799 | 435.786 | 160.207 |
| Prefer dynamic | 427.692 | 426.009 | 429.994 | 160.199 |

Final active logical saving **5.791 MB (1.34%)**; incremental saving ~8 KB.
The earlier microfixture's ~59% saving does not transfer to this stock workload.
The direct/recursive `otool -L` inventory resolved one unique non-system
runtime library for the dynamic executables:
`libstd-5b7294fd1957169d.dylib` (1,499,584 logical bytes), outside scratch
in the installed toolchain. No unresolved dependencies in this bounded
inventory. Counting that library once, active+external logical bytes were
427,508,149 vs 431,799,062 baseline, approximately 0.99% less. OS system
libraries are not charged; this is not a distribution bundle or debugger
parity claim.

**Direct execution breaks:** all twelve dynamic test-list probes failed with
returncode -6 (SIGABRT) without an additional runtime library search path;
baseline all twelve passed. Explicit runtime-only `DYLD_LIBRARY_PATH` to
the native toolchain libdir allowed every actual dynamic libtest suite to
execute and pass. We do not mutate user environment or suggest enabling
this by default. The repeat harness now probes just one representative
dynamic clean executable instead of repeatedly triggering loader failure.
The current raw report predates that probe reduction.

The selected Mach-O debug map had 308 filenames / 6725 lines for baseline
and 302 / 5878 for dynamic. This is a different debug map, not proof of
equivalent full debug symbols or debugger breakpoint/variable behavior.

| Mode | Clean s | Warm s | Edit s | Revert s |
|---|---:|---:|---:|---:|
| Baseline | 31.837 | 0.188 | 2.397 | 2.364 |
| Prefer dynamic | 40.927 | 1.392 | 11.329 | 145.957 |

**Timing comparison invalid for performance conclusions:** the later host
load became extreme (one-minute load 515 by end, versus ~8 at start).
No controlled repeat; do not attribute the later durations to the flag.
Whole-scratch sampled allocated peaks were ~645 MB baseline / 679 MB dynamic,
below the 3 GB guard. User projects/caches were not modified.

Conclusion: a minor local space difference, runtime incompatibility without
extra environment, unchanged incremental payload, and no speed or debugger
parity evidence. Prefer-dynamic does not warrant default adoption or
priority in the active 200 MB effort. Keep full debug/incremental defaults.
