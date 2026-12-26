---
title: "Stock Tokio full-archive experiment"
tags:
  - cargo-slim
  - research
---

# Stock Tokio full-archive experiment

This is a scratch-only extension of the [[stock-tokio-subset-2026-12-03|pinned stock Tokio subset baseline]].
It retains ordinary Rust/Cargo 1.100.0, native compiler defaults, full debug
and incremental compilation. The three selected integration test executables
are built and validated after each unchanged/edit/revert phase.

## Reproduce

Use a local checkout at the exact pinned revision and an already populated
registry. The script copies inputs into its own scratch directory and never
modifies the source checkout or original cache.

```sh
nice -n 15 python3 scripts/bench_tokio_stock.py \
  --source-repo /path/to/tokio-checkout --registry "$HOME/.cargo/registry" \
  --toolchain 1.100.0 --jobs 1 --max-bytes 4000000000 \
  --archive-restore --checkpoint /new/path/tokio-archive-progress.jsonl
```

After the clean test build has exited and passed:

1. Inventory the two complete build/target artifact roots, exact finalized
   incremental session and sibling lock names, and all unique file bytes,
   mode, mtime and hardlink aliases. Refuse unsupported files or outside
   aliases rather than claiming a safe archive.
2. Write independently verified ZIP deflate-5 and, if the installed Python
   supports ZIP Zstandard (3.14+), zstd-3. Read back every unique file stream
   and verify the trusted in-memory manifest, length and SHA-256. These
   are actual archive files including their manifest and container overhead.
3. Attribute the compressed file members to the complete incremental subtree
   by following canonical hardlink paths (even when the canonical entry is
   elsewhere in build-dir). Report the three named `.bin` kinds separately;
   they are only a subset of a complete restorable session.
4. Restore the smaller archive into a fresh staging directory. Verify the
   complete manifest and exact session/lock paths. Preserve the original
   scratch tree under a separate donor path and publish the staged tree
   at the same original scratch paths. No arbitrary path relocation or
   live user-cache restoration is attempted.
5. On macOS, compare read-only `dsymutil --dump-debug-map` output before
   and after restoration. This checks the Mach-O debug map, not a full
   debugger session, breakpoint or source-variable parity.
6. Run unchanged/warm, edit and exact revert. Verify all selected tests;
   hold previous object/metadata work products open read-only and compare
   crate/name/device/inode/content hashes across rebuilds. Record the
   work products carried into changed finalized session names separately
   from those that merely remain in unchanged crate caches.

The experiment counts archive-only, materialized, archive+materialized,
and original donor+all archives+materialization footprints. A 200 MB
archive is **not** a 200 MB active working set. No files are evicted from
a real user cache. The preflight budget reserves room for both candidate
archives and a full staged tree.

## Measured complete run

[Raw numerical report](stock-tokio-archive-2026-12-03.json).
Same pinned stock Cargo/rustc 1.100.0 and bundled dependency lock, native
LLVM codegen, full debug and incremental on, Apple Silicon macOS/Darwin
27.0.0, one job, nice 15, Python 3.14.7 (ZIP zstd available). Start load
7.10/11.23/12.16 and end 13.72/12.31/12.48. Single successful archive
sample; timings are diagnostic.

### Exact archive bytes

| Quantity | Original logical bytes | ZIP deflate-5 | ZIP zstd-3 |
| --- | ---: | ---: | ---: |
| Full build+target archive (includes manifest and ZIP overhead) | 433,447,983 | **142,766,544** | **136,352,193** |
| All distinct compressed file members | 433,447,983 | 142,211,413 | 135,816,067 |
| Complete incremental subtree member payload | 162,015,317 | 62,940,120 | 61,347,630 |
| Three named incremental .bin member payload | 104,158,023 | 46,390,534 | 44,854,150 |
| Manifest and container overhead (part of full archive) | N/A | 555,131 | 536,126 |
| Observed archive allocated blocks | N/A | 151,478,272 | 144,867,328 |

Both codecs were fully decoded and every unique file SHA-256 verified.
The incremental payload columns count unique member data reachable
through any incremental hardlink alias; they exclude the shared ZIP
overhead and are **not** separately measured archive files. The distinct
full incremental logical subtotal agrees with the original tree snapshot.
The zstd archive is about 68.5% smaller than the uncompressed combined
logical tree and slightly smaller than deflate. Both archive-only files
are below 200 MB for this subset.

| Codec/action | Wall time |
| --- | ---: |
| Deflate pack + source manifest verification | 21.375 s |
| Deflate stream decode + hash verification | 0.655 s |
| Zstd pack + source manifest verification | 2.821 s |
| Zstd stream decode + hash verification | 0.542 s |
| Zstd staged materialization + complete manifest verification | 3.407 s |

The closest practical candidate in this fixture is zstd-3: smaller than
deflate and faster packing in this single run. Do not infer a general
codec speedup from two measurements with changing machine load and cache
state. Zstd ZIP method support is needed to decode that archive; older
Python versions use deflate instead.

### Materialization and disk footprint

The selected zstd archive restored all 381 directories, 1,529 unique
file payloads and 604 hardlink aliases, plus the exact seven finalized
incremental session directories and seven sibling lock paths. Full file
hashes, mode, nanosecond mtime, names and hardlink topology matched the
trusted manifest; the untouched donor was retained.

| Coexisting state | Logical bytes | Observed allocated bytes |
| --- | ---: | ---: |
| Selected archive alone | 136,352,193 | 144,867,328 |
| Restored live build+target only | 433,447,983 | 437,452,800 |
| Selected archive + live | **569,800,176** | **582,320,128** |
| Both archives + live + retained original donor | 1,146,014,703 | 1,171,251,200 |
| Whole scratch immediately after restoration (includes inputs/logs) | 1,322,367,518 | 1,356,333,056 |
| Whole scratch observed high-water during all phases | 1,349,108,130 | 1,383,546,880 |

The uncompressed materialization is still the original size. The
archive-only result is **not** an active 200 MB target solution, and
the combined archive+live footprint is larger than stock live output.
The reported allocated values are observed regular-file block counts,
not guaranteed APFS physical extents or instantaneous peak allocation.
Nothing is removed from a real user cache.

### Reuse and runtime correctness

| Phase | Build wall, s | Compiled/fresh Cargo records | Tests passed | Retained work products | Retained into a different finalized session |
| --- | ---: | ---: | ---: | ---: | ---: |
| Clean | 33.874 | 84 / 0 | 149 | N/A | N/A |
| Warm after restore | 0.644 | 0 / 84 | 149 | N/A | N/A |
| Edit | 5.139 | 6 / 78 | 149 | 682 / 686 | 600 |
| Revert | 2.460 | 6 / 78 | 149 | 682 / 686 | 600 |

All selected tests passed in all four phases (596 successful test
executions, zero failures). Both change phases retained 682/686 previous
object/metadata work products with the same inode and SHA-256 while the
old file descriptors were held open. Of those, 600 had an alias in a
new finalized session path not present before compilation: Tokio 255,
MPSC 111, mutex 55, semaphore 80, tokio-stream 23 and tokio-test 76.
The 82 tokio-macros work products remained in unchanged sessions and
are explicitly excluded from the 600. This is concrete incremental
reuse after the real restoration, not a claim that stock Cargo avoided
recompilation on changed phases or that all rustc queries were reused.

The read-only Mach-O debug map for the `sync_mutex` executable contained
6,725 lines and 308 object filename entries; before and after output
had identical SHA-256
`9fe0dbc1678b47cb2ef94c0d5057802c5a5f3a8a0e4413fa4f830f45003bf6c9`.
The full debug compiler flags were also verified on every changed phase.
This confirms retained debug-map bytes and object references, but is not
an executed LLDB/GDB breakpoint/variable check.

Compared with the untouched stock baseline (previous separate run), the
archive-restored sample had the same compile/fresh record counts and test
counts; after revert the logical artifact union was 431,764,839 bytes.
Instrumentation, archive state, cache warmth and system load differ, so
the timing differences are neither a measured speedup nor a regression
claim.

## Initial run and monitor correction

The first bounded run completed clean compilation/test execution, both
archive codecs, manifest-verified same-path staging and the unchanged/warm
phase. It was interrupted on the first changed build because the active
size monitor enumerated a previous rustc work product just before rustc
unlinked it; `lstat` then raised `FileNotFoundError`. The harness stopped only
its own build group and cleaned its own temporary directory. No existing
source or artifact was affected.

That run did not retain its final numerical report. Approximate archive
sizes observed while it ran are **not** a validated final comparison;
edit/revert reuse is not claimed from the incomplete run. The monitor
now tolerates disappearing entries only during active sampled walks
(recording the observation), while quiescent final snapshots and archive
verification remain strict. The new optional exclusive JSONL checkpoint
writes/fsyncs every completed validated phase and archive result before
later builds, so a subsequent failure cannot erase those verified results.

The corrected run above completed all four phases, including the
full archive checkpoint and cross-session continuity evidence.
Production compaction, locking, eviction, debugger parity and the
active 200 MB goal remain open. Subsequent [[stock-tokio-owned-lifecycle-2026-12-03|owned stock subset lifecycle]]
measured actual archive-only state in disposable scratch. Continue
read-only artifact deduplication/debugger reference inventory for
active-size savings without claiming that idle size is the live
working set.
