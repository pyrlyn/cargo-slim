---
title: "Actual Cargo and build-script lock after controller exit"
tags:
  - cargo-slim
  - research
---

# Actual Cargo and build-script lock after controller exit

A narrow follow-up to the [[managed-fixture-lifecycle-2026-12-03|combined factory lifecycle]].
The previous gate observed the lock while a real Cargo process ran and
a separate controlled Python child after controller exit. This experiment
uses an actual stock Cargo process and actual Rust `build.rs` descendant.
It is still a wholly generated factory fixture, not real workspace enrollment,
production orphan recovery or permission to terminate any user process.

```sh
nice -n 15 python3 scripts/managed_cargo_orphan.py --toolchain 1.100.0
```

## Controlled protocol

1. The coordinator creates the same private single-crate source, lockfile,
   exact bound paths and existing verified stock Cargo/rustc pair. The
   generated `build.rs` only writes readiness within private TMPDIR, waits
   at most ten seconds for a release signal file, and records completion.
   No dependencies, installs, network, arbitrary project or extra caller
   arguments. The source and directory identities are independently
   verified before execution.
2. A separate controller acquires the owner lock, durably records
   CHILD_RUNNING with a unique run ID, then spawns a dedicated watcher
   with the inherited lock FD. The watcher verifies that FD and exact
   identities, launches real Cargo with that descriptor, **closes its own
   copy without unlocking**, and waits for Cargo's actual exit status.
   Thus the watcher cannot explain a retained lock after controller exit.
3. The actual build script passively checks whether its specified FD
   references the exact lock device/inode (F_GETFD and metadata/fstat,
   no acquisition, duplication, unlock, or close). It signals readiness
   and waits. The controller then exits itself with status 76, without
   executing a cleanup/unlock path. No other process is deliberately
   terminated. The coordinator verifies both generated process IDs are
   still present (signal 0, no delivered signal) and the script is still
   waiting, then attempts an independent exclusive nonblocking reopen.
4. Release only the owned build script's wait flag. The watcher captures
   actual Cargo exit, stdout/stderr digests and run identity in a
   separately published, fsynced result record. A fresh independently
   locked validator confirms the normal restart observer still refuses
   unverified CHILD_RUNNING, matches completion/log identity, verifies
   actual full-debug/incremental invocation, complete reported artifact
   and build-script out-dir paths, and runs the known generated binary
   with checksum 42. Only the fixture-specific positive evidence allows
   recording this controlled run as LIVE and cleaning our own completed
   scratch. A missing lock/descendant FD remains negative and blocked,
   even if the controlled final output is readable.

## Measured result

[Raw JSON](managed-cargo-orphan-2026-12-03.json), native Rust/Cargo 1.100.0
(LLVM 23.1.5) on Apple Silicon macOS, one bounded single-package build.

| Observation | Result |
|---|---|
| Controller exited itself while actual Cargo + build.rs were live | Exit 76 |
| Watcher closed its inherited lock copy before observation | Yes |
| Independent fresh nonblocking owner lock refused after controller exit | Yes |
| Actual build.rs inherited exact lock FD device/inode | Yes |
| Watcher observed actual Cargo exit | 0 |
| Artifact units / build-script output path | 2 units, bound roots |
| Full-debug/incremental actual compiler flags | Yes |
| Generated executable runtime checksum | 42 |
| Ordinary restart refused unverified child state before validation | Yes |
| Fixture-specific independently verified final journal | LIVE |
| Final active artifact union | 2,213,904 logical / 2,441,216 allocated bytes |

The important distinction is now observed: for this native Cargo and
generated build-script path, the controller's death did not release
the lock while actual descendants were alive, and the build script
itself retained the exact descriptor. The watcher did not hold it.
The deliberate exit was of **only our controller**. The build script
and Cargo completed normally after release. Four additional lightweight
tests jointly check wrong inherited FD refusal, mismatched journal/run
identity, exclusive regular watcher records, and bounded wait.

## Remaining production blockers

This is a positive controlled experiment, not universal descendant
ownership evidence. A different Cargo version, rustc wrapper, compiler,
linker, process launcher, application or build script may close descriptors,
spawn detached children or bypass the cooperative lock entirely.
A watcher result is trusted in this generated protocol but not a general
durable recovery authority. No PID polling alone establishes safe
quiescence. No production transition may infer safety solely from a
surviving advisory lock or a missing process. Actual independent durable
authorization, complete process/descendant ownership and result recovery,
all failure and power-loss boundaries, portability, debugger parity and
multi-crate realistic workloads remain gates. The managed-store CLI
still blocks build/run/park/restore and arbitrary user cache adoption.
