---
title: "Incremental cache codec probe — 2026-12-03"
tags:
  - cargo-slim
  - research
---

# Incremental cache codec probe — 2026-12-03

## Data and scope

The first probe reuses the completed Tokio scratch target from
[ZRust PR #51](https://github.com/pyrlyn/zrust/pull/51). It is motivation for
the separate stock-Cargo research, not a dependency, and not yet a stock-Cargo
benchmark. This checkout is Tokio `0dfdc6ac20029a0c0271626379504318d4f1c7f2`
with pinned nightly Cargo `ae8f06eb4`, incremental enabled, and the ZRust backend.
No new build was started for this measurement.

On the existing, quiescent target, run:

```sh
python3 scripts/probe_incremental.py <scratch-target>/debug/incremental --codec gzip-5 --codec xz-1
```

Both codecs independently compressed each complete file to a temporary
stream and restored the bytes through their decoders, verifying SHA-256 and
length for every one of 27 distinct regular-file inodes. No source artifact
was changed. All sizes below are decimal MB; the packed sizes are exact
temporary-stream payloads including each stream's codec headers/trailer, not
actual target-directory savings.

| Cache kind | Logical bytes (MB) | gzip-5 (MB) | xz-1 (MB) |
| --- | ---: | ---: | ---: |
| Dependency graphs (9 files) | 227.66 | 124.27 | 100.34 |
| Query caches (9 files) | 65.42 | 23.14 | 18.24 |
| Work products (9 files) | 0.10 | 0.06 | 0.06 |
| Total (27 files) | **293.19** | **147.47** | **118.63** |

Single low-priority M3 Max/macOS run, with unrelated work on the machine.
The summed per-file wall times (including SHA-256, reads/writes of the
temporary streams, not a rustc runtime or pure codec throughput benchmark):

| Codec | Compress + hash | Decode + hash |
| --- | ---: | ---: |
| gzip-5 | 5.21 s | 0.50 s |
| xz-1 | 16.73 s | 4.42 s |

The xz result is about 59.5% smaller than the uncompressed incremental
payload, but takes significantly longer in this one run. More important,
the 67.07 MB incremental budget implied by the previous 132.93 MB estimate
for all other artifact categories would still be exceeded by 51.56 MB
with xz. Even combining those idealized estimates would reach 251.56 MB
before cache index, filesystem overhead or uncompressed materialization.
The 200 MB goal is therefore not achieved.

Next: compare codecs on independent ordinary Rust/Cargo builds, investigate
shared content across incremental generations and serialization duplication,
and test safe, bounded restoration with real new edits, not just revert
hits. No codec should be made default based on one archived payload.

## Stock Cargo smoke check (unrelated to the ZRust data)

The debug wrapper uses only the ordinary Cargo CLI. A dependency-free
temporary crate built with stock Cargo/rustc 1.100.0 and no network validated
the expected rustc debug flags for dev, test, release and custom profiles,
plus inherit, full, off and line-tables-only. Its development profiles keep
incremental on. This validates the entry point, not debugger parity or the
speed/size estimates on a real stock workload; those remain release gates.
