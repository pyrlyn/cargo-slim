//! APFS transparent compression for store blobs and the files cloned from them.
//!
//! A file written here keeps its bytes as LZBITMAP chunks in its resource
//! fork (decmpfs type 14, a format macOS reads natively; LZFSE, type 12,
//! saves 5% more but encodes 2.5x and decodes 2.3x slower, and both costs
//! land on the build: encoding when a unit is stored, decoding when rustc
//! or ld reads the file); every
//! reader, rustc and the linker included, sees the plain bytes, and a clone
//! of the file shares the compressed blocks. Build outputs (rlibs, objects
//! with debug info) shrink about threefold. Each file is read back through
//! the kernel and compared with the bytes it must hold before anyone uses
//! it. Elsewhere, or when the volume refuses, nothing is compressed.
const std = @import("std");
const sys = @import("sys.zig");
const Allocator = std.mem.Allocator;

pub const ENV = "CARGO_SLIM_COMPRESS"; // "0" turns compression off
pub const CHUNK: usize = 0x10000;
/// Smaller files save at most a few allocation blocks.
pub const MIN_SIZE: usize = 32 * 1024;

const LZBITMAP: c_int = 0x702;
const MAGIC: u32 = 0x636D7066; // "cmpf"
const TYPE_LZBITMAP_FORK: u32 = 14;
const UF_COMPRESSED: u32 = 0x20;
const FORK = "com.apple.ResourceFork";
const DECMPFS = "com.apple.decmpfs";
// The kernel hides a compressed file's own attributes without this.
const XATTR_SHOWCOMPRESSION: c_int = 0x0020;

extern "compression" fn compression_encode_buffer(dst: [*]u8, dst_size: usize, src: [*]const u8, src_size: usize, scratch: ?*anyopaque, alg: c_int) usize;
extern "c" fn fsetxattr(fd: c_int, name: [*:0]const u8, value: *const anyopaque, size: usize, position: u32, options: c_int) c_int;
extern "c" fn fgetxattr(fd: c_int, name: [*:0]const u8, value: ?*anyopaque, size: usize, position: u32, options: c_int) isize;
extern "c" fn fchflags(fd: c_int, flags: u32) c_int;

pub var enabled = sys.is_darwin;

pub fn configure(env: sys.Env) void {
    if (env.get(ENV)) |v| enabled = sys.is_darwin and !std.mem.eql(u8, v, "0");
}

pub fn wanted(len: usize) bool {
    return enabled and len >= MIN_SIZE;
}

/// An earlier version of the bytes and its resource fork: chunks that did
/// not change are copied instead of compressed again.
pub const Previous = struct { data: []const u8, fork: []const u8 };

/// The resource fork of a file this module compressed, or null.
pub fn readFork(gpa: Allocator, fd: c_int) Allocator.Error!?[]u8 {
    if (!sys.is_darwin) return null;
    var hdr: [16]u8 = undefined;
    const opts = XATTR_SHOWCOMPRESSION;
    if (fgetxattr(fd, DECMPFS, &hdr, hdr.len, 0, opts) != hdr.len) return null;
    if (std.mem.readInt(u32, hdr[0..4], .little) != MAGIC or std.mem.readInt(u32, hdr[4..8], .little) != TYPE_LZBITMAP_FORK) return null;
    const size = fgetxattr(fd, FORK, null, 0, 0, opts);
    if (size <= 0) return null;
    const buf = try gpa.alloc(u8, @intCast(size));
    if (fgetxattr(fd, FORK, buf.ptr, buf.len, 0, opts) != size) return null;
    return buf;
}

pub fn isCompressed(fd: c_int) bool {
    return sys.is_darwin and fgetxattr(fd, DECMPFS, null, 0, 0, XATTR_SHOWCOMPRESSION) > 0;
}

/// Chunk `i` of a fork, or null when the fork is not shaped as expected.
fn forkChunk(fork: []const u8, i: usize) ?[]const u8 {
    const at = 4 * i;
    if (at + 8 > fork.len) return null;
    const start = std.mem.readInt(u32, fork[at..][0..4], .little);
    const end = std.mem.readInt(u32, fork[at + 4 ..][0..4], .little);
    if (start > end or end > fork.len) return null;
    return fork[start..end];
}

const SLOT = CHUNK + CHUNK / 8;
// LZBITMAP has no stored-block form of its own: a chunk that does not
// compress is still its encoder's output, which may be a little larger.
const WORST = 2 * CHUNK + 4096;

const ChunkJob = struct { raw: []const u8, out: []u8, reused: ?[]const u8 = null, len: usize = 0, big: ?[]u8 = null };

fn encodeChunk(job: *ChunkJob) void {
    if (job.reused != null) return;
    job.len = compression_encode_buffer(job.out.ptr, job.out.len, job.raw.ptr, job.raw.len, null, LZBITMAP);
    if (job.len > 0) return;
    // Only the C allocator is safe from worker threads; freed by encode().
    const big = std.heap.c_allocator.alloc(u8, WORST) catch return;
    job.big = big;
    job.len = compression_encode_buffer(big.ptr, big.len, job.raw.ptr, job.raw.len, null, LZBITMAP);
}

fn encode(gpa: Allocator, data: []const u8, prev: ?Previous) Allocator.Error![]u8 {
    const n = (data.len + CHUNK - 1) / CHUNK;
    const jobs = try gpa.alloc(ChunkJob, n);
    defer gpa.free(jobs);
    const space = try gpa.alloc(u8, n * SLOT);
    defer gpa.free(space);
    defer for (jobs) |job| if (job.big) |big| std.heap.c_allocator.free(big);
    for (jobs, 0..) |*job, i| {
        const raw = data[i * CHUNK .. @min(data.len, (i + 1) * CHUNK)];
        job.* = .{ .raw = raw, .out = space[i * SLOT ..][0..SLOT] };
        if (prev) |p| if (i * CHUNK < p.data.len) {
            if (std.mem.eql(u8, p.data[i * CHUNK .. @min(p.data.len, (i + 1) * CHUNK)], raw)) job.reused = forkChunk(p.fork, i);
        };
    }
    // A large unit (tokio's rlib) is on the build's critical path.
    sys.forEachParallel(ChunkJob, jobs, encodeChunk);
    var out: std.ArrayList(u8) = .empty;
    try out.ensureTotalCapacity(gpa, 4 * (n + 1) + data.len / 2);
    try out.appendNTimes(gpa, 0, 4 * (n + 1));
    for (jobs, 0..) |job, i| {
        std.mem.writeInt(u32, out.items[4 * i ..][0..4], @intCast(out.items.len), .little);
        if (job.reused) |chunk| {
            try out.appendSlice(gpa, chunk);
        } else if (job.len == 0) {
            return error.OutOfMemory;
        } else {
            try out.appendSlice(gpa, (job.big orelse job.out)[0..job.len]);
        }
    }
    std.mem.writeInt(u32, out.items[4 * n ..][0..4], @intCast(out.items.len), .little);
    return out.toOwnedSlice(gpa);
}

/// Create `dest` (which must not exist) holding `data`, compressed. False
/// when compression is off, would not pay, or the volume refuses it: then
/// nothing is left at `dest` and the caller writes the file as usual.
pub fn create(gpa: Allocator, dest: []const u8, data: []const u8, mode: u32, prev: ?Previous) (sys.Error || Allocator.Error)!bool {
    if (!sys.is_darwin or !wanted(data.len) or data.len > std.math.maxInt(u32)) return false;
    const fork = try encode(gpa, data, prev);
    defer gpa.free(fork);
    // Less than an eighth saved is not worth slower reads.
    if (fork.len > data.len - data.len / 8) return false;
    const fd = try sys.createExcl(dest, mode);
    var ok = false;
    defer {
        sys.close(fd);
        if (!ok) sys.unlinkIfExists(dest);
    }
    var hdr: [16]u8 = undefined;
    std.mem.writeInt(u32, hdr[0..4], MAGIC, .little);
    std.mem.writeInt(u32, hdr[4..8], TYPE_LZBITMAP_FORK, .little);
    std.mem.writeInt(u64, hdr[8..16], data.len, .little);
    if (fsetxattr(fd, FORK, fork.ptr, fork.len, 0, 0) != 0) return refused();
    if (fsetxattr(fd, DECMPFS, &hdr, hdr.len, 0, 0) != 0) return refused();
    if (fchflags(fd, UF_COMPRESSED) != 0) return refused();
    // The kernel decodes what readers get: prove it is exactly `data`.
    const check = try sys.openRead(dest, true);
    defer sys.close(check);
    var buf: [1 << 20]u8 = undefined;
    var off: usize = 0;
    while (true) {
        const n = try sys.pread(check, &buf, off);
        if (n == 0) break;
        if (off + n > data.len or !std.mem.eql(u8, buf[0..n], data[off .. off + n])) return false;
        off += n;
    }
    if (off != data.len) return false;
    ok = true;
    return true;
}

fn refused() sys.Error!bool {
    const err = sys.fail();
    // No space is a real failure; anything else means "write it plainly".
    if (err == error.NoSpace) return err;
    return false;
}

test "compressed files read back, clone and reuse chunks" {
    if (!sys.is_darwin) return;
    var arena = std.heap.ArenaAllocator.init(std.testing.allocator);
    defer arena.deinit();
    const a = arena.allocator();
    const base: []const u8 = if (std.c.getenv("CARGO_SLIM_TEST_DIR")) |d| std.mem.span(d) else "/tmp";
    const dir = try std.fmt.allocPrint(a, "{s}/cargo-slim-compress-test-{d}", .{ base, sys.getpid() });
    try sys.mkdirAll(dir, 0o700);
    defer sys.removeTree(a, dir) catch {};
    // Compressible text with an incompressible stretch in the middle.
    var data = try a.alloc(u8, 5 * CHUNK + 123);
    for (data, 0..) |*b, i| b.* = "debug info "[i % 11];
    sys.randomBytes(data[2 * CHUNK .. 3 * CHUNK]);
    const first = try std.fs.path.join(a, &.{ dir, "first" });
    // CARGO_SLIM_TEST_DIR may name a volume without compression.
    if (!try create(a, first, data, 0o644, null)) return std.testing.expect(std.c.getenv("CARGO_SLIM_TEST_DIR") != null);
    try std.testing.expectEqualSlices(u8, data, try sys.readFile(a, first));
    const fd = try sys.openRead(first, true);
    defer sys.close(fd);
    const fork = (try readFork(a, fd)).?;
    try std.testing.expect(fork.len < data.len / 2);
    // Change one chunk: the others come from the first fork.
    const second = try a.dupe(u8, data);
    second[4 * CHUNK + 7] = 'X';
    const next = try std.fs.path.join(a, &.{ dir, "second" });
    try std.testing.expect(try create(a, next, second, 0o644, .{ .data = data, .fork = fork }));
    try std.testing.expectEqualSlices(u8, second, try sys.readFile(a, next));
    try std.testing.expectError(error.Exists, create(a, next, second, 0o644, null));
    // Too small to bother.
    try std.testing.expect(!try create(a, try std.fs.path.join(a, &.{ dir, "small" }), data[0..100], 0o644, null));
}
