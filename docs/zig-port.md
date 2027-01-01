---
title: "Zig port of the Cargo Slim tooling"
tags:
  - cargo-slim
  - spec
---

# Zig port of the Cargo Slim tooling

Status: done (branch `zig-port`, based on `i5-diagnostics-bench`). Results
below; the Python scripts stay and remain the reference.

## Why

The unit cache runs once per rustc invocation as Cargo's `RUSTC_WRAPPER`.
On pinned Tokio the Python wrapper costs about 13% of a cold build
([[stock-vs-slim-2026-12-06]]), most of it
interpreter start-up. A native binary removes that cost and drops the Python
runtime requirement. The creator also asked for Linux reflink support, which
lands in the port rather than in the Python code.

## Scope

Ported (behaviour and on-disk formats unchanged):

| Python | Zig executable | Source |
|---|---|---|
| `scripts/cargo_slim.py` | `cargo-slim` | `zig/src/cli.zig` |
| `scripts/slim_rustc.py` | `cargo-slim-rustc` | `zig/src/wrapper.zig` |
| `scripts/slim_cache.py` | (library) | `zig/src/cache.zig` |
| `scripts/slim_clone.py` | (library) | `zig/src/clone.zig` |
| `scripts/slim_store.py` | `cargo-slim-store` | `zig/src/store_tool.zig` |
| `scripts/bench_cache.py`, `report_bench_cache.py` | `cargo-slim-bench` | `zig/src/bench.zig` |

`cargo-slim-cc` (`zig/src/ccwrap.zig`, `zig/src/native.zig`) has no Python
counterpart: the C object cache behind `cargo-slim --cc-cache` is Zig only
([[forge-parity]]).

Not ported: the earlier research harnesses (`bench_tokio_*`, `managed_*`,
`scratch_*`, `artifact_inventory.py`, `probe_incremental.py`). They are
one-off experiments whose reports are already in `docs/`.

## Decisions

- **Same store, same keys.** The store layout (`store-v1`), entry and event
  JSON, and every key derivation stay byte-compatible with the Python
  version, so both can share one store and each can verify the other. JSON
  that is hashed uses a Python-compatible canonical writer (sorted keys,
  compact separators, `ensure_ascii` escaping).
- **libc, not `std.Io`.** Zig 0.17 moved file and process APIs behind
  `std.Io`; the cache needs descriptor-level control (`O_NOFOLLOW`, `pread`,
  `fclonefileat`, `ioctl(FICLONE)`, `flock`, ctime checks). All system calls
  go through `std.c`, which the Python code mirrors one to one.
- **No threads in the wrapper.** rustc's stdout and stderr are forwarded as
  soon as bytes arrive, using `poll(2)`, and recorded for the store.
- **Copy-on-write:** APFS `fclonefileat` on macOS; `ioctl(FICLONE)` on Linux
  (Btrfs, XFS with reflink, bcachefs). Unsupported filesystems fall back to a
  verified copy, as before.
- **`DYLD_*` stays out of keys (both implementations).** Cargo sets
  `DYLD_FALLBACK_LIBRARY_PATH` for rustc, but macOS SIP strips `DYLD_*` when
  a process starts through `/usr/bin/env`, so the Python wrapper never saw it
  while a native wrapper does. Hashing it would split the key space between
  the two; the variable only points the loader at the toolchain, which the
  key already covers through the rustc identity.
- **Linux `stat` goes through `statx`.** `std.c` on Linux exposes no
  `struct stat`; the port reads the same fields from `statx(2)`.
- **Zig toolchain:** 0.17.1 through mise, recorded in `zig/build.zig.zon`
  (`minimum_zig_version`).

## Plan

1. `zig/` project: `build.zig`, shared module, four executables, `zig build test`.
2. Port `json` (canonical writer), `sys` (libc wrappers), `clone` (clone,
   reflink, verified materialize, private size, space), `cache`.
3. Port the wrapper, CLI and store tool with identical output.
4. Port the benchmark harness and Markdown report.
5. Verify:
   - Zig unit tests;
   - the existing Python suites, run against the Zig binaries
     (stock Cargo fixture: same hit/miss/pass events as the Python wrapper);
   - cross-implementation: an entry inserted by one implementation is hit by
     the other; `verify`, `stats`, `explain`, `timings` print identical JSON;
   - Linux reflink in a Lima VM on XFS (reflink=1), plus the copy fallback
     on ext4;
   - wrapper start-up and the pinned Tokio benchmark: stock vs Python wrapper
     vs Zig wrapper, alternating runs.
6. Docs, README, draft PR linked to #3, #4 and #5.

## Results

Checked 2026-12-06 on an Apple M3 Max (macOS 27.0.1, APFS) and in a Lima VM
(Ubuntu 26.04, kernel 7.0.0, aarch64, Ubuntu's rustc 1.93.1) with loop-mounted
XFS (`mkfs.xfs -m reflink=1`), Btrfs and ext4.

- `zig build test` passes on macOS and, cross-compiled for
  `aarch64-linux-musl`, on all three Linux filesystems. With
  `CARGO_SLIM_TEST_REFLINK=1` the clone test demands a real clone: it passes
  on XFS and Btrfs and fails on ext4, as it should.
- The stock Cargo suite (`tests/test_slim_cache_stock.py`) passes against the
  Python and the Zig CLI on macOS, and against the Zig CLI on XFS and Btrfs
  (every hit restored by `clone`) and ext4 (verified copy).
- `tests/test_zig_port.py`: each implementation hits the other's entries with
  the same keys; `stats`, `verify`, `explain` and `timings` print identical
  JSON. Passes on macOS and on XFS.
- On XFS a restored `.rlib` reports `FIEMAP_EXTENT_SHARED` (`xfs_io fiemap`),
  so the blocks are shared with the store, not copied.
- `cargo-slim-bench report` renders byte-identical Markdown to
  `report_bench_cache.py` for [stock-vs-slim-2026-12-06.json](stock-vs-slim-2026-12-06.json).
- Pinned Tokio, [[zig-vs-python-2026-12-06]]:
  cold build CPU overhead +5.0% with the Zig wrapper versus +14.8% with
  Python; a second worktree takes 14.75 s CPU (Zig) versus 17.57 s (Python)
  and 31.07 s (stock). Wrapper start-up: 4.7 ms versus 31.9 ms.

Found on the way and fixed in both implementations:

- `DYLD_*` in keys (see Decisions).
- Without rustup, Cargo runs the wrapper with a bare `rustc`; the toolchain
  identity now resolves it through `PATH` instead of failing every lookup.

## Limitations

- Physical-size accounting (`clone.space`, the benchmark's clone-aware
  column, `cargo-slim-store du` and `report`) uses APFS private size on macOS
  and FIEMAP on Linux. Its limits are in [[cache-diagnostics#Safe limits]].
- The Python wrapper still copies on Linux; reflink is in the Zig port only.
- On Linux x86_64 (Ubuntu 24.04, rustc 1.99.1, 2026-12-31) the relocate,
  cross-implementation, report, C cache and stock suites pass on ext4 and on
  XFS with reflink. No benchmark was run there.
- Relocatable mode (`--relocate`) is Zig only; the Python wrapper ignores
  `CARGO_SLIM_RELOCATE` and keeps default-mode behavior. Its Mach-O debug-map
  rewrite was checked on macOS arm64 only. See [[forge-parity]].
- `cargo-slim-store report` and `prune --budget` are Zig only. Both wrappers
  write the `build` tag the report reads and share the lock a prune takes.
- Transparent compression (`zig/src/compress.zig`) is macOS only and links
  the system's `libcompression`. `cargo-slim-store du` counts a compressed
  file's blocks as shared with any file of the same content, which holds
  for the clones the wrapper makes but undercounts unrelated identical
  copies.
- Stores that outlive their wrapper (the default under `cargo-slim`, Zig
  only) are processes Cargo does not know about: they take no jobserver
  token, and a build interrupted with a signal that reaches only
  `cargo-slim` leaves them finishing on their own. A later compile or
  restore of the same unit waits for them. With a Cargo build directory
  apart from the target directory, the copy Cargo makes of a final artifact
  is not found and keeps the uncompressed bytes.
