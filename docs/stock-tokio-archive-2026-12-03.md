# Stock Tokio full-archive experiment

This is a scratch-only extension of the [pinned stock Tokio subset baseline](stock-tokio-subset-2026-12-03.md).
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

The next bounded run will establish exact archive bytes and complete
edit/revert measurements. Production compaction, locking, eviction,
debugger parity and the active 200 MB goal remain open.
