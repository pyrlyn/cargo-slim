---
title: "Persistent managed build/test CLI: generated fixture only"
tags:
  - cargo-slim
  - research
---

# Persistent managed build/test CLI: generated fixture only

The [[managed-store-preview|empty managed-store preview]] remains
read-only except for new-empty-root init. A separate opt-in executable
`scripts/managed_fixture_store.py` now exposes real **build and test**,
but only for the exact generated dependency-free fixture. This is not
arbitrary workspace enrollment, no real project is copied or executed,
and no user cache is adopted. It has no run/park/restore/release/delete
command. Do not use it on a real project or point it at an existing root.

Example on POSIX, using new private paths only:

```sh
base="$(mktemp -d)"
base="$(cd "$base" && pwd -P)"
python3 scripts/managed_fixture_store.py init --generated-fixture \
  --root "$base/fixture" --capability "$base/fixture.cap" --toolchain 1.100.0
python3 scripts/managed_fixture_store.py status --capability "$base/fixture.cap"
python3 scripts/managed_fixture_store.py build --capability "$base/fixture.cap"
python3 scripts/managed_fixture_store.py test --capability "$base/fixture.cap"
```

The explicit generated-source enrollment happens only during exclusive
init: the root and capability names must not exist. It creates private
source/src, build/target, Cargo home, HOME and TMPDIR; the immutable,
known generated Cargo.toml/lock/main.rs are stored there. The external
capability binds exact canonical paths, root/all directory and lock
device/inode identities, UID/nonce, and local native installed Cargo/rustc
version/sysroot/executable digests. It is a local credential, not signed
toolchain provenance or a same-UID adversarial security boundary. Never
share, commit, move or edit it. No existing workspace or cache is eligible.

Independent status/build/test invocations open known descriptor-relative
names without following symlinks, acquire the exact nonblocking exclusive
lock, compare owner marker/journal and path identities, and verify fixed
source bytes and a bounded manifest of private artifact/home/tmp state.
Cargo configuration at an ancestor path is refused by existence only
(no contents read). The actual Cargo and rustc pair is checked again
before execution. The command and sanitized environment are constructed
internally, offline/locked, one job, no arbitrary flags or ambient Cargo/
compiler/loader settings; Cargo home and all build paths are private.
Recheck exact path identities before and after actual execution and verify
reported artifacts. A successful build also executes only the known
generated binary to check checksum 42; test executes its one known test.

The journal records CHILD_RUNNING before launching, then READY only after
verified success; a failed or unknown child state is blocked, never
automatically cleared. The child inherits the lock while the controller
holds it. The separate [[managed-cargo-orphan-2026-12-03|controlled orphan experiment]]
demonstrates positive FD retention for a particular native path, not all
possible descendants. No production recovery authority is added here.
Unknown source/artifact/private-state changes or mismatched capability
fail before launching; no attempt to repair, adopt, remove or archive.
The CLI intentionally provides no cleanup or production cache command.

## Actual tiny persistent CLI verification

Run the bounded test harness (one single package, no dependencies):
```sh
nice -n 15 python3 scripts/bench_managed_fixture_store.py --toolchain 1.100.0
```

[Raw JSON](managed-fixture-store-2026-12-03.json) records separate init,
status, build, warm build, test and final status invocations using the same
persistent capability; local installed native Rust/Cargo 1.100.0,
LLVM 23.1.5, Apple Silicon macOS. Clean compiled with full debug/incremental,
warm compiled nothing, both runtime checksums 42, test one pass.
The final journal is READY, sequence 7. The fixture-only artifact union
was ~1.09 MB after build and ~2.69 MB after test; not real-app performance
evidence or an active-200MB result.

The test creates a *fake foreign pre-existing workspace* and sentinel
alongside the generated fixture. Init refuses that existing root.
Subsequent real build/test invocations deliberately contain ambient
external target/build/Cargo home/wrapper and invalid RUSTFLAGS values.
They pass using only the internally bound paths, with the fake foreign
sentinel and outer scratch entries unchanged. All actual compiler-artifact
paths were validated inside the managed roots. This proves the observed
controlled temporary region, not a global filesystem monitor or sandbox
guarantee against arbitrary code or OS tooling. The benchmark cleans only
its successfully verified disposable temporary region, retains it on
failure rather than cleaning a possibly live child.

Six additional non-compiling tests cover preview/foreign capability
refusal, tampered generated source, unexpected artifact and symlink,
concurrent lock and unverified child, ancestor config and failed child,
directory identity/capability movement and escape flags.

## Stop gate: real-project enrollment is NOT implemented

A real managed project would need independently approved source selection
and its ownership/content model, exact workspace/config/dependency/target
inputs, explicit trust for build scripts/proc macros/runtime code or a
genuine sandbox with filesystem/process/network boundaries, no external
user cache adoption, durable cross-process child ownership and recovery,
crash/power-loss tests and debugger/runtime/work-product parity on
representative stock builds. The currently verified generated fixture is
purposefully immutable and contains no build script/dependencies. None
of these safety proofs follows just from a directory marker or advisory
lock. Keep the public **real-workspace** path at blocked preview until
those gates are met, and preserve standard Cargo behavior by default.
