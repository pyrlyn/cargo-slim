---
title: "Cross-checkout unit cache (issue #3)"
tags:
  - cargo-slim
  - spec
---

# Cross-checkout unit cache (issue #3)

Reference: [Forge architecture](https://github.com/0xtlt/forge/blob/main/docs/architecture.md)
(content-addressed store shared between worktrees). Forge is a reference only;
this cache runs on unmodified Cargo and rustc and needs no ZRust or patched
compiler.

## Audit of what already existed

| Existing piece (PR #2 and `main`) | What it does | Gap for cross-checkout reuse |
|---|---|---|
| `patches/slim-d2*.patch` | Patched Cargo artifact cache | Needs a custom Cargo; its tuned config turns off debug info and incremental; skips `.rcgu.o` |
| `scratch_lifecycle.py`, `managed_*` | Park/restore of one complete owned target generation | Same path only, whole generation, no per-unit key, no sharing between checkouts |
| `bench_session_archive.py` | Lossless archive of a session | Archive, not a keyed store |
| `artifact_inventory.py` | Read-only size/duplicate/debug-map inventory | Measurement only |

Nothing keyed individual units, so a second checkout always recompiled every
dependency. This cache adds that missing layer without replacing the others.

## How it works

`scripts/cargo_slim.py --cache local -- build` (or `RUSTC_WRAPPER=scripts/slim_rustc.py`)
puts a wrapper in front of rustc. Cargo still computes fingerprints, decides
what is dirty, schedules units and writes its own state; the wrapper only
answers "Cargo is about to run rustc: was this exact compile done before?".

Eligible: `--crate-type lib|rlib` compiles that carry Cargo's
`-C extra-filename` and `--out-dir`, emit `dep-info`, and have **no**
`-C incremental`. Everything else is passed to rustc with `exec`, unchanged:
workspace members (Cargo compiles them incrementally), binaries, tests, build
scripts, `-l`/native search paths, argfiles and any option the parser does
not know. Incremental state, build-script execution and linking are therefore
exactly stock.

### Key

Level 1 (looked up before compiling):

- toolchain: `rustc -vV`, sysroot path and the sysroot library listing;
- every argument, the working directory and the environment, with the
  build root (the nearest `CACHEDIR.TAG` above `--out-dir`; with `--target`
  Cargo marks the directory of the target too, and the root is the one above
  it, where the host dependencies lie) and
  `CARGO_TARGET_DIR` replaced by placeholders. Only volatile terminal and
  jobserver variables are ignored (`VOLATILE_ENV`); everything else counts;
- every `--extern` by content digest. A proc-macro dylib embeds its build
  root, so its bytes differ per checkout; when the wrapper observed its
  compile, the dylib maps to the identity of that compile's inputs instead.

Level 2 (per stored variant, like ccache's direct mode): the SHA-256 of every
input file rustc listed in its dep-info, and the value of every `env-dep`
variable it tracked. A changed source, generated file or tracked variable is a
miss. Unknown inputs are never assumed equal: anything unparsed passes through.

Environment values and arguments are stored only as keyed HMACs (per-store
random secret, mode 0600), never in clear text.

### Path sensitivity and debug info

Measured on pinned Tokio (Rust 1.100.0, debug 2, macOS arm64): all 64
registry `rlib`/`rmeta` and 103 registry `.rcgu.o` files were byte-identical
between two checkouts at different paths and contained neither checkout's
path; the three workspace crates and five proc macros did contain it.

After every compile the wrapper scans each binary output for the build root
bytes. If found, the entry is **pinned** to that exact root and never
relocated. Dep-info and rustc's JSON stderr (artifact notifications) are
text: they are stored with placeholders and rendered for the new root.

With `split-debuginfo=unpacked` (macOS dev default) the objects stay beside
the rlib and the final binary's debug map points at them, so `.rcgu.o` files
are cached and restored with the unit. In the Tokio check the slim test
binary had the same 308 debug-map objects as stock, all resolvable inside
its own checkout.

### Store and safety

```
store-v1/  (mode 0700, owner checked; never shared between users)
  objects/ab/<sha256>          immutable blobs, mode 0444
  entries/ab/<l1>/<variant>.json
  ident/ab/<sha256>            proc-macro dylib -> compile identity
  tmp/ quarantine/ log/events.jsonl toolchains/ secret VERSION
```

- Writes go to `tmp/`, are fsynced and renamed; directories are fsynced.
  Blob names are their digests, so concurrent writers agree.
- Restores stage every output under a temporary name in the unit's
  `--out-dir`, verify the SHA-256 of what Cargo will read, then rename. Any
  failure removes the staged files and compiles normally.
- A digest mismatch moves the blob to `quarantine/`; a malformed entry too.
- Outputs are fresh files (never hard links), so editing them cannot
  change the store. Restored files get the current mtime because Cargo
  compares dependency output times.
- Any wrapper error is reported as `cargo-slim: warning` and rustc runs
  normally (fail open). Store write failures (for example disk full) only
  lose the cache entry.

## Verified (tests)

`tests/test_slim_cache.py` (no compiler) and the opt-in real Cargo suite
`tests/test_slim_cache_stock.py` (`CARGO_SLIM_RUN_STOCK_TEST=1`), which uses a
vendored directory source with a build script, a proc macro and a feature:

- second checkout: dependency hits, outputs byte-identical to a stock
  build at another path, binary output equal, debug map without the first
  checkout's paths, incremental directory present, no-op rebuild runs no rustc;
- edit/revert of the app only recompiles the app; feature, `RUSTFLAGS`,
  build-script environment and toolchain (1.99.1 vs 1.100.0) changes miss;
- a changed dependency source is a miss (`input-changed`), not a stale hit;
- corrupted blobs and entries are quarantined and the build still succeeds;
- three concurrent cold builds share one store with identical outputs;
- a target directory outside the checkout is relocated correctly;
- no environment value reaches the store; unsafe store permissions are refused;
- an interrupted write leaves no partial object or entry.

## Limitations

- Same blind spot as Cargo itself: a proc macro or build script that reads
  files or variables it does not declare is not tracked.
- Only library units are reused; build scripts, proc macros, binaries and
  workspace members always compile (the latter incrementally, as stock).
- Restores and inserts clone on APFS and copy elsewhere: [[apfs-clone]].
- No eviction yet; diagnostics, verification and pruning are issue #5.
