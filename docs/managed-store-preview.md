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

Seven fixture tests use separate interpreter invocations to demonstrate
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
[scratch restart evidence](scratch-restart-2026-12-03.md) and
[roadmap](roadmap.md).
