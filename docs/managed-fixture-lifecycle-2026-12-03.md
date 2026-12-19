---
title: "Combined factory-owned Cargo and archive lifecycle gate"
tags:
  - cargo-slim
  - research
---

# Combined factory-owned Cargo and archive lifecycle gate

This is the next isolated fixture milestone, **not** a managed-store
execution or park command for user projects. It combines the verified
[[managed-fixture-execution-2026-12-03|factory-only Cargo execution]]
with the scratch archive journal. Same generated dependency-free source,
verified native toolchain, privately bound source/build/target/Cargo
home, fixed offline/locked arguments and no ambient overrides. Every
phase and archive transition starts a fresh independent interpreter and
acquires the exact owner lock. No arbitrary path or archive arguments.

```sh
nice -n 15 python3 scripts/managed_fixture_lifecycle.py --toolchain 1.100.0
nice -n 15 python3 scripts/managed_fixture_lifecycle.py --toolchain 1.100.0 --interrupt-after-publish
```

Each run creates a new tiny private generation. The clean build records
the complete artifact manifest digest in the durable journal and the
coordinator capability before releasing its lock. A separately locked
park worker verifies the same clean generation before packing, verifies
the packed manifest digest before stage/rename/release, and releases only
its own verified disposable donor after durable archive verification.
Source/home identities remain unchanged. A separate restore worker
reconstructs all names, contents, permissions, mtimes and hardlink
topology and atomically publishes to the exact original build/target
paths. The newly materialized directory identities are returned only
after full manifest verification and bound to subsequent workers.
Between-phase artifact modification, an uncertain child, incorrect
manifest, or an unexpected active destination is refused instead of
archived/replaced. No failure cleanup of a potentially live orphan.

During the actual clean Cargo process, an independent observer opens the
same lock with a new descriptor and fails to acquire it non-blocking.
The controller checks the Cargo process is still running both before
and after the observation. This demonstrates real cooperative exclusion
while Cargo runs, **not** inherited lock survival across every actual
Cargo/rustc descendant after controller death. The previous controlled
Python orphan test demonstrates that narrower inheritance behavior.

## Observations

Native stock Rust/Cargo 1.100.0, LLVM 23.1.5 on Apple Silicon macOS;
all non-warm compiler commands had full debug and incremental flags.
See [normal JSON](managed-fixture-lifecycle-2026-12-03.json) and
[interrupted JSON](managed-fixture-lifecycle-interrupted-2026-12-03.json).

| Metric (bytes) | Normal | Interrupt after publish |
|---|---:|---:|
| Clean active artifact union | 1,088,731 | 1,088,731 |
| ZIP zstd archive | 439,220 | 439,233 |
| Actual parked archive + manifest + journal + owner/lock | 449,077 | 449,090 |
| Parked allocated | 462,848 | 462,848 |

Both own active/donor/staging paths were absent while parked. In normal
run, verified stage+original+store was 2,626,557 logical / 2,764,800
allocated bytes; after restoration live+store/state was 1,537,815 /
1,613,824 bytes. Whole idle scratch (including generated source/private
Cargo home etc.) was 506,763 / 532,480. These are stable snapshots,
not filesystem instantaneous peaks.

| Phase | Normal wall s | Interrupted wall s | Correct result |
|---|---:|---:|---|
| Clean | 0.285 | 0.290 | checksum 42, independent lock refused |
| Pack/verify/sync | 0.018 | 0.018 | verified archive and exact clean digest |
| Verification stage/sync | 0.028 | 0.053 | exact manifest |
| Restore/verify/publish | 0.059 | interrupted | same path, manifest |
| Independent publication recovery | n/a | 0.009 | journal verified LIVE_RESTORED |
| Warm | 0.013 | 0.015 | checksum 42, no compilation |
| Edit | 0.104 | 0.112 | checksum 43 |
| Exact source revert | 0.153 | 0.127 | checksum 42 |
| Test | 0.364 | 0.360 | 1 passed |

Restore timing excludes the final reporting snapshot; recovery timing
is only the journal/manifest recovery check, not the restore that preceded
the crash. Interrupted worker exited with status 75 after durable publish
rename; its wall time including process startup/toolchain checks was
0.186 s. Fresh independently locked recovery verifies the published
tree *before* advancing the journal, then subsequent stock operations
run normally. All three manifest digests (clean, parked, restored)
are identical within each run. The selected Mach-O debug map was
byte-identical before/after each same-path restore (614 lines, 11 filenames).
In **each** changed build, 6 of 7 actual Rust work products retained
their inode+SHA and moved into a different finalized session, with prior
descriptors retained during the build. Warm freshness and runtime
results were unchanged. No actual debugger breakpoint/variables test.

The microfixture is not a throughput benchmark and does not change the
stock Tokio idle/active results. Opt-in restoration remains internal.
Four new refusal tests include unverified CHILD_RUNNING, modified clean
artifact tree, expected packed digest mismatch before rename/release,
and unexpected active destination with preserved sentinel. The existing
independent crash/corruption tests still pass.

## Stop gate

This combined proof does not authorize production managed-store
build/run/park/restore or workspace enrollment. Advisory locks
cannot exclude bypass writers and do not prove every actual Cargo
descendant retains inherited descriptors. Production orphan tracking,
durable authorization/restart independent of the test coordinator,
every journal/fsync interruption boundary, disk-full and power-loss,
filesystem portability/ACL/xattrs, persistent recoverable archive policy,
real debugging and multi-crate work-product behavior remain required.
Only factory-created disposable data was archived/released; no user
target or source was enrolled or changed.
