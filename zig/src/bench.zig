//! Stock Cargo versus the Cargo Slim unit cache on pinned Tokio.
//! Port of scripts/bench_cache.py (`run`) and report_bench_cache.py (`report`).
//!
//! Each repeat runs every variant in a fresh scratch directory, alternating
//! the variant order between repeats (ABC, CBA, ...):
//!
//!   stock      plain Cargo, no wrapper
//!   slim       --cache local with the native wrapper, clone where supported
//!   slim-copy  the native wrapper with CARGO_SLIM_MATERIALIZE=copy
//!   slim-py    --cache local with the Python wrapper (scripts/slim_rustc.py)
//!   slim-reloc the native wrapper in relocatable mode (CARGO_SLIM_RELOCATE=1)
//!   forge      `forge test` from a Forge install (--forge-home), copied
//!              without its store into the run's scratch
//!
//! Phases: cold build in checkout 1, no-op warm, one-line edit, exact revert,
//! cold build in an independent checkout 2 (the slim store is warm), then the
//! selected tests in checkout 2. Debug info (debug=2) and incremental stay
//! on. Time, CPU, RSS and storage are recorded separately for every phase;
//! every raw run is kept in the JSON report.
const std = @import("std");
const slim = @import("slim");
const sys = slim.sys;
const json = slim.json;
const clone = slim.clone;
const timing = slim.timing;
const c = std.c;
const Allocator = std.mem.Allocator;
const Value = json.Value;

const USAGE =
    \\usage: cargo-slim-bench run --source-repo DIR --registry DIR --toolchain NAME --output FILE
    \\                            [--lockfile FILE] [--repeats N] [--jobs N] [--variants LIST]
    \\                            [--tests LIST] [--scratch DIR] [--timeout S] [--python-wrapper FILE]
    \\                            [--forge-home DIR]
    \\       cargo-slim-bench report FILE
    \\
    \\Stock Cargo versus the Cargo Slim unit cache on pinned Tokio. Variants:
    \\stock, slim (native wrapper, clone), slim-copy (native, copy), slim-py
    \\(Python wrapper), slim-reloc (relocatable mode), forge (Forge from
    \\--forge-home, set up for the same toolchain). Inputs are read only: a pinned Tokio commit (git
    \\archive), the bundled lockfile and a registry snapshot copied into scratch.
    \\
;

const VARIANTS = [_][]const u8{ "stock", "slim", "slim-copy", "slim-py", "slim-reloc", "forge" };
const DEFAULT_VARIANTS = "stock,slim,slim-copy";
const PHASES = [_][]const u8{ "cold", "warm", "edit", "revert", "second-worktree" };
const MIN_FREE: u64 = 3_000_000_000;
const REVISION = "0dfdc6ac20029a0c0271626379504318d4f1c7f2";
const LOCK_SHA256 = "4293ba00e3ec5983a9fe8b93c332ed383e60013e0acb03dc35a156cb84aad5fc";
const DEFAULT_TESTS = "sync_mutex,sync_semaphore,sync_mpsc";
const EDIT_FILE = "tokio/src/sync/batch_semaphore.rs";
const OLD = "self.permits.load(Acquire) >> Self::PERMIT_SHIFT";
const NEW = "(self.permits.load(Acquire) >> Self::PERMIT_SHIFT).wrapping_add(0)";
const REGISTRY_DIRS = [_][]const u8{ "cache", "index", "src" };

var message: []const u8 = "";

fn failure(gpa: Allocator, comptime fmt: []const u8, args: anytype) error{Bench} {
    message = std.fmt.allocPrint(gpa, fmt, args) catch "benchmark failed";
    return error.Bench;
}

fn note(gpa: Allocator, comptime fmt: []const u8, args: anytype) void {
    sys.writeAll(2, std.fmt.allocPrint(gpa, fmt ++ "\n", args) catch return) catch {};
}

fn round3(x: f64) f64 {
    return @round(x * 1000) / 1000;
}

fn secondsSince(start: i128) f64 {
    return @as(f64, @floatFromInt(sys.monotonicNs() - start)) / 1e9;
}

// ------------------------------------------------------------------ commands

fn runChecked(gpa: Allocator, argv: []const []const u8, opts: sys.SpawnOptions) ![]const u8 {
    const out = try sys.run(gpa, argv, opts);
    if (out.code != 0) return failure(gpa, "command failed ({d}): {s}\n{s}", .{ out.code, argv[0], out.stderr });
    return out.stdout;
}

fn output(gpa: Allocator, argv: []const []const u8) ?[]const u8 {
    const out = sys.run(gpa, argv, .{}) catch return null;
    return std.mem.trim(u8, out.stdout, " \t\r\n");
}

/// Re-exec of this binary that runs one command and records its wall time
/// and the rusage of all its waited descendants
/// (getrusage(RUSAGE_CHILDREN)), like the Python launcher. The wall time is
/// taken here, around a blocking wait: the parent only notices the exit at
/// its next RSS sample, up to 0.28 s late.
fn launch(gpa: Allocator, usage_path: []const u8, command: []const []const u8) !u8 {
    const start = sys.monotonicNs();
    const child = try sys.spawn(gpa, command, .{});
    const code = try child.wait();
    const wall = secondsSince(start);
    var ru: c.rusage = undefined;
    _ = c.getrusage(c.rusage.CHILDREN, &ru);
    // Darwin reports bytes, Linux kilobytes.
    const scale: i64 = if (sys.is_darwin) 1 else 1024;
    var v = json.object();
    try json.put(gpa, &v, "utime", json.float(@as(f64, @floatFromInt(ru.utime.sec)) + @as(f64, @floatFromInt(ru.utime.usec)) / 1e6));
    try json.put(gpa, &v, "stime", json.float(@as(f64, @floatFromInt(ru.stime.sec)) + @as(f64, @floatFromInt(ru.stime.usec)) / 1e6));
    try json.put(gpa, &v, "maxrss", json.int(@as(i64, @intCast(ru.maxrss)) * scale));
    try json.put(gpa, &v, "wall", json.float(wall));
    const fd = try sys.createExcl(usage_path, 0o644);
    defer sys.close(fd);
    try sys.writeAll(fd, try json.canonical(gpa, v));
    return code;
}

fn groupRss(gpa: Allocator, pgid: c.pid_t) u64 {
    const out = sys.run(gpa, &.{ "ps", "-A", "-o", "pgid=,rss=" }, .{}) catch return 0;
    var total: u64 = 0;
    var lines = std.mem.splitScalar(u8, out.stdout, '\n');
    while (lines.next()) |line| {
        var parts = std.mem.tokenizeAny(u8, line, " \t");
        const g = parts.next() orelse continue;
        const rss = parts.next() orelse continue;
        if (parts.next() != null) continue;
        if ((std.fmt.parseInt(c.pid_t, g, 10) catch continue) != pgid) continue;
        total += (std.fmt.parseInt(u64, rss, 10) catch continue) * 1024;
    }
    return total;
}

const Phase = struct { wall_s: f64, cpu_s: f64, max_process_rss: i64, peak_group_rss: u64 };

/// One Cargo command: wall, CPU of all descendants, largest process RSS,
/// sampled peak RSS of the whole process group.
fn runPhase(gpa: Allocator, self_exe: []const u8, command: []const []const u8, cwd: []const u8, env: sys.Env, logs: []const u8, label: []const u8, timeout: u64) !Phase {
    const usage = try std.fmt.allocPrint(gpa, "{s}/{s}.rusage.json", .{ logs, label });
    const out_fd = try sys.createExcl(try std.fmt.allocPrint(gpa, "{s}/{s}.out", .{ logs, label }), 0o644);
    defer sys.close(out_fd);
    const err_path = try std.fmt.allocPrint(gpa, "{s}/{s}.err", .{ logs, label });
    const err_fd = try sys.createExcl(err_path, 0o644);
    defer sys.close(err_fd);
    var argv: std.ArrayList([]const u8) = .empty;
    try argv.appendSlice(gpa, &.{ self_exe, "__launch", usage });
    try argv.appendSlice(gpa, command);
    const start = sys.monotonicNs();
    const child = try sys.spawn(gpa, argv.items, .{ .env = env, .cwd = cwd, .stdout_fd = out_fd, .stderr_fd = err_fd, .new_session = true, .stdin_null = true });
    var peak: u64 = 0;
    const code = while (true) {
        if (try sys.tryWait(child)) |code| break code;
        peak = @max(peak, groupRss(gpa, child.pid));
        if (secondsSince(start) > @as(f64, @floatFromInt(timeout))) {
            stopGroup(child);
            return failure(gpa, "{s} exceeded {d}s", .{ label, timeout });
        }
        sys.sleepMs(250);
    };
    if (code != 0) {
        const text = sys.readFile(gpa, err_path) catch "";
        return failure(gpa, "{s} failed ({d}):\n{s}", .{ label, code, text[text.len -| 4000..] });
    }
    const data = try json.parse(gpa, try sys.readFile(gpa, usage));
    return .{
        .wall_s = round3(json.getNum(data, "wall") orelse secondsSince(start)),
        .cpu_s = round3((json.getNum(data, "utime") orelse 0) + (json.getNum(data, "stime") orelse 0)),
        .max_process_rss = json.getInt(data, "maxrss") orelse 0,
        .peak_group_rss = peak,
    };
}

fn stopGroup(child: sys.Child) void {
    // The process group was created for this scratch invocation only.
    sys.killGroup(child.pid, c.SIG.TERM);
    var waited: u32 = 0;
    while (waited < 50) : (waited += 1) {
        if ((sys.tryWait(child) catch return) != null) return;
        sys.sleepMs(100);
    }
    sys.killGroup(child.pid, c.SIG.KILL);
    _ = child.wait() catch {};
}

fn phaseValue(gpa: Allocator, p: Phase) !Value {
    var v = json.object();
    try json.put(gpa, &v, "wall_s", json.float(p.wall_s));
    try json.put(gpa, &v, "cpu_s", json.float(p.cpu_s));
    try json.put(gpa, &v, "max_process_rss_bytes", json.int(p.max_process_rss));
    try json.put(gpa, &v, "peak_group_rss_bytes", json.int(p.peak_group_rss));
    return v;
}

// ------------------------------------------------------------------ inputs

fn shaHex(data: []const u8) [64]u8 {
    var d: [32]u8 = undefined;
    std.crypto.hash.sha2.Sha256.hash(data, &d, .{});
    return std.fmt.bytesToHex(d, .lower);
}

fn checkedEdit(gpa: Allocator, original: []const u8) ![]const u8 {
    if (std.mem.count(u8, original, OLD) != 1) return failure(gpa, "pinned edit anchor missing or ambiguous", .{});
    return std.mem.replaceOwned(u8, gpa, original, OLD, NEW);
}

fn assertRegularRegistry(gpa: Allocator, root: []const u8) !void {
    for (REGISTRY_DIRS) |name| {
        const dir = try std.fs.path.join(gpa, &.{ root, name });
        const info = sys.lstat(dir) catch return failure(gpa, "registry input must be a real directory: {s}", .{dir});
        if (!info.isDir()) return failure(gpa, "registry input must be a real directory: {s}", .{dir});
        var w = clone.Walker.init(gpa);
        defer w.deinit();
        try w.push(dir);
        while (try w.next()) |item| {
            if (!item.stat.isReg()) return failure(gpa, "registry snapshot refuses symlinks or special files", .{});
        }
    }
}

fn prepare(gpa: Allocator, source_repo: []const u8, lockfile: []const u8, registry: []const u8, base: []const u8, max_bytes: u64) !void {
    // Use only the committed tree, never the source checkout's working edits.
    const resolved = std.mem.trim(u8, try runChecked(gpa, &.{ "git", "-C", source_repo, "rev-parse", REVISION ++ "^{commit}" }, .{ .cwd = base }), " \n");
    if (!std.mem.eql(u8, resolved, REVISION)) return failure(gpa, "Tokio revision mismatch", .{});
    const lock = try sys.readFile(gpa, lockfile);
    if (!std.mem.eql(u8, &shaHex(lock), LOCK_SHA256)) return failure(gpa, "lockfile does not match the pinned dependency snapshot", .{});
    try assertRegularRegistry(gpa, registry);
    var roots: std.ArrayList([]const u8) = .empty;
    for (REGISTRY_DIRS) |name| try roots.append(gpa, try std.fs.path.join(gpa, &.{ registry, name }));
    const size = try clone.space(gpa, roots.items);
    if (@max(size.logical_bytes, size.allocated_bytes) > max_bytes / 2) return failure(gpa, "cached registry inputs exceed half the scratch byte budget", .{});
    const workspace = try std.fs.path.join(gpa, &.{ base, "workspace" });
    try sys.mkdir(workspace, 0o755);
    const archive = try std.fs.path.join(gpa, &.{ base, "source.tar" });
    {
        const fd = try sys.createExcl(archive, 0o644);
        defer sys.close(fd);
        const child = try sys.spawn(gpa, &.{ "git", "-C", source_repo, "archive", "--format=tar", REVISION }, .{ .cwd = base, .stdout_fd = fd });
        if (try child.wait() != 0) return failure(gpa, "git archive failed", .{});
    }
    // bsdtar and GNU tar both refuse absolute and parent-relative members by default.
    _ = try runChecked(gpa, &.{ "tar", "-x", "-f", archive, "-C", workspace }, .{});
    // This tar was produced by our own command; removing it is not cleanup
    // of any user artifact.
    try sys.unlink(archive);
    const lock_copy = try sys.createExcl(try std.fs.path.join(gpa, &.{ workspace, "Cargo.lock" }), 0o644);
    try sys.writeAll(lock_copy, lock);
    sys.close(lock_copy);
    const manifest = try sys.readFile(gpa, try std.fs.path.join(gpa, &.{ workspace, "tokio", "Cargo.toml" }));
    if (std.mem.indexOf(u8, manifest, "crate-type") != null) return failure(gpa, "not the intended default Tokio library configuration", .{});
    const dest = try std.fs.path.join(gpa, &.{ base, "cargo-home", "registry" });
    try sys.mkdirAll(dest, 0o755);
    for (REGISTRY_DIRS) |name| {
        _ = try runChecked(gpa, &.{ "cp", "-pR", try std.fs.path.join(gpa, &.{ registry, name }), try std.fs.path.join(gpa, &.{ dest, name }) }, .{});
    }
    try assertRegularRegistry(gpa, dest);
}

/// Real installed Cargo/rustc binaries; never triggers an auto-install.
fn installedToolchain(gpa: Allocator, pin: []const u8, cwd: []const u8) !struct { []const u8, []const u8 } {
    const list = try runChecked(gpa, &.{ "rustup", "toolchain", "list" }, .{ .cwd = cwd });
    var matches: std.ArrayList([]const u8) = .empty;
    var lines = std.mem.splitScalar(u8, list, '\n');
    while (lines.next()) |line| {
        var tok = std.mem.tokenizeAny(u8, line, " \t");
        const name = tok.next() orelse continue;
        if (std.mem.eql(u8, name, pin) or (std.mem.startsWith(u8, name, pin) and name.len > pin.len and name[pin.len] == '-')) try matches.append(gpa, name);
    }
    var selected: ?[]const u8 = null;
    for (matches.items) |m| if (std.mem.eql(u8, m, pin)) {
        selected = m;
    };
    if (selected == null and matches.items.len == 1) selected = matches.items[0];
    const name = selected orelse return failure(gpa, "select one already installed toolchain for {s}", .{pin});
    var programs: [2][]const u8 = undefined;
    for ([_][]const u8{ "cargo", "rustc" }, 0..) |program, i| {
        programs[i] = std.mem.trim(u8, try runChecked(gpa, &.{ "rustup", "which", "--toolchain", name, program }, .{ .cwd = cwd }), " \n");
        if (!sys.isFile(programs[i])) return failure(gpa, "installed Cargo/rustc binaries not found", .{});
    }
    return .{ programs[0], programs[1] };
}

fn cleanEnvironment(gpa: Allocator, cargo_home: []const u8, rustc: []const u8, jobs: u32) !sys.Env {
    const all = try sys.Env.fromProcess(gpa);
    var env: sys.Env = .{};
    var it = all.map.iterator();
    while (it.next()) |kv| {
        const k = kv.key_ptr.*;
        if (std.mem.startsWith(u8, k, "CARGO_") or std.mem.startsWith(u8, k, "RUSTC_")) continue;
        if (std.mem.eql(u8, k, "RUSTFLAGS") or std.mem.eql(u8, k, "RUSTDOCFLAGS") or std.mem.eql(u8, k, "RUSTC") or
            std.mem.eql(u8, k, "RUSTDOC") or std.mem.eql(u8, k, "RUSTUP_TOOLCHAIN")) continue;
        try env.put(gpa, k, kv.value_ptr.*);
    }
    try env.put(gpa, "CARGO_HOME", cargo_home);
    try env.put(gpa, "CARGO_INCREMENTAL", "1");
    try env.put(gpa, "CARGO_BUILD_JOBS", try std.fmt.allocPrint(gpa, "{d}", .{jobs}));
    try env.put(gpa, "CARGO_NET_OFFLINE", "true");
    try env.put(gpa, "RUSTC", rustc);
    return env;
}

fn workspaceMembers(gpa: Allocator, workspace: []const u8, cargo: []const u8, env: sys.Env) !std.StringHashMapUnmanaged(void) {
    const text = try runChecked(gpa, &.{ cargo, "metadata", "--offline", "--no-deps", "--format-version", "1" }, .{ .cwd = workspace, .env = env });
    const meta = try json.parse(gpa, text);
    var members: std.StringHashMapUnmanaged(void) = .empty;
    if (json.get(meta, "packages")) |pkgs| for (pkgs.array.items) |p| try members.put(gpa, json.getStr(p, "name") orelse continue, {});
    return members;
}

// ------------------------------------------------------------------ measurements

/// Digest of every non-workspace unit output: equal across checkouts and
/// between stock and slim when restores are exact.
fn dependencyManifest(gpa: Allocator, target: []const u8, members: std.StringHashMapUnmanaged(void)) ![64]u8 {
    var h = std.crypto.hash.sha2.Sha256.init(.{});
    const build = try std.fs.path.join(gpa, &.{ target, "debug", "build" });
    var files: std.ArrayList([]const u8) = .empty;
    var w = clone.Walker.init(gpa);
    defer w.deinit();
    try w.push(build);
    while (try w.next()) |item| if (item.stat.isReg()) try files.append(gpa, try gpa.dupe(u8, item.path[build.len + 1 ..]));
    // rglob order: sorted by path components.
    std.mem.sort([]const u8, files.items, {}, pathLess);
    for (files.items) |rel| {
        var parts = std.mem.splitScalar(u8, rel, '/');
        var comps: [4][]const u8 = undefined;
        var n: usize = 0;
        while (parts.next()) |p| : (n += 1) if (n < 4) {
            comps[n] = p;
        };
        if (n < 4 or members.contains(comps[0]) or !std.mem.eql(u8, comps[2], "out")) continue;
        // Dep-info and linked proc macros name their checkout's path by design.
        const ext = std.fs.path.extension(rel);
        if (std.mem.eql(u8, ext, ".d") or std.mem.eql(u8, ext, ".dylib") or std.mem.eql(u8, ext, ".so") or std.mem.eql(u8, ext, ".dll")) continue;
        const digest = try clone.hashFile(try std.fs.path.join(gpa, &.{ build, rel }), false);
        var raw: [32]u8 = undefined;
        _ = try std.fmt.hexToBytes(&raw, &digest);
        h.update(rel);
        h.update("\x00");
        h.update(&raw);
    }
    var d: [32]u8 = undefined;
    h.final(&d);
    return std.fmt.bytesToHex(d, .lower);
}

fn pathLess(_: void, a: []const u8, b: []const u8) bool {
    var x = std.mem.splitScalar(u8, a, '/');
    var y = std.mem.splitScalar(u8, b, '/');
    while (true) {
        const p = x.next() orelse return y.peek() != null;
        const q = y.next() orelse return false;
        switch (std.mem.order(u8, p, q)) {
            .lt => return true,
            .gt => return false,
            .eq => {},
        }
    }
}

/// Objects named by the test binaries' debug maps that a debugger started
/// in the workspace root cannot find (a relative path resolves from there).
fn debugMap(gpa: Allocator, env: sys.Env, workspace: []const u8) !Value {
    const target = try std.fs.path.join(gpa, &.{ workspace, "target" });
    var v = json.object();
    if (sys.which(gpa, env, "dsymutil") == null) {
        try json.put(gpa, &v, "available", .{ .bool = false });
        return v;
    }
    const base = try std.fs.path.join(gpa, &.{ target, "debug", "build", "tokio" });
    var binaries: std.ArrayList([]const u8) = .empty;
    for (sys.sortedListDir(gpa, base) catch &.{}) |hash| {
        const out = try std.fs.path.join(gpa, &.{ base, hash, "out" });
        for (sys.sortedListDir(gpa, out) catch continue) |name| {
            const p = try std.fs.path.join(gpa, &.{ out, name });
            const st = sys.stat(p) catch continue;
            if (st.isReg() and st.mode & 0o111 != 0 and std.fs.path.extension(name).len == 0 and std.mem.indexOfScalar(u8, name, '-') != null)
                try binaries.append(gpa, p);
        }
    }
    std.mem.sort([]const u8, binaries.items, {}, sys.lessThan);
    var objects: usize = 0;
    var unresolved: usize = 0;
    var line_info: usize = 0;
    const lldb = sys.which(gpa, env, "lldb") != null;
    for (binaries.items) |binary| {
        // The test harness's `main` has a source line only when the
        // binary's own code carries debug info a debugger can reach.
        if (lldb) {
            const name = sys.basename(binary);
            const stem = name[0 .. std.mem.indexOfScalar(u8, name, '-') orelse name.len];
            const command = try std.fmt.allocPrint(gpa, "breakpoint set -n {s}::main", .{stem});
            const where = try std.fmt.allocPrint(gpa, " at {s}.rs:", .{stem});
            if (sys.run(gpa, &.{ "lldb", "--batch", "-o", command, binary }, .{ .cwd = workspace })) |out| {
                if (std.mem.indexOf(u8, out.stdout, where) != null) line_info += 1;
            } else |_| {}
        }
        const out = sys.run(gpa, &.{ "dsymutil", "--dump-debug-map", binary }, .{ .cwd = workspace }) catch continue;
        var lines = std.mem.splitScalar(u8, out.stdout, '\n');
        while (lines.next()) |line| {
            const at = std.mem.indexOf(u8, line, "filename:") orelse continue;
            objects += 1;
            const raw = std.mem.trim(u8, std.mem.trim(u8, line[at + "filename:".len ..], " \t"), "'");
            const p = raw[0 .. std.mem.indexOfScalar(u8, raw, '(') orelse raw.len];
            const full = if (std.fs.path.isAbsolute(p)) p else try std.fs.path.join(gpa, &.{ workspace, p });
            if (!sys.exists(full)) unresolved += 1;
        }
    }
    try json.put(gpa, &v, "available", .{ .bool = true });
    try json.put(gpa, &v, "binaries", json.int(binaries.items.len));
    try json.put(gpa, &v, "objects", json.int(objects));
    try json.put(gpa, &v, "unresolved", json.int(unresolved));
    if (lldb) try json.put(gpa, &v, "line_info_binaries", json.int(line_info));
    return v;
}

fn spaceValue(gpa: Allocator, roots: []const []const u8) !Value {
    const s = try clone.space(gpa, roots);
    var v = json.object();
    try json.put(gpa, &v, "files", json.int(s.files));
    try json.put(gpa, &v, "logical_bytes", json.int(s.logical_bytes));
    try json.put(gpa, &v, "allocated_bytes", json.int(s.allocated_bytes));
    try json.put(gpa, &v, "physical_bytes", json.int(s.physical_bytes));
    try json.put(gpa, &v, "private_sizes_known", .{ .bool = s.private_sizes_known });
    return v;
}

fn incremental(gpa: Allocator, target: []const u8) !Value {
    const root = try std.fs.path.join(gpa, &.{ target, "debug", "incremental" });
    var v = json.object();
    var bytes: u64 = 0;
    var sessions: usize = 0;
    if (sys.isDir(root)) {
        bytes = (try clone.space(gpa, &.{root})).logical_bytes;
        for (try sys.listDir(gpa, root)) |crate| {
            const d = try std.fs.path.join(gpa, &.{ root, crate });
            for (sys.listDir(gpa, d) catch continue) |s| {
                if (std.mem.startsWith(u8, s, "s-") and sys.isDir(try std.fs.path.join(gpa, &.{ d, s }))) sessions += 1;
            }
        }
    }
    try json.put(gpa, &v, "bytes", json.int(bytes));
    try json.put(gpa, &v, "sessions", json.int(sessions));
    return v;
}

fn storage(gpa: Allocator, wt1: []const u8, wt2: []const u8, store: ?[]const u8) !Value {
    const t1 = try std.fs.path.join(gpa, &.{ wt1, "target" });
    const t2 = try std.fs.path.join(gpa, &.{ wt2, "target" });
    var v = json.object();
    try json.put(gpa, &v, "checkout1_target", try spaceValue(gpa, &.{t1}));
    try json.put(gpa, &v, "checkout2_target", try spaceValue(gpa, &.{t2}));
    if (store) |s| {
        try json.put(gpa, &v, "store", try spaceValue(gpa, &.{s}));
        // One clone-aware total for everything this variant keeps on disk.
        try json.put(gpa, &v, "union", try spaceValue(gpa, &.{ t1, t2, s }));
    } else try json.put(gpa, &v, "union", try spaceValue(gpa, &.{ t1, t2 }));
    return v;
}

/// `detached_cpu_s` gets the CPU of stores that outlived their wrapper:
/// they are not descendants the launcher waited for, so its rusage misses them.
fn cacheEvents(gpa: Allocator, store: ?[]const u8, detached_cpu_s: *f64) !Value {
    var v = json.object();
    const s = store orelse return v;
    const log = try std.fs.path.join(gpa, &.{ s, "log", "events.jsonl" });
    const text = sys.readFile(gpa, log) catch return v;
    var lines = std.mem.splitScalar(u8, text, '\n');
    while (lines.next()) |line| {
        if (line.len == 0) continue;
        const e = try json.parse(gpa, line);
        const key = try std.fmt.allocPrint(gpa, "{s}:{s}", .{ json.getStr(e, "result") orelse "None", json.getStr(e, "reason") orelse "None" });
        try json.put(gpa, &v, key, json.int((json.getInt(v, key) orelse 0) + 1));
        if (json.get(e, "detached") != null) detached_cpu_s.* += (json.getNum(e, "store_cpu_ms") orelse 0) / 1000;
    }
    try sys.rename(log, try std.fmt.allocPrint(gpa, "{s}/log/events.{d}.jsonl", .{ s, sys.nowNs() }));
    return v;
}

const Summary = struct { passed: u64 = 0, failed: u64 = 0, binaries: usize = 0 };

/// libtest "test result: ok. N passed; N failed; ..." lines.
fn testSummaries(text: []const u8) Summary {
    var s: Summary = .{};
    var lines = std.mem.splitScalar(u8, text, '\n');
    const head = "test result: ok. ";
    while (lines.next()) |line| {
        const at = std.mem.indexOf(u8, line, head) orelse continue;
        var nums: [5]u64 = undefined;
        var rest = line[at + head.len ..];
        const labels = [_][]const u8{ " passed; ", " failed; ", " ignored; ", " measured; ", " filtered out;" };
        const ok = for (labels, 0..) |label, i| {
            const end = std.mem.indexOf(u8, rest, label) orelse break false;
            nums[i] = std.fmt.parseInt(u64, rest[0..end], 10) catch break false;
            rest = rest[end + label.len ..];
        } else true;
        if (!ok) continue;
        s.passed += nums[0];
        s.failed += nums[1];
        s.binaries += 1;
    }
    return s;
}

const Config = struct {
    self_exe: []const u8,
    store_tool: []const u8,
    native_wrapper: []const u8,
    python_wrapper: ?[]const u8,
    forge_home: ?[]const u8,
    cargo: []const u8,
    members: std.StringHashMapUnmanaged(void),
    tests: []const []const u8,
    timeout: u64,
};

fn runVariant(gpa: Allocator, cfg: Config, variant: []const u8, repeat: usize, base: []const u8, base_env: sys.Env) !Value {
    if (try freeBytes(gpa, base) < MIN_FREE) return failure(gpa, "less than 3 GB free on the scratch volume; stopping before the next variant", .{});
    const run = try std.fmt.allocPrint(gpa, "{s}/r{d}-{s}", .{ base, repeat, variant });
    try sys.mkdir(run, 0o755);
    const logs = try std.fs.path.join(gpa, &.{ run, "logs" });
    try sys.mkdir(logs, 0o755);
    const wt1 = try std.fs.path.join(gpa, &.{ run, "checkout1" });
    const wt2 = try std.fs.path.join(gpa, &.{ run, "checkout2" });
    const workspace = try std.fs.path.join(gpa, &.{ base, "workspace" });
    for ([_][]const u8{ wt1, wt2 }) |wt| _ = try runChecked(gpa, &.{ "cp", "-pR", workspace, wt }, .{});
    var store: ?[]const u8 = null;
    var env = try base_env.clone(gpa);
    var tool = cfg.cargo;
    const forge = std.mem.eql(u8, variant, "forge");
    if (forge) {
        // Forge keeps its store in FORGE_HOME: give every run a fresh one.
        const home = try std.fs.path.join(gpa, &.{ run, "forge-home" });
        try sys.mkdir(home, 0o755);
        for (try sys.sortedListDir(gpa, cfg.forge_home.?)) |name| {
            if (std.mem.eql(u8, name, "store") or std.mem.eql(u8, name, "cache")) continue;
            _ = try runChecked(gpa, &.{ "cp", "-pR", try std.fs.path.join(gpa, &.{ cfg.forge_home.?, name }), home }, .{});
        }
        store = try std.fs.path.join(gpa, &.{ home, "store" });
        tool = try std.fs.path.join(gpa, &.{ home, "bin", "forge" });
        try env.put(gpa, "FORGE_HOME", home);
        try env.put(gpa, "FORGE_CARGO", cfg.cargo);
        env.remove("CARGO_INCREMENTAL");
    } else if (!std.mem.eql(u8, variant, "stock")) {
        store = try std.fs.path.join(gpa, &.{ run, "store" });
        try sys.mkdir(store.?, 0o700);
        const wrapper = if (std.mem.eql(u8, variant, "slim-py")) cfg.python_wrapper.? else cfg.native_wrapper;
        try env.put(gpa, "RUSTC_WRAPPER", wrapper);
        try env.put(gpa, "CARGO_SLIM_STORE", store.?);
        if (std.mem.eql(u8, variant, "slim-copy")) try env.put(gpa, "CARGO_SLIM_MATERIALIZE", "copy");
        if (std.mem.eql(u8, variant, "slim-reloc")) try env.put(gpa, "CARGO_SLIM_RELOCATE", "1");
    }
    var build: std.ArrayList([]const u8) = .empty;
    try build.appendSlice(gpa, &.{ tool, "test", "--offline", "--locked", "-p", "tokio", "--features", "full", "--config", "profile.test.debug=2", "--timings" });
    for (cfg.tests) |t| try build.appendSlice(gpa, &.{ "--test", t });
    const edit_path = try std.fs.path.join(gpa, &.{ wt1, EDIT_FILE });
    const original = try sys.readFile(gpa, edit_path);
    var phases = json.array(gpa);
    for (PHASES) |phase| {
        const second = std.mem.eql(u8, phase, "second-worktree");
        const cwd = if (second) wt2 else wt1;
        if (std.mem.eql(u8, phase, "edit")) try writeFile(edit_path, try checkedEdit(gpa, original));
        if (std.mem.eql(u8, phase, "revert")) try writeFile(edit_path, original);
        var command = try build.clone(gpa);
        try command.append(gpa, "--no-run");
        var result = try phaseValue(gpa, try runPhase(gpa, cfg.self_exe, command.items, cwd, env, logs, phase, cfg.timeout));
        const timing_dir = try std.fs.path.join(gpa, &.{ cwd, "target", "cargo-timings" });
        var reports: std.ArrayList([]const u8) = .empty;
        for (sys.sortedListDir(gpa, timing_dir) catch &.{}) |name| {
            if (std.mem.startsWith(u8, name, "cargo-timing-") and std.mem.endsWith(u8, name, ".html")) try reports.append(gpa, name);
        }
        if (reports.items.len > 0) {
            const html = try sys.readFile(gpa, try std.fs.path.join(gpa, &.{ timing_dir, reports.items[reports.items.len - 1] }));
            const units = try timing.cargoUnits(gpa, html);
            const path = try timing.criticalPath(gpa, units);
            try json.put(gpa, &result, "cargo_units", json.int(units.len));
            var total: f64 = 0;
            var names = json.array(gpa);
            for (path) |u| {
                total += json.getNum(u, "duration") orelse 0;
                try json.push(&names, json.str(try std.mem.concat(gpa, u8, &.{ json.getStr(u, "name") orelse "", json.getStr(u, "target") orelse "" })));
            }
            try json.put(gpa, &result, "critical_path_s", json.float(round3(total)));
            try json.put(gpa, &result, "critical_path", names);
        }
        // Timing reports are measurement output, not build artifacts.
        if (sys.isDir(timing_dir)) try sys.rename(timing_dir, try std.fmt.allocPrint(gpa, "{s}/{s}-timings", .{ logs, phase }));
        try json.put(gpa, &result, "phase", json.str(phase));
        var detached_cpu_s: f64 = 0;
        try json.put(gpa, &result, "cache_events", try cacheEvents(gpa, if (forge) null else store, &detached_cpu_s));
        try json.put(gpa, &result, "cpu_s", json.float(round3((json.getNum(result, "cpu_s") orelse 0) + detached_cpu_s)));
        try json.put(gpa, &result, "storage", try storage(gpa, wt1, wt2, store));
        var inc = json.object();
        try json.put(gpa, &inc, "checkout1", try incremental(gpa, try std.fs.path.join(gpa, &.{ wt1, "target" })));
        try json.put(gpa, &inc, "checkout2", try incremental(gpa, try std.fs.path.join(gpa, &.{ wt2, "target" })));
        try json.put(gpa, &result, "incremental", inc);
        try json.put(gpa, &result, "dependency_manifest", json.str(try gpa.dupe(u8, &try dependencyManifest(gpa, try std.fs.path.join(gpa, &.{ cwd, "target" }), cfg.members))));
        try json.push(&phases, result);
    }
    const test_run = try phaseValue(gpa, try runPhase(gpa, cfg.self_exe, build.items, wt2, env, logs, "tests", cfg.timeout));
    const summary = testSummaries(try sys.readFile(gpa, try std.fs.path.join(gpa, &.{ logs, "tests.out" })));
    if (summary.failed > 0 or summary.binaries != cfg.tests.len) return failure(gpa, "tests failed in {s}: {d} binaries, {d} failed", .{ variant, summary.binaries, summary.failed });
    var correctness = json.object();
    try json.put(gpa, &correctness, "tests_passed", json.int(summary.passed));
    try json.put(gpa, &correctness, "test_binaries", json.int(summary.binaries));
    try json.put(gpa, &correctness, "debug_map", try debugMap(gpa, env, wt2));
    const m1 = try dependencyManifest(gpa, try std.fs.path.join(gpa, &.{ wt1, "target" }), cfg.members);
    const m2 = try dependencyManifest(gpa, try std.fs.path.join(gpa, &.{ wt2, "target" }), cfg.members);
    try json.put(gpa, &correctness, "checkouts_identical_dependencies", .{ .bool = std.mem.eql(u8, &m1, &m2) });
    if (forge) {
        const out = try sys.run(gpa, &.{ tool, "store", "verify" }, .{ .env = env, .cwd = wt2 });
        try json.put(gpa, &correctness, "store_verify_ok", .{ .bool = out.code == 0 });
    } else if (store) |s| {
        const out = try sys.run(gpa, &.{ cfg.store_tool, "--store", s, "verify" }, .{});
        const verdict = json.parse(gpa, out.stdout) catch Value.null;
        try json.put(gpa, &correctness, "store_verify_ok", .{ .bool = json.truthy(json.get(verdict, "ok")) });
    }
    var report = json.object();
    try json.put(gpa, &report, "variant", json.str(variant));
    try json.put(gpa, &report, "repeat", json.int(repeat));
    try json.put(gpa, &report, "phases", phases);
    try json.put(gpa, &report, "test_run", test_run);
    try json.put(gpa, &report, "correctness", correctness);
    // Own scratch for this variant only: remove it before the next one.
    try sys.removeTree(gpa, run);
    return report;
}

fn writeFile(p: []const u8, data: []const u8) !void {
    var buf: sys.Path = undefined;
    const fd = c.open(try sys.z(p, &buf), .{ .ACCMODE = .WRONLY, .TRUNC = true });
    if (fd < 0) return sys.fail();
    defer sys.close(fd);
    try sys.writeAll(fd, data);
}

fn freeBytes(gpa: Allocator, p: []const u8) !u64 {
    const out = try runChecked(gpa, &.{ "df", "-Pk", p }, .{});
    var lines = std.mem.splitScalar(u8, out, '\n');
    _ = lines.next();
    const line = lines.next() orelse return 0;
    var cols = std.mem.tokenizeAny(u8, line, " \t");
    var i: usize = 0;
    while (cols.next()) |col| : (i += 1) if (i == 3) return (std.fmt.parseInt(u64, col, 10) catch 0) * 1024;
    return 0;
}

// ------------------------------------------------------------------ summary

fn median(values: []f64) f64 {
    std.mem.sort(f64, values, {}, std.sort.asc(f64));
    const n = values.len;
    if (n % 2 == 1) return values[n / 2];
    return (values[n / 2 - 1] + values[n / 2]) / 2;
}

fn spread(gpa: Allocator, values: []f64) !Value {
    var v = json.object();
    var lo = values[0];
    var hi = values[0];
    for (values) |x| {
        lo = @min(lo, x);
        hi = @max(hi, x);
    }
    try json.put(gpa, &v, "median", json.float(median(values)));
    try json.put(gpa, &v, "min", json.float(lo));
    try json.put(gpa, &v, "max", json.float(hi));
    try json.put(gpa, &v, "n", json.int(values.len));
    return v;
}

fn phaseOf(run: Value, phase: []const u8) Value {
    for (json.get(run, "phases").?.array.items) |p| if (std.mem.eql(u8, json.getStr(p, "phase").?, phase)) return p;
    unreachable;
}

fn dig(v: Value, keys: []const []const u8) ?Value {
    var cur = v;
    for (keys) |k| cur = json.get(cur, k) orelse return null;
    return cur;
}

fn summarize(gpa: Allocator, raw: []const Value) !Value {
    var summary = json.object();
    var names: std.StringArrayHashMapUnmanaged(void) = .empty;
    for (raw) |r| try names.put(gpa, json.getStr(r, "variant").?, {});
    const metrics = [_]struct { name: []const u8, keys: []const []const u8, scale: f64 }{
        .{ .name = "wall_s", .keys = &.{"wall_s"}, .scale = 1 },
        .{ .name = "cpu_s", .keys = &.{"cpu_s"}, .scale = 1 },
        .{ .name = "max_process_rss_mb", .keys = &.{"max_process_rss_bytes"}, .scale = 1e6 },
        .{ .name = "peak_group_rss_mb", .keys = &.{"peak_group_rss_bytes"}, .scale = 1e6 },
        .{ .name = "critical_path_s", .keys = &.{"critical_path_s"}, .scale = 1 },
        .{ .name = "checkout1_target_logical_mb", .keys = &.{ "storage", "checkout1_target", "logical_bytes" }, .scale = 1e6 },
        .{ .name = "checkout2_target_logical_mb", .keys = &.{ "storage", "checkout2_target", "logical_bytes" }, .scale = 1e6 },
        .{ .name = "store_logical_mb", .keys = &.{ "storage", "store", "logical_bytes" }, .scale = 1e6 },
        .{ .name = "union_logical_mb", .keys = &.{ "storage", "union", "logical_bytes" }, .scale = 1e6 },
        .{ .name = "union_allocated_mb", .keys = &.{ "storage", "union", "allocated_bytes" }, .scale = 1e6 },
        .{ .name = "union_physical_mb", .keys = &.{ "storage", "union", "physical_bytes" }, .scale = 1e6 },
        .{ .name = "incremental_checkout1_mb", .keys = &.{ "incremental", "checkout1", "bytes" }, .scale = 1e6 },
    };
    const sorted_names = try gpa.dupe([]const u8, names.keys());
    std.mem.sort([]const u8, sorted_names, {}, sys.lessThan);
    for (sorted_names) |variant| {
        var runs: std.ArrayList(Value) = .empty;
        for (raw) |r| if (std.mem.eql(u8, json.getStr(r, "variant").?, variant)) try runs.append(gpa, r);
        var per_phase = json.object();
        for (PHASES) |phase| {
            var entry = json.object();
            for (metrics) |m| {
                const values = try gpa.alloc(f64, runs.items.len);
                for (runs.items, 0..) |r, i| values[i] = (if (dig(phaseOf(r, phase), m.keys)) |x| json.asNum(x) orelse 0 else 0) / m.scale;
                try json.put(gpa, &entry, m.name, try spread(gpa, values));
            }
            try json.put(gpa, &entry, "cache_events", json.get(phaseOf(runs.items[runs.items.len - 1], phase), "cache_events").?);
            var manifests: std.StringArrayHashMapUnmanaged(void) = .empty;
            for (runs.items) |r| try manifests.put(gpa, json.getStr(phaseOf(r, phase), "dependency_manifest").?, {});
            const ms = try gpa.dupe([]const u8, manifests.keys());
            std.mem.sort([]const u8, ms, {}, sys.lessThan);
            try json.put(gpa, &entry, "dependency_manifests", try json.strArray(gpa, ms));
            try json.put(gpa, &per_phase, phase, entry);
        }
        var v = json.object();
        try json.put(gpa, &v, "phases", per_phase);
        var passed: std.AutoArrayHashMapUnmanaged(i64, void) = .empty;
        var corr = json.array(gpa);
        for (runs.items) |r| {
            try passed.put(gpa, json.getInt(json.get(r, "correctness").?, "tests_passed").?, {});
            try json.push(&corr, json.get(r, "correctness").?);
        }
        const ps = try gpa.dupe(i64, passed.keys());
        std.mem.sort(i64, ps, {}, std.sort.asc(i64));
        var pv = json.array(gpa);
        for (ps) |p| try json.push(&pv, json.int(p));
        try json.put(gpa, &v, "tests_passed", pv);
        try json.put(gpa, &v, "correctness", corr);
        try json.put(gpa, &summary, variant, v);
    }
    var same = json.object();
    for (PHASES) |phase| {
        var set: std.StringArrayHashMapUnmanaged(void) = .empty;
        for (raw) |r| try set.put(gpa, json.getStr(phaseOf(r, phase), "dependency_manifest").?, {});
        try json.put(gpa, &same, phase, .{ .bool = set.count() == 1 });
    }
    try json.put(gpa, &summary, "dependency_outputs_identical_across_variants", same);
    return summary;
}

fn environment(gpa: Allocator, cfg: Config, rustc: []const u8, base: []const u8, jobs: u32, repo: []const u8) !Value {
    var v = json.object();
    var uts: c.utsname = undefined;
    _ = c.uname(&uts);
    const sysname = std.mem.sliceTo(&uts.sysname, 0);
    const release = std.mem.sliceTo(&uts.release, 0);
    const machine = std.mem.sliceTo(&uts.machine, 0);
    try json.put(gpa, &v, "platform", json.str(try std.fmt.allocPrint(gpa, "{s}-{s}-{s}", .{ sysname, release, machine })));
    try json.put(gpa, &v, "machine", json.str(try gpa.dupe(u8, machine)));
    try json.put(gpa, &v, "harness", json.str("cargo-slim-bench (Zig)"));
    try json.put(gpa, &v, "cpu", json.optStr(output(gpa, &.{ "sysctl", "-n", "machdep.cpu.brand_string" })));
    try json.put(gpa, &v, "ncpu", json.int(std.Thread.getCpuCount() catch 0));
    try json.put(gpa, &v, "memory_bytes", json.optStr(output(gpa, &.{ "sysctl", "-n", "hw.memsize" })));
    try json.put(gpa, &v, "cargo", json.optStr(output(gpa, &.{ cfg.cargo, "--version" })));
    try json.put(gpa, &v, "rustc", json.optStr(output(gpa, &.{ rustc, "-vV" })));
    try json.put(gpa, &v, "tokio_revision", json.str(REVISION));
    try json.put(gpa, &v, "lock_sha256", json.str(LOCK_SHA256));
    try json.put(gpa, &v, "harness_commit", json.optStr(output(gpa, &.{ "git", "-C", repo, "rev-parse", "HEAD" })));
    const dirty = output(gpa, &.{ "git", "-C", repo, "status", "--porcelain", "--", "scripts", "zig" }) orelse "";
    try json.put(gpa, &v, "harness_dirty", .{ .bool = dirty.len > 0 });
    try json.put(gpa, &v, "jobs", json.int(jobs));
    try json.put(gpa, &v, "load_avg_start", try loadValue(gpa));
    try json.put(gpa, &v, "scratch_free_bytes", json.int(try freeBytes(gpa, base)));
    try json.put(gpa, &v, "profile", json.str("test, debug=2, incremental on (Cargo default for workspace members)"));
    return v;
}

fn loadValue(gpa: Allocator) !Value {
    var arr = json.array(gpa);
    for (sys.loadavg()) |x| try json.push(&arr, json.float(x));
    return arr;
}

// ------------------------------------------------------------------ run

const Args = struct {
    source_repo: ?[]const u8 = null,
    lockfile: ?[]const u8 = null,
    registry: ?[]const u8 = null,
    toolchain: ?[]const u8 = null,
    repeats: u32 = 3,
    jobs: u32 = 8,
    variants: []const u8 = DEFAULT_VARIANTS,
    tests: []const u8 = DEFAULT_TESTS,
    scratch: ?[]const u8 = null,
    timeout: u64 = 1800,
    output: ?[]const u8 = null,
    python_wrapper: ?[]const u8 = null,
    forge_home: ?[]const u8 = null,
};

fn parseArgs(gpa: Allocator, argv: []const []const u8) !Args {
    var a: Args = .{};
    var i: usize = 0;
    while (i < argv.len) : (i += 1) {
        const arg = argv[i];
        const eq = std.mem.indexOfScalar(u8, arg, '=');
        const name = if (eq) |e| arg[0..e] else arg;
        const value = if (eq) |e| arg[e + 1 ..] else blk: {
            i += 1;
            if (i == argv.len) return failure(gpa, "argument {s}: expected one argument", .{name});
            break :blk argv[i];
        };
        if (std.mem.eql(u8, name, "--source-repo")) a.source_repo = value else if (std.mem.eql(u8, name, "--lockfile")) a.lockfile = value else if (std.mem.eql(u8, name, "--registry")) a.registry = value else if (std.mem.eql(u8, name, "--toolchain")) a.toolchain = value else if (std.mem.eql(u8, name, "--repeats")) a.repeats = std.fmt.parseInt(u32, value, 10) catch 0 else if (std.mem.eql(u8, name, "--jobs")) a.jobs = std.fmt.parseInt(u32, value, 10) catch 0 else if (std.mem.eql(u8, name, "--variants")) a.variants = value else if (std.mem.eql(u8, name, "--tests")) a.tests = value else if (std.mem.eql(u8, name, "--scratch")) a.scratch = value else if (std.mem.eql(u8, name, "--timeout")) a.timeout = std.fmt.parseInt(u64, value, 10) catch 0 else if (std.mem.eql(u8, name, "--output")) a.output = value else if (std.mem.eql(u8, name, "--python-wrapper")) a.python_wrapper = value else if (std.mem.eql(u8, name, "--forge-home")) a.forge_home = value else return failure(gpa, "unrecognized arguments: {s}", .{arg});
    }
    if (a.source_repo == null or a.registry == null or a.toolchain == null or a.output == null)
        return failure(gpa, "--source-repo, --registry, --toolchain and --output are required", .{});
    if (a.repeats < 1 or a.repeats > 20 or a.jobs < 1 or a.timeout < 1) return failure(gpa, "repeats out of range 1..20, or jobs/timeout not positive", .{});
    return a;
}

fn split(gpa: Allocator, s: []const u8) ![]const []const u8 {
    var out: std.ArrayList([]const u8) = .empty;
    var it = std.mem.splitScalar(u8, s, ',');
    while (it.next()) |p| try out.append(gpa, p);
    return out.items;
}

fn abs(gpa: Allocator, p: []const u8) ![]const u8 {
    return sys.realpath(gpa, p) catch failure(gpa, "not found: {s}", .{p});
}

fn runBench(gpa: Allocator, argv: []const []const u8) !u8 {
    const a = try parseArgs(gpa, argv);
    const variants = try split(gpa, a.variants);
    for (variants) |v| {
        for (VARIANTS) |k| {
            if (std.mem.eql(u8, k, v)) break;
        } else return failure(gpa, "unknown variant {s}", .{v});
        if (std.mem.eql(u8, v, "slim-py") and a.python_wrapper == null) return failure(gpa, "slim-py needs --python-wrapper scripts/slim_rustc.py", .{});
        if (std.mem.eql(u8, v, "forge") and a.forge_home == null) return failure(gpa, "forge needs --forge-home DIR (a Forge install after `forge setup`)", .{});
    }
    const tests = try split(gpa, a.tests);
    const self_exe = try sys.selfExe(gpa);
    const bin = sys.dirname(self_exe);
    const repo = sys.dirname(sys.dirname(sys.dirname(bin))); // zig/zig-out/bin -> repository
    const lockfile = a.lockfile orelse try std.fs.path.join(gpa, &.{ repo, "fixtures", "tokio-0dfdc6ac", "Cargo.lock" });
    // The report must be a new file: never overwrite an earlier result.
    const out_fd = try sys.createExcl(a.output.?, 0o644);
    defer sys.close(out_fd);
    const scratch = a.scratch orelse "/tmp";
    const base = try sys.realpath(gpa, try makeTemp(gpa, scratch));
    defer sys.removeTree(gpa, base) catch {};
    const tc = try installedToolchain(gpa, a.toolchain.?, base);
    try prepare(gpa, try abs(gpa, a.source_repo.?), try abs(gpa, lockfile), try abs(gpa, a.registry.?), base, 4_000_000_000);
    const env = try cleanEnvironment(gpa, try std.fs.path.join(gpa, &.{ base, "cargo-home" }), tc[1], a.jobs);
    const cfg = Config{
        .self_exe = self_exe,
        .store_tool = try std.fs.path.join(gpa, &.{ bin, "cargo-slim-store" }),
        .native_wrapper = try std.fs.path.join(gpa, &.{ bin, "cargo-slim-rustc" }),
        .python_wrapper = if (a.python_wrapper) |p| try abs(gpa, p) else null,
        .forge_home = if (a.forge_home) |p| try abs(gpa, p) else null,
        .cargo = tc[0],
        .members = try workspaceMembers(gpa, try std.fs.path.join(gpa, &.{ base, "workspace" }), tc[0], env),
        .tests = tests,
        .timeout = a.timeout,
    };
    var info = try environment(gpa, cfg, tc[1], base, a.jobs, repo);
    var raw = json.array(gpa);
    for (0..a.repeats) |repeat| {
        for (0..variants.len) |k| {
            const variant = if (repeat % 2 == 0) variants[k] else variants[variants.len - 1 - k];
            const result = try runVariant(gpa, cfg, variant, repeat, base, env);
            try json.push(&raw, result);
            var line: std.ArrayList(u8) = .empty;
            try line.print(gpa, "repeat {d} {s}:", .{ repeat, variant });
            for (json.get(result, "phases").?.array.items, 0..) |p, j| {
                try line.print(gpa, "{s} {s} {d}s", .{ if (j == 0) "" else ",", json.getStr(p, "phase").?, json.getNum(p, "wall_s").? });
            }
            note(gpa, "{s}", .{line.items});
        }
    }
    try json.put(gpa, &info, "load_avg_end", try loadValue(gpa));
    var report = json.object();
    try json.put(gpa, &report, "environment", info);
    try json.put(gpa, &report, "variants", try json.strArray(gpa, variants));
    try json.put(gpa, &report, "phases", try json.strArray(gpa, &PHASES));
    try json.put(gpa, &report, "tests", try json.strArray(gpa, tests));
    try json.put(gpa, &report, "summary", try summarize(gpa, raw.array.items));
    try json.put(gpa, &report, "raw", raw);
    try sys.writeAll(out_fd, try json.pretty(gpa, report, 1));
    try sys.writeAll(out_fd, "\n");
    return 0;
}

extern "c" fn mkdtemp(template: [*:0]u8) ?[*:0]u8;

/// A new private scratch directory below `parent`.
fn makeTemp(gpa: Allocator, parent: []const u8) ![]const u8 {
    const template = try std.fmt.allocPrintSentinel(gpa, "{s}/cargo-slim-bench-cache-XXXXXX", .{parent}, 0);
    const r = mkdtemp(template.ptr) orelse return sys.fail();
    return std.mem.span(r);
}

// ------------------------------------------------------------------ report

fn fmtStat(gpa: Allocator, stat: Value, digits: u8) ![]const u8 {
    const m = json.getNum(stat, "median") orelse 0;
    const lo = json.getNum(stat, "min") orelse 0;
    const hi = json.getNum(stat, "max") orelse 0;
    if (digits == 0) return std.fmt.allocPrint(gpa, "{s} ({s}–{s})", .{ try json.fixed(gpa, m, 0), try json.fixed(gpa, lo, 0), try json.fixed(gpa, hi, 0) });
    return std.fmt.allocPrint(gpa, "{s} ({s}–{s})", .{ try json.fixed(gpa, m, 2), try json.fixed(gpa, lo, 2), try json.fixed(gpa, hi, 2) });
}

fn pyTuple(gpa: Allocator, v: ?Value) ![]const u8 {
    var out: std.ArrayList(u8) = .empty;
    try out.append(gpa, '(');
    if (v) |arr| if (arr == .array) for (arr.array.items, 0..) |x, i| {
        if (i > 0) try out.appendSlice(gpa, ", ");
        const r = @round((json.asNum(x) orelse 0) * 100) / 100;
        try out.appendSlice(gpa, try json.canonical(gpa, json.float(r)));
    };
    try out.append(gpa, ')');
    return out.items;
}

/// Markdown tables from a benchmark JSON report (either implementation).
fn render(gpa: Allocator, report: Value) ![]const u8 {
    const env = json.get(report, "environment").?;
    const summary = json.get(report, "summary").?;
    var variants: std.ArrayList([]const u8) = .empty;
    for (json.get(report, "variants").?.array.items) |v| if (json.get(summary, v.string) != null) try variants.append(gpa, v.string);
    var out: std.ArrayList(u8) = .empty;
    const raw_count = json.get(report, "raw").?.array.items.len;
    const rustc_text = json.getStr(env, "rustc") orelse "";
    var rustc_lines = std.mem.splitScalar(u8, rustc_text, '\n');
    var tests: std.ArrayList(u8) = .empty;
    for (json.get(report, "tests").?.array.items, 0..) |t, i| try tests.print(gpa, "{s}{s}", .{ if (i == 0) "" else ", ", t.string });
    const commit = json.getStr(env, "harness_commit") orelse "";
    try out.print(gpa, "Host: {s}, {d} CPUs, {s}; jobs={d}; load {s} → {s}.\n", .{
        json.getStr(env, "cpu") orelse "?", json.getInt(env, "ncpu") orelse 0, json.getStr(env, "platform") orelse "?",
        json.getInt(env, "jobs") orelse 0, try pyTuple(gpa, json.get(env, "load_avg_start")), try pyTuple(gpa, json.get(env, "load_avg_end")),
    });
    try out.print(gpa, "Toolchain: {s}; {s}. Tokio {s}, lock {s}, tests {s}.\n", .{
        json.getStr(env, "cargo") orelse "?", rustc_lines.first(), first(json.getStr(env, "tokio_revision") orelse "", 12),
        first(json.getStr(env, "lock_sha256") orelse "", 12), tests.items,
    });
    try out.print(gpa, "Harness commit {s}{s}; {d} repeats, order alternated. Medians (min–max).\n\n", .{
        commit[0..@min(12, commit.len)], if (json.truthy(json.get(env, "harness_dirty"))) " (dirty)" else "", raw_count / @max(variants.items.len, 1),
    });
    try out.appendSlice(gpa, "### Time, CPU, memory\n\n| Phase | Variant | Wall s | CPU s | Critical path s | Max process RSS MB | Peak group RSS MB |\n|---|---|---|---|---|---|---|\n");
    const phases = json.get(report, "phases").?.array.items;
    for (phases) |ph| for (variants.items) |variant| {
        const p = dig(summary, &.{ variant, "phases", ph.string }).?;
        try out.print(gpa, "| {s} | {s} | {s} | {s} | {s} | {s} | {s} |\n", .{
            ph.string,                                                    variant,
            try fmtStat(gpa, json.get(p, "wall_s").?, 2),                 try fmtStat(gpa, json.get(p, "cpu_s").?, 2),
            try fmtStat(gpa, json.get(p, "critical_path_s").?, 2),        try fmtStat(gpa, json.get(p, "max_process_rss_mb").?, 0),
            try fmtStat(gpa, json.get(p, "peak_group_rss_mb").?, 0),
        });
    };
    try out.appendSlice(gpa, "\n### Storage after each phase (MB, decimal)\n\n| Phase | Variant | Checkout 1 target logical | Checkout 2 target logical | Store logical | All: logical | All: per-file allocated | All: clone-aware physical | Incremental (checkout 1) |\n|---|---|---|---|---|---|---|---|---|\n");
    for (phases) |ph| for (variants.items) |variant| {
        const p = dig(summary, &.{ variant, "phases", ph.string }).?;
        try out.print(gpa, "| {s} | {s}", .{ ph.string, variant });
        for ([_][]const u8{ "checkout1_target_logical_mb", "checkout2_target_logical_mb", "store_logical_mb", "union_logical_mb", "union_allocated_mb", "union_physical_mb", "incremental_checkout1_mb" }) |k| {
            try out.print(gpa, " | {s}", .{try json.fixed(gpa, json.getNum(json.get(p, k).?, "median") orelse 0, 1)});
        }
        try out.appendSlice(gpa, " |\n");
    };
    try out.appendSlice(gpa, "\n### Cache events (last repeat)\n\n| Phase | Variant | Events |\n|---|---|---|\n");
    for (phases) |ph| for (variants.items) |variant| {
        const events = dig(summary, &.{ variant, "phases", ph.string, "cache_events" }) orelse continue;
        if (events != .object or events.object.count() == 0) continue;
        try out.print(gpa, "| {s} | {s} | ", .{ ph.string, variant });
        for (events.object.keys(), 0..) |k, i| try out.print(gpa, "{s}{s} {d}", .{ if (i == 0) "" else ", ", k, json.getInt(events, k) orelse 0 });
        try out.appendSlice(gpa, " |\n");
    };
    try out.appendSlice(gpa, "\n### Correctness\n\nDependency outputs identical across all variants and repeats: ");
    const same = json.get(summary, "dependency_outputs_identical_across_variants").?;
    for (same.object.keys(), 0..) |k, i| try out.print(gpa, "{s}{s} {s}", .{ if (i == 0) "" else ", ", k, if (json.truthy(json.get(same, k))) "yes" else "NO" });
    try out.appendSlice(gpa, ".\n");
    for (variants.items) |variant| {
        const s = json.get(summary, variant).?;
        try out.print(gpa, "- {s}: tests passed {s}", .{ variant, try json.spaced(gpa, json.get(s, "tests_passed").?) });
        var maps: std.StringArrayHashMapUnmanaged(void) = .empty;
        var identical: std.StringArrayHashMapUnmanaged(void) = .empty;
        var verified: std.StringArrayHashMapUnmanaged(void) = .empty;
        for (json.get(s, "correctness").?.array.items) |cv| {
            // Python prints sorted({json.dumps(...)}): a list of quoted strings.
            try maps.put(gpa, try std.fmt.allocPrint(gpa, "'{s}'", .{try json.spaced(gpa, json.get(cv, "debug_map").?)}), {});
            try identical.put(gpa, if (json.truthy(json.get(cv, "checkouts_identical_dependencies"))) "True" else "False", {});
            if (json.get(cv, "store_verify_ok")) |ok| try verified.put(gpa, if (json.truthy(ok)) "True" else "False", {});
        }
        try out.print(gpa, "; checkouts identical {s}; debug map {s}", .{ try listText(gpa, identical), try listText(gpa, maps) });
        if (verified.count() > 0) try out.print(gpa, "; store verify {s}", .{try listText(gpa, verified)});
        try out.appendSlice(gpa, "\n");
    }
    return out.items;
}

fn first(s: []const u8, n: usize) []const u8 {
    return s[0..@min(n, s.len)];
}

fn listText(gpa: Allocator, set: std.StringArrayHashMapUnmanaged(void)) ![]const u8 {
    const keys = try gpa.dupe([]const u8, set.keys());
    std.mem.sort([]const u8, keys, {}, sys.lessThan);
    var out: std.ArrayList(u8) = .empty;
    try out.append(gpa, '[');
    for (keys, 0..) |k, i| try out.print(gpa, "{s}{s}", .{ if (i == 0) "" else ", ", k });
    try out.append(gpa, ']');
    return out.items;
}

// ------------------------------------------------------------------ main

fn mainArgs(gpa: Allocator, args: []const []const u8) !u8 {
    if (args.len == 0 or std.mem.eql(u8, args[0], "-h") or std.mem.eql(u8, args[0], "--help")) {
        try sys.writeAll(if (args.len == 0) 2 else 1, USAGE);
        return if (args.len == 0) 2 else 0;
    }
    if (std.mem.eql(u8, args[0], "__launch") and args.len >= 3) return launch(gpa, args[1], args[2..]);
    if (std.mem.eql(u8, args[0], "run")) return runBench(gpa, args[1..]);
    if (std.mem.eql(u8, args[0], "report") and args.len == 2) {
        const report = try json.parse(gpa, try sys.readFile(gpa, args[1]));
        try sys.writeAll(1, try render(gpa, report));
        return 0;
    }
    try sys.writeAll(2, USAGE);
    return 2;
}

pub fn main(init: std.process.Init.Minimal) u8 {
    var arena_state = std.heap.ArenaAllocator.init(std.heap.c_allocator);
    const gpa = arena_state.allocator();
    var list: std.ArrayList([]const u8) = .empty;
    var it = std.process.Args.Iterator.init(init.args);
    _ = it.skip();
    while (it.next()) |arg| list.append(gpa, arg) catch return 70;
    return mainArgs(gpa, list.items) catch |err| {
        const text = if (err == error.Bench) message else @errorName(err);
        sys.writeAll(2, std.fmt.allocPrint(gpa, "cargo-slim-bench: error: {s}\n", .{text}) catch "error\n") catch {};
        return 1;
    };
}

test "libtest summaries" {
    const s = testSummaries("x\ntest result: ok. 12 passed; 0 failed; 1 ignored; 0 measured; 0 filtered out; finished in 0.1s\n" ++
        "test result: ok. 3 passed; 0 failed; 0 ignored; 0 measured; 2 filtered out; finished\n");
    try std.testing.expectEqual(@as(u64, 15), s.passed);
    try std.testing.expectEqual(@as(usize, 2), s.binaries);
}

test "component-wise path order" {
    try std.testing.expect(pathLess({}, "ab/x", "ab-c/x"));
    try std.testing.expect(!pathLess({}, "ab-c/x", "ab/x"));
}
