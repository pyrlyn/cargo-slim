#!/usr/bin/env python3
"""Inspect, verify, explain and (explicitly) prune the Cargo Slim unit store.

  stats    store usage and hit/miss counts from the event log
  verify   read-only integrity check; exit status 1 if anything is wrong
  explain  why units missed, by key dimension (names only, never values)
  timings  per-unit cache timing; critical path from `cargo build --timings`
  prune    preview removal of selected entries; nothing changes without --apply

Every command except `prune --apply` only reads. Output is sorted JSON so two
runs over the same store compare byte for byte.
"""
from __future__ import annotations

import argparse
from collections import Counter
import fcntl
import json
import math
import os
from pathlib import Path
import re
import stat
import sys
import time

sys.path.insert(0, str(Path(__file__).resolve().parent))
import slim_cache as cache  # noqa: E402
import slim_clone as clone  # noqa: E402

HEX64 = re.compile(r"^[0-9a-f]{64}$")
TMP_STALE_S = 3600
# Unreferenced blobs younger than this may belong to an insert whose entry is
# not written yet: never collect them.
GRACE_S = 600
LOCK_WAIT_S = 10


def open_store(path: Path | None) -> cache.Store:
    root = (path or cache.default_store()).absolute()
    try:
        return cache.Store(root).open(create=False)
    except cache.Ineligible as why:
        raise SystemExit(f"cargo-slim store {root}: {why}") from None


def read_events(store: cache.Store, since: float | None = None) -> list[dict]:
    path = store.root / "log" / "events.jsonl"
    events = []
    if not path.exists():
        return events
    for line in path.read_text(errors="replace").splitlines():
        try:
            event = json.loads(line)
        except (ValueError, RecursionError):
            continue
        if not isinstance(event, dict):
            continue
        if since is None or _number(event, "ts", 0) >= since:
            events.append(event)
    return events


def iter_entries(store: cache.Store):
    for path in sorted((store.root / "entries").glob("*/*/*.json")):
        try:
            entry = json.loads(path.read_text())
        except (OSError, ValueError):
            entry = None
        # Anything but an object is as unusable as a file that does not parse.
        yield path, entry if isinstance(entry, dict) else None


def _text(record: dict, key: str) -> str:
    """A string field of a stored record, or "" when it is missing or not a string.

    Entries and log lines come from disk; a damaged one must not crash a read-only command
    (cargo-slim-store reads them the same way)."""
    value = record.get(key)
    return value if isinstance(value, str) else ""


def _number(record: dict, key: str, default: float) -> float:
    value = record.get(key)
    return value if isinstance(value, (int, float)) and not isinstance(value, bool) else default


def _label(value) -> str:
    """The name a result or reason is counted under, whatever type the log line gave it."""
    if isinstance(value, str):
        return value
    if value is None or isinstance(value, bool):
        return str(value)
    return json.dumps(value, sort_keys=True, separators=(",", ":"))


def _methods(events: list[dict]) -> dict[str, int]:
    """Files restored per method; counts that are not positive whole numbers say nothing."""
    found: Counter = Counter()
    for event in events:
        methods = event.get("methods")
        for name in methods if isinstance(methods, dict) else ():
            count = _number(methods, name, 0)
            if count > 0 and math.isfinite(count) and count == int(count):
                found[name] += int(count)
    return dict(sorted(found.items()))


def _entry_digests(entry: dict) -> set[str]:
    """Blob digests an entry refers to, skipping malformed output records."""
    outputs = entry.get("outputs")
    found = {o["sha256"] for o in outputs if isinstance(o, dict) and isinstance(o.get("sha256"), str)} \
        if isinstance(outputs, list) else set()
    found |= {entry[k] for k in ("stdout", "stderr") if isinstance(entry.get(k), str) and entry[k]}
    return found


def _stored_dims(entry: dict) -> dict:
    """cache.short_dims of the entry's dims, with every missing or malformed part empty."""
    dims = entry.get("dims")
    dims = dims if isinstance(dims, dict) else {}

    def mapping(name: str, width: int) -> dict:
        found = dims.get(name)
        if not isinstance(found, dict):
            return {}
        return {k: (v if isinstance(v, str) else "")[:width] for k, v in found.items()}

    args = dims.get("args")
    return {
        "toolchain": _text(dims, "toolchain")[:16],
        "args": [(a if isinstance(a, str) else "")[:12] for a in args] if isinstance(args, list) else [],
        "cwd": _text(dims, "cwd")[:16],
        "env": mapping("env", 12),
        "externs": mapping("externs", 24),
    }


def regular_files(directory: Path):
    """Regular files below directory, never following symlinks."""
    for parent, dirs, names in os.walk(directory, followlinks=False):
        for name in sorted(names):
            path = Path(parent) / name
            yield path, path.lstat()
        dirs.sort()


# ------------------------------------------------------------------ stats

def stats(store: cache.Store, since: float | None) -> dict:
    entries = list(iter_entries(store))
    objects = [(p, i) for p, i in regular_files(store.root / "objects") if stat.S_ISREG(i.st_mode)]
    quarantine = list(regular_files(store.root / "quarantine"))
    tmp = list(regular_files(store.root / "tmp"))
    events = read_events(store, since)
    by_result = Counter(_label(e.get("result")) for e in events)
    by_reason = Counter(f"{_label(e.get('result'))}:{_label(e.get('reason'))}" for e in events)
    entry_index = {(_text(e, "l1")[:16], p.stem): e for p, e in entries if e}
    saved_ms = sum(_number(entry_index.get((_text(e, "l1"), _text(e, "variant")), {}), "rustc_ms", 0)
                   for e in events if e.get("result") == "hit")
    hits = [e for e in events if e.get("result") == "hit"]
    return {
        "store": str(store.root),
        "entries": len(entries), "unreadable_entries": sum(1 for _, e in entries if e is None),
        "units": len({(_text(e, "crate"), _text(e, "extra")) for _, e in entries if e}),
        "pinned_entries": sum(1 for _, e in entries if e and e.get("pinned")),
        "objects": {"files": len(objects), **{k: v for k, v in clone.space([store.root / "objects"]).items()
                                            if k != "files"}},
        "entries_bytes": sum(p.stat().st_size for p, _ in entries),
        "ident_records": sum(1 for _ in regular_files(store.root / "ident")),
        "quarantine": {"files": len(quarantine), "bytes": sum(i.st_size for _, i in quarantine)},
        "tmp_leftovers": len(tmp),
        "events": {
            "total": len(events), "by_result": dict(sorted(by_result.items())),
            "by_reason": dict(sorted(by_reason.items())),
            "restored_bytes": sum(_number(e, "bytes", 0) for e in hits),
            "restore_wall_ms": round(sum(_number(e, "wall_ms", 0) for e in hits), 1),
            "original_rustc_ms_of_hits": round(saved_ms, 1),
            "methods": _methods(events),
        },
        "note": "objects.physical_bytes is clone-aware: blocks shared with target outputs count once "
                "for the store. Target directories are not included here.",
    }


# ------------------------------------------------------------------ verify

def verify(store: cache.Store) -> dict:
    problems: list[str] = []
    root = store.root
    info = root.lstat()
    if info.st_uid != os.getuid() or info.st_mode & 0o077:
        problems.append("store root is not private to its owner")
    secret = root / "secret"
    if secret.exists() and (secret.lstat().st_mode & 0o077 or secret.stat().st_size != 32):
        problems.append("secret has wrong permissions or size")
    known: set[str] = set()
    for path, st in regular_files(root / "objects"):
        rel = path.relative_to(root)
        if not stat.S_ISREG(st.st_mode):
            problems.append(f"{rel}: not a regular file")
            continue
        if not HEX64.match(path.name) or path.parent.name != path.name[:2]:
            problems.append(f"{rel}: unexpected name")
            continue
        if st.st_mode & 0o222:
            problems.append(f"{rel}: writable blob")
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
        try:
            digest = clone._hash_fd(fd)
        finally:
            os.close(fd)
        if digest != path.name:
            problems.append(f"{rel}: content does not match its digest")
        else:
            known.add(path.name)
    referenced = 0
    for path, entry in iter_entries(store):
        rel = path.relative_to(root)
        if entry is None or entry.get("schema") != cache.SCHEMA:
            problems.append(f"{rel}: unreadable or unknown schema")
            continue
        if entry.get("l1") != path.parent.name:
            problems.append(f"{rel}: key does not match its directory")
        variant = cache.sha256_bytes(cache.canonical([entry.get("pinned", {}), entry.get("inputs", []),
                                                      entry.get("env_deps", {})]))[:32]
        if variant != path.stem:
            problems.append(f"{rel}: variant does not match its content")
        digests = [o.get("sha256") for o in entry.get("outputs", [])]
        digests += [entry.get(name) for name in ("stdout", "stderr") if entry.get(name)]
        for digest in digests:
            referenced += 1
            if digest not in known:
                problems.append(f"{rel}: missing or invalid blob {str(digest)[:16]}")
    for path, st in regular_files(root / "ident"):
        if not HEX64.match(path.name) or not HEX64.match(path.read_text().strip()):
            problems.append(f"{path.relative_to(root)}: malformed identity record")
    now = time.time()
    for path, st in regular_files(root / "tmp"):
        if now - st.st_mtime > TMP_STALE_S:
            problems.append(f"{path.relative_to(root)}: stale temporary file")
    for directory in ("objects", "entries", "ident"):
        for parent, dirs, names in os.walk(root / directory, followlinks=False):
            for name in dirs + names:
                if (Path(parent) / name).is_symlink():
                    problems.append(f"{(Path(parent) / name).relative_to(root)}: symlink in store")
    return {"ok": not problems, "objects_verified": len(known), "blob_references": referenced,
            "problems": sorted(problems)}


# ------------------------------------------------------------------ explain

def diff_dims(event: dict, entry: dict) -> dict:
    current, stored = event.get("dims") or {}, _stored_dims(entry)
    labels = event.get("arg_labels") or []
    out: dict = {}
    if current.get("toolchain") != stored["toolchain"]:
        out["toolchain"] = "changed"
    a, b = current.get("args", []), stored["args"]
    if a != b:
        changed = [i for i in range(max(len(a), len(b))) if i >= len(a) or i >= len(b) or a[i] != b[i]]
        out["args"] = [{"index": i, "option": labels[i] if i < len(labels) else "?"} for i in changed[:20]]
        if len(a) != len(b):
            out["arg_count"] = {"now": len(a), "stored": len(b)}
    if current.get("cwd") != stored["cwd"]:
        out["cwd"] = "changed"
    env_now, env_then = current.get("env", {}), stored["env"]
    env = {"added": sorted(set(env_now) - set(env_then)), "removed": sorted(set(env_then) - set(env_now)),
           "changed": sorted(k for k in set(env_now) & set(env_then) if env_now[k] != env_then[k])}
    if any(env.values()):
        out["env"] = env
    ext_now, ext_then = current.get("externs", {}), stored["externs"]
    externs = sorted(k for k in set(ext_now) | set(ext_then) if ext_now.get(k) != ext_then.get(k))
    if externs:
        out["externs"] = externs
    return out


def explain(store: cache.Store, crate: str | None, since: float | None) -> dict:
    by_unit: dict[str, list[dict]] = {}
    for _, entry in iter_entries(store):
        if entry:
            by_unit.setdefault(_text(entry, "crate") + _text(entry, "extra"), []).append(entry)
    report = []
    events = [e for e in read_events(store, since) if e.get("result") in ("miss", "pass")
              and e.get("crate") and (crate is None or e.get("crate") == crate)]
    for event in events:
        item = {"unit": event.get("unit"), "result": event["result"], "reason": event.get("reason")}
        if event["result"] == "miss" and event.get("dims"):
            ts = _number(event, "ts", 0)
            candidates = [e for e in by_unit.get(_text(event, "unit"), []) if _number(e, "created", 0) < ts
                          or _text(e, "l1")[:16] != event.get("l1")]
            if not candidates:
                item["detail"] = "no earlier entry for this unit: first compile with these inputs"
            else:
                closest = min(candidates, key=lambda e: len(json.dumps(diff_dims(event, e))))
                diff = diff_dims(event, closest)
                item["closest_entry_differs_in"] = diff or {"key": "same key; see reason (inputs or path)"}
        report.append(item)
    # str(): a log line without a reason counts as "None", as in cargo-slim-store.
    return {"events": report, "reasons": dict(sorted(Counter(str(r["reason"]) for r in report).items()))}


# ------------------------------------------------------------------ timings

def cargo_units(html: str) -> list[dict]:
    marker = "const UNIT_DATA = "
    start = html.index(marker) + len(marker)
    end = html.index("];", start) + 1
    return json.loads(html[start:end])


def critical_path(units: list[dict]) -> list[dict]:
    """Longest dependency chain ending at the last unit to finish."""
    if not units:
        return []
    by_id = {u["i"]: u for u in units}
    preds: dict[int, list[int]] = {}
    for unit in units:
        for key in ("unblocked_units", "unblocked_rmeta_units"):
            for child in unit.get(key) or []:
                preds.setdefault(child, []).append(unit["i"])
    current = max(units, key=lambda u: u["start"] + u["duration"])
    path = [current]
    while preds.get(current["i"]):
        current = max((by_id[i] for i in preds[current["i"]] if i in by_id),
                      key=lambda u: u["start"] + u["duration"])
        path.append(current)
    return list(reversed(path))


def timings(store: cache.Store, html_path: Path | None, since: float | None) -> dict:
    events = [e for e in read_events(store, since) if e.get("crate")]
    units = sorted(({"unit": e.get("unit"), "package": e.get("package"), "version": e.get("version"),
                     "result": e.get("result"), "reason": e.get("reason"), "wall_ms": e.get("wall_ms"),
                     "rustc_ms": e.get("rustc_ms")} for e in events),
                   key=lambda u: (-_number(u, "wall_ms", 0), str(u["unit"] or "")))
    report: dict = {"wrapper_units": units}
    if html_path:
        cargo = cargo_units(html_path.read_text())
        by_pkg = {}
        for e in events:
            by_pkg.setdefault((e.get("package"), e.get("version")), []).append(e)
        path = []
        for unit in critical_path(cargo):
            matches = [e for e in by_pkg.get((unit["name"], unit["version"]), [])
                       if unit.get("target", "").strip() in ("", "lib")]
            path.append({"package": unit["name"], "version": unit["version"],
                         "target": unit.get("target", "").strip() or "lib", "mode": unit.get("mode"),
                         "start_s": unit["start"], "duration_s": unit["duration"],
                         "cache": sorted({f"{e.get('result')}:{e.get('reason')}" for e in matches})})
        report["critical_path"] = path
        report["critical_path_s"] = round(sum(u["duration_s"] for u in path), 3)
        report["build_s"] = round(max((u["start"] + u["duration"] for u in cargo), default=0), 3)
    return report


# ------------------------------------------------------------------ prune

def _known_prune_entry(root: Path, lexical_root: Path, path: Path, entry: dict | None) -> bool:
    try:
        if not stat.S_ISREG(path.lstat().st_mode) or path.resolve() != root / path.relative_to(lexical_root):
            return False
    except OSError:
        return False
    if not isinstance(entry, dict) or type(entry.get("schema")) is not int or entry["schema"] != cache.SCHEMA:
        return False
    l1 = entry.get("l1")
    if not isinstance(l1, str) or not HEX64.fullmatch(l1) or l1 != path.parent.name:
        return False
    outputs = entry.get("outputs")
    if not isinstance(outputs, list) or any(not isinstance(o, dict) for o in outputs):
        return False
    digests = [o.get("sha256") for o in outputs]
    digests += [entry[k] for k in ("stdout", "stderr") if k in entry and entry[k] not in (None, "")]
    return all(isinstance(d, str) and HEX64.fullmatch(d) for d in digests)


def _read_stale_usage(store: cache.Store) -> dict[str, float]:
    path = store.root / "log" / "events.jsonl"
    used = {}
    try:
        if path.is_symlink() or path.parent.is_symlink() or not stat.S_ISREG(path.lstat().st_mode):
            raise OSError("not a local regular log")
        text = path.read_text()
    except (OSError, UnicodeError):
        raise SystemExit("cannot read usage history; no stale units selected") from None
    if not text.strip():
        raise SystemExit("empty usage history; no stale units selected")
    for line in text.splitlines():
        if not line.strip():
            continue
        try:
            event = json.loads(line)
        except (ValueError, RecursionError):
            raise SystemExit("invalid usage history; no stale units selected") from None
        if not isinstance(event, dict):
            raise SystemExit("invalid usage history; no stale units selected")
        if event.get("result") != "hit":
            continue
        l1, variant, ts = event.get("l1"), event.get("variant"), event.get("ts")
        if (not isinstance(l1, str) or not re.fullmatch(r"[0-9a-f]{16}", l1)
                or not isinstance(ts, (int, float)) or isinstance(ts, bool)
                or not 0 < ts <= sys.float_info.max):
            raise SystemExit("invalid hit in usage history; no stale units selected")
        # Old or unrecognized hits protect every matching key.
        key = f"{l1}/{variant}" if isinstance(variant, str) and re.fullmatch(r"[0-9a-f]{32}", variant) else l1
        used[key] = max(ts, used.get(key, 0))
    return used


def _last_used(path: Path, entry: dict, used: dict[str, float]) -> float | None:
    if "compile_ms" in entry or entry.get("pinned"):
        return None
    created = entry.get("created")
    if (not isinstance(created, (int, float)) or isinstance(created, bool)
            or not 0 < created <= sys.float_info.max or not re.fullmatch(r"[0-9a-f]{32}", path.stem)):
        return None
    prefix = entry["l1"][:16]
    try:
        mtime = path.lstat().st_mtime
    except OSError:
        return None
    return max(created, mtime, used.get(prefix, 0), used.get(f"{prefix}/{path.stem}", 0))


def prune(store: cache.Store, older_than_days: float | None, crate: str | None,
          quarantine: bool, apply: bool, unused_for_days: float | None = None) -> dict:
    root = store.root.resolve()
    lock_fd = None
    if apply:
        lock_fd = os.open(root / cache.PRUNE_LOCK, os.O_RDWR | os.O_CREAT, 0o600)
        # A restore or insert takes milliseconds to seconds, but a busy build
        # seldom leaves a gap.
        give_up = time.monotonic() + LOCK_WAIT_S
        while True:
            try:
                fcntl.flock(lock_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                if time.monotonic() > give_up:
                    os.close(lock_fd)
                    raise SystemExit("the store is busy: a build or another prune is using it") from None
                time.sleep(0.02)
    try:
        entries = list(iter_entries(store))
        now = time.time()
        used = {}
        idle = {}
        if unused_for_days is not None:
            if any(not _known_prune_entry(root, store.root, path, entry) for path, entry in entries):
                raise SystemExit("unrecognized manifest; no stale units selected")
            used = _read_stale_usage(store)
        chosen = []
        if older_than_days is not None or unused_for_days is not None or crate:
            for path, entry in entries:
                if entry is None or (crate is not None and entry.get("crate") != crate):
                    continue
                if older_than_days is not None and now - _number(entry, "created", now) < older_than_days * 86400:
                    continue
                if unused_for_days is not None:
                    last = _last_used(path, entry, used)
                    if last is None or now - last < max(unused_for_days * 86400, GRACE_S):
                        continue
                    idle[path] = last
                chosen.append((path, entry))
        chosen_paths = {p for p, _ in chosen}
        keep_refs: set[str] = set()
        for path, entry in entries:
            if path in chosen_paths:
                continue
            if entry is None:
                continue  # Unreadable entries keep nothing alive but are not removed here.
            keep_refs |= _entry_digests(entry)
        # Only a real digest names a blob path; anything else is a damaged record.
        candidates = {d for _, e in chosen for d in _entry_digests(e) if HEX64.match(d)}
        now = time.time()
        blobs = []
        for digest in sorted(candidates - keep_refs):
            path = store.object_path(digest)
            try:
                info = path.lstat()
            except FileNotFoundError:
                continue
            if not stat.S_ISREG(info.st_mode) or now - info.st_mtime < GRACE_S:
                continue
            blobs.append((path, info))
        quarantined = [(p, i) for p, i in regular_files(root / "quarantine")
                       if stat.S_ISREG(i.st_mode)] if quarantine else []
        plan = {
            "apply": apply,
            "entries": [{"unit": _text(e, "crate") + _text(e, "extra"), "created": e.get("created"),
                         "file": str(p.relative_to(store.root)),
                         **({"last_used": idle[p]} if p in idle else {})} for p, e in chosen],
            "blobs": len(blobs),
            "logical_bytes": sum(i.st_size for _, i in blobs) + sum(i.st_size for _, i in quarantined),
            # Deleting a clone frees only its private blocks; blocks shared
            # with target outputs stay allocated to those outputs.
            "physical_bytes_freed_estimate": sum((clone.private_size(p) or i.st_blocks * 512)
                                                 for p, i in blobs + quarantined),
            "quarantine_files": len(quarantined),
        }
        if apply:
            for path in [p for p, _ in chosen] + [p for p, _ in blobs] + [p for p, _ in quarantined]:
                resolved = path.parent.resolve() / path.name
                if root not in resolved.parents or path.is_symlink():
                    raise SystemExit(f"refusing to delete outside the store: {path}")
                path.unlink(missing_ok=True)
            for path, _ in chosen:
                try:
                    path.parent.rmdir()
                except OSError:
                    pass
        return plan
    finally:
        if lock_fd is not None:
            os.close(lock_fd)


def days(text: str) -> float:
    """An age in days. NaN and negative ages would select every entry, infinity none."""
    try:
        value = float(text)
    except ValueError:
        value = math.nan
    if math.isnan(value):
        raise argparse.ArgumentTypeError(f"invalid float value: {text!r}")
    if not math.isfinite(value) or value < 0:
        raise argparse.ArgumentTypeError(f"requires a finite number of zero or more: {text!r}")
    return value


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--store", type=Path, help="store directory (default: CARGO_SLIM_STORE or per-user cache)")
    sub = parser.add_subparsers(dest="command", required=True)
    for name in ("stats", "explain", "timings"):
        command = sub.add_parser(name)
        command.add_argument("--since", type=float, help="only events at or after this Unix time")
        if name == "explain":
            command.add_argument("--crate")
        if name == "timings":
            command.add_argument("--cargo-timings", type=Path, help="HTML report from cargo --timings")
    sub.add_parser("verify")
    pruning = sub.add_parser("prune")
    age = pruning.add_mutually_exclusive_group()
    age.add_argument("--older-than-days", type=days)
    age.add_argument("--unused-for-days", type=float, help="select units by creation and recorded last use")
    pruning.add_argument("--crate")
    pruning.add_argument("--quarantine", action="store_true", help="also remove quarantined files")
    pruning.add_argument("--apply", action="store_true", help="delete the previewed selection")
    args = parser.parse_args(argv)
    store = open_store(args.store)
    if args.command == "stats":
        result = stats(store, args.since)
    elif args.command == "verify":
        result = verify(store)
    elif args.command == "explain":
        result = explain(store, args.crate, args.since)
    elif args.command == "timings":
        result = timings(store, args.cargo_timings, args.since)
    else:
        if args.unused_for_days is not None and (not math.isfinite(args.unused_for_days) or args.unused_for_days <= 0):
            parser.error("--unused-for-days requires a finite positive number")
        if args.older_than_days is None and args.unused_for_days is None and not args.crate and not args.quarantine:
            parser.error("prune needs an explicit selection: --older-than-days, --unused-for-days, --crate or --quarantine")
        result = prune(store, args.older_than_days, args.crate, args.quarantine, args.apply, args.unused_for_days)
    print(json.dumps(result, indent=2, sort_keys=True))
    return 0 if result.get("ok", True) else 1


if __name__ == "__main__":
    sys.exit(main())
