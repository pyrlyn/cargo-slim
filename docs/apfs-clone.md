---
title: "Copy-on-write materialization (issue #4)"
tags:
  - cargo-slim
  - spec
---

# Copy-on-write materialization (issue #4)

Reference: [Forge architecture](https://github.com/0xtlt/forge/blob/main/docs/architecture.md)
(APFS cloning for shared artifacts). This builds on the unit cache from
[[unit-cache]] and changes only how bytes move between the
store and a target directory. Keys, eligibility and Cargo behaviour are
unchanged.

## Inventory before the change

The #3 cache already restored into a temporary name, verified the SHA-256 and
then renamed. It wrote store blobs from memory and copied blobs into targets.
Nothing was hard-linked. This change keeps that structure and replaces the
two byte-moving steps.

## Behaviour

`scripts/slim_clone.py`:

- **Restore** (`store → out-dir`) and **insert** (`out-dir → store`) use
  `fclonefileat(2)` on macOS. The destination is a new inode that shares
  blocks with its source until either side writes. APFS copies on write, so
  editing or appending to a restored output cannot change the store, and
  rustc replacing an output cannot change it either.
- Fallback: `ENOTSUP`, `EXDEV` (another volume) and `ENOSYS` (other OS or
  filesystem) switch to an ordinary copy. Any other clone error is raised,
  so the restore fails and rustc compiles the unit normally.
  `CARGO_SLIM_MATERIALIZE=copy` forces the fallback.
- Hard links are never used. Store blobs stay mode 0444; restored files
  get the mode rustc gave them and a fresh mtime.
- **Verification without re-reading the clone:** the source is opened once,
  cloned from that descriptor, then hashed through the same descriptor. The
  inode, size, mtime and ctime must be unchanged between before and after:
  any write changes ctime, which no user can reset. So the clone holds
  exactly the hashed bytes. Hashing the fresh clone directly would read it
  from disk, because the clone is a new vnode with no cached pages. That
  cost 1.3 s versus 0.13 s for the cached source on the store below. The copy
  path hashes exactly the bytes it writes. A mismatch removes the
  destination and quarantines the blob.
- Atomicity, cancellation and disk full: every output is staged under a
  temporary name and published by rename only after all of them verify. An
  exception, including Ctrl-C or `ENOSPC`, removes the staged files, so
  nothing partial is published. On a hit, the unit is then compiled
  normally. Insertions are fsynced (file and directory) before they become
  visible.

## Measuring space

`st_blocks` counts shared blocks once per file. After a clone restore it
reports the full size, exactly as for a copy (195.36 MB in both rows
below). `slim_clone.space()` therefore uses APFS's clone-aware private size
(`ATTR_CMNEXT_PRIVATESIZE`) plus each shared extent once. The benchmark also
records the volume's free-space change as an independent cross-check. On
filesystems without private size, no savings are claimed.

## Results

[Raw data](materialize-restore-2026-12-06.json). Store filled from the pinned
Tokio test build (Rust 1.100.0, `debug=2`): 223 blobs, 194.91 MB logical.
Same APFS volume (internal SSD, M3 Max), 6 rounds each, alternating order,
full verification:

| Mode | Median wall | Min–max | Per-file allocated | Physical added (clone-aware) | Volume free-space change (median) |
|---|---|---|---|---|---|
| clone | 0.278 s | 0.191–0.298 s | 195.36 MB | 0 B | 0.85 MB |
| copy (fallback) | 0.792 s | 0.743–0.868 s | 195.36 MB | 195.36 MB | 197.36 MB |

The fallback numbers come from forcing a copy on the same APFS volume. No
non-APFS or second volume was available without mounting one, which this
work does not do. Cross-volume behaviour is covered by tests (simulated
`EXDEV`/`ENOTSUP`), not measured. Two-checkout Cargo totals are measured with
the #5 harness.

## Tests

`tests/test_slim_clone.py`:

- clone and copy produce identical bytes and new inodes; in-place writes and
  appends to the output leave the source digest unchanged;
- after a clone, private size is 0 and the pair occupies one set of blocks;
  a copy is fully private;
- unsupported or cross-volume errors fall back to copy; unexpected clone
  errors are raised;
- disk full and cancellation leave no partial file, and a restore that
  fails midway publishes nothing;
- a digest mismatch or a source changed during the clone is detected, and
  the destination is removed;
- the store is filled by clone from target outputs; restores clone;
  modifying the restored rlib leaves the blob intact;
- 12 concurrent restores, including six into the same out-dir, all verify;
- real Cargo: a second checkout with `CARGO_SLIM_MATERIALIZE=copy` is
  byte-identical to a clone-restored one, and the program output matches.
