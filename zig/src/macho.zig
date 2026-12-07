//! Rewrite paths in a linked Mach-O's symbol strings and re-sign it.
//!
//! With split-debuginfo=unpacked (Cargo's default on macOS) a binary keeps
//! no DWARF: its debug map (N_OSO stabs) names the object files and rlibs
//! it was linked from, by absolute path. A binary restored into another
//! checkout must name that checkout's files, or debuggers lose line
//! information. String lengths change, so the string table is rebuilt and
//! the ad-hoc signature that covers it is regenerated.
const std = @import("std");
const Allocator = std.mem.Allocator;
const Sha256 = std.crypto.hash.sha2.Sha256;

pub const Error = error{Unsupported} || Allocator.Error;

pub const Pair = struct { from: []const u8, to: []const u8 };

const MH_MAGIC_64 = 0xfeedfacf;
const LC_SEGMENT_64 = 0x19;
const LC_SYMTAB = 0x2;
const LC_CODE_SIGNATURE = 0x1d;
const CPU_TYPE_ARM64 = 0x0100000c;
const CSMAGIC_EMBEDDED_SIGNATURE = 0xfade0cc0;
const CSMAGIC_CODEDIRECTORY = 0xfade0c02;
const CD_HEADER = 88; // CodeDirectory fields up to execSegFlags (version 0x20400)

pub fn isMachO(data: []const u8) bool {
    return data.len >= 32 and std.mem.readInt(u32, data[0..4], .little) == MH_MAGIC_64;
}

fn le32(data: []const u8, at: usize) Error!u32 {
    if (at + 4 > data.len) return error.Unsupported;
    return std.mem.readInt(u32, data[at..][0..4], .little);
}

fn be32(data: []const u8, at: usize) Error!u32 {
    if (at + 4 > data.len) return error.Unsupported;
    return std.mem.readInt(u32, data[at..][0..4], .big);
}

fn alignUp(x: usize, a: usize) usize {
    return (x + a - 1) / a * a;
}

const Layout = struct {
    linkedit: usize, // offset of the __LINKEDIT segment command
    symtab: usize,
    signature: ?usize = null,
    page: usize,
};

fn layout(data: []const u8) Error!Layout {
    if (!isMachO(data)) return error.Unsupported;
    const ncmds = try le32(data, 16);
    const cpu = try le32(data, 4);
    var at: usize = 32;
    var l = Layout{ .linkedit = 0, .symtab = 0, .page = if (cpu == CPU_TYPE_ARM64) 0x4000 else 0x1000 };
    for (0..ncmds) |_| {
        const cmd = try le32(data, at);
        const size = try le32(data, at + 4);
        if (size < 8) return error.Unsupported;
        switch (cmd) {
            LC_SEGMENT_64 => if (at + 24 <= data.len and std.mem.eql(u8, std.mem.sliceTo(data[at + 8 .. at + 24], 0), "__LINKEDIT")) {
                l.linkedit = at;
            },
            LC_SYMTAB => l.symtab = at,
            LC_CODE_SIGNATURE => l.signature = at,
            else => {},
        }
        at += size;
    }
    if (l.linkedit == 0 or l.symtab == 0) return error.Unsupported;
    return l;
}

/// The string, without its NUL, that a symbol's n_strx points at.
fn stringAt(table: []const u8, offset: u32) Error![]const u8 {
    if (offset >= table.len) return error.Unsupported;
    return std.mem.sliceTo(table[offset..], 0);
}

fn replaceAll(gpa: Allocator, s: []const u8, pairs: []const Pair) Allocator.Error![]const u8 {
    var out = s;
    for (pairs) |p| {
        if (p.from.len == 0) continue;
        if (std.mem.indexOf(u8, out, p.from) != null) out = try std.mem.replaceOwned(u8, gpa, out, p.from, p.to);
    }
    return out;
}

/// Whether any symbol string contains one of `needles`.
pub fn stringsContain(data: []const u8, needles: []const []const u8) Error!bool {
    const l = try layout(data);
    const stroff = try le32(data, l.symtab + 16);
    const strsize = try le32(data, l.symtab + 20);
    if (@as(usize, stroff) + strsize > data.len) return error.Unsupported;
    const table = data[stroff..][0..strsize];
    for (needles) |n| if (n.len > 0 and std.mem.indexOf(u8, table, n) != null) return true;
    return false;
}

/// A copy of `data` with every pair replaced in the symbol strings, the
/// string table rebuilt and, when the input was signed, a fresh ad-hoc
/// signature. Anything but a thin, ld64-shaped 64-bit Mach-O whose
/// __LINKEDIT ends with the string table and an optional single
/// CodeDirectory is refused.
pub fn relocate(gpa: Allocator, data: []const u8, pairs: []const Pair) Error![]u8 {
    const l = try layout(data);
    const symoff = try le32(data, l.symtab + 8);
    const nsyms = try le32(data, l.symtab + 12);
    const stroff: usize = try le32(data, l.symtab + 16);
    const strsize: usize = try le32(data, l.symtab + 20);
    if (stroff + strsize > data.len or @as(usize, symoff) + @as(usize, nsyms) * 16 > stroff) return error.Unsupported;
    const linkedit_off: usize = @intCast(std.mem.readInt(u64, data[l.linkedit + 40 ..][0..8], .little));
    const linkedit_size: usize = @intCast(std.mem.readInt(u64, data[l.linkedit + 48 ..][0..8], .little));
    if (linkedit_off + linkedit_size != data.len) return error.Unsupported;

    var sig_off: usize = data.len;
    var cd: ?[]const u8 = null;
    if (l.signature) |s| {
        sig_off = try le32(data, s + 8);
        const sig_size: usize = try le32(data, s + 12);
        if (sig_off + sig_size != data.len) return error.Unsupported;
        const blob = data[sig_off..];
        if (try be32(blob, 0) != CSMAGIC_EMBEDDED_SIGNATURE or try be32(blob, 8) != 1 or try be32(blob, 12) != 0)
            return error.Unsupported;
        const cd_off = try be32(blob, 16);
        const dir = blob[cd_off..];
        if (try be32(dir, 0) != CSMAGIC_CODEDIRECTORY) return error.Unsupported;
        const version = try be32(dir, 8);
        const hash_off = try be32(dir, 16);
        // Only what ld64 writes for an ad-hoc linker signature.
        if (version < 0x20400 or try be32(dir, 24) != 0 or dir.len < CD_HEADER or dir[36] != 32 or dir[37] != 2 or dir[39] != 12)
            return error.Unsupported;
        if (hash_off < CD_HEADER or hash_off > dir.len) return error.Unsupported;
        cd = dir[0..hash_off];
    }
    // Only padding may sit between the string table and the signature.
    if (stroff + strsize > sig_off or sig_off - (stroff + strsize) >= 16) return error.Unsupported;

    const old = data[stroff..][0..strsize];
    // Strings that change are blanked where they were and appended after
    // the rest, so every other string keeps its offset. A restored binary
    // then differs from the stored one only in its load commands, the
    // path symbols, the end of the string table and the signature: a clone
    // of the stored blob shares everything else.
    const blanked = try gpa.dupe(u8, old);
    const symbols = try gpa.dupe(u8, data[symoff..][0 .. @as(usize, nsyms) * 16]);
    // Offsets 0 and 1 (" \0" from ld64) stay where symbols expect them.
    const keep = @min(old.len, 2);
    const Moved = struct { index: usize, text: []const u8 };
    var moved: std.ArrayList(Moved) = .empty;
    var is_moved = try std.DynamicBitSetUnmanaged.initEmpty(gpa, nsyms);
    for (0..nsyms) |i| {
        const strx = std.mem.readInt(u32, symbols[i * 16 ..][0..4], .little);
        if (strx < keep) continue;
        const s = try stringAt(old, strx);
        const text = try replaceAll(gpa, s, pairs);
        if (text.ptr == s.ptr) continue;
        try moved.append(gpa, .{ .index = i, .text = text });
        is_moved.set(i);
        @memset(blanked[strx..][0..s.len], 0);
    }
    // A symbol that kept its string must not point into a blanked one
    // (ld64 does not share suffixes, but nothing else is understood).
    for (0..nsyms) |i| {
        const strx = std.mem.readInt(u32, symbols[i * 16 ..][0..4], .little);
        if (strx >= keep and !is_moved.isSet(i) and old[strx] != 0 and blanked[strx] == 0) return error.Unsupported;
    }
    var prefix_end = blanked.len;
    while (prefix_end > keep and blanked[prefix_end - 1] == 0) prefix_end -= 1;
    var table: std.ArrayList(u8) = .empty;
    try table.appendSlice(gpa, blanked[0..prefix_end]);
    if (prefix_end > keep) try table.append(gpa, 0);
    var seen: std.StringHashMapUnmanaged(u32) = .empty;
    for (moved.items) |m| {
        const at = seen.get(m.text) orelse blk: {
            const pos: u32 = @intCast(table.items.len);
            try table.appendSlice(gpa, m.text);
            try table.append(gpa, 0);
            try seen.put(gpa, m.text, pos);
            break :blk pos;
        };
        std.mem.writeInt(u32, symbols[m.index * 16 ..][0..4], at, .little);
    }
    while (table.items.len % 8 != 0) try table.append(gpa, 0);

    var out: std.ArrayList(u8) = .empty;
    try out.appendSlice(gpa, data[0..stroff]);
    @memcpy(out.items[symoff..][0..symbols.len], symbols);
    std.mem.writeInt(u32, out.items[l.symtab + 20 ..][0..4], @intCast(table.items.len), .little);
    try out.appendSlice(gpa, table.items);
    if (cd) |dir| {
        while (out.items.len % 16 != 0) try out.append(gpa, 0);
        const limit = out.items.len;
        const slots = (limit + 4095) / 4096;
        const cd_len = dir.len + slots * 32;
        const sig_len = 20 + cd_len;
        var sig: std.ArrayList(u8) = .empty;
        try appendBe(gpa, &sig, CSMAGIC_EMBEDDED_SIGNATURE);
        try appendBe(gpa, &sig, @intCast(sig_len));
        try appendBe(gpa, &sig, 1);
        try appendBe(gpa, &sig, 0); // CSSLOT_CODEDIRECTORY
        try appendBe(gpa, &sig, 20);
        const cd_at = sig.items.len;
        try sig.appendSlice(gpa, dir);
        std.mem.writeInt(u32, sig.items[cd_at + 4 ..][0..4], @intCast(cd_len), .big);
        std.mem.writeInt(u32, sig.items[cd_at + 28 ..][0..4], @intCast(slots), .big);
        std.mem.writeInt(u32, sig.items[cd_at + 32 ..][0..4], @intCast(limit), .big);
        // Load commands are hashed too: point them at the new signature first.
        const s = l.signature.?;
        std.mem.writeInt(u32, out.items[s + 8 ..][0..4], @intCast(limit), .little);
        std.mem.writeInt(u32, out.items[s + 12 ..][0..4], @intCast(sig_len), .little);
        setLinkedit(out.items, l, linkedit_off, limit + sig_len);
        var page: usize = 0;
        while (page < limit) : (page += 4096) {
            var digest: [32]u8 = undefined;
            Sha256.hash(out.items[page..@min(page + 4096, limit)], &digest, .{});
            try sig.appendSlice(gpa, &digest);
        }
        try out.appendSlice(gpa, sig.items);
    } else {
        setLinkedit(out.items, l, linkedit_off, out.items.len);
    }
    return out.toOwnedSlice(gpa);
}

fn setLinkedit(out: []u8, l: Layout, linkedit_off: usize, end: usize) void {
    const size = end - linkedit_off;
    std.mem.writeInt(u64, out[l.linkedit + 48 ..][0..8], size, .little);
    std.mem.writeInt(u64, out[l.linkedit + 32 ..][0..8], alignUp(size, l.page), .little);
}

fn appendBe(gpa: Allocator, list: *std.ArrayList(u8), v: u32) Allocator.Error!void {
    var b: [4]u8 = undefined;
    std.mem.writeInt(u32, &b, v, .big);
    try list.appendSlice(gpa, &b);
}

test "refuses what it does not understand" {
    try std.testing.expectError(error.Unsupported, relocate(std.testing.allocator, "not a binary at all, clearly not", &.{}));
}
