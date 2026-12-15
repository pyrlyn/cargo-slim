//! `cargo-slim-store prune --budget SIZE`: bring the unit store, and nothing
//! else, down to a size. Prints the plan; only --apply deletes, after making
//! the plan again under the lock that every restore and insert shares.
//!
//! The budget is counted in allocated bytes, the most the store can hold on
//! to. What deleting gives back to the volume can be less while a target
//! directory still has clones of the blobs, so it is printed as a range.
const std = @import("std");
const slim = @import("slim");
const tool = @import("store_tool.zig");
const report = @import("report.zig");
const sys = slim.sys;
const json = slim.json;
const cache = slim.cache;
const clone = slim.clone;
const Allocator = std.mem.Allocator;
const Value = json.Value;

const PLAN_SCHEMA = 1;
/// A build that stored or restored a unit this recently may still be running.
const ACTIVE_S = 600;

/// `500MB`, `5GB`, `2GiB` or plain bytes. Null when it is none of these.
pub fn parseSize(size: []const u8) ?u64 {
    const units = [_]struct { []const u8, f64 }{
        .{ "KiB", 1 << 10 }, .{ "MiB", 1 << 20 }, .{ "GiB", 1 << 30 }, .{ "TiB", 1 << 40 },
        .{ "kB", 1e3 },      .{ "KB", 1e3 },      .{ "MB", 1e6 },      .{ "GB", 1e9 },
        .{ "TB", 1e12 },     .{ "B", 1 },
    };
    var digits = size;
    var scale: f64 = 1;
    for (units) |u| if (std.mem.endsWith(u8, size, u[0])) {
        digits = std.mem.trimEnd(u8, size[0 .. size.len - u[0].len], " ");
        scale = u[1];
        break;
    };
    for (digits) |ch| if (!std.ascii.isDigit(ch) and ch != '.') return null;
    const bytes = (std.fmt.parseFloat(f64, digits) catch return null) * scale;
    return if (bytes < 1e18) @intFromFloat(@round(bytes)) else null;
}

const File = struct { path: []const u8, stat: sys.Stat };

/// Something the plan may remove. A unit's blobs are looked up through
/// `refs`, since a blob goes only with the last unit that names it.
const Candidate = struct {
    kind: []const u8,
    file: File,
    reason: []const u8,
    unit: ?report.Unit = null,
    refs: []const []const u8 = &.{},
    score: f64 = 0,
};

/// Old and cheap to rebuild goes first, cheap for the room it makes: by time
/// alone, hundreds of tiny units would go before one large one and cost more
/// to rebuild together. An unknown cost counts as high.
fn score(idle_s: f64, rebuild_ms: ?f64, bytes: f64) f64 {
    return @max(idle_s, 0) * bytes / @max(rebuild_ms orelse return 0, 1);
}

fn evictedFirst(_: void, a: Candidate, b: Candidate) bool {
    if (a.score != b.score) return a.score > b.score;
    return std.mem.order(u8, a.file.path, b.file.path) == .lt;
}

fn blobsOf(gpa: Allocator, entry: Value) ![]const []const u8 {
    var found: std.StringArrayHashMapUnmanaged(void) = .empty;
    if (json.get(entry, "outputs")) |outs| if (outs == .array) for (outs.array.items) |o|
        if (json.getStr(o, "sha256")) |d| try found.put(gpa, d, {});
    for ([_][]const u8{ "stdout", "stderr" }) |k| if (json.getStr(entry, k)) |d| if (d.len > 0) try found.put(gpa, d, {});
    return found.keys();
}

/// A temporary file of `Store.tmpPath`: its name ends in a pid and 12 hex
/// digits. Locks and the list of pending stores are not leftovers.
fn isLeftover(name: []const u8) bool {
    if (std.mem.startsWith(u8, name, "pending.") or std.mem.startsWith(u8, name, "unit-")) return false;
    var parts = std.mem.splitBackwardsScalar(u8, name, '.');
    const random = parts.next().?;
    const pid = parts.next() orelse return false;
    if (random.len != 12 or pid.len == 0) return false;
    for (random) |ch| if (!std.ascii.isHex(ch)) return false;
    for (pid) |ch| if (!std.ascii.isDigit(ch)) return false;
    return true;
}

const Plan = struct {
    gpa: Allocator,
    ctx: tool.Ctx,
    now: f64,
    blobs: std.StringHashMapUnmanaged(File) = .empty,
    /// Units that still name each blob.
    refs: std.StringHashMapUnmanaged(u32) = .empty,
    /// Entries that exist but could not be read: what they name is unknown.
    unreadable: ?[]const u8 = null,
    before: u64 = 0,
    remaining: u64 = 0,
    chosen: std.ArrayList(Candidate) = .empty,
    kept: std.ArrayList(struct { []const u8, u64 }) = .empty,

    fn young(p: *const Plan, info: sys.Stat) bool {
        return p.now - info.mtime() < tool.GRACE_S;
    }

    /// What a unit takes up, a shared blob split between those naming it.
    fn share(p: *const Plan, c: Candidate) f64 {
        var bytes: f64 = @floatFromInt(c.file.stat.blocks * 512);
        for (c.refs) |digest| if (p.blobs.get(digest)) |blob| {
            bytes += @as(f64, @floatFromInt(blob.stat.blocks * 512)) / @as(f64, @floatFromInt(p.refs.get(digest).?));
        };
        return bytes;
    }

    /// Bytes that go when `c` goes, given the units still there. Takes its
    /// references away, or with `back` returns them.
    fn release(p: *Plan, c: Candidate, back: bool) u64 {
        var bytes = c.file.stat.blocks * 512;
        for (c.refs) |digest| {
            const count = p.refs.getPtr(digest).?;
            if (back) count.* += 1 else count.* -= 1;
            if (count.* != @intFromBool(back)) continue;
            const blob = p.blobs.get(digest) orelse continue;
            if (!p.young(blob.stat)) bytes += blob.stat.blocks * 512;
        }
        return bytes;
    }

    fn take(p: *Plan, c: Candidate) !void {
        p.remaining -|= p.release(c, false);
        try p.chosen.append(p.gpa, c);
    }

    fn make(ctx: tool.Ctx, budget: u64, quarantine: bool) !Plan {
        const gpa = ctx.gpa;
        var p = Plan{ .gpa = gpa, .ctx = ctx, .now = sys.now() };
        var usage: clone.Usage = .{};
        try usage.addTree(gpa, ctx.store.root);
        p.before = usage.allocated_bytes;
        p.remaining = p.before;
        if (p.before <= budget) return p;

        for (try tool.regularFiles(gpa, try ctx.store.path(&.{"objects"}))) |item|
            if (item.stat.isReg()) try p.blobs.put(gpa, sys.basename(item.path), .{ .path = item.path, .stat = item.stat });

        const entries = try tool.iterEntries(ctx);
        var dead: std.ArrayList(Candidate) = .empty;
        for (entries) |entry| if (entry.value == null) {
            const info = sys.lstat(entry.path) catch continue;
            if (sys.readFile(gpa, entry.path)) |_| {
                // Entries are renamed into place whole, and no build restores
                // from one that does not parse.
                try dead.append(gpa, .{ .kind = "corrupt entry", .file = .{ .path = entry.path, .stat = info }, .reason = "not valid JSON: no build can use it" });
            } else |_| p.unreadable = entry.path;
        };
        var units: std.ArrayList(Candidate) = .empty;
        var recent: u64 = 0;
        const stored = try report.units(gpa, entries, try tool.readEvents(ctx, null));
        var idles: std.ArrayList(f64) = try .initCapacity(gpa, stored.len);
        for (stored) |u| {
            const refs = try blobsOf(gpa, u.value);
            for (refs) |digest| {
                const slot = try p.refs.getOrPut(gpa, digest);
                slot.value_ptr.* = if (slot.found_existing) slot.value_ptr.* + 1 else 1;
            }
            const info = sys.lstat(u.path) catch continue;
            const idle = p.now - (u.lastUsed() orelse info.mtime());
            if (idle < ACTIVE_S) {
                recent += 1;
                continue;
            }
            try units.append(gpa, .{
                .kind = "unit",
                .file = .{ .path = u.path, .stat = info },
                .reason = try std.fmt.allocPrint(gpa, "unused for {s}, rebuild {s}", .{ try age(gpa, idle), try report.duration(gpa, u.rebuild_ms) }),
                .unit = u,
                .refs = refs,
            });
            idles.appendAssumeCapacity(idle);
        }
        for (units.items, idles.items) |*c, idle| c.score = score(idle, c.unit.?.rebuild_ms, p.share(c.*));

        // What no build can use goes before anything one could.
        for (try tool.regularFiles(gpa, try ctx.store.path(&.{"tmp"}))) |item|
            if (item.stat.isReg() and isLeftover(sys.basename(item.path)) and p.now - item.stat.mtime() > tool.TMP_STALE_S)
                try p.take(.{ .kind = "temporary file", .file = .{ .path = item.path, .stat = item.stat }, .reason = "left by an interrupted write" });
        for (dead.items) |c| try p.take(c);
        if (p.unreadable == null) {
            var orphans: std.ArrayList(Candidate) = .empty;
            var it = p.blobs.iterator();
            while (it.next()) |kv| if (!p.refs.contains(kv.key_ptr.*) and !p.young(kv.value_ptr.stat))
                try orphans.append(gpa, .{ .kind = "blob", .file = kv.value_ptr.*, .reason = "no unit names it" });
            std.mem.sort(Candidate, orphans.items, {}, evictedFirst);
            for (orphans.items) |c| try p.take(c);
        }
        var quarantined: u64 = 0;
        for (try tool.regularFiles(gpa, try ctx.store.path(&.{"quarantine"}))) |item| if (item.stat.isReg()) {
            if (quarantine) {
                try p.take(.{ .kind = "quarantined file", .file = .{ .path = item.path, .stat = item.stat }, .reason = "--quarantine" });
            } else quarantined += item.stat.blocks * 512;
        };

        if (p.unreadable == null) try p.evict(units.items, budget);
        if (p.remaining > budget) try p.explain(recent, quarantined);
        return p;
    }

    fn evict(p: *Plan, units: []Candidate, budget: u64) !void {
        std.mem.sort(Candidate, units, {}, evictedFirst);
        var last: usize = 0;
        while (last < units.len and p.remaining > budget) : (last += 1) p.remaining -|= p.release(units[last], false);
        // The last units taken may have freed far more than was missing: the
        // most valuable of those taken stay when the rest is enough.
        var kept: std.AutoHashMapUnmanaged(usize, void) = .empty;
        var i = last;
        while (i > 0) {
            i -= 1;
            const bytes = p.release(units[i], true);
            if (p.remaining + bytes <= budget) {
                p.remaining += bytes;
                try kept.put(p.gpa, i, {});
            } else _ = p.release(units[i], false);
        }
        for (units[0..last], 0..) |c, n| if (!kept.contains(n)) try p.chosen.append(p.gpa, c);
    }

    /// Why the store stays over the budget: where its remaining bytes are.
    fn explain(p: *Plan, recent: u64, quarantined: u64) !void {
        const gpa = p.gpa;
        if (p.unreadable) |path|
            try p.kept.append(gpa, .{ try std.fmt.allocPrint(gpa, "{s} could not be read, so no unit or blob is safe to remove", .{p.ctx.rel(path)}), p.remaining })
        else {
            var named: u64 = 0;
            var fresh: u64 = 0;
            var it = p.blobs.iterator();
            while (it.next()) |kv| {
                const bytes = kv.value_ptr.stat.blocks * 512;
                if ((p.refs.get(kv.key_ptr.*) orelse 0) > 0) named += bytes else if (p.young(kv.value_ptr.stat)) fresh += bytes;
            }
            if (recent > 0) try p.kept.append(gpa, .{ try std.fmt.allocPrint(gpa, "{d} units stored or used in the last {d} minutes: a build may be running", .{ recent, ACTIVE_S / 60 }), named });
            if (fresh > 0) try p.kept.append(gpa, .{ "blobs written in the last 10 minutes: their unit may not be stored yet", fresh });
            if (quarantined > 0) try p.kept.append(gpa, .{ "quarantined files: add --quarantine to remove them", quarantined });
            const rest = p.remaining -| named -| fresh -| quarantined;
            if (rest > 0) try p.kept.append(gpa, .{ "the event log, toolchain and identity records, entries and recent temporary files", rest });
        }
    }

    /// Files to delete, a unit's entry before the blobs it names: stopped
    /// halfway, the store has blobs nobody names and no unit without a blob.
    fn victims(p: *Plan) ![]File {
        var entries: std.ArrayList(File) = .empty;
        var rest: std.ArrayList(File) = .empty;
        var gone: std.StringArrayHashMapUnmanaged(void) = .empty;
        for (p.chosen.items) |c| {
            try (if (c.unit != null) &entries else &rest).append(p.gpa, c.file);
            for (c.refs) |digest| if (p.refs.get(digest).? == 0) try gone.put(p.gpa, digest, {});
        }
        for (gone.keys()) |digest| if (p.blobs.get(digest)) |blob| if (!p.young(blob.stat)) try rest.append(p.gpa, blob);
        try entries.appendSlice(p.gpa, rest.items);
        return entries.items;
    }
};

fn age(gpa: Allocator, seconds: f64) ![]const u8 {
    if (seconds < 7200) return std.fmt.allocPrint(gpa, "{d:.0} min", .{seconds / 60});
    if (seconds < 172800) return std.fmt.allocPrint(gpa, "{d:.0} h", .{seconds / 3600});
    return std.fmt.allocPrint(gpa, "{d:.0} days", .{seconds / 86400});
}

pub fn run(ctx: tool.Ctx, budget: u64, quarantine: bool, apply: bool) !Value {
    const gpa = ctx.gpa;
    const lock: ?c_int = if (apply) try tool.lockStore(ctx) else null;
    defer if (lock) |fd| sys.close(fd);
    var plan = try Plan.make(ctx, budget, quarantine);
    const files = try plan.victims();
    var freed: clone.Usage = .{};
    for (files) |f| try freed.addFile(gpa, f.path, f.stat);

    var out = json.object();
    try json.put(gpa, &out, "schema", json.int(PLAN_SCHEMA));
    try json.put(gpa, &out, "store", json.str(ctx.store.root));
    try json.put(gpa, &out, "apply", .{ .bool = apply });
    try json.put(gpa, &out, "budget_bytes", json.int(budget));
    try json.put(gpa, &out, "before_bytes", json.int(plan.before));
    try json.put(gpa, &out, "planned_bytes", json.int(plan.remaining));
    try json.put(gpa, &out, "freed_min_bytes", report.optInt(freed.freedAtLeast()));
    try json.put(gpa, &out, "freed_max_bytes", json.int(freed.physical() orelse freed.allocated_bytes));
    var listed = json.array(gpa);
    var known: f64 = 0;
    var unknown: u64 = 0;
    for (plan.chosen.items) |c| {
        var item = json.object();
        try json.put(gpa, &item, "kind", json.str(c.kind));
        try json.put(gpa, &item, "file", json.str(ctx.rel(c.file.path)));
        try json.put(gpa, &item, "reason", json.str(c.reason));
        if (c.unit) |u| {
            try json.put(gpa, &item, "unit", json.str(u.name));
            try json.put(gpa, &item, "logical_bytes", json.int(u.logical_bytes));
            try json.put(gpa, &item, "hits", json.int(u.hits));
            try json.put(gpa, &item, "last_used", report.optFloat(u.lastUsed()));
            try json.put(gpa, &item, "rebuild_ms", report.optFloat(u.rebuild_ms));
            if (u.rebuild_ms) |ms| known += ms else unknown += 1;
        } else try json.put(gpa, &item, "logical_bytes", json.int(c.file.stat.size));
        try json.push(&listed, item);
    }
    try json.put(gpa, &out, "candidates", listed);
    try json.put(gpa, &out, "files", json.int(files.len));
    try json.put(gpa, &out, "rebuild_ms", json.float(@round(known * 10) / 10));
    try json.put(gpa, &out, "rebuild_unknown_units", json.int(unknown));
    var kept = json.array(gpa);
    for (plan.kept.items) |k| {
        var item = json.object();
        try json.put(gpa, &item, "reason", json.str(k[0]));
        try json.put(gpa, &item, "bytes", json.int(k[1]));
        try json.push(&kept, item);
    }
    try json.put(gpa, &out, "not_freed", kept);

    var after = plan.remaining;
    if (apply) {
        const paths = try gpa.alloc([]const u8, files.len);
        for (files, paths) |f, *p| p.* = f.path;
        try tool.removeInside(ctx, paths);
        for (plan.chosen.items) |c| if (c.unit != null) sys.rmdir(sys.dirname(c.file.path)) catch {};
        var usage: clone.Usage = .{};
        try usage.addTree(gpa, ctx.store.root);
        after = usage.allocated_bytes;
    }
    try json.put(gpa, &out, "after_bytes", if (apply) json.int(after) else .null);
    try json.put(gpa, &out, "over_budget_bytes", json.int(after -| budget));
    try json.put(gpa, &out, "met", .{ .bool = after <= budget });
    return out;
}

pub fn text(gpa: Allocator, plan: Value) ![]const u8 {
    var out: std.ArrayList(u8) = .empty;
    const applied = json.truthy(json.get(plan, "apply"));
    const num = struct {
        fn f(v: Value, name: []const u8) i64 {
            return json.getInt(v, name) orelse 0;
        }
    }.f;
    const items = json.get(plan, "candidates").?.array.items;
    try out.appendSlice(gpa, try std.fmt.allocPrint(gpa, "Store {s}\n  {s} allocated, budget {s}\n", .{
        json.getStr(plan, "store").?, try report.size(gpa, num(plan, "before_bytes")), try report.size(gpa, num(plan, "budget_bytes")),
    }));
    if (items.len == 0) try out.appendSlice(gpa, "  nothing to remove\n") else {
        try out.appendSlice(gpa, try std.fmt.allocPrint(gpa, "\n{s} ({d} files), first to go first:\n", .{ if (applied) "Removed" else "Would remove", num(plan, "files") }));
        for (items) |c| try out.appendSlice(gpa, try std.fmt.allocPrint(gpa, "  {s} {s}: {s}, {s}\n", .{
            json.getStr(c, "kind").?, json.getStr(c, "unit") orelse json.getStr(c, "file").?, try report.size(gpa, num(c, "logical_bytes")), json.getStr(c, "reason").?,
        }));
        const unknown = num(plan, "rebuild_unknown_units");
        try out.appendSlice(gpa, try std.fmt.allocPrint(gpa, "\n  store {s} to {s}; the volume gains {s}\n  rebuilding it all takes {s} of rustc{s}\n", .{
            try report.size(gpa, num(plan, "before_bytes")),
            try report.size(gpa, json.getInt(plan, "after_bytes") orelse num(plan, "planned_bytes")),
            try report.freed(gpa, json.getInt(plan, "freed_min_bytes"), json.getInt(plan, "freed_max_bytes")),
            try report.duration(gpa, json.getNum(plan, "rebuild_ms")),
            if (unknown > 0) try std.fmt.allocPrint(gpa, ", plus {d} units of unknown cost", .{unknown}) else "",
        }));
    }
    if (!json.truthy(json.get(plan, "met"))) {
        try out.appendSlice(gpa, try std.fmt.allocPrint(gpa, "\nStill {s} over the budget. Not safe to remove:\n", .{try report.size(gpa, num(plan, "over_budget_bytes"))}));
        for (json.get(plan, "not_freed").?.array.items) |k| try out.appendSlice(gpa, try std.fmt.allocPrint(gpa, "  {s}: {s}\n", .{ try report.size(gpa, num(k, "bytes")), json.getStr(k, "reason").? }));
    }
    if (!applied and items.len > 0) try out.appendSlice(gpa, "\nNothing was deleted. Add --apply to delete.\n");
    return out.items;
}

test "sizes" {
    try std.testing.expectEqual(@as(?u64, 5_000_000_000), parseSize("5GB"));
    try std.testing.expectEqual(@as(?u64, 1536), parseSize("1.5KiB"));
    try std.testing.expectEqual(@as(?u64, 0), parseSize("0"));
    for ([_][]const u8{ "", "GB", "-1GB", "5 apples", "1e9", "nan", "5GBB" }) |bad| try std.testing.expectEqual(@as(?u64, null), parseSize(bad));
}

test "old and cheap units go before recent and expensive ones" {
    try std.testing.expect(score(86400, 100, 4096) > score(86400, 9000, 4096));
    try std.testing.expect(score(86400 * 30, 100, 4096) > score(3600, 100, 4096));
    try std.testing.expect(score(86400 * 30, null, 1e9) < score(700, 60000, 4096));
    // Ten times the room for twice the work is the cheaper one.
    try std.testing.expect(score(86400, 200, 40960) > score(86400, 100, 4096));
}

test "locks and pending stores are not leftovers" {
    try std.testing.expect(isLeftover("ab12.4711.0123456789ab"));
    try std.testing.expect(isLeftover("0af3.json.4711.0123456789ab"));
    for ([_][]const u8{ "pending.4711.0123456789ab", "unit-0123.lock", "notes.txt", "x.y.z" }) |name| try std.testing.expect(!isLeftover(name));
}
