# Cargo Slim: stock Cargo build speed and storage roadmap

The [consolidated technical decision and prioritized next backlog](technical-decision-2026-12-03.md)
is the current stopping point and decision guide. This longer roadmap retains
experiment history and broader candidate ideas.

## Remaining work as of 2026-12-31

The unit cache, copy-on-write materialization, diagnostics and the Zig port are in place and used
from a source checkout; nothing has been released. This section collects what is still open. The
detail stays in the sections below and in the
[technical decision](technical-decision-2026-12-03.md).

### P1: blocks the next release or keeps main red

- [ ] **Publish the first release.** Users can install the native tools without building them. Done
  when `release.yml` has run with `publish` ticked; the release holds macOS arm64 and Linux x86_64
  archives that pass its own checks; [[Status]] and the README name the download. Source: [[Build]],
  [release.yml](../.github/workflows/release.yml).
- [ ] **Choose the outcome to build next.** The decision note puts this first: idle archives
  (recommended there) or a smaller active working set. The larger tasks below depend on it. Done
  when the choice is recorded in the technical decision; the tasks that fall away are removed from
  this roadmap. Depends on: a decision of the maintainers. Source:
  [P0 of the technical decision](technical-decision-2026-12-03.md).

### P2: planned scope

- [ ] **Reject ages that empty the store, and test both store tools.**
  `prune --older-than-days -1 --apply` selects every entry in both tools, and the Python and Zig
  tools can drift apart because CI tests only one. Done when `--older-than-days` takes only finite
  numbers of zero or more in both tools; a log line with a wrong type no longer stops `stats`; a CI
  job runs `tests/test_slim_store.py` against the Zig tool. Source:
  [[2026-12-27-review-notes|review notes]].
- [ ] **Run the pinned benchmark sweep and check debuggers.** Results so far come from one workload
  on one busy machine. Done when the fixtures and environment of section P0 are pinned; at least
  three alternating runs report time, CPU, peak memory and peak disk; each debug mode is measured,
  with breakpoints, stepping and backtraces checked in LLDB and GDB. Depends on: an idle machine; a
  choice of the representative application. Source: sections P0 and P1 below.
- [ ] **Close the Linux gaps and cache incremental state.** On Linux the store cannot report shared
  bytes, and on every system the first edit after a restore compiles the crate from scratch. Done
  when clone-aware size accounting works on Linux; the relocatable mode is confirmed on Linux
  x86_64, or its limits are written down; an incremental-state cache exists, or the reason against
  it is recorded. Source: section P4 below, [[forge-parity#Limits|Forge comparison, limits]].
- [ ] **Managed idle archives, gates 1 to 3.** Real workspaces can be parked and restored safely;
  today only generated fixtures can. Done when gate 1: builds run in an isolated, owned workspace
  with orphaned children handled; gate 2: park and restore survive a crash, a full disk and
  corruption; gate 3: results on a real workspace justify a wider opt-in. Depends on: the choice of
  the outcome. Source: [P1 of the technical decision](technical-decision-2026-12-03.md), section P3
  below.

### P3: polish

- [ ] **Classify what is safe to delete, and compare linkers.** A read-only report names stale
  artifacts with a reason; linker choices rest on measurements. Done when the inventory lists
  candidates by unit, debug references and last use; any pruning is opt-in with a preview; linkers
  are compared with debug and ABI parity. Source: section P5 below.

### In progress

No open pull requests.

### Open on paper, done in the code

- [#3](https://github.com/pyrlyn/cargo-slim/issues/3),
  [#4](https://github.com/pyrlyn/cargo-slim/issues/4) and
  [#5](https://github.com/pyrlyn/cargo-slim/issues/5): the Forge reference tasks landed in
  [#6](https://github.com/pyrlyn/cargo-slim/issues/6),
  [#7](https://github.com/pyrlyn/cargo-slim/issues/7) and
  [#8](https://github.com/pyrlyn/cargo-slim/issues/8), and the sections below mark them as done.
  [#8](https://github.com/pyrlyn/cargo-slim/issues/8) left
  [#5](https://github.com/pyrlyn/cargo-slim/issues/5) open for a native wrapper, more unit kinds and
  Linux; the first two exist now, and the rest is listed above.

## Purpose and constraints

Make ordinary Rust projects faster to build and smaller on disk. The primary path must
work with **unmodified Cargo and rustc**, without ZRust or any other compiler backend.
The existing optional patched Cargo/D2 experiment is a comparison and an optional
integration path, not a prerequisite. Its historical winner turns off incremental
compilation and debug info; do not quietly apply either trade-off to ordinary builds.

Keep the default behavior identical to the user's Cargo invocation. All experiments
must clearly say what they change, including environment and feature resolution.
Debug information, incremental compilation, tests, and runtime behavior are
preserved in the main comparison. Debug and incremental off are legitimate
**separate, explicit** comparison variants, not optimizations that satisfy the
preserving goal.

### Imported motivation, not a dependency

The independent [ZRust T24 experiment](https://github.com/pyrlyn/zrust/pull/51) used
Tokio revision `0dfdc6ac20029a0c0271626379504318d4f1c7f2` and a pinned nightly rustc.
With the compiler's incremental settings preserved, one clean build used
531.26 MB logical and a rebuild used 825.45 MB. The rebuild included 293.19 MB of
rustc incremental `.bin` files: 227.66 MB dependency graphs, 65.42 MB query
caches, and 0.10 MB work products. A first 64 KiB zlib/identical-chunk estimate
put the incremental files at 150.99 MB and all retained payload at 283.92 MB.
Transparent APFS compression with `ditto --hfsCompression` on a **separate copy**
did not compress the files.

An initial 200 MB target-directory objective therefore needs a better strategy.
Holding the other estimated payload at 132.93 MB would leave just 67.07 MB for
incremental data, **before** manifests, filesystem overhead, or live
materialization. These numbers are motivation from another compiler path; they
do not prove stock Rust can hit 200 MB. Re-establish all baselines with stock
Cargo/rustc and retain useful debugging. See the [first verified whole-file
codec probe](incremental-probe-2026-12-03.md). The meaningful target includes the
live output, incremental cache, and any external store, and reports both steady
state and peak bytes.

## P0 — Reproducible benchmark harness and attribution

- [x] First [stock-Cargo microfixture harness and baseline](stock-microfixture-2026-12-03.md): three rotated repeats across all debug modes and clean/warm/edit/revert, checksum verification, freshness counts, hardlink-aware snapshots. Actual stock incremental graph/query payloads verified losslessly; larger workloads, CPU/RSS and peak-disk measurements remain below.

- [x] First bounded [stock Tokio synchronization test subset](stock-tokio-subset-2026-12-03.md):
  exact source/lock, native stable compiler, full debug and incremental enabled,
  genuine 149 passing tests per phase, split artifact roots and sampled peak
  storage. Full Tokio and repeated statistical sweeps remain open.
- [ ] Pin project revision, Cargo.lock, toolchain, target triple, profile,
  resolved features, linker, Rust flags, hardware, environment and job count.
  Use ordinary stock stable Cargo and compare the already-installed pinned
  nightly separately, never change global settings for a benchmark.
- [ ] Fixtures: a small multi-crate workspace; Tokio with the same revision and
  normal stock Rust library/test build; a workspace with a build script and
  proc macro; one representative large application selected by the owner.
  Do not modify the live source checkout. Use isolated worktrees/targets and
  offline runs with a prepared dependency cache.
- [ ] Run clean, no-op warm, one-crate edit, one-test edit, all-target edit,
  exact revert, and repeated edit/revert (including new edits, not just
  repeated cache hits). At least three alternating runs after warm-up; report
  median, scatter, load, wall and CPU time, peak RSS and peak storage. Record
  test selection, exit codes, output parity and cache-hit/miss counts each run.
- [ ] Count logical bytes, allocated blocks and unique inodes across
  Cargo target-dir **and** build-dir (which may be distinct since Cargo 1.100) plus all additional build/cache storage. File kind breakdown:
  executables, object files, rlib/rmeta, dynamic libraries, debug sidecars,
  Cargo fingerprints/build-script outputs, rustc incremental graphs/query
  caches/work products. Reconcile hard links and identify clone/reflink
  accounting limits. An archive estimate is not on-disk working-set savings.
- [ ] Attribute build time with stock stable `cargo build --timings` and
  verbose logs; use nightly rustc self-profile only as a separate opt-in
  measurement. Profile hashing/compression, restore, link and codegen
  independently instead of treating them as interchangeable.

## P1 — Explicit debug policy for ordinary Cargo (initial implementation)

- [x] Implement a per-process stock Cargo wrapper, `scripts/cargo_slim.py`,
  with `--debug inherit` (the default, exact passthrough), `full`
  (`debug=2`), `off` (`debug=0`), and `line-tables-only`. Select the
  actual build/test/bench/custom/release profile, preserving all other
  options and the test/program's forwarded arguments. No manifest or global
  Cargo configuration edits.
- [x] Test the actual stock compiler invocation with a dependency-free fixture,
  including alternate profile, test, release, debug-mode override and
  `inherit`; verify incremental remains enabled for the fixture's
  development profiles.
- [ ] Benchmark each mode separately. Verify symbolized panic backtraces,
  source and function breakpoints, stepping, values and types where supported
  by the target/debugger. Test LLDB/GDB and platform debug formats on actual
  stock builds; line tables are not a replacement for full variable/type debug.
- [ ] Explore split debuginfo on supported targets and linkers; count debug
  sidecars in the total, verify the debugger works after any cache restore.
  Do not strip or change debug format in a preserving run without parity evidence.

## P2 — Diagnose common safe speed/size options

Measure each option on the same fixture/profile, not as a speculative gain:

| Option | Main intended effect | Preserving acceptance / trade-off |
| --- | --- | --- |
| `cargo check` for edit feedback, selective package/target commands | Faster feedback and fewer generated artifacts | Not equivalent to linking/running tests; report separately |
| Jobs and profile codegen-units | Parallelism, codegen/cache granularity | Record CPU contention/RSS; measure clean and edit/rebuild rather than assume more is faster |
| Incremental on/off | Reuse on new edits versus cache storage | Main path stays enabled; off only explicit comparison |
| Feature/workspace isolation | Fewer units/duplicate feature combinations | Inspect `cargo tree -e features`, `-d` and `cargo metadata`; never silently drop required features or alter resolver |
| Target/profile/build-dir organization | Avoid accidental duplicate builds | Count total unique bytes across directories; moving files is not a saving |
| Stock stable versus pinned nightly | Possible Cargo artifact-layout improvement | Pin both; no auto toolchain updates; test parity |
| Existing compiler-cache integration | Reuse immutable completed outputs | Evaluate configured sccache or equivalent only with owner-approved availability; include store size, misses and incremental compatibility |
| Opt-level, LTO, panic strategy, link variants | Runtime/linking trade-offs and code size | Treat separately, not a preserving default; check runtime semantics, compile times and debug quality |

Ship evidence-backed recommendations as selectable modes. The initial wrapper changes
only the selected profile's debug field, not the options above.

## P3 — Lossless incremental cache representation (stock-first)

- [x] Scratch-only [complete-session archive/restore experiment](stock-session-archive-2026-12-03.md):
  stock Cargo 1.100 split target-dir/build-dir, preserve finalized directory and
  sibling lock names, all artifact bytes/modes/mtimes/hardlinks, verify fresh
  stage and same-path reuse on unchanged/edit/revert. Real work-product inode
  and content continuity matched untouched control; production locking,
  debugger parity and portability remain unproven.

- [x] Add a read-only probe for completed rustc incremental binary files.
  Whole-file gzip/xz streams are restored through a decoder and verified by
  size and SHA-256. Count each inode once and refuse an input that changes
  while probing. This is a compression feasibility measurement, not a
  production cache or a claim that live storage is compressed.
- [x] Validate the [full artifact archive/restore for the pinned stock Tokio subset](stock-tokio-archive-2026-12-03.md):
  actual deflate/zstd container bytes, alias-aware full incremental attribution,
  materialized footprints and same-path edit/revert work-product continuity.
  Archive-only zstd 136.35 MB; materialized 433.45 MB, no active 200 MB claim.
  600 prior work products carried into new sessions on each changed phase,
  all selected tests passed and the Mach-O debug map matched byte-for-byte.
  Production lifecycle and full debugger parity remain open.
- [ ] Repeat on stock-toolchain builds, compare whole-file gzip and xz and
  optionally existing zstd/lz4 tools (do not introduce a new dependency
  without approval). Study section-relative and content-defined chunking,
  shifted payload fixtures, dictionary reuse by toolchain/cache kind, and
  repeated generations. Record codec CPU/RSS and decoder costs.
- [ ] Determine exactly when Cargo invokes rustc with `-Cincremental=<path>`
  and what files are live/closed. Preserve exact finalized session basename
  (including timestamp/hash) and sibling lock file name, along with all
  object/metadata work products and hardlink topology. A lock pathname
  does not establish quiescence or serialize a held OS lock. The stock path can use an opt-in Cargo
  entry wrapper and, only where justified, a composable rustc wrapper.
  Never parse names alone as semantic proof of rustc reuse and never assume
  that an external Cargo process participates in our lock.
- [ ] Design immutable pack format (version, codec, toolchain and compiler
  identity, target/profile/feature/flags, original path, length, strong
  digest, manifest hash, permissions and necessary metadata). Bound memory
  and store size; validate input paths and manifests before restore.
- [ ] First pack/restore **copies** into fresh scratch directories, verify
  bytes/tracked metadata and run rustc incremental build tests. No in-place
  transformation or unlink of user cache files. Test incomplete, damaged,
  stale and mismatched generations, concurrent lock ownership, interrupted
  builds, and toolchain/profile/target changes. A cache rejection falls back
  to stock compilation without touching last-known-good data.
- [x] Scratch-only [owned lifecycle prototype](scratch-lifecycle-2026-12-03.md):
  private factory root, cooperative exclusive lock inherited by child,
  fsynced journal/archive/manifest, verified stage and single-directory
  publication containing build+target, exception/rollback/corruption tests.
  Default donor retained; explicit tiny fixture idle store/state 580.6 KB
  from 1.48 MB live+state, then same-path reuse and debug-map comparison.
  This does not establish production restart/eviction or active-size savings.
- [x] Scale the owned lifecycle to the [pinned stock Tokio three-suite subset](stock-tokio-owned-lifecycle-2026-12-03.md):
  actual idle archive+manifest+journal/state 136.98 MB logical /
  147.72 MB allocated, own verified donor released, then full debug
  restore, 596 test executions and 600 work products reused into new
  sessions on each edit/revert. Active artifacts remain >400 MB,
  whole scratch with copied inputs >200 MB; no production release/resume.
- [ ] For an opt-in storage lifecycle, restore into a fresh staging generation
  before rustc needs the exact layout, then atomically publish under exclusive
  ownership where filesystem/platform semantics permit. Fail closed if any
  user process can still hold a mapping or access the previous layout.
  Compare transparent filesystem compression and explicit pack/restore;
  account for compressed copy + in-use uncompressed files and peak overlap.
  No eviction of an active incremental generation or required debug object.
- [ ] Measure fresh edits with incremental reuse, not only edit/revert;
  preserve correctness, reuse evidence and total time. If compression costs
  more than compilation, keep it an explicitly requested archival mode.

## P4 — Artifact CAS and edit/revert reuse

- [ ] Evaluate the existing optional D2 patch against stock Cargo on the same
  tests, first with normal debug/incremental **enabled**. Existing D2
  enumerates regular files in `output_dir` and fingerprint directory, skips
  `.rcgu.o`, and does not model rustc's complete incremental directory.
  A D2 cache hit avoiding rustc on an exact revert is not proof that a later
  new edit can safely reuse incremental state. Audit debug-map/object
  references and verify cache generation consistency before expansion.
- [x] [Cross-checkout unit cache](unit-cache.md) (#3). Original item: design a stock-compatible local CAS path for immutable completed
  artifacts (do not infer Cargo unit fingerprints from mtimes or a source
  subset). Include toolchain version, target, features, inputs and env,
  build-script output, dependencies and compiler flags. Uncertain cache
  keys must miss; leave stock Cargo responsible for normal freshness.
- [x] [APFS clone / copy materialization](apfs-clone.md) (#4). Original item: separate persistent immutable content from writable Cargo/rustc
  artifacts. Hard links only where immutability and break-before-write are
  enforced across every writer; otherwise copy/reflink or restore into a
  fresh directory. Test same-device and cross-device behavior.
- [x] [Diagnostics and stock-vs-slim harness](cache-diagnostics.md) (#5); generations across many edits remain open. Original item: benchmark dedup across exact output artifacts, generations and workspaces.
  Report store-hit/miss rates, byte budget, cold/warm costs, restore validation,
  path portability, concurrent builds, corruption and crash recovery.
  Do not publish/store credentials, private source or build-script secrets
  outside the owner's local cache.
- [x] [Native Zig port](zig-port.md) of the wrapper, CLI, store tool and harness,
  sharing the same store; Linux reflink (`FICLONE`) on XFS and Btrfs and
  clone-aware physical-size accounting (`FS_IOC_FIEMAP`).
- [x] [Relocatable mode and Forge comparison](forge-parity.md): workspace,
  incremental and linked units reused across checkouts (Zig, opt-in), Mach-O
  debug maps rewritten per checkout, `--doctor`, `cargo-slim-store du`.
  Linux (ELF) relocatable mode works on aarch64 and x86_64. An
  incremental-state cache remains open.

## P5 — Safe, explicit cleanup and linking

- [x] Initial [read-only artifact inventory](artifact-inventory-2026-12-03.md):
  split-root hardlink-aware size accounting, exact whole-file payload
  duplicates, protected incremental/Cargo state, selected Mach-O object
  and archive-member debug-map references, bounded thin Mach-O64 whole
  section equality. Native tiny app had copied final outputs; a separate
  mixed-backend test-only target had negligible exact-file redundancy.
  A representative stock application and stock Tokio scan remain needed;
  no removal classification or active-storage saving is claimed.

- [ ] Read-only inventory classifies candidates by known Cargo unit/version,
  actual debug references and last successful generation. Show bytes and
  reasons before any optional prune. Never treat unknown files or a live
  current generation as disposable; no auto-clean by default.
- [ ] If pruning is implemented, require explicit scoped opt-in and dry-run,
  and verify project/store ownership and no running Cargo/rustc/debugger
  process. Use an atomic quarantine or recoverable path where possible.
  Validate debug object/archive references (e.g. Mach-O debug map), artifacts
  still referenced by current outputs, and run existing tests after pruning.
- [ ] Compare supported linkers and linking settings: shared-library or
  dynamic-std trade-offs, identical code folding where supported, section
  layout, metadata/rmeta and archive duplication. Require debug and ABI parity,
  test discovery and deployment compatibility; measure compile/link overhead.
  Treat platform-specific or experimental behavior as opt-in.

## Release gates

Milestones are incremental: read-only measurement, fixture-verified prototype,
stock Rust workload parity, then optional production integration. Every saving
must be measured against the corresponding unchanged baseline and include
cache sidecars, restores, scratch and staging. Continuous checks should include
macOS/Linux/Windows where applicable and known locking/linker differences.
No new runtime dependencies or heavy build/toolchain installs without approval.
If 200 MB is not achievable with the retained semantic guarantees, publish the
measured gap instead of dropping incremental state or debug information.

Primary references: [Cargo profiles](https://doc.rust-lang.org/cargo/reference/profiles.html),
[configuration](https://doc.rust-lang.org/cargo/reference/config.html),
[build cache](https://doc.rust-lang.org/cargo/reference/build-cache.html),
[Cargo build](https://doc.rust-lang.org/cargo/commands/cargo-build.html) and
[rustc codegen options](https://doc.rust-lang.org/rustc/codegen-options/index.html).

### Restore latency and production adoption checkpoint

See [restore phase profile and adoption gates](restore-phases-2026-12-03.md).
Parking below 200 MB is not an active target-size or faster-build claim.
Measure the complete restore-to-build path, keep the default verification,
and require a verified ownership/concurrency/recovery protocol before any
production adoption.

### Explicit full-debug profile tradeoffs

[Native stock microfixture profile sweep](stock-profile-sweep-2026-12-03.md):
split debug and codegen unit variants did not materially reduce active
artifact size; prefer-dynamic shifts storage into an external runtime
dependency and failed unassisted direct launch. Preserve defaults; consider
larger matched tests only with runtime dependency/debugger parity and
real-workload evidence.

The [pinned stock Tokio dynamic-linking comparison](stock-tokio-dynamic-2026-12-03.md)
found only 1.34% local active space saving (0.99% including one measured external
stock libstd), unchanged incremental payload, direct runtime failure without
loader configuration, and no reliable speed evidence. Do not prioritize this
flag or change defaults in the active 200 MB effort.

### Independent restart checkpoint

[Independent-process recovery tests](scratch-restart-2026-12-03.md):
an internal factory-owned capability and fresh exclusive lock acquisition
allow verified rollback/finalization after two real process exit points.
This is not enrollment of user targets, a public restart CLI, or proof
against bypass/concurrent noncooperative writes or power loss. Keep all
production adoption gates explicit.

[Managed-store interface preview](managed-store-preview.md) now supports
explicit new-empty-root initialization, persistent external capability,
and independent read-only status/blocked plans. Production mutation,
workspace enrollment and Cargo integration remain disabled pending the
listed adoption gates.

The preview now also emits fixed managed Cargo build/run command and environment
templates under the bound roles, rejecting arbitrary path/config/program
arguments and ambient overrides. Actual managed execution remains disabled
pending toolchain/home/source enrollment and child ownership/quiescence gates.

[First factory-owned managed execution gate](managed-fixture-execution-2026-12-03.md):
five actual stock build/test phases across independent processes, exact
artifact roots and source/toolchain/home binding, no ambient override,
controlled orphan lock test and fail-closed journal. Still no real project
enrollment or production park/restore.

[Combined factory-owned lifecycle gate](managed-fixture-lifecycle-2026-12-03.md):
normal and interrupted independent-controller clean/park/restore/warm/
edit/revert/test with exact full manifest, live Cargo lock observation,
actual work-product reuse and identical selected debug maps. Production
execution/enrollment/release remain blocked on the remaining gates.

[Controlled actual Cargo/build-script controller exit](managed-cargo-orphan-2026-12-03.md):
watcher closes its own FD, actual Cargo and generated build.rs remain live
after the controller exits, independent lock refused and script observes
the exact inherited descriptor. Verified normal child completion and
fixture-only recovery; not general production quiescence.

[Persistent generated-fixture CLI](managed-fixture-store-2026-12-03.md):
actual independently locked build/warm/test with a persistent capability,
exact pinned stock identity and fixed source/arguments/paths, verified
foreign sentinel under ambient escape attempts. Real-workspace enrollment
and production park/release/delete remain disabled.
