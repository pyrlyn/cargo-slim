//! Inspect, verify, explain and (explicitly) prune the Cargo Slim unit store.
//! Port of scripts/slim_store.py; prints the same JSON.
//!
//!   stats    store usage and hit/miss counts from the event log
//!   verify   read-only integrity check; exit status 1 if anything is wrong
//!   explain  why units missed, by key dimension (names only, never values)
//!   timings  per-unit cache timing; critical path from `cargo build --timings`
//!   prune    preview removal of selected entries; nothing changes without --apply
//!   report   space of named projects and of the store, and what the store saved
//!
//! Every command except `prune --apply` only reads. Output is sorted JSON so
//! two runs over the same store compare byte for byte; `report` prints text
//! unless given --json.
const std = @import("std");
const slim = @import("slim");
const sys = slim.sys;
const json = slim.json;
const cache = slim.cache;
const clone = slim.clone;
const timing = slim.timing;
const disk_report = @import("report.zig");
const budget = @import("budget.zig");
const Allocator = std.mem.Allocator;
const Value = json.Value;

const USAGE =
    \\usage: cargo-slim-store [-h] [--store STORE] {stats,explain,timings,verify,prune,du,report} ...
    \\
    \\Inspect, verify, explain and (explicitly) prune the Cargo Slim unit store.
    \\
    \\  stats    [--since T]                 store usage and hit/miss counts from the event log
    \\  verify                               read-only integrity check; exit status 1 if anything is wrong
    \\  explain  [--since T] [--crate NAME]  why units missed, by key dimension (names only, never values)
    \\  timings  [--since T] [--cargo-timings HTML]
    \\                                       per-unit cache timing; critical path from `cargo build --timings`
    \\  prune    [--older-than-days N | --unused-for-days N] [--crate NAME] [--quarantine] [--apply]
    \\                                       preview removal of selected entries; nothing changes without --apply
    \\  prune    --budget SIZE [--quarantine] [--json] [--apply]
    \\                                       preview bringing the store down to SIZE (500MB, 5GB, 2GiB): units
    \\                                       unused for long and cheap to rebuild first
    \\  du       [PATH ...]                  disk use of the store and target directories, counting
    \\                                       copy-on-write clones once (APFS private sizes)
    \\  report   [--json] PROJECT ...        space of the named projects' target and build directories and of
    \\                                       the store, cache use per project and time saved per unit
    \\
;

pub const TMP_STALE_S = 3600;
// Unreferenced blobs younger than this may belong to an insert whose entry
// is not written yet: never collect them.
pub const GRACE_S = 600;

const Exit = error{ Usage, Fatal };
var message: []const u8 = "";

fn fatal(gpa: Allocator, comptime fmt: []const u8, args: anytype) Exit {
    message = std.fmt.allocPrint(gpa, fmt, args) catch "error";
    return error.Fatal;
}

fn usageError(gpa: Allocator, comptime fmt: []const u8, args: anytype) Exit {
    message = std.fmt.allocPrint(gpa, fmt, args) catch "invalid arguments";
    return error.Usage;
}

/// A sum that stays an integer until a float is added (Python's sum()).
const Num = struct {
    int: i64 = 0,
    flt: f64 = 0,
    is_float: bool = false,

    fn add(n: *Num, v: ?Value) void {
        const x = v orelse return;
        switch (x) {
            // A damaged log line can hold any number: saturate, never overflow.
            .integer => |i| n.int +|= i,
            .float => |f| {
                n.is_float = true;
                n.flt += f;
            },
            else => {},
        }
    }

    fn value(n: Num) Value {
        if (n.is_float) return json.float(n.flt + @as(f64, @floatFromInt(n.int)));
        return json.int(n.int);
    }

    /// Python round(x, places): an int stays an int.
    fn rounded(n: Num, places: u32) Value {
        if (!n.is_float) return json.int(n.int);
        return json.float(roundTo(n.flt + @as(f64, @floatFromInt(n.int)), places));
    }
};

fn roundTo(x: f64, places: u32) f64 {
    const scale = std.math.pow(f64, 10, @floatFromInt(places));
    return @round(x * scale) / scale;
}

fn roundValue(v: Value, places: u32) Value {
    return switch (v) {
        .float => |f| json.float(roundTo(f, places)),
        else => v,
    };
}

pub const Ctx = struct {
    gpa: Allocator,
    store: cache.Store,

    pub fn rel(ctx: Ctx, p: []const u8) []const u8 {
        if (std.mem.startsWith(u8, p, ctx.store.root) and p.len > ctx.store.root.len and p[ctx.store.root.len] == '/')
            return p[ctx.store.root.len + 1 ..];
        return p;
    }
};

pub const Entry = struct { path: []const u8, value: ?Value };

/// Entries in sorted path order (sorted(glob("*/*/*.json"))).
pub fn iterEntries(ctx: Ctx) ![]Entry {
    const gpa = ctx.gpa;
    var out: std.ArrayList(Entry) = .empty;
    const base = try ctx.store.path(&.{"entries"});
    const level1 = sys.sortedListDir(gpa, base) catch return out.items;
    for (level1) |a| {
        const d1 = try std.fs.path.join(gpa, &.{ base, a });
        if (!sys.isDir(d1)) continue;
        const level2 = sys.sortedListDir(gpa, d1) catch continue;
        for (level2) |b| {
            const d2 = try std.fs.path.join(gpa, &.{ d1, b });
            if (!sys.isDir(d2)) continue;
            const files = sys.sortedListDir(gpa, d2) catch continue;
            for (files) |f| {
                if (!std.mem.endsWith(u8, f, ".json")) continue;
                const p = try std.fs.path.join(gpa, &.{ d2, f });
                const parsed: ?Value = blk: {
                    const text = sys.readFile(gpa, p) catch break :blk null;
                    const v = json.parse(gpa, text) catch break :blk null;
                    break :blk if (v == .object) v else null;
                };
                try out.append(gpa, .{ .path = p, .value = parsed });
            }
        }
    }
    return out.items;
}

pub fn regularFiles(gpa: Allocator, dir: []const u8) ![]clone.Walker.Item {
    var out: std.ArrayList(clone.Walker.Item) = .empty;
    var w = clone.Walker.init(gpa);
    // Items live in the walker's arena; keep it alive with the caller's arena.
    try w.push(dir);
    while (try w.next()) |item| try out.append(gpa, .{
        .path = try gpa.dupe(u8, item.path),
        .name = try gpa.dupe(u8, item.name),
        .stat = item.stat,
    });
    w.deinit();
    return out.items;
}

pub fn readEvents(ctx: Ctx, since: ?f64) ![]Value {
    const gpa = ctx.gpa;
    var out: std.ArrayList(Value) = .empty;
    const text = sys.readFile(gpa, try ctx.store.path(&.{ "log", "events.jsonl" })) catch return out.items;
    var lines = std.mem.splitScalar(u8, text, '\n');
    while (lines.next()) |line| {
        if (std.mem.trim(u8, line, " \t\r").len == 0) continue;
        const event = json.parse(gpa, line) catch continue;
        if (event != .object) continue;
        if (since) |s| if ((json.getNum(event, "ts") orelse 0) < s) continue;
        try out.append(gpa, event);
    }
    return out.items;
}

/// f"{value}" for a JSON scalar the way Python prints it.
fn pyStr(gpa: Allocator, v: ?Value) ![]const u8 {
    const x = v orelse return "None";
    return switch (x) {
        .null => "None",
        .string => |s| s,
        .bool => |b| if (b) "True" else "False",
        else => json.canonical(gpa, x),
    };
}

const Counter = std.StringArrayHashMapUnmanaged(i64);

fn bump(gpa: Allocator, counter: *Counter, key: []const u8, n: i64) !void {
    const slot = try counter.getOrPut(gpa, key);
    if (!slot.found_existing) slot.value_ptr.* = 0;
    slot.value_ptr.* +|= n;
}

fn counterValue(gpa: Allocator, counter: Counter) Allocator.Error!Value {
    var out = json.object();
    var it = counter.iterator();
    while (it.next()) |kv| try json.put(gpa, &out, kv.key_ptr.*, json.int(kv.value_ptr.*));
    return out;
}

fn spaceValue(gpa: Allocator, s: clone.Space, files: ?usize) !Value {
    var out = json.object();
    try json.put(gpa, &out, "files", json.int(files orelse s.files));
    try json.put(gpa, &out, "logical_bytes", json.int(s.logical_bytes));
    try json.put(gpa, &out, "allocated_bytes", json.int(s.allocated_bytes));
    try json.put(gpa, &out, "physical_bytes", json.int(s.physical_bytes));
    try json.put(gpa, &out, "private_sizes_known", .{ .bool = s.private_sizes_known });
    return out;
}

// ------------------------------------------------------------------ stats

fn stats(ctx: Ctx, since: ?f64) !Value {
    const gpa = ctx.gpa;
    const entries = try iterEntries(ctx);
    const objects_dir = try ctx.store.path(&.{"objects"});
    var objects: usize = 0;
    for (try regularFiles(gpa, objects_dir)) |item| if (item.stat.isReg()) {
        objects += 1;
    };
    const quarantine = try regularFiles(gpa, try ctx.store.path(&.{"quarantine"}));
    const tmp = try regularFiles(gpa, try ctx.store.path(&.{"tmp"}));
    const events = try readEvents(ctx, since);
    var by_result: Counter = .empty;
    var by_reason: Counter = .empty;
    var methods: Counter = .empty;
    var restored = Num{};
    var restore_wall = Num{};
    var saved = Num{};
    for (events) |e| {
        try bump(gpa, &by_result, try pyStr(gpa, json.get(e, "result")), 1);
        try bump(gpa, &by_reason, try std.fmt.allocPrint(gpa, "{s}:{s}", .{ try pyStr(gpa, json.get(e, "result")), try pyStr(gpa, json.get(e, "reason")) }), 1);
        if (json.get(e, "methods")) |m| if (m == .object) {
            var it = m.object.iterator();
            while (it.next()) |kv| {
                const count = json.getInt(m, kv.key_ptr.*) orelse 0;
                if (count > 0) try bump(gpa, &methods, kv.key_ptr.*, count);
            }
        };
        const is_hit = if (json.getStr(e, "result")) |r| std.mem.eql(u8, r, "hit") else false;
        if (!is_hit) continue;
        restored.add(json.get(e, "bytes") orelse json.int(0));
        restore_wall.add(json.get(e, "wall_ms") orelse json.int(0));
        var found: ?Value = null;
        for (entries) |entry| {
            const v = entry.value orelse continue;
            const l1 = json.getStr(v, "l1") orelse continue;
            const want_l1 = json.getStr(e, "l1") orelse continue;
            const want_variant = json.getStr(e, "variant") orelse continue;
            if (std.mem.eql(u8, l1[0..@min(16, l1.len)], want_l1) and std.mem.eql(u8, std.fs.path.stem(entry.path), want_variant)) found = v;
        }
        saved.add(if (found) |v| json.get(v, "rustc_ms") orelse json.int(0) else json.int(0));
    }
    var units: std.StringArrayHashMapUnmanaged(void) = .empty;
    var unreadable: usize = 0;
    var pinned: usize = 0;
    var entries_bytes: u64 = 0;
    for (entries) |entry| {
        entries_bytes += (sys.stat(entry.path) catch continue).size;
        const v = entry.value orelse {
            unreadable += 1;
            continue;
        };
        try units.put(gpa, try std.fmt.allocPrint(gpa, "{s}\x00{s}", .{ json.getStr(v, "crate") orelse "", json.getStr(v, "extra") orelse "" }), {});
        if (json.truthy(json.get(v, "pinned"))) pinned += 1;
    }
    var q_bytes: u64 = 0;
    for (quarantine) |item| q_bytes += item.stat.size;
    var out = json.object();
    try json.put(gpa, &out, "store", json.str(ctx.store.root));
    try json.put(gpa, &out, "entries", json.int(entries.len));
    try json.put(gpa, &out, "unreadable_entries", json.int(unreadable));
    try json.put(gpa, &out, "units", json.int(units.count()));
    try json.put(gpa, &out, "pinned_entries", json.int(pinned));
    try json.put(gpa, &out, "objects", try spaceValue(gpa, try clone.space(gpa, &.{objects_dir}), objects));
    try json.put(gpa, &out, "entries_bytes", json.int(entries_bytes));
    try json.put(gpa, &out, "ident_records", json.int((try regularFiles(gpa, try ctx.store.path(&.{"ident"}))).len));
    var q = json.object();
    try json.put(gpa, &q, "files", json.int(quarantine.len));
    try json.put(gpa, &q, "bytes", json.int(q_bytes));
    try json.put(gpa, &out, "quarantine", q);
    try json.put(gpa, &out, "tmp_leftovers", json.int(tmp.len));
    var ev = json.object();
    try json.put(gpa, &ev, "total", json.int(events.len));
    try json.put(gpa, &ev, "by_result", try counterValue(gpa, by_result));
    try json.put(gpa, &ev, "by_reason", try counterValue(gpa, by_reason));
    try json.put(gpa, &ev, "restored_bytes", restored.value());
    try json.put(gpa, &ev, "restore_wall_ms", restore_wall.rounded(1));
    try json.put(gpa, &ev, "original_rustc_ms_of_hits", saved.rounded(1));
    try json.put(gpa, &ev, "methods", try counterValue(gpa, methods));
    try json.put(gpa, &out, "events", ev);
    try json.put(gpa, &out, "note", json.str("objects.physical_bytes is clone-aware: blocks shared with target outputs count once for the store. Target directories are not included here."));
    return out;
}

// ------------------------------------------------------------------ verify

fn isHex64(s: []const u8) bool {
    if (s.len != 64) return false;
    for (s) |ch| if (!std.ascii.isDigit(ch) and !(ch >= 'a' and ch <= 'f')) return false;
    return true;
}

/// Every entry below dir, directories included, without following links.
fn allPaths(gpa: Allocator, dir: []const u8, out: *std.ArrayList([]const u8)) !void {
    const names = sys.sortedListDir(gpa, dir) catch return;
    for (names) |name| {
        const p = try std.fs.path.join(gpa, &.{ dir, name });
        try out.append(gpa, p);
        const info = sys.lstat(p) catch continue;
        if (info.isDir()) try allPaths(gpa, p, out);
    }
}

fn verify(ctx: Ctx) !Value {
    const gpa = ctx.gpa;
    var problems: std.ArrayList([]const u8) = .empty;
    const root = ctx.store.root;
    const info = try sys.lstat(root);
    if (info.uid != sys.getuid() or info.mode & 0o077 != 0) try problems.append(gpa, "store root is not private to its owner");
    const secret = try ctx.store.path(&.{"secret"});
    if (sys.exists(secret)) {
        const l = try sys.lstat(secret);
        const s = try sys.stat(secret);
        if (l.mode & 0o077 != 0 or s.size != 32) try problems.append(gpa, "secret has wrong permissions or size");
    }
    var known: std.StringHashMapUnmanaged(void) = .empty;
    for (try regularFiles(gpa, try ctx.store.path(&.{"objects"}))) |item| {
        const rel = ctx.rel(item.path);
        if (!item.stat.isReg()) {
            try problems.append(gpa, try std.fmt.allocPrint(gpa, "{s}: not a regular file", .{rel}));
            continue;
        }
        const parent = sys.basename(sys.dirname(item.path));
        if (!isHex64(item.name) or !std.mem.eql(u8, parent, item.name[0..2])) {
            try problems.append(gpa, try std.fmt.allocPrint(gpa, "{s}: unexpected name", .{rel}));
            continue;
        }
        if (item.stat.mode & 0o222 != 0) try problems.append(gpa, try std.fmt.allocPrint(gpa, "{s}: writable blob", .{rel}));
        const digest = try clone.hashFile(item.path, true);
        if (!std.mem.eql(u8, &digest, item.name)) {
            try problems.append(gpa, try std.fmt.allocPrint(gpa, "{s}: content does not match its digest", .{rel}));
        } else try known.put(gpa, item.name, {});
    }
    var referenced: usize = 0;
    for (try iterEntries(ctx)) |entry| {
        const rel = ctx.rel(entry.path);
        const v = entry.value orelse {
            try problems.append(gpa, try std.fmt.allocPrint(gpa, "{s}: unreadable or unknown schema", .{rel}));
            continue;
        };
        const schema = json.get(v, "schema");
        if (schema == null or !json.equal(schema.?, json.int(cache.SCHEMA))) {
            try problems.append(gpa, try std.fmt.allocPrint(gpa, "{s}: unreadable or unknown schema", .{rel}));
            continue;
        }
        const l1 = json.get(v, "l1");
        if (l1 == null or l1.? != .string or !std.mem.eql(u8, l1.?.string, sys.basename(sys.dirname(entry.path))))
            try problems.append(gpa, try std.fmt.allocPrint(gpa, "{s}: key does not match its directory", .{rel}));
        var parts = json.array(gpa);
        try json.push(&parts, json.get(v, "pinned") orelse json.object());
        try json.push(&parts, json.get(v, "inputs") orelse json.array(gpa));
        try json.push(&parts, json.get(v, "env_deps") orelse json.object());
        const variant = try cache.canonicalHash(gpa, parts);
        if (!std.mem.eql(u8, variant[0..32], std.fs.path.stem(entry.path)))
            try problems.append(gpa, try std.fmt.allocPrint(gpa, "{s}: variant does not match its content", .{rel}));
        var digests: std.ArrayList(?Value) = .empty;
        if (json.get(v, "outputs")) |outputs| if (outputs == .array) for (outputs.array.items) |o| {
            try digests.append(gpa, json.get(o, "sha256"));
        };
        for ([_][]const u8{ "stdout", "stderr" }) |name| if (json.truthy(json.get(v, name))) try digests.append(gpa, json.get(v, name));
        for (digests.items) |d| {
            referenced += 1;
            const s: ?[]const u8 = if (d) |x| (if (x == .string) x.string else null) else null;
            if (s == null or !known.contains(s.?)) {
                const shown = try pyStr(gpa, d);
                try problems.append(gpa, try std.fmt.allocPrint(gpa, "{s}: missing or invalid blob {s}", .{ rel, shown[0..@min(16, shown.len)] }));
            }
        }
    }
    for (try regularFiles(gpa, try ctx.store.path(&.{"ident"}))) |item| {
        const content = sys.readFile(gpa, item.path) catch "";
        if (!isHex64(item.name) or !isHex64(std.mem.trim(u8, content, " \t\r\n")))
            try problems.append(gpa, try std.fmt.allocPrint(gpa, "{s}: malformed identity record", .{ctx.rel(item.path)}));
    }
    const now = sys.now();
    for (try regularFiles(gpa, try ctx.store.path(&.{"tmp"}))) |item| {
        if (now - item.stat.mtime() > TMP_STALE_S)
            try problems.append(gpa, try std.fmt.allocPrint(gpa, "{s}: stale temporary file", .{ctx.rel(item.path)}));
    }
    for ([_][]const u8{ "objects", "entries", "ident" }) |dir| {
        var paths: std.ArrayList([]const u8) = .empty;
        try allPaths(gpa, try ctx.store.path(&.{dir}), &paths);
        for (paths.items) |p| {
            const l = sys.lstat(p) catch continue;
            if (l.isLink()) try problems.append(gpa, try std.fmt.allocPrint(gpa, "{s}: symlink in store", .{ctx.rel(p)}));
        }
    }
    std.mem.sort([]const u8, problems.items, {}, sys.lessThan);
    var out = json.object();
    try json.put(gpa, &out, "ok", .{ .bool = problems.items.len == 0 });
    try json.put(gpa, &out, "objects_verified", json.int(known.count()));
    try json.put(gpa, &out, "blob_references", json.int(referenced));
    try json.put(gpa, &out, "problems", try json.strArray(gpa, problems.items));
    return out;
}

// ------------------------------------------------------------------ explain

fn sortedKeys(gpa: Allocator, v: ?Value) ![][]const u8 {
    const x = v orelse return &.{};
    if (x != .object) return &.{};
    const keys = try gpa.dupe([]const u8, x.object.keys());
    std.mem.sort([]const u8, keys, {}, sys.lessThan);
    return keys;
}

fn diffDims(gpa: Allocator, event: Value, entry: Value) !Value {
    const current: Value = if (json.get(event, "dims")) |d| (if (json.truthy(d)) d else json.object()) else json.object();
    const stored = try cache.shortDims(gpa, json.get(entry, "dims") orelse json.object());
    const labels: []const Value = if (json.get(event, "arg_labels")) |l| (if (l == .array) l.array.items else &.{}) else &.{};
    var out = json.object();
    const changedDim = struct {
        fn f(a: ?Value, b: ?Value) bool {
            if (a == null or b == null) return a != null or b != null;
            return !json.equal(a.?, b.?);
        }
    }.f;
    if (changedDim(json.get(current, "toolchain"), json.get(stored, "toolchain"))) try json.put(gpa, &out, "toolchain", json.str("changed"));
    const a: []const Value = if (json.get(current, "args")) |x| (if (x == .array) x.array.items else &.{}) else &.{};
    const b: []const Value = json.get(stored, "args").?.array.items;
    const same_args = a.len == b.len and for (a, b) |p, q| {
        if (!json.equal(p, q)) break false;
    } else true;
    if (!same_args) {
        var changed = json.array(gpa);
        var i: usize = 0;
        while (i < @max(a.len, b.len) and changed.array.items.len < 20) : (i += 1) {
            if (i >= a.len or i >= b.len or !json.equal(a[i], b[i])) {
                var item = json.object();
                try json.put(gpa, &item, "index", json.int(i));
                try json.put(gpa, &item, "option", if (i < labels.len) labels[i] else json.str("?"));
                try json.push(&changed, item);
            }
        }
        try json.put(gpa, &out, "args", changed);
        if (a.len != b.len) {
            var count = json.object();
            try json.put(gpa, &count, "now", json.int(a.len));
            try json.put(gpa, &count, "stored", json.int(b.len));
            try json.put(gpa, &out, "arg_count", count);
        }
    }
    if (changedDim(json.get(current, "cwd"), json.get(stored, "cwd"))) try json.put(gpa, &out, "cwd", json.str("changed"));
    const env_now = json.get(current, "env") orelse json.object();
    const env_then = json.get(stored, "env").?;
    var added: std.ArrayList([]const u8) = .empty;
    var removed: std.ArrayList([]const u8) = .empty;
    var changed_env: std.ArrayList([]const u8) = .empty;
    for (try sortedKeys(gpa, env_now)) |k| {
        if (json.get(env_then, k)) |then| {
            if (!json.equal(json.get(env_now, k).?, then)) try changed_env.append(gpa, k);
        } else try added.append(gpa, k);
    }
    for (try sortedKeys(gpa, env_then)) |k| if (json.get(env_now, k) == null) try removed.append(gpa, k);
    if (added.items.len + removed.items.len + changed_env.items.len > 0) {
        var env = json.object();
        try json.put(gpa, &env, "added", try json.strArray(gpa, added.items));
        try json.put(gpa, &env, "removed", try json.strArray(gpa, removed.items));
        try json.put(gpa, &env, "changed", try json.strArray(gpa, changed_env.items));
        try json.put(gpa, &out, "env", env);
    }
    const ext_now = json.get(current, "externs") orelse json.object();
    const ext_then = json.get(stored, "externs").?;
    var keys: std.StringArrayHashMapUnmanaged(void) = .empty;
    for (try sortedKeys(gpa, ext_now)) |k| try keys.put(gpa, k, {});
    for (try sortedKeys(gpa, ext_then)) |k| try keys.put(gpa, k, {});
    var ext_changed: std.ArrayList([]const u8) = .empty;
    for (keys.keys()) |k| if (changedDim(json.get(ext_now, k), json.get(ext_then, k))) try ext_changed.append(gpa, k);
    std.mem.sort([]const u8, ext_changed.items, {}, sys.lessThan);
    if (ext_changed.items.len > 0) try json.put(gpa, &out, "externs", try json.strArray(gpa, ext_changed.items));
    return out;
}

/// len(json.dumps(v)) with Python's default separators (", " and ": ").
fn dumpsLen(gpa: Allocator, v: Value) !usize {
    const compact = try json.canonical(gpa, v);
    var extra: usize = 0;
    // Count structural separators outside strings: each "," and ":" gains a space.
    var in_string = false;
    var escaped = false;
    for (compact) |ch| {
        if (in_string) {
            if (escaped) escaped = false else if (ch == '\\') escaped = true else if (ch == '"') in_string = false;
        } else if (ch == '"') in_string = true else if (ch == ',' or ch == ':') extra += 1;
    }
    return compact.len + extra;
}

fn explain(ctx: Ctx, crate_filter: ?[]const u8, since: ?f64) !Value {
    const gpa = ctx.gpa;
    var by_unit: std.StringArrayHashMapUnmanaged(std.ArrayList(Value)) = .empty;
    for (try iterEntries(ctx)) |entry| {
        const v = entry.value orelse continue;
        const unit = try std.mem.concat(gpa, u8, &.{ json.getStr(v, "crate") orelse "", json.getStr(v, "extra") orelse "" });
        const slot = try by_unit.getOrPut(gpa, unit);
        if (!slot.found_existing) slot.value_ptr.* = .empty;
        try slot.value_ptr.append(gpa, v);
    }
    var report = json.array(gpa);
    var reasons: Counter = .empty;
    for (try readEvents(ctx, since)) |event| {
        const result = json.getStr(event, "result") orelse continue;
        if (!std.mem.eql(u8, result, "miss") and !std.mem.eql(u8, result, "pass")) continue;
        if (!json.truthy(json.get(event, "crate"))) continue;
        if (crate_filter) |want| if (!std.mem.eql(u8, json.getStr(event, "crate") orelse "", want)) continue;
        var item = json.object();
        try json.put(gpa, &item, "unit", json.get(event, "unit") orelse .null);
        try json.put(gpa, &item, "result", json.str(result));
        try json.put(gpa, &item, "reason", json.get(event, "reason") orelse .null);
        try bump(gpa, &reasons, try pyStr(gpa, json.get(event, "reason")), 1);
        if (std.mem.eql(u8, result, "miss") and json.truthy(json.get(event, "dims"))) {
            const ts = json.getNum(event, "ts") orelse 0;
            const ev_l1 = json.getStr(event, "l1");
            var candidates: std.ArrayList(Value) = .empty;
            if (by_unit.get(json.getStr(event, "unit") orelse "")) |list| for (list.items) |e| {
                const created = json.getNum(e, "created") orelse 0;
                const l1 = json.getStr(e, "l1") orelse "";
                const differs = ev_l1 == null or !std.mem.eql(u8, l1[0..@min(16, l1.len)], ev_l1.?);
                if (created < ts or differs) try candidates.append(gpa, e);
            };
            if (candidates.items.len == 0) {
                try json.put(gpa, &item, "detail", json.str("no earlier entry for this unit: first compile with these inputs"));
            } else {
                var best: ?Value = null;
                var best_len: usize = std.math.maxInt(usize);
                for (candidates.items) |e| {
                    const d = try diffDims(gpa, event, e);
                    const len = try dumpsLen(gpa, d);
                    if (len < best_len) {
                        best_len = len;
                        best = d;
                    }
                }
                var diff = best.?;
                if (diff.object.count() == 0) {
                    diff = json.object();
                    try json.put(gpa, &diff, "key", json.str("same key; see reason (inputs or path)"));
                }
                try json.put(gpa, &item, "closest_entry_differs_in", diff);
            }
        }
        try json.push(&report, item);
    }
    var out = json.object();
    try json.put(gpa, &out, "events", report);
    try json.put(gpa, &out, "reasons", try counterValue(gpa, reasons));
    return out;
}

// ------------------------------------------------------------------ timings

fn timings(ctx: Ctx, html_path: ?[]const u8, since: ?f64) !Value {
    const gpa = ctx.gpa;
    var events: std.ArrayList(Value) = .empty;
    for (try readEvents(ctx, since)) |e| if (json.truthy(json.get(e, "crate"))) try events.append(gpa, e);
    var units: std.ArrayList(Value) = .empty;
    for (events.items) |e| {
        var u = json.object();
        try json.put(gpa, &u, "unit", json.get(e, "unit") orelse .null);
        inline for (.{ "package", "version", "result", "reason", "wall_ms", "rustc_ms" }) |k| try json.put(gpa, &u, k, json.get(e, k) orelse .null);
        try units.append(gpa, u);
    }
    const order = struct {
        fn lt(_: void, x: Value, y: Value) bool {
            const wx = json.getNum(x, "wall_ms") orelse 0;
            const wy = json.getNum(y, "wall_ms") orelse 0;
            if (wx != wy) return wx > wy;
            return std.mem.order(u8, json.getStr(x, "unit") orelse "", json.getStr(y, "unit") orelse "") == .lt;
        }
    }.lt;
    std.mem.sort(Value, units.items, {}, order);
    var report = json.object();
    var arr = json.array(gpa);
    for (units.items) |u| try json.push(&arr, u);
    try json.put(gpa, &report, "wrapper_units", arr);
    if (html_path) |hp| {
        const html = sys.readFile(gpa, hp) catch return fatal(gpa, "cannot read {s}", .{hp});
        const cargo = timing.cargoUnits(gpa, html) catch return fatal(gpa, "no UNIT_DATA in {s}", .{hp});
        var path = json.array(gpa);
        var total = Num{};
        for (try timing.criticalPath(gpa, cargo)) |unit| {
            const name = json.getStr(unit, "name") orelse "";
            const version = json.getStr(unit, "version") orelse "";
            const target = std.mem.trim(u8, json.getStr(unit, "target") orelse "", " \t\r\n");
            var cache_results: std.StringArrayHashMapUnmanaged(void) = .empty;
            if (target.len == 0 or std.mem.eql(u8, target, "lib")) for (events.items) |e| {
                if (std.mem.eql(u8, json.getStr(e, "package") orelse "\x00", name) and std.mem.eql(u8, json.getStr(e, "version") orelse "\x00", version))
                    try cache_results.put(gpa, try std.fmt.allocPrint(gpa, "{s}:{s}", .{ try pyStr(gpa, json.get(e, "result")), try pyStr(gpa, json.get(e, "reason")) }), {});
            };
            const keys = try gpa.dupe([]const u8, cache_results.keys());
            std.mem.sort([]const u8, keys, {}, sys.lessThan);
            var item = json.object();
            try json.put(gpa, &item, "package", json.get(unit, "name") orelse .null);
            try json.put(gpa, &item, "version", json.get(unit, "version") orelse .null);
            try json.put(gpa, &item, "target", json.str(if (target.len == 0) "lib" else target));
            try json.put(gpa, &item, "mode", json.get(unit, "mode") orelse .null);
            try json.put(gpa, &item, "start_s", json.get(unit, "start") orelse .null);
            try json.put(gpa, &item, "duration_s", json.get(unit, "duration") orelse .null);
            try json.put(gpa, &item, "cache", try json.strArray(gpa, keys));
            total.add(json.get(unit, "duration"));
            try json.push(&path, item);
        }
        try json.put(gpa, &report, "critical_path", path);
        try json.put(gpa, &report, "critical_path_s", total.rounded(3));
        var latest: ?Value = null;
        var latest_f: f64 = 0;
        for (cargo) |u| {
            const f = timing.finish(u);
            if (latest == null or f > latest_f) {
                latest_f = f;
                // start + duration keeps Python's int/float type.
                const both_int = json.get(u, "start").? == .integer and json.get(u, "duration").? == .integer;
                latest = if (both_int) json.int(@as(i64, @intFromFloat(f))) else json.float(f);
            }
        }
        try json.put(gpa, &report, "build_s", roundValue(latest orelse json.int(0), 3));
    }
    return report;
}

// ------------------------------------------------------------------ prune

/// How long a prune waits for restores and inserts under way: each takes
/// milliseconds to seconds, but a busy build seldom leaves a gap.
const LOCK_WAIT_MS = 10_000;

/// Sole use of the store: no restore or insert runs until it is closed.
pub fn lockStore(ctx: Ctx) !c_int {
    const fd = try sys.openRw(try ctx.store.path(&.{cache.PRUNE_LOCK}), 0o600);
    errdefer sys.close(fd);
    const step = 20;
    for (0..LOCK_WAIT_MS / step) |_| {
        if (sys.flockExclusiveNb(fd)) |_| return fd else |_| sys.sleepMs(step);
    }
    return fatal(ctx.gpa, "the store is busy: a build or another prune is using it", .{});
}

/// Delete files of the store. Anything that resolves elsewhere stops it.
pub fn removeInside(ctx: Ctx, paths: []const []const u8) !void {
    const gpa = ctx.gpa;
    const root = try sys.realpath(gpa, ctx.store.root);
    for (paths) |p| {
        const parent = sys.realpath(gpa, sys.dirname(p)) catch continue;
        const inside = std.mem.eql(u8, parent, root) or (std.mem.startsWith(u8, parent, root) and parent[root.len] == '/');
        const l = sys.lstat(p) catch continue;
        if (!inside or l.isLink()) return fatal(gpa, "refusing to delete outside the store: {s}", .{p});
        sys.unlinkIfExists(p);
    }
}

const UsageIndex = std.StringHashMapUnmanaged(f64);

fn validHex(s: []const u8, len: usize) bool {
    if (s.len != len) return false;
    for (s) |c| if (!std.ascii.isDigit(c) and (c < 'a' or c > 'f')) return false;
    return true;
}

fn noteUse(gpa: Allocator, used: *UsageIndex, key: []const u8, ts: f64) !void {
    const slot = try used.getOrPut(gpa, key);
    slot.value_ptr.* = if (slot.found_existing) @max(slot.value_ptr.*, ts) else ts;
}

fn staleUsage(ctx: Ctx) !UsageIndex {
    const gpa = ctx.gpa;
    const path = try ctx.store.path(&.{ "log", "events.jsonl" });
    const meta = sys.lstat(path) catch return fatal(gpa, "cannot read usage history; no stale units selected", .{});
    const dir = sys.lstat(sys.dirname(path)) catch return fatal(gpa, "cannot read usage history; no stale units selected", .{});
    if (!meta.isReg() or !dir.isDir()) return fatal(gpa, "cannot read usage history; no stale units selected", .{});
    const text = sys.readFile(gpa, path) catch return fatal(gpa, "cannot read usage history; no stale units selected", .{});
    if (std.mem.trim(u8, text, " \t\r\n").len == 0) return fatal(gpa, "empty usage history; no stale units selected", .{});
    var used: UsageIndex = .empty;
    var lines = std.mem.splitScalar(u8, text, '\n');
    while (lines.next()) |line| {
        if (std.mem.trim(u8, line, " \t\r").len == 0) continue;
        const event = json.parse(gpa, line) catch return fatal(gpa, "invalid usage history; no stale units selected", .{});
        if (event != .object) return fatal(gpa, "invalid usage history; no stale units selected", .{});
        if (!std.mem.eql(u8, json.getStr(event, "result") orelse "", "hit")) continue;
        const l1 = json.getStr(event, "l1") orelse "";
        const ts = json.getNum(event, "ts") orelse 0;
        if (!validHex(l1, 16) or !std.math.isFinite(ts) or ts <= 0)
            return fatal(gpa, "invalid hit in usage history; no stale units selected", .{});
        const variant = json.getStr(event, "variant") orelse "";
        // Old or unrecognized hits conservatively protect every matching key.
        const key = if (validHex(variant, 32)) try std.fmt.allocPrint(gpa, "{s}/{s}", .{ l1, variant }) else l1;
        try noteUse(gpa, &used, key, ts);
    }
    return used;
}

fn knownPruneEntry(ctx: Ctx, entry: Entry) bool {
    const v = entry.value orelse return false;
    const schema = json.get(v, "schema") orelse return false;
    if (!json.equal(schema, json.int(cache.SCHEMA))) return false;
    const path = sys.realpath(ctx.gpa, entry.path) catch return false;
    const root = sys.realpath(ctx.gpa, ctx.store.root) catch return false;
    const expected = std.fs.path.join(ctx.gpa, &.{ root, ctx.rel(entry.path) }) catch return false;
    if (!std.mem.eql(u8, path, expected)) return false;
    const meta = sys.lstat(entry.path) catch return false;
    if (!meta.isReg()) return false;
    const l1 = json.getStr(v, "l1") orelse return false;
    if (!validHex(l1, 64) or !std.mem.eql(u8, l1, sys.basename(sys.dirname(entry.path)))) return false;
    const outputs = json.get(v, "outputs") orelse return false;
    if (outputs != .array) return false;
    for (outputs.array.items) |o| if (!validHex(json.getStr(o, "sha256") orelse "", 64)) return false;
    for ([_][]const u8{ "stdout", "stderr" }) |name| if (json.get(v, name)) |stream| {
        if (stream != .null and (stream != .string or (stream.string.len > 0 and !validHex(stream.string, 64)))) return false;
    };
    return true;
}

fn staleLastUse(ctx: Ctx, entry: Entry, used: UsageIndex) !?f64 {
    const v = entry.value.?;
    // Native C entries are kept until their write/use protocol is covered.
    if (json.get(v, "compile_ms") != null or json.truthy(json.get(v, "pinned"))) return null;
    const created = json.getNum(v, "created") orelse return null;
    if (!std.math.isFinite(created) or created <= 0) return null;
    const variant = std.fs.path.stem(entry.path);
    if (!validHex(variant, 32)) return null;
    const prefix = json.getStr(v, "l1").?[0..16];
    const key = try std.fmt.allocPrint(ctx.gpa, "{s}/{s}", .{ prefix, variant });
    const meta = sys.lstat(entry.path) catch return null;
    return @max(created, meta.mtime(), used.get(prefix) orelse 0, used.get(key) orelse 0);
}

fn prune(ctx: Ctx, older_than_days: ?f64, unused_for_days: ?f64, crate_filter: ?[]const u8, quarantine: bool, apply: bool) !Value {
    const gpa = ctx.gpa;
    const root = try sys.realpath(gpa, ctx.store.root);
    var lock_fd: ?c_int = null;
    defer if (lock_fd) |fd| sys.close(fd);
    if (apply) {
        lock_fd = try lockStore(ctx);
    }
    const entries = try iterEntries(ctx);
    const now = sys.now();
    var used: UsageIndex = .empty;
    if (unused_for_days != null) {
        for (entries) |entry| if (!knownPruneEntry(ctx, entry))
            return fatal(gpa, "unrecognized manifest; no stale units selected", .{});
        used = try staleUsage(ctx);
    }
    var chosen: std.ArrayList(Entry) = .empty;
    if (older_than_days != null or unused_for_days != null or crate_filter != null) for (entries) |entry| {
        const v = entry.value orelse continue;
        if (older_than_days) |days| if (now - (json.getNum(v, "created") orelse now) < days * 86400) continue;
        if (unused_for_days) |days| {
            const last = try staleLastUse(ctx, entry, used) orelse continue;
            if (now - last < @max(days * 86400, GRACE_S)) continue;
        }
        if (crate_filter) |want| if (!std.mem.eql(u8, json.getStr(v, "crate") orelse "\x00", want)) continue;
        try chosen.append(gpa, entry);
    };
    var keep: std.StringHashMapUnmanaged(void) = .empty;
    var candidates: std.StringArrayHashMapUnmanaged(void) = .empty;
    for (entries) |entry| {
        const v = entry.value orelse continue; // Unreadable entries keep nothing alive but are not removed here.
        const is_chosen = for (chosen.items) |c| {
            if (std.mem.eql(u8, c.path, entry.path)) break true;
        } else false;
        if (json.get(v, "outputs")) |outs| if (outs == .array) for (outs.array.items) |o| if (json.getStr(o, "sha256")) |d| {
            if (is_chosen) try candidates.put(gpa, d, {}) else try keep.put(gpa, d, {});
        };
        for ([_][]const u8{ "stdout", "stderr" }) |k| if (json.getStr(v, k)) |d| if (d.len > 0) {
            if (is_chosen) try candidates.put(gpa, d, {}) else try keep.put(gpa, d, {});
        };
    }
    const digests = try gpa.dupe([]const u8, candidates.keys());
    std.mem.sort([]const u8, digests, {}, sys.lessThan);
    const Victim = struct { path: []const u8, stat: sys.Stat };
    var blobs: std.ArrayList(Victim) = .empty;
    for (digests) |d| {
        if (keep.contains(d) or d.len < 2) continue;
        const p = try ctx.store.objectPath(d);
        const info = sys.lstat(p) catch continue;
        if (!info.isReg() or now - info.mtime() < GRACE_S) continue;
        try blobs.append(gpa, .{ .path = p, .stat = info });
    }
    var quarantined: std.ArrayList(Victim) = .empty;
    if (quarantine) for (try regularFiles(gpa, try std.fs.path.join(gpa, &.{ root, "quarantine" }))) |item| {
        if (item.stat.isReg()) try quarantined.append(gpa, .{ .path = item.path, .stat = item.stat });
    };
    var plan = json.object();
    try json.put(gpa, &plan, "apply", .{ .bool = apply });
    var listed = json.array(gpa);
    for (chosen.items) |entry| {
        const v = entry.value.?;
        var item = json.object();
        try json.put(gpa, &item, "unit", json.str(try std.mem.concat(gpa, u8, &.{ json.getStr(v, "crate") orelse "", json.getStr(v, "extra") orelse "" })));
        try json.put(gpa, &item, "created", json.get(v, "created") orelse .null);
        if (unused_for_days != null) if (try staleLastUse(ctx, entry, used)) |ts| {
            try json.put(gpa, &item, "last_used", json.float(ts));
        };
        try json.put(gpa, &item, "file", json.str(ctx.rel(entry.path)));
        try json.push(&listed, item);
    }
    try json.put(gpa, &plan, "entries", listed);
    try json.put(gpa, &plan, "blobs", json.int(blobs.items.len));
    var logical: u64 = 0;
    var physical: u64 = 0;
    for ([_][]const Victim{ blobs.items, quarantined.items }) |group| for (group) |victim| {
        logical += victim.stat.size;
        // Deleting a clone frees only its private blocks; blocks shared with
        // target outputs stay allocated to those outputs.
        const private = clone.privateSize(victim.path) orelse 0;
        physical += if (private != 0) @intCast(@max(private, 0)) else victim.stat.blocks * 512;
    };
    try json.put(gpa, &plan, "logical_bytes", json.int(logical));
    try json.put(gpa, &plan, "physical_bytes_freed_estimate", json.int(physical));
    try json.put(gpa, &plan, "quarantine_files", json.int(quarantined.items.len));
    if (apply) {
        var victims: std.ArrayList([]const u8) = .empty;
        for (chosen.items) |e| try victims.append(gpa, e.path);
        for (blobs.items) |b| try victims.append(gpa, b.path);
        for (quarantined.items) |q| try victims.append(gpa, q.path);
        try removeInside(ctx, victims.items);
        for (chosen.items) |e| sys.rmdir(sys.dirname(e.path)) catch {};
    }
    return plan;
}

// ------------------------------------------------------------------ du

/// Each tree alone, then all of them together: a clone shared between the
/// store and a target is counted once only in the total.
fn du(ctx: Ctx, extra: []const []const u8) !Value {
    const gpa = ctx.gpa;
    var roots: std.ArrayList([]const u8) = .empty;
    try roots.append(gpa, ctx.store.root);
    for (extra) |p| try roots.append(gpa, if (std.fs.path.isAbsolute(p)) p else try std.fs.path.join(gpa, &.{ try sys.getcwd(gpa), p }));
    var each = json.object();
    for (roots.items) |r| try json.put(gpa, &each, r, try spaceValue(gpa, try clone.space(gpa, &.{r}), null));
    var out = json.object();
    try json.put(gpa, &out, "paths", each);
    try json.put(gpa, &out, "total", try spaceValue(gpa, try clone.space(gpa, roots.items), null));
    return out;
}

// ------------------------------------------------------------------ main

fn parseFloat(gpa: Allocator, name: []const u8, v: []const u8) Exit!f64 {
    return std.fmt.parseFloat(f64, v) catch usageError(gpa, "argument {s}: invalid float value: '{s}'", .{ name, v });
}

fn run(gpa: Allocator, args: []const []const u8) !u8 {
    var store_arg: ?[]const u8 = null;
    var i: usize = 0;
    while (i < args.len) : (i += 1) {
        const arg = args[i];
        if (std.mem.eql(u8, arg, "-h") or std.mem.eql(u8, arg, "--help")) {
            try sys.writeAll(1, USAGE);
            return 0;
        }
        if (std.mem.eql(u8, arg, "--store")) {
            i += 1;
            if (i == args.len) return usageError(gpa, "argument --store: expected one argument", .{});
            store_arg = args[i];
        } else if (std.mem.startsWith(u8, arg, "--store=")) {
            store_arg = arg["--store=".len..];
        } else break;
    }
    if (i == args.len) return usageError(gpa, "the following arguments are required: command", .{});
    const command = args[i];
    const known = [_][]const u8{ "stats", "explain", "timings", "verify", "prune", "du", "report" };
    for (known) |k| {
        if (std.mem.eql(u8, k, command)) break;
    } else return usageError(gpa, "argument command: invalid choice: '{s}'", .{command});
    var since: ?f64 = null;
    var crate_filter: ?[]const u8 = null;
    var html: ?[]const u8 = null;
    var older: ?f64 = null;
    var unused: ?f64 = null;
    var quarantine = false;
    var apply = false;
    var as_json = false;
    var limit: ?u64 = null;
    var paths: std.ArrayList([]const u8) = .empty;
    i += 1;
    while (i < args.len) : (i += 1) {
        const arg = args[i];
        const eq = std.mem.indexOfScalar(u8, arg, '=');
        const name = if (eq) |e| arg[0..e] else arg;
        const takes_value = std.mem.eql(u8, name, "--since") or std.mem.eql(u8, name, "--crate") or
            std.mem.eql(u8, name, "--cargo-timings") or std.mem.eql(u8, name, "--older-than-days") or
            std.mem.eql(u8, name, "--unused-for-days") or std.mem.eql(u8, name, "--budget");
        var value: []const u8 = "";
        if (takes_value) {
            if (eq) |e| value = arg[e + 1 ..] else {
                i += 1;
                if (i == args.len) return usageError(gpa, "argument {s}: expected one argument", .{name});
                value = args[i];
            }
        }
        const is = struct {
            fn f(a: []const u8, b: []const u8) bool {
                return std.mem.eql(u8, a, b);
            }
        }.f;
        const cmd_stats = is(command, "stats");
        const cmd_explain = is(command, "explain");
        const cmd_timings = is(command, "timings");
        const cmd_prune = is(command, "prune");
        if (is(name, "--since") and (cmd_stats or cmd_explain or cmd_timings)) {
            since = try parseFloat(gpa, "--since", value);
        } else if (is(name, "--crate") and (cmd_explain or cmd_prune)) {
            crate_filter = value;
        } else if (is(name, "--cargo-timings") and cmd_timings) {
            html = value;
        } else if (is(name, "--older-than-days") and cmd_prune) {
            older = try parseFloat(gpa, "--older-than-days", value);
            // NaN and negative ages would select every entry, infinity none.
            if (std.math.isNan(older.?)) return usageError(gpa, "argument --older-than-days: invalid float value: '{s}'", .{value});
            if (!std.math.isFinite(older.?) or older.? < 0)
                return usageError(gpa, "argument --older-than-days: requires a finite number of zero or more: '{s}'", .{value});
        } else if (is(name, "--unused-for-days") and cmd_prune) {
            unused = try parseFloat(gpa, "--unused-for-days", value);
            if (!std.math.isFinite(unused.?) or unused.? <= 0)
                return usageError(gpa, "--unused-for-days requires a finite positive number", .{});
        } else if (is(name, "--budget") and cmd_prune) {
            limit = budget.parseSize(value) orelse return usageError(gpa, "argument --budget: invalid size: '{s}' (such as 500MB, 5GB, 2GiB)", .{value});
        } else if (is(arg, "--quarantine") and cmd_prune) {
            quarantine = true;
        } else if (is(arg, "--apply") and cmd_prune) {
            apply = true;
        } else if (is(arg, "--json") and (is(command, "report") or cmd_prune)) {
            as_json = true;
        } else if ((is(command, "du") or is(command, "report")) and !std.mem.startsWith(u8, arg, "-")) {
            try paths.append(gpa, arg);
        } else return usageError(gpa, "unrecognized arguments: {s}", .{arg});
    }
    // An empty --crate selects nothing, as in slim_store.py.
    if (crate_filter) |cf| if (cf.len == 0) {
        crate_filter = null;
    };
    if (std.mem.eql(u8, command, "prune") and older == null and unused == null and crate_filter == null and !quarantine and limit == null)
        return usageError(gpa, "prune needs an explicit selection: --older-than-days, --unused-for-days, --crate, --quarantine or --budget", .{});
    // A budget chooses by age and cost itself; two selections would leave
    // unclear which one a deleted unit fell to.
    if (unused != null and (older != null or limit != null))
        return usageError(gpa, "--unused-for-days does not combine with --older-than-days or --budget", .{});
    if (limit != null and (older != null or crate_filter != null))
        return usageError(gpa, "--budget does not combine with --older-than-days or --crate", .{});
    const env = try sys.Env.fromProcess(gpa);
    const raw_root = store_arg orelse try cache.defaultStore(gpa, env);
    const root = if (std.fs.path.isAbsolute(raw_root)) raw_root else try std.fs.path.join(gpa, &.{ try sys.getcwd(gpa), raw_root });
    if (std.mem.eql(u8, command, "report")) {
        if (paths.items.len == 0) return usageError(gpa, "report needs at least one project directory", .{});
        const result = try disk_report.run(gpa, root, paths.items);
        const text = if (as_json) try std.mem.concat(gpa, u8, &.{ try json.pretty(gpa, result, 2), "\n" }) else try disk_report.text(gpa, result);
        try sys.writeAll(1, text);
        return 0;
    }
    const store = (if (limit != null) cache.Store.inspect(gpa, root) else cache.Store.open(gpa, root, false)) catch |err| {
        if (err == error.Ineligible) return fatal(gpa, "cargo-slim store {s}: {s}", .{ root, cache.why });
        return err;
    };
    const ctx = Ctx{ .gpa = gpa, .store = store };
    if (limit) |bytes| {
        const plan = try budget.run(ctx, bytes, quarantine, apply);
        const text = if (as_json) try std.mem.concat(gpa, u8, &.{ try json.pretty(gpa, plan, 2), "\n" }) else try budget.text(gpa, plan);
        try sys.writeAll(1, text);
        return if (apply and !json.truthy(json.get(plan, "met"))) 1 else 0;
    }
    const result = if (std.mem.eql(u8, command, "stats"))
        try stats(ctx, since)
    else if (std.mem.eql(u8, command, "verify"))
        try verify(ctx)
    else if (std.mem.eql(u8, command, "explain"))
        try explain(ctx, crate_filter, since)
    else if (std.mem.eql(u8, command, "timings"))
        try timings(ctx, html, since)
    else if (std.mem.eql(u8, command, "du"))
        try du(ctx, paths.items)
    else
        try prune(ctx, older, unused, crate_filter, quarantine, apply);
    const text = try json.pretty(gpa, result, 2);
    try sys.writeAll(1, text);
    try sys.writeAll(1, "\n");
    const ok = json.get(result, "ok");
    return if (ok == null or json.truthy(ok)) 0 else 1;
}

pub fn main(init: std.process.Init.Minimal) u8 {
    var arena_state = std.heap.ArenaAllocator.init(std.heap.c_allocator);
    const gpa = arena_state.allocator();
    var list: std.ArrayList([]const u8) = .empty;
    var it = std.process.Args.Iterator.init(init.args);
    _ = it.skip();
    while (it.next()) |arg| list.append(gpa, arg) catch return 70;
    return run(gpa, list.items) catch |err| switch (err) {
        error.Usage => {
            const text = std.fmt.allocPrint(gpa, "{s}cargo-slim-store: error: {s}\n", .{ USAGE[0 .. std.mem.indexOfScalar(u8, USAGE, '\n').? + 1], message }) catch return 2;
            sys.writeAll(2, text) catch {};
            return 2;
        },
        error.Fatal => {
            sys.writeAll(2, std.fmt.allocPrint(gpa, "{s}\n", .{message}) catch "error\n") catch {};
            return 1;
        },
        else => {
            sys.writeAll(2, std.fmt.allocPrint(gpa, "cargo-slim-store: error: {s}\n", .{@errorName(err)}) catch "error\n") catch {};
            return 1;
        },
    };
}

test {
    _ = disk_report;
    _ = budget;
}

test "critical path follows the latest predecessor" {
    var arena = std.heap.ArenaAllocator.init(std.testing.allocator);
    defer arena.deinit();
    const a = arena.allocator();
    const units = try timing.cargoUnits(a,
        \\<script>
        \\const UNIT_DATA = [{"i":0,"name":"app","start":3.0,"duration":2.0,"unblocked_units":[],"unblocked_rmeta_units":[]},
        \\{"i":1,"name":"dep","start":0.0,"duration":3.0,"unblocked_units":[0],"unblocked_rmeta_units":[]},
        \\{"i":2,"name":"small","start":0.0,"duration":0.5,"unblocked_units":[0],"unblocked_rmeta_units":[]}];
        \\</script>
    );
    const path = try timing.criticalPath(a, units);
    try std.testing.expectEqual(@as(usize, 2), path.len);
    try std.testing.expectEqualStrings("dep", json.getStr(path[0], "name").?);
}
