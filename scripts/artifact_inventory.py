#!/usr/bin/env python3
"""Read-only artifact/dedup safety inventory, never a prune or rewrite tool.

Count distinct build-dir and target-dir together, track existing hardlinks,
observe selected Mach-O debug maps, and estimate exact-content redundancy.
Unobserved references are NOT evidence of disposability. Section estimates
are non-additive and not linker-safe storage savings.
"""
from __future__ import annotations

import argparse
from collections import Counter, defaultdict
from dataclasses import dataclass, field
import hashlib
import json
import os
from pathlib import Path
import platform
import re
import shutil
import stat
import struct
import subprocess

BLOCK = 1024 * 1024
MACH64 = b"\xcf\xfa\xed\xfe"
OTHER_MACH_MAGICS = {b"\xfe\xed\xfa\xcf", b"\xce\xfa\xed\xfe", b"\xfe\xed\xfa\xce",
                     b"\xca\xfe\xba\xbe", b"\xbe\xba\xfe\xca", b"\xca\xfe\xba\xbf", b"\xbf\xba\xfe\xca"}
LINKED_TYPES = {2, 6, 8}  # MH_EXECUTE, MH_DYLIB, MH_BUNDLE
ZEROFILL_TYPES = {0x01, 0x0C, 0x12}
ARCHIVE_MEMBER = re.compile(r"^(.+\.(?:a|rlib))\((.+)\)$")
OBJECT_LINE = re.compile(r"^\s*(?:-\s*)?filename:\s*(.*?)\s*$")
FINAL_SESSION = re.compile(r"^s-[a-z0-9]+-[a-z0-9]+-[a-z0-9]+$")


def fingerprint(info: os.stat_result) -> tuple:
    # Allocation can settle on APFS without a content/metadata edit.
    return (info.st_dev, info.st_ino, info.st_mode, info.st_nlink,
            info.st_size, info.st_mtime_ns, info.st_ctime_ns)


@dataclass
class Record:
    info: os.stat_result
    paths: list[Path] = field(default_factory=list)
    kinds: set[str] = field(default_factory=set)
    relative_parts: dict[Path, tuple[str, ...]] = field(default_factory=dict)
    protections: set[str] = field(default_factory=set)
    debug_references: int = 0
    mach_type: int | None = None

    @property
    def size(self) -> int:
        return self.info.st_size

    @property
    def identity(self) -> tuple[int, int]:
        return (self.info.st_dev, self.info.st_ino)


@dataclass(frozen=True)
class Section:
    segment: str
    name: str
    offset: int
    size: int


@dataclass(frozen=True)
class DebugReference:
    path: str
    member: str | None


def canonical_root(root: Path) -> Path:
    if root.is_symlink() or not root.is_dir():
        raise ValueError("artifact root must be an existing real directory")
    return root.resolve()


def path_labels(path: Path, roots: dict[str, Path]) -> str:
    matches = [(len(root.parts), name, root) for name, root in roots.items() if path.is_relative_to(root)]
    if not matches:
        raise ValueError("path is outside both artifact roots")
    depth = max(match[0] for match in matches)
    chosen = [match for match in matches if match[0] == depth]
    labels = "+".join(sorted(match[1] for match in chosen))
    return labels + "/" + path.relative_to(chosen[0][2]).as_posix()


def classify(record: Record) -> None:
    for path in record.paths:
        # Only actual artifact-relative components are examined by inventory;
        # a parent workspace named incremental is not a cache classification.
        parts = record.relative_parts[path]
        if "incremental" in parts:
            record.kinds.add("incremental")
            record.protections.add("incremental-session-or-lock")
            if path.suffix == ".lock":
                record.kinds.add("incremental-lock")
            if any(part.endswith("-working") for part in parts):
                record.protections.add("working-session-seen")
            if path.name in {"dep-graph.bin", "query-cache.bin", "work-products.bin"}:
                record.kinds.add("incremental-bin")
            if path.suffix in {".o", ".rmeta"}:
                record.kinds.add("incremental-work-product")
        if any(part.endswith(".dSYM") for part in parts):
            record.kinds.add("debug-sidecar")
            record.protections.add("debug-sidecar")
        if any(part in {".fingerprint", "fingerprint"} for part in parts) or path.name in {".cargo-lock", ".rustc_info.json"}:
            record.kinds.add("cargo-state")
            record.protections.add("cargo-state")
        if path.suffix == ".o":
            record.kinds.add("object")
        if path.suffix in {".rlib", ".a"}:
            record.kinds.add("archive")
        if path.suffix in {".rmeta", ".d"}:
            record.kinds.add("metadata")
    if record.info.st_nlink > len(record.paths):
        record.protections.add("outside-hardlink-alias")
    # Even a duplicate or a file not seen in the selected debug maps can
    # be writable or needed by Cargo/rustc/linker/debugger. No safe-removal label.
    record.protections.add("references-not-proven-complete")
    if not record.kinds:
        record.kinds.add("other")


def inventory(target: Path, build: Path) -> tuple[dict[str, Path], list[Record], dict[Path, Record], dict]:
    roots = {"target": canonical_root(target), "build": canonical_root(build)}
    records: dict[tuple[int, int], Record] = {}
    path_map: dict[Path, Record] = {}
    skipped = Counter()
    seen_nonregular = set()
    for root in sorted(set(roots.values())):
        for directory, dirs, names in os.walk(root, followlinks=False):
            parent = Path(directory)
            dirs.sort()
            for name in list(dirs):
                path = parent / name
                if path.is_symlink():
                    if path not in seen_nonregular:
                        skipped["symlinks"] += 1
                        seen_nonregular.add(path)
                    dirs.remove(name)
            for name in sorted(names):
                path = parent / name
                if path in path_map or path in seen_nonregular:
                    continue
                info = path.lstat()  # strict; caller must ensure quiescence
                if not stat.S_ISREG(info.st_mode):
                    skipped["symlinks" if stat.S_ISLNK(info.st_mode) else "special_files"] += 1
                    seen_nonregular.add(path)
                    continue
                key = (info.st_dev, info.st_ino)
                record = records.setdefault(key, Record(info))
                if fingerprint(record.info) != fingerprint(info):
                    raise RuntimeError("artifact inode changed during inventory")
                record.paths.append(path)
                path_map[path] = record
    for record in records.values():
        record.paths.sort()
        for path in record.paths:
            matching = [root for root in roots.values() if path.is_relative_to(root)]
            # Most specific root determines path component classification.
            selected = max(matching, key=lambda root: len(root.parts))
            record.relative_parts[path] = path.relative_to(selected).parts
        classify(record)
    return roots, list(records.values()), path_map, dict(skipped)


def verify_unchanged(roots: dict[str, Path], path_map: dict[Path, Record], skipped: dict) -> None:
    # Rewalk to detect new aliases/files as well as edited/removed originals.
    _, _, later, later_skipped = inventory(roots["target"], roots["build"])
    if set(later) != set(path_map) or later_skipped != skipped or any(
        fingerprint(record.info) != fingerprint(later[path].info) for path, record in path_map.items()
    ):
        raise RuntimeError("artifact changed while scanning; rerun only when quiescent")


def incremental_session_observations(records: list[Record]) -> dict:
    finalized, working, other, locks = set(), set(), set(), set()
    for record in records:
        for path in record.paths:
            parts = record.relative_parts[path]
            if "incremental" not in parts:
                continue
            index = parts.index("incremental")
            if len(parts) <= index + 2:
                continue
            item = parts[index + 2]
            if len(parts) == index + 3 and item.endswith(".lock"):
                locks.add(path)
                continue
            if len(parts) <= index + 3:
                continue
            root = path.parents[len(parts) - 1]
            directory = root.joinpath(*parts[:index + 3])
            if item.endswith("-working"):
                working.add(directory)
            elif FINAL_SESSION.fullmatch(item):
                finalized.add(directory)
            else:
                other.add(directory)
    missing = sum(directory.with_name(directory.name.rsplit("-", 1)[0] + ".lock") not in locks
                  for directory in finalized)
    return {"observed_nonempty_finalized_sessions": len(finalized),
            "observed_nonempty_working_sessions": len(working),
            "observed_other_session_shapes": len(other),
            "sibling_lock_file_paths": len(locks),
            "finalized_sessions_missing_observed_matching_lock": missing,
            "scope": "regular-file paths only; empty directories and held kernel locks are not proved by this inventory"}


def totals(records: list[Record]) -> dict:
    allocated = [record.info.st_blocks * 512 if hasattr(record.info, "st_blocks") else None
                 for record in records]
    return {"unique_inodes": len(records), "logical_bytes": sum(record.size for record in records),
            "allocated_bytes": sum(allocated) if None not in allocated else None}


def hash_range(record: Record, offset: int = 0, size: int | None = None) -> str:
    if size is None:
        size = record.size
    if offset < 0 or size < 0 or offset + size > record.size:
        raise ValueError("hash range outside file")
    digest = hashlib.sha256()
    with record.paths[0].open("rb") as source:
        if fingerprint(os.fstat(source.fileno())) != fingerprint(record.info):
            raise RuntimeError("artifact changed before hash")
        source.seek(offset)
        remaining = size
        while remaining:
            data = source.read(min(BLOCK, remaining))
            if not data:
                raise RuntimeError("artifact shortened during hash")
            digest.update(data)
            remaining -= len(data)
        if fingerprint(os.fstat(source.fileno())) != fingerprint(record.info):
            raise RuntimeError("artifact changed during hash")
    return digest.hexdigest()


def duplicate_files(records: list[Record], roots: dict[str, Path], budget: int) -> dict:
    by_size = defaultdict(list)
    for record in records:
        if record.size:
            by_size[record.size].append(record)
    groups = [(size, items) for size, items in by_size.items() if len(items) > 1]
    groups.sort(key=lambda group: (-(len(group[1]) - 1) * group[0], group[0]))
    consumed = 0
    observed = []
    skipped_groups = skipped_upper = 0
    for size, items in groups:
        needed = size * len(items)
        if needed > budget - consumed:
            skipped_groups += 1
            skipped_upper += size * (len(items) - 1)  # size-only upper bound, not evidence
            continue
        consumed += needed
        by_hash = defaultdict(list)
        for item in items:
            by_hash[hash_range(item)].append(item)
        for matching in by_hash.values():
            if len(matching) > 1:
                observed.append({
                    "bytes_each": size, "distinct_inodes": len(matching),
                    "payload_redundancy_bytes": size * (len(matching) - 1),
                    "existing_alias_paths": sum(len(item.paths) for item in matching),
                    "kinds": sorted(set().union(*(item.kinds for item in matching))),
                    "protections": sorted(set().union(*(item.protections for item in matching))),
                    "example_paths": [path_labels(item.paths[0], roots) for item in matching[:4]],
                })
    observed.sort(key=lambda group: -group["payload_redundancy_bytes"])
    return {"same_size_candidate_groups": len(groups), "hashed_bytes": consumed,
            "hash_budget_bytes": budget, "skipped_candidate_groups": skipped_groups,
            "skipped_size_only_redundancy_upper_bound_bytes": skipped_upper,
            "observed_duplicate_groups": len(observed),
            "observed_payload_redundancy_bytes": sum(group["payload_redundancy_bytes"] for group in observed),
            "largest_groups": observed[:20]}


def decode_yaml_scalar(raw: str) -> str:
    """Only dsymutil filename scalar forms; fail closed on unsupported syntax."""
    if not raw:
        raise ValueError("empty filename")
    if raw.startswith("'"):
        if not raw.endswith("'"):
            raise ValueError("unterminated single quote")
        inside = raw[1:-1]
        if "'" in inside.replace("''", ""):
            raise ValueError("unescaped single quote")
        return inside.replace("''", "'")
    if raw.startswith('"'):
        value = json.loads(raw)  # supported double-quoted subset
        if not isinstance(value, str):
            raise ValueError("not a filename")
        return value
    if raw[0] in "[{&*!>|" or " #" in raw:
        raise ValueError("unsupported filename scalar")
    return raw


def debug_references(text: str) -> tuple[list[DebugReference], int]:
    refs = []
    malformed = 0
    for line in text.splitlines():
        match = OBJECT_LINE.match(line)
        if not match:
            continue
        try:
            value = decode_yaml_scalar(match.group(1))
            if not value or "\x00" in value or "\n" in value:
                raise ValueError("invalid filename")
            archive = ARCHIVE_MEMBER.match(value)
            refs.append(DebugReference(archive.group(1), archive.group(2)) if archive
                        else DebugReference(value, None))
        except (ValueError, json.JSONDecodeError):
            malformed += 1
    return refs, malformed


def apply_debug_map(text: str, roots: dict[str, Path], path_map: dict[Path, Record]) -> dict:
    refs, malformed = debug_references(text)
    counts = Counter()
    for ref in refs:
        path = Path(ref.path)
        if not path.is_absolute():
            counts["unresolved_relative"] += 1
            continue
        # Only metadata path resolution; no external object contents are read.
        resolved = path.resolve(strict=False)
        record = path_map.get(resolved)
        if record is None:
            category = "missing_inside_roots" if any(resolved.is_relative_to(root) for root in roots.values()) else "outside_roots"
            counts[category] += 1
            continue
        record.debug_references += 1
        record.protections.add("debug-map-archive-carrier" if ref.member else "debug-map-object")
        counts["matched_archive_member_refs" if ref.member else "matched_object_refs"] += 1
    return {"reference_entries": len(refs), "malformed_entries": malformed,
            "has_objects_marker": "objects:" in text, **dict(counts)}


def macho_sections(record: Record) -> tuple[str, int | None, list[Section]]:
    """Bounded, thin little-endian Mach-O 64-bit section metadata only."""
    with record.paths[0].open("rb") as source:
        if fingerprint(os.fstat(source.fileno())) != fingerprint(record.info):
            raise RuntimeError("artifact changed before header read")
        header = source.read(32)
        if header[:4] != MACH64:
            return ("unsupported-macho" if header[:4] in OTHER_MACH_MAGICS else "not-macho", None, [])
        if len(header) != 32:
            return "malformed-macho", None, []
        _, _, _, filetype, ncmds, sizeofcmds, _, _ = struct.unpack("<8I", header)
        if ncmds > 100_000 or sizeofcmds > min(16_000_000, record.size - 32):
            return "malformed-macho", filetype, []
        commands = source.read(sizeofcmds)
        if fingerprint(os.fstat(source.fileno())) != fingerprint(record.info):
            raise RuntimeError("artifact changed during header read")
    if len(commands) != sizeofcmds:
        return "malformed-macho", filetype, []
    cursor = 0
    sections = []
    try:
        for _ in range(ncmds):
            if cursor + 8 > len(commands):
                raise ValueError("short command")
            cmd, size = struct.unpack_from("<II", commands, cursor)
            if size < 8 or cursor + size > len(commands):
                raise ValueError("invalid command length")
            if cmd == 0x19:  # LC_SEGMENT_64
                if size < 72:
                    raise ValueError("short segment")
                count = struct.unpack_from("<I", commands, cursor + 64)[0]
                if 72 + count * 80 > size:
                    raise ValueError("invalid section table")
                for i in range(count):
                    start = cursor + 72 + i * 80
                    section_name = commands[start:start + 16].split(b"\0", 1)[0].decode("ascii")
                    segment_name = commands[start + 16:start + 32].split(b"\0", 1)[0].decode("ascii")
                    length = struct.unpack_from("<Q", commands, start + 40)[0]
                    offset = struct.unpack_from("<I", commands, start + 48)[0]
                    flags = struct.unpack_from("<I", commands, start + 64)[0]
                    if not length or (flags & 0xFF) in ZEROFILL_TYPES:
                        continue
                    if offset < 32 + sizeofcmds or offset + length > record.size:
                        raise ValueError("section outside file or overlaps header")
                    sections.append(Section(segment_name, section_name, offset, length))
            cursor += size
        if cursor != len(commands):
            raise ValueError("unused load command bytes")
        ranges = sorted((section.offset, section.offset + section.size) for section in sections)
        if any(previous[1] > current[0] for previous, current in zip(ranges, ranges[1:])):
            raise ValueError("overlapping file sections")
    except (ValueError, struct.error, UnicodeDecodeError):
        return "malformed-macho", filetype, []
    return "thin-macho64", filetype, sections


def inspect_macho(records: list[Record], budget: int) -> dict:
    seen = Counter()
    section_totals = Counter()
    by_shape = defaultdict(list)
    for record in records:
        # Avoid opening every Cargo JSON/text file; target native object/shared
        # files, executable-mode outputs and debug sidecars.
        if not (record.info.st_mode & 0o111 or "object" in record.kinds
                or "debug-sidecar" in record.kinds or any(p.suffix == ".dylib" for p in record.paths)):
            continue
        status, filetype, sections = macho_sections(record)
        seen[status] += 1
        record.mach_type = filetype
        if filetype in LINKED_TYPES:
            record.kinds.add("linked-macho-output")
            record.protections.add("linked-output")
        if status == "thin-macho64":
            for section in sections:
                key = (section.segment, section.name, section.size)
                by_shape[key].append((record, section))
                section_totals[f"{section.segment},{section.name}"] += section.size
    consumed = 0
    redundant = Counter()
    skipped = 0
    groups = [(key, items) for key, items in by_shape.items() if len(items) > 1]
    groups.sort(key=lambda item: (-(len(item[1]) - 1) * item[0][2], item[0]))
    for (segment, name, size), items in groups:
        needed = size * len(items)
        if needed > budget - consumed:
            skipped += 1
            continue
        consumed += needed
        digests = Counter(hash_range(record, section.offset, section.size) for record, section in items)
        redundant[f"{segment},{name}"] += sum((count - 1) * size for count in digests.values())
    return {"header_status": dict(seen), "file_backed_section_bytes": sum(section_totals.values()),
            "largest_section_kinds": dict(section_totals.most_common(20)),
            "same_shape_candidate_groups": len(groups), "skipped_candidate_groups": skipped,
            "section_hash_budget_bytes": budget, "hashed_section_bytes": consumed,
            "observed_equal_section_payload_bytes": sum(redundant.values()),
            "largest_equal_section_kinds": dict(redundant.most_common(20)),
            "scope": "only selected thin little-endian Mach-O64 file-backed sections; no archive members, relocations or linkability analysis; non-additive to whole-file estimate"}


def scan_maps(binaries: list[Path], roots: dict[str, Path], path_map: dict[Path, Record]) -> list[dict]:
    if not binaries:
        return []
    dsymutil = shutil.which("dsymutil") if platform.system() == "Darwin" else None
    if not dsymutil:
        raise RuntimeError("explicit debug-map scan requires installed Darwin dsymutil")
    results = []
    seen = set()
    for binary in binaries:
        path = binary.resolve(strict=True)
        record = path_map.get(path)
        if record is None or record.mach_type not in LINKED_TYPES:
            raise ValueError("debug binary must be an inventoried linked Mach-O output")
        if record.identity in seen:
            continue
        seen.add(record.identity)
        result = subprocess.run([dsymutil, "--dump-debug-map", str(path)],
                                capture_output=True, text=True, timeout=60)
        row = {"binary": path_labels(path, roots), "exit_code": result.returncode,
               "stderr_line_count": len(result.stderr.splitlines())}
        if result.returncode == 0:
            row.update(apply_debug_map(result.stdout, roots, path_map))
        results.append(row)
    return results


def run_inventory(target: Path, build: Path, binaries: list[Path], hash_budget: int, section_budget: int) -> dict:
    roots, records, path_map, skipped = inventory(target, build)
    sections = inspect_macho(records, section_budget)
    maps = scan_maps(binaries, roots, path_map)
    duplicate = duplicate_files(records, roots, hash_budget)
    # Detect renamed/removed aliases and inodes changed during all scans.
    verify_unchanged(roots, path_map, skipped)
    actual_kinds = defaultdict(list)
    for record in records:
        for kind in record.kinds:
            actual_kinds[kind].append(record)
    return {
        "scope": "read-only quiescent artifact inventory; no removal/replacement authorization",
        "root_layout": "same-root" if roots["target"] == roots["build"] else "distinct-roots",
        "roots": {name: totals([record for record in records if any(
            path.is_relative_to(root) for path in record.paths)]) for name, root in roots.items()},
        "union": totals(records),
        "existing_hardlink_alias_paths": sum(len(record.paths) - 1 for record in records),
        "existing_shared_logical_alias_bytes": sum((len(record.paths) - 1) * record.size for record in records),
        "outside_link_inodes": sum("outside-hardlink-alias" in record.protections for record in records),
        "skipped_nonregular_paths": skipped,
        "reachable_kind_totals_nonadditive": {kind: totals(items) for kind, items in sorted(actual_kinds.items())},
        "incremental_session_observations": incremental_session_observations(records),
        "debug_maps": {"linked_output_candidates": sum(record.mach_type in LINKED_TYPES for record in records),
                       "selected_maps": maps,
                       "referenced_unique_inodes": totals([record for record in records if record.debug_references]),
                       "object_inodes_not_observed_in_selected_maps": totals(
                           [record for record in records if "object" in record.kinds and not record.debug_references]),
                       "coverage_complete": False,
                       "warning": "unobserved objects remain protected; other binaries, archive members, Cargo, rustc and debugger references may exist"},
        "whole_file_duplicates": duplicate,
        "mach_o_sections": sections,
        "warning": "all redundancy estimates are potential exact-content payload reuse, not active on-disk savings, safe hardlink replacements, or deletion candidates",
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--target-dir", type=Path, required=True)
    parser.add_argument("--build-dir", type=Path, help="default: same as target-dir")
    parser.add_argument("--debug-binary", type=Path, action="append", default=[],
                        help="explicit inventoried Mach-O binary; read-only dump-debug-map")
    parser.add_argument("--hash-budget", type=int, default=128_000_000)
    parser.add_argument("--section-hash-budget", type=int, default=64_000_000)
    args = parser.parse_args()
    if not 0 <= args.hash_budget <= 1_000_000_000 or not 0 <= args.section_hash_budget <= 1_000_000_000:
        parser.error("each hash budget must be 0..1 GB")
    if len(args.debug_binary) > 8:
        parser.error("at most eight explicitly selected maps per bounded scan")
    print(json.dumps(run_inventory(args.target_dir, args.build_dir or args.target_dir,
                                   args.debug_binary, args.hash_budget, args.section_hash_budget), indent=2))


if __name__ == "__main__":
    main()
