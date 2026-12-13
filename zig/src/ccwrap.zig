//! Stand-in for a C or C++ compiler that reuses objects from the Cargo Slim
//! store (see native.zig).
//!
//! `cargo-slim --cc-cache` links it as cc, c++, gcc, g++, clang and clang++
//! ahead of the real ones on PATH; the name it is run under is the compiler
//! it stands in for. Run under its own name, the first argument is.
const std = @import("std");
const slim = @import("slim");
const sys = slim.sys;
const json = slim.json;
const cache = slim.cache;
const native = slim.native;
const Allocator = std.mem.Allocator;
const Value = json.Value;

const USAGE =
    \\Stand-in for a C or C++ compiler that reuses objects from the Cargo Slim store.
    \\
    \\Usage: cargo-slim-cc COMPILER [ARGS...]
    \\`cargo-slim --cache local --cc-cache` sets it up for a build: it is then
    \\found on PATH as cc, c++, gcc, g++, clang and clang++.
    \\
;

fn warn(gpa: Allocator, comptime fmt: []const u8, args: anytype) void {
    const text = std.fmt.allocPrint(gpa, "cargo-slim: warning: " ++ fmt ++ "\n", args) catch return;
    sys.writeAll(2, text) catch {};
}

fn errName(err: anyerror) []const u8 {
    if (err == error.Ineligible) return cache.why;
    if (err == error.Sys) return sys.lastErrorName();
    return @errorName(err);
}

fn msSince(start: i128) f64 {
    return @round(@as(f64, @floatFromInt(sys.monotonicNs() - start)) / 1e5) / 10;
}

pub fn main(init: std.process.Init.Minimal) u8 {
    var arena_state = std.heap.ArenaAllocator.init(std.heap.c_allocator);
    const gpa = arena_state.allocator();
    var all: std.ArrayList([]const u8) = .empty;
    var it = std.process.Args.Iterator.init(init.args);
    while (it.next()) |arg| all.append(gpa, arg) catch return 70;
    return run(gpa, all.items) catch |err| {
        const text = std.fmt.allocPrint(gpa, "cargo-slim-cc: error: {s}\n", .{errName(err)}) catch return 127;
        sys.writeAll(2, text) catch {};
        return 127;
    };
}

fn run(gpa: Allocator, all: []const []const u8) !u8 {
    if (all.len == 0) return 2;
    var name = sys.basename(all[0]);
    var args = all[1..];
    if (std.mem.eql(u8, name, native.TOOL)) {
        if (args.len == 0 or std.mem.eql(u8, args[0], "-h") or std.mem.eql(u8, args[0], "--help")) {
            try sys.writeAll(2, USAGE);
            return 2;
        }
        name = args[0];
        args = args[1..];
    }
    var env = try sys.Env.fromProcess(gpa);
    // A compiler that starts another by name must not come back here.
    try native.dropShims(gpa, &env);
    const real = if (std.mem.indexOfScalar(u8, name, '/') != null) name else native.realCompiler(gpa, env, name, try sys.selfExe(gpa)) orelse {
        try sys.writeAll(2, try std.fmt.allocPrint(gpa, "cargo-slim-cc: error: no {s} on PATH\n", .{name}));
        return 127;
    };
    var argv: std.ArrayList([]const u8) = .empty;
    try argv.append(gpa, real);
    try argv.appendSlice(gpa, args);
    // Fail open: a broken cache is reported and skipped, never fatal.
    const handled = cached(gpa, argv.items, sys.basename(name), env) catch |err| blk: {
        warn(gpa, "C object cache unavailable, compiling normally: {s}", .{errName(err)});
        break :blk null;
    };
    if (handled) |code| return code;
    try sys.exec(gpa, argv.items);
    return error.Sys;
}

fn pass(gpa: Allocator, store: cache.Store, event: *Value, reason: []const u8) ?u8 {
    json.put(gpa, event, "result", json.str("cc-pass")) catch return null;
    json.put(gpa, event, "reason", json.str(reason)) catch return null;
    store.log(event.*) catch {};
    return null;
}

/// The compiler's exit code, or null when the compile is not one to cache:
/// the caller then becomes the compiler. Nothing here fails once the
/// compiler has run, or it would run twice.
fn cached(gpa: Allocator, argv: []const []const u8, tool: []const u8, env: sys.Env) !?u8 {
    if (env.get(cache.DISABLE_ENV)) |v| if (std.mem.eql(u8, v, "off")) return null;
    const started = sys.monotonicNs();
    const p = native.plan(gpa, argv[1..]) catch |err| {
        if (err != error.Ineligible) return err;
        if (std.mem.eql(u8, cache.why, "not-compile")) return null;
        const reason = cache.why;
        const root = try cache.defaultStore(gpa, env);
        const store = cache.Store.open(gpa, root, false) catch return null;
        var event = try newEvent(gpa, tool, null);
        return pass(gpa, store, &event, reason);
    };
    slim.clone.configure(env);
    slim.compress.configure(env);
    // The rustc wrapper reports a store that cannot be used.
    const store = cache.Store.open(gpa, try cache.defaultStore(gpa, env), true) catch return null;
    var event = try newEvent(gpa, tool, p.source);
    native.checkEnv(env) catch return pass(gpa, store, &event, cache.why);
    const cwd = try sys.getcwd(gpa);
    const hint: ?[]const u8 = native.hintPath(gpa, store, argv[0], p, cwd) catch null;
    // Nothing like it was stored: start the compiler now and work out the
    // key beside it. Only where file times are fine enough to tell a write
    // made before the compiler started from one made after.
    if (sys.is_darwin and hint != null and !sys.exists(hint.?)) {
        const since = sys.nowNs();
        const compile_start = sys.monotonicNs();
        if (sys.startTee(gpa, argv)) |tee| {
            var looked: ?native.Lookup = native.lookup(gpa, store, argv[0], p, env, cwd) catch null;
            if (looked) |*look| {
                look.compiling_since = since;
                look.hint = hint;
            }
            const out = try tee.finish(gpa);
            json.put(gpa, &event, "speculated", .{ .bool = true }) catch {};
            record(gpa, store, looked, p, out, msSince(compile_start), started, "no-entry", &event) catch {};
            return out.code;
        } else |_| {}
    }
    var look = native.lookup(gpa, store, argv[0], p, env, cwd) catch |err| return pass(gpa, store, &event, errName(err));
    look.hint = hint;
    var reason: []const u8 = "no-entry";
    if (look.entry) |entry| {
        if (native.restore(gpa, store, entry, p, 1, 2)) |restored| {
            try json.put(gpa, &event, "key", json.str(try gpa.dupe(u8, look.key[0..16])));
            try json.put(gpa, &event, "result", json.str("cc-hit"));
            try json.put(gpa, &event, "reason", json.str("match"));
            try json.put(gpa, &event, "bytes", json.int(restored.bytes));
            try json.put(gpa, &event, "method", json.str(restored.method.name()));
            try json.put(gpa, &event, "wall_ms", json.float(msSince(started)));
            store.log(event) catch {};
            return 0;
        } else |err| if (err == error.Ineligible) {
            reason = cache.why;
        } else {
            reason = "restore-error";
            try json.put(gpa, &event, "restore_error", json.str(errName(err)));
        }
    }
    const compile_start = sys.monotonicNs();
    const out = try sys.runTee(gpa, argv);
    record(gpa, store, look, p, out, msSince(compile_start), started, reason, &event) catch {};
    return out.code;
}

fn newEvent(gpa: Allocator, tool: []const u8, source: ?[]const u8) !Value {
    var event = json.object();
    try json.put(gpa, &event, "ts", json.float(@round(sys.now() * 1000) / 1000));
    try json.put(gpa, &event, "pid", json.int(sys.getpid()));
    try json.put(gpa, &event, "tool", json.str(tool));
    if (source) |s| try json.put(gpa, &event, "source", json.str(sys.basename(s)));
    return event;
}

/// `looked` is null when the key could not be worked out beside a compiler
/// that was already running.
fn record(gpa: Allocator, store: cache.Store, looked: ?native.Lookup, p: native.Plan, out: sys.Output, compile_ms: f64, started: i128, reason: []const u8, event: *Value) !void {
    try json.put(gpa, event, "result", json.str("cc-miss"));
    try json.put(gpa, event, "reason", json.str(reason));
    try json.put(gpa, event, "code", json.int(out.code));
    try json.put(gpa, event, "compile_ms", json.float(compile_ms));
    if (out.code == 0) {
        const stored = if (looked) |look| blk: {
            try json.put(gpa, event, "key", json.str(try gpa.dupe(u8, look.key[0..16])));
            break :blk native.insert(gpa, store, look, p, out.stdout, out.stderr, compile_ms);
        } else cache.ineligible("no-key");
        if (stored) |ins| {
            try json.put(gpa, event, "stored", .{ .bool = true });
            try json.put(gpa, event, "bytes", json.int(ins.bytes));
            try json.put(gpa, event, "method", json.str(ins.method));
        } else |err| {
            try json.put(gpa, event, "stored", .{ .bool = false });
            try json.put(gpa, event, "store_reason", json.str(errName(err)));
        }
    }
    try json.put(gpa, event, "wall_ms", json.float(msSince(started)));
    try store.log(event.*);
}
