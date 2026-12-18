---
title: "Owned scratch park/restore lifecycle — 2026-12-03"
tags:
  - cargo-slim
  - research
---

# Owned scratch park/restore lifecycle — 2026-12-03

## Scope and safety

This is a **single-generation, disposable fixture prototype**, not a
production Cargo cache manager. The user cannot supply a target path,
source workspace, existing archive, or arbitrary resume directory to
the CLI. The only factory creates a new private temporary root, owned
by the current process/user. The factory records a random ownership
nonce and root device/inode in a marker, checks the private directory
mode and marker, and obtains an exclusive nonblocking POSIX advisory
`flock` with a stable inode. A competing descriptor is rejected.
All controlled Cargo/runtime/debug-map child invocations inherit the
lock descriptor, are journalled, run synchronously, and must terminate
successfully before any archive transition. Unverified child state
refuses park/recover.

This is cooperative locking of this specific scratch fixture, not
enforcement against arbitrary external processes or malicious same-UID
actors. No production cleanup permission or resume mechanism is
provided. The fixture owns every file it creates and no existing user
artifact is moved, overwritten or deleted.

## Reproduce

Use an already installed stock Rust/Cargo; no installs or network:

```sh
python3 scripts/scratch_lifecycle.py --toolchain 1.100.0 --functions 16
# Separate opt-in demonstration; releases ONLY its own verified disposable donor:
python3 scripts/scratch_lifecycle.py --toolchain 1.100.0 --functions 16 --demonstrate-idle
```

The default discards its own verified preflight stage but retains the
original donor throughout the experiment. The explicit idle mode releases
only two exact factory-created paths
(`verify-stage` and `donor`), after checking ownership, durable release
state, and the entire trusted archive manifest. The original donor is
not released until a complete separate restoration has been verified.
The subprocesses use a tiny dependency-free two-crate workspace, one
offline Cargo job, full debug and incremental on. The successful test
fixture is cleaned at the end by its own temporary-directory context.

## Transaction design

Both stable artifact paths are children of one generation directory:

```
owned-scratch/
  .owner.json            # nonce, UID, root device/inode
  .lifecycle.lock        # exclusive cooperative flock
  journal.json          # state, sequence, archive/manifest digests
  active/
    build/
    target/
  store/
    generation.zip
    manifest.json
  donor/                # optional retained original
  verify-stage/         # preflight complete restoration
  restore-stage/        # candidate next active tree
  workspace/            # source paths unchanged across park/restore
```

The journal is replaced atomically using a new same-directory file,
file fsync and parent-directory fsync. Source paths and both artifact
paths are stable across restoration.

1. **LIVE → ARCHIVING → ARCHIVE_VERIFIED.** Only while holding the
   scratch lock and no controlled child is active. Archive both complete
   roots, preserve names (including finalized session and sibling lock
   paths), file bytes, modes, nanosecond mtimes and hardlink topology.
   Refuse symlinks/special files/outside aliases. Decode and hash every
   unique member, save the trusted external manifest and SHA-256
   digests, fsync archive/manifest/store before committing the state.
2. **VERIFICATION_STAGE_READY.** Restore into a fresh separate stage,
   verify all hashes/metadata/aliases and original donor identity,
   sync files and child directories. The source remains intact until
   this exact restoration succeeds. Account independently for both
   uncompressed copies plus archive, manifest and state. Remove only the
   verified disposable own verification stage under its durable state.
3. **PARKING → PARKED_WITH_DONOR.** Rename `active/` to `donor/`
   with one atomic directory operation and fsync its parent. Both
   build-dir and target-dir disappear from their stable paths together;
   this is not the two independent renames of the earlier archive
   experiment. By default stop here with the intact donor retained.
4. **DONOR_RELEASE_PENDING → PARKED** (explicit tiny-fixture demo only).
   Re-verify durable archive/manifest and donor contents, journal the
   release before removing only the factory's disposable donor tree.
   An interruption may leave a partial donor; it is not trusted merely
   because its path exists. Count the actual archive-only store,
   manifest, journal and ownership/lock files, plus whole scratch.
5. **RESTORING → STAGED_VERIFIED → PUBLISHING → LIVE_RESTORED.**
   Require matching archive/manifest digests; restore all artifacts to
   a fresh stage, verify, sync and re-verify before publication. Refuse
   any existing active destination rather than overwrite. Publish one
   directory rename (`restore-stage/` → `active/`) and sync the
   parent, then verify the entire published manifest again.

### Failure/rollback behavior

The fixture tests inject exceptions at transaction checkpoints, then
the same still-authorized owner reads the journal and current paths.

- Interruption before park rename keeps the original active tree.
- Interruption after park rename can roll back the intact donor with
  one rename.
- Interruption before/after optional donor release restores from the
  verified archive if the donor is absent or incomplete. A partial
  donor remains available for diagnosis; it is not deleted again.
- Interruption before publication leaves the stage untouched; recovery
  can roll back the intact donor or restore the archive into a new
  stage. After publication but before final journal commit, verify
  the already-published active tree before finalizing the state.
- Corrupt archive with intact donor: restore fails digest verification;
  recover only the independently manifest-verified donor.
- Corrupt archive after explicit donor release: fail closed, preserve
  the remaining archive, do not fabricate data or overwrite a target.
- Concurrent lock, arbitrary-root construction, changed ownership marker,
  unverified child state, unexpected active destination and unverified
  deletion requests are rejected.

These tests establish the controlled exception/rollback protocol; they
do **not** prove reboot/power-loss durability, independent process
restart/resume, cooperation from arbitrary Cargo/debugger processes,
or a production atomic eviction protocol. The owner capability is
intentionally tied to the temporary fixture process. The prototype also
does not certify ACLs, xattrs, atime/ctime, or platform debug metadata
beyond ordinary files; Windows locking/publication is not implemented.

## Measured tiny stock fixture

[Default donor-retained raw report](scratch-lifecycle-retained-2026-12-03.json)
and [explicit idle raw report](scratch-lifecycle-idle-2026-12-03.json).
Apple Silicon macOS, stock Cargo/rustc 1.100.0, 16 small library modules,
one Cargo job, nice 15, full debug, incremental=true. Python 3.14.7
selected ZIP zstd-3 (deflate fallback on older supported Python).

The original live artifact union was **1,479,753 logical bytes** in
each fixture. The explicit idle run archived it to **555,660 bytes**
(container included), plus 24,526 bytes for the external manifest.
There were 101 manifest entries. Archive/manifest/state bytes below
are actual owned scratch regular files, not estimated compression only.

| Snapshot | Retained donor logical | Explicit idle logical |
| --- | ---: | ---: |
| Active + ownership/lock/journal | 1,479,984 | 1,479,984 |
| Original + archive/manifest/state + verified stage | 3,540,133 | 3,540,151 |
| Parked with donor | 2,060,373 | 2,060,391 |
| Parked archive-only + manifest/state | N/A (donor kept) | **580,627** |
| Restored live + store/state (+ donor if retained) | 3,540,122 | 2,060,387 |

The explicit idle store/state was **589,824 allocated bytes**; entire
scratch including source/Cargo home was 640,998 logical bytes. Its
archive-only state is about 60.8% smaller than its original live+state
snapshot, because the tiny disposable materialization actually was
released after verification. It is not a claim about an ordinary
project's target directory or a production removal authorization.
The explicit restored live+store/state footprint was 2,187,264
allocated bytes; default donor-retained restored allocation 3,784,704.
Both live materializations retain the original artifact payload.
Snapshots are not continuously sampled physical peaks.

Single diagnostic timings:

| Action | Retained donor | Explicit idle |
| --- | ---: | ---: |
| Pack + verify + sync | 0.056 s | 0.059 s |
| Initial complete stage verify + sync | 0.102 s | 0.126 s |
| Restore + verify + sync + publication | 0.215 s | 0.143 s |

Both runs completed clean/warm/edit/revert with correct executable
checksums (eight successful runtime checks). Warm compiled zero units;
both changed phases compiled the two fixture crates and retained
23 of 25 prior work products by inode+SHA in different finalized
session paths. Full debug/incremental rustc flags were checked.
Within each run the read-only Mach-O debug map was identical before
and after park/restore (698 lines, 28 object filename entries);
not a live breakpoint/variable check.

## Next constraints

The earlier stock Tokio subset had a 136.35 MB verified full-artifact
zstd archive but still materialized 433.45 MB active. This report demonstrates actual archive-only parking **on a tiny
disposable fixture**. The subsequent
[[stock-tokio-owned-lifecycle-2026-12-03|owned stock Tokio subset lifecycle]]
scaled that controlled release, but neither experiment transfers a
removal authorization to a user's project. Active-working-set 200 MB
remains unproven. Before any real opt-in cache lifecycle, prove process restart
and concurrent lock ownership, complete debugger parity, corrupt-store
recovery, bounded production materialization and safe user-authorized
ownership policy. For active size, continue immutable artifact
copy/reflink and archive-member/chunk-level diagnostics separately.
