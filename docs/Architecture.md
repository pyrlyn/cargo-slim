---
title: Architecture
tags:
  - cargo-slim
  - architecture
---

# Architecture

The repository has two tracks that do not share code: a patch applied to Cargo's own sources
(D2), and tools that sit around an unmodified Cargo. See [[Overview]] for what each is for.

## D2: patched Cargo

`patches/slim-d2-nightly.patch` and `patches/slim-d2.patch` modify
`src/compiler/fingerprint/mod.rs` in rust-lang/cargo. `scripts/build_patched_cargo.py` clones
the pinned revision, applies the patch and builds the binary.

- Fingerprints hash source contents, so a revert produces the fingerprint of an earlier build.
- A generation store, selected with `CARGO_SLIM_D_STORE`, keeps earlier outputs per unit. Files
  are hard-linked between the store and `target/`, so the live generation takes no extra space.
- On a fingerprint the store already holds, Cargo restores the outputs and skips rustc.

Configuration is by environment variables only; they are listed in the root
[README](../README.md).

## Stock Cargo track: unit cache

```mermaid
flowchart LR
  user[cargo-slim] -->|sets RUSTC_WRAPPER, optional --config| cargo[stock Cargo]
  cargo -->|one call per unit| wrap[cargo-slim-rustc]
  wrap -->|miss or not eligible| rustc[rustc]
  wrap <-->|lookup, restore, insert| store[(store-v1)]
  cargo -->|build scripts| cc[cargo-slim-cc]
  cc -->|miss or not eligible| realcc[real C compiler]
  cc <--> store
  tool[cargo-slim-store] -->|stats, verify, explain, prune| store
```

**Launcher** (`scripts/cargo_slim.py`, `zig/src/cli.zig`). Forwards its arguments to Cargo. For
`--debug full|off|line-tables-only` it adds one `--config profile.<name>.debug=...` for the
profile the command selects. For `--cache local` it sets `RUSTC_WRAPPER` and refuses to replace
one that is already set. With `--zrust` it starts the ZRust Cargo driver instead, with its own target
directory and prepared sets and without this wrapper ([[zrust-integration]]).

**rustc wrapper** (`scripts/slim_rustc.py`, `zig/src/wrapper.zig`, logic in `slim_cache.py` and
`zig/src/cache.zig`). Cargo keeps its own fingerprints, scheduling and freshness decisions. The
wrapper is asked only when Cargo has already decided to run rustc, and answers whether these
exact inputs were compiled before. The key has two levels: toolchain, arguments, environment and
dependency artifacts first, then the digest of every input file rustc reported. Anything the
parser does not understand is passed to rustc unchanged, and any wrapper error falls back to a
normal compile. Details: [[unit-cache]].

**Store** (`store-v1`). Content-addressed blobs, entries per key and variant, an event log and a
per-store secret used to HMAC arguments and environment values. Writes go through a temporary
directory, are fsynced and renamed; restores are verified by digest before Cargo reads them.
Layout: [[unit-cache#Store and safety]].

**Materialization** (`scripts/slim_clone.py`, `zig/src/clone.zig`). Restored outputs are fresh
files, never hard links. On APFS they are clones that share blocks with the store; the Zig port
also clones on Linux with `ioctl(FICLONE)`. Elsewhere the bytes are copied and verified. See
[[apfs-clone]].

**Store tool** (`scripts/slim_store.py`, `zig/src/store_tool.zig`). Reads the store and its
event log. Only `prune --apply` changes anything. See [[cache-diagnostics]].

### Parts that exist only in the Zig port

- **Relocatable mode** (`--relocate`): also reuses workspace crates, incremental units and
  linked units between checkouts. Workspace paths are remapped, and `zig/src/macho.zig` writes
  the current checkout's object paths into a restored macOS binary's debug map and re-signs it.
- **C object cache** (`--cc-cache`, `zig/src/native.zig`, `zig/src/ccwrap.zig`): `cargo-slim-cc`
  is put first on `PATH` under the usual compiler names and reuses objects that build scripts
  compile.
- **Transparent compression** (`zig/src/compress.zig`, macOS): store blobs are kept in APFS
  compression and read back for comparison before use.
- **Detached stores**: under `cargo-slim` the wrapper returns to Cargo when rustc exits and
  stores the unit from a separate process; `cargo-slim` waits for all of them before it exits.
- **Checks**: `--doctor` (`zig/src/doctor.zig`) and the file-scanner check (`zig/src/scan.zig`).

Design and measurements for these: [[forge-parity]] and [[zig-port]].

## Key decisions

- The Python scripts stay as the reference; the Zig port keeps the store layout, entry and event
  JSON and every key derivation byte-compatible, so both share one store
  ([[zig-port#Decisions]]).
- System calls in the Zig port go through libc rather than `std.Io`, for descriptor-level
  control ([[zig-port#Decisions]]).
- Hard links to store blobs are never handed to a build, because a writable link would let the
  build change the shared artifact ([[apfs-clone]]).
- The stock track does not change `incremental`, optimization or features on its own; debug
  level changes only when asked for ([[technical-decision-2026-12-03]]).

## Experiment harnesses

The remaining scripts are bounded experiments that write only to scratch directories they
create: stock baselines, archive and restore of complete artifact directories, the owned park
and restore lifecycle, and the managed fixture gates. Each has a report linked from [[Home]];
[[Modules]] lists the scripts.
