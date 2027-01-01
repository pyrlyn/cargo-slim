"""Copy-on-write materialization with a portable copy fallback.

On APFS, ``clonefile(2)`` gives the destination its own inode whose blocks are
shared with the source until either side writes; a write to one never shows
in the other. Anywhere else (other filesystems, another volume, other OSes)
the bytes are copied. Hard links are never used: a writable hard link to a
store blob would let a build mutate the shared artifact.

Physical space is measured with APFS's clone-aware private size or, on Linux,
the shared extents FIEMAP names, not file lengths or ``st_blocks`` (which
count shared blocks once per file).
"""
from __future__ import annotations

import errno
import hashlib
import os
from pathlib import Path
import struct
import sys

MODE_ENV = "CARGO_SLIM_MATERIALIZE"  # "auto" (default) or "copy"
CHUNK = 1 << 20
CLONE_NOFOLLOW = 0x0001
CLONE_NOOWNERCOPY = 0x0002
# Errors meaning "this filesystem or pair of paths cannot clone": copy instead.
UNSUPPORTED = {errno.ENOTSUP, errno.EXDEV, errno.ENOSYS, getattr(errno, "EOPNOTSUPP", errno.ENOTSUP)}

_libc = None


def _darwin_libc():
    global _libc
    if _libc is None:
        import ctypes  # Only when cloning: keeps wrapper start-up cheap.

        _libc = ctypes.CDLL(None, use_errno=True)
        _libc.clonefile.argtypes = [ctypes.c_char_p, ctypes.c_char_p, ctypes.c_uint32]
        _libc.clonefile.restype = ctypes.c_int
        _libc.fclonefileat.argtypes = [ctypes.c_int, ctypes.c_int, ctypes.c_char_p, ctypes.c_uint32]
        _libc.fclonefileat.restype = ctypes.c_int
        _libc.getattrlist.argtypes = [ctypes.c_char_p, ctypes.c_void_p, ctypes.c_void_p,
                                      ctypes.c_size_t, ctypes.c_uint32]
        _libc.getattrlist.restype = ctypes.c_int
    return _libc


def clone_file(source: Path, dest: Path) -> bool:
    """Clone source to a new dest; False when cloning is not supported here."""
    if sys.platform != "darwin":
        return False
    import ctypes

    libc = _darwin_libc()
    if libc.clonefile(os.fsencode(source), os.fsencode(dest), CLONE_NOFOLLOW | CLONE_NOOWNERCOPY) == 0:
        return True
    code = ctypes.get_errno()
    if code in UNSUPPORTED:
        return False
    raise OSError(code, os.strerror(code), str(dest))


AT_FDCWD = -2  # macOS value


class DigestMismatch(Exception):
    """The source does not hold the expected bytes (or changed while read)."""


def _fclone(fd: int, dest: Path) -> bool:
    if sys.platform != "darwin":
        return False
    import ctypes

    libc = _darwin_libc()
    if libc.fclonefileat(fd, AT_FDCWD, os.fsencode(dest), CLONE_NOFOLLOW | CLONE_NOOWNERCOPY) == 0:
        return True
    code = ctypes.get_errno()
    if code in UNSUPPORTED:
        return False
    raise OSError(code, os.strerror(code), str(dest))


def _hash_fd(fd: int) -> str:
    digest = hashlib.sha256()
    offset = 0
    while chunk := os.pread(fd, CHUNK, offset):
        digest.update(chunk)
        offset += len(chunk)
    return digest.hexdigest()


def _unchanged(before: os.stat_result, after: os.stat_result) -> bool:
    # Any write changes ctime, which no user can set back.
    return (before.st_ino, before.st_size, before.st_mtime_ns, before.st_ctime_ns) == \
        (after.st_ino, after.st_size, after.st_mtime_ns, after.st_ctime_ns)


def materialize_verified(source: Path, dest: Path, digest: str, *, durable: bool = False) -> str:
    """Create dest with source's bytes and prove they hash to digest.

    Clone path: clone the open descriptor, then hash that same descriptor;
    an unchanged ctime across both shows the clone holds the hashed bytes.
    Hashing the source (normally in the page cache) instead of the fresh
    clone (a new vnode, read from disk) keeps restores cheap.
    Copy path: hash exactly the bytes written. Mismatch removes dest.
    """
    fd = os.open(source, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
    created = False
    try:
        before = os.fstat(fd)
        if os.environ.get(MODE_ENV, "auto") != "copy" and _fclone(fd, dest):
            created = True
            if _hash_fd(fd) != digest or not _unchanged(before, os.fstat(fd)):
                raise DigestMismatch(str(source))
            if durable:
                clone_fd = os.open(dest, os.O_RDONLY)
                try:
                    os.fsync(clone_fd)
                finally:
                    os.close(clone_fd)
            created = False
            return "clone"
        hasher = hashlib.sha256()
        with open(dest, "xb") as out:
            created = True
            offset = 0
            while chunk := os.pread(fd, CHUNK, offset):
                hasher.update(chunk)
                out.write(chunk)
                offset += len(chunk)
            if durable:
                out.flush()
                os.fsync(out.fileno())
        if hasher.hexdigest() != digest:
            raise DigestMismatch(str(source))
        created = False
        return "copy"
    finally:
        os.close(fd)
        if created:
            try:
                os.unlink(dest)
            except FileNotFoundError:
                pass


def copy_file(source: Path, dest: Path, *, durable: bool = False) -> None:
    try:
        with open(source, "rb") as src, open(dest, "xb") as dst:
            while chunk := src.read(CHUNK):
                dst.write(chunk)
            if durable:
                dst.flush()
                os.fsync(dst.fileno())
    except BaseException:
        # Includes KeyboardInterrupt and disk full: leave no partial file.
        try:
            os.unlink(dest)
        except FileNotFoundError:
            pass
        raise


def materialize(source: Path, dest: Path, *, durable: bool = False) -> str:
    """Create dest (must not exist) with source's bytes; returns the method."""
    if os.environ.get(MODE_ENV, "auto") != "copy" and clone_file(source, dest):
        if durable:
            fd = os.open(dest, os.O_RDONLY)
            try:
                os.fsync(fd)
            finally:
                os.close(fd)
        return "clone"
    copy_file(source, dest, durable=durable)
    return "copy"


ATTR_CMNEXT_PRIVATESIZE = 0x00000008
FSOPT_NOFOLLOW = 0x00000001
FSOPT_ATTR_CMN_EXTENDED = 0x00000020


FS_IOC_FIEMAP = 0xC020660B  # _IOWR('f', 11, struct fiemap)
FIEMAP_EXTENT_LAST, FIEMAP_EXTENT_UNKNOWN = 0x0001, 0x0002
FIEMAP_EXTENT_ENCODED, FIEMAP_EXTENT_SHARED = 0x0008, 0x2000
FIEMAP_HEADER, FIEMAP_EXTENT = struct.Struct("=QQIIII"), struct.Struct("=QQQ16xI12x")
FIEMAP_BATCH = 64


def shared_ranges(path: Path) -> list[tuple[int, int]] | None:
    """Linux: (start, end) on the device of each extent of path other files refer to as well.

    None where the file system does not say (no FIEMAP, such as tmpfs) or gives the length of the
    data instead of the disk (compression). Data still in memory has no extent yet and counts as
    private; asking for a sync would make a read-only command write out a whole build."""
    import fcntl

    try:
        fd = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
    except OSError:
        return None
    found = []
    start = 0
    try:
        while True:
            buffer = bytearray(FIEMAP_HEADER.size + FIEMAP_BATCH * FIEMAP_EXTENT.size)
            FIEMAP_HEADER.pack_into(buffer, 0, start, 2 ** 64 - 1 - start, 0, 0, FIEMAP_BATCH, 0)
            try:
                fcntl.ioctl(fd, FS_IOC_FIEMAP, buffer)
            except OSError:
                return None
            mapped = FIEMAP_HEADER.unpack_from(buffer)[3]
            if not mapped:
                return found
            for index in range(mapped):
                logical, physical, length, flags = FIEMAP_EXTENT.unpack_from(
                    buffer, FIEMAP_HEADER.size + index * FIEMAP_EXTENT.size)
                if flags & FIEMAP_EXTENT_SHARED:
                    if flags & (FIEMAP_EXTENT_UNKNOWN | FIEMAP_EXTENT_ENCODED):
                        return None
                    found.append((physical, physical + length))
            if flags & FIEMAP_EXTENT_LAST:
                return found
            start = logical + length
    finally:
        os.close(fd)


def covered(ranges: list[tuple[int, int]]) -> int:
    """Bytes in the ranges of one device, however many files refer to them."""
    total = end = 0
    for first, last in sorted(ranges):
        if last > end:
            total += last - max(first, end)
            end = last
    return total


def private_size(path: Path) -> int | None:
    """Bytes allocated only to this file (APFS, or Linux with FIEMAP), or None where unknown."""
    if sys.platform == "linux":
        ranges = shared_ranges(path)
        if ranges is None:
            return None
        return max(0, path.lstat().st_blocks * 512 - sum(last - first for first, last in ranges))
    if sys.platform != "darwin":
        return None
    import ctypes

    class AttrList(ctypes.Structure):
        _fields_ = [("bitmapcount", ctypes.c_ushort), ("reserved", ctypes.c_uint16),
                    ("commonattr", ctypes.c_uint32), ("volattr", ctypes.c_uint32),
                    ("dirattr", ctypes.c_uint32), ("fileattr", ctypes.c_uint32),
                    ("forkattr", ctypes.c_uint32)]

    libc = _darwin_libc()
    attrs = AttrList(5, 0, 0, 0, 0, 0, ATTR_CMNEXT_PRIVATESIZE)
    buffer = ctypes.create_string_buffer(16)
    if libc.getattrlist(os.fsencode(path), ctypes.byref(attrs), buffer, len(buffer),
                        FSOPT_NOFOLLOW | FSOPT_ATTR_CMN_EXTENDED) != 0:
        return None
    if int.from_bytes(buffer.raw[:4], "little") < 12:
        return None
    return int.from_bytes(buffer.raw[4:12], "little", signed=True)


def space(roots: list[Path]) -> dict:
    """Logical, per-file allocated and clone-aware physical bytes.

    Physical = private bytes of every file + each shared extent once. Linux
    names the shared extents, so each is counted exactly once. APFS gives
    only their size: files with identical content that share blocks are
    clones of one another, so a shared extent is counted once per content
    group, an estimate where unrelated partially-modified clones exist.
    ``private_sizes_known`` says whether every file reported its private size.
    """
    seen: set[tuple[int, int]] = set()
    logical = allocated = private_total = 0
    shared: dict[tuple[int, str], int] = {}
    ranges: dict[int, list[tuple[int, int]]] = {}
    exact = True
    files = 0
    for root in roots:
        if not root.exists():
            continue
        for directory, dirs, names in os.walk(root, followlinks=False):
            for name in names:
                path = Path(directory) / name
                info = path.lstat()
                if not (info.st_mode & 0o170000 == 0o100000):
                    continue
                identity = (info.st_dev, info.st_ino)
                if identity in seen:
                    continue  # Hard links share one inode: count it once.
                seen.add(identity)
                files += 1
                logical += info.st_size
                blocks = info.st_blocks * 512
                allocated += blocks
                if sys.platform == "linux":
                    found = shared_ranges(path)
                    if found is not None:
                        ranges.setdefault(info.st_dev, []).extend(found)
                        private_total += max(0, blocks - sum(last - first for first, last in found))
                        continue
                    private = None
                else:
                    private = private_size(path)
                if private is None:
                    exact = False
                    private_total += blocks
                    continue
                private_total += private
                if blocks > private:
                    digest = hashlib.sha256(path.read_bytes()).hexdigest()
                    key = (info.st_size, digest)
                    shared[key] = max(shared.get(key, 0), blocks - private)
    return {"files": files, "logical_bytes": logical, "allocated_bytes": allocated,
            "physical_bytes": private_total + sum(shared.values()) + sum(map(covered, ranges.values())), "private_sizes_known": exact}
