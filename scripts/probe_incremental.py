#!/usr/bin/env python3
"""Measure whole-file lossless compression of completed rustc incremental caches.

Reads an existing incremental directory, never edits it. Requires a quiescent
build. Temporary streams are anonymous/short-lived, not persistent cache packs.
No Cargo patch or non-standard Python dependency is needed. This measures only
three named .bin files, not a complete restorable session: object/metadata
files, exact session directory names and sibling lock files must also survive.
It intentionally provides no restore/materialization command.
"""
from __future__ import annotations

import argparse
from collections import defaultdict
import gzip
import hashlib
import json
import lzma
import os
from pathlib import Path
import stat
import tempfile
import time

NAMES = frozenset({"dep-graph.bin", "query-cache.bin", "work-products.bin"})
CODECS = ("gzip-1", "gzip-5", "gzip-9", "xz-0", "xz-1", "xz-3")
BLOCK = 1024 * 1024


def inventory(root: Path) -> list[tuple[Path, os.stat_result]]:
    """Only named regular cache files; count hard links once, never follow symlinks."""
    if root.is_symlink() or not root.is_dir():
        raise ValueError(f"expected a real incremental directory: {root}")
    seen: set[tuple[int, int]] = set()
    files = []
    for directory, dirs, names in os.walk(root, followlinks=False):
        dirs[:] = sorted(d for d in dirs if not (Path(directory) / d).is_symlink())
        for name in sorted(set(names) & NAMES):
            path = Path(directory) / name
            info = path.lstat()
            if not stat.S_ISREG(info.st_mode):
                continue
            identity = (info.st_dev, info.st_ino)
            if identity not in seen:
                seen.add(identity)
                files.append((path, info))
    return files


def identity(info: os.stat_result) -> tuple[int, int, int, int, int]:
    return (info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns)


def stream(file, codec: str, mode: str):
    name, level = codec.split("-")
    if name == "gzip":
        if mode == "wb":
            return gzip.GzipFile(filename="", fileobj=file, mode=mode, compresslevel=int(level), mtime=0)
        return gzip.GzipFile(fileobj=file, mode=mode)
    if mode == "wb":
        return lzma.LZMAFile(file, mode=mode, format=lzma.FORMAT_XZ, preset=int(level))
    return lzma.LZMAFile(file, mode=mode)


def roundtrip(path: Path, expected: os.stat_result, codec: str) -> dict:
    """Materialize just one compressed file, restore through a streaming decoder and hash."""
    # No file inside the input cache is ever written or replaced. The temporary
    # stream is discarded even on error; the user specifies no destructive mode.
    with tempfile.TemporaryFile(mode="w+b") as packed:
        raw_hash = hashlib.sha256()
        raw_size = 0
        start = time.perf_counter()
        with path.open("rb") as src, stream(packed, codec, "wb") as dst:
            if identity(os.fstat(src.fileno())) != identity(expected):
                raise RuntimeError(f"cache changed before reading: {path}")
            while block := src.read(BLOCK):
                raw_hash.update(block)
                raw_size += len(block)
                dst.write(block)
            if identity(os.fstat(src.fileno())) != identity(expected):
                raise RuntimeError(f"cache changed during reading: {path}")
        compress_s = time.perf_counter() - start
        packed_size = packed.tell()
        packed.seek(0)
        restored_hash = hashlib.sha256()
        restored_size = 0
        start = time.perf_counter()
        with stream(packed, codec, "rb") as src:
            while block := src.read(BLOCK):
                restored_hash.update(block)
                restored_size += len(block)
        restore_s = time.perf_counter() - start
        if raw_size != expected.st_size or raw_size != restored_size or raw_hash.digest() != restored_hash.digest():
            raise RuntimeError(f"roundtrip mismatch: {path}")
        if identity(path.lstat()) != identity(expected):
            raise RuntimeError(f"cache changed after reading: {path}")
    return {
        "logical_bytes": raw_size,
        "packed_bytes": packed_size,
        "compress_hash_s": compress_s,
        "restore_hash_s": restore_s,
        "sha256": raw_hash.hexdigest(),
    }


def probe(root: Path, codecs: list[str]) -> dict:
    files = inventory(root)
    results = []
    for codec in codecs:
        totals = defaultdict(lambda: {
            "files": 0, "logical_bytes": 0, "packed_bytes": 0,
            "compress_hash_s": 0.0, "restore_hash_s": 0.0,
        })
        rows = []
        for path, info in files:
            data = roundtrip(path, info, codec)
            row = {"path": path.relative_to(root).as_posix(), **data}
            rows.append(row)
            for category in (path.name, "total"):
                total = totals[category]
                total["files"] += 1
                for key in ("logical_bytes", "packed_bytes", "compress_hash_s", "restore_hash_s"):
                    total[key] += data[key]
        results.append({"codec": codec, "by_kind": dict(totals), "files": rows})
    if any(identity(path.lstat()) != identity(info) for path, info in files):
        raise RuntimeError("cache changed while probing; rerun with all builders stopped")
    # A new cache generation appearing after the initial inventory is also a
    # signal that the input was not quiescent.
    if [(path, identity(info)) for path, info in inventory(root)] != [
        (path, identity(info)) for path, info in files
    ]:
        raise RuntimeError("cache inventory changed while probing")
    return {
        "mode": "independent whole-file streams; SHA-256 verified",
        "scope": sorted(NAMES),
        "excludes": "persistent manifest/index, filesystem overhead, live materialization, objects/metadata, links, session directories, sibling lock files, other cache files",
        "restore_supported": False,
        "results": results,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("incremental", type=Path)
    parser.add_argument("--codec", choices=CODECS, action="append")
    args = parser.parse_args()
    result = probe(args.incremental, args.codec or ["gzip-5"])
    print(json.dumps(result, indent=2, sort_keys=True))


if __name__ == "__main__":
    main()
