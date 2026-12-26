---
title: "Managed-store interface preview"
tags:
  - cargo-slim
  - spec
---

# Managed-store interface preview

This is an explicit **non-production** scaffold for freshly created empty
directories. It is separate from the stock Cargo debug wrapper, older D2
patch and scratch park/restore benchmark. It has exactly three commands:
`init`, `status` and `plan`. There is no build/run, archive, restore,
eviction or deletion command. It cannot enroll any existing directory,
source workspace, artifact tree or user cache. Nothing activates by default.

On POSIX, choose two **new** canonical absolute paths with existing parent
directories: a root and a separate local capability file outside that root.
For a disposable example only, create a new private temporary parent and
use its canonical spelling:

```sh
base="$(mktemp -d)"
base="$(cd "$base" && pwd -P)"
python3 scripts/managed_store.py init --root "$base/root" --capability "$base/cap.json"
python3 scripts/managed_store.py status --capability "$base/cap.json"
python3 scripts/managed_store.py plan --capability "$base/cap.json" park
python3 scripts/managed_store.py plan --capability "$base/cap.json" restore
```

The capability is a local private credential: do not share, commit, move or
edit it. The root and capability must remain at the exact canonical bound
paths. Init creates the empty source placeholder and both build/target
directories; do not connect a real project or use them for Cargo yet.
It uses exclusive creation, private modes (root 0700, capability 0600),
separate UID/nonce/marker record, device/inode identities for all managed
directories and lock, fsync on records/directories. The external capability
is created last and never overwritten. If init fails after partially
creating a new scaffold, it leaves the new contents for diagnosis rather
than attempting deletion or adoption.

Later independent invocations validate the capability and path/identity
binding, securely open the known root-relative names without following
symlinks, acquire the existing exclusive lock non-blocking, and compare
owner/journal records and directory identity. Status reports only counts
of immediate entries and the state, not file names, contents, absolute
paths or nonce. Unexpected content changes the state to
`BLOCKED_UNEXPECTED_CONTENT` and is neither read nor adopted. Invalid
ownership/path/lock/journal state returns redacted refusal and exit 2.
Status and plans are read-only with an advisory lock; no journal or
filesystem changes. A valid plan currently returns exit 0 and
`status: blocked`, explicitly stating why park/restore cannot run. Exit 0
means the dry-run observation succeeded, not permission to mutate anything.

## What this verifies and what it does not

Ten fixture tests use separate interpreter invocations to demonstrate
new-only creation, private persistent capability, read-only observation,
blocked dry-runs, independent lock refusal, path/marker/nonce/lock and
directory replacement checks, and sentinel preservation. This does not
connect the scaffold to the witnessed scratch lifecycle yet.

The capability is not a same-UID adversarial security boundary. An advisory
lock cannot exclude bypass Cargo/rustc, a debugger or watcher. Unexpected
content is detectable here only because every valid scaffold is empty.
The current scaffold cannot prove writer quiescence for real enrolled
artifacts, safely authorize production mutation, or demonstrate power-loss
durability and all filesystem/ACL/xattr behavior. Keep the current read-only
observer until independently verified production enrollment, command
coordination, crash/recovery and exact-path/debug parity requirements are
met. No existing user target is eligible. See
[[scratch-restart-2026-12-03|scratch restart evidence]] and
[roadmap](roadmap.md).

## Managed Cargo build/run dry-run preview

```sh
python3 scripts/managed_store.py plan build --capability "$base/cap.json"
python3 scripts/managed_store.py plan run --capability "$base/cap.json" --profile release --debug full
```

These are still plan commands, not execution. They validate the same
persistent capability and exclusive cooperative lock, then emit a redacted
symbolic argv, working directory and environment bound to the owned
source/build/target roles. `--profile` allows only dev/release and
`--debug` allows only inherit/full/off/line-tables-only; the inherited
default emits no debug override and neither mode changes incremental.
Every plan is blocked because no real source, Cargo home, validated installed
toolchain or generation is enrolled. A future Cargo home must itself be
private and explicitly bound; the placeholder is not a created directory.
No ambient Cargo/compiler/toolchain/loader environment is inherited; recognized
override names are reported without values and keep the preview blocked.

Unknown arguments, manifest/target/config path overrides, custom profiles
and arbitrary program arguments following `--` are rejected. The preview
does not invoke Cargo, rustc, rustup, resolve an ambient executable, run a
program, install anything, or even create an artifact. Tests exercise the
CLI in independent processes and verify that injected environment values
and external file paths aren't echoed or used.

A future execution mode would need a separately authorized fixture
enrollment (not arbitrary workspace adoption), verified absolute stock
Cargo/rustc binaries, private offline Cargo home and dependency snapshot,
explicit allowlisted configuration, lock held through all child descendants,
durable child intent/result journal, and tests that actual compiler args,
runtime behavior and artifacts never escape bound paths. Cargo build scripts,
procedural macros and `cargo run` can execute project code with the caller's
privileges; this preview is not a sandbox. Do not enable actual managed
execution for untrusted or noncooperating projects. Park/restore remain blocked.

The [[managed-fixture-execution-2026-12-03|separate factory-owned execution gate]]
now runs one generated synthetic package with verified native binaries and
independent locks. It deliberately does not extend this preview to execute
anything in an initialized managed-store or user workspace.

The separate [[managed-fixture-store-2026-12-03|persistent generated-fixture-only build/test CLI]]
does execute the exact tool-generated dependency-free package. It uses a
distinct capability kind and never activates execution for this empty
preview, an existing user target or a real workspace.
