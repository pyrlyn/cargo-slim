# Zig port of the Cargo Slim tooling

Status: in progress (branch `zig-port`, based on `i5-diagnostics-bench`).

## Why

The unit cache runs once per rustc invocation as Cargo's `RUSTC_WRAPPER`.
On pinned Tokio the Python wrapper costs about 13% of a cold build
([stock-vs-slim-2026-12-06.md](stock-vs-slim-2026-12-06.md)), most of it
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
