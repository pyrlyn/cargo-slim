# Cargo Slim versus Forge: cache speed, disk and tooling

The creator asked for Cargo Slim to beat [Forge](https://github.com/0xtlt/forge)
on cache speed, disk use, tooling and reliability, with stock Cargo and
rustc. Forge's own code generator (binary size, run time and the cold compile
it speeds up) is out of scope: matching it would need a codegen backend.

Forge under test: release v0.1.5, git `2a4f5b39`, checked 2026-12-07. The
tarball was checked against the release's `SHA256SUMS`, whose SSH signature
(key `releases@forge.prismsdk.dev`, `SHA256:5fpb1Y0tJP7e8RoNyjAgQFWKK8eUx10bqI0J1/6Tyfc`)
verified; it was unpacked into a scratch `FORGE_HOME` with its own rustup
home (rustc 1.100.1, the stable toolchain the release supports) and never
installed system-wide.

## What changed in Cargo Slim

- **Relocatable mode** (`cargo-slim --relocate`, `CARGO_SLIM_RELOCATE=1`,
  Zig only, opt-in). Workspace crates are compiled with
  `--remap-path-prefix=<workspace>=.` and the workspace root is a third key
  root (`WORKSPACE`), so they hit in another checkout. Incremental units and
  linked units (test binaries, bins, build scripts, proc macros, dylibs,
  cdylibs) become eligible. Linked units also key on the linker driver, ld
  and the SDK or libc (path, size, mtime). Proc macros get a path-free
  install name, since ld64 otherwise records the output path in
  `LC_ID_DYLIB`. Default mode is unchanged and still computes the same keys
  as `scripts/slim_cache.py`.
- **Debug maps.** With `split-debuginfo=unpacked` a macOS binary names its
  object files by absolute path (`N_OSO`). The store keeps tokens in their
  place; a restore writes this checkout's paths back, rebuilds the string
  table and regenerates the ad-hoc signature (`zig/src/macho.zig`). lldb and
  dsymutil then resolve the debug map from any directory, exactly as for a
  stock build.
- **Fast hits.** Outputs of a hit are cloned and verified on up to 8
  threads, and its source inputs hashed on up to 8 threads. Digests of
  large files (rlibs, test binaries) are shared between wrapper processes as
  MAC'd records keyed by inode identity including ctime, so a dependency is
  hashed once per build rather than once per dependent. Every digest is
  still checked.
- **Cheaper stores.** A compiled output is read and hashed once; the blob is
  cloned from the same descriptor and proven unchanged by its ctime. Blobs
  are no longer fsynced (each restore and `verify` re-proves digests);
  entries still are.
- **Tools.** `cargo-slim --doctor` checks the wrapper, Cargo and rustc, a
  foreign `RUSTC_WRAPPER`, the store's ownership and mode, a verified clone,
  the store's volume and the macOS developer directory, and exits 1 on any
  failure. `cargo-slim-store du PATH...` reports clone-aware disk use for
  target directories next to the store. Forge's `store gc` and `verify`
  already have equivalents (`prune`, `verify`), as do `timings` and
  `explain`.
- **Harness.** `cargo-slim-bench` gained variants `slim-reloc` and `forge`
  and an lldb line-info check run from the workspace root.

## Head-to-head

Pinned Tokio (`--features full`, tests `sync_mutex`, `sync_semaphore`,
`sync_mpsc`, `profile.test.debug=2`), rustc 1.100.1, Apple M3 Max, `-j 8`,
3 repeats in alternating order, medians. Full report:
[forge-vs-slim-2026-12-07.md](forge-vs-slim-2026-12-07.md), raw runs:
[forge-vs-slim-2026-12-07.json](forge-vs-slim-2026-12-07.json).

| Phase | stock | Forge 0.1.5 | Cargo Slim | Cargo Slim `--relocate` |
|---|---|---|---|---|
| cold | 7.01 s | **6.44 s** | 6.73 s | 6.96 s |
| no-op | 0.28 s | 0.28 s | 0.28 s | 0.28 s |
| one-line edit | 1.67 s | 3.35 s | **1.66 s** | **1.66 s** |
| exact revert | 1.67 s | 1.94 s | 1.66 s | **0.56 s** |
| second worktree | 7.01 s | 1.10 s (0.84-1.17) | 5.29 s | 1.11 s (1.10-1.39) |
| second worktree, CPU | 29.8 s | **1.70 s** | 13.0 s | 2.32 s |
| disk after both checkouts, clone-aware | 870 MB | **398 MB** | 679 MB | 522 MB |
| test binaries with line info from the workspace root | 3/3 | 0/3 | 3/3 | 3/3 |
| tests passing | 149 | 149 | 149 | 149 |

Where Cargo Slim wins: a one-line edit (2.0x faster than Forge, whose
edit phase took longer than stock Cargo's),
an exact revert (3.5x: the old outputs come back from the store) and
debugging (every restored binary keeps its line information).

Where it does not, yet:

- **Second worktree:** a tie on wall time (an interleaved rerun of three
  pairs gave 0.86-0.97 s against Forge's 0.85-1.52 s), with 0.6 s more CPU:
  every restored byte and every source input is re-hashed, and macOS
  binaries are rewritten and re-signed. Both pay macOS's first-launch check
  for every restored build script and test binary.
- **Disk:** Forge's target directories are smaller because the crates its
  backend compiles carry no debug information (see below); its incremental
  directory is also smaller. With the same debug information this is not a
  like-for-like number.
- **Cold:** Forge's own code generator is faster than LLVM; with stock
  rustc a cold build costs stock's time plus storing.

## Findings about Forge

- An explicit `CARGO_INCREMENTAL=1` (the bench sets it for every variant, as
  it is Cargo's default for the test profile) makes Forge compile workspace
  crates itself: a second checkout restored 79 units and compiled 7 in
  4.73 s, against 86 restored in 0.86 s without it. The bench leaves the
  variable unset for Forge, which is the same Cargo setting.
- With mise's `cc` shim on `PATH`, Forge fails to link build scripts
  (`mise ERROR shim fallback recursion detected for cc`). The benchmark runs
  every variant with a plain `PATH`.
- Crates Forge compiles with its own backend carry no debug information: a
  `profile.test.debug=2` test binary's debug map lists only the standard
  library's objects, and lldb sets a breakpoint on the test harness's `main`
  without a file and line. Crates it hands to LLVM (the explicit-incremental
  case above) name their objects relative to `target/`
  (`-Wl,-oso_prefix`), so lldb started from the workspace root finds no line
  information. Stock Cargo and Cargo Slim, including restored binaries, give
  `at sync_mutex.rs:1` from any directory.

## Limits

- Relocatable mode is opt-in: workspace crates record paths relative to the
  workspace root (as `--remap-path-prefix` does), and linked units are
  re-signed on restore.
- The Mach-O rewrite handles the thin, ld64-shaped layout rustc produces on
  macOS; anything else is not stored (`macho-layout`) and compiles as usual.
  On Linux linked units keep their absolute paths, so they hit only in the
  checkout that stored them; an ELF rewrite is open.
- Incremental state is not cached: a hit restores the unit's outputs, and
  the next edit of that crate compiles it from scratch in that checkout.
- Every restored macOS executable pays the system's first-launch check
  (0.1-0.5 s on the machine above, measured on fresh clones of the same
  bytes); Forge's restored binaries pay it too.
- Forge's cold build uses its own backend; with stock rustc, Cargo Slim's
  cold build is stock's plus the cost of storing.

## Reproduce

```sh
(cd zig && zig build -Drelease)
env PATH=$HOME/.cargo/bin:/usr/bin:/bin:/usr/sbin:/sbin RUSTUP_HOME=<forge rustup home> \
  zig/zig-out/bin/cargo-slim-bench run --source-repo <tokio clone> \
  --registry <registry snapshot> --toolchain 1.100.1 --repeats 3 \
  --variants stock,slim,slim-reloc,forge --forge-home <FORGE_HOME> \
  --output docs/forge-vs-slim-2026-12-07.json
zig/zig-out/bin/cargo-slim-bench report docs/forge-vs-slim-2026-12-07.json
```

`<FORGE_HOME>` is a Forge release unpacked and set up with `forge setup` for
rustc 1.100.1; each run copies it without its store.
