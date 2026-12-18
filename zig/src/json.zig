//! JSON that matches Python's `json.dumps(..., sort_keys=True)` byte for
//! byte for every value the cache hashes, so keys and variants computed here
//! equal those of the Python implementation and both can share one store.
const std = @import("std");
const Allocator = std.mem.Allocator;
pub const Value = std.json.Value;
pub const ObjectMap = std.json.ObjectMap;
pub const Array = std.json.Array;

pub const Style = enum { compact, spaced, pretty };

pub fn parse(arena: Allocator, text: []const u8) !Value {
    return std.json.parseFromSliceLeaky(Value, arena, text, .{ .duplicate_field_behavior = .use_last });
}

// ------------------------------------------------------------------ builders

pub fn str(s: []const u8) Value {
    return .{ .string = s };
}

pub fn int(i: anytype) Value {
    return .{ .integer = @intCast(i) };
}

pub fn float(f: f64) Value {
    return .{ .float = f };
}

pub fn optStr(s: ?[]const u8) Value {
    return if (s) |v| .{ .string = v } else .null;
}

pub fn object() Value {
    return .{ .object = .empty };
}

pub fn array(gpa: Allocator) Value {
    return .{ .array = Array.init(gpa) };
}

pub fn put(gpa: Allocator, obj: *Value, key: []const u8, value: Value) Allocator.Error!void {
    try obj.object.put(gpa, key, value);
}

pub fn push(arr: *Value, value: Value) Allocator.Error!void {
    try arr.array.append(value);
}

pub fn strArray(gpa: Allocator, items: []const []const u8) Allocator.Error!Value {
    var out = array(gpa);
    for (items) |item| try push(&out, str(item));
    return out;
}

// ------------------------------------------------------------------ readers

pub fn get(v: Value, key: []const u8) ?Value {
    if (v != .object) return null;
    return v.object.get(key);
}

pub fn getStr(v: Value, key: []const u8) ?[]const u8 {
    const x = get(v, key) orelse return null;
    return if (x == .string) x.string else null;
}

pub fn getNum(v: Value, key: []const u8) ?f64 {
    const x = get(v, key) orelse return null;
    return asNum(x);
}

pub fn asNum(x: Value) ?f64 {
    return switch (x) {
        .integer => |i| @floatFromInt(i),
        .float => |f| f,
        .bool => |b| if (b) 1 else 0,
        else => null,
    };
}

pub fn getInt(v: Value, key: []const u8) ?i64 {
    const x = get(v, key) orelse return null;
    return switch (x) {
        .integer => |i| i,
        // 2^63 and beyond, and the infinities, do not fit: not an integer here.
        .float => |f| if (@floor(f) == f and @abs(f) < 0x1p63) @intFromFloat(f) else null,
        else => null,
    };
}

/// Python truthiness for the values the tools test.
pub fn truthy(x: ?Value) bool {
    const v = x orelse return false;
    return switch (v) {
        .null => false,
        .bool => |b| b,
        .integer => |i| i != 0,
        .float => |f| f != 0,
        .number_string, .string => |s| s.len > 0,
        .array => |a| a.items.len > 0,
        .object => |o| o.count() > 0,
    };
}

/// Structural equality with Python semantics (1 == 1.0).
pub fn equal(a: Value, b: Value) bool {
    if (asNum(a)) |x| if (asNum(b)) |y| if (a != .bool and b != .bool) return x == y;
    if (std.meta.activeTag(a) != std.meta.activeTag(b)) return false;
    return switch (a) {
        .null => true,
        .bool => |x| x == b.bool,
        .string => |x| std.mem.eql(u8, x, b.string),
        .number_string => |x| std.mem.eql(u8, x, b.number_string),
        .array => |x| blk: {
            if (x.items.len != b.array.items.len) break :blk false;
            for (x.items, b.array.items) |p, q| if (!equal(p, q)) break :blk false;
            break :blk true;
        },
        .object => |x| blk: {
            if (x.count() != b.object.count()) break :blk false;
            var it = x.iterator();
            while (it.next()) |kv| {
                const other = b.object.get(kv.key_ptr.*) orelse break :blk false;
                if (!equal(kv.value_ptr.*, other)) break :blk false;
            }
            break :blk true;
        },
        else => false,
    };
}

// ------------------------------------------------------------------ writer

pub const Writer = struct {
    gpa: Allocator,
    out: std.ArrayList(u8) = .empty,

    pub fn init(gpa: Allocator) Writer {
        return .{ .gpa = gpa };
    }

    fn raw(w: *Writer, s: []const u8) Allocator.Error!void {
        try w.out.appendSlice(w.gpa, s);
    }

    fn byte(w: *Writer, b: u8) Allocator.Error!void {
        try w.out.append(w.gpa, b);
    }

    fn indent(w: *Writer, level: usize, width: usize) Allocator.Error!void {
        try w.byte('\n');
        try w.out.appendNTimes(w.gpa, ' ', level * width);
    }

    pub fn value(w: *Writer, v: Value, style: Style, width: usize, level: usize) Allocator.Error!void {
        switch (v) {
            .null => try w.raw("null"),
            .bool => |b| try w.raw(if (b) "true" else "false"),
            .integer => |i| try w.out.print(w.gpa, "{d}", .{i}),
            .float => |f| try writeFloat(w, f),
            .number_string => |s| try w.raw(s),
            .string => |s| try writeString(w, s),
            .array => |a| {
                if (a.items.len == 0) return w.raw("[]");
                try w.byte('[');
                for (a.items, 0..) |item, i| {
                    if (i > 0) try w.raw(if (style == .spaced) ", " else ",");
                    if (style == .pretty) try w.indent(level + 1, width);
                    try w.value(item, style, width, level + 1);
                }
                if (style == .pretty) try w.indent(level, width);
                try w.byte(']');
            },
            .object => |o| {
                if (o.count() == 0) return w.raw("{}");
                const keys = try w.gpa.alloc([]const u8, o.count());
                defer w.gpa.free(keys);
                for (o.keys(), 0..) |k, i| keys[i] = k;
                std.mem.sort([]const u8, keys, {}, lessThan);
                try w.byte('{');
                for (keys, 0..) |k, i| {
                    if (i > 0) try w.raw(if (style == .spaced) ", " else ",");
                    if (style == .pretty) try w.indent(level + 1, width);
                    try writeString(w, k);
                    try w.raw(if (style == .compact) ":" else ": ");
                    try w.value(o.get(k).?, style, width, level + 1);
                }
                if (style == .pretty) try w.indent(level, width);
                try w.byte('}');
            },
        }
    }
};

fn lessThan(_: void, a: []const u8, b: []const u8) bool {
    // Byte order of UTF-8 equals Python's code point order.
    return std.mem.order(u8, a, b) == .lt;
}

fn writeFloat(w: *Writer, f: f64) Allocator.Error!void {
    if (std.math.isNan(f)) return w.raw("NaN");
    if (std.math.isInf(f)) return w.raw(if (f > 0) "Infinity" else "-Infinity");
    if (@floor(f) == f and @abs(f) < 1e16) {
        // Python keeps the ".0" so a float stays a float when read back.
        return w.out.print(w.gpa, "{d}.0", .{@as(i64, @intFromFloat(f))});
    }
    try w.out.print(w.gpa, "{d}", .{f});
}

/// ensure_ascii escaping. Bytes that are not valid UTF-8 are written as
/// lone surrogates, which is what Python's surrogateescape strings produce.
fn writeString(w: *Writer, s: []const u8) Allocator.Error!void {
    try w.byte('"');
    var i: usize = 0;
    while (i < s.len) {
        const b = s[i];
        if (b < 0x80) {
            switch (b) {
                '"' => try w.raw("\\\""),
                '\\' => try w.raw("\\\\"),
                '\n' => try w.raw("\\n"),
                '\r' => try w.raw("\\r"),
                '\t' => try w.raw("\\t"),
                0x08 => try w.raw("\\b"),
                0x0c => try w.raw("\\f"),
                else => if (b < 0x20) try w.out.print(w.gpa, "\\u{x:0>4}", .{b}) else try w.byte(b),
            }
            i += 1;
            continue;
        }
        const len = std.unicode.utf8ByteSequenceLength(b) catch 0;
        const cp: ?u21 = if (len > 0 and i + len <= s.len) std.unicode.utf8Decode(s[i .. i + len]) catch null else null;
        if (cp) |code| {
            if (code >= 0x10000) {
                const v = code - 0x10000;
                try w.out.print(w.gpa, "\\u{x:0>4}\\u{x:0>4}", .{ 0xd800 + (v >> 10), 0xdc00 + (v & 0x3ff) });
            } else {
                try w.out.print(w.gpa, "\\u{x:0>4}", .{code});
            }
            i += len;
        } else {
            try w.out.print(w.gpa, "\\u{x:0>4}", .{0xdc00 + @as(u32, b)});
            i += 1;
        }
    }
    try w.byte('"');
}

/// True when Python's json.dumps would escape something in `s`.
pub fn needsEscape(s: []const u8) bool {
    for (s) |b| if (b < 0x20 or b >= 0x80 or b == '"' or b == '\\') return true;
    return false;
}

/// json.dumps(v, sort_keys=True, separators=(",", ":"))
pub fn canonical(gpa: Allocator, v: Value) Allocator.Error![]u8 {
    var w = Writer.init(gpa);
    try w.value(v, .compact, 0, 0);
    return w.out.toOwnedSlice(gpa);
}

/// json.dumps(v, sort_keys=True) with the default separators.
pub fn spaced(gpa: Allocator, v: Value) Allocator.Error![]u8 {
    var w = Writer.init(gpa);
    try w.value(v, .spaced, 0, 0);
    return w.out.toOwnedSlice(gpa);
}

/// json.dumps(v, indent=width, sort_keys=True)
pub fn pretty(gpa: Allocator, v: Value, width: usize) Allocator.Error![]u8 {
    var w = Writer.init(gpa);
    try w.value(v, .pretty, width, 0);
    return w.out.toOwnedSlice(gpa);
}

test "a float is an integer only when it fits one" {
    var arena = std.heap.ArenaAllocator.init(std.testing.allocator);
    defer arena.deinit();
    const v = try parse(arena.allocator(), "{\"a\":3.0,\"b\":1e300,\"c\":-1e300,\"d\":2.5,\"f\":9223372036854775808.0}");
    try std.testing.expectEqual(@as(?i64, 3), getInt(v, "a"));
    for ([_][]const u8{ "b", "c", "d", "f" }) |key| try std.testing.expectEqual(@as(?i64, null), getInt(v, key));
}

test "canonical matches Python json.dumps" {
    var arena = std.heap.ArenaAllocator.init(std.testing.allocator);
    defer arena.deinit();
    const a = arena.allocator();
    var v = object();
    try put(a, &v, "b", int(1));
    try put(a, &v, "a", try strArray(a, &.{ "x\"y", "é", "\x01", "😀", "\xff" }));
    try put(a, &v, "c", .null);
    try put(a, &v, "f", float(12.0));
    try put(a, &v, "g", float(0.5));
    try std.testing.expectEqualStrings(
        "{\"a\":[\"x\\\"y\",\"\\u00e9\",\"\\u0001\",\"\\ud83d\\ude00\",\"\\udcff\"],\"b\":1,\"c\":null,\"f\":12.0,\"g\":0.5}",
        try canonical(a, v),
    );
    try std.testing.expectEqualStrings("{\n  \"b\": [\n    1\n  ],\n  \"e\": {}\n}", try pretty(a, blk: {
        var p = object();
        var arr = array(a);
        try push(&arr, int(1));
        try put(a, &p, "b", arr);
        try put(a, &p, "e", object());
        break :blk p;
    }, 2));
}

/// Python's f"{x:.{places}f}": the exact binary value rounded half to even
/// (std.fmt rounds the shortest decimal instead, which differs on ties).
pub fn fixed(gpa: Allocator, x: f64, comptime places: u5) Allocator.Error![]u8 {
    const scale: u128 = comptime std.math.pow(u128, 10, places);
    const neg = x < 0;
    const a = @abs(x);
    var q: u128 = 0;
    if (a != 0) {
        const bits: u64 = @bitCast(a);
        const exp_bits: i32 = @intCast((bits >> 52) & 0x7ff);
        const frac: u64 = bits & ((1 << 52) - 1);
        const m: u128 = if (exp_bits == 0) frac else frac | (1 << 52);
        const e: i32 = (if (exp_bits == 0) -1074 else exp_bits - 1075);
        if (e >= 0) {
            q = (m << @intCast(@min(e, 60))) * scale;
        } else {
            const k: u32 = @intCast(-e);
            const num = m * scale;
            if (k < 128) {
                q = num >> @intCast(k);
                const rem = num & ((@as(u128, 1) << @intCast(k)) - 1);
                const half = @as(u128, 1) << @intCast(k - 1);
                if (rem > half or (rem == half and q & 1 == 1)) q += 1;
            }
        }
    }
    const whole = q / scale;
    const part = q % scale;
    if (places == 0) return std.fmt.allocPrint(gpa, "{s}{d}", .{ if (neg and q != 0) "-" else "", whole });
    return std.fmt.allocPrint(gpa, "{s}{d}.{d:0>" ++ std.fmt.comptimePrint("{d}", .{places}) ++ "}", .{ if (neg and q != 0) "-" else "", whole, part });
}

test "fixed matches Python formatting" {
    var arena = std.heap.ArenaAllocator.init(std.testing.allocator);
    defer arena.deinit();
    const a = arena.allocator();
    try std.testing.expectEqualStrings("10.06", try fixed(a, 10.065, 2));
    try std.testing.expectEqualStrings("0.12", try fixed(a, 0.125, 2));
    try std.testing.expectEqualStrings("508", try fixed(a, 507.5, 0));
    try std.testing.expectEqualStrings("2", try fixed(a, 2.5, 0));
    try std.testing.expectEqualStrings("1234.6", try fixed(a, 1234.56, 1));
    try std.testing.expectEqualStrings("0.00", try fixed(a, 0, 2));
}
