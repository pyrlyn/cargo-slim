//! Tells when another program inspects new files, as an antivirus or
//! endpoint-security scanner does: the first read of a file just written
//! is then many times slower than the next one. Every restored binary and
//! every compressed output is such a file, so a scanner taxes each hit.
const std = @import("std");
const sys = @import("sys.zig");
const Allocator = std.mem.Allocator;

/// Set to 0 to keep `cargo-slim` from checking after a build.
pub const ENV = "CARGO_SLIM_SCAN_CHECK";

const TRIALS = 3;
// A first read from the page cache takes well under a millisecond; a
// scanner was seen to take 5-40 ms for a few megabytes.
const SLOW_MS = 3.0;
const SLOW_RATIO = 5.0;

pub const Probe = struct {
    bytes: usize,
    first_ms: f64,
    again_ms: f64,

    pub fn slow(p: Probe) bool {
        return p.first_ms >= SLOW_MS and p.first_ms >= SLOW_RATIO * p.again_ms;
    }
};

fn readMs(gpa: Allocator, path: []const u8) !f64 {
    const start = sys.monotonicNs();
    const fd = try sys.openRead(path, true);
    defer sys.close(fd);
    gpa.free(try sys.readFd(gpa, fd));
    return @as(f64, @floatFromInt(sys.monotonicNs() - start)) / 1e6;
}

/// Write `sample` into `dir` as a new file and time reading it twice; the
/// fastest of a few trials, so a busy machine is not taken for a scanner.
/// `sample` should be an executable: that is what scanners look at hardest.
pub fn probe(gpa: Allocator, dir: []const u8, sample: []const u8) !Probe {
    var best: Probe = .{ .bytes = sample.len, .first_ms = std.math.inf(f64), .again_ms = std.math.inf(f64) };
    for (0..TRIALS) |_| {
        const path = try std.fmt.allocPrint(gpa, "{s}/.cargo-slim-scan-{d}-{s}", .{ dir, sys.getpid(), sys.randomHex(4) });
        defer sys.unlinkIfExists(path);
        const fd = try sys.createExcl(path, 0o600);
        sys.writeAll(fd, sample) catch |err| {
            sys.close(fd);
            return err;
        };
        sys.close(fd);
        best.first_ms = @min(best.first_ms, try readMs(gpa, path));
        best.again_ms = @min(best.again_ms, try readMs(gpa, path));
    }
    return best;
}

pub fn describe(gpa: Allocator, dir: []const u8, p: Probe) Allocator.Error![]const u8 {
    return std.fmt.allocPrint(
        gpa,
        "a new file under {s} takes {d:.1} ms to read the first time and {d:.1} ms after ({d} KiB): " ++
            "another program, most likely an antivirus or endpoint-security scanner, inspects new files. " ++
            "Exclude the cache store and your target directories from it",
        .{ dir, p.first_ms, p.again_ms, p.bytes / 1024 },
    );
}

test "the verdict needs both a delay and a ratio; a probe leaves nothing behind" {
    try std.testing.expect(!(Probe{ .bytes = 1, .first_ms = 2.9, .again_ms = 0.1 }).slow());
    try std.testing.expect(!(Probe{ .bytes = 1, .first_ms = 40, .again_ms = 30 }).slow());
    try std.testing.expect((Probe{ .bytes = 1, .first_ms = 20, .again_ms = 0.4 }).slow());
    var arena = std.heap.ArenaAllocator.init(std.testing.allocator);
    defer arena.deinit();
    const a = arena.allocator();
    const dir = try std.fmt.allocPrint(a, "/tmp/cargo-slim-scan-test-{d}", .{sys.getpid()});
    try sys.mkdirAll(dir, 0o700);
    defer sys.removeTree(a, dir) catch {};
    const sample: [4096]u8 = @splat(7);
    const p = try probe(a, dir, &sample);
    try std.testing.expectEqual(@as(usize, 4096), p.bytes);
    try std.testing.expect(p.first_ms >= 0 and p.again_ms >= 0);
    try std.testing.expectEqual(@as(usize, 0), (try sys.listDir(a, dir)).len);
}
