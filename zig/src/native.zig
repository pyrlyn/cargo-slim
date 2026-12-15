//! Cache of the objects that build scripts compile with a C or C++
//! compiler. Cargo runs a build script again in every checkout and the
//! script compiles the same sources again; the unit cache never sees it.
//!
//! `cargo-slim --cc-cache` puts `cc`, `clang`, `gcc` and their C++ names
//! first on PATH as links to `cargo-slim-cc`. A compile it understands is
//! keyed by the compiler's report of itself, the options that reach code
//! generation, the preprocessed source and the bytes of every file the
//! preprocessor read. Anything else goes to the real compiler untouched.
const std = @import("std");
const sys = @import("sys.zig");
const json = @import("json.zig");
const clone = @import("clone.zig");
const cache = @import("cache.zig");
const Allocator = std.mem.Allocator;
const Value = json.Value;
const Sha256 = std.crypto.hash.sha2.Sha256;

/// The directory of links, named so that every Cargo Slim process can take
/// it off PATH again before it starts a compiler.
pub const SHIMS_ENV = "CARGO_SLIM_CC_SHIMS";
pub const TOOL = "cargo-slim-cc";
pub const NAMES = [_][]const u8{ "cc", "c++", "gcc", "g++", "clang", "clang++" };

const KEY_VERSION = "cargo-slim cc 1";
const SOURCE_EXTENSIONS = [_][]const u8{ ".c", ".cc", ".cpp", ".cxx", ".c++", ".C", ".cp" };

// Options whose whole effect is in the preprocessed text, so they stay out
// of the key: an include path differs between checkouts when it names the
// build directory, yet the headers found are the same.
const CPP_SHORT = "DUIF";
const CPP_SEPARATE = [_][]const u8{ "-include", "-imacros" };
const CPP_EITHER = [_][]const u8{ "-iquote", "-isystem", "-idirafter", "-iframework" };

const KEYED_VALUE = [_][]const u8{ "-isysroot", "--sysroot", "-target", "-arch", "--param" };
const KEYED_EXACT = [_][]const u8{
    "-pipe",        "-pthread",      "-w",            "-ansi",   "-pedantic",          "-pedantic-errors",
    "-nostdinc",    "-nostdinc++",   "-nostdlibinc",  "-undef",  "-Qunused-arguments", "-integrated-as",
    "-nobuiltininc", "-trigraphs",   "-no-integrated-as",
};
const KEYED_PREFIX = [_][]const u8{ "--target=", "--sysroot=", "-std=", "--std=", "-stdlib=", "-O" };

// Options that name a file the preprocessor does not read, write a second
// output, or put something in the object that is not in the key. `-g3`
// records every macro, used or not; the preprocessed text shows only uses.
const G_DENY = [_][]const u8{ "-gsplit-dwarf", "-gtoggle", "-gen-", "-gcc-", "-gmodules", "-grecord", "-g3", "-ggdb3" };
const M_DENY = [_][]const u8{ "-mllvm", "-module", "-multi" };
const F_DENY = [_][]const u8{
    "profile",          "coverage",          "test-coverage",    "branch-probabilities",     "auto-profile",
    "cs-profile",       "plugin",            "pass-plugin",      "module",                   "cxx-modules",
    "implicit-module",  "build-session",     "prebuilt-",        "pch",                      "time-trace",
    "time-report",      "xray",              "opt-info",         "save-optimization-record", "optimization-record",
    "dump",             "stack-usage",       "callgraph-info",   "repo",                     "thinlto-index",
    "crash-diagnostics", "depfile-entry",    "memory-profile",   "proc-stat-report",         "stats-file",
    "embed-",           "offload",           "openmp-targets",   "debug-pass",               "diagnostics-format",
    "sanitize-coverage", "record",           "debug-macro",      "diagnostics-add-output",
};

// Variables a compiler reads that change the object or its diagnostics.
// A build script's environment names the checkout all over (OUT_DIR,
// CARGO_MANIFEST_DIR), so unlike a rustc unit's it cannot be keyed whole.
const KEY_ENV = [_][]const u8{
    "SDKROOT",       "DEVELOPER_DIR",      "TOOLCHAINS",        "COMPILER_PATH",         "GCC_EXEC_PREFIX",
    "CPATH",         "C_INCLUDE_PATH",     "CPLUS_INCLUDE_PATH", "OBJC_INCLUDE_PATH",    "OBJCPLUS_INCLUDE_PATH",
    "LANG",          "LC_ALL",             "LC_MESSAGES",       "LC_CTYPE",              "SOURCE_DATE_EPOCH",
};
const KEY_ENV_SUFFIX = "_DEPLOYMENT_TARGET";
// Variables that add an output or rewrite the command line.
const REFUSED_ENV = [_][]const u8{
    "DEPENDENCIES_OUTPUT", "SUNPRO_DEPENDENCIES", "CC_PRINT_OPTIONS",  "CC_PRINT_HEADERS", "CC_LOG_DIAGNOSTICS",
    "CC_PRINT_PROC_STAT",  "RC_DEBUG_OPTIONS",    "RC_DEBUG_PREFIX_MAP", "GCC_COMPARE_DEBUG",
};
const REFUSED_ENV_PREFIX = "CCC_";

pub const Error = cache.Error || clone.Error;

fn member(list: []const []const u8, s: []const u8) bool {
    for (list) |x| if (std.mem.eql(u8, x, s)) return true;
    return false;
}

fn startsWithAny(list: []const []const u8, s: []const u8) bool {
    for (list) |x| if (std.mem.startsWith(u8, s, x)) return true;
    return false;
}

// ------------------------------------------------------------------ command line

pub const Plan = struct {
    source: []const u8,
    object: []const u8,
    /// What reaches the key from the command line.
    keyed: []const []const u8,
    /// The same command, preprocessing instead of compiling.
    preprocess: []const []const u8,
};

fn keyedFlag(a: []const u8) bool {
    if (member(&KEYED_EXACT, a) or startsWithAny(&KEYED_PREFIX, a)) return true;
    // -Wa, -Wl, and -Wp, hand text to another program.
    if (std.mem.startsWith(u8, a, "-W")) return a.len < 4 or a[3] != ',';
    if (std.mem.startsWith(u8, a, "-m")) return !startsWithAny(&M_DENY, a);
    if (std.mem.startsWith(u8, a, "-g")) return !startsWithAny(&G_DENY, a);
    if (std.mem.startsWith(u8, a, "-f")) {
        var name = a[2..];
        if (std.mem.startsWith(u8, name, "no-")) name = name[3..];
        return !startsWithAny(&F_DENY, name) and std.mem.indexOf(u8, name, "list=") == null;
    }
    return false;
}

/// How many arguments a preprocessor option takes up at `args[i]`, or 0.
fn cppOption(args: []const []const u8, i: usize) usize {
    const a = args[i];
    if (a.len >= 2 and a[0] == '-' and std.mem.indexOfScalar(u8, CPP_SHORT, a[1]) != null) return if (a.len == 2) 2 else 1;
    if (member(&CPP_SEPARATE, a) or member(&CPP_EITHER, a)) return 2;
    if (startsWithAny(&CPP_EITHER, a)) return 1;
    return 0;
}

/// A single compile of one C or C++ source to one object, written with
/// options this cache knows the meaning of. Everything else is refused: a
/// compile that is passed on costs nothing, a wrong hit breaks a build.
pub fn plan(gpa: Allocator, args: []const []const u8) (Allocator.Error || error{Ineligible})!Plan {
    // Links and version probes, most of what a build runs: not worth a log line.
    if (!member(args, "-c")) return cache.ineligible("not-compile");
    var keyed: std.ArrayList([]const u8) = .empty;
    var pre: std.ArrayList([]const u8) = .empty;
    var source: ?[]const u8 = null;
    var object: ?[]const u8 = null;
    var arches: usize = 0;
    var i: usize = 0;
    while (i < args.len) : (i += 1) {
        const a = args[i];
        if (std.mem.eql(u8, a, "-c")) continue;
        if (std.mem.eql(u8, a, "-o")) {
            i += 1;
            if (i == args.len) return cache.ineligible("unsupported-arg");
            object = args[i];
        } else if (std.mem.startsWith(u8, a, "-o")) {
            object = a[2..];
        } else if (a.len < 2 or a[0] != '-') {
            // "-" alone is standard input.
            if (a.len < 2 and (a.len == 0 or a[0] == '-')) return cache.ineligible("unsupported-arg");
            if (source != null) return cache.ineligible("several-sources");
            source = a;
            try pre.append(gpa, a);
        } else if (cppOption(args, i) != 0) {
            const n = cppOption(args, i);
            if (i + n > args.len) return cache.ineligible("unsupported-arg");
            try pre.appendSlice(gpa, args[i .. i + n]);
            i += n - 1;
        } else if (member(&KEYED_VALUE, a)) {
            if (i + 1 == args.len) return cache.ineligible("unsupported-arg");
            if (std.mem.eql(u8, a, "-arch")) arches += 1;
            try keyed.appendSlice(gpa, args[i .. i + 2]);
            try pre.appendSlice(gpa, args[i .. i + 2]);
            i += 1;
        } else if (keyedFlag(a)) {
            try keyed.append(gpa, a);
            try pre.append(gpa, a);
        } else return cache.ineligible("unsupported-arg");
    }
    // A universal object cannot be preprocessed in one run.
    if (arches > 1) return cache.ineligible("unsupported-arg");
    const src = source orelse return cache.ineligible("no-source");
    if (!member(&SOURCE_EXTENSIONS, std.fs.path.extension(src))) return cache.ineligible("unsupported-source");
    const obj = object orelse return cache.ineligible("no-output");
    if (obj.len == 0 or std.mem.eql(u8, obj, "-")) return cache.ineligible("no-output");
    // -v makes the compiler report itself in the same run.
    try pre.appendSlice(gpa, &.{ "-E", "-v" });
    return .{ .source = src, .object = obj, .keyed = keyed.items, .preprocess = pre.items };
}

pub fn checkEnv(env: sys.Env) error{Ineligible}!void {
    var it = env.map.iterator();
    while (it.next()) |kv| {
        const name = kv.key_ptr.*;
        if (member(&REFUSED_ENV, name) or std.mem.startsWith(u8, name, REFUSED_ENV_PREFIX)) return cache.ineligible("unsupported-env");
    }
}

// ------------------------------------------------------------------ the real compiler

fn sameDir(a: []const u8, b: []const u8) bool {
    return std.mem.eql(u8, std.mem.trimEnd(u8, a, "/"), std.mem.trimEnd(u8, b, "/"));
}

/// PATH without the directory of links.
pub fn withoutShims(gpa: Allocator, path: []const u8, shims: []const u8) Allocator.Error![]const u8 {
    var kept: std.ArrayList([]const u8) = .empty;
    var it = std.mem.splitScalar(u8, path, ':');
    while (it.next()) |dir| if (!sameDir(dir, shims)) try kept.append(gpa, dir);
    return std.mem.join(gpa, ":", kept.items);
}

/// Take the links off PATH for this process and all it starts. A rustc
/// unit's key then holds the PATH the user set, and whatever a compiler
/// looks up by name is the real program.
pub fn dropShims(gpa: Allocator, env: *sys.Env) (sys.Error || Allocator.Error)!void {
    const shims = env.get(SHIMS_ENV) orelse return;
    const path = env.get("PATH") orelse return;
    const cleaned = try withoutShims(gpa, path, shims);
    try env.put(gpa, "PATH", cleaned);
    try sys.setEnv(gpa, "PATH", cleaned);
}

/// The first `name` on PATH that is not this program under another name.
pub fn realCompiler(gpa: Allocator, env: sys.Env, name: []const u8, self: []const u8) ?[]const u8 {
    const path = env.get("PATH") orelse return null;
    var it = std.mem.splitScalar(u8, path, ':');
    while (it.next()) |dir| {
        const full = std.fs.path.join(gpa, &.{ if (dir.len == 0) "." else dir, name }) catch return null;
        const s = sys.stat(full) catch continue;
        if (!s.isReg() or s.mode & 0o111 == 0) continue;
        const resolved = sys.realpath(gpa, full) catch continue;
        if (!std.mem.eql(u8, resolved, self)) return full;
    }
    return null;
}

/// Make `<store>/shims` hold a link to `tool` under every compiler name.
pub fn installShims(gpa: Allocator, store: cache.Store, tool: []const u8) Error![]const u8 {
    const dir = try store.path(&.{"shims"});
    try sys.mkdirOk(dir, 0o700);
    for (NAMES) |name| {
        const link = try std.fs.path.join(gpa, &.{ dir, name });
        if (sys.readLink(gpa, link)) |target| {
            if (std.mem.eql(u8, target, tool)) continue;
        } else |_| {}
        // Renamed into place: a build running now never finds the name gone.
        const tmp = try store.tmpPath(name);
        defer sys.unlinkIfExists(tmp);
        try sys.symlink(tool, tmp);
        try sys.rename(tmp, link);
    }
    return dir;
}

// ------------------------------------------------------------------ keys

const Input = struct {
    path: []const u8,
    before: sys.Stat = undefined,
    digest: ?[64]u8 = null,
};

fn hashInput(input: *Input) void {
    const fd = sys.openRead(input.path, false) catch return;
    defer sys.close(fd);
    input.before = sys.fstat(fd) catch return;
    input.digest = clone.hashFd(fd) catch return;
}

pub const Lookup = struct {
    key: [64]u8,
    entry_path: []const u8,
    entry: ?Value,
    inputs: []const Input,
    /// When the compiler was started before the inputs were hashed.
    compiling_since: ?i128 = null,
    hint: ?[]const u8 = null,
};

/// Where a stored compile leaves a note of this source, these options and
/// this directory. Without one the compile is almost surely new, and the
/// compiler can start at once instead of after the preprocessor.
pub fn hintPath(gpa: Allocator, store: cache.Store, real: []const u8, p: Plan, cwd: []const u8) Error![]const u8 {
    var h = Sha256.init(.{});
    field(&h, KEY_VERSION ++ " hint");
    field(&h, try sys.realpath(gpa, real));
    for (p.keyed) |a| field(&h, a);
    field(&h, cwd);
    field(&h, &try clone.hashFile(p.source, false));
    var digest: [32]u8 = undefined;
    h.final(&digest);
    const hex = std.fmt.bytesToHex(digest, .lower);
    return store.path(&.{ "hints", hex[0..2], &hex });
}

/// What `-v` prints before the command it runs: version, target, where the
/// compiler is installed. On macOS `/usr/bin/cc` never changes while the
/// Xcode behind it does, so the file's own identity would not do.
fn identity(stderr: []const u8) []const u8 {
    var end: usize = 0;
    var it = std.mem.splitScalar(u8, stderr, '\n');
    while (it.next()) |line| {
        if (line.len == 0 or line[0] == ' ' or line[0] == '"' or std.mem.startsWith(u8, line, "COLLECT_GCC_OPTIONS")) break;
        // A warning ahead of the report would make the key depend on it.
        if (std.mem.indexOf(u8, line, "warning:") != null or std.mem.indexOf(u8, line, "error:") != null) return "";
        end = @min(stderr.len, end + line.len + 1);
    }
    return stderr[0..end];
}

/// The files named by the line markers of preprocessed text, in order of
/// first appearance: `# 12 "dir/file.h" 1 3`.
fn markerFiles(gpa: Allocator, text: []const u8) Allocator.Error![]const []const u8 {
    var seen: std.StringArrayHashMapUnmanaged(void) = .empty;
    var it = std.mem.splitScalar(u8, text, '\n');
    while (it.next()) |line| {
        if (!std.mem.startsWith(u8, line, "# ")) continue;
        const open = std.mem.indexOfScalar(u8, line, '"') orelse continue;
        if (std.mem.trim(u8, line[2..open], "0123456789 ").len != 0) continue;
        var name: std.ArrayList(u8) = .empty;
        var i = open + 1;
        while (i < line.len and line[i] != '"') : (i += 1) {
            if (line[i] != '\\' or i + 1 == line.len) {
                try name.append(gpa, line[i]);
            } else if (line[i + 1] >= '0' and line[i + 1] <= '7' and i + 3 < line.len) {
                try name.append(gpa, std.fmt.parseInt(u8, line[i + 1 .. i + 4], 8) catch '?');
                i += 3;
            } else {
                i += 1;
                try name.append(gpa, line[i]);
            }
        }
        // <built-in>, <command line>, and GCC's "/working/dir//".
        if (name.items.len == 0 or name.items[0] == '<' or name.items[name.items.len - 1] == '/') continue;
        try seen.put(gpa, name.items, {});
    }
    return seen.keys();
}

fn field(h: *Sha256, data: []const u8) void {
    var len: [8]u8 = undefined;
    std.mem.writeInt(u64, &len, data.len, .little);
    h.update(&len);
    h.update(data);
}

/// Preprocess, derive the key and look the entry up.
pub fn lookup(gpa: Allocator, store: cache.Store, real: []const u8, p: Plan, env: sys.Env, cwd: []const u8) Error!Lookup {
    var argv: std.ArrayList([]const u8) = .empty;
    try argv.append(gpa, real);
    try argv.appendSlice(gpa, p.preprocess);
    const pre = try sys.run(gpa, argv.items, .{});
    // The compile itself will say what is wrong.
    if (pre.code != 0) return cache.ineligible("preprocess-failed");
    const report = identity(pre.stderr);
    if (report.len == 0) return cache.ineligible("compiler-identity");
    var h = Sha256.init(.{});
    field(&h, KEY_VERSION);
    field(&h, try sys.realpath(gpa, real));
    field(&h, report);
    field(&h, std.mem.asBytes(&@as(u64, p.keyed.len)));
    for (p.keyed) |a| field(&h, a);
    // Debug info records the directory the compiler ran in.
    field(&h, cwd);
    for (KEY_ENV) |name| if (env.get(name)) |v| {
        field(&h, name);
        field(&h, v);
    };
    var targets: std.ArrayList([]const u8) = .empty;
    var it = env.map.iterator();
    while (it.next()) |kv| if (std.mem.endsWith(u8, kv.key_ptr.*, KEY_ENV_SUFFIX)) try targets.append(gpa, kv.key_ptr.*);
    std.mem.sort([]const u8, targets.items, {}, sys.lessThan);
    for (targets.items) |name| {
        field(&h, name);
        field(&h, env.get(name).?);
    }
    field(&h, &cache.sha256Hex(pre.stdout));
    // The text keeps no comment, unused macro or run of spaces, but debug
    // info has line and column numbers: the bytes themselves are keyed too.
    const names = try markerFiles(gpa, pre.stdout);
    const inputs = try gpa.alloc(Input, names.len);
    for (names, inputs) |name, *input| input.* = .{ .path = name };
    // A source reads a hundred headers before its first own line.
    sys.forEachParallel(Input, inputs, hashInput);
    for (inputs) |input| field(&h, &(input.digest orelse return cache.ineligible("input-missing")));
    var digest: [32]u8 = undefined;
    h.final(&digest);
    const key = std.fmt.bytesToHex(digest, .lower);
    const file = try std.fs.path.join(gpa, &.{ try store.entryDir(&key), VARIANT ++ ".json" });
    var entry = cache.loadEntry(store, file);
    if (entry) |e| if (json.get(e, "outputs").?.array.items.len != 1) {
        store.quarantine(file, "entry");
        entry = null;
    };
    return .{ .key = key, .entry_path = file, .entry = entry, .inputs = inputs };
}

// `cargo-slim-store verify` derives an entry's file name from the paths,
// inputs and variables it pins; these entries pin none, the key holds all.
const VARIANT = blk: {
    @setEvalBranchQuota(20000);
    var d: [32]u8 = undefined;
    Sha256.hash("[{},[],{}]", &d, .{});
    const hex = std.fmt.bytesToHex(d, .lower);
    break :blk hex[0..32].*;
};

// ------------------------------------------------------------------ restore and store

pub const Restored = struct { bytes: u64, method: clone.Method };

fn readBlob(gpa: Allocator, store: cache.Store, digest: []const u8) Error![]const u8 {
    const blob = try store.objectPath(digest);
    const data = try sys.readFile(gpa, blob);
    if (!std.mem.eql(u8, &cache.sha256Hex(data), digest)) {
        store.quarantine(blob, "blob");
        return error.DigestMismatch;
    }
    return data;
}

/// Put the object where the compiler would have, then say what it said.
pub fn restore(gpa: Allocator, store: cache.Store, entry: Value, p: Plan, out_fd: c_int, err_fd: c_int) Error!Restored {
    const held = store.hold();
    defer if (held) |fd| sys.close(fd);
    const output = json.get(entry, "outputs").?.array.items[0];
    const digest = json.getStr(output, "sha256").?;
    var streams: [2][]const u8 = .{ "", "" };
    for ([_][]const u8{ "stdout", "stderr" }, &streams) |name, *data| {
        if (json.getStr(entry, name)) |d| data.* = try readBlob(gpa, store, d);
    }
    const blob = try store.objectPath(digest);
    const tmp = try cache.siblingTmp(gpa, p.object);
    defer sys.unlinkIfExists(tmp);
    const method = clone.materializeVerified(blob, tmp, digest, false) catch |err| {
        if (err == error.DigestMismatch) store.quarantine(blob, "blob");
        return err;
    };
    // A clone has the blob's read-only mode.
    try sys.chmod(tmp, @intCast(json.getInt(output, "mode").? & 0o777));
    try sys.rename(tmp, p.object);
    try sys.writeAll(out_fd, streams[0]);
    try sys.writeAll(err_fd, streams[1]);
    return .{ .bytes = @intCast(json.getInt(output, "size").?), .method = method };
}

pub const Inserted = struct { bytes: u64, method: []const u8 };

/// Store the object the compiler just wrote and what it printed.
pub fn insert(gpa: Allocator, store: cache.Store, look: Lookup, p: Plan, stdout: []const u8, stderr: []const u8, compile_ms: f64) Error!Inserted {
    const held = store.hold();
    defer if (held) |fd| sys.close(fd);
    // The compiler read these after they were hashed: any write in between
    // moved ctime, and the object may hold bytes the key does not.
    for (look.inputs) |input| {
        const now = sys.stat(input.path) catch return cache.ineligible("input-missing");
        if (!clone.unchanged(input.before, now)) return cache.ineligible("input-modified");
        // A compiler already running may have read the bytes from before.
        if (look.compiling_since) |since| if (input.before.mtime_ns >= since or input.before.ctime_ns >= since)
            return cache.ineligible("input-modified");
    }
    const fd = sys.openRead(p.object, true) catch return cache.ineligible("output-missing");
    defer sys.close(fd);
    const before = try sys.fstat(fd);
    if (!before.isReg()) return cache.ineligible("output-kind");
    const data = try sys.readFd(gpa, fd);
    const digest = cache.sha256Hex(data);
    if (!clone.unchanged(before, try sys.fstat(fd))) return cache.ineligible("output-changed");
    const method = try store.putBlob(data, &digest, .{ .fd = fd, .before = before }, null);
    var stream_digests: [2]Value = .{ .null, .null };
    for ([_][]const u8{ stdout, stderr }, &stream_digests) |text, *slot| {
        if (text.len == 0) continue;
        const d = try gpa.dupe(u8, &cache.sha256Hex(text));
        _ = try store.putBlob(text, d, null, null);
        slot.* = json.str(d);
    }
    var output = json.object();
    try json.put(gpa, &output, "name", json.str("object"));
    try json.put(gpa, &output, "sha256", json.str(try gpa.dupe(u8, &digest)));
    try json.put(gpa, &output, "mode", json.int(before.mode & 0o777));
    try json.put(gpa, &output, "size", json.int(data.len));
    var outputs = json.array(gpa);
    try json.push(&outputs, output);
    var entry = json.object();
    try json.put(gpa, &entry, "schema", json.int(cache.SCHEMA));
    try json.put(gpa, &entry, "l1", json.str(try gpa.dupe(u8, &look.key)));
    try json.put(gpa, &entry, "crate", json.str("cc"));
    try json.put(gpa, &entry, "extra", json.str(""));
    try json.put(gpa, &entry, "source", json.str(sys.basename(p.source)));
    try json.put(gpa, &entry, "created", json.float(sys.now()));
    try json.put(gpa, &entry, "pinned", json.object());
    try json.put(gpa, &entry, "inputs", json.array(gpa));
    try json.put(gpa, &entry, "env_deps", json.object());
    try json.put(gpa, &entry, "outputs", outputs);
    try json.put(gpa, &entry, "stdout", stream_digests[0]);
    try json.put(gpa, &entry, "stderr", stream_digests[1]);
    try json.put(gpa, &entry, "compile_ms", json.float(@round(compile_ms * 10) / 10));
    try sys.mkdirAll(sys.dirname(look.entry_path), 0o700);
    try store.writeAtomic(look.entry_path, try json.canonical(gpa, entry), 0o600);
    if (look.hint) |hint| if (sys.mkdirAll(sys.dirname(hint), 0o700)) |_| {
        if (sys.openTruncate(hint, 0o600)) |hint_fd| sys.close(hint_fd) else |_| {}
    } else |_| {};
    share(gpa, store, &digest, p.object, before, method) catch {};
    return .{ .bytes = data.len, .method = method };
}

/// Replace the object by a clone of its blob when the blob is not already
/// one of the object: compressed, or stored earlier by another checkout.
/// Best effort, and only while the object is still the compiler's file.
fn share(gpa: Allocator, store: cache.Store, digest: []const u8, object: []const u8, before: sys.Stat, method: []const u8) Error!void {
    if (!std.mem.eql(u8, method, "compress") and !std.mem.eql(u8, method, "present")) return;
    const tmp = try cache.siblingTmp(gpa, object);
    defer sys.unlinkIfExists(tmp);
    if (try clone.materializeVerified(try store.objectPath(digest), tmp, digest, false) != .clone) return;
    try sys.chmod(tmp, before.mode & 0o777);
    if (!clone.unchanged(before, try sys.lstat(object))) return;
    try sys.rename(tmp, object);
}

// ------------------------------------------------------------------ tests

fn expectRefused(a: Allocator, reason: []const u8, args: []const []const u8) !void {
    try std.testing.expectError(error.Ineligible, plan(a, args));
    try std.testing.expectEqualStrings(reason, cache.why);
}

test "a plain compile is planned; preprocessor options stay out of the key" {
    var arena = std.heap.ArenaAllocator.init(std.testing.allocator);
    defer arena.deinit();
    const a = arena.allocator();
    const p = try plan(a, &.{ "-O0", "-ffunction-sections", "-fPIC", "-g", "-fno-omit-frame-pointer", "--target=arm64-apple-macosx", "-mmacosx-version-min=11.0", "-I", "/checkout/target/out/include", "-DNAME=\"a b\"", "-isystem", "/sdk", "-Wall", "-Wextra", "-isysroot", "/sdk", "-o", "/checkout/target/out/x.o", "-c", "src/x.c" });
    try std.testing.expectEqualStrings("src/x.c", p.source);
    try std.testing.expectEqualStrings("/checkout/target/out/x.o", p.object);
    for (p.keyed) |arg| try std.testing.expect(std.mem.indexOf(u8, arg, "/checkout") == null and !std.mem.startsWith(u8, arg, "-D"));
    try std.testing.expect(member(p.keyed, "-isysroot") and member(p.keyed, "-g") and member(p.keyed, "-Wall"));
    try std.testing.expect(member(p.preprocess, "-DNAME=\"a b\"") and member(p.preprocess, "/checkout/target/out/include"));
    try std.testing.expect(!member(p.preprocess, "-c") and !member(p.preprocess, "-o") and !member(p.preprocess, p.object));
    try std.testing.expectEqualStrings("-v", p.preprocess[p.preprocess.len - 1]);
}

test "what the cache does not understand is refused" {
    var arena = std.heap.ArenaAllocator.init(std.testing.allocator);
    defer arena.deinit();
    const a = arena.allocator();
    try expectRefused(a, "not-compile", &.{ "x.o", "-o", "prog" });
    try expectRefused(a, "not-compile", &.{"--version"});
    try expectRefused(a, "no-output", &.{ "-c", "x.c" });
    try expectRefused(a, "no-source", &.{ "-c", "-o", "x.o" });
    try expectRefused(a, "several-sources", &.{ "-c", "x.c", "y.c", "-o", "x.o" });
    try expectRefused(a, "unsupported-source", &.{ "-c", "x.S", "-o", "x.o" });
    try expectRefused(a, "unsupported-source", &.{ "-c", "@args", "-o", "x.o" });
    inline for (.{
        "-MD",          "-MF",                      "-E",             "-S",                  "-v",       "-P",
        "-",            "-Wp,-MD,x.d",              "-Wa,-adhln=x.s", "-fprofile-generate",  "--coverage", "-ftime-trace",
        "-fplugin=x.so", "-fsanitize-ignorelist=x", "-gsplit-dwarf",  "-g3",                 "-Xclang",  "-include-pch",
        "-save-temps",  "-frecord-command-line",    "-fmodules",      "-fno-profile-arcs",   "-x",       "-B/x",
    }) |arg| try expectRefused(a, "unsupported-arg", &.{ "-c", "x.c", "-o", "x.o", arg });
    try expectRefused(a, "unsupported-arg", &.{ "-c", "x.c", "-o", "x.o", "-arch", "arm64", "-arch", "x86_64" });
    var env: sys.Env = .{};
    try checkEnv(env);
    try env.put(a, "CCC_OVERRIDE_OPTIONS", "+-MD");
    try std.testing.expectError(error.Ineligible, checkEnv(env));
}

test "the compiler's report and the files it read are found in its output" {
    var arena = std.heap.ArenaAllocator.init(std.testing.allocator);
    defer arena.deinit();
    const a = arena.allocator();
    const clang = "Apple clang version 21.0.0 (clang-2100.4.1.1)\nTarget: arm64-apple-darwin27.0.0\nInstalledDir: /X/usr/bin\n \"/X/usr/bin/clang\" -cc1 -o /checkout/x\n#include <...> search starts here:\n";
    try std.testing.expectEqualStrings("Apple clang version 21.0.0 (clang-2100.4.1.1)\nTarget: arm64-apple-darwin27.0.0\nInstalledDir: /X/usr/bin\n", identity(clang));
    const gcc = "Using built-in specs.\nCOLLECT_GCC=gcc\nTarget: aarch64-linux-gnu\ngcc version 15.2.0 (Ubuntu 15.2.0-4ubuntu4)\nCOLLECT_GCC_OPTIONS='-E' '-v' '-o' '/checkout/x'\n /usr/libexec/gcc/cc1 -E\n";
    try std.testing.expect(std.mem.endsWith(u8, identity(gcc), "(Ubuntu 15.2.0-4ubuntu4)\n"));
    try std.testing.expectEqualStrings("", identity("clang: warning: argument unused\nApple clang version 21\n"));
    const text = "# 1 \"src/x.c\"\n# 1 \"<built-in>\" 1\n# 1 \"/work/dir//\"\n# 3 \"src/x.c\" 2\nint x;\n# 1 \"/usr/include/a \\\"b\\\"\\\\c.h\" 1 3 4\n#pragma once\n# define X\n";
    const files = try markerFiles(a, text);
    try std.testing.expectEqual(@as(usize, 2), files.len);
    try std.testing.expectEqualStrings("src/x.c", files[0]);
    try std.testing.expectEqualStrings("/usr/include/a \"b\"\\c.h", files[1]);
    try std.testing.expectEqualStrings("/a:/c", try withoutShims(a, "/a:/store/shims/:/c", "/store/shims"));
    // The name `cargo-slim-store verify` expects for an entry that pins nothing.
    var parts = json.array(a);
    try json.push(&parts, json.object());
    try json.push(&parts, json.array(a));
    try json.push(&parts, json.object());
    try std.testing.expectEqualStrings((try cache.canonicalHash(a, parts))[0..32], &VARIANT);
}
