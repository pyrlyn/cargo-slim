---
title: "Owned stock Tokio subset: actual idle archive store under 200 MB"
tags:
  - cargo-slim
  - research
---

# Owned stock Tokio subset: actual idle archive store under 200 MB

This scales the [[scratch-lifecycle-2026-12-03|owned scratch transaction prototype]]
to the same pinned three-suite native stock Tokio workload. It establishes
a measured **idle artifact store** goal for this controlled subset, not
an ordinary user's active target or production cache eviction.

## Reproduce

```sh
nice -n 15 python3 scripts/bench_tokio_lifecycle.py \
  --source-repo /path/to/tokio-checkout --registry "$HOME/.cargo/registry" \
  --toolchain 1.100.0 --jobs 1 --max-bytes 3000000000 \
  --demonstrate-idle --checkpoint /new/path/tokio-lifecycle-progress.jsonl
```

The source checkout, bundled pinned lockfile and existing Cargo registry
are **read-only inputs**. The harness uses a fresh, private factory-owned
scratch root; no existing target, archive or resume path is accepted.
Only the explicit fixture flag releases the disposable own donor,
after a durable archive, exact manifest and complete staged restoration
have been verified. Default behavior retains the donor.

The exact source/lock and benchmark configuration match the
[[stock-tokio-subset-2026-12-03|stock subset baseline]]:
Tokio `0dfdc6ac20029a0c0271626379504318d4f1c7f2`, Cargo.lock
SHA-256 `4293ba00e3ec5983a9fe8b93c332ed383e60013e0acb03dc35a156cb84aad5fc`,
stock Cargo/rustc 1.100.0 native LLVM codegen, Tokio full feature, three
test executables sync_mutex/sync_semaphore/sync_mpsc, full debug=2,
incremental=true, one Cargo job, offline/locked, separate build-dir and
target-dir under one stable `active/` generation. The same source
expression is edited and byte-exactly reverted in the own scratch copy.
Apple Silicon macOS/Darwin 27.0.0, nice 15, Python 3.14.7 ZIP zstd-3.
Start load 7.38/10.74/11.56 and end 6.82/9.82/11.14.

All Cargo, runtime and debug-map children are controlled by the
scratch's cooperative exclusive lock and journal. The 3 GB guard
samples the entire own scratch and active artifacts every ~2 s during
children; the archive transaction has a conservative additional
archive/stage reservation and stable transition footprint checks.
A new optional exclusive checkpoint records validated phases,
park/idle, restore and debug-map results before later steps. No other
heavy compiler workload was run in parallel by this task.

## Results

[Raw numerical report](stock-tokio-owned-lifecycle-2026-12-03.json).
One successful diagnostic sample.

### Actual idle store and working set

The original combined active artifacts were **433,422,215 logical bytes**.
The zstd ZIP was **136,352,958 bytes**, including container/manifest
overhead. Its 2,514-entry exact manifest also has a separate 622,333-byte
trusted copy in the store. The complete incremental subtree contained
162,012,590 logical bytes (all files); its compressed ZIP member
payload was 61,349,439 bytes, not a separate archive. The three named
.bin kinds alone were 104,158,023 logical bytes and 44,856,015 packed
member bytes, hence not the complete incremental tree.

| State (actual regular-file bytes) | Logical bytes | Allocated bytes |
| --- | ---: | ---: |
| Original live + ownership/lock/journal | 433,422,447 | 438,452,224 |
| Original + archive/manifest/state + verified stage | 1,003,820,180 | 1,023,582,208 |
| Parked, original donor still retained | 570,397,958 | 586,162,176 |
| **Parked archive-only + manifest + journal/ownership/lock** | **136,975,732** | **147,718,144** |
| Restored live + store/manifest/state | 570,397,954 | 585,138,176 |
| Final edit/revert live + store/state | 568,714,809 | 583,454,720 |

The actual parked archive-only state consists of five regular files:
ZIP, trusted external manifest, journal, ownership marker, and lock
file. All four materialization paths (active, donor, verify-stage,
restore-stage) are absent, not merely ignored in an estimate. Its
logical and sampled allocated block counts are both **below
200,000,000 bytes**. This is an observed idle artifact-store result
for this **factory-owned three-suite subset** only. The original donor
and preflight stage were the task's own generated disposable files,
released solely after full archive/stage verification; no user
checkout, target or cache was removed.

The whole scratch at idle was 308,798,748 logical / 345,473,024
allocated bytes because it still contains the copied source, registry
and Cargo home. It is not below 200 MB. Restored active artifacts were
again 433,422,215 logical bytes; after edit/revert, active artifacts
were 431,739,070 logical / 435,736,576 allocated. The **active 200 MB
goal remains unmet**, and archive+live is larger than stock live alone.

Observed high-water samples (regular-file block accounting, not
instantaneous APFS physical extents):

- Active artifacts: 441,524,064 logical / 445,521,920 allocated bytes.
- Stable artifact store + live/donor/stage + state:
  1,003,820,180 logical / 1,023,582,208 allocated bytes.
- Whole scratch: 1,175,643,196 logical / 1,221,337,088 allocated bytes.

The run stayed below the 3 GB guard. Archive/stage work is preflight
reserved and stable-step measured, not continuously monitored or
OS-enforced; short transient peaks may be missed.

### Durability and restore cost

| Action | Wall seconds |
| --- | ---: |
| Pack + decode/hash verify + fsync archive/manifest/store | 3.430 |
| Complete preflight stage restore/verify/fsync | 5.446 |
| Actual restore/verify/fsync/atomic publication | 9.799 |

These are single diagnostic timings including manifest/hashes,
verification, sync and journal/publication boundaries, not simple
codec throughput. They also do not prove actual reboot/power-loss
durability. One owned generation-directory rename publishes both
complete artifact roots at their stable exact paths. The existing
prototype tests cover injected interruption, rollback, corrupt
archive, unexpected destination, ownership and competing lock; this
larger run is a normal successful execution, not a power-loss trial.

### Runtime and incremental reuse

| Phase | Build wall, s | Compiled/fresh Cargo records | Tests passed | Prior work products retained | Retained into different finalized session |
| --- | ---: | ---: | ---: | ---: | ---: |
| Clean | 32.343 | 84 / 0 | 149 | N/A | N/A |
| Warm after restore | 0.453 | 0 / 84 | 149 | N/A | N/A |
| Edit | 2.916 | 6 / 78 | 149 | 682 / 686 | 600 |
| Revert | 2.683 | 6 / 78 | 149 | 682 / 686 | 600 |

All 596 selected test executions succeeded (107 MPSC, 9 mutex,
33 semaphore in each phase, zero failed/ignored/filtered/measured).
Cargo profile and verbose invocation verified full debug and the
actual split incremental directory on changed phases. The 600
same-inode+same-SHA work products carried into new finalized
session paths on **each** edit/revert comprised Tokio 255,
MPSC 111, mutex 55, semaphore 80, tokio-stream 23 and tokio-test 76.
The 82 retained tokio-macros work products were in unchanged sessions
and are not included in 600. Old read-only descriptors remained open
during changed builds to avoid false inode recycling evidence.

The read-only Mach-O debug map before and after owned park/restore
was identical: 6,725 lines, 308 filename entries, SHA-256
`3175f068c7eafb72ee15f37448d8d6823c61d6f38eedc0c8f4c323ba92dc9274`.
Full file bytes, modes, mtimes, hardlink topology, original finalized
session and lock paths were checked through the trusted manifest.
This is not an executed LLDB/GDB source breakpoint or variable
inspection session.

Compare the counts, not timing speedups, against the previous stock
baseline and archive-only run: those used separate scratch instances,
load, path lengths and instrumentation differ. This lifecycle run
also includes sampled scratch guard work in child wall time.

## Remaining release gates

No production cache park/eviction/resume is implemented. Arbitrary
user target paths, external concurrent writers, held OS lock state,
process restart after crash, power-loss durability, ACL/xattrs,
platform locking differences and full debugger parity remain
unproven. Releasing the only uncompressed donor is dangerous if the
archive later becomes corrupt; the tiny fixture intentionally tests
that fail-closed limitation. A real user-data release would require
separately designed durable recovery/redundancy and explicit scoped
authorization. The full Tokio workload and active-working-set
optimizations remain separate research.
