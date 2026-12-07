//! Cargo RUSTC_WRAPPER for the Cargo Slim unit cache (see cache.zig).
//!
//! Usage: RUSTC_WRAPPER=/path/to/cargo-slim-rustc cargo build
//! Set CARGO_SLIM_STORE to choose the store and CARGO_SLIM_CACHE=off to bypass.
const std = @import("std");
const slim = @import("slim");
const sys = slim.sys;
const json = slim.json;
const cache = slim.cache;
const clone = slim.clone;
const c = std.c;
const Allocator = std.mem.Allocator;
const Value = json.Value;

const USAGE =
    \\Cargo RUSTC_WRAPPER for the Cargo Slim unit cache.
    \\
    \\Usage: RUSTC_WRAPPER=/path/to/cargo-slim-rustc cargo build
    \\Set CARGO_SLIM_STORE to choose the store and CARGO_SLIM_CACHE=off to bypass.
    \\
;

const QUIET_PASS = [_][]const u8{ "not-a-unit", "foreign-wrapper", "stdin-input", "disabled" };

fn warn(gpa: Allocator, comptime fmt: []const u8, args: anytype) void {
    // Fail open: a broken cache is reported and skipped, never fatal.
    const text = std.fmt.allocPrint(gpa, "cargo-slim: warning: " ++ fmt ++ "\n", args) catch return;
    sys.writeAll(2, text) catch {};
}

var child_pid: c.pid_t = 0;

fn forward(sig: c.SIG) callconv(.c) void {
    if (child_pid > 0) _ = c.kill(child_pid, sig);
}

const Compiled = struct { code: u8, stdout: []u8, stderr: []u8 };

/// Run rustc, forwarding its output as it arrives while recording it.
/// Cargo starts dependents when rustc reports the .rmeta artifact on
/// stderr, so output must not be held back until rustc exits.
fn compileTee(gpa: Allocator, argv: []const []const u8) !Compiled {
    var out_pipe: [2]c.fd_t = undefined;
    var err_pipe: [2]c.fd_t = undefined;
    if (c.pipe(&out_pipe) != 0) return sys.fail();
    if (c.pipe(&err_pipe) != 0) return sys.fail();
    var act = std.mem.zeroes(c.Sigaction);
    act.handler = .{ .handler = forward };
    var old_term: c.Sigaction = undefined;
    var old_hup: c.Sigaction = undefined;
    _ = c.sigaction(c.SIG.TERM, &act, &old_term);
    _ = c.sigaction(c.SIG.HUP, &act, &old_hup);
    defer {
        _ = c.sigaction(c.SIG.TERM, &old_term, null);
        _ = c.sigaction(c.SIG.HUP, &old_hup, null);
    }
    const child = try sys.spawn(gpa, argv, .{ .stdout_fd = out_pipe[1], .stderr_fd = err_pipe[1] });
    child_pid = child.pid;
    sys.close(out_pipe[1]);
    sys.close(err_pipe[1]);
    var bufs = [2]std.ArrayList(u8){ .empty, .empty };
    try sys.pump(gpa, &.{ out_pipe[0], err_pipe[0] }, &.{ 1, 2 }, &bufs);
    sys.close(out_pipe[0]);
    sys.close(err_pipe[0]);
    const code = try child.wait();
    child_pid = 0;
    return .{ .code = code, .stdout = bufs[0].items, .stderr = bufs[1].items };
}

fn log(gpa: Allocator, d: cache.Decision, env: sys.Env, event: Value) void {
    const store = d.store orelse blk: {
        for (QUIET_PASS) |q| if (std.mem.eql(u8, q, d.reason)) return;
        const root = cache.defaultStore(gpa, env) catch return;
        break :blk cache.Store.open(gpa, root, false) catch return;
    };
    store.log(event) catch {};
}

fn round1(x: f64) f64 {
    return @round(x * 10) / 10;
}

fn msSince(start: i128) f64 {
    return @as(f64, @floatFromInt(sys.monotonicNs() - start)) / 1e6;
}

fn errName(err: anyerror) []const u8 {
    if (err == error.Ineligible) return cache.why;
    if (err == error.Sys) return sys.lastErrorName();
    return @errorName(err);
}

pub fn main(init: std.process.Init.Minimal) u8 {
    var arena_state = std.heap.ArenaAllocator.init(std.heap.c_allocator);
    const gpa = arena_state.allocator();
    var argv_list: std.ArrayList([]const u8) = .empty;
    var it = std.process.Args.Iterator.init(init.args);
    _ = it.skip();
    while (it.next()) |arg| argv_list.append(gpa, arg) catch return 70;
    const argv = argv_list.items;
    if (argv.len == 0) {
        sys.writeAll(2, USAGE) catch {};
        return 2;
    }
    return run(gpa, argv) catch |err| {
        // Last resort: never let a cache bug fail the build.
        warn(gpa, "cache unavailable, compiling normally: {s}", .{@errorName(err)});
        sys.exec(gpa, argv) catch {};
        return 127;
    };
}

fn run(gpa: Allocator, original: []const []const u8) !u8 {
    const env = try sys.Env.fromProcess(gpa);
    clone.configure(env);
    slim.compress.configure(env);
    const cwd = try sys.getcwd(gpa);
    cache.relocate = if (env.get(cache.RELOCATE_ENV)) |v| std.mem.eql(u8, v, "1") else false;
    // The remap applies however the unit ends up compiled, so a workspace
    // crate's outputs never depend on whether the cache took part.
    const argv = try cache.relocatedArgv(gpa, original, cwd);
    const started = sys.monotonicNs();
    const started_wall = sys.now();
    var d = cache.decide(gpa, argv, env, cwd, null) catch |err| blk: {
        warn(gpa, "cache lookup failed, compiling normally: {s}", .{errName(err)});
        break :blk cache.Decision{ .kind = .pass, .reason = "error" };
    };
    var event = json.object();
    try json.put(gpa, &event, "ts", json.float(@round(started_wall * 1000) / 1000));
    try json.put(gpa, &event, "pid", json.int(sys.getpid()));
    try json.put(gpa, &event, "result", json.str(@tagName(d.kind)));
    try json.put(gpa, &event, "reason", json.str(d.reason));
    if (d.inv) |inv| if (inv.crate_name.len > 0) {
        try json.put(gpa, &event, "crate", json.str(inv.crate_name));
        try json.put(gpa, &event, "unit", json.str(try inv.unit(gpa)));
        try json.put(gpa, &event, "package", json.optStr(env.get("CARGO_PKG_NAME")));
        try json.put(gpa, &event, "version", json.optStr(env.get("CARGO_PKG_VERSION")));
    };
    if (d.key) |key| {
        const inv = d.inv.?;
        const roots = d.roots.?;
        try json.put(gpa, &event, "l1", json.str(key.l1[0..16]));
        try json.put(gpa, &event, "dims", try cache.shortDims(gpa, key.dims));
        try json.put(gpa, &event, "arg_labels", try cache.argLabels(gpa, inv.args));
        var externs = json.array(gpa);
        for (inv.externs.items) |e| if (e.path.len > 0) try json.push(&externs, json.str(try cache.normalize(gpa, e.path, roots)));
        try json.put(gpa, &event, "externs", externs);
        try json.put(gpa, &event, "out_dir", json.str(try cache.normalize(gpa, inv.out_dir.?, roots)));
    }
    if (d.kind == .pass) {
        log(gpa, d, env, event);
        try sys.exec(gpa, argv);
        return 127;
    }
    if (d.kind == .hit) {
        cache.awaitUnit(gpa, d);
        if (cache.restore(gpa, d, 1, 2)) |restored| {
            try json.put(gpa, &event, "bytes", json.int(restored.bytes));
            var methods = json.object();
            if (restored.clone > 0) try json.put(gpa, &methods, "clone", json.int(restored.clone));
            if (restored.copy > 0) try json.put(gpa, &methods, "copy", json.int(restored.copy));
            try json.put(gpa, &event, "methods", methods);
            try json.put(gpa, &event, "wall_ms", json.float(round1(msSince(started))));
            try json.put(gpa, &event, "variant", json.str(std.fs.path.stem(d.entry_path.?)));
            try procMacroIdentity(gpa, d, env, cwd, &event);
            log(gpa, d, env, event);
            return 0;
        } else |err| {
            try json.put(gpa, &event, "result", json.str("miss"));
            if (err == error.Ineligible) {
                try json.put(gpa, &event, "reason", json.str(cache.why));
            } else {
                warn(gpa, "cache restore failed, compiling normally: {s}", .{errName(err)});
                try json.put(gpa, &event, "reason", json.str("restore-error"));
            }
            d.kind = .miss;
        }
    }
    cache.awaitUnit(gpa, d);
    const started_ns = sys.nowNs();
    const rustc_start = sys.monotonicNs();
    const compiled = try compileTee(gpa, argv);
    const rustc_ms = msSince(rustc_start);
    try json.put(gpa, &event, "code", json.int(compiled.code));
    try json.put(gpa, &event, "rustc_ms", json.float(round1(rustc_ms)));
    if (compiled.code == 0) {
        if (d.kind == .observe) {
            if (cache.recordIdentity(gpa, d, env, cwd)) |identity| {
                try json.put(gpa, &event, "identity", json.str(identity));
            } else |err| try storeFailure(gpa, &event, err);
        } else {
            // Dependents key on a proc macro's identity: it is recorded
            // before Cargo starts them.
            switch (if (cache.isProcMacro(d.inv.?)) Detached.here else detach(gpa, &d, env)) {
                .parent => return compiled.code,
                .child => |lock| {
                    const front_ms = msSince(started);
                    storeDetached(gpa, d, compiled, env, cwd, started_ns, rustc_ms, &event, front_ms) catch {};
                    sys.unlinkIfExists(lock.path);
                    sys.exitNow(0);
                },
                .here => {},
            }
            try storeUnit(gpa, d, compiled, env, cwd, started_ns, rustc_ms, &event);
            try procMacroIdentity(gpa, d, env, cwd, &event);
        }
    }
    try json.put(gpa, &event, "wall_ms", json.float(round1(msSince(started))));
    log(gpa, d, env, event);
    return compiled.code;
}

fn storeUnit(gpa: Allocator, d: cache.Decision, compiled: Compiled, env: sys.Env, cwd: []const u8, started_ns: i128, rustc_ms: f64, event: *Value) !void {
    if (cache.insert(gpa, d, compiled.stdout, compiled.stderr, env, cwd, started_ns, rustc_ms)) |ins| {
        try json.put(gpa, event, "variant", json.str(ins.variant));
        try json.put(gpa, event, "pinned", try json.strArray(gpa, ins.pinned));
        try json.put(gpa, event, "bytes", json.int(ins.bytes));
        try json.put(gpa, event, "methods", ins.methods);
        try json.put(gpa, event, "stored", .{ .bool = true });
    } else |err| try storeFailure(gpa, event, err);
}

/// `front_ms` is how long the wrapper kept Cargo waiting; the store's own
/// time and CPU are logged apart, since nothing waited on this process.
fn storeDetached(gpa: Allocator, d: cache.Decision, compiled: Compiled, env: sys.Env, cwd: []const u8, started_ns: i128, rustc_ms: f64, event: *Value, front_ms: f64) !void {
    const start = sys.monotonicNs();
    try json.put(gpa, event, "wall_ms", json.float(round1(front_ms)));
    try json.put(gpa, event, "detached", .{ .bool = true });
    try storeUnit(gpa, d, compiled, env, cwd, started_ns, rustc_ms, event);
    try json.put(gpa, event, "store_ms", json.float(round1(msSince(start))));
    try json.put(gpa, event, "store_cpu_ms", json.float(round1(sys.selfCpuMs())));
    log(gpa, d, env, event.*);
}

const Detached = union(enum) { here, parent, child: cache.UnitLock };

/// Hand the store to a child process, so Cargo starts this unit's
/// dependents now instead of after its outputs are hashed and compressed.
/// `cargo-slim` names a file that each such child holds a lock on, and
/// waits for them all; under a bare RUSTC_WRAPPER nothing would wait, so
/// the store stays in the wrapper.
fn detach(gpa: Allocator, d: *cache.Decision, env: sys.Env) Detached {
    const pending = env.get(cache.PENDING_ENV) orelse return .here;
    const fd = sys.openRead(pending, true) catch return .here;
    const lock = prepare(gpa, d, fd) catch {
        sys.close(fd);
        return .here;
    };
    const child = sys.forkDetached() catch {
        sys.unlinkIfExists(lock.path);
        sys.close(lock.fd);
        sys.close(fd);
        d.snapshot = null;
        return .here;
    };
    return if (child) .{ .child = lock } else .parent;
}

fn prepare(gpa: Allocator, d: *cache.Decision, pending: c_int) !cache.UnitLock {
    try sys.flockShared(pending);
    const snap = try gpa.create(cache.Snapshot);
    snap.* = try cache.snapshot(gpa, d.*);
    const lock = try cache.lockUnit(gpa, d.*);
    d.snapshot = snap;
    return lock;
}

/// A cached proc macro's bytes differ per checkout (its debug map names the
/// checkout), so dependents key on its recorded identity, as when observed.
fn procMacroIdentity(gpa: Allocator, d: cache.Decision, env: sys.Env, cwd: []const u8, event: *Value) !void {
    if (!cache.isProcMacro(d.inv.?)) return;
    if (cache.recordIdentity(gpa, d, env, cwd)) |identity| {
        try json.put(gpa, event, "identity", json.str(identity));
    } else |err| if (err != error.Ineligible) warn(gpa, "could not record proc-macro identity: {s}", .{errName(err)});
}

fn storeFailure(gpa: Allocator, event: *Value, err: anyerror) !void {
    try json.put(gpa, event, "stored", .{ .bool = false });
    if (err == error.Ineligible) {
        try json.put(gpa, event, "store_reason", json.str(cache.why));
    } else {
        // A detached store has no stderr left: the log keeps the cause.
        warn(gpa, "could not store compiled unit: {s}", .{errName(err)});
        try json.put(gpa, event, "store_reason", json.str("store-error"));
        try json.put(gpa, event, "store_error", json.str(errName(err)));
    }
}
