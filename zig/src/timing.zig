//! Cargo's `--timings` report: unit data and the critical path.
const std = @import("std");
const json = @import("json.zig");
const Allocator = std.mem.Allocator;
const Value = json.Value;

/// UNIT_DATA embedded in cargo-timing-*.html.
pub fn cargoUnits(gpa: Allocator, html: []const u8) ![]Value {
    const marker = "const UNIT_DATA = ";
    const start = (std.mem.indexOf(u8, html, marker) orelse return error.NoUnitData) + marker.len;
    const end = (std.mem.indexOfPos(u8, html, start, "];") orelse return error.NoUnitData) + 1;
    const v = try json.parse(gpa, html[start..end]);
    if (v != .array) return error.NoUnitData;
    return v.array.items;
}

pub fn finish(u: Value) f64 {
    return (json.getNum(u, "start") orelse 0) + (json.getNum(u, "duration") orelse 0);
}

/// Longest dependency chain ending at the last unit to finish.
pub fn criticalPath(gpa: Allocator, units: []const Value) ![]Value {
    if (units.len == 0) return &.{};
    var by_id: std.AutoHashMapUnmanaged(i64, Value) = .empty;
    var preds: std.AutoHashMapUnmanaged(i64, std.ArrayList(i64)) = .empty;
    for (units) |u| try by_id.put(gpa, json.getInt(u, "i") orelse -1, u);
    for (units) |u| {
        for ([_][]const u8{ "unblocked_units", "unblocked_rmeta_units" }) |key| {
            const list = json.get(u, key) orelse continue;
            if (list != .array) continue;
            for (list.array.items) |child| {
                const id = switch (child) {
                    .integer => |i| i,
                    else => continue,
                };
                const slot = try preds.getOrPut(gpa, id);
                if (!slot.found_existing) slot.value_ptr.* = .empty;
                try slot.value_ptr.append(gpa, json.getInt(u, "i") orelse -1);
            }
        }
    }
    var current = units[0];
    for (units[1..]) |u| if (finish(u) > finish(current)) {
        current = u;
    };
    var path: std.ArrayList(Value) = .empty;
    try path.append(gpa, current);
    // A well-formed unit graph is acyclic; the bound only stops bad input.
    while (path.items.len <= units.len) {
        const ps = preds.get(json.getInt(current, "i") orelse -1) orelse break;
        if (ps.items.len == 0) break;
        var best: ?Value = null;
        for (ps.items) |id| if (by_id.get(id)) |u| if (best == null or finish(u) > finish(best.?)) {
            best = u;
        };
        current = best orelse break;
        try path.append(gpa, current);
    }
    std.mem.reverse(Value, path.items);
    return path.items;
}

