//! `cargo-slim-store report`: where the disk space of the named projects and
//! of the unit store goes, and which stored units save time.
//!
//! Reads only. It looks at the projects it is given and nowhere else, starts
//! no build (`cargo metadata --no-deps` only reads manifests and config) and
//! reports what it cannot know as unknown (JSON null), never as zero.
const std = @import("std");
const slim = @import("slim");
const tool = @import("store_tool.zig");
const sys = slim.sys;
const json = slim.json;
const cache = slim.cache;
const clone = slim.clone;
const Allocator = std.mem.Allocator;
const Value = json.Value;

const REPORT_SCHEMA = 1;
/// Units listed in the text report; the JSON one lists all.
const TOP_UNITS = 10;

// ------------------------------------------------------------------ units

/// One stored entry with what the event log says about its use.
pub const Unit = struct {
    path: []const u8,
    value: Value,
    name: []const u8,
    created: ?f64,
    hits: u64 = 0,
    last_hit: ?f64 = null,
    restore_ms: f64 = 0,
    /// Compiler time measured when the unit was stored.
    rebuild_ms: ?f64,
    logical_bytes: u64,

    pub fn lastUsed(u: Unit) ?f64 {
        const hit = u.last_hit orelse return u.created;
        return @max(hit, u.created orelse hit);
    }

    /// Compiler time its hits avoided, less the time they took.
    fn savedMs(u: Unit) ?f64 {
        if (u.hits == 0) return 0;
        return @as(f64, @floatFromInt(u.hits)) * (u.rebuild_ms orelse return null) - u.restore_ms;
    }
};

/// C objects have one variant per key, which their events leave out.
fn unitKey(gpa: Allocator, l1: []const u8, variant: ?[]const u8) ![]const u8 {
    return std.fmt.allocPrint(gpa, "{s}/{s}", .{ l1[0..@min(16, l1.len)], variant orelse "cc" });
}

/// Every readable entry, in path order, with its hits from `events`.
pub fn units(gpa: Allocator, entries: []const tool.Entry, events: []const Value) ![]Unit {
    var found: std.ArrayList(Unit) = .empty;
    var index: std.StringHashMapUnmanaged(usize) = .empty;
    for (entries) |entry| {
        const v = entry.value orelse continue;
        const native = json.get(v, "compile_ms") != null;
        const name = if (native)
            try std.fmt.allocPrint(gpa, "cc {s}", .{json.getStr(v, "source") orelse "?"})
        else
            try std.mem.concat(gpa, u8, &.{ json.getStr(v, "crate") orelse "?", json.getStr(v, "extra") orelse "" });
        var logical: u64 = 0;
        if (json.get(v, "outputs")) |outs| if (outs == .array) for (outs.array.items) |o| {
            logical += @intCast(@max(0, json.getInt(o, "size") orelse 0));
        };
        try index.put(gpa, try unitKey(gpa, json.getStr(v, "l1") orelse "", if (native) null else std.fs.path.stem(entry.path)), found.items.len);
        try found.append(gpa, .{
            .path = entry.path,
            .value = v,
            .name = name,
            .created = json.getNum(v, "created"),
            .rebuild_ms = json.getNum(v, "rustc_ms") orelse json.getNum(v, "compile_ms"),
            .logical_bytes = logical,
        });
    }
    for (events) |e| {
        const result = json.getStr(e, "result") orelse continue;
        const key = if (std.mem.eql(u8, result, "hit"))
            try unitKey(gpa, json.getStr(e, "l1") orelse continue, json.getStr(e, "variant") orelse continue)
        else if (std.mem.eql(u8, result, "cc-hit"))
            try unitKey(gpa, json.getStr(e, "key") orelse continue, null)
        else
            continue;
        const u = &found.items[index.get(key) orelse continue];
        u.hits += 1;
        u.restore_ms += json.getNum(e, "wall_ms") orelse 0;
        if (json.getNum(e, "ts")) |ts| u.last_hit = @max(ts, u.last_hit orelse ts);
    }
    return found.items;
}

// ------------------------------------------------------------------ events

const Counts = struct {
    hits: u64 = 0,
    misses: u64 = 0,
    /// Compiled by rustc without a lookup: units the cache does not take.
    uncached: u64 = 0,
    last: ?f64 = null,
    restore_ms: f64 = 0,
    compile_ms: f64 = 0,
    /// Null once a hit's original compile time is not on record any more.
    avoided_ms: ?f64 = 0,

    fn add(c: *Counts, e: Value, rebuild: ?f64) void {
        const result = json.getStr(e, "result") orelse return;
        if (std.mem.eql(u8, result, "hit") or std.mem.eql(u8, result, "cc-hit")) {
            c.hits += 1;
            c.restore_ms += json.getNum(e, "wall_ms") orelse 0;
            c.avoided_ms = if (c.avoided_ms) |ms| (if (rebuild) |r| ms + r else null) else null;
        } else {
            if (std.mem.eql(u8, result, "miss") or std.mem.eql(u8, result, "cc-miss")) c.misses += 1 else c.uncached += 1;
            c.compile_ms += json.getNum(e, "rustc_ms") orelse json.getNum(e, "compile_ms") orelse 0;
        }
        if (json.getNum(e, "ts")) |ts| c.last = @max(ts, c.last orelse ts);
    }

    fn value(c: Counts, gpa: Allocator) !Value {
        var out = json.object();
        try json.put(gpa, &out, "hits", json.int(c.hits));
        try json.put(gpa, &out, "misses", json.int(c.misses));
        try json.put(gpa, &out, "uncached", json.int(c.uncached));
        try json.put(gpa, &out, "last_used", optFloat(c.last));
        try json.put(gpa, &out, "restore_ms", json.float(round1(c.restore_ms)));
        try json.put(gpa, &out, "compile_ms", json.float(round1(c.compile_ms)));
        try json.put(gpa, &out, "rebuild_ms_avoided", optFloat(if (c.avoided_ms) |ms| round1(ms) else null));
        return out;
    }
};

pub fn optFloat(x: ?f64) Value {
    return if (x) |v| json.float(v) else .null;
}

pub fn optInt(x: ?u64) Value {
    return if (x) |v| json.int(v) else .null;
}

fn round1(x: f64) f64 {
    return @round(x * 10) / 10;
}

// ------------------------------------------------------------------ directories

fn below(path: []const u8, root: []const u8) bool {
    return std.mem.eql(u8, path, root) or std.mem.eql(u8, root, "/") or
        (std.mem.startsWith(u8, path, root) and path.len > root.len and path[root.len] == '/');
}

/// Why `path` is not to be measured, or null. `project` is resolved already.
fn refusal(gpa: Allocator, path: []const u8, project: []const u8, home: []const u8) !?[]const u8 {
    const info = sys.lstat(path) catch |err| return if (err == error.NotFound) "absent" else "unreadable";
    if (info.isLink()) return "symlink: not followed";
    if (!info.isDir()) return "not a directory";
    const real = sys.realpath(gpa, path) catch return "unreadable";
    if (below(path, project) and !std.mem.eql(u8, real, path)) return "reached through a symlink: not followed";
    // A misconfigured target directory must not turn into a scan of the
    // sources or of everything the user has.
    if (below(project, real)) return "contains the project itself";
    if (home.len > 0 and below(home, real)) return "contains the home directory";
    return null;
}

fn usageFields(gpa: Allocator, out: *Value, usage: ?clone.Usage) !void {
    const u = usage orelse {
        for ([_][]const u8{ "files", "logical_bytes", "allocated_bytes", "physical_bytes", "freed_min_bytes", "freed_max_bytes", "last_modified", "symlinks_skipped", "mounts_skipped", "unreadable" }) |name|
            try json.put(gpa, out, name, .null);
        return;
    };
    try json.put(gpa, out, "files", json.int(u.files));
    try json.put(gpa, out, "logical_bytes", json.int(u.logical_bytes));
    try json.put(gpa, out, "allocated_bytes", json.int(u.allocated_bytes));
    try json.put(gpa, out, "physical_bytes", optInt(u.physical()));
    try json.put(gpa, out, "freed_min_bytes", optInt(u.freedAtLeast()));
    try json.put(gpa, out, "freed_max_bytes", json.int(u.physical() orelse u.allocated_bytes));
    try json.put(gpa, out, "last_modified", optFloat(if (u.latest_ns) |t| @round(@as(f64, @floatFromInt(t)) / 1e6) / 1e3 else null));
    try json.put(gpa, out, "symlinks_skipped", json.int(u.symlinks_skipped));
    try json.put(gpa, out, "mounts_skipped", json.int(u.mounts_skipped));
    try json.put(gpa, out, "unreadable", json.int(u.unreadable));
}

const Scan = struct {
    gpa: Allocator,
    home: []const u8,
    /// Resolved directories measured so far, for the total.
    roots: std.ArrayList([]const u8) = .empty,

    fn directory(s: *Scan, path: []const u8, project: []const u8) !Value {
        const gpa = s.gpa;
        var out = json.object();
        try json.put(gpa, &out, "path", json.str(path));
        try json.put(gpa, &out, "outside_project", .{ .bool = !below(path, project) });
        const reason = try refusal(gpa, path, project, s.home);
        try json.put(gpa, &out, "not_measured", json.optStr(reason));
        if (reason != null) {
            try usageFields(gpa, &out, null);
            return out;
        }
        try usageFields(gpa, &out, try s.measure(try sys.realpath(gpa, path)));
        return out;
    }

    fn measure(s: *Scan, real: []const u8) !clone.Usage {
        try s.roots.append(s.gpa, real);
        var usage: clone.Usage = .{};
        try usage.addTree(s.gpa, real);
        return usage;
    }

    /// All measured directories together. One inside another, or named by two
    /// projects, is walked once: a second walk would count its hard links as
    /// names of their own.
    fn total(s: *Scan) !clone.Usage {
        var usage: clone.Usage = .{};
        for (s.roots.items, 0..) |root, i| {
            const covered = for (s.roots.items, 0..) |other, j| {
                if (i != j and below(root, other) and (!std.mem.eql(u8, root, other) or j < i)) break true;
            } else false;
            if (!covered) try usage.addTree(s.gpa, root);
        }
        return usage;
    }
};

// ------------------------------------------------------------------ projects

const Dirs = struct { target: []const u8, build: []const u8 };

/// Where Cargo, run in `root`, would put its output: config files, CARGO_*
/// variables and path templates are Cargo's to interpret.
fn cargoDirs(gpa: Allocator, root: []const u8, why: *[]const u8) !?Dirs {
    if (!sys.isFile(try std.fs.path.join(gpa, &.{ root, "Cargo.toml" }))) {
        why.* = "no Cargo.toml";
        return null;
    }
    var env = try sys.Env.fromProcess(gpa);
    // A report must not install the toolchain a project pins.
    try env.put(gpa, "RUSTUP_AUTO_INSTALL", "0");
    const out = sys.run(gpa, &.{ "cargo", "metadata", "--no-deps", "--offline", "--format-version", "1" }, .{ .env = env, .cwd = root }) catch {
        why.* = "cargo metadata could not be started";
        return null;
    };
    if (out.code != 0) {
        const said = std.mem.trim(u8, out.stderr, " \t\r\n");
        why.* = try std.fmt.allocPrint(gpa, "cargo metadata failed: {s}", .{if (said.len == 0) "cargo not found" else said[0 .. std.mem.indexOfScalar(u8, said, '\n') orelse said.len]});
        return null;
    }
    const meta = json.parse(gpa, out.stdout) catch .null;
    const target = json.getStr(meta, "target_directory") orelse {
        why.* = "cargo metadata names no target directory";
        return null;
    };
    // Cargo without a separate build directory does not mention one.
    return .{
        .target = try std.fs.path.resolve(gpa, &.{target}),
        .build = try std.fs.path.resolve(gpa, &.{json.getStr(meta, "build_directory") orelse target}),
    };
}

fn projectReport(scan: *Scan, arg: []const u8, secret: ?[32]u8, events: []const Value, rebuilds: Rebuilds) !Value {
    const gpa = scan.gpa;
    var out = json.object();
    for ([_][]const u8{ "error", "target_dir", "build_dir", "cache" }) |name| try json.put(gpa, &out, name, .null);
    const root = sys.realpath(gpa, arg) catch {
        try json.put(gpa, &out, "path", json.str(arg));
        try json.put(gpa, &out, "error", json.str("no such directory"));
        return out;
    };
    try json.put(gpa, &out, "path", json.str(root));
    var why: []const u8 = "";
    const dirs = try cargoDirs(gpa, root, &why) orelse {
        try json.put(gpa, &out, "error", json.str(why));
        return out;
    };
    try json.put(gpa, &out, "target_dir", try scan.directory(dirs.target, root));
    const separate = !std.mem.eql(u8, dirs.target, dirs.build);
    if (separate) try json.put(gpa, &out, "build_dir", try scan.directory(dirs.build, root));
    if (secret) |s| {
        var counts: Counts = .{};
        const tags = [_][]const u8{ try cache.buildTag(gpa, s, dirs.target), try cache.buildTag(gpa, s, dirs.build) };
        for (events) |e| {
            const tag = json.getStr(e, "build") orelse continue;
            if (std.mem.eql(u8, tag, tags[0]) or std.mem.eql(u8, tag, tags[1])) counts.add(e, rebuilds.of(gpa, e));
        }
        // No event says nothing: the log may be older than the build tags.
        if (counts.last != null) {
            var use = try counts.value(gpa);
            // A unit passed to rustc unkeyed, and a C object, name no project.
            try json.put(gpa, &use, "uncached", .null);
            try json.put(gpa, &out, "cache", use);
        }
    }
    return out;
}

/// Original compile time of the unit a hit restored, while it is stored.
const Rebuilds = struct {
    index: std.StringHashMapUnmanaged(?f64) = .empty,

    fn init(gpa: Allocator, stored: []const Unit) !Rebuilds {
        var r: Rebuilds = .{};
        for (stored) |u| {
            const native = json.get(u.value, "compile_ms") != null;
            try r.index.put(gpa, try unitKey(gpa, json.getStr(u.value, "l1") orelse "", if (native) null else std.fs.path.stem(u.path)), u.rebuild_ms);
        }
        return r;
    }

    fn of(r: Rebuilds, gpa: Allocator, e: Value) ?f64 {
        const key = if (json.getStr(e, "l1")) |l1|
            unitKey(gpa, l1, json.getStr(e, "variant") orelse return null) catch return null
        else
            unitKey(gpa, json.getStr(e, "key") orelse return null, null) catch return null;
        return r.index.get(key) orelse null;
    }
};

// ------------------------------------------------------------------ report

fn moreSaved(_: void, a: Unit, b: Unit) bool {
    const x = a.savedMs() orelse -std.math.inf(f64);
    const y = b.savedMs() orelse -std.math.inf(f64);
    if (x != y) return x > y;
    return std.mem.order(u8, a.path, b.path) == .lt;
}

pub fn run(gpa: Allocator, store_root: []const u8, projects: []const []const u8) !Value {
    const env = try sys.Env.fromProcess(gpa);
    const home = if (env.get("HOME")) |h| sys.realpath(gpa, h) catch h else "";
    var scan = Scan{ .gpa = gpa, .home = home };
    var store = json.object();
    try json.put(gpa, &store, "path", json.str(store_root));
    for ([_][]const u8{ "error", "entries", "events", "unattributed_events" }) |name| try json.put(gpa, &store, name, .null);
    try json.put(gpa, &store, "units", json.array(gpa));
    var events: []const Value = &.{};
    var rebuilds: Rebuilds = .{};
    var secret: ?[32]u8 = null;
    if (cache.Store.inspect(gpa, store_root)) |opened| {
        const ctx = tool.Ctx{ .gpa = gpa, .store = opened };
        events = try tool.readEvents(ctx, null);
        const entries = try tool.iterEntries(ctx);
        const stored = try units(gpa, entries, events);
        rebuilds = try .init(gpa, stored);
        // `secret` would make one where none is: without it nothing was logged.
        if (sys.exists(try opened.path(&.{"secret"}))) secret = opened.secret() catch null;
        try usageFields(gpa, &store, try scan.measure(try sys.realpath(gpa, store_root)));
        try json.put(gpa, &store, "entries", json.int(entries.len));
        var counts: Counts = .{};
        var untagged: u64 = 0;
        for (events) |e| {
            counts.add(e, rebuilds.of(gpa, e));
            if (json.getStr(e, "build") == null) untagged += 1;
        }
        try json.put(gpa, &store, "events", if (counts.last == null) .null else try counts.value(gpa));
        try json.put(gpa, &store, "unattributed_events", json.int(untagged));
        std.mem.sort(Unit, stored, {}, moreSaved);
        var listed = json.array(gpa);
        for (stored) |u| {
            var item = json.object();
            try json.put(gpa, &item, "unit", json.str(u.name));
            try json.put(gpa, &item, "file", json.str(ctx.rel(u.path)));
            try json.put(gpa, &item, "logical_bytes", json.int(u.logical_bytes));
            try json.put(gpa, &item, "created", optFloat(u.created));
            try json.put(gpa, &item, "hits", json.int(u.hits));
            try json.put(gpa, &item, "last_used", optFloat(u.lastUsed()));
            try json.put(gpa, &item, "rebuild_ms", optFloat(u.rebuild_ms));
            try json.put(gpa, &item, "restore_ms_mean", optFloat(if (u.hits > 0) round1(u.restore_ms / @as(f64, @floatFromInt(u.hits))) else null));
            try json.put(gpa, &item, "saved_ms", optFloat(if (u.savedMs()) |ms| round1(ms) else null));
            try json.push(&listed, item);
        }
        try json.put(gpa, &store, "units", listed);
    } else |err| {
        if (err != error.Ineligible) return err;
        try json.put(gpa, &store, "error", json.str(cache.why));
        try usageFields(gpa, &store, null);
    }
    var list = json.array(gpa);
    for (projects) |p| try json.push(&list, try projectReport(&scan, p, secret, events, rebuilds));
    var total = json.object();
    try usageFields(gpa, &total, try scan.total());
    var out = json.object();
    try json.put(gpa, &out, "schema", json.int(REPORT_SCHEMA));
    try json.put(gpa, &out, "projects", list);
    try json.put(gpa, &out, "store", store);
    try json.put(gpa, &out, "total", total);
    return out;
}

// ------------------------------------------------------------------ text

pub fn size(gpa: Allocator, bytes: ?i64) Allocator.Error![]const u8 {
    const b = bytes orelse return "unknown";
    const x: f64 = @floatFromInt(b);
    if (x < 1e3) return std.fmt.allocPrint(gpa, "{d} B", .{b});
    if (x < 1e6) return std.fmt.allocPrint(gpa, "{d:.1} kB", .{x / 1e3});
    if (x < 1e9) return std.fmt.allocPrint(gpa, "{d:.1} MB", .{x / 1e6});
    return std.fmt.allocPrint(gpa, "{d:.2} GB", .{x / 1e9});
}

pub fn duration(gpa: Allocator, ms: ?f64) Allocator.Error![]const u8 {
    const x = ms orelse return "unknown";
    if (@abs(x) < 1000) return std.fmt.allocPrint(gpa, "{d:.0} ms", .{x});
    return std.fmt.allocPrint(gpa, "{d:.1} s", .{x / 1000});
}

pub fn moment(gpa: Allocator, ts: ?f64) Allocator.Error![]const u8 {
    const t = ts orelse return "unknown";
    if (t < 0 or t > 4e11) return "unknown";
    const secs = std.time.epoch.EpochSeconds{ .secs = @intFromFloat(t) };
    const year = secs.getEpochDay().calculateYearDay();
    const month = year.calculateMonthDay();
    const day = secs.getDaySeconds();
    return std.fmt.allocPrint(gpa, "{d}-{d:0>2}-{d:0>2} {d:0>2}:{d:0>2} UTC", .{ year.year, month.month.numeric(), month.day_index + 1, day.getHoursIntoDay(), day.getMinutesIntoHour() });
}

/// What deleting something frees: a range wherever clones hide the answer.
pub fn freed(gpa: Allocator, least: ?i64, most: ?i64) Allocator.Error![]const u8 {
    const high = most orelse return "unknown";
    const low = least orelse return std.fmt.allocPrint(gpa, "at most {s}", .{try size(gpa, high)});
    if (low == high) return size(gpa, high);
    return std.fmt.allocPrint(gpa, "{s} to {s}", .{ try size(gpa, low), try size(gpa, high) });
}

const Text = struct {
    gpa: Allocator,
    out: std.ArrayList(u8) = .empty,

    fn line(t: *Text, comptime fmt: []const u8, args: anytype) !void {
        try t.out.appendSlice(t.gpa, try std.fmt.allocPrint(t.gpa, fmt ++ "\n", args));
    }

    fn disk(t: *Text, label: []const u8, v: Value) !void {
        if (json.getStr(v, "not_measured")) |why| return t.line("  {s:<8}{s}: {s}", .{ label, json.getStr(v, "path") orelse "", why });
        const gpa = t.gpa;
        if (json.getStr(v, "path")) |p| try t.line("  {s:<8}{s}{s}", .{ label, p, if (json.truthy(json.get(v, "outside_project"))) " (outside the project)" else "" });
        try t.line("          {s} on disk, {s} logical, {d} files; deleting it frees {s}", .{
            try size(gpa, json.getInt(v, "physical_bytes") orelse json.getInt(v, "allocated_bytes")),
            try size(gpa, json.getInt(v, "logical_bytes")),
            json.getInt(v, "files") orelse 0,
            try freed(gpa, json.getInt(v, "freed_min_bytes"), json.getInt(v, "freed_max_bytes")),
        });
        if (json.getNum(v, "last_modified")) |m| try t.line("          last changed {s}", .{try moment(gpa, m)});
        const skipped = [_]struct { []const u8, []const u8 }{ .{ "unreadable", "could not be read" }, .{ "mounts_skipped", "on another volume, not followed" } };
        for (skipped) |s| if ((json.getInt(v, s[0]) orelse 0) > 0) try t.line("          {d} {s}", .{ json.getInt(v, s[0]).?, s[1] });
    }

    fn counts(t: *Text, v: Value) !void {
        const gpa = t.gpa;
        const uncached = if (json.getInt(v, "uncached")) |n| try std.fmt.allocPrint(gpa, ", {d} not cacheable", .{n}) else "";
        try t.line("  cache   {d} hits, {d} misses{s}; last used {s}", .{ json.getInt(v, "hits").?, json.getInt(v, "misses").?, uncached, try moment(gpa, json.getNum(v, "last_used")) });
        try t.line("          hits took {s} in place of {s} of rustc; rustc ran {s}", .{ try duration(gpa, json.getNum(v, "restore_ms")), try duration(gpa, json.getNum(v, "rebuild_ms_avoided")), try duration(gpa, json.getNum(v, "compile_ms")) });
    }
};

pub fn text(gpa: Allocator, report: Value) ![]const u8 {
    var t = Text{ .gpa = gpa };
    for (json.get(report, "projects").?.array.items) |p| {
        try t.line("Project {s}", .{json.getStr(p, "path").?});
        if (json.getStr(p, "error")) |why| {
            try t.line("  not measured: {s}\n", .{why});
            continue;
        }
        try t.disk("target", json.get(p, "target_dir").?);
        const build = json.get(p, "build_dir").?;
        if (build == .null) try t.line("  build   same as target", .{}) else try t.disk("build", build);
        const c = json.get(p, "cache").?;
        if (c == .null) try t.line("  cache   no recorded use", .{}) else try t.counts(c);
        try t.line("", .{});
    }
    const store = json.get(report, "store").?;
    try t.line("Store {s}", .{json.getStr(store, "path").?});
    if (json.getStr(store, "error")) |why| {
        try t.line("  not measured: {s}", .{why});
    } else {
        var own = json.object();
        for (store.object.keys()) |k| if (!std.mem.eql(u8, k, "path")) try json.put(gpa, &own, k, json.get(store, k).?);
        try t.disk("", own);
        const events = json.get(store, "events").?;
        if (events == .null) try t.line("  cache   no recorded use", .{}) else try t.counts(events);
        const listed = json.get(store, "units").?.array.items;
        const used = listed.len > 0 and (json.getInt(listed[0], "hits") orelse 0) > 0;
        try t.line("  units   {d} stored{s}", .{ listed.len, if (used) "; most time saved:" else "" });
        for (listed[0..@min(TOP_UNITS, listed.len)]) |u| {
            if ((json.getInt(u, "hits") orelse 0) == 0) break;
            try t.line("          {s:>8} saved by {d} hits, {s} logical, last used {s}: {s}", .{
                try duration(gpa, json.getNum(u, "saved_ms")),  json.getInt(u, "hits").?,
                try size(gpa, json.getInt(u, "logical_bytes")), try moment(gpa, json.getNum(u, "last_used")),
                json.getStr(u, "unit").?,
            });
        }
    }
    const total = json.get(report, "total").?;
    try t.line("\nTogether {s} on disk, shared blocks and directories counted once", .{try size(gpa, json.getInt(total, "physical_bytes") orelse json.getInt(total, "allocated_bytes"))});
    return t.out.items;
}

test "a directory above the project or the home is refused" {
    try std.testing.expect(below("/a/b", "/a") and below("/a", "/a") and below("/a", "/"));
    try std.testing.expect(!below("/ab", "/a"));
    var arena = std.heap.ArenaAllocator.init(std.testing.allocator);
    defer arena.deinit();
    const a = arena.allocator();
    try std.testing.expectEqualStrings("contains the project itself", (try refusal(a, "/usr", "/usr/lib", "/nowhere")).?);
    try std.testing.expectEqualStrings("contains the home directory", (try refusal(a, "/usr", "/opt/x", "/usr/lib")).?);
    try std.testing.expectEqualStrings("absent", (try refusal(a, "/usr/nothing-here", "/opt/x", "")).?);
}

test "unknown sizes and times are said to be unknown" {
    var arena = std.heap.ArenaAllocator.init(std.testing.allocator);
    defer arena.deinit();
    const a = arena.allocator();
    try std.testing.expectEqualStrings("unknown", try size(a, null));
    try std.testing.expectEqualStrings("at most 1.5 MB", try freed(a, null, 1_500_000));
    try std.testing.expectEqualStrings("0 B to 1.5 MB", try freed(a, 0, 1_500_000));
    try std.testing.expectEqualStrings("2026-12-15 00:01 UTC", try moment(a, 1797292860));
}
