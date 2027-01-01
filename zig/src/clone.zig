//! Copy-on-write materialization with a portable copy fallback.
//!
//! macOS (APFS): fclonefileat(2). Linux (Btrfs, XFS with reflink, bcachefs):
//! ioctl(FICLONE). Either gives the destination its own inode whose blocks
//! are shared with the source until one side writes; a write to one never
//! shows in the other. Anywhere else the bytes are copied. Hard links are
//! never used: a writable hard link to a store blob would let a build mutate
//! the shared artifact.
const std = @import("std");
const sys = @import("sys.zig");
const c = std.c;
const Allocator = std.mem.Allocator;
const Sha256 = std.crypto.hash.sha2.Sha256;

pub const MODE_ENV = "CARGO_SLIM_MATERIALIZE"; // "auto" (default) or "copy"
const CHUNK = 1 << 20;

pub const Error = sys.Error || error{DigestMismatch} || Allocator.Error;

pub const Method = enum {
    clone,
    copy,
    pub fn name(m: Method) []const u8 {
        return @tagName(m);
    }
};

/// Set from the environment once; "copy" forces the portable path.
pub var force_copy = false;

pub fn configure(env: sys.Env) void {
    const mode = env.get(MODE_ENV) orelse "auto";
    force_copy = std.mem.eql(u8, mode, "copy");
}

const CLONE_NOFOLLOW: u32 = 0x0001;
const CLONE_NOOWNERCOPY: u32 = 0x0002;
extern "c" fn fclonefileat(srcfd: c_int, dst_dirfd: c_int, dst: [*:0]const u8, flags: u32) c_int;

// _IOW(0x94, 9, int)
const FICLONE: c_int = 0x40049409;

/// Clone the open descriptor to a new `dest`; false when this filesystem or
/// pair of paths cannot clone (the caller copies instead).
fn cloneFd(fd: c_int, dest: []const u8) sys.Error!bool {
    if (sys.is_darwin) {
        var buf: sys.Path = undefined;
        if (fclonefileat(fd, c.AT.FDCWD, try sys.z(dest, &buf), CLONE_NOFOLLOW | CLONE_NOOWNERCOPY) == 0) return true;
        const err = sys.fail();
        if (err == error.Unsupported) return false;
        return err;
    }
    if (sys.is_linux) {
        const out = try sys.createExcl(dest, 0o600);
        if (c.ioctl(out, FICLONE, fd) == 0) {
            sys.close(out);
            return true;
        }
        const code = sys.errnoNow();
        sys.close(out);
        sys.unlinkIfExists(dest);
        // Not a reflink filesystem, different filesystems, or not a regular
        // file pair: all mean "copy instead".
        inline for (.{ "OPNOTSUPP", "NOTSUP", "XDEV", "INVAL", "NOTTY", "NOSYS", "BADF" }) |name| {
            if (sys.isErrno(code, name)) return false;
        }
        return sys.failCode(code);
    }
    return false;
}

pub fn hashFd(fd: c_int) sys.Error![64]u8 {
    var h = Sha256.init(.{});
    var buf: [CHUNK]u8 = undefined;
    var offset: u64 = 0;
    while (true) {
        const n = try sys.pread(fd, &buf, offset);
        if (n == 0) break;
        h.update(buf[0..n]);
        offset += n;
    }
    var d: [32]u8 = undefined;
    h.final(&d);
    return std.fmt.bytesToHex(d, .lower);
}

pub fn hashFile(path: []const u8, nofollow: bool) sys.Error![64]u8 {
    const fd = try sys.openRead(path, nofollow);
    defer sys.close(fd);
    return hashFd(fd);
}

pub fn unchanged(before: sys.Stat, after: sys.Stat) bool {
    // Any write changes ctime, which no user can set back.
    return before.ino == after.ino and before.size == after.size and
        before.mtime_ns == after.mtime_ns and before.ctime_ns == after.ctime_ns;
}

/// Create `dest` with the bytes of `source` and prove they hash to `digest`.
///
/// Clone path: clone the open descriptor, then hash that same descriptor; an
/// unchanged ctime across both shows the clone holds the hashed bytes.
/// Hashing the source (normally in the page cache) instead of the fresh
/// clone (a new inode, read from disk) keeps restores cheap.
/// Copy path: hash exactly the bytes written. A mismatch removes `dest`.
pub fn materializeVerified(source: []const u8, dest: []const u8, digest: []const u8, durable: bool) Error!Method {
    const fd = try sys.openRead(source, true);
    defer sys.close(fd);
    var created = false;
    errdefer if (created) sys.unlinkIfExists(dest);
    const before = try sys.fstat(fd);
    if (!force_copy and try cloneFd(fd, dest)) {
        created = true;
        const got = try hashFd(fd);
        if (!std.mem.eql(u8, &got, digest) or !unchanged(before, try sys.fstat(fd))) return error.DigestMismatch;
        if (durable) {
            const clone_fd = try sys.openRead(dest, true);
            defer sys.close(clone_fd);
            try sys.fsync(clone_fd);
        }
        return .clone;
    }
    const out = try sys.createExcl(dest, 0o644);
    created = true;
    defer sys.close(out);
    var h = Sha256.init(.{});
    var buf: [CHUNK]u8 = undefined;
    var offset: u64 = 0;
    while (true) {
        const n = try sys.pread(fd, &buf, offset);
        if (n == 0) break;
        h.update(buf[0..n]);
        try sys.writeAll(out, buf[0..n]);
        offset += n;
    }
    if (durable) try sys.fsync(out);
    var d: [32]u8 = undefined;
    h.final(&d);
    if (!std.mem.eql(u8, &std.fmt.bytesToHex(d, .lower), digest)) return error.DigestMismatch;
    return .copy;
}

/// Clone `fd` to a new `dest` and prove the clone holds the bytes the caller
/// already read and hashed from `fd`, whose stat was `before`: any write
/// since then changes ctime, which no user can set back. False when this
/// filesystem cannot clone (nothing is created; the caller writes instead).
pub fn cloneUnchanged(fd: c_int, before: sys.Stat, dest: []const u8) Error!bool {
    if (force_copy or !try cloneFd(fd, dest)) return false;
    if (!unchanged(before, try sys.fstat(fd))) {
        sys.unlinkIfExists(dest);
        return error.DigestMismatch;
    }
    return true;
}

/// Clone `fd` to a new `dest` and prove the clone by reading it back. For a
/// source whose ctime moved since it was hashed: a new hard link moves it as
/// a write does, and Cargo links a binary into the target directory where
/// it does not clone it.
pub fn cloneHashed(fd: c_int, dest: []const u8, digest: []const u8) Error!bool {
    if (force_copy or !try cloneFd(fd, dest)) return false;
    errdefer sys.unlinkIfExists(dest);
    const got = try hashFile(dest, true);
    if (!std.mem.eql(u8, &got, digest)) return error.DigestMismatch;
    return true;
}

// ------------------------------------------------------------------ space

const ATTR_BIT_MAP_COUNT: u16 = 5;
const ATTR_CMNEXT_PRIVATESIZE: u32 = 0x00000008;
const FSOPT_NOFOLLOW: u32 = 0x00000001;
const FSOPT_ATTR_CMN_EXTENDED: u32 = 0x00000020;

const AttrList = extern struct {
    bitmapcount: u16,
    reserved: u16,
    commonattr: u32,
    volattr: u32,
    dirattr: u32,
    fileattr: u32,
    forkattr: u32,
};

extern "c" fn getattrlist(path: [*:0]const u8, attrs: *const AttrList, buf: *anyopaque, size: usize, options: u32) c_int;

// _IOWR('f', 11, struct fiemap)
const FS_IOC_FIEMAP: u32 = 0xC020660B;
const FIEMAP_EXTENT_LAST: u32 = 0x0001;
const FIEMAP_EXTENT_UNKNOWN: u32 = 0x0002;
const FIEMAP_EXTENT_ENCODED: u32 = 0x0008;
const FIEMAP_EXTENT_SHARED: u32 = 0x2000;

const FiemapExtent = extern struct {
    logical: u64,
    physical: u64,
    length: u64,
    reserved64: [2]u64,
    flags: u32,
    reserved: [3]u32,
};

const Fiemap = extern struct {
    start: u64,
    length: u64,
    flags: u32,
    mapped_extents: u32,
    extent_count: u32,
    reserved: u32,
    extents: [64]FiemapExtent,
};

/// Bytes on a device that more than one file refers to.
pub const Range = struct {
    dev: u64,
    start: u64,
    end: u64,

    fn lt(_: void, x: Range, y: Range) bool {
        if (x.dev != y.dev) return x.dev < y.dev;
        return x.start < y.start;
    }
};

pub const Ranges = struct {
    list: std.ArrayList(Range) = .empty,

    /// Bytes covered, however many files refer to them. Sorts the list.
    fn covered(r: Ranges) u64 {
        std.mem.sort(Range, r.list.items, {}, Range.lt);
        var total: u64 = 0;
        var dev: ?u64 = null;
        var end: u64 = 0;
        for (r.list.items) |range| {
            if (dev == null or dev.? != range.dev) end = 0;
            dev = range.dev;
            if (range.end <= end) continue;
            total += range.end - @max(range.start, end);
            end = range.end;
        }
        return total;
    }
};

/// Linux: the bytes of `path` in extents other files refer to as well, added
/// to `out`. Null where the file system does not say (no FIEMAP, such as
/// tmpfs) or gives the length of the data instead of the disk (compression).
/// Data still in memory has no extent yet and counts as private; asking for
/// a sync would make a read-only command write out a whole build.
fn sharedBytes(gpa: Allocator, path: []const u8, dev: u64, out: ?*Ranges) Allocator.Error!?u64 {
    const fd = sys.openRead(path, true) catch return null;
    defer sys.close(fd);
    var map: Fiemap = undefined;
    var total: u64 = 0;
    var start: u64 = 0;
    const kept = if (out) |ranges| ranges.list.items.len else 0;
    while (true) {
        map = std.mem.zeroes(Fiemap);
        map.start = start;
        map.length = std.math.maxInt(u64) - start;
        map.extent_count = map.extents.len;
        const known = c.ioctl(fd, @bitCast(FS_IOC_FIEMAP), &map) == 0;
        for (map.extents[0..if (known) map.mapped_extents else 0]) |extent| {
            if (extent.flags & FIEMAP_EXTENT_SHARED == 0) continue;
            if (extent.flags & (FIEMAP_EXTENT_UNKNOWN | FIEMAP_EXTENT_ENCODED) != 0) break;
            total += extent.length;
            if (out) |ranges| try ranges.list.append(gpa, .{ .dev = dev, .start = extent.physical, .end = extent.physical + extent.length });
        } else if (known) {
            if (map.mapped_extents == 0) return total;
            const last = map.extents[map.mapped_extents - 1];
            if (last.flags & FIEMAP_EXTENT_LAST != 0) return total;
            start = last.logical + last.length;
            continue;
        }
        if (out) |ranges| ranges.list.shrinkRetainingCapacity(kept);
        return null;
    }
}

/// Bytes allocated only to this file (APFS private size, Linux FIEMAP), or
/// null where unknown.
pub fn privateSize(path: []const u8) ?i64 {
    if (sys.is_linux) {
        const info = sys.lstat(path) catch return null;
        const shared = (sharedBytes(undefined, path, info.dev, null) catch return null) orelse return null;
        return @intCast(info.blocks * 512 -| shared);
    }
    if (!sys.is_darwin) return null;
    var pbuf: sys.Path = undefined;
    const p = sys.z(path, &pbuf) catch return null;
    const attrs = AttrList{ .bitmapcount = ATTR_BIT_MAP_COUNT, .reserved = 0, .commonattr = 0, .volattr = 0, .dirattr = 0, .fileattr = 0, .forkattr = ATTR_CMNEXT_PRIVATESIZE };
    var out: [16]u8 align(8) = @splat(0);
    if (getattrlist(p, &attrs, &out, out.len, FSOPT_NOFOLLOW | FSOPT_ATTR_CMN_EXTENDED) != 0) return null;
    if (std.mem.readInt(u32, out[0..4], .little) < 12) return null;
    return std.mem.readInt(i64, out[4..12], .little);
}

pub const Space = struct {
    files: u64 = 0,
    logical_bytes: u64 = 0,
    allocated_bytes: u64 = 0,
    physical_bytes: u64 = 0,
    private_sizes_known: bool = true,
};

const SharedKey = struct { size: u64, digest: [64]u8 };

/// Logical, per-file allocated and clone-aware physical bytes.
///
/// Physical = private bytes of every file + each shared extent once. Linux
/// names the shared extents, so each is counted exactly once. APFS gives
/// only their size: files with identical content that share blocks are
/// clones of one another, so a shared extent is counted once per content
/// group, an estimate where unrelated partially-modified clones exist.
/// `private_sizes_known` says whether every file reported its private size.
pub fn space(gpa: Allocator, roots: []const []const u8) Error!Space {
    var seen: std.AutoHashMapUnmanaged([2]u64, void) = .empty;
    defer seen.deinit(gpa);
    var shared: std.AutoHashMapUnmanaged(SharedKey, u64) = .empty;
    defer shared.deinit(gpa);
    var ranges: Ranges = .{};
    defer ranges.list.deinit(gpa);
    var result: Space = .{};
    var private_total: u64 = 0;
    for (roots) |root| {
        if (!sys.exists(root)) continue;
        var walker = Walker.init(gpa);
        defer walker.deinit();
        try walker.push(root);
        while (try walker.next()) |item| {
            const info = item.stat;
            if (!info.isReg()) continue;
            const res = try seen.getOrPut(gpa, .{ info.dev, info.ino });
            if (res.found_existing) continue; // Hard links share one inode: count it once.
            result.files += 1;
            result.logical_bytes += info.size;
            const blocks = info.blocks * 512;
            result.allocated_bytes += blocks;
            if (sys.is_linux) if (try sharedBytes(gpa, item.path, info.dev, &ranges)) |bytes| {
                private_total += blocks -| bytes;
                continue;
            };
            const private = (if (sys.is_linux) null else privateSize(item.path)) orelse {
                result.private_sizes_known = false;
                private_total += blocks;
                continue;
            };
            const priv: u64 = @intCast(@max(private, 0));
            private_total += priv;
            if (blocks > priv) {
                const key = SharedKey{ .size = info.size, .digest = try hashFile(item.path, true) };
                const slot = try shared.getOrPut(gpa, key);
                if (!slot.found_existing or slot.value_ptr.* < blocks - priv) slot.value_ptr.* = blocks - priv;
            }
        }
    }
    var it = shared.valueIterator();
    var shared_total: u64 = 0;
    while (it.next()) |v| shared_total += v.*;
    result.physical_bytes = private_total + shared_total + ranges.covered();
    return result;
}

pub const Extents = struct {
    /// Bytes only this file holds. Null where the file system does not say:
    /// without FIEMAP on Linux, and for a compressed file, whose private size
    /// APFS reports as 0 whether or not it has clones.
    private: ?u64 = null,
    /// Equal for files whose whole content is shared (APFS clone id).
    clone_id: ?u64 = null,
    /// The shared extents are in `Usage.ranges` (Linux); no clone id is needed.
    listed: bool = false,
};

const ATTR_CMNEXT_CLONEID: u32 = 0x00000100;

fn extents(gpa: Allocator, path: []const u8, info: sys.Stat, ranges: *Ranges) Allocator.Error!Extents {
    if (sys.is_linux) {
        const shared = try sharedBytes(gpa, path, info.dev, ranges) orelse return .{};
        return .{ .private = info.blocks * 512 -| shared, .listed = true };
    }
    if (!sys.is_darwin) return .{};
    var pbuf: sys.Path = undefined;
    const p = sys.z(path, &pbuf) catch return .{};
    const attrs = AttrList{ .bitmapcount = ATTR_BIT_MAP_COUNT, .reserved = 0, .commonattr = 0, .volattr = 0, .dirattr = 0, .fileattr = 0, .forkattr = ATTR_CMNEXT_PRIVATESIZE | ATTR_CMNEXT_CLONEID };
    // Packed in bit order: u32 length, i64 private size, u64 clone id.
    var out: [24]u8 align(8) = @splat(0);
    if (getattrlist(p, &attrs, &out, out.len, FSOPT_NOFOLLOW | FSOPT_ATTR_CMN_EXTENDED) != 0) return .{};
    if (std.mem.readInt(u32, out[0..4], .little) < 20) return .{};
    const private = std.mem.readInt(i64, out[4..12], .little);
    const id = std.mem.readInt(u64, out[12..20], .little);
    return .{
        .private = if (info.compressed) null else @intCast(@max(private, 0)),
        .clone_id = if (id == 0) null else id,
    };
}

/// Disk use of any number of trees, each inode and each clone counted once.
/// Reads metadata only, never follows a symlink and never leaves the volume
/// a tree starts on. What could not be read is counted, not taken for zero.
pub const Usage = struct {
    files: u64 = 0,
    logical_bytes: u64 = 0,
    allocated_bytes: u64 = 0,
    latest_ns: ?i128 = null,
    symlinks_skipped: u64 = 0,
    mounts_skipped: u64 = 0,
    unreadable: u64 = 0,
    private_total: u64 = 0,
    sharing_known: bool = true,
    inodes: std.AutoHashMapUnmanaged([2]u64, Inode) = .empty,
    shared: std.AutoHashMapUnmanaged([2]u64, u64) = .empty,
    ranges: Ranges = .{},

    const Inode = struct { seen: u64, nlink: u64, private: ?u64 };

    /// `root` itself must be a directory, not a symlink to one.
    pub fn addTree(u: *Usage, gpa: Allocator, root: []const u8) Allocator.Error!void {
        const info = sys.lstat(root) catch {
            u.unreadable += 1;
            return;
        };
        if (info.isLink()) u.symlinks_skipped += 1;
        if (info.isDir()) try u.walk(gpa, root, info.dev);
    }

    fn walk(u: *Usage, gpa: Allocator, dir: []const u8, dev: u64) Allocator.Error!void {
        const names = sys.sortedListDir(gpa, dir) catch |err| {
            if (err == error.OutOfMemory) return error.OutOfMemory;
            u.unreadable += 1;
            return;
        };
        for (names) |name| {
            const path = try std.fs.path.join(gpa, &.{ dir, name });
            const info = sys.lstat(path) catch |err| {
                // Gone since it was listed: a build at work, not a failure.
                if (err != error.NotFound) u.unreadable += 1;
                continue;
            };
            if (info.isLink()) {
                u.symlinks_skipped += 1;
            } else if (info.dev != dev) {
                u.mounts_skipped += 1;
            } else if (info.isDir()) {
                try u.walk(gpa, path, dev);
            } else if (info.isReg()) try u.addFile(gpa, path, info);
        }
    }

    pub fn addFile(u: *Usage, gpa: Allocator, path: []const u8, info: sys.Stat) Allocator.Error!void {
        const slot = try u.inodes.getOrPut(gpa, .{ info.dev, info.ino });
        if (slot.found_existing) {
            slot.value_ptr.seen += 1;
            return;
        }
        const ext = try extents(gpa, path, info, &u.ranges);
        slot.value_ptr.* = .{ .seen = 1, .nlink = info.nlink, .private = ext.private };
        const blocks = info.blocks * 512;
        u.files += 1;
        u.logical_bytes += info.size;
        u.allocated_bytes += blocks;
        if (u.latest_ns == null or info.mtime_ns > u.latest_ns.?) u.latest_ns = info.mtime_ns;
        // A compressed file's private size is unknown: all of it may be shared.
        const private = ext.private orelse 0;
        u.private_total += private;
        if (blocks <= private or ext.listed) return;
        const id = ext.clone_id orelse {
            u.sharing_known = false;
            return;
        };
        const group = try u.shared.getOrPut(gpa, .{ info.dev, id });
        if (!group.found_existing or group.value_ptr.* < blocks - private) group.value_ptr.* = blocks - private;
    }

    /// Blocks these trees hold, clones once. Null where clones cannot be told.
    pub fn physical(u: Usage) ?u64 {
        if (!u.sharing_known) return null;
        var total = u.private_total;
        var it = u.shared.valueIterator();
        while (it.next()) |v| total += v.*;
        return total + u.ranges.covered();
    }

    /// What deleting all of it is sure to free: private blocks of files with
    /// no name elsewhere. Null where the file system tells nothing.
    pub fn freedAtLeast(u: Usage) ?u64 {
        if (!u.sharing_known) return null;
        var total: u64 = 0;
        var it = u.inodes.valueIterator();
        while (it.next()) |inode| {
            if (inode.seen >= inode.nlink) total += inode.private orelse 0;
        }
        return total;
    }
};

/// Depth-first walk that never follows symlinks (os.walk followlinks=False).
/// Directories are visited in sorted order; every non-directory is yielded.
pub const Walker = struct {
    gpa: Allocator,
    arena: std.heap.ArenaAllocator,
    stack: std.ArrayList([]const u8) = .empty,
    pending: std.ArrayList(Item) = .empty,

    pub const Item = struct { path: []const u8, name: []const u8, stat: sys.Stat };

    pub fn init(gpa: Allocator) Walker {
        return .{ .gpa = gpa, .arena = std.heap.ArenaAllocator.init(gpa) };
    }

    pub fn deinit(w: *Walker) void {
        w.stack.deinit(w.gpa);
        w.pending.deinit(w.gpa);
        w.arena.deinit();
    }

    pub fn push(w: *Walker, dir: []const u8) Allocator.Error!void {
        try w.stack.append(w.gpa, try w.arena.allocator().dupe(u8, dir));
    }

    /// Next entry that is not a directory (symlinks to directories included).
    pub fn next(w: *Walker) Error!?Item {
        const a = w.arena.allocator();
        while (true) {
            if (w.pending.items.len > 0) return w.pending.orderedRemove(0);
            const dir = w.stack.pop() orelse return null;
            const names = sys.sortedListDir(a, dir) catch continue;
            var subdirs: std.ArrayList([]const u8) = .empty;
            for (names) |name| {
                const path = try std.fs.path.join(a, &.{ dir, name });
                const info = sys.lstat(path) catch continue;
                if (info.isDir()) {
                    try subdirs.append(a, path);
                } else if (info.isLink() and sys.isDir(path)) {
                    // os.walk lists a symlinked directory with the
                    // directories and, without followlinks, never enters it.
                    continue;
                } else {
                    try w.pending.append(w.gpa, .{ .path = path, .name = name, .stat = info });
                }
            }
            // Reverse so the stack pops them in sorted order.
            var i = subdirs.items.len;
            while (i > 0) {
                i -= 1;
                try w.stack.append(w.gpa, subdirs.items[i]);
            }
        }
    }
};

test "verified copy and clone, mismatch removes destination" {
    var arena = std.heap.ArenaAllocator.init(std.testing.allocator);
    defer arena.deinit();
    const a = arena.allocator();
    // CARGO_SLIM_TEST_DIR places the files on a chosen filesystem (e.g. XFS
    // with reflink); CARGO_SLIM_TEST_REFLINK=1 then demands a real clone.
    const base: []const u8 = if (std.c.getenv("CARGO_SLIM_TEST_DIR")) |d| std.mem.span(d) else "/tmp";
    const want_clone = if (std.c.getenv("CARGO_SLIM_TEST_REFLINK")) |v| std.mem.eql(u8, std.mem.span(v), "1") else false;
    const dir = try std.fmt.allocPrint(a, "{s}/cargo-slim-zig-test-{d}", .{ base, sys.getpid() });
    try sys.mkdirAll(dir, 0o700);
    const src = try std.fs.path.join(a, &.{ dir, "src" });
    const fd = try sys.createExcl(src, 0o644);
    try sys.writeAll(fd, "hello");
    sys.close(fd);
    const digest = try hashFile(src, true);
    for ([_]bool{ false, true }) |copy| {
        force_copy = copy;
        const dst = try std.fmt.allocPrint(a, "{s}/dst-{}", .{ dir, copy });
        const method = try materializeVerified(src, dst, &digest, true);
        if (copy) try std.testing.expectEqual(Method.copy, method);
        if (!copy and want_clone) try std.testing.expectEqual(Method.clone, method);
        try std.testing.expectEqualStrings("hello", try sys.readFile(a, dst));
        const bad = try std.fmt.allocPrint(a, "{s}/bad-{}", .{ dir, copy });
        const zeros: [64]u8 = @splat('0');
        try std.testing.expectError(error.DigestMismatch, materializeVerified(src, bad, &zeros, false));
        try std.testing.expect(!sys.exists(bad));
        sys.unlinkIfExists(dst);
    }
    force_copy = false;
    sys.unlinkIfExists(src);
    try sys.rmdir(dir);
}

test "a shared range is counted once, whichever files hold parts of it" {
    var ranges: Ranges = .{};
    defer ranges.list.deinit(std.testing.allocator);
    try std.testing.expectEqual(@as(u64, 0), ranges.covered());
    try ranges.list.appendSlice(std.testing.allocator, &.{
        .{ .dev = 1, .start = 4096, .end = 12288 }, // The untouched original.
        .{ .dev = 1, .start = 8192, .end = 12288 }, // Its clone, after a write to the first block.
        .{ .dev = 1, .start = 4096, .end = 12288 },
        .{ .dev = 1, .start = 12288, .end = 16384 },
        .{ .dev = 2, .start = 0, .end = 4096 }, // The same place on another device.
    });
    try std.testing.expectEqual(@as(u64, 12288 + 4096), ranges.covered());
}

test "Linux: clones share their extents until one is written" {
    if (!sys.is_linux) return error.SkipZigTest;
    var arena = std.heap.ArenaAllocator.init(std.testing.allocator);
    defer arena.deinit();
    const a = arena.allocator();
    const root: []const u8 = if (c.getenv("CARGO_SLIM_TEST_DIR")) |d| std.mem.span(d) else "/tmp";
    const dir = try std.fmt.allocPrint(a, "{s}/cargo-slim-shared-test-{d}", .{ root, sys.getpid() });
    defer sys.removeTree(a, dir) catch {};
    try sys.mkdirAll(dir, 0o700);
    const size = 1 << 20;
    const source = try std.fs.path.join(a, &.{ dir, "source" });
    const new = try sys.createExcl(source, 0o600);
    defer sys.close(new);
    try sys.writeAll(new, &@as([size]u8, @splat('x')));
    try sys.fsync(new);
    if (privateSize(source) == null) return error.SkipZigTest; // No FIEMAP here.
    try std.testing.expectEqual(@as(?i64, size), privateSize(source));
    const dest = try std.fs.path.join(a, &.{ dir, "clone" });
    const fd = try sys.openRead(source, true);
    defer sys.close(fd);
    if (!try cloneFd(fd, dest)) { // No reflink here.
        try std.testing.expect(c.getenv("CARGO_SLIM_TEST_REFLINK") == null);
        return error.SkipZigTest;
    }
    try std.testing.expectEqual(@as(?i64, 0), privateSize(source));
    var whole: Usage = .{};
    try whole.addTree(a, dir);
    try std.testing.expectEqual(@as(?u64, size), whole.physical());
    try std.testing.expectEqual(@as(u64, 2 * size), whole.allocated_bytes);
    // A write to one block gives the clone its own copy of that block only.
    var path_buf: sys.Path = undefined;
    const out = c.open(try sys.z(dest, &path_buf), .{ .ACCMODE = .WRONLY });
    try std.testing.expect(out >= 0);
    defer sys.close(out);
    try sys.writeAll(out, &@as([4096]u8, @splat('y')));
    try sys.fsync(out);
    var part: Usage = .{};
    try part.addTree(a, dir);
    const both = try space(a, &.{dir});
    try std.testing.expect(both.private_sizes_known);
    try std.testing.expectEqual(both.physical_bytes, part.physical().?);
    try std.testing.expect(both.physical_bytes >= size + 4096 and both.physical_bytes < size + size / 2);
}

test "usage counts hard links once and does not follow symlinks" {
    var arena = std.heap.ArenaAllocator.init(std.testing.allocator);
    defer arena.deinit();
    const a = arena.allocator();
    const base = try std.fmt.allocPrint(a, "/tmp/cargo-slim-usage-test-{d}", .{sys.getpid()});
    const inside = try std.fs.path.join(a, &.{ base, "in" });
    const outside = try std.fs.path.join(a, &.{ base, "out" });
    defer sys.removeTree(a, base) catch {};
    for ([_][]const u8{ inside, outside }) |d| try sys.mkdirAll(d, 0o700);
    for ([_][]const u8{ inside, outside }) |d| {
        const fd = try sys.createExcl(try std.fs.path.join(a, &.{ d, "file" }), 0o600);
        defer sys.close(fd);
        try sys.writeAll(fd, &@as([8192]u8, @splat('x')));
    }
    try sys.link(try std.fs.path.join(a, &.{ inside, "file" }), try std.fs.path.join(a, &.{ inside, "again" }));
    try std.testing.expectEqual(@as(c_int, 0), c.symlink(try std.fmt.allocPrintSentinel(a, "{s}", .{outside}, 0), try std.fmt.allocPrintSentinel(a, "{s}/link", .{inside}, 0)));
    var u: Usage = .{};
    try u.addTree(a, inside);
    try std.testing.expectEqual(@as(u64, 1), u.files);
    try std.testing.expectEqual(@as(u64, 8192), u.logical_bytes);
    try std.testing.expectEqual(@as(u64, 1), u.symlinks_skipped);
    // A name outside the tree keeps the inode alive: nothing is sure to go.
    try sys.link(try std.fs.path.join(a, &.{ inside, "file" }), try std.fs.path.join(a, &.{ outside, "held" }));
    var held: Usage = .{};
    try held.addTree(a, inside);
    if (held.freedAtLeast()) |least| try std.testing.expectEqual(@as(u64, 0), least);
}
