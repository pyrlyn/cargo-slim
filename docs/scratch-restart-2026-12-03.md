---
title: "Independent-process owned fixture recovery (2026-12-03)"
tags:
  - cargo-slim
  - research
---

# Independent-process owned fixture recovery (2026-12-03)

The earlier scratch lifecycle tested actual child exit while the original
parent held its lock. This slice tests **independent interpreters** opening
and locking separately after the original owner explicitly relinquishes
its lock. No compiler, network, externally selected target, arbitrary
archive or production CLI is involved.

The coordinator creates a new private fixture through the existing
factory, captures a separate in-memory capability and passes it to a new
interpreter via stdin. The capability binds the exact canonical root,
source, build and target path spellings (all derived from that private
root), root device/inode, lock device/inode and original marker bytes
including UID/nonce. The worker verifies the private root and marker,
opens the existing lock without following a symlink, verifies its inode,
takes the exclusive nonblocking lock, revalidates ownership and checks
journal identity and sequence. A marker alone is not a restart credential.
The internal test helper is **not** a production credential store,
same-UID adversarial security boundary or public enrollment interface.

The read-only observer reports durable state, sequence, active/donor
presence, blocked or planned recovery action, and whether integrity
validation is still required. It does not write the journal, rename,
restore, delete or claim that a candidate is already safe. Explicit test
recovery delegates to the existing journal/manifest/whole-tree verification,
and refuses unexpected states and unverified child processes.

## Verified independent-process tests

- Original owner releases its lock. A new interpreter parks and exits
  immediately after durable donor rename (exit 73), without cleanup.
  A third independent worker acquires the lock, observes without writes
  and explicitly rolls back to the original active path; exact full
  manifest including hardlink and finalized session/lock names matches.
- A separate restore worker exits immediately after durable publish
  rename (exit 74). A fresh process acquires the released lock, observes
  PUBLISHING and verifies the live tree before advancing the journal.
- Concurrent independent reopen while original lock is held fails.
  Foreign root or mismatched source/build/target binding/nonce fails;
  sentinel outside fixture unchanged. Replaced lock or invalid journal
  fails before return. Unexpected active materialization from a simulated
  bypass writer while parked is never overwritten.
- Unverified CHILD_RUNNING state fails closed, even if no child is alive.
  Corrupt archive after owned donor release fails closed and retains the
  evidence. Other rollback/corruption/stage tests remain in the original suite.

Run the bounded tests without Cargo:
```sh
python3 -m unittest discover -s tests -p test_scratch_restart.py -v
```

## Production adoption gates (not implemented)

Only new explicitly managed build/target roots should be eligible.
Enrollment must record durable capability separately from the directory,
exact workspace/toolchain/profile/target identity, source/build/target
paths, user opt-in and supported filesystem semantics. Never enroll an
existing arbitrary user cache or overwrite an existing target. The current
fixture does not persist the capability across loss of the test coordinator,
recognize arbitrary workspace identities, protect against a malicious same
UID, or prove filesystem/power-loss flush ordering. Path-based operations
remain subject to concurrent noncooperative mutation, so descriptor-relative
no-follow traversal, durable authorization and atomic conflict-free creation
need implementation and review before production exposure.

A cooperative lock cannot prevent direct Cargo, rustc, compiler wrappers,
debuggers or watchers from bypassing it. A detectable unexpected active
tree or unverified child is blocked, but absence of such evidence does not
prove other writes are excluded. Keep these roots private and live if
exclusive participation cannot be established; no arbitrary process kill,
global configuration modification or transparent interception. Any future
real CLI must explicitly enroll, support read-only status/dry-run, bind
every command to exact enrolled paths, and fail closed when runtime
ownership/quiescence cannot be established. No automatic eviction or
archive-only release of user caches.

Remaining validation: every journal/fsync/crash boundary, disk-full and
actual power loss, stale capability and process-group handling, ACL/xattrs,
actual debugger variable/breakpoint behavior, complete stock Cargo
reuse under an independently restarted controller. These gates do not
change the measured active storage (~433 MB for the pinned Tokio subset)
or claim production readiness.
