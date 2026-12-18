---
title: "Stock Tokio synchronization subset — 2026-12-03"
tags:
  - cargo-slim
  - research
---

# Stock Tokio synchronization subset — 2026-12-03

## Reproduce

The first bounded realistic-workload baseline uses the **ordinary stable
Rust 1.100.0 compiler with its native default codegen**, not ZRust, Cranelift,
the patched D2 Cargo, or a compiler cache wrapper.

- Tokio `0dfdc6ac20029a0c0271626379504318d4f1c7f2` (package v1.54.1).
- [Bundled Cargo.lock](../fixtures/tokio-0dfdc6ac/Cargo.lock) SHA-256
  `4293ba00e3ec5983a9fe8b93c332ed383e60013e0acb03dc35a156cb84aad5fc`
  (same resolved dependency snapshot as the earlier ZRust experiment).
- Only the **three integration test executables** `sync_mutex`,
  `sync_semaphore`, `sync_mpsc`, with Tokio's `full` feature.
  Not all Tokio library or integration tests; no full-workspace claim.
- Cargo 1.100.0 (3acc79c0c), rustc 1.100.0 (0ef1bc386), LLVM 23.1.5,
  aarch64-apple-darwin. Full test-profile debug=2, incremental=true.
  Cargo JSON and verbose flags verified full debug; dependency graphs
  exist in the actual separate build-dir. No legacy symbol mangling,
  prefer-dynamic, or modified Tokio crate type.
- Apple Silicon macOS, Darwin 27.0.0, 16 logical CPUs, one job, nice 15.
  Start load 15.06/14.08/12.41, end 13.69/13.90/12.45. One completed sample;
  these timings are diagnostic, not a statistical speed comparison.

Use an existing local Git checkout containing the exact revision and
an already populated Cargo registry (read only):

```sh
nice -n 15 python3 scripts/bench_tokio_stock.py \
  --source-repo /path/to/tokio-checkout \
  --registry "$HOME/.cargo/registry" \
  --toolchain 1.100.0 --jobs 1 --max-bytes 4000000000
```

The POSIX harness selects only an installed toolchain; it does not install,
fetch or publish anything. It extracts the pinned committed Git tree into
a fresh private temporary directory, copies the exact lockfile and
already-cached `registry/{cache,index,src}` into its own Cargo home,
and builds offline/locked with separate absolute `CARGO_BUILD_BUILD_DIR`
and `CARGO_TARGET_DIR`. Source preparation, lockfile and registry copies
are excluded from build wall timing. No user checkout, target, global
Cargo configuration or original registry is modified.

Equivalent test-build command inside the scratch environment:

```sh
cargo test --offline --locked -p tokio --features full --no-run \
  --message-format=json -vv --config profile.test.debug=2 \
  --test sync_mutex --test sync_semaphore --test sync_mpsc
```

The edit is the same semantics-preserving expression change used in the
earlier ZRust experiment:

```diff
- self.permits.load(Acquire) >> Self::PERMIT_SHIFT
+ (self.permits.load(Acquire) >> Self::PERMIT_SHIFT).wrapping_add(0)
```

File: `tokio/src/sync/batch_semaphore.rs`. Require exactly one edit anchor,
then verify byte-exact revert and unchanged lockfile hash. Test the three
selected executables directly with `--test-threads=1` after every phase,
requiring a successful nonempty libtest summary and identical test
counts in all phases. Separate test execution time from compilation.
The [raw numerical report](stock-tokio-subset-2026-12-03.json) contains
source hashes, actual compiler profile/flag evidence, test counts,
logical/allocated bytes and sampled peaks.

## Results

| Phase | Build wall, s | Compiled/fresh Cargo artifact records | Tests passed (failed) |
| --- | ---: | ---: | ---: |
| Clean | 36.180 | 84 / 0 | 149 (0) |
| Warm unchanged | 0.292 | 0 / 84 | 149 (0) |
| Edit | 2.761 | 6 / 78 | 149 (0) |
| Exact revert | 2.438 | 6 / 78 | 149 (0) |

Each phase passed 107 MPSC, 9 mutex and 33 semaphore tests; none were ignored,
measured or filtered out. Total 596 successful test executions. Test-only
wall times outside the build timer were 0.858 / 0.146 / 0.875 / 0.865 s.
The warm build did no compilation, while exact revert still recompiled
six Cargo artifact units. No stock-Cargo revert reuse beyond its normal
incremental behavior is claimed.

### Storage

MB decimal, hardlink-aware regular-file snapshot immediately after build;
incremental columns are nested portions of the artifact union, not
additional storage.

| Phase | Combined logical | Combined allocated | Full incremental tree logical | Three named incremental `.bin` files only |
| --- | ---: | ---: | ---: | ---: |
| Clean | 433.45 | 437.60 | 162.02 | 104.16 |
| Warm | 433.45 | 437.60 | 162.02 | 104.16 |
| Edit | 431.69 | 435.69 | 160.20 | 102.34 |
| Revert | 431.76 | 435.77 | 160.20 | 102.35 |

The separate **target-dir alone contains only 177 logical bytes** in
this test-only Cargo 1.100 layout; virtually all artifact storage is in
build-dir (431,764,636 logical bytes after revert). Counting only target-dir
would misleadingly suggest a near-zero build. The full incremental tree
after revert consists of 714 distinct regular-file inodes, of which only
21 are the three named `.bin` kinds. The 57.86 MB difference includes work
products and other files; it must not be ignored in a restorable cache.
Hardlink aliases elsewhere in the artifact directories are deduplicated
in the union; APFS clone accounting is still approximate.

Observed high-water samples (during runs every ~2 s plus boundaries):

- Artifact union: **441.55 MB logical / 445.54 MB allocated**.
- Whole scratch, including input copies, source, logs and artifacts:
  619.61 MB logical / 650.39 MB allocated.
- Read-only registry input snapshot: 165.20 MB logical / 189.02 MB
  allocated; it is copied, not compiled-output savings.

The 4 GB scratch budget and per-command limits are fail-closed sampled
guards, not OS-enforced instantaneous quotas. The script checks both
logical and allocated values and stops only its own process group if
the observed budget/time is exceeded. Sampling can miss transient peaks,
and the extra snapshot work is included in build wall time. The successful
run stayed well below the budget; no existing artifact was deleted.

## Interpretation and limitations

This is a first independent stock-Rust baseline for a realistic **subset**,
not a direct comparison with the 190-test-binary ZRust workload or a
claim that 200 MB is achievable. Unlike the old ZRust experiment, this
stock clean build already retained incremental state. The selected
stock subset alone is about 432 MB after revert, with full debug and no
compression. That makes a 200 MB objective on full Tokio harder, but
does not establish a general lower bound.

Two initial clean compilations also completed but their strict verbose-log
verification rejected the report before test validation. No timing/storage
numbers from those attempts are included. The final harness uses Cargo
JSON's profile, observed actual finalized graphs and supplemental verbose
flags; the successful sample verified all three.

Next: run the same pinned stock workload with a bounded repeated
edit/revert cycle and complete archive/reuse accounting, then expand to
more test executables when machine headroom permits. Measure full
debugger parity, CPU/RSS, more samples and peak storage on the
same workload before claiming a preserving optimization or speed gain.
