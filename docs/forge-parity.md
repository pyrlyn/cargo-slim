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
  replaced by clones of them, and with `--relocate` the objects of rustc's
  finished incremental session are compressed in place (its dependency
  graph and query cache are not: the next compile reads them back, and
  decoding them made a one-line edit of tokio 0.2 s slower for 53 MB). Every reader sees the plain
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
[forge-vs-slim-2026-12-07.md](forge-vs-slim-2026-12-07.md), raw runs:
[forge-vs-slim-2026-12-07.json](forge-vs-slim-2026-12-07.json).

| Phase | stock | Forge 0.1.5 | Cargo Slim | Cargo Slim `--relocate` |
|---|---|---|---|---|
| cold | 9.90 s | **9.75 s** | 10.35 s | 11.13 s |
| cold, CPU | 45.4 s | **38.0 s** | 48.1 s | 50.7 s |
| no-op | 0.18 s | 0.29 s | 0.25 s | 0.19 s |
| one-line edit | **1.78 s** | 4.64 s | 1.85 s | 2.26 s |
| one-line edit, CPU | **3.44 s** | 6.86 s | 3.46 s | 3.96 s |
| exact revert | 1.79 s | 2.16 s | 1.72 s | **0.48 s** |
| second worktree | 10.08 s | 1.21 s (1.10-1.29) | 7.14 s | 1.28 s (1.18-1.48) |
| second worktree, CPU | 46.5 s | 2.49 s | 19.0 s | **2.38 s** |
| disk after the cold build, clone-aware | 436 MB | 232 MB | 295 MB | **217 MB** |
| disk added by the second checkout, clone-aware | 436 MB | **4 MB** | 241 MB | 7 MB |
| disk after all phases, clone-aware | 871 MB | 398 MB | 534 MB | **242 MB** |
| test binaries with line info from the workspace root | 3/3 | 0/3 | 3/3 | 3/3 |
| tests passing | 149 | 149 | 149 | 149 |

The machine carried other builds during this run (load 15-17) and was
slower for every variant than in the run before it (stock cold 9.9 s and
45 s of CPU, against 7.3 s and 31 s), so compare columns, not runs. CPU
includes the stores that outlive their wrapper. Wall times in earlier
revisions of this page were taken at the harness's next 250 ms memory
sample and so rounded up to multiples of about 0.28 s; they are now taken
around the build itself.

Where Cargo Slim wins:

- **Disk**, with full debug information: 242 MB against Forge's 398 MB
  after all phases (39% less), and 217 MB against 232 MB after the cold
  build. Store blobs, the outputs cloned from them and the objects of
  rustc's incremental session are kept in APFS transparent compression;
  debug info compresses about threefold. Compressing the session's
  dependency graph and query cache too brought these to 192 MB and 165 MB,
  and was dropped for edit time.
- **Editing**: a one-line edit is 2x faster than Forge's (whose edit phase
  takes longer than stock Cargo's), and it is stored, so the same edit in
  another worktree is restored rather than compiled; an exact revert is
  4.5x faster (the old outputs come back from the store).
- **Debugging**: every restored binary keeps its line information.

Level with Forge:

- **Second worktree:** 1.28 s against 1.21 s with overlapping ranges, and
  2.38 s of CPU against 2.49 s.

Where it does not:

- **Cold and edit time against stock Cargo:** in this run a cold build
  takes 1.2 s longer and a one-line edit 0.5 s longer. Storing no longer
  holds Cargo up, and with the session's dependency graph and query cache
  left plain rustc recompiles tokio as fast as under stock Cargo (1.08 s
  against 1.05 s in Cargo's own unit timings, measured apart from this
  run). What remains in an edit: each test binary links up to 0.05 s slower
  from compressed rlibs and objects, the stores `cargo-slim` waits for at
  the end take 0.1-0.15 s for a test binary, and the tokio store competes
  with the links for CPU on a loaded machine.
- **Cold time against Forge:** its own code generator is faster than LLVM.
- **Disk added by a second checkout:** 7 MB (compressed, rewritten debug
  maps and signatures) against Forge's 4 MB.
- **A hit still reads back every rewritten binary.** Over half of the time
  the 84 hits of a second checkout take together goes into reading 17
  freshly written Mach-O files back for comparison, at 40-100 MB/s: the
  first read of any new file on this host is slow (5-40 ms for 5.6 MB,
  1-4 ms afterwards), which points at its endpoint-security scanner rather
  than at decompression. `cargo-slim` now warns about it.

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
