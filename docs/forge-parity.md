---
title: "Cargo Slim versus Forge: cache speed, disk and tooling"
tags:
  - cargo-slim
  - research
---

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
  place; a restore writes this checkout's paths back and regenerates the
  ad-hoc signature (`zig/src/macho.zig`). Rewritten strings are blanked in
  place and appended to the string table, so every other string keeps its
  offset. lldb and dsymutil then resolve the debug map from any directory,
  exactly as for a stock build.
- **Compression.** On macOS, blobs of 32 KiB and more are written in APFS
  transparent compression (LZBITMAP chunks in the resource fork, decmpfs
  type 14, encoded with the system's libcompression; LZFSE saves 5% more
  but is 2.5x slower to encode and 2.3x slower to decode); compiled outputs are then
  replaced by clones of them, and with `--relocate` rustc's finished
  incremental session is compressed in place. Every reader sees the plain
  bytes. Each compressed file is read back through the kernel and compared
  before it is used; `CARGO_SLIM_COMPRESS=0` turns it off
  (`zig/src/compress.zig`).
- **Shared blocks.** A rewritten binary reuses its blob's unchanged
  compressed chunks (without compression: it is cloned from the blob and
  only the 4 KiB blocks that differ are written), so it does not take its
  whole size again. Outputs that do not exist yet are
  cloned straight to their final name, without a rename. A hit restored over
  an earlier build of the same unit removes that build's other codegen-unit
  objects.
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
- **Stores off the critical path.** Under `cargo-slim` the wrapper forks
  once rustc has exited: Cargo gets rustc's status and starts the unit's
  dependents, and the child hashes, compresses and stores the outputs.
  `cargo-slim` waits for every such child before it exits, so its wall time
  includes them. The child stores only files that are still the ones rustc
  left, holds a per-unit lock that a later compile or restore of the unit
  waits for, and swaps each output with its shared copy atomically, undoing
  the swap if the file it displaced is not the one it read. A unit whose
  input was modified after its compile started is not stored.
  `CARGO_SLIM_DETACH=0` stores in the wrapper, as before.
- **No loose library objects.** With `split-debuginfo=unpacked` rustc keeps
  every object of a library beside its `.rlib`; a linked binary's debug map
  names the archive's members instead (215 entries into `libtokio-*.rlib`
  in a Tokio test binary, none at a loose tokio object). On macOS those
  loose copies are no longer stored or restored, and are removed once the
  unit is stored: about half of the files a second checkout used to clone.
- **C objects from build scripts** (`cargo-slim --cc-cache`, Zig only,
  opt-in). `cargo-slim-cc` stands in for `cc`, `c++`, `gcc`, `g++`, `clang`
  and `clang++` on `PATH` (`zig/src/native.zig`, `zig/src/ccwrap.zig`). A
  compile of one C or C++ source to one object is keyed by what the
  compiler prints about itself under `-v` (version, target, install
  directory: on macOS `/usr/bin/cc` never changes while the Xcode behind it
  does), the options that reach code generation, the working directory,
  the compiler's own environment variables, the preprocessed text and the
  bytes of every file its line markers name. `-D`, `-I` and the other
  preprocessor options stay out of the key, since their effect is in the
  text: an include path into the build directory differs per checkout
  while the headers found are the same. The object and the compiler's
  output live in the same store as rustc units, so `verify`, `prune` and
  `du` cover them, blobs are compressed and objects are clones of them.
  Options are taken from an allow list; a compile with any other option
  (a dependency file, coverage, a plugin, a precompiled header, `-g3`,
  several sources) is passed to the real compiler. An object is not stored
  when a file it was compiled from changed meanwhile. When nothing like a
  compile was stored before, the compiler starts at once and the key is
  worked out beside it (macOS only, where file times tell a write before
  the compiler started from one after), so a first build waits for the
  preprocessor only in CPU time. A unit's key is unchanged: the rustc
  wrapper takes the links off `PATH` again.
- **Found by running on Linux.** Where Cargo cannot clone a binary into
  the target directory it hard-links it, which moves the file's ctime as a
  write does: a store that had left its wrapper then refused the binary as
  `output-changed` on XFS and Btrfs, so linked units were never stored
  there. The clone is now proven by reading it back when the ctime moved.
  And the store's secret was created empty and then written: a wrapper
  started at the same moment as the first one could read it empty and skip
  the cache for its unit (`store-secret`). It is now linked into place
  whole, in the Python wrapper too.
- **Tools.** `cargo-slim --doctor` checks the wrapper, Cargo and rustc, a
  foreign `RUSTC_WRAPPER`, the store's ownership and mode, a verified clone,
  the store's volume and the macOS developer directory, and exits 1 on any
  failure. It also warns when the first read of a new file in the store or
  in `./target` is many times slower than the second, the mark of a scanner
  inspecting new files; `cargo-slim` makes the same check once a day per
  store after a build (`zig/src/scan.zig`). `cargo-slim-store du PATH...` reports clone-aware disk use for
  target directories next to the store. Forge's `store gc` and `verify`
  already have equivalents (`prune`, `verify`), as do `timings` and
  `explain`.
- **Harness.** `cargo-slim-bench` gained variants `slim-reloc` and `forge`
  and an lldb line-info check run from the workspace root.

## Head-to-head

Pinned Tokio (`--features full`, tests `sync_mutex`, `sync_semaphore`,
`sync_mpsc`, `profile.test.debug=2`), rustc 1.100.1, Apple M3 Max, `-j 8`,
3 repeats in alternating order, medians. Full report:
[[forge-vs-slim-2026-12-07]], raw runs:
[forge-vs-slim-2026-12-07.json](forge-vs-slim-2026-12-07.json).

| Phase | stock | Forge 0.1.5 | Cargo Slim | Cargo Slim `--relocate` |
|---|---|---|---|---|
| cold | 7.27 s | **6.87 s** | 7.55 s | 8.32 s |
| cold, CPU | 30.8 s | **26.1 s** | 33.6 s | 36.1 s |
| no-op | 0.12 s | 0.19 s | 0.18 s | 0.17 s |
| one-line edit | 1.66 s | 3.69 s | **1.55 s** | 2.15 s |
| one-line edit, CPU | 2.81 s | 5.27 s | **2.77 s** | 3.93 s |
| exact revert | 1.60 s | 1.98 s | 1.64 s | **0.38 s** |
| second worktree | 7.33 s | 1.03 s | 5.97 s | **0.96 s** (0.93-1.44) |
| second worktree, CPU | 30.8 s | **1.80 s** | 13.9 s | 1.85 s |
| disk after the cold build, clone-aware | 436 MB | 232 MB | 294 MB | **165 MB** |
| disk added by the second checkout, clone-aware | 436 MB | **4 MB** | 242 MB | 7 MB |
| disk after all phases, clone-aware | 870 MB | 398 MB | 534 MB | **192 MB** |
| test binaries with line info from the workspace root | 3/3 | 0/3 | 3/3 | 3/3 |
| tests passing | 149 | 149 | 149 | 149 |

The machine carried other builds during this run (load 8-19), so wall
times are noisy; CPU and disk are much less affected. The run predates the
scanner check, which adds one probe of a few milliseconds per store and
day. CPU includes the stores that outlive their wrapper. Wall times in earlier revisions of this
page were taken at the harness's next 250 ms memory sample and so rounded
up to multiples of about 0.28 s; they are now taken around the build
itself.

Where Cargo Slim wins:

- **Disk**, with full debug information: 192 MB against Forge's 398 MB
  after all phases (52% less), and 165 MB against 232 MB after the cold
  build. Store blobs, the outputs cloned from them and rustc's incremental
  session are kept in APFS transparent compression; debug info compresses
  about threefold.
- **Editing**: a one-line edit is 1.7x faster than Forge's (whose edit phase
  takes longer than stock Cargo's), and it is stored, so the same edit in
  another worktree is restored rather than compiled; an exact revert is
  5x faster (the old outputs come back from the store).
- **Second worktree:** 0.96 s against 1.03 s, though one of three runs took
  1.44 s; CPU is level (1.85 s against 1.80 s).
- **Debugging**: every restored binary keeps its line information.

Where it does not:

- **Cold and edit time against stock Cargo:** a cold build takes 1.0 s
  longer and a one-line edit 0.5 s longer. Storing no longer holds Cargo
  up; what remains is mostly the price of compression on the read side.
  In a one-line edit rustc takes about 0.24 s longer to recompile tokio
  from a compressed incremental session and each test binary about 0.12 s
  longer to link from compressed rlibs and objects, than with
  `CARGO_SLIM_COMPRESS=0` (1.25-1.31 s against 1.10-1.12 s, and 0.37-0.50 s
  against 0.26-0.45 s, in Cargo's own unit timings). The rest is the stores
  `cargo-slim` waits for at the end, 0.1-0.15 s for a test binary.
  Leaving the session's dependency graph and query cache plain was tried:
  tokio then recompiles as fast as under stock Cargo (1.08 s against
  1.05 s), for 50 MB more disk after all phases (242 MB); the head-to-head
  edit phase stayed 0.5 s behind stock, and disk was preferred.
- **Cold time against Forge:** its own code generator is faster than LLVM.
- **Disk added by a second checkout:** 7 MB (compressed, rewritten debug
  maps and signatures) against Forge's 4 MB.
- **A hit still reads back every rewritten binary.** Over half of the time
  the 84 hits of a second checkout take together goes into reading 17
  freshly written Mach-O files back for comparison, at 40-100 MB/s: the
  first read of any new file on this host is slow (5-40 ms for 5.6 MB,
  1-4 ms afterwards), which points at its endpoint-security scanner rather
  than at decompression. `cargo-slim` now warns about it.

## C sources in build scripts

A vendored crate compiles 24 generated C files (400 functions each)
through `cc` 1.12.0 in its build script, as a `-sys` crate from the
registry does; one checkout is built cold, then a second one that shares
the cache. rustc 1.100.1, Apple clang 21.0.0, `-j 8`, 3 repeats in
alternating order, medians (host load about 12). Raw runs:
[forge-vs-slim-cc-2026-12-07.json](forge-vs-slim-cc-2026-12-07.json).

| | stock | Forge 0.1.5 | Cargo Slim `--relocate` | with `--cc-cache` |
|---|---|---|---|---|
| cold | 4.68 s | 7.25 s | 4.79 s | 5.31 s |
| cold, CPU | 4.23 s | 5.11 s | 4.35 s | 5.38 s |
| second checkout | 4.55 s | **2.06 s** (2.02-2.41) | 4.00 s | 2.18 s (2.09-2.40) |
| second checkout, CPU | 4.19 s | **1.25 s** | 3.22 s | 1.54 s |
| both checkouts and the cache on disk, clone-aware | 57.5 MB | 118.1 MB | 51.0 MB | **41.2 MB** |
| C compiles answered from the cache in the second checkout | - | not reported | 0 of 24 | 24 of 24 |

CPU is that of the processes each command waited for; stores that outlive
their rustc wrapper are not in it. Every variant's binary prints the same
result in both checkouts.

- **Second checkout:** level with Forge in time (the ranges overlap) and
  twice as fast as without the C cache; Forge uses 0.3 s less CPU. A hit
  takes 40-50 ms, of which 36 ms is the compiler preprocessing the source
  (`cc -E`, through `xcrun`) and the rest hashing the 97 files it read and
  cloning the object. Another 0.75 s of the build script is not compiling:
  the `cc` crate probing the compiler and `ar` writing the archive. The
  preprocessor runs on every hit by choice: a cache that trusts a recorded
  list of headers instead cannot see a new header that would now be found
  first (ccache's direct mode has this caveat: manual 4.14.4, "The direct
  mode").
- **Cold:** 0.5 s behind `--relocate` alone and 1.9 s ahead of Forge. The
  compiler starts before the key is known, so what the cache adds is one
  preprocessor run per source in CPU and about 14 ms per source in time.
- **Disk:** 41 MB against Forge's 118 MB; objects in the build directories
  are clones of compressed blobs.
- Two of the 26 C compiles per build are the `cc` crate's own flag probe,
  whose source lies in the build directory: its path differs per checkout,
  so it is compiled in each.
- The crate that links the C library and the binary are compiled in every
  checkout (`native-link-inputs`: 0.05 s and 0.12 s here): the unit cache
  does not key on the libraries a `-L` directory holds.

On Linux (a Lima VM: Ubuntu 26.04, kernel 7.0.0, aarch64, 4 CPUs,
Ubuntu's rustc 1.93.1 and GCC 15.2.0, XFS with reflink, `-j 4`, 3 repeats,
medians) the same workload, without Forge. Raw runs:
[slim-cc-linux-2026-12-07.json](slim-cc-linux-2026-12-07.json).

| | stock | Cargo Slim `--relocate` | with `--cc-cache` |
|---|---|---|---|
| cold | 5.29 s | 5.26 s | 5.73 s |
| second checkout | 5.22 s | 4.39 s | **0.84 s** |
| second checkout, CPU | 5.59 s | 4.38 s | **0.92 s** |
| C compiles answered from the cache in the second checkout | - | 0 of 24 | 24 of 24 |

The compiler is not started ahead of the key there, so a cold build pays
the preprocessor in time as well (0.5 s). Disk is not compared: when
this was measured, the physical-size column counted reflinked extents once
per file on Linux. It now counts them once ([[cache-diagnostics#Safe limits]]).
`tests/test_cc_cache.py` passes there on XFS, Btrfs and ext4 with GCC as
`cc`, and on XFS and ext4 with clang as `cc`.

ccache and sccache were considered instead of new code. Both keep a cache
of their own, outside the store and its `verify`, `prune` and `du`; neither
comes with Cargo Slim; ccache can clone objects out of its cache or
compress them, not both (manual 4.14.4, `file_clone`: "Files stored by
cloning cannot be compressed"), and by default tells compilers apart by
size and modification time (`compiler_check`), which `/usr/bin/cc` keeps
across Xcode updates. Source: `doc/manual.adoc` at tag `v4.14.4` of
https://github.com/ccache/ccache, read 2026-12-07.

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
  On Linux a linked unit needs no rewrite: with the workspace root
  remapped, the binaries, build scripts and proc macros of the test
  workspace hold no checkout path and are restored as they are in a second
  checkout (aarch64: XFS, Btrfs and ext4, rustc 1.93.1; x86_64: XFS and
  ext4, rustc 1.99.1).
- Incremental state is not cached: a hit restores the unit's outputs, and
  the next edit of that crate compiles it from scratch in that checkout.
- Every restored macOS executable pays the system's first-launch check
  (0.1-0.5 s on the machine above, measured on fresh clones of the same
  bytes); Forge's restored binaries pay it too.
- Forge's cold build uses its own backend; with stock rustc, Cargo Slim's
  cold build is stock's plus the cost of storing.
- The C object cache covers compilers found by name on `PATH`. A build
  told a compiler's path (`CC=/usr/bin/clang`), or one that runs `zig cc`
  or another driver, is not seen. Its key holds the compiler's own
  variables (`SDKROOT`, `*_DEPLOYMENT_TARGET`, `CPATH` and the like), not
  the whole environment as a rustc unit's does. A source in the build
  directory, or one compiled from a workspace path, hits only in the
  checkout that stored it: the working directory and the names in the
  preprocessed text are part of the key. Checked with Apple clang on
  macOS and with GCC 15.2.0 and clang 21.1.8 on Linux (aarch64); build
  scripts that drive `make` or `cmake` were not tried.
- Compression is macOS (APFS) only; on Linux blobs and outputs share
  blocks through reflink but are not compressed. `cargo-slim-store du`
  counts a compressed file's blocks once per content, which matches the
  clones the wrapper makes. Files read through compression cost a little
  CPU on first read (LZBITMAP decodes at about 3.7 GB/s per core).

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

The C workload:

```sh
env PATH=$HOME/.cargo/bin:/usr/bin:/bin:/usr/sbin:/sbin RUSTUP_HOME=<forge rustup home> \
  python3 scripts/bench_cc_cache.py --zig-bin zig/zig-out/bin \
  --registry <registry snapshot> --toolchain 1.100.1 --repeats 3 \
  --variants stock,slim,slim-cc,forge --forge-home <FORGE_HOME> \
  --output docs/forge-vs-slim-cc-2026-12-07.json
```

The registry snapshot must hold the `cc`, `shlex` and `find-msvc-tools`
crates; the C sources are generated.
