---
title: "Cache diagnostics, integrity and benchmarking (issue #5)"
tags:
  - cargo-slim
  - reference
---

# Cache diagnostics, integrity and benchmarking (issue #5)

Reference: [Forge built-in tools](https://github.com/0xtlt/forge#built-in-tools)
(cache verification, disk usage, per-unit timing). Cargo Slim reuses what
already exists and adds only what was missing.

## Inventory before the change

| Need | Already there | Added |
|---|---|---|
| Per-unit timing, critical path | `cargo build --timings` (stock, stable) | Its unit graph read by `slim_store.py timings`, annotated with cache results |
| Logical/allocated bytes | `bench_stock.artifact_snapshot` | Clone-aware physical bytes (`slim_clone.space`, issue #4) |
| Hit/miss reasons | Event log written by the wrapper (#3) | `stats`, `explain` by key dimension |
| Integrity | Verify-before-publish on every restore (#3, #4) | Read-only `verify` of the whole store |
| Cleanup | none | `prune` with preview and explicit selection |
| Benchmark | `bench_tokio_stock.py` (stock only) | `bench_cache.py`: stock vs slim vs slim-copy, same inputs |

## Commands

All commands print sorted JSON, so two runs over an unchanged store produce
identical output. Pass `--store PATH`, otherwise `CARGO_SLIM_STORE` or the
per-user cache directory is used. A missing or unsafe store is refused.

```sh
python3 scripts/slim_store.py stats            # store usage + event counts
python3 scripts/slim_store.py verify           # exit 1 on any problem
python3 scripts/slim_store.py explain --crate syn
cargo build --timings && python3 scripts/slim_store.py timings \
  --cargo-timings target/cargo-timings/cargo-timing-<stamp>.html
python3 scripts/slim_store.py prune --older-than-days 30          # preview
python3 scripts/slim_store.py prune --older-than-days 30 --apply  # delete
python3 scripts/slim_store.py prune --unused-for-days 30          # preview unused Rust units
python3 scripts/slim_store.py prune --unused-for-days 30 --apply  # delete unused Rust units
```

- **stats**: entries, units, pinned entries, and objects as logical,
  per-file allocated and clone-aware physical bytes (store only; target
  directories are separate measurements). Also identity records, quarantine,
  temporary leftovers, events by result and reason, restored bytes, restore
  time and the original rustc time of the units that were hit.
- **verify** (read only, never repairs): store and secret permissions, every
  blob's digest, name, mode and type, every entry's schema, key directory,
  variant hash and referenced blobs, identity records, stale temporary files
  and symlinks. The real restore path quarantines corruption by itself; verify
  only reports it.
- **explain**: for each miss, the nearest earlier entry of the same unit and
  the dimensions that differ: toolchain, argument positions (labelled by
  option name such as `--cfg` or `-C debuginfo`), cwd, environment variable
  names added/removed/changed, extern names. Values are never shown or stored.
- **timings**: wrapper time per unit (restore or rustc). With a Cargo timing
  report it also gives the critical path (the latest-finishing chain through
  Cargo's own unit graph) and the cache result of each unit on it.
- **prune**: needs an explicit selection (`--older-than-days`, `--unused-for-days`, `--crate`,
  `--quarantine`). An age for `--older-than-days` must be a finite number of zero or more: a
  negative one would select every entry. Without `--apply` it only previews. With `--apply` it
  takes an exclusive lock and removes the selected entries, then only blobs
  that no remaining entry references and that are older than 10 minutes (an
  insert writes blobs before its entry). Every path must resolve inside the
  store and must not be a symlink. Target directories, sources and anything
  outside the store are never touched. A concurrent restore that loses a blob
  falls back to rustc. Freed physical space is reported from APFS private
  size: deleting a blob that shares blocks with target outputs frees only its
  private blocks.

`--unused-for-days N` selects only Cargo Slim Rust units whose newest
recorded use (cache hit, manifest creation, or manifest update) is older
than `N` days. It keeps pinned units, native C units, and blobs referenced
by another unit. Missing or invalid usage history or unrecognized manifests
stop the stale prune. The report includes `last_used` (Unix seconds).
This is distinct from manifest age (`--older-than-days`) and disk budget
(`--budget`); do not combine these selection modes. This selector does not
prune ZRust prepared sets or live Cargo target directories.

## Disk report

`cargo-slim-store report PROJECT...` (native binary only) says where the disk
space of the named projects and of the store goes, and what the store saved:

```sh
zig/zig-out/bin/cargo-slim-store report ~/src/app ~/src/app-worktree
zig/zig-out/bin/cargo-slim-store report --json ~/src/app
```

It prints, per project, the target directory, the build directory when
`build.build-dir` sets one, and the hits, misses and last use that the event
log records for them; then the store with its units by time saved; then the
sum. `--json` has the same facts with stable keys (`schema: 1`).

- **Scope.** Only the named projects and the store are read. Cargo itself says
  where a project builds (`cargo metadata --no-deps --offline`, which compiles
  and writes nothing). Symlinks are counted and not followed, other volumes
  are not entered, and a target directory that contains the sources or the
  home directory is refused. `not_measured` gives the reason.
- **Sizes.** `logical_bytes` is file length, `allocated_bytes` the blocks each
  file claims. `physical_bytes` counts APFS clones once within what is being
  measured. Hard links are counted once everywhere. `total` is measured over
  all directories together, so a shared build directory, and blocks the store
  shares with a target directory, enter it once.
- **What deleting frees** is a range, `freed_min_bytes` to `freed_max_bytes`.
  The low end is blocks that certainly belong to nothing else. The two differ
  when a clone or a hard link elsewhere may keep blocks alive, and for
  compressed files, whose private size APFS always reports as 0. Partly
  rewritten clones make `physical_bytes` an upper bound, and a local snapshot
  can hold freed blocks for longer.
- **Unknown is null** in JSON and "unknown" in text, never 0. A project whose
  directories no event names has `cache: null`: either it never used the store
  or its events are older than the `build` field described next. Units the
  cache does not take, and C objects, are logged without a project: only the
  store's `events` count them, and a project's `uncached` is null.
- **Time.** `rebuild_ms` is the rustc time measured when the unit was stored,
  `restore_ms_mean` the mean of its hits, `saved_ms` the difference over all
  hits. This is compiler time summed over units, not wall time: units compile
  in parallel.

Both wrappers now add `build` to each event: 16 hex digits of an HMAC, under the
store's secret, of the build directory's path. The path itself is not stored.
The field is additive; the store format and the cache keys are unchanged, and
older logs and binaries keep working.

## Size budget

`cargo-slim-store prune --budget SIZE` (native binary only) plans how to bring
the store down to a size and prints the plan. Only `--apply` deletes, and only
files of the store: never a target directory, `~/.cargo` or sources. Nothing
runs it in the background.

```sh
zig/zig-out/bin/cargo-slim-store prune --budget 5GB            # plan
zig/zig-out/bin/cargo-slim-store prune --budget 5GB --json     # plan, stable keys
zig/zig-out/bin/cargo-slim-store prune --budget 5GB --apply    # delete
```

Sizes are `500MB`, `5GB` (powers of ten), `2GiB` or plain bytes. The budget is
counted in allocated bytes of everything in the store. What the volume gains
is printed as a range, as in the report: while a target directory still holds
clones of a blob, deleting the blob frees little.

- **Order.** First what no build can use: leftovers of interrupted writes
  older than an hour, entries that do not parse, blobs that no entry names.
  Then units by time since last use times size, divided by rebuild time,
  highest first: old units that are cheap to rebuild for the room they make go,
  recent or expensive ones stay. An unknown rebuild time counts as expensive.
  Units chosen early stay after all if the rest makes enough room.
- **Kept whatever the budget.** Units stored or used in the last 10 minutes,
  blobs written in the last 10 minutes, blobs any remaining unit names, locks
  and the list of stores still running, and the event log with the toolchain
  and identity records. Quarantined files go only with `--quarantine`. If an
  entry exists but cannot be read, no unit or blob is removed, since what it
  names is unknown.
- **If the budget is not met**, the output says by how much, and what holds
  the rest and why. `--apply` then exits with status 1.
- **Lock.** Both wrappers hold `prune.lock` shared while they restore or store
  a unit, not while rustc runs. `--apply`, of every kind of prune, takes it
  exclusively, waits up to 10 seconds and otherwise reports the store as busy.
  The plan is made anew under the lock. A build that looked a unit up just
  before it went finds the blob missing and compiles. Binaries older than this
  lock do not take it; for them the 10-minute rules and the digest check on
  every restore still apply. Entries are deleted before blobs, so an
  interrupted prune leaves unnamed blobs, not units without blobs.

## Safe limits

- One user per store (mode 0700, owner checked); no cross-user sharing.
- No eviction runs automatically; the store grows until pruned.
- `verify` hashes every blob: cost grows with store size.
- Physical bytes rely on APFS private size or, on Linux, on the shared extents
  `FS_IOC_FIEMAP` names (ext4, XFS; checked with reflinks on XFS). Linux counts each
  shared extent exactly once. Data that is not on disk yet has no extent and counts
  as private. Where the file system does not say (tmpfs, compressed Btrfs extents),
  `private_sizes_known` is false and physical equals allocated (no clone savings
  claimed). A store and targets on different Btrfs subvolumes count as different
  devices, so blocks shared between them count once in each.

## Benchmark harness

`scripts/bench_cache.py` runs stock, slim (clone) and slim-copy on the same
pinned Tokio commit, lockfile, registry snapshot and toolchain, each in a
fresh scratch directory. The variant order alternates between repeats.
Phases: cold, warm (no-op), edit, revert in checkout 1, then a cold build in
an independent checkout 2, then the selected tests. `debug=2` and
incremental stay on. Per phase it records:

- wall time, CPU of all descendants, the largest single process RSS and the
  sampled peak RSS of the whole process group;
- Cargo's critical path from `--timings`;
- checkout 1 target, checkout 2 target and store separately (logical,
  allocated, clone-aware physical), plus one clone-aware union of all three;
- incremental bytes and sessions;
- cache events by reason;
- a digest manifest of every dependency output, compared across checkouts
  and variants.

At the end it runs the tests and the debug map check (objects listed and
unresolved), plus `slim_store.py verify`. Raw runs, medians, min/max,
environment, toolchain and harness commit go into the JSON report.

Results: [[stock-vs-slim-2026-12-06]].
