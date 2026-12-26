---
title: Usage
tags:
  - cargo-slim
  - guide
---

# Usage

There is no installer or package. Run the Python scripts from a checkout, or build the native
binaries ([[Build#Zig binaries]]) and run them from `zig/zig-out/bin/`. Both implementations
take the same arguments and share one store. The root [README](../README.md) has the longer
walkthrough, including the research harnesses.

## Launcher

```
cargo-slim [-h] [--cargo CARGO | --zrust ZRUST] [--debug {inherit,full,off,line-tables-only}]
           [--cache {off,local}] [--store STORE] [--relocate] [--cc-cache]
           [--doctor]
           [-- ] cargo_args ...
```

`python3 scripts/cargo_slim.py` accepts `--cargo`, `--zrust`, `--debug`, `--cache` and `--store`;
`--relocate`, `--cc-cache` and `--doctor` exist only in the native `cargo-slim`.

| Option | Meaning |
| --- | --- |
| `--cargo CARGO` | Cargo executable; default is `cargo` on `PATH` |
| `--zrust ZRUST` | Use the ZRust Cargo driver and its separate prepared sets instead of `--cargo` ([[zrust-integration]]) |
| `--debug MODE` | `inherit` (default) passes the command through. `full` is `debug=2`, `off` is `debug=0`, `line-tables-only` keeps line tables only; each is passed as a `--config` for the selected profile |
| `--cache local` | Reuse completed library units across checkouts; default `off` |
| `--store STORE` | Store directory; default is the per-user cache directory |
| `--relocate` | With `--cache local`: also reuse workspace, incremental and linked units; workspace paths in debug info become relative to the workspace root |
| `--cc-cache` | With `--cache local`: also reuse objects that build scripts compile with `cc`, `c++`, `gcc`, `g++`, `clang` or `clang++` |
| `--doctor` | Check the installation, the store and cloning, then exit |

```sh
python3 scripts/cargo_slim.py --debug off -- build --release
python3 scripts/cargo_slim.py --cache local -- build
zig/zig-out/bin/cargo-slim --cache local --relocate -- test
zig/zig-out/bin/cargo-slim --doctor
```

An explicit debug mode needs `build`, `check`, `run`, `rustc`, `test` or `bench` as the first
Cargo command (a leading `+toolchain` is allowed) and accepts `--release`, `-r` or one
`--profile`. Arguments after Cargo's own `--` are left alone. `--cache local` stops with an
error when `RUSTC_WRAPPER` or `RUSTC_WORKSPACE_WRAPPER` is already set.

The wrapper can also be used without the launcher:

```sh
RUSTC_WRAPPER=/path/to/cargo-slim-rustc cargo build
RUSTC_WRAPPER=/path/to/scripts/slim_rustc.py cargo build
```

What is cached, what is not, and the guarantees: [[unit-cache]] and, for `--relocate` and
`--cc-cache`, [[forge-parity]].

## Store tool

```
cargo-slim-store [-h] [--store STORE] {stats,explain,timings,verify,prune,du,report} ...
```

| Command | Meaning |
| --- | --- |
| `stats [--since T]` | Store usage and hit and miss counts from the event log |
| `verify` | Read-only integrity check; exit status 1 if anything is wrong |
| `explain [--since T] [--crate NAME]` | Why units missed, by key dimension |
| `timings [--since T] [--cargo-timings HTML]` | Per-unit cache timing; critical path from `cargo build --timings` |
| `prune [--older-than-days N \| --unused-for-days N] [--crate NAME] [--quarantine] [--apply]` | Preview removal of selected entries; nothing changes without `--apply`. `--older-than-days` goes by creation, `--unused-for-days` by the last recorded use |
| `prune --budget SIZE [--quarantine] [--json] [--apply]` | Preview bringing the store down to `SIZE` (`500MB`, `5GB`, `2GiB`) |
| `du [PATH ...]` | Disk use of the store and target directories, counting clones once |
| `report [--json] PROJECT ...` | Space of the named projects and of the store, cache use per project, time saved per unit |

`python3 scripts/slim_store.py` has `stats`, `verify`, `explain`, `timings` and `prune`; `du`,
`report` and `prune --budget` are native only. Output is sorted JSON, except `report` and
`prune --budget`, which print text unless `--json` is given. Details: [[cache-diagnostics]].

## Environment variables

Unit cache:

| Variable | Meaning |
| --- | --- |
| `CARGO_SLIM_STORE` | Store directory. Default: `~/Library/Caches/cargo-slim/store-v1` on macOS, otherwise `$XDG_CACHE_HOME/cargo-slim/store-v1` or `~/.cache/cargo-slim/store-v1` |
| `CARGO_SLIM_CACHE=off` | Bypass the wrapper's cache |
| `CARGO_SLIM_MATERIALIZE=copy` | Copy instead of cloning |
| `CARGO_SLIM_COMPRESS=0` | Turn APFS transparent compression off (native, macOS) |
| `CARGO_SLIM_DETACH=0` | Store each unit before its wrapper returns (native) |
| `CARGO_SLIM_SCAN_CHECK=0` | Skip the file-scanner check after builds (native) |

Patched Cargo (D2); a stock Cargo ignores these:

| Variable | Meaning |
| --- | --- |
| `CARGO_SLIM_D=1` and `CARGO_SLIM_D_STORE=<dir>` | Both are required to turn the generation store on |

The optional D2 store settings and the profile snippet (`incremental = false`, `debug = 0`,
from [examples/](../examples)) are described in the root [README](../README.md).

## Benchmark

```sh
zig/zig-out/bin/cargo-slim-bench report docs/forge-vs-slim-2026-12-07.json
```

`cargo-slim-bench run` and `python3 scripts/bench_cache.py` compare stock Cargo with the unit
cache on a pinned Tokio checkout. [[cache-diagnostics]] describes the harness and [[forge-parity]]
has the command lines used for its results. The other harnesses are listed in [[Modules]].
