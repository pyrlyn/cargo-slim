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
- **prune**: needs an explicit selection (`--older-than-days`, `--crate`,
  `--quarantine`). Without `--apply` it only previews. With `--apply` it
  takes an exclusive lock and removes the selected entries, then only blobs
  that no remaining entry references and that are older than 10 minutes (an
  insert writes blobs before its entry). Every path must resolve inside the
  store and must not be a symlink. Target directories, sources and anything
  outside the store are never touched. A concurrent restore that loses a blob
  falls back to rustc. Freed physical space is reported from APFS private
  size: deleting a blob that shares blocks with target outputs frees only its
  private blocks.

## Safe limits

- One user per store (mode 0700, owner checked); no cross-user sharing.
- No eviction runs automatically; the store grows until pruned.
- `verify` hashes every blob: cost grows with store size.
- Physical bytes rely on APFS private size. Elsewhere `private_sizes_known` is
  false and physical equals allocated (no clone savings claimed).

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

Results: [stock-vs-slim-2026-12-06.md](stock-vs-slim-2026-12-06.md).
