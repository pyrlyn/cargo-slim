---
title: "Complete stock incremental-session archive — 2026-12-03"
tags:
  - cargo-slim
  - research
---

# Complete stock incremental-session archive — 2026-12-03

## Contract: more than three cache files

The [Rust Cargo build cache documentation](https://doc.rust-lang.org/cargo/reference/build-cache.html)
distinguishes final artifacts in the target-dir from compiler/intermediate
artifacts in the build-dir (the layout changed in Cargo 1.100). In the
stock Cargo/rustc 1.100.0 fixture below, those are intentionally separate.
Verbose rustc invocations confirmed `-C incremental=<build-dir>/debug/incremental`
and `-C debuginfo=2`. Measuring only target-dir is therefore incomplete;
count the union of both roots and deduplicate by device/inode, not by filename.

The [[incremental-probe-2026-12-03|previous codec probe]] compressed only
three named `.bin` files to test codec feasibility. It is **not** enough
to restore an incremental generation. rustc places each finalized session
under an original directory name such as
`<crate>/s-<timestamp>-<session-id>-<hash>` and uses a sibling
`s-<timestamp>-<session-id>.lock`. The directory also contains object
work products and sometimes metadata. Preserve those exact paths and
all sibling locks, not merely dependency graph/query/work-product index
bytes. Object and metadata files may be hard-linked into other build
artifact directories. Dropping or recreating those aliases without
accounting changes storage and can interfere with later builds.

The lock **file** is not an OS lock or proof of quiescence; its pathname
is preserved here only after the sole controlled Cargo/rustc invocation
has exited. Nothing in this experiment serializes a held lock.

## Reproduce — scratch only

```sh
python3 scripts/bench_session_archive.py --toolchain 1.100.0 --functions 16
# For the separate-dir option of the earlier benchmark:
python3 scripts/bench_stock.py --toolchain 1.100.0 --repeats 1 --functions 8 --separate-build-dir
```

No user paths or input archives can be passed to the session experiment.
It selects an existing installed stock toolchain and creates a private,
dependency-free two-crate workspace, one Cargo job, offline, with full
debuginfo and incremental enabled. The library generates 16 modules;
the edit changes a value in only one module, and revert restores the
original source byte-for-byte. Both control and archive-restored samples
run clean, unchanged/warm, edit and revert, validating binary output on
every phase.

After clean compilation in the archive sample:

1. Capture **both complete** artifact directories, not just the incremental
   subtree. Require finalized sessions and original matching sibling lock
   names; fail on working/incomplete sessions, or symlinks/special files
   and hardlinks outside the two selected roots.
2. Write a new ZIP (deflate level 5) with an explicit in-memory trusted
   manifest: directory/file/hardlink relative paths, full permission mode,
   nanosecond mtime, unique file length and SHA-256, canonical hardlink path.
   Verify the original manifest is unchanged after packing.
3. Restore to a **fresh separate staging directory**, using only expected
   member names and verified lengths/hashes. Do not use generic archive
   extraction. Recreate hardlink aliases among both roots; restore directory
   timestamps last. Compare the entire staged manifest before publication.
4. Retain both original trees under a separate donor path, then rename the
   staged trees to the **same original scratch paths**. Verify names, exact
   session and lock paths, hashes, modes, mtimes and hardlink topology again.
   This controlled pair of renames is not a crash-safe production transaction.
5. Run unchanged/warm, edit and revert. Check Cargo freshness and all binary
   output checksums. For the two changed phases, hold old object/metadata
   files open read-only while rustc runs, so an unlinked old inode cannot be
   recycled and mistaken for reuse. Compare crate/name, device/inode and
   SHA-256 against work products in the new finalized sessions.

The script discards only its own temporary directories after its experiment.
It is intentionally not a generic restore, compaction or eviction utility.

## Measured result

[Raw report](stock-session-archive-2026-12-03.json), Apple Silicon macOS,
Darwin 27.0.0; stock Cargo 1.100.0 (3acc79c0c), rustc 1.100.0 (0ef1bc386).
One control and one archive-restored sample, low priority, one job. Another
execution of the same experiment also reproduced 23/25 retained work
products on both changed phases; do not infer a general speedup.

### Full snapshot and archive

| Clean state | Unique logical bytes | Allocated bytes |
| --- | ---: | ---: |
| Target-dir | 570,634 | 589,824 |
| Build-dir | 912,711 | 1,024,000 |
| Union, hardlink-aware | **1,483,345** | **1,613,824** |
| Incremental subtree (part of build-dir; not additional) | 338,573 | 389,120 |
| ZIP + exact manifest | **555,472** | **557,056** |
| Newly restored union | 1,483,345 | 1,613,824 |

Both finalized session directories and both original sibling lock names
were preserved. The manifest recorded 19 directories, 57 distinct file
payloads and 25 hardlink aliases. This sample's build/target union did not
have additional cross-root aliases; the synthetic test explicitly verifies
one such alias. Packing/verification took 0.068 s and staged restoration/
verification 0.052 s, one measurement only.

Archive alone is roughly 62.6% smaller than the full logical tree. It is
**not** a reduced working directory: the intact donor, staged materialization
and ZIP coexisted at 3,522,162 logical bytes (not a monitored peak). The
materialized tree itself is the original size and no production cache is
compacted. At normal run time the objects remain available.

### Actual incremental reuse

| Phase | Control units compiled | Restored units compiled | Control retained work products | Restored retained work products |
| --- | ---: | ---: | ---: | ---: |
| Clean | 2 | 2 | N/A | N/A |
| Warm | 0 | 0 | N/A | N/A |
| Edit | 2 | 2 | 23/25 | 23/25 |
| Revert | 2 | 2 | 23/25 | 23/25 |

All eight runtime checksums matched the expected values (edit differs,
revert returns to original). Both changed phases in each sample retained
23 previous work products with the same inode **and** SHA-256, while old
descriptors were held open. This is concrete evidence that the restored
incremental state was reused, matching the untouched control in this
fixture. It does not imply Cargo skipped rustc on a new edit/revert: both
fixture units were recompiled as shown above.

Wall times were control clean/warm/edit/revert 0.342/0.021/0.197/0.193 s
and restored 0.316/0.017/0.205/0.214 s, excluding verification/packing.
These small, single-run differences do not establish a speedup or regression.

The separate-dir option of the previous benchmark also completed its 16
small builds across four debug modes and four phases. It reports
`artifact_dirs.target`, `artifact_dirs.build`, and explicit
`artifact_union` (legacy `target` is the same combined number); its cache
probe reads the observed build-dir, not the target-dir.

## Boundaries and next steps

- This is same-path restoration of a known, quiescent, small fixture.
  Arbitrary location changes, live builds, multiple users, unsupported
  file types, corrupt/unknown archives and cross-device alias recreation
  are not certified. Preserve actual closed-session names and lock files;
  separately design robust lock ownership and atomic publication.
- Only file bytes, names, mode, mtime and hardlink topology were verified.
  Ownership, ACLs, extended attributes, file flags, atime/ctime, and any
  platform-specific debug metadata beyond ordinary file contents are not
  certified. No LLDB/GDB parity check yet; full debug compiler flags are
  preserved but debugger behavior must be tested before production use.
- Measure total target + build + cache store + simultaneously materialized
  state + scratch/staging, both steady-state and peak. A partial cache
  archive or compressed bytes alone must not count as achieved storage.
- Expand to repeated stock edit/revert/new-edit cycles and a realistic
  pinned workload; prove cache invalidation for version/flags/features,
  crash/interruption recovery and concurrent build exclusion. The 200 MB
  goal remains unproven.

The unit tests include exact names, locks, mode/mtime and cross-root
hardlinks, no overwrite of existing staging directories, same-length
corruption, invalid archive member names, missing locks, working
sessions, symlinks and outside aliases. These are guardrails for this
fixture, not a security review of a general archive format.
