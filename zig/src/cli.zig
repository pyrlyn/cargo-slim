//! Run stock Cargo (or an explicitly selected Cargo) with an optional
//! per-run debug policy and an opt-in local unit cache shared between
//! checkouts (see cache.zig). Port of scripts/cargo_slim.py.
const std = @import("std");
const slim = @import("slim");
const sys = slim.sys;
const cache = slim.cache;
const native = slim.native;
const doctorModule = slim.doctor;
const Allocator = std.mem.Allocator;

const USAGE =
    \\usage: cargo-slim [-h] [--cargo CARGO | --zrust ZRUST] [--debug {inherit,full,off,line-tables-only}]
    \\                  [--cache {off,local}] [--store STORE] [--relocate] [--cc-cache]
    \\                  [--doctor]
    \\                  [-- ] cargo_args ...
    \\
    \\Run stock Cargo with an optional per-run debug policy and an opt-in local
    \\unit cache shared between checkouts.
    \\
    \\options:
    \\  --cargo CARGO   Cargo executable (default: stock cargo on PATH)
    \\  --zrust ZRUST   use the ZRust Cargo driver and its separate prepared sets
    \\  --debug MODE    inherit (default), full, off or line-tables-only
    \\  --cache MODE    local: reuse completed library units across checkouts (default: off)
    \\  --store STORE   cache store directory (default: per-user cache directory)
    \\  --relocate      with --cache local: also reuse workspace, incremental and linked
    \\                  units across checkouts; workspace paths in debug info become
    \\                  relative to the workspace root
    \\  --cc-cache      with --cache local: also reuse the objects that build scripts
    \\                  compile with cc, c++, gcc, g++, clang or clang++
    \\  --doctor        check the installation, the store and cloning, then exit
    \\
;

const DebugMode = enum { inherit, full, off, @"line-tables-only" };

fn debugValue(mode: DebugMode) []const u8 {
    return switch (mode) {
        .full => "2",
        .off => "0",
        .@"line-tables-only" => "\"line-tables-only\"",
        .inherit => unreachable,
    };
}

fn defaultProfile(command: []const u8) ?[]const u8 {
    const table = [_][2][]const u8{
        .{ "build", "dev" }, .{ "check", "dev" },   .{ "run", "dev" }, .{ "rustc", "dev" },
        .{ "test", "test" }, .{ "bench", "bench" },
    };
    for (table) |row| if (std.mem.eql(u8, row[0], command)) return row[1];
    return null;
}

pub const UsageError = error{Usage};
pub var usage_message: []const u8 = "";

fn usage(gpa: Allocator, comptime fmt: []const u8, args: anytype) UsageError {
    usage_message = std.fmt.allocPrint(gpa, fmt, args) catch "invalid arguments";
    return error.Usage;
}

fn isShortReleaseCluster(arg: []const u8) bool {
    // -[qvr]+ containing r, e.g. -r or -vr
    if (arg.len < 2 or arg[0] != '-') return false;
    var has_r = false;
    for (arg[1..]) |ch| switch (ch) {
        'q', 'v' => {},
        'r' => has_r = true,
        else => return false,
    };
    return has_r;
}

fn validProfile(name: []const u8) bool {
    if (name.len == 0) return false;
    for (name) |ch| if (!std.ascii.isAlphanumeric(ch) and ch != '_' and ch != '-') return false;
    return true;
}

pub fn debugCommand(gpa: Allocator, cargo: []const u8, args: []const []const u8, mode: DebugMode) (UsageError || Allocator.Error)![]const []const u8 {
    if (args.len == 0) return usage(gpa, "provide a Cargo command after --", .{});
    var out: std.ArrayList([]const u8) = .empty;
    try out.append(gpa, cargo);
    if (mode == .inherit) {
        try out.appendSlice(gpa, args);
        return out.items;
    }
    // rustup's +toolchain must precede the subcommand.
    const offset: usize = if (std.mem.startsWith(u8, args[0], "+")) 1 else 0;
    if (args.len <= offset or defaultProfile(args[offset]) == null)
        return usage(gpa, "explicit debug mode requires build, check, run, rustc, test or bench as the first Cargo command", .{});
    const command = args[offset];
    var marker: usize = args.len;
    for (args, 0..) |arg, i| if (std.mem.eql(u8, arg, "--")) {
        marker = i;
        break;
    };
    const options = args[offset + 1 .. @max(marker, offset + 1)];
    var profile: ?[]const u8 = null;
    var release = false;
    var i: usize = 0;
    while (i < options.len) : (i += 1) {
        const arg = options[i];
        if (std.mem.eql(u8, arg, "--release") or isShortReleaseCluster(arg)) {
            release = true;
        } else if (std.mem.eql(u8, arg, "--profile") or std.mem.startsWith(u8, arg, "--profile=")) {
            if (profile != null) return usage(gpa, "--profile specified more than once", .{});
            if (std.mem.eql(u8, arg, "--profile")) {
                i += 1;
                if (i == options.len) return usage(gpa, "--profile needs a value", .{});
                profile = options[i];
            } else profile = arg["--profile=".len..];
        }
    }
    if (profile != null and release) return usage(gpa, "choose either --release or --profile", .{});
    const chosen = profile orelse if (release) "release" else defaultProfile(command).?;
    if (!validProfile(chosen)) return usage(gpa, "invalid Cargo profile name: '{s}'", .{chosen});
    // Cargo's CLI config overrides the selected profile's normal debug
    // setting for this invocation only. Every other flag stays as given.
    try out.appendSlice(gpa, args[0..marker]);
    try out.append(gpa, "--config");
    try out.append(gpa, try std.fmt.allocPrint(gpa, "profile.{s}.debug={s}", .{ chosen, debugValue(mode) }));
    try out.appendSlice(gpa, args[marker..]);
    return out.items;
}

pub fn cacheEnvironment(gpa: Allocator, env: *sys.Env, local: bool, store: ?[]const u8, wrapper: []const u8, relocate: bool, cc_cache: bool) (UsageError || sys.Error || Allocator.Error)!void {
    if (relocate and !local) return usage(gpa, "--relocate needs --cache local", .{});
    if (cc_cache and !local) return usage(gpa, "--cc-cache needs --cache local", .{});
    if (!local) return;
    // Never silently replace another wrapper such as sccache.
    for ([_][]const u8{ "RUSTC_WRAPPER", "RUSTC_WORKSPACE_WRAPPER" }) |name| {
        if (env.get(name)) |v| if (v.len > 0) return usage(gpa, "{s} is already set; unset it to use --cache local", .{name});
    }
    try env.put(gpa, "RUSTC_WRAPPER", wrapper);
    if (store) |s| try env.put(gpa, "CARGO_SLIM_STORE", try absolute(gpa, s));
    if (relocate) try env.put(gpa, cache.RELOCATE_ENV, "1");
    if (cc_cache) compilerShims(gpa, env, wrapper) catch |err| {
        // Fail open: the build then compiles its C sources as it always did.
        const text = std.fmt.allocPrint(gpa, "cargo-slim: warning: C object cache unavailable: {s}\n", .{@errorName(err)}) catch return;
        sys.writeAll(2, text) catch {};
    };
}

/// Put cargo-slim-cc, next to the rustc wrapper, ahead of the compilers
/// that build scripts find on PATH.
fn compilerShims(gpa: Allocator, env: *sys.Env, wrapper: []const u8) !void {
    const tool = try std.fs.path.join(gpa, &.{ sys.dirname(wrapper), native.TOOL });
    if (!sys.isFile(tool)) return error.NotFound;
    const store = try cache.Store.open(gpa, try cache.defaultStore(gpa, env.*), true);
    const dir = try native.installShims(gpa, store, tool);
    const path = env.get("PATH") orelse "";
    try env.put(gpa, "PATH", try std.fmt.allocPrint(gpa, "{s}:{s}", .{ dir, try native.withoutShims(gpa, path, dir) }));
    try env.put(gpa, native.SHIMS_ENV, dir);
}

fn absolute(gpa: Allocator, p: []const u8) ![]const u8 {
    if (sys.realpath(gpa, p)) |r| return r else |_| {}
    const cwd = try sys.getcwd(gpa);
    return std.fs.path.resolve(gpa, &.{ cwd, p });
}

fn optionValue(args: []const []const u8, i: *usize, name: []const u8) ?[]const u8 {
    const arg = args[i.*];
    if (std.mem.eql(u8, arg, name)) {
        if (i.* + 1 >= args.len) return null;
        i.* += 1;
        return args[i.*];
    }
    return arg[name.len + 1 ..];
}

fn matches(arg: []const u8, name: []const u8) bool {
    return std.mem.eql(u8, arg, name) or (std.mem.startsWith(u8, arg, name) and arg.len > name.len and arg[name.len] == '=');
}

/// The Cargo Slim unit cache cannot capture every ZRust sidecar. Delegate
/// their identity and materialization to the ZRust driver instead.
fn zrustCommand(gpa: Allocator, exe: []const u8, args: []const []const u8, debug: DebugMode, local: bool) ![]const []const u8 {
    if (exe.len == 0 or args.len == 0) return usage(gpa, "--zrust requires an executable and a Cargo command", .{});
    const prepare = std.mem.eql(u8, args[0], "prepare");
    if (prepare and !local) return usage(gpa, "ZRust prepare needs --cache local", .{});
    if (!prepare and defaultProfile(args[0]) == null) return usage(gpa, "unsupported ZRust Cargo command: {s}", .{args[0]});
    if (!prepare and (std.mem.eql(u8, args[0], "check") or std.mem.eql(u8, args[0], "rustc")))
        return usage(gpa, "ZRust runs build, run, test, bench or prepare", .{});
    for (args[1..]) |arg| {
        if (std.mem.eql(u8, arg, "--")) break;
        if (matches(arg, "--target-dir") or matches(arg, "--build-dir") or matches(arg, "--config"))
            return usage(gpa, "--zrust owns build paths; set CARGO_TARGET_DIR for the parent instead of {s}", .{arg});
    }
    const mapped = try gpa.dupe([]const u8, args);
    if (prepare) mapped[0] = "build";
    const cmd = try debugCommand(gpa, exe, mapped, debug);
    return std.mem.concat(gpa, []const u8, &.{ &.{ exe, "cargo", args[0] }, cmd[2..] });
}

/// Normalize the existing prefix before handing a possibly new target to
/// Cargo. On macOS /var and /private/var can name the same directory but
/// ZRust matches Cargo's artifact paths against the physical namespace.
fn futureAbsolute(gpa: Allocator, path: []const u8) ![]const u8 {
    const full = try absolute(gpa, path);
    var prefix = full;
    while (true) {
        if (sys.realpath(gpa, prefix)) |base| {
            return std.fs.path.join(gpa, &.{ base, std.mem.trimStart(u8, full[prefix.len..], "/") });
        } else |_| {}
        const parent = sys.dirname(prefix);
        if (parent.len >= prefix.len) return full;
        prefix = parent;
    }
}

fn zrustEnvironment(gpa: Allocator, env: *sys.Env, local: bool, store: ?[]const u8) !void {
    for ([_][]const u8{ "RUSTC_WRAPPER", "RUSTC_WORKSPACE_WRAPPER" }) |name| {
        if (env.get(name)) |v| if (v.len > 0) return usage(gpa, "{s} is already set; unset it to use --zrust", .{name});
        try env.put(gpa, name, "");
    }
    // Keep optimized ZRust outputs separate as well: the driver's native
    // fingerprint namespace applies only to its dev path.
    const target = env.get("CARGO_TARGET_DIR") orelse "";
    const parent = try futureAbsolute(gpa, if (target.len != 0) target else "target");
    const target_dir = try std.fs.path.join(gpa, &.{ parent, "cargo-slim-zrust" });
    try env.put(gpa, "CARGO_TARGET_DIR", target_dir);
    try env.put(gpa, "CARGO_BUILD_BUILD_DIR", target_dir);
    const sets = if (local) sets: {
        const chosen = if (store) |s| s else try cache.defaultStore(gpa, env.*);
        const base = try futureAbsolute(gpa, chosen);
        break :sets try std.fs.path.join(gpa, &.{ base, "zrust-sets-v1" });
    } else "";
    try env.put(gpa, "ZRUST_CARGO_SETS", sets);
}

fn run(gpa: Allocator, args: []const []const u8) !u8 {
    var cargo: []const u8 = "cargo";
    var explicit_cargo = false;
    var zrust: ?[]const u8 = null;
    var debug: DebugMode = .inherit;
    var local = false;
    var store: ?[]const u8 = null;
    var relocate = false;
    var doctor = false;
    var cc_cache = false;
    var i: usize = 0;
    while (i < args.len) : (i += 1) {
        const arg = args[i];
        if (std.mem.eql(u8, arg, "-h") or std.mem.eql(u8, arg, "--help")) {
            try sys.writeAll(1, USAGE);
            return 0;
        } else if (matches(arg, "--cargo")) {
            cargo = optionValue(args, &i, "--cargo") orelse return usage(gpa, "argument --cargo: expected one argument", .{});
            explicit_cargo = true;
        } else if (matches(arg, "--zrust")) {
            zrust = optionValue(args, &i, "--zrust") orelse return usage(gpa, "argument --zrust: expected one argument", .{});
        } else if (matches(arg, "--debug")) {
            const v = optionValue(args, &i, "--debug") orelse return usage(gpa, "argument --debug: expected one argument", .{});
            debug = std.meta.stringToEnum(DebugMode, v) orelse return usage(gpa, "argument --debug: invalid choice: '{s}'", .{v});
        } else if (matches(arg, "--cache")) {
            const v = optionValue(args, &i, "--cache") orelse return usage(gpa, "argument --cache: expected one argument", .{});
            if (std.mem.eql(u8, v, "local")) local = true else if (std.mem.eql(u8, v, "off")) local = false else return usage(gpa, "argument --cache: invalid choice: '{s}'", .{v});
        } else if (matches(arg, "--store")) {
            store = optionValue(args, &i, "--store") orelse return usage(gpa, "argument --store: expected one argument", .{});
        } else if (std.mem.eql(u8, arg, "--relocate")) {
            relocate = true;
        } else if (std.mem.eql(u8, arg, "--cc-cache")) {
            cc_cache = true;
        } else if (std.mem.eql(u8, arg, "--doctor")) {
            doctor = true;
        } else if (std.mem.startsWith(u8, arg, "-") and !std.mem.eql(u8, arg, "--")) {
            return usage(gpa, "unrecognized arguments: {s}", .{arg});
        } else break;
    }
    if (zrust != null and (explicit_cargo or relocate or cc_cache or doctor))
        return usage(gpa, "--zrust cannot be combined with --cargo, --relocate, --cc-cache or --doctor", .{});
    if (doctor) return doctorModule.run(gpa, cargo, try siblingWrapper(gpa), if (store) |s| try absolute(gpa, s) else null);
    var forwarded = args[i..];
    if (forwarded.len > 0 and std.mem.eql(u8, forwarded[0], "--")) forwarded = forwarded[1..];
    var env = try sys.Env.fromProcess(gpa);
    if (zrust) |exe| {
        const command = try zrustCommand(gpa, exe, forwarded, debug, local);
        try zrustEnvironment(gpa, &env, local, store);
        const child = try sys.spawn(gpa, command, .{ .env = env });
        return child.wait();
    }
    const command = try debugCommand(gpa, cargo, forwarded, debug);
    try cacheEnvironment(gpa, &env, local, store, try siblingWrapper(gpa), relocate, cc_cache);
    const pending = if (local) pendingStores(gpa, &env) else null;
    const child = try sys.spawn(gpa, command, .{ .env = env });
    const code = try child.wait();
    if (pending) |p| awaitStores(gpa, p);
    if (local) warnIfScanned(gpa, env);
    return code;
}

const SCAN_CHECK_EVERY_NS = 24 * std.time.ns_per_hour;

/// Once a day per store: a scanner that inspects every new file slows each
/// restore, and nothing else would tell the user why. Fail open.
fn warnIfScanned(gpa: Allocator, env: sys.Env) void {
    if (env.get(slim.scan.ENV)) |v| if (std.mem.eql(u8, v, "0")) return;
    const root = cache.defaultStore(gpa, env) catch return;
    const stamp = std.fs.path.join(gpa, &.{ root, "log", "scan-check" }) catch return;
    if (sys.stat(stamp)) |st| {
        if (sys.nowNs() - st.mtime_ns < SCAN_CHECK_EVERY_NS) return;
    } else |_| {}
    const sample = sys.readFile(gpa, siblingWrapper(gpa) catch return) catch return;
    const dir = std.fs.path.join(gpa, &.{ root, "tmp" }) catch return;
    const p = slim.scan.probe(gpa, dir, sample) catch return;
    sys.close(sys.openTruncate(stamp, 0o600) catch return);
    if (!p.slow()) return;
    const text = std.fmt.allocPrint(gpa, "cargo-slim: warning: {s}; `cargo-slim --doctor` checks again.\n", .{slim.scan.describe(gpa, dir, p) catch return}) catch return;
    sys.writeAll(2, text) catch {};
}

const Pending = struct { fd: c_int, path: []const u8 };

/// Set to 0 to store every unit before its rustc wrapper returns.
const DETACH_ENV = "CARGO_SLIM_DETACH";
const STORE_WAIT_NS = 120 * std.time.ns_per_s;

/// Let the wrappers store units in processes that outlive them. Each holds
/// a shared lock on the file named here until its unit is in the store.
/// Fail open: without the file the wrappers store before they return.
fn pendingStores(gpa: Allocator, env: *sys.Env) ?Pending {
    if (env.get(DETACH_ENV)) |v| if (std.mem.eql(u8, v, "0")) return null;
    const root = cache.defaultStore(gpa, env.*) catch return null;
    const s = cache.Store.open(gpa, root, true) catch return null;
    const path = s.tmpPath("pending") catch return null;
    const fd = sys.openRw(path, 0o600) catch return null;
    env.put(gpa, cache.PENDING_ENV, path) catch {
        sys.close(fd);
        sys.unlinkIfExists(path);
        return null;
    };
    return .{ .fd = fd, .path = path };
}

/// Return only once the cache holds what this build compiled.
fn awaitStores(gpa: Allocator, p: Pending) void {
    defer {
        sys.close(p.fd);
        sys.unlinkIfExists(p.path);
    }
    const start = sys.monotonicNs();
    while (true) {
        if (sys.flockExclusiveNb(p.fd)) |_| return else |_| {}
        if (sys.monotonicNs() - start > STORE_WAIT_NS) {
            const text = std.fmt.allocPrint(gpa, "cargo-slim: warning: still storing compiled units after {d} s; not waiting\n", .{STORE_WAIT_NS / std.time.ns_per_s}) catch return;
            sys.writeAll(2, text) catch {};
            return;
        }
        sys.sleepMs(1);
    }
}

/// cargo-slim-rustc next to this executable.
fn siblingWrapper(gpa: Allocator) ![]const u8 {
    const self = try sys.selfExe(gpa);
    return std.fs.path.join(gpa, &.{ sys.dirname(self), "cargo-slim-rustc" });
}

pub fn main(init: std.process.Init.Minimal) u8 {
    var arena_state = std.heap.ArenaAllocator.init(std.heap.c_allocator);
    const gpa = arena_state.allocator();
    var list: std.ArrayList([]const u8) = .empty;
    var it = std.process.Args.Iterator.init(init.args);
    _ = it.skip();
    while (it.next()) |arg| list.append(gpa, arg) catch return 70;
    return run(gpa, list.items) catch |err| {
        if (err == error.Usage) {
            const text = std.fmt.allocPrint(gpa, "{s}cargo-slim: error: {s}\n", .{ USAGE[0 .. std.mem.indexOf(u8, USAGE, "\n\n").? + 1], usage_message }) catch return 2;
            sys.writeAll(2, text) catch {};
            return 2;
        }
        const text = std.fmt.allocPrint(gpa, "cargo-slim: error: {s}\n", .{@errorName(err)}) catch return 1;
        sys.writeAll(2, text) catch {};
        return 1;
    };
}

test "debug policy matches cargo_slim.py" {
    var arena = std.heap.ArenaAllocator.init(std.testing.allocator);
    defer arena.deinit();
    const a = arena.allocator();
    const cmd = try debugCommand(a, "cargo", &.{ "+nightly", "test", "-vr", "--", "--nocapture" }, .off);
    const want = [_][]const u8{ "cargo", "+nightly", "test", "-vr", "--config", "profile.release.debug=0", "--", "--nocapture" };
    try std.testing.expectEqual(want.len, cmd.len);
    for (want, cmd) |w, g| try std.testing.expectEqualStrings(w, g);
    try std.testing.expectError(error.Usage, debugCommand(a, "cargo", &.{ "build", "--release", "--profile", "x" }, .full));
    try std.testing.expectError(error.Usage, debugCommand(a, "cargo", &.{"doc"}, .full));
    try std.testing.expectError(error.Usage, debugCommand(a, "cargo", &.{ "build", "--profile=a.b" }, .full));
    const inherit = try debugCommand(a, "cargo", &.{"doc"}, .inherit);
    try std.testing.expectEqual(@as(usize, 2), inherit.len);
}

test "ZRust route uses prepared sets rather than a rustc wrapper" {
    var arena = std.heap.ArenaAllocator.init(std.testing.allocator);
    defer arena.deinit();
    const gpa = arena.allocator();
    const args = try zrustCommand(gpa, "zrust", &.{ "prepare", "--external", "--locked" }, .off, true);
    const want = [_][]const u8{ "zrust", "cargo", "prepare", "--external", "--locked", "--config", "profile.dev.debug=0" };
    try std.testing.expectEqual(want.len, args.len);
    for (want, args) |expected, actual| try std.testing.expectEqualStrings(expected, actual);
    try std.testing.expectError(error.Usage, zrustCommand(gpa, "zrust", &.{"prepare"}, .inherit, false));
    try std.testing.expectError(error.Usage, zrustCommand(gpa, "zrust", &.{ "build", "--target-dir=other" }, .inherit, true));
    const app = try zrustCommand(gpa, "zrust", &.{ "run", "--", "--target-dir=app-arg" }, .inherit, false);
    try std.testing.expectEqualStrings("--target-dir=app-arg", app[4]);
}
