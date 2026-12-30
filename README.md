> [!WARNING]
> **In development.** This project has no stable release yet.

<h1><picture><source media="(prefers-color-scheme: dark)" srcset="assets/logo-dark.svg"><img src="assets/logo.svg" width="32" height="32" align="absmiddle" alt=""></picture> cargo-slim</h1>

Cargo Slim is an experimental local cache and disk-usage toolkit for Rust builds.
Start with **stock Cargo and rustc**: the wrapper can control debug information
per invocation, and the opt-in local cache reuses completed compilation outputs.
The separate D2 research patch requires patched Cargo and uses a hard-linked
generation store. Neither path requires ZRust. For the optional ZRust driver and its separate prepared-set cache, see [ZRust integration](docs/zrust-integration.md).

## Get Cargo Slim

The project is available as [source on GitHub](https://github.com/pyrlyn/cargo-slim). There is no
published installer or verified binary release. Start with the Python wrapper from the source checkout
(Python standard library only), or build the optional Zig binaries. See the [quick start below](#quick-start-with-stock-cargo)
and [installation status](docs/Status.md).

## Benchmarks on pinned Tokio

[Stock Cargo 1.100.0 unit-cache comparison](docs/stock-vs-slim-2026-12-06.md):
five paired repeats, test profile with incremental compilation and full debug
info, on a shared host. Ratios below compare Slim to stock in the same repeat.

| Scenario | Median result |
| --- | --- |
| Cold build | 1.13× stock wall time |
| In-place edit / revert | 1.00× / 1.02× stock wall time |
| Warm no-op | 0.29 s stock / 0.28 s Slim (absolute medians) |
| Second checkout | 0.87× stock wall time; all 64 library units hit |
| Two checkouts plus store, physical disk use | 869.9 MB stock / 677.8 MB APFS clone / 1,068.8 MB copy fallback |

The separate [archive lifecycle experiment](docs/technical-decision-2026-12-03.md)
measured 433.42 MB logical / 438.44 MB allocated **live** versus 136.98 MB
logical / 147.72 MB allocated for the parked archive, manifest and state.
The latter excludes the registry and source, and is not an active-build result.

The [Dec 16 D2 test-binary experiment](docs/test-binary-growth-2026-12-16.md)
is separate: for the 20-test fixture, combined target and generation-store
size grew from 1.020 to 4.079 MB across 100 unique edits; the stock comparison
stayed at 1.019 MB. This is not a claim that the live target quadrupled.

## Quick start with stock Cargo

From a checkout, use the Python wrapper or build the native tools with Zig
0.17.1. The optional `mise.toml` pins both tools for development.

```sh
python3 scripts/cargo_slim.py --debug inherit -- build
(cd zig && zig build -Drelease)
zig/zig-out/bin/cargo-slim --doctor
```

The wrapper leaves caching off unless requested. The native store tool can
show disk use and preview pruning before applying it. The historical D2
configuration and its measurements are described separately below.

## Stock Cargo tools

### Control debug information per invocation

`scripts/cargo_slim.py` forwards to `cargo` on PATH (or an explicit executable
with `--cargo`). By default, `--debug inherit` passes through the original
command and respects the project's Cargo profile without editing configuration.

```sh
python3 scripts/cargo_slim.py --debug inherit -- build
python3 scripts/cargo_slim.py --debug full -- test
python3 scripts/cargo_slim.py --debug off -- build --release
python3 scripts/cargo_slim.py --debug line-tables-only -- build --profile my-profile
```

The explicit modes pass a Cargo CLI config for the selected profile:
`full` = `debug=2`, `off` = `debug=0`, `line-tables-only` = line tables
without full type/variable information. Supported commands are `build`,
`check`, `run`, `rustc`, `test`, and `bench` (including `+toolchain`,
`--release`/`-r`, and `--profile`). Put Cargo flags after the subcommand; values
after Cargo's own `--` belong to the test/program/compiler, not the wrapper.
The wrapper changes only the chosen profile's debug setting; intentional
package/build overrides or explicit rustc flags may take precedence.
No automatic changes to `incremental`, optimization, features, or global
Cargo settings are made. For other Cargo commands use `inherit`.

### Reuse dependency units across checkouts (opt-in)

```sh
python3 scripts/cargo_slim.py --cache local -- build
python3 scripts/cargo_slim.py --cache local --store /path/to/store -- test
```

A `RUSTC_WRAPPER` reuses completed library units (typically registry
dependencies) between independent checkouts and worktrees, keyed by
toolchain, arguments, environment, dependency artifacts and every input file
rustc reported. Cargo's own fingerprints and scheduling are unchanged; workspace
members stay incremental and are never cached. It refuses to replace an
existing `RUSTC_WRAPPER`. Design, guarantees and limits:
[docs/unit-cache.md](docs/unit-cache.md).
On APFS the store and restored outputs share blocks through `clonefile`
(never hard links); elsewhere bytes are copied: [docs/apfs-clone.md](docs/apfs-clone.md).

Inspect and maintain the store with `scripts/slim_store.py` (`stats`, read-only
`verify`, `explain`, `timings`, previewed `prune`). Compare against stock Cargo
with `scripts/bench_cache.py`. See [docs/cache-diagnostics.md](docs/cache-diagnostics.md)
and the [pinned Tokio results](docs/stock-vs-slim-2026-12-06.md).

Native binaries (Zig 0.17.1, no Python at build time) replace the scripts one
to one and share the same store:

```sh
(cd zig && zig build -Drelease)          # zig/zig-out/bin/
zig/zig-out/bin/cargo-slim --cache local -- build
zig/zig-out/bin/cargo-slim-store stats
```

`cargo-slim` sets `RUSTC_WRAPPER` to the `cargo-slim-rustc` next to it. On
Linux, restores use `ioctl(FICLONE)` (Btrfs, XFS with reflink) and fall back
to a verified copy elsewhere. See [docs/zig-port.md](docs/zig-port.md).

The native binaries also have a relocatable mode and two checks:

```sh
zig/zig-out/bin/cargo-slim --cache local --relocate -- test   # reuse every unit
zig/zig-out/bin/cargo-slim --cache local --cc-cache -- build  # reuse C objects too
zig/zig-out/bin/cargo-slim --doctor                           # is the setup sound?
zig/zig-out/bin/cargo-slim-store du target ../other/target    # clone-aware disk use
zig/zig-out/bin/cargo-slim-store report . ../other            # where space goes, what the store saved
zig/zig-out/bin/cargo-slim-store prune --budget 5GB           # plan; add --apply to delete
```

`--relocate` also reuses workspace crates, incremental units and linked units
(test binaries, bins, build scripts, proc macros) between checkouts. Workspace
crates are compiled with their root remapped to `.`, and restored macOS
binaries get this checkout's object paths written back into their debug map
and are re-signed, so lldb finds source lines from any directory. It is
opt-in because it changes the paths rustc records for workspace crates.

On macOS the native wrapper keeps large store blobs in APFS transparent
compression (LZBITMAP, decoded by the kernel) and replaces
the compiled outputs with clones of them; with `--relocate` it also
compresses rustc's finished incremental session. Readers see the plain
bytes; every compressed file is read back and compared before it is used.
`CARGO_SLIM_COMPRESS=0` turns this off.
With unpacked debug info rustc also leaves every object of a library beside
its `.rlib`, which already holds them and is where a linked binary's debug
map looks: the native wrapper neither stores nor restores those loose
copies and removes them once the unit is stored.

Under `cargo-slim` the native wrapper returns to Cargo as soon as rustc
exits and stores the unit from a process of its own, so dependents start
without waiting for hashing and compression; `cargo-slim` exits only when
every unit of the build is in the store. `CARGO_SLIM_DETACH=0` stores each
unit before its wrapper returns, as a bare `RUSTC_WRAPPER` always does.

`--cc-cache` also reuses the objects that build scripts compile from C and
C++. Cargo runs a build script again in every checkout, and the script
compiles the same sources again; the unit cache never sees it. `cargo-slim`
then puts `cargo-slim-cc` first on `PATH` under the names `cc`, `c++`,
`gcc`, `g++`, `clang` and `clang++`, where the `cc` crate and anything else
that looks its compiler up by name finds it. A compile of one source to one
object, written with options it knows, is keyed by the compiler's own
report of its version and target, those options, the preprocessed source
and the bytes of every file the preprocessor read: a hit costs one run of
the preprocessor, and the object is cloned from the store with the
warnings the compiler printed. Everything else (links, dependency files,
coverage, precompiled headers, assembly, an option it does not know) goes
to the real compiler untouched. A build script told the compiler's path
(`CC=/usr/bin/clang`) does not go through it; `--doctor` says so.

An antivirus or endpoint-security scanner that inspects every new file
slows each restore: the first read of a restored binary waits for it.
Once a day per store `cargo-slim` times the first and the second read of a
new file there and warns when the first is many times slower; `--doctor`
does the same for the store and `./target`. The cure is to exclude the
store and your target directories from the scanner.
`CARGO_SLIM_SCAN_CHECK=0` turns the check after builds off.
Results against [Forge](https://github.com/0xtlt/forge):
[docs/forge-parity.md](docs/forge-parity.md).

### Managed-store interface preview

Experimental `scripts/managed_store.py` exposes explicit init/status/plan for
new empty private roots only; park, restore, build and run are blocked dry-runs.
It does not enroll real workspaces, invoke Cargo or delete/modify user caches.
See the [preview and safety contract](docs/managed-store-preview.md).
The separate [generated-fixture build/test CLI](docs/managed-fixture-store-2026-12-03.md)
can execute only the immutable, tool-created dependency-free example with
a persistent private capability. No real-workspace enrollment or cache
park/release is enabled.

### Read-only incremental storage probe

After an ordinary build is fully finished and no process is writing the
artifacts, measure whole-file gzip/xz compression and verify each decoded file's
SHA-256 without replacing any artifacts:

```sh
python3 scripts/probe_incremental.py target/debug/incremental --codec gzip-5 --codec xz-1
```

On Cargo 1.100+, intermediate artifacts may be under a separate build-dir;
point the probe at the actual `<build-dir>/debug/incremental` if distinct.
The probe is not a restore tool: it excludes finalized directory names,
sibling lock files, object and metadata work products.

The result counts the named rustc binary cache files once per inode and reports
compressed payload bytes, compress/hash and restore/hash timings, and per-kind
totals. It excludes the persistent store index, filesystem overhead, object
files and any live uncompressed materialization, so it cannot prove a reduced
working directory. It leaves the source untouched and discards its temporary
compressed streams. No external Python package is needed.

### Isolated stock benchmark

```sh
python3 scripts/bench_stock.py --toolchain 1.100.0 --repeats 3 --functions 64
```

This bounded dependency-free workspace benchmark compares all four debug
modes across clean, warm, edit and exact revert with incremental compilation
enabled, verifies every executable checksum, checks Cargo freshness, and
counts target bytes without modifying any existing source or cache.
It selects only an already installed toolchain and runs one offline Cargo job.
Pass `--separate-build-dir` to measure both artifact roots (hardlink-aware
union) on Cargo versions supporting the setting.
See the [first stock microfixture baseline](docs/stock-microfixture-2026-12-03.md).
The fixture is not a representative application or a peak-disk measurement.

### Bounded stock Tokio baseline

With a local checkout containing the pinned Tokio revision and an already
populated Cargo registry (copied into scratch, never modified):

```sh
nice -n 15 python3 scripts/bench_tokio_stock.py \
  --source-repo /path/to/tokio-checkout --registry "$HOME/.cargo/registry" \
  --toolchain 1.100.0 --jobs 1
```

The offline/locked test subset retains full debug and incremental compilation,
counts separate build-dir and target-dir, checks selected test executables
after each phase, and bounds its own scratch footprint. See the
[first stock Tokio subset baseline](docs/stock-tokio-subset-2026-12-03.md).
It is not a full Tokio run or a demonstrated 200 MB solution.

The optional `--archive-restore` experiment compares actual verified whole
artifact archives and same-path restoration in the same isolated fixture.
Use a new `--checkpoint /path/to/progress.jsonl` to retain validated phases
if a later build fails. ZIP zstd is selected only when supported by the
already installed Python, otherwise deflate is used. See the
[full stock archive experiment](docs/stock-tokio-archive-2026-12-03.md):
136.35 MB zstd archive from 433.45 MB of live artifacts, exact same-path
restoration and tested incremental reuse. Archive-only bytes do not
establish a reduced active target.

### Scratch-only full session archive experiment

```sh
python3 scripts/bench_session_archive.py --toolchain 1.100.0 --functions 16
```

The experiment archives both complete, **closed** fixture artifact directories
into a ZIP, preserves exact finalized session and sibling lock names, verifies
modes, mtimes, file hashes and internal hardlinks, then restores to a fresh
staging directory. It retains the original scratch artifacts and publishes
the verified trees at their original scratch paths before testing incremental
reuse. No user cache paths are accepted; there is no generic restore command.
See the [measured session archive contract](docs/stock-session-archive-2026-12-03.md).
Python 3.11+ is required for this experiment.

### Read-only artifact/reference inventory

```sh
python3 scripts/artifact_inventory.py --target-dir /path/to/target \
  --build-dir /path/to/build --debug-binary /path/to/target/debug/app
```

For quiescent artifact roots, count unique inodes across both directories,
inspect explicitly selected Mach-O debug maps and incremental sessions,
and estimate bounded whole-file and whole-section payload redundancy.
The [measured inventory](docs/artifact-inventory-2026-12-03.md) found
copied final outputs in a tiny native application but little exact-file
redundancy in a separate mixed-backend test-only target. It never marks
objects safe to delete, replace or hardlink; section and file estimates
are non-additive. Reproduce the tiny native fixture with
`python3 scripts/bench_inventory_stock.py --toolchain 1.100.0`.

### Owned scratch lifecycle prototype

```sh
python3 scripts/scratch_lifecycle.py --toolchain 1.100.0
python3 scripts/scratch_lifecycle.py --toolchain 1.100.0 --demonstrate-idle
```

This POSIX-only fixture never accepts arbitrary source/target/archive paths.
It uses an owned private temporary root, cooperative exclusive lock,
durable journal, exact verified archive and a single generation-directory
rename for both roots. The default retains the donor; only the explicit
idle fixture releases its own verified disposable donor, then restores
and checks reuse. See the [measured lifecycle and failure tests](docs/scratch-lifecycle-2026-12-03.md).
It is not a production cache eviction CLI or an active 200 MB solution.

The [same pinned stock Tokio three-suite lifecycle](docs/stock-tokio-owned-lifecycle-2026-12-03.md)
now demonstrates an actual owned idle store of 136.98 MB logical /
147.72 MB allocated, including manifest and journal, and successful
restore/edit/revert. Active artifacts still exceed 400 MB and the
whole scratch includes copied inputs. Run the separate bounded
`scripts/bench_tokio_lifecycle.py` only with its own scratch factory;
never pass an existing user target.

See the [stock speed and storage roadmap](docs/roadmap.md) for benchmark
scenarios, opt-in optimization choices, and the cache integrity plan.

Run the fast unit tests with:

```sh
python3 -m unittest discover -s tests -v
# Also run actual stock Cargo/rustc profile-flag checks (installed toolchain only):
CARGO_SLIM_RUN_STOCK_TEST=1 CARGO_SLIM_TEST_TOOLCHAIN=1.100.0 python3 -m unittest discover -s tests -v
```

### Test-binary growth over edit, recompile and run cycles

```sh
nice -n 15 python3 scripts/bench_test_binary_growth.py \
  --scratch ~/Grok/cargo-slim-growth/run \
  --patched-cargo ~/Grok/cargo-slim-bin/cargo --iterations 100
```

Generates a dependency-free crate with 20 or 50 seeded unit tests linked into
one test binary, then repeats edit, `cargo test --no-run --lib` and a direct
run of that binary, recording `target/`, the D2 store (hard links counted
once) and the binary size per iteration, for D2 and stock Cargo. With the
default store settings D2 grew about 300% because the store keeps three old
copies of the test binary; stock stayed flat. See the
[measured growth, root cause and reduction proposals](docs/test-binary-growth-2026-12-16.md).

## What D2 is

D2 is **not** a compilation backend. rustc still generates code with LLVM unless you opt into
Cranelift separately (this repository does not).

D2 is a patch to Cargo itself (`patches/slim-d2-nightly.patch`, and `patches/slim-d2.patch` for
Cargo 1.100):

- Fingerprints are hashes of source **contents**, not file mtimes.
- A generation store keeps earlier compile outputs per unit, hard-linked with `target/` (the live
  generation therefore costs no extra disk).
- When a file returns to content Cargo has already compiled (a revert), D2 restores the stored
  artifacts and does **not** run rustc.

Compared with stock Cargo, a revert is a restore rather than a recompile, the binary after rollback
is byte-identical (stock is not, on macOS), and the edit/revert cycle is about 2× faster. D2 alone
barely shrinks `target/`; the size win in the winner comes from nightly plus `incremental = false`
and `debug = 0`.

`d2nn` in the research notes is this same D2 patch, ported to nightly Cargo and run with nightly
rustc (`-Zembed-metadata=no`, which requires Cargo itself to be built with
`CFG_RELEASE_CHANNEL=nightly`).

The store is off unless both `CARGO_SLIM_D=1` and `CARGO_SLIM_D_STORE=<dir>` are set. In the
research benches, `D=1` was a shorthand that expanded to those two variables.

## Results (M3 Max, macOS, nightly-2026-11-24)

Size is the peak of `target/` plus the D store. Time is seconds per edit+revert cycle (20 cycles).
Tests were green and the binary after rollback was byte-identical.

| Variant | Workspace | Toggle (81 tests) |
| --- | --- | --- |
| **Winner: nightly D2 + incremental=off + debug=0** | **32.05 MB / 1.27 s** | **2.31 MB / 0.318 s** |
| Stock Cargo 1.100 | 49.86 MB / 2.772 s | 10.16 MB / 0.834 s |
| D2 on nightly, default profile | 39.28 MB / 1.306 s | 4.83 MB / 0.322 s |
| D2 + Cranelift + inc=off + debug=0 | 33.89 MB / 1.290 s | 2.53 MB / 0.319 s |
| Cranelift + inc=off + debug=0, no D2 | 26.31 MB / 1.695 s | 1.20 MB / 0.632 s |

### Cranelift: skip it

The fastest Cranelift configuration is the same winner settings on top of D2: 1.29 s and 33.9 MB
in the workspace — about 2% slower and 6% larger than the winner. Without D2, Cranelift is the
smallest on disk (26.3 MB) but 34% slower (1.695 s). LLVM with the same settings is equal or
slightly better; codegen is not the bottleneck on these fixtures. A Cranelift settings sweep
(opt-level, LLVM for deps, `debug = "line-tables-only"`, CGU=16) stayed within noise around 2.8 s;
CGU=1 was 2.71 s. On macOS Cranelift forces `panic=abort`, so a panicking test kills the whole test
binary.

### Why incremental is off

With D2 a revert never runs rustc, so the incremental cache is dead weight. The same winner with
incremental turned on was 35.95 MB in the workspace versus 32.05 MB, and 4.46 MB versus 2.31 MB on
the toggle fixture. Cycle time stayed within run-to-run noise.

## Build the patched Cargo

The winner uses the **nightly** patch against rust-lang/cargo commit `ae8f06eb4`.

```sh
export PATH=/opt/homebrew/bin:$HOME/.cargo/bin:$PATH
# apply patches/slim-d2-nightly.patch to a Cargo checkout at ae8f06eb4, then:
CFG_RELEASE_CHANNEL=nightly cargo +nightly-2026-11-24 build --release
# the binary is target/release/cargo
```

Or run the helper (it clones that revision if needed, applies the patch, and copies the binary
out). Point `--src` at a dedicated checkout, not an existing dirty tree:

```sh
python3 scripts/build_patched_cargo.py --src ~/Grok/cargo-slim-src --out ~/Grok/cargo-slim-bin/cargo
```

For Cargo 1.100, pass `--channel 1.100` (applies `patches/slim-d2.patch` to a `rust-1.100.0`
checkout and builds with `cargo +1.100.0`).

The toolchain pin is in `rust-toolchain.toml`: `nightly-2026-11-24`.

## Enable the winner in a project

Use the **patched** `cargo` binary, then turn the store on and apply the profile settings. A stock
Cargo ignores these environment variables.

```sh
export CARGO_SLIM_D=1
export CARGO_SLIM_D_STORE="$HOME/Grok/cargo-slim-store"   # any dedicated directory
```

Both must be set; otherwise the patch is a no-op and Cargo behaves as stock.

Copy the profile snippet from `examples/Cargo.toml`:

```toml
[profile.dev]
incremental = false
debug = 0
```

`examples/.cargo/config.toml` sets `[build] incremental = false` as the equivalent of
`CARGO_INCREMENTAL=0`. You can also set `CARGO_INCREMENTAL=0` and `CARGO_PROFILE_DEV_DEBUG=0` in
the environment. Do not enable Cranelift (`codegen-backend`).

Optional store knobs (the defaults are those of the winner):

| Variable | Default | Meaning |
| --- | --- | --- |
| `CARGO_SLIM_D_STORE_MAX_BYTES` | 64000000 | Budget for store-unique bytes (generations not hard-linked from `target/`) |
| `CARGO_SLIM_D_UNIT_KEEP` | 4 | Max generations kept per unit if the byte budget has not already evicted them |
| `CARGO_SLIM_D_FRESH_OUT` | off | `1` wipes a unit's out dir before recompile (upstream Cargo 1.101 behaviour) |
| `CARGO_SLIM_D_LINK` | on | `0` copies into the store instead of hard-linking |
| `CARGO_SLIM_D_STAMP_OUT` | off | `1` stamps restored files with the current time (D prototype behaviour) |

## Disable

Unset `CARGO_SLIM_D` (or set it to anything other than `1`), or invoke an unpatched Cargo. The store
directory can be left in place and reused later.

## Limitations

- The nightly patch applies to rust-lang/cargo commit `ae8f06eb4` only. The 1.100 patch applies to
  a `rust-1.100.0` tree.
- Numbers were measured on an M3 Max running macOS. Other platforms are untested here.
- This is a research patch, not an upstream Cargo feature.
- The original research, benches, and discarded approaches (B, C, bounded-store variants, Cranelift
  sweep) live in [pyrlyn/tools#18](https://github.com/pyrlyn/tools/pull/18) and
  [pyrlyn/tools#17](https://github.com/pyrlyn/tools/pull/17).

## Related projects

- [Rustx](https://github.com/pyrlyn/rustx) adds Rust syntax sugar through procedural macros.
- [ZRust](https://github.com/pyrlyn/zrust) is an experimental Rust compiler backend written in Zig.

## License

Original material in this repository is licensed under the GNU General Public License
v3.0 or later (`GPL-3.0-or-later`). See [LICENSE](LICENSE).

`patches/slim-d2-nightly.patch` and `patches/slim-d2.patch` are modifications of
[rust-lang/cargo](https://github.com/rust-lang/cargo), which is dual-licensed Apache-2.0 OR MIT.
Those patch files remain under that license.
