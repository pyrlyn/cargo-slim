---
title: "Read-only artifact reference and redundancy inventory — 2026-12-03"
tags:
  - cargo-slim
  - research
---

# Read-only artifact reference and redundancy inventory — 2026-12-03

This is a diagnostic step toward the active working-set goal. An exact
duplicate is **not** a safe artifact to delete, hardlink, or replace.
No user artifacts are changed.

## Reproduce

For a completed build, with all Cargo/rustc/debugging activity stopped:

```sh
nice -n 15 python3 scripts/artifact_inventory.py \
  --target-dir /path/to/target --build-dir /path/to/build \
  --debug-binary /path/to/target/debug/app \
  --hash-budget 96000000 --section-hash-budget 48000000
```

Build-dir defaults to target-dir. The roots may coincide or differ;
report each root and the device/inode-deduplicated union. Nonregular
entries and symlinks are not followed; outside hardlink aliases are
reported rather than silently discounted. Allocated blocks may
double-count cloned extents (APFS) and are not a physical-free-space
measurement.

The scanner records all regular-file aliases and size/mode/mtime/ctime/
link count, verifies unchanged file identities and re-walks after
inspection. It is not a lock manager: a matching lock-file name or the
absence of observed working-session files does not prove that no process
holds a kernel lock. Empty session directories are not counted by the
regular-file-based observation. Users must supply genuinely quiescent roots.

### What the measurements mean

- **Whole-file redundancy:** first group nonempty distinct inodes by
  length, then hash all members of a bounded group with SHA-256.
  Equal-size/equal-hash groups are evidence of identical payloads
  (not an authorization to replace a mutable inode). Existing aliases
  are counted once. The reported possible redundancy is
  `(distinct inodes - 1) * file length`. Skipped groups have only a
  size-based upper bound, not observed equality. Already-shared
  alias bytes are not an additional deduplication opportunity.
- **Debug-map protection:** explicitly select up to eight inventoried
  linked Mach-O binaries. The installed Darwin `dsymutil --dump-debug-map`
  only dumps the map, not a DWARF link or debugger session. Parse direct
  object references and `archive.rlib(member.o)` references; protect
  the entire archive carrier in the latter case, and propagate the
  reference to every hardlink alias of the same inode. Outside-root
  references are counted, not read. Missing/unresolved/malformed
  references are separately counted. The selected maps do not establish
  global reference coverage. All unobserved objects remain protected.
- **Incremental and Cargo state:** all files reachable under an
  incremental session/lock path are marked protected, including graph
  and query caches, .o/.rmeta work products, and any other session files.
  Existing finalized and working session shapes and sibling lock files
  are observed without changing them. Both legacy `.fingerprint` and
  Cargo 1.100's per-unit `fingerprint` paths are protected, as are
  debug sidecars and linked outputs. The kind totals are intentionally
  non-additive because aliases can belong to more than one kind.
- **Section-level experimental estimate:** inspect bounded file-backed
  sections of thin, little-endian Mach-O64 objects and linked outputs.
  Exclude zero-fill sections and reject malformed/out-of-file/overlapping
  section ranges. Hash groups of equal segment/name/length within a
  separate byte budget. The result measures equal *whole section bytes*,
  not the bytes that can legally be folded by a linker or removed from
  a running binary. It excludes archive members, relocations, padding,
  other object formats and shifted/subsection duplication. It is
  **non-additive to the whole-file estimate**.

No deletion candidate or "safe to remove" label is emitted, even when
all selected debug maps resolve. Future content-store design must
separately establish immutability, build ownership, debug-map/object
continuity and safe break-before-write behavior.

## Two measured fixtures

### Native stock Rust tiny application, split roots

Reproducible from an already installed stock compiler:

```sh
python3 scripts/bench_inventory_stock.py --toolchain 1.100.0 --functions 16
```

Stock Cargo/rustc 1.100.0, full debug, incremental on, one job and offline.
The helper builds only its own temporary, dependency-free two-crate
workspace and verifies the generated app's checksum. It then performs
the read-only inventory before cleaning its own scratch. See
[raw report](artifact-inventory-stock-fixture-2026-12-03.json).

| Snapshot | Logical bytes | Allocated bytes | Unique inodes |
| --- | ---: | ---: | ---: |
| Target-dir | 513,176 | 528,384 | 7 |
| Build-dir | 797,838 | 888,832 | 34 |
| Union | **1,311,014** | **1,417,216** | 41 |

Nine already-shared alias paths account for 48,266 logical alias bytes.
Two nonempty finalized sessions and their two original sibling locks
were observed, with no missing matched lock. One of two linked Mach-O
outputs was examined: 12 debug-map filename entries (7 direct object,
1 archive-member and 4 outside-root references), no malformed or
missing-inside-root entry. Eight referenced distinct inodes total
49,440 logical bytes; the remaining object still cannot be discarded.

The six same-size candidate groups were all hashed (1,025,613 bytes).
Five groups had identical payloads: **512,702 bytes** possible extra
whole-file logical redundancy (39.1% of this very small application).
By far the largest group was the final app copied to target-dir from
build-dir (495,424 bytes, two distinct inodes). A published rlib was
also copied (16,968 bytes, two inodes), and one of those archive copies
was referenced by the debug map. The remaining duplicates were small
Cargo state/tag files. No files were replaced. This is a useful
**candidate for examining Cargo's final-output copy/reflink policy**,
not proof of physical savings: APFS may already share the content,
and independent writes to published outputs must not corrupt the
build's original artifact.

Ten native Mach-O64 file headers parsed; the bounded equal-whole-section
estimate was 286,676 bytes. It largely reflects the copied app and
therefore must not be added to the whole-file result.

### Retained ZRust mixed Tokio subset (read-only, not stock Rust)

The coordinated, quiescent existing ZRust atomic-leaf mixed-backend
scratch target was inspected instead of rebuilding a real stock Tokio
workload while other projects were compiling. Attribution: ZRust
`c256eeae34c0810a777afa79c4a2e5925a521295`, Tokio `0dfdc6ac`, pinned
nightly-2026-11-24, profile test debug=2, backend auto (mixed), incremental
always and CARGO_INCREMENTAL=1, two build jobs/codegen threads, no
RUSTFLAGS or object cache, same three sync integration suites as the
stock benchmark. The ZRust run passed 149 tests; this scanner does not
rerun them. This is **not** ordinary stock rustc or a direct comparison
with the stock subset: generated code/debug completeness and compiler
behavior differ. Both logical artifact roots coincided in this dataset.
See [raw report](artifact-inventory-zrust-mixed-2026-12-03.json).

| Snapshot/reachable kind (overlapping categories) | Logical MB | Allocated MB | Unique inodes |
| --- | ---: | ---: | ---: |
| Entire union | **286.89** | **290.82** | 1,564 |
| Complete incremental-reachable subtree | 124.21 | 125.60 | 727 |
| Three incremental .bin kinds | 98.08 | 98.13 | 21 |
| Incremental .o/.rmeta work products | 26.12 | 27.44 | 692 |
| Objects | 40.89 | 42.46 | 814 |
| Archive carriers | 49.58 | 49.70 | 67 |
| Linked Mach-O outputs | 44.43 | 44.47 | 17 |
| Cargo state | 2.60 | 4.28 | 449 |

610 already-shared alias paths correspond to 25.36 MB of logical alias
bytes already deduplicated in the union. No outside-hardlink inodes or
skipped nonregular artifact paths were observed. Seven nonempty
finalized sessions and seven sibling locks matched; no files in a
working session or missing matching locks were observed. This is not
kernel lock verification.

The 114 same-size file groups were all hashed (980,661 bytes, below
96 MB budget); eight equal-content groups accounted for only
**19,392 bytes** additional whole-file payload redundancy. The largest
groups were small object files and Cargo fingerprint/timestamp files,
not deletable artifacts. Some identical objects were themselves
incremental work products. The exact-file technique cannot bridge
a tens-of-megabytes active-storage gap on this test-only mixed dataset.

All 831 selected native object/executable Mach-O64 files parsed.
They contained 53,360,656 file-backed section bytes, including
33.24 MB of text, 5.35 MB debug-info, 3.04 MB debug-string and
2.92 MB debug-line sections. All 662 equal-shape groups were hashed
(1,488,910 bytes, below 48 MB budget). Only **114,202 bytes** of equal
whole-section payload were observed; largest kinds were text 39,908,
debug-abbrev 20,342 and debug-line 19,200 bytes. Do not add these
to the file estimate or treat them as legally foldable sections.

The three integration test binaries' debug maps resolved successfully:

| Binary | Direct object refs | Archive-member refs | Outside-root refs |
| --- | ---: | ---: | ---: |
| sync_semaphore | 80 | 224 | 11 |
| sync_mpsc | 111 | 251 | 11 |
| sync_mutex | 55 | 245 | 12 |
| Total | **246** | **720** | **34** |

No malformed or missing-inside-roots entry; 259 distinct object/archive
carrier inodes totaling 23.09 MB logical were referenced. Only **3 of
17 linked outputs** were inspected. 568 object inodes (32.51 MB) were
not seen in these selected maps, but are **not cleanup candidates**:
other maps, incremental sessions, linker/archive members, build scripts
and debugging may still require them. The scan verified the regular
artifact identities unchanged and did not modify the other project's
scratch tree.

## Implications for the active 200 MB goal

- The earlier full-artifact stock Tokio subset archive reached 136.35 MB
  compressed, but still materialized 433.45 MB live. This new inventory
  has not yet been run on that stock Tokio target (its private scratch
  was cleaned). Do not transfer the mixed-backend bytes to stock Rust.
- Exact file dedup is very workload dependent: meaningful copied final
  outputs in the tiny *application* fixture, negligible redundancy in
  the mixed *test-only* fixture. Verify on a representative stock
  application and stock test subset before choosing an optimization.
- Next inspect archive-member objects and section-relative/content-defined
  chunk equality (including shifted payload fixtures), then classify
  potentially immutable generations and published output copies.
  A possible copy-on-write/reflink experiment must prove physical
  accounting, independent writes, rebuild correctness and debug parity;
  a same-inode hardlink is not a safe substitute for mutable outputs.
- Production eviction or compaction remains disabled; add explicit lock
  ownership, complete reference coverage, crash recovery and debugger
  parity before even considering a scoped reversible experiment.

This scan supplies diagnostics and guarded estimates, not a delete list
or achieved active-storage reduction.
