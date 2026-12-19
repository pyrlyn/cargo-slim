---
title: "Restore phase profile and adoption gates (2026-12-03)"
tags:
  - cargo-slim
  - research
---

# Restore phase profile and adoption gates (2026-12-03)

The previous stock Tokio three-suite experiment restored in 9.799 s (excluding
the initial archive identity check), versus 2.916 s edit and 2.683 s revert in
that lifecycle run. The earlier unarchived stock baseline was 2.761 s / 2.438 s.
An idle archive at 136.98 MB is useful for space, not automatically for time.

## Bounded experiment

Run `python3 scripts/bench_restore_phases.py --repeats 3` (POSIX, no compiler
or network). The synthetic payload has 14 MiB of deterministic random data,
36 regular files including exact session/lock names; this is not Tokio or a
representative compression ratio. Six fresh owned-generation trials, alternating
order, on the same Mac, Python 3.14.7, low priority and concurrent unrelated
machine activity. Raw results: [JSON](restore-phases-2026-12-03.json).

| Median seconds | Existing restore | Opt-in verified inventory reuse |
|---|---:|---:|
| Archive identity | 0.012 | 0.010 |
| Stage extraction + complete verification | 0.506 | 0.309 |
| File/directory sync | 0.813 | 0.290 |
| Publication + pre/post full inventory | 0.758 | 0.653 |
| Total (including identity, excluding final reporting snapshot) | 2.567 | 1.290 |

All six generations matched their trusted manifest. The total ranges overlap
(0.798–3.662 and 0.915–2.229 s), and unchanged phases also vary;
**no established latency improvement or Tokio projection**. This tiny sample
primarily identifies sync and publication as worthwhile to profile.

Code inspection identifies four complete materialized-tree hash reads during
restore: stage verification, sync inventory, pre-publish and post-publish.
The opt-in internal prototype reuses only the verified stage manifest for the
sync list, avoiding one full logical read (14 MiB here, approximately 433 MB
in the prior Tokio workload). It does not remove fsync on any unique file or
directory, verification of every extracted payload, full stage verification,
pre/post publication verification or archive identity checking. Default stays
unchanged. A changed-stage test rejects the mutation and recovers from the
verified archive. A real child process exits at the post-rename failpoint;
the still-owning parent verifies publication and advances the durable journal.
This is process interruption, not independent restart or power loss.

## Adoption and recovery design (not implemented)

1. **Enrollment only for newly tool-created generation directories.** Explicit
   opt-in; no arbitrary existing target, build directory or archive adoption.
   A versioned ownership record binds private root identity, UID, generation
   identity, nonce, original absolute build/target paths, source workspace and
   Cargo/toolchain/profile/target inputs. Recheck inode/device/permissions and
   reject symlinks, external hardlinks, unsupported xattrs/ACLs or filesystem
   semantics; do not silently lose metadata. Reopening a known generation
   requires durable authorization, not a marker alone.
2. **Exclusive cooperative lifecycle.** Serialize all tool commands using a
   persistent lock outside the renamed directory; descendants keep it until
   exit. Cargo/rustc, debugger, linker, watcher and direct Cargo commands outside
   that wrapper can bypass a private advisory lock. Never assume it excludes
   them or infer safety from absent processes or a PID alone; document bypass
   risk, keep uncoordinated directories live and refuse parking when guarantees
   cannot be established. Do not install a transparent system interception.
3. **Recovery state machine.** Journal intent and expected identities before
   every rename, fsync file and parent, maintain signed/trusted local manifest
   digest and archive identity, and validate exact paths before publication.
   Before rename retain active; after donor rename simply verified donor
   rollback; after incomplete extraction leave partial stage quarantined;
   after atomic publication verify live tree before committing LIVE; after
   partial release never trust partial donor, restore intact archive separately.
   Unexpected active destination, corrupt metadata/archive or unverified
   child state must fail closed and preserve available evidence. Never overwrite
   user data. Archive-only release is a separate explicit operation with
   redundant recoverable copy or clearly accepted failure risk.
4. **Restart gate.** Existing factory-owned prototype has no reopen/resume API.
   Test actual independently restarted processes and lock handoff, stale PID
   reuse, orphan descendants, crash at every journal/rename/fsync boundary,
   journal truncation/corruption, disk-full, archive corruption, path reuse,
   and power-loss ordering on supported filesystems. Distinguish durability
   from process interruption; macOS/storage hardware flush semantics need
   independent validation. Keep original path spelling and session names,
   sibling locks, work-product aliases and debug maps; validate a debugger
   breakpoint/variables and unchanged/edit/revert actual compiler reuse.
5. **Performance policy.** Measure whole restore + Cargo invocation, cold/warm
   archive I/O, per-stage bytes and fsync latency across multiple rotated real
   workload repetitions. Archive only when idle duration and disk pressure
   outweigh restoration overhead; keep active generations live for iterative
   edits. Evaluate buffered/batched I/O and compression levels independently.
   No less verification or weaker durability merely to win a benchmark.

## Matched stock Tokio comparison harness

The Tokio lifecycle harness now accepts `--matched-repeats 2` together with
`--demonstrate-idle`, restoration from one verified archive. A single
clean native build creates that archive, then four alternating restores
(baseline, optimized, optimized, baseline) publish to exactly the original
private build/target paths. Every complete materialization is independently
checked against the same trusted manifest (contents, modes, times, paths,
hardlinks); the archive identity is rechecked each time. Except the final
active generation, each is retained in a distinct sibling in the same private
scratch; no repeated build or deletion between timing trials. The existing
unchanged/edit/revert and debugger-map checks run against the final active
generation, not every retained copy. This experiment does not claim that
interrupted comparison journals can be adopted after process restart.

Use the same read-only local source checkout, bundled lock and cached registry
inputs as the earlier native Tokio experiment:

```sh
nice -n 15 python3 scripts/bench_tokio_lifecycle.py \
  --source-repo /path/to/read-only/tokio-checkout \
  --registry ~/.cargo/registry --toolchain 1.100.0 \
  --jobs 1 --max-bytes 3000000000 --demonstrate-idle \
  --matched-repeats 2 --checkpoint /new/report.jsonl
```

The report includes per-trial phase/wall/CPU timings, process peak RSS (cumulative,
not per trial), artifact generation/store union and observed stable whole-scratch
logical/allocated peaks. Reservations estimate all retained copies with margin,
not a hard filesystem quota. Footprint-reporting walks grow with retained copies;
the timing phases and ABBA order help distinguish this effect from sync time,
but a single machine run is still conditional on load and filesystem caches.
The default unpaired lifecycle is unmodified. The native stock workload has
now completed; see [[stock-tokio-matched-restore-2026-12-03|matched results]].
