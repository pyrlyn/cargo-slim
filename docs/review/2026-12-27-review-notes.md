---
title: Review notes (Dec 27)
tags:
  - cargo-slim
  - research
---

# Review notes (Dec 27)

Findings of the Dec 27 review that are not bugs. The bugs found in the same review are fixed in
the pull request "fix: read damaged store entries without crashing slim_store.py".

> [!NOTE]
> All three findings are resolved: both tools refuse a negative or infinite `--older-than-days`,
> `stats` reads log lines with wrong types, and the `zig` CI jobs run `tests/test_slim_store.py`
> against `cargo-slim-store`. The notes below describe the state of Dec 27.

## The Python and Zig store tools are compared only by hand

`tests/test_slim_store.py:32` runs the store-tool tests against another implementation when
`CARGO_SLIM_TEST_STORE_TOOL` is set, but no CI job sets it, so the Zig `cargo-slim-store` and
`scripts/slim_store.py` can drift apart unnoticed. The fix above is an example: the Zig tool read
missing entry fields as empty while the Python reference crashed on them. Suggestion: build
`cargo-slim-store` in the macOS job and run `tests/test_slim_store.py` a second time with the
variable set.

## Event-log numbers are trusted

`scripts/slim_store.py:59` compares `ts` with `--since`, and lines 111-112 sum `bytes` and
`wall_ms` of hit events. A log line where one of these is a string raises `TypeError` in `stats`
and in every command that reads events. The wrapper writes the log, so this needs a damaged or
hand-edited file; reading those fields with the same type check as the entry fields would make
the commands as tolerant as the rest of the tool.

## `prune --older-than-days` accepts negative and infinite ages

`days()` refuses NaN, but a negative value selects every entry (no entry is younger than a
negative age), so `prune --older-than-days -1 --apply` empties the store, and `inf` selects
nothing. `--unused-for-days` already requires a finite positive number; the same rule (finite,
zero or more) for `--older-than-days` in both tools would remove the sharp edge.
