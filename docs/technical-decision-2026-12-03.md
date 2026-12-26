---
title: "Cargo Slim: technical decision and next backlog (2026-12-03)"
tags:
  - cargo-slim
  - adr
---

# Cargo Slim: technical decision and next backlog (2026-12-03)

## Decision

Keep **ordinary stock Rust/Cargo, full debug information and incremental
compilation** as the preserving baseline. Explicit debug controls are
implemented; inherited configuration remains the default. Do not equate the
older optional patched Cargo/D2 configuration (debug and incremental off)
with this objective.

There are now two distinct storage goals:

- **Idle artifact storage below 200 MB:** demonstrated for a pinned stock
  Tokio subset in private owned scratch, with an exact full-generation
  restoration and real incremental reuse. This is a viable research
  direction for infrequently used managed builds, not a production feature.
- **Active artifact storage below 200 MB:** unresolved. Current native
  stock result is about 433 MB with full debug and incremental enabled.
  No measured lossless stock strategy reduces this working set to 200 MB.

A third goal, faster build feedback, is separate from both storage goals.
Keep active builds live when a restore costs more than their next edit.

## Evidence ledger

All MB are decimal. Pinned native stock results below use Tokio 0dfdc6ac,
Rust/Cargo 1.100.0, LLVM 23.1.5, macOS Apple Silicon, 3 synchronization test
suites (149 tests), full features, debug 2, incremental on, separate
build-dir and target-dir. Neither full Tokio nor a representative large
application has been validated.

| Observation | Measured result | Interpretation |
|---|---|---|
| [[stock-tokio-owned-lifecycle-2026-12-03\|Owned full-generation lifecycle]] | 433.42 MB logical / 438.44 MB allocated live; 136.98 / 147.72 MB parked archive+manifest+state after own verified donor release | Idle artifact+state passes 200 MB, live does not. Whole idle scratch including registry/source was 308.80 / 345.47 MB. |
| Same lifecycle correctness | 596 passing test executions; 600 products reused into new finalized sessions per edit/revert; identical selected Mach-O debug map | Exact full-generation byte/mode/mtime/path/hardlink verification and real rustc reuse; not actual debugger variable/breakpoint equivalence or power-loss proof. |
| [[stock-tokio-matched-restore-2026-12-03\|Matched restore ABBA]] | Baseline 9.252/9.431 s, optimized 7.657/6.873 s (medians 9.341→7.265 s) | One redundant hash inventory avoided, all required fsync and independent verification retained. Two pairs only, observed 22.2% shorter; no generalized guarantee. |
| Same run, iteration cost | Warm 0.589 s; edit 3.337 s; revert 3.028 s; 596 test executions passed on final baseline restore | Optimized restore still slower than a normal edit. Retained comparison copies inflated peak; measured whole-scratch peak 2.099 GB allocated. |
| [[stock-tokio-dynamic-2026-12-03\|Dynamic linking comparison]] | Final active 431.799→426.009 MB; 427.508 MB counting one external stock libstd; incremental 160.207→160.199 MB | Only ~1.0% after external library accounting, direct runtime loader failure without extra configuration, different debug map. 1,192 tests passed with required environment; extreme host load invalidates timing inference. No default adoption. |
| [[stock-profile-sweep-2026-12-03\|Stock microfixture profile sweep]] | Split-off ~2.6% active saving; CGU1 ~1.7%, CGU4 ~0.65%; packed debug increased active size ~157% | Tiny fixture only; changed debug representation requires debugger parity. Dynamic's ~59% microfixture saving did not transfer to Tokio. |
| [[artifact-inventory-2026-12-03\|Read-only artifact inventory]] | ZRust mixed test-only 286.89 MB union: 610 existing aliases, only 19,392 B extra exact-file redundancy, 114,202 B equal whole Mach-O sections | This is a different compiler path, not stock. Equal section payload is not proven legally foldable. Tiny stock app had copied final outputs, but no active stock Tokio/large-app scan yet. |

The full archive stores all current files losslessly, including finalized
session directories and sibling locks, work products, debug objects and
Cargo state. A representative stock archive measurement contained
162.013 MB complete incremental-reachable payload, of which the zstd
members were 61.349 MB. The arithmetic is important:

- With 433.422 MB total and 162.013 MB incremental, **271.409 MB remains
  outside the incremental subtree**. Even deleting the entire incremental
  subtree (not allowed) cannot achieve 200 MB.
- Hypothetically replacing that subtree by its compressed member payload
  while keeping the rest uncompressed would still leave ~332.758 MB,
  *before* manifest/block overhead and assuming transparent access that
  has not been implemented. Restoring it into normal live files adds
  materialization, rather than removing this cost.
- Therefore active 200 MB cannot follow solely from compressing the three
  rustc cache binaries or deduplicating tiny equal files. It needs a
  substantial reduction in both incremental and other retained artifact
  representations, or a filesystem that provides compatible transparent
  physical compression. The earlier imported ZRust/APFS `ditto` experiment
  did not achieve transparent compression; it is not stock evidence.

## Prioritized backlog and stopping points

### P0 — Decide which outcome to productize first (recommended: idle)

The idle proof is useful already; invest in production adoption only if
the owner wants a managed opt-in archival workflow and accepts measured
restore latency and extra peak overlap. Do not add more UI/CLI preview
layers before resolving actual ownership/execution gates. If the priority
is a genuinely smaller active working set, defer product park and work on
the P2 research instead. Existing standard Cargo behavior stays untouched.

### P1 — Managed execution and idle archival, staged gates

**Gate 1: managed execution in a throwaway factory-owned fixture.**
A first [[managed-fixture-execution-2026-12-03|factory-owned execution milestone]]
now verifies five actual stock phases in independent interpreters with
bound paths/toolchain/home, fixed command/env and durable child state.
Controlled child lock-after-controller-exit and refusal pass. A [[managed-fixture-store-2026-12-03|persistent fixture-only CLI]] now permits real
build/test across independently opened exact private generated-source roots,
but rejects real-workspace enrollment. Production execution/orphan handling
remain separate gates.


Current [[managed-store-preview|preview]] only initializes new empty
roots, validates persistent separate capability, and reports read-only
blocked plans. Do not enroll an existing workspace or target. For the next
real functional milestone, implement an explicit isolated source fixture
and privately bound Cargo home with a verified installed absolute
Cargo/rustc pair, exact source/build/target paths/toolchain/profile/feature
inputs. No arbitrary Cargo config or external path overrides; allowlisted
argv/env, no installs or global settings changes. Hold the exclusive
cooperative lock until all managed descendants exit; journal child intent
and outcome durably. Test actual argv, stdout/runtime checksum, clean/warm/
edit/revert, split-root files and all external paths untouched, refusal of
mismatch/override/concurrency, interrupted and orphan child cases.
This is not a sandbox for arbitrary build scripts, proc macros or run code;
no adoption of untrusted or noncooperating projects.

**Gate 2: opt-in park/restore only for such owned generations.**
A [[managed-fixture-lifecycle-2026-12-03|combined factory-only lifecycle]]
now verifies native Cargo exclusion while running, separate archive and
restore controllers, clean-to-published manifest identity, actual process
exit after publish and independently verified recovery, warm/edit/revert
and work-product reuse. A [[managed-cargo-orphan-2026-12-03|follow-up controlled Cargo/build.rs experiment]]
now observes inherited lock survival after controller exit and exact
build-script FD identity on this native path, followed by independently
verified completion. This is not general production descendant quiescence
or arbitrary project authorization.


[[scratch-restart-2026-12-03|Independent process recovery]] verifies
fresh locks and two real process-exit boundaries, not persistent production
crash/power-loss safety. Require a durable independent authorization
record, descriptor-relative path checks, owner/lock/root identity,
quiescent process ownership (advisory lock alone is not enough), exact
complete manifest, archive identity, staged verification and atomic
same-path publication. Test all state transitions, malformed/stale records,
corruption, disk full, interrupted release, process restart, supported
filesystem ordering/ACL/xattr, conflict with unexpected active contents.
Always fail closed and preserve last recoverable copy. Never overwrite,
remove or adopt arbitrary caches. Donor-retained and archive-only release
must be distinct explicit decisions; no automatic eviction.

**Gate 3: correctness and usefulness before wider opt-in.**
On at least a small real multi-crate workspace and the pinned stock subset,
three alternating repetitions and fresh edits: all original tests, exact
runtime outputs, no-op freshness, actual incremental product continuity,
source/function breakpoints, variables/types, stepping and symbolized
backtraces under the relevant debugger. Measure archive+state logical and
allocated bytes, full active bytes, peak scratch/live+store overlap and
end-to-end restore+build time. Check macOS/Linux/Windows separately before
advertising support. No ordinary Cargo changes by default. Accept idle
archives only where the measured latency and storage tradeoff is worthwhile.

### P2 — Active-storage research: measure before designing deletion

1. **Stock attribution on real workloads.** Use read-only union inventory
   on a new quiescent pinned native Tokio scratch and one owner-selected
   application: complete artifact classes, all debug maps and archive
   references, live incremental products, Cargo fingerprints/build outputs,
   exact duplicates including aliases and allocated blocks. This closes
   the missing stock measurement; no pruning classification yet. An active
   candidate must reduce hundreds of MB, not just kilobytes of duplicates.
2. **Selective materialization of proven immutable/inactive generations.**
   Explore an opt-in store only for complete independently keyed units or
   generations proved unnecessary until the next coordinated invocation.
   First read-only candidate graph; then fresh owned scratch copies with
   exact byte/metadata/hardlink/session reconstruction at original paths.
   Cargo freshness, linker/debugger object references, build scripts and
   rustc work products are protected until proven otherwise. Rebuild
   unknown units normally; no inferred cleanup from missing references.
   Count retained compressed store plus all live materializations and
   simultaneous required units at peak. If stock needs them simultaneously,
   selective restoration cannot meet the active goal.
3. **Upstream compiler format improvements (separate integration track).**
   Evaluate compression-aware rustc incremental storage and/or object
   representation in upstream-compatible design, respecting mmap/random
   access, format version, compatibility, work products, dep-graph/query
   semantics and decode CPU/RSS. A patched rustc or custom backend is not
   a stock Cargo Slim result until such format support ships in the
   unmodified toolchain. Prototype only in isolated controlled worktrees
   after owner chooses this track, and measure full target plus store,
   not compressed estimates alone.
4. **Transparent filesystem compression (separate, optional).** Research
   supported platform/filesystem mechanisms only if the owner explicitly
   chooses that direction. No filesystem settings, mount, software install
   or system change by default. A future isolated experiment must show
   allocated space actually reduced while normal stock Cargo/rustc/debugger
   read, write, mmap, lock and rename semantics work; verify independent
   writes, crash recovery, hardlinks/reflinks and true allocated/peak bytes.
   Merely compressing a separate copy, or observing logical clone sizes,
   does not satisfy the physical active-store goal.

### P3 — Build speed (orthogonal, stock defaults preserved)

- Attribute the real clean/edit/revert bottleneck using Cargo timing and
  verified unit/freshness logs before introducing optimizations.
- Compare selective package/test commands and `cargo check` as separate
  feedback modes, not substitutes for full build/test.
- Read-only inspect duplicated feature/profile/target builds, workspace
  organization and existing compiler cache configuration. Never silently
  drop features, disable incremental or change linker/debug semantics.
- Consider immutable generation CAS only after complete inputs/cache-key
  proof and break-before-write safety. Unknown key/policy must miss,
  ordinary Cargo handles normal freshness. Measure store bytes, actual
  reuse on new edits as well as exact revert, runtime/debug parity and
  contention. Do not hardlink writable artifacts.
- Dynamic linking and packed debug are low priority given measurements.
  CGU and job count can be explicit comparison options on real workloads,
  not a promised size/speed win. Keep explicit debug-off/line-only and
  incremental-off results separate from preserving baseline.

## Claim boundary

The narrow **idle** milestone is proven; the **active** 200 MB goal,
portable production lifecycle, actual debugger parity and generalized
speed gains are not. No user caches, project settings or main branch were
changed. The next work should be selected from P1 or P2 rather than
accreting preview commands; stop at a failed gate and report the measured
blocker rather than weakening correctness.
