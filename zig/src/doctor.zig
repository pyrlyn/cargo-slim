//! `cargo-slim --doctor`: one line per check, and how to fix a failure.
const std = @import("std");
const sys = @import("sys.zig");
const cache = @import("cache.zig");
const clone = @import("clone.zig");
const scan = @import("scan.zig");
const native = @import("native.zig");
const Allocator = std.mem.Allocator;

const Level = enum { pass, warn, fail };

const Report = struct {
    gpa: Allocator,
    fails: u32 = 0,
    warns: u32 = 0,

    fn line(r: *Report, level: Level, name: []const u8, comptime fmt: []const u8, args: anytype) void {
        switch (level) {
            .fail => r.fails += 1,
            .warn => r.warns += 1,
            .pass => {},
        }
        const tag = switch (level) {
            .pass => "pass",
            .warn => "warn",
            .fail => "FAIL",
        };
        const detail = std.fmt.allocPrint(r.gpa, fmt, args) catch "";
        const text = std.fmt.allocPrint(r.gpa, "{s}  {s: <10} {s}\n", .{ tag, name, detail }) catch return;
        sys.writeAll(1, text) catch {};
    }
};

fn firstLine(s: []const u8) []const u8 {
    var it = std.mem.splitScalar(u8, s, '\n');
    return std.mem.trim(u8, it.first(), " \r\t");
}

fn tool(r: *Report, env: sys.Env, name: []const u8, argv: []const []const u8) void {
    const out = sys.run(r.gpa, argv, .{ .env = env }) catch {
        r.line(.fail, name, "`{s}` not found on PATH", .{argv[0]});
        return;
    };
    if (out.code != 0) {
        r.line(.fail, name, "`{s}` exited with {d}: {s}", .{ argv[0], out.code, firstLine(out.stderr) });
        return;
    }
    r.line(.pass, name, "{s}", .{firstLine(out.stdout)});
}

/// Returns the process exit code: 1 when any check failed.
pub fn run(gpa: Allocator, cargo: []const u8, wrapper: []const u8, store_arg: ?[]const u8) !u8 {
    var r = Report{ .gpa = gpa };
    const env = try sys.Env.fromProcess(gpa);

    const ws = sys.stat(wrapper) catch null;
    if (ws != null and ws.?.isReg() and ws.?.mode & 0o111 != 0) {
        r.line(.pass, "wrapper", "{s}", .{wrapper});
    } else r.line(.fail, "wrapper", "{s} is missing: install cargo-slim-rustc next to cargo-slim", .{wrapper});

    tool(&r, env, "cargo", &.{ cargo, "--version" });
    tool(&r, env, "rustc", &.{ "rustc", "--version" });

    for ([_][]const u8{ "RUSTC_WRAPPER", "RUSTC_WORKSPACE_WRAPPER" }) |name| {
        if (env.get(name)) |v| if (v.len > 0)
            r.line(.warn, "env", "{s}={s} is set: --cache local refuses to replace it", .{ name, v });
    }

    checkCompilers(&r, env, wrapper);

    const root = store_arg orelse try cache.defaultStore(gpa, env);
    // A check must not create the store as a side effect.
    if (!sys.exists(root)) {
        r.line(.warn, "store", "{s} does not exist yet: the first --cache local build creates it", .{root});
        return finish(&r);
    }
    const store = cache.Store.open(gpa, root, true) catch |err| {
        const reason = if (err == error.Ineligible) cache.why else @errorName(err);
        r.line(.fail, "store", "{s}: {s} (it must be a directory you own, mode 0700)", .{ root, reason });
        return finish(&r);
    };
    r.line(.pass, "store", "{s}", .{root});
    checkClone(&r, store);
    // Restored and compressed outputs are new files in both places.
    const sample = sys.readFile(gpa, wrapper) catch "";
    checkScan(&r, try store.path(&.{"tmp"}), sample);
    const target = try std.fs.path.join(gpa, &.{ try sys.getcwd(gpa), "target" });
    if (sys.isDir(target)) checkScan(&r, target, sample);

    // A restore can only clone within one volume.
    const cwd = try sys.getcwd(gpa);
    if (sys.stat(cwd)) |here| {
        if (sys.stat(root)) |there| {
            if (here.dev != there.dev) {
                r.line(.warn, "volume", "store and {s} are on different volumes: restores copy instead of cloning", .{cwd});
            } else r.line(.pass, "volume", "store and current directory share a volume", .{});
        } else |_| {}
    } else |_| {}

    if (sys.is_darwin) {
        const dev = env.get("DEVELOPER_DIR") orelse (sys.realpath(gpa, "/var/db/xcode_select_link") catch "");
        if (dev.len == 0 or !sys.isDir(dev)) {
            r.line(.fail, "linker", "no developer directory: run `xcode-select --install`", .{});
        } else r.line(.pass, "linker", "{s}", .{dev});
    }
    return finish(&r);
}

/// What `--cc-cache` would stand in for, and what keeps it out.
fn checkCompilers(r: *Report, env: sys.Env, wrapper: []const u8) void {
    const stand_in = std.fs.path.join(r.gpa, &.{ sys.dirname(wrapper), native.TOOL }) catch return;
    if (!sys.isFile(stand_in)) {
        r.line(.warn, "cc-cache", "{s} is missing: --cc-cache will compile C sources as usual", .{stand_in});
        return;
    }
    const self = sys.realpath(r.gpa, stand_in) catch return;
    if (native.realCompiler(r.gpa, env, "cc", self)) |cc| {
        r.line(.pass, "cc-cache", "stands in for {s} and the other compilers on PATH", .{cc});
    } else r.line(.warn, "cc-cache", "no cc on PATH: nothing for --cc-cache to stand in for", .{});
    // A build script given a path runs that program, not the first cc on PATH.
    for ([_][]const u8{ "CC", "CXX" }) |name| if (env.get(name)) |v| if (std.mem.indexOfScalar(u8, v, '/') != null) {
        r.line(.warn, "cc-cache", "{s}={s} names a path: build scripts that honor it bypass --cc-cache", .{ name, v });
    };
}

fn checkClone(r: *Report, store: cache.Store) void {
    const a = store.tmpPath("doctor-a") catch return;
    const b = store.tmpPath("doctor-b") catch return;
    defer sys.unlinkIfExists(a);
    defer sys.unlinkIfExists(b);
    const fd = sys.createExcl(a, 0o600) catch {
        r.line(.fail, "clone", "cannot write to the store's tmp directory", .{});
        return;
    };
    sys.writeAll(fd, "cargo-slim doctor\n") catch {};
    sys.close(fd);
    const digest = clone.hashFile(a, true) catch return;
    const method = clone.materializeVerified(a, b, &digest, false) catch |err| {
        r.line(.fail, "clone", "verified materialize failed: {s}", .{@errorName(err)});
        return;
    };
    switch (method) {
        .clone => r.line(.pass, "clone", "copy-on-write clones on the store's file system", .{}),
        .copy => r.line(.warn, "clone", "the store's file system does not clone ({s}): restores copy bytes", .{if (clone.force_copy) "CARGO_SLIM_MATERIALIZE=copy" else "no APFS clonefile or reflink"}),
    }
}

fn checkScan(r: *Report, dir: []const u8, sample: []const u8) void {
    if (sample.len == 0) return;
    const p = scan.probe(r.gpa, dir, sample) catch return;
    if (p.slow()) {
        r.line(.warn, "scanner", "{s}", .{scan.describe(r.gpa, dir, p) catch return});
    } else r.line(.pass, "scanner", "new files under {s} read at once ({d:.1} ms, then {d:.1} ms)", .{ dir, p.first_ms, p.again_ms });
}

fn finish(r: *Report) u8 {
    const text = if (r.fails > 0)
        std.fmt.allocPrint(r.gpa, "\ncargo-slim is broken ({d} failed, {d} warnings).\n", .{ r.fails, r.warns }) catch ""
    else
        std.fmt.allocPrint(r.gpa, "\ncargo-slim works ({d} warnings).\n", .{r.warns}) catch "";
    sys.writeAll(1, text) catch {};
    return if (r.fails > 0) 1 else 0;
}
