---
title: "Full-debug native stock Cargo profile sweep (2026-12-03)"
tags:
  - cargo-slim
  - research
---

# Full-debug native stock Cargo profile sweep (2026-12-03)

A two-member dependency-free fixture (32 non-inlined checksum functions)
was built with stock Rust/Cargo 1.100.0, LLVM 23.1.5, Apple Silicon macOS.
All modes retain the workspace's `debug = 2` and `incremental = true`;
the inherited mode uses no extra flags. Each variant was built clean,
unchanged, edited, then source-reverted, in two forward/reverse repetitions
(56 builds and 56 runtime checksums). One Cargo job, separate build and target
roots, offline/locked, isolated temporary directories, nice 15.
The reported bytes are **materialized active artifact union**, unique regular
file inodes across both roots, not archive/distribution size or peak disk.
Raw measurements: [JSON](stock-profile-sweep-2026-12-03.json).

```sh
nice -n 15 python3 scripts/bench_stock_profiles.py \
  --toolchain 1.100.0 --functions 32 --repeats 2
```

| Variant | Clean s | Warm s | Edit s | Revert s | Clean MB | Revert MB | Revert incremental MB |
|---|---:|---:|---:|---:|---:|---:|---:|
| Inherited | 0.417 | 0.025 | 0.223 | 0.208 | 1.434 | 1.487 | 0.392 |
| split-debuginfo=off | 0.318 | 0.024 | 0.202 | 0.199 | 1.434 | 1.448 | 0.392 |
| split-debuginfo=unpacked | 0.334 | 0.027 | 0.190 | 0.223 | 1.434 | 1.487 | 0.392 |
| split-debuginfo=packed | 0.440 | 0.029 | 0.345 | 0.336 | 3.814 | 3.828 | 0.392 |
| codegen-units=1 | 0.295 | 0.024 | 0.187 | 0.221 | 1.409 | 1.461 | 0.372 |
| codegen-units=4 | 0.272 | 0.032 | 0.205 | 0.198 | 1.425 | 1.477 | 0.385 |
| prefer-dynamic | 0.300 | 0.025 | 0.189 | 0.193 | 0.557 | 0.609 | 0.390 |

All times and sizes are medians of two samples. Raw ranges are retained.
The loaded host (including unrelated activity) and tiny fixture do not
establish speed gains: baseline clean samples ranged 0.290–0.545 s alone.
None of these modes changes the default CLI behavior or the user configuration.

## Actual flags and debug/runtime evidence

Cargo JSON reported profile debuginfo 2 for both units in all 56 builds.
All non-warm verbose compiler commands contained `-C debuginfo=2`,
`-C incremental=...`, and the respective selected variant flag.
Every warm build compiled zero units, edited and reverted builds compiled
two. The baseline inherited macOS split-debuginfo value was `unpacked`;
explicit unpacked produced an identical size. Every mode emitted a
nonempty Mach-O debug map (5–12 filename entries). Packed mode produced
two dSYM bundles, with DWARF variable entries in the final selected dSYM.
Other modes had object references but no variable entry in the inspected
final executable; this alone is not a debug-loss finding (DWARF may reside
in objects). Actual breakpoint/variable debugger parity remains unverified.

- **Split off:** only 2.6% less final active space, with different debug-map
  placement; not an established no-loss size optimization. Packed, although
  self-contained debug symbols may be useful for debugging/distribution,
  increased this active fixture size by about 157%. Neither changes the
  complete incremental payload meaningfully.
- **Codegen units:** 1 and 4 saved roughly 1.7% and 0.65% active space.
  One CGU reduced incremental bytes ~5.2% here, with no consistent edit/revert
  timing win. Large workloads need their own measurements including compile
  parallelism and work-product reuse.
- **Prefer dynamic:** 59.0% less active local fixture space, 497,632-byte
  executable became 60,112 bytes. But every dynamic sample failed normal
  direct execution without an added toolchain library search path. All
  checksums passed when explicitly adding `DYLD_LIBRARY_PATH` to the
  installed toolchain target libdir. The installed stock libstd dylib was
  1,499,584 bytes (read-only stat, external to artifact roots);
  its size is contextual, not a complete runtime dependency inventory.
  Unlike static linking this measures shared runtime storage outside the
  build tree; do not equate it with a deployable artifact size reduction.
  It is not a candidate for default behavior. Any future opt-in requires
  exact runtime dependency/linkage inventory, deployment/runtime policy,
  debugger verification and multi-project amortization.

These are microfixture measurements, not stock Tokio or a 200 MB claim.
The earlier 136.97 MB parked artifact+state result remains separate;
active full-debug Tokio remains around 433 MB. The next useful larger
experiment would compare stock baseline and selected explicit variants
with actual direct execution, linkage and debugger checks before considering
any option for routine use.

### Pinned Tokio follow-up harness

`scripts/bench_tokio_dynamic.py` runs the pinned three synchronization
integration suites in sequential, separately generated scratch workspaces,
baseline then prefer-dynamic (reverse order available for later replication).
Each has one clean build followed by warm/edit/revert, full debug and
incremental flags checked on actual Tokio compiler commands, all selected
test counts checked. It records active artifact union and complete incremental
tree, direct loader probes, explicit runtime-only toolchain loader path if
necessary, direct and recursive stock toolchain dylib inventory using
`otool -L`, and deduplicated external library bytes. System libraries are
reported separately; unresolved non-system dependencies prevent any
complete-runtime-size conclusion. The reported active+external byte total
is not a deployable bundle or a debug-parity claim. Mach-O debug maps are
observed, not compared as equivalent across flags.

```sh
nice -n 15 python3 scripts/bench_tokio_dynamic.py \
  --source-repo /path/to/read-only/tokio-checkout \
  --registry ~/.cargo/registry --toolchain 1.100.0 \
  --jobs 1 --max-bytes 3000000000 --checkpoint /new/report.jsonl
```

A durable optional JSONL checkpoint records each successfully verified phase.
No existing target or source working tree is touched; all writes and eventual
cleanup are scoped to temporary scratch. The composed stock workload is now complete; see
[[stock-tokio-dynamic-2026-12-03|paired measured results]].
No recommendation to enable dynamic linking by default.
