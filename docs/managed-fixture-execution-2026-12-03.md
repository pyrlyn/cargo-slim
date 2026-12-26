---
title: "Factory-owned managed stock Cargo execution gate"
tags:
  - cargo-slim
  - research
---

# Factory-owned managed stock Cargo execution gate

This is the next **fixture-only** gate after the managed-store read-only
preview. It is not an execution command for an enrolled/user workspace.
`scripts/managed_fixture_execution.py` generates one known single-package,
dependency-free source and lockfile in a fresh private factory directory;
it accepts only an already installed numeric native Rust release.
No arbitrary target, project, root, toolchain executable, extra Cargo args,
runtime args or park/restore/delete operation are exposed.

```sh
nice -n 15 python3 scripts/managed_fixture_execution.py --toolchain 1.100.0
```

The coordinator locates only the conventional existing native Rustup
installation for the OS account, without calling Rustup or inheriting
PATH/HOME overrides. It verifies Cargo/rustc versions and native sysroot,
records the two executable SHA-256 hashes, and checks them again in every
independent worker. This is identity evidence for the local installed pair,
not signed provenance verification. The private Cargo home, HOME, TMPDIR,
source, build-dir and target-dir have exact identities bound to the
fixture capability. Workers reject changed source/lock/manifest, unexpected
ancestor Cargo configuration (presence check only), directory replacement,
unrecognized phase and arbitrary flags. They construct a fixed environment
and build/test argv with offline/locked and one job; no ambient Rust flags,
wrappers, Cargo target path or dynamic loader overrides are inherited.
No tool installs or dependency accesses are needed.

The original owner relinquishes its lock. Each phase is a separately
started interpreter, opening the existing fixture capability and taking
an exclusive nonblocking lock; the controlled child inherits the descriptor
while the owner holds it. Durable journal states record child intent/result
and the next allowed phase. After every Cargo invocation all reported
artifact paths must exist within the bound build/target directories;
the unchanged warm phase must have no rebuild, all other phases must
compile. Any validation failure marks the generation unverified rather than
allowing another phase. Before success-only factory cleanup a fresh
independent lock and final LIVE/complete journal are verified; a failure
retains only our generated scratch rather than deleting a potentially live
orphan tree.

## Actual stock result

[Raw measured JSON](managed-fixture-execution-2026-12-03.json) records native
Rust/Cargo 1.100.0, LLVM 23.1.5, Apple Silicon, full debug and incremental.
One tiny fixture, not performance evidence for real applications.

| Phase | Cargo wall s | Compiled | Runtime result | Active union MB |
|---|---:|---|---|---:|
| Clean build | 0.286 | yes | 42 | 1.089 |
| Warm build | 0.016 | no | 42 | 1.089 |
| Edited build | 0.106 | yes | 43 | 1.109 |
| Exact revert build | 0.116 | yes | 42 | 1.114 |
| Cargo test | 0.351 | yes | 1 test passed | 2.714 |

Cargo JSON confirms debug level 2; actual non-warm Rust compiler commands
include debug=2 and incremental under the distinct bound build directory.
All outputs stayed inside the two roots, including the test executable.
Warm had no rustc invocation (not new flag evidence). Each child completed
with journal LIVE, and a fresh final controller verified completion.

## Independent child lock and refusal tests

Four additional lightweight tests validate the fixed command/environment,
reject foreign/symlink artifact destinations and arbitrary arguments, and
exercise actual process exit while a **controlled Python fixture child**
still holds the inherited lock. A separate controller exits without
unlocking, independent reopen fails while that child lives, and after it
releases the descriptor a fresh controller still refuses execution because
CHILD_RUNNING is unverified. This proves the inherited descriptor behavior
for that controlled child, **not** that every Cargo/rustc descendant retains
the lock after a controller crash. Production orphan tracking/quiescence,
all journal/fsync boundaries, OS/power-loss behavior and uncooperative
writers still require validation.

This harness is not a sandbox for build scripts, proc macros, compiler
wrappers or user code. Actual managed-store build/run, park/restore and
arbitrary project enrollment remain blocked. The next meaningful gate
would be independent restart/child ownership plus a more realistic trusted
multi-crate fixture, before considering production integration. No further
CLI preview surface or user workspace changes are implied.
