//! Content-addressed store of completed rustc library units for stock Cargo.
//!
//! Used through `cargo-slim-rustc` as Cargo's RUSTC_WRAPPER. Cargo keeps its
//! own fingerprints, scheduling and freshness decisions; the wrapper only
//! answers "Cargo already decided to run rustc for this unit: were these
//! exact inputs compiled before?". Anything it cannot prove equal is
//! compiled normally.
//!
//! Eligible units are plain lib/rlib compiles without `-C incremental`.
//! Incremental units, linked crate types (binaries, proc macros, tests) and
//! anything the parser does not understand are passed through unchanged, so
//! incremental state, debug maps and build-script behaviour stay stock.
//!
//! Relocatable mode (CARGO_SLIM_RELOCATE=1, opt-in) also caches workspace,
//! incremental and linked units. Workspace units are compiled with their
//! root remapped to "." so their outputs do not name the checkout; Mach-O
//! debug maps are stored with tokens and rewritten for each checkout.
//!
//! Store layout, keys and JSON are byte-compatible with scripts/slim_cache.py.
const std = @import("std");
const sys = @import("sys.zig");
const json = @import("json.zig");
const clone = @import("clone.zig");
const compress = @import("compress.zig");
const macho = @import("macho.zig");
const Allocator = std.mem.Allocator;
const Value = json.Value;
const Sha256 = std.crypto.hash.sha2.Sha256;
const HmacSha256 = std.crypto.auth.hmac.sha2.HmacSha256;

pub const SCHEMA = 1;
pub const STORE_ENV = "CARGO_SLIM_STORE";
pub const DISABLE_ENV = "CARGO_SLIM_CACHE";
const MAX_VARIANTS = 16;
/// Shared by restores and inserts, exclusive for `prune --apply`.
pub const PRUNE_LOCK = "prune.lock";
const EXPECTED_VERSION = std.fmt.comptimePrint("cargo-slim-store {d}", .{SCHEMA});

// rustc options that consume a value, either as the next argument or inline.
const VALUE_OPTIONS = [_][]const u8{
    "--crate-name", "--edition",            "--error-format", "--json",      "--crate-type", "--emit",
    "--codegen",    "--cfg",                "--check-cfg",    "--extern",    "--out-dir",    "--cap-lints",
    "--target",     "--print",              "--force-warn",   "--sysroot",   "--remap-path-prefix",
    "--diagnostic-width", "--color", "--allow", "--warn", "--deny", "--forbid",
    "--crate-attr", "--env-set",            "--explain",
};
const SHORT_VALUE_OPTIONS = [_][]const u8{ "-C", "-L", "-l", "-Z", "-A", "-W", "-D", "-F", "-o" };
const FLAG_OPTIONS = [_][]const u8{ "-g", "-O", "--test", "--bench", "-v", "-vV", "--verbose", "-V", "--version", "-h", "--help" };

// Variables that differ between terminals or runs without changing rustc's
// output. Everything else in the environment is part of the key, hashed.
const VOLATILE_ENV = [_][]const u8{
    "CARGO_MAKEFLAGS",            "MAKEFLAGS",        "MFLAGS",                  "PWD",               "OLDPWD",           "SHLVL",     "_",
    "TERM",                       "TERM_PROGRAM",     "TERM_PROGRAM_VERSION",    "TERM_SESSION_ID",   "COLORTERM",        "COLUMNS",   "LINES",
    "TMPDIR",                     "SSH_AUTH_SOCK",    "SSH_AGENT_PID",           "SSH_CONNECTION",    "SSH_CLIENT",       "SSH_TTY",   "DISPLAY",
    "WINDOWID",                   "ITERM_SESSION_ID", "__CF_USER_TEXT_ENCODING", "SECURITYSESSIONID", "LaunchInstanceID", "XPC_FLAGS", "XPC_SERVICE_NAME",
    "Apple_PubSub_Socket_Render", "RUSTC_WRAPPER",    "RUSTC_WORKSPACE_WRAPPER",
};
// macOS strips DYLD_* from any process started through a system binary such
// as /usr/bin/env (SIP), so whether a wrapper sees them depends on how it was
// launched, not on rustc's inputs. rustc loads proc macros by absolute path,
// so the loader search path does not change its output.
const VOLATILE_PREFIXES = [_][]const u8{ "CARGO_SLIM_", "DYLD_" };
pub const BUILD_TOKEN = "@@CARGO_SLIM_BUILD_ROOT@@";
pub const TARGET_TOKEN = "@@CARGO_SLIM_TARGET_ROOT@@";
pub const WORKSPACE_TOKEN = "@@CARGO_SLIM_WORKSPACE_ROOT@@";
const TOKENS = [_][]const u8{ BUILD_TOKEN, TARGET_TOKEN, WORKSPACE_TOKEN };
pub const RELOCATE_ENV = "CARGO_SLIM_RELOCATE";

/// Set by the wrapper from CARGO_SLIM_RELOCATE=1.
pub var relocate = false;

fn member(list: []const []const u8, s: []const u8) bool {
    for (list) |item| if (std.mem.eql(u8, item, s)) return true;
    return false;
}

pub fn isValueOption(s: []const u8) bool {
    return member(&VALUE_OPTIONS, s) or member(&SHORT_VALUE_OPTIONS, s);
}

fn isVolatile(name: []const u8) bool {
    if (member(&VOLATILE_ENV, name)) return true;
    for (VOLATILE_PREFIXES) |p| if (std.mem.startsWith(u8, name, p)) return true;
    return false;
}

// ------------------------------------------------------------------ errors

/// The invocation is not provably cacheable; pass it to rustc untouched.
/// The reason is kept in `why` (Zig errors carry no payload).
pub const Ineligible = error.Ineligible;
pub var why: []const u8 = "";

pub fn ineligible(reason: []const u8) error{Ineligible} {
    why = reason;
    return error.Ineligible;
}

pub const Error = error{ Ineligible, DigestMismatch } || sys.Error || Allocator.Error;

// ------------------------------------------------------------------ hashing

pub fn sha256Hex(data: []const u8) [64]u8 {
    var d: [32]u8 = undefined;
    Sha256.hash(data, &d, .{});
    return std.fmt.bytesToHex(d, .lower);
}

pub fn canonicalHash(gpa: Allocator, v: Value) Allocator.Error![64]u8 {
    return sha256Hex(try json.canonical(gpa, v));
}

pub fn defaultStore(gpa: Allocator, env: sys.Env) Allocator.Error![]const u8 {
    if (env.get(STORE_ENV)) |s| if (s.len > 0) return s;
    const home = env.get("HOME") orelse "";
    if (sys.is_darwin) return std.fs.path.join(gpa, &.{ home, "Library", "Caches", "cargo-slim", "store-v1" });
    const xdg = env.get("XDG_CACHE_HOME") orelse "";
    const base = if (xdg.len > 0) xdg else try std.fs.path.join(gpa, &.{ home, ".cache" });
    return std.fs.path.join(gpa, &.{ base, "cargo-slim", "store-v1" });
}

// ------------------------------------------------------------------ arguments

pub const Extern = struct { name: []const u8, path: []const u8 };

pub const Invocation = struct {
    rustc: []const u8,
    args: []const []const u8,
    crate_name: []const u8 = "",
    extra: []const u8 = "",
    input: []const u8 = "",
    out_dir: ?[]const u8 = null,
    target: []const u8 = "",
    crate_types: std.ArrayList([]const u8) = .empty,
    emits: std.ArrayList([]const u8) = .empty,
    externs: std.ArrayList(Extern) = .empty,
    incremental: bool = false,
    incremental_dir: []const u8 = "",
    is_test: bool = false,
    native: bool = false,

    pub fn unit(inv: Invocation, gpa: Allocator) Allocator.Error![]const u8 {
        return std.mem.concat(gpa, u8, &.{ inv.crate_name, inv.extra });
    }
};

const Opt = struct { name: []const u8, value: ?[]const u8 };

fn splitOnce(s: []const u8, sep: u8) struct { []const u8, ?[]const u8 } {
    const at = std.mem.indexOfScalar(u8, s, sep) orelse return .{ s, null };
    return .{ s[0..at], s[at + 1 ..] };
}

fn appendSplit(gpa: Allocator, list: *std.ArrayList([]const u8), value: []const u8) Allocator.Error!void {
    var it = std.mem.splitScalar(u8, value, ',');
    while (it.next()) |part| try list.append(gpa, part);
}

/// Parse a rustc command line; Ineligible for anything uncertain.
pub fn parse(gpa: Allocator, argv: []const []const u8) Error!*Invocation {
    if (argv.len == 0 or !std.mem.startsWith(u8, sys.basename(argv[0]), "rustc")) return ineligible("foreign-wrapper");
    const inv = try gpa.create(Invocation);
    inv.* = .{ .rustc = argv[0], .args = argv[1..] };
    var options: std.ArrayList(Opt) = .empty;
    var positional: std.ArrayList([]const u8) = .empty;
    const args = inv.args;
    var i: usize = 0;
    while (i < args.len) : (i += 1) {
        const arg = args[i];
        if (std.mem.startsWith(u8, arg, "@")) return ineligible("argfile");
        if (std.mem.eql(u8, arg, "-")) return ineligible("stdin-input");
        if (!std.mem.startsWith(u8, arg, "-")) {
            try positional.append(gpa, arg);
        } else if (member(&FLAG_OPTIONS, arg)) {
            try options.append(gpa, .{ .name = arg, .value = null });
        } else if (isValueOption(arg)) {
            if (i + 1 == args.len) return ineligible("truncated-option");
            try options.append(gpa, .{ .name = arg, .value = args[i + 1] });
            i += 1;
        } else if (std.mem.startsWith(u8, arg, "--") and std.mem.indexOfScalar(u8, arg, '=') != null and
            member(&VALUE_OPTIONS, splitOnce(arg, '=')[0]))
        {
            const parts = splitOnce(arg, '=');
            try options.append(gpa, .{ .name = parts[0], .value = parts[1] });
        } else if (arg.len > 2 and member(&SHORT_VALUE_OPTIONS, arg[0..2])) {
            try options.append(gpa, .{ .name = arg[0..2], .value = arg[2..] });
        } else {
            // Only the option name is reported; values may be sensitive.
            const name = splitOnce(arg, '=')[0];
            return ineligible(try std.mem.concat(gpa, u8, &.{ "unknown-option:", name[0..@min(name.len, 32)] }));
        }
    }
    for (options.items) |opt| {
        const n = opt.name;
        const v = opt.value orelse "";
        if (std.mem.eql(u8, n, "--crate-name")) {
            inv.crate_name = v;
        } else if (std.mem.eql(u8, n, "--out-dir")) {
            inv.out_dir = v;
        } else if (std.mem.eql(u8, n, "--target")) {
            inv.target = v;
        } else if (std.mem.eql(u8, n, "--crate-type")) {
            try appendSplit(gpa, &inv.crate_types, v);
        } else if (std.mem.eql(u8, n, "--emit")) {
            try appendSplit(gpa, &inv.emits, v);
        } else if (std.mem.eql(u8, n, "-C") or std.mem.eql(u8, n, "--codegen")) {
            const parts = splitOnce(v, '=');
            if (std.mem.eql(u8, parts[0], "incremental")) {
                inv.incremental = true;
                inv.incremental_dir = parts[1] orelse "";
            } else if (std.mem.eql(u8, parts[0], "extra-filename")) {
                inv.extra = parts[1] orelse "";
            }
        } else if (std.mem.eql(u8, n, "--extern")) {
            const parts = splitOnce(v, '=');
            try inv.externs.append(gpa, .{ .name = parts[0], .path = parts[1] orelse "" });
        } else if (std.mem.eql(u8, n, "--test")) {
            inv.is_test = true;
        } else if (std.mem.eql(u8, n, "-l") or (std.mem.eql(u8, n, "-L") and !std.mem.startsWith(u8, v, "dependency="))) {
            inv.native = true;
        } else if (std.mem.eql(u8, n, "-o") or std.mem.eql(u8, n, "--print")) {
            return ineligible("not-a-unit");
        }
    }
    if (positional.items.len != 1) return ineligible("not-a-unit");
    inv.input = positional.items[0];
    return inv;
}

fn isLibType(t: []const u8) bool {
    return std.mem.eql(u8, t, "lib") or std.mem.eql(u8, t, "rlib");
}

fn isDylibType(t: []const u8) bool {
    return member(&.{ "proc-macro", "dylib", "cdylib" }, t);
}

/// The unit runs the linker: its output is an executable or a shared library.
pub fn isLinked(inv: *const Invocation) bool {
    if (inv.is_test or inv.crate_types.items.len == 0) return true;
    for (inv.crate_types.items) |t| if (!isLibType(t)) return true;
    return false;
}

fn linkedSupported(inv: *const Invocation) bool {
    if (inv.is_test) return inv.crate_types.items.len == 0;
    // One linked artifact per unit, so its file name is known in advance.
    if (inv.crate_types.items.len != 1) return false;
    const t = inv.crate_types.items[0];
    return std.mem.eql(u8, t, "bin") or isDylibType(t);
}

pub fn isProcMacro(inv: *const Invocation) bool {
    return inv.crate_types.items.len == 1 and std.mem.eql(u8, inv.crate_types.items[0], "proc-macro");
}

pub fn checkEligible(inv: *const Invocation) Error!void {
    // Most specific reason first, so diagnostics name the real cause.
    if (inv.incremental and !relocate) return ineligible("incremental");
    if (isLinked(inv) and !(relocate and linkedSupported(inv))) return ineligible("linked-crate-type");
    // Cargo's build-dir layout gives bins and build scripts an out dir of
    // their own instead of an -C extra-filename, so the out dir alone keeps
    // their file names apart.
    const unnamed_ok = relocate and isLinked(inv);
    if (inv.crate_name.len == 0 or inv.out_dir == null or (inv.extra.len == 0 and !unnamed_ok)) return ineligible("not-a-cargo-unit");
    if (!std.fs.path.isAbsolute(inv.out_dir.?)) return ineligible("relative-out-dir");
    if (inv.native) return ineligible("native-link-inputs");
    var dep_info = false;
    for (inv.emits.items) |emit| {
        if (std.mem.indexOfScalar(u8, emit, '=') != null) return ineligible("emit-path");
    }
    for (inv.emits.items) |emit| {
        if (!member(&.{ "dep-info", "metadata", "link" }, emit)) return ineligible("emit-kinds");
        if (std.mem.eql(u8, emit, "dep-info")) dep_info = true;
    }
    if (inv.emits.items.len == 0 or !dep_info) return ineligible("emit-kinds");
    for (inv.externs.items) |e| if (e.path.len > 0 and !sys.isFile(e.path)) return ineligible("missing-extern");
    if (!sys.isFile(inv.input)) return ineligible("missing-input");
}

fn hasEmit(inv: *const Invocation, kind: []const u8) bool {
    return member(inv.emits.items, kind);
}

/// name -> kind of the files rustc writes for the requested emits.
fn expectedOutputs(gpa: Allocator, inv: *const Invocation) Allocator.Error!std.StringArrayHashMapUnmanaged([]const u8) {
    const stem = try inv.unit(gpa);
    var names: std.StringArrayHashMapUnmanaged([]const u8) = .empty;
    if (hasEmit(inv, "link")) {
        const name = if (!isLinked(inv))
            try std.fmt.allocPrint(gpa, "lib{s}.rlib", .{stem})
        else if (inv.is_test or std.mem.eql(u8, inv.crate_types.items[0], "bin"))
            stem
        else
            try std.fmt.allocPrint(gpa, "lib{s}.{s}", .{ stem, if (sys.is_darwin) "dylib" else "so" });
        try names.put(gpa, name, "link");
    }
    if (hasEmit(inv, "metadata")) try names.put(gpa, try std.fmt.allocPrint(gpa, "lib{s}.rmeta", .{stem}), "metadata");
    if (hasEmit(inv, "dep-info")) try names.put(gpa, try std.fmt.allocPrint(gpa, "{s}.d", .{stem}), "dep-info");
    return names;
}

// ------------------------------------------------------------------ roots

pub const Roots = struct {
    build: []const u8,
    target: ?[]const u8 = null,
    workspace: ?[]const u8 = null,

    fn ordered(r: Roots) [3]?Root {
        var all = [3]?Root{
            Root{ .name = "BUILD", .path = r.build, .token = BUILD_TOKEN },
            if (r.target) |p| Root{ .name = "TARGET", .path = p, .token = TARGET_TOKEN } else null,
            if (r.workspace) |p| Root{ .name = "WORKSPACE", .path = p, .token = WORKSPACE_TOKEN } else null,
        };
        // Longest root first, so a root nested in another is replaced first.
        std.mem.sort(?Root, &all, {}, longerFirst);
        return all;
    }

    pub fn get(r: Roots, name: []const u8) ?[]const u8 {
        if (std.mem.eql(u8, name, "BUILD")) return r.build;
        if (std.mem.eql(u8, name, "TARGET")) return r.target;
        if (std.mem.eql(u8, name, "WORKSPACE")) return r.workspace;
        return null;
    }

    fn tokenRoot(r: Roots, token: []const u8) ?[]const u8 {
        if (std.mem.eql(u8, token, BUILD_TOKEN)) return r.build;
        if (std.mem.eql(u8, token, TARGET_TOKEN)) return r.target;
        return r.workspace;
    }
};

fn longerFirst(_: void, a: ?Root, b: ?Root) bool {
    const la = if (a) |x| x.path.len else 0;
    const lb = if (b) |x| x.path.len else 0;
    return la > lb;
}

const Root = struct { name: []const u8, path: []const u8, token: []const u8 };

/// Cargo marks both target-dir and build-dir roots with CACHEDIR.TAG. With
/// `--target` it also marks the directory of that target below them. The
/// unit's host dependencies lie beside that directory, so the root is the
/// one above it.
fn buildRoot(gpa: Allocator, inv: *const Invocation) Error![]const u8 {
    const spec = std.fs.path.basename(inv.target);
    const target = if (std.mem.endsWith(u8, spec, ".json")) spec[0 .. spec.len - ".json".len] else spec;
    var dir: ?[]const u8 = inv.out_dir.?;
    while (dir) |d| : (dir = std.fs.path.dirname(d)) {
        if (!try isMarked(gpa, d)) continue;
        if (std.mem.eql(u8, std.fs.path.basename(d), target)) {
            if (std.fs.path.dirname(d)) |above| if (try isMarked(gpa, above)) return above;
        }
        return d;
    }
    return ineligible("unknown-build-root");
}

fn isMarked(gpa: Allocator, dir: []const u8) Allocator.Error!bool {
    return sys.isFile(try std.fs.path.join(gpa, &.{ dir, "CACHEDIR.TAG" }));
}

/// The workspace root to remap for this unit, if relocatable mode applies:
/// Cargo compiles workspace members from the workspace root with a
/// relative input path, and everything else with an absolute one.
pub fn workspaceRoot(inv: *const Invocation, cwd: []const u8) ?[]const u8 {
    if (!relocate or std.fs.path.isAbsolute(inv.input) or !std.fs.path.isAbsolute(cwd)) return null;
    // rustc splits FROM=TO at the last '='; a root containing one is ambiguous.
    if (std.mem.indexOfScalar(u8, cwd, '=') != null or std.mem.eql(u8, cwd, "/")) return null;
    return cwd;
}

/// argv for relocatable mode: the workspace root remapped and, on macOS,
/// a proc macro's install name made path-free. ld64 otherwise records the
/// dylib's absolute output path; rustc loads proc macros by path, so the
/// install name is never used.
pub fn relocatedArgv(gpa: Allocator, argv: []const []const u8, cwd: []const u8) Allocator.Error![]const []const u8 {
    if (!relocate) return argv;
    const inv = parse(gpa, argv) catch return argv;
    var extra: std.ArrayList([]const u8) = .empty;
    if (workspaceRoot(inv, cwd)) |root| try extra.append(gpa, try std.fmt.allocPrint(gpa, "--remap-path-prefix={s}=.", .{root}));
    if (sys.is_darwin and isProcMacro(inv))
        try extra.append(gpa, try std.fmt.allocPrint(gpa, "-Clink-arg=-Wl,-install_name,@rpath/lib{s}.dylib", .{try inv.unit(gpa)}));
    if (extra.items.len == 0) return argv;
    return std.mem.concat(gpa, []const u8, &.{ argv, extra.items });
}

pub fn localRoots(gpa: Allocator, inv: *const Invocation, env: sys.Env, cwd: []const u8) Error!Roots {
    var roots = Roots{ .build = try buildRoot(gpa, inv), .workspace = workspaceRoot(inv, cwd) };
    if (env.get("CARGO_TARGET_DIR")) |target| {
        if (target.len > 0 and std.fs.path.isAbsolute(target) and !std.mem.eql(u8, target, roots.build)) {
            roots.target = std.mem.trimEnd(u8, target, "/");
        }
    }
    return roots;
}

/// Names a build root in the event log without its path, so `report` can
/// tell which checkout a hit or miss belongs to.
pub fn buildTag(gpa: Allocator, secret: [32]u8, root: []const u8) Allocator.Error![]const u8 {
    const real = sys.realpath(gpa, root) catch root;
    return (try mac(gpa, secret, try std.mem.concat(gpa, u8, &.{ "build-root\n", real })))[0..16];
}

pub fn normalize(gpa: Allocator, text: []const u8, roots: Roots) Allocator.Error![]const u8 {
    var out = text;
    for (roots.ordered()) |maybe| {
        const root = maybe orelse continue;
        if (root.path.len == 0) continue;
        out = try std.mem.replaceOwned(u8, gpa, out, root.path, root.token);
    }
    return out;
}

/// Replace local roots in rustc's text outputs (dep-info, JSON diagnostics).
pub fn templateBytes(gpa: Allocator, data: []const u8, roots: Roots) Error![]const u8 {
    for (TOKENS) |t| if (std.mem.indexOf(u8, data, t) != null) return ineligible("token-collision");
    var out = data;
    for (roots.ordered()) |maybe| {
        const root = maybe orelse continue;
        // JSON diagnostics would carry an escaped spelling that a plain
        // substitution cannot restore exactly; such roots are not cached.
        if (json.needsEscape(root.path)) return ineligible("escaped-root");
        if (root.path.len == 0) continue;
        out = try std.mem.replaceOwned(u8, gpa, out, root.path, root.token);
    }
    return out;
}

pub fn renderBytes(gpa: Allocator, data: []const u8, roots: Roots) Error![]const u8 {
    var out = data;
    inline for (.{ .{ "BUILD", BUILD_TOKEN }, .{ "TARGET", TARGET_TOKEN }, .{ "WORKSPACE", WORKSPACE_TOKEN } }) |pair| {
        if (std.mem.indexOf(u8, out, pair[1]) != null) {
            const root = roots.get(pair[0]) orelse return ineligible("missing-root");
            out = try std.mem.replaceOwned(u8, gpa, out, pair[1], root);
        }
    }
    return out;
}

pub const EnvDep = struct { name: []const u8, value: ?[]const u8 };

pub const DepInfo = struct { inputs: [][]const u8, env_deps: []EnvDep };

/// Inputs and tracked environment variables from rustc's Makefile dep-info.
pub fn parseDepInfo(gpa: Allocator, text: []const u8) Allocator.Error!DepInfo {
    var inputs: std.ArrayList([]const u8) = .empty;
    var env_deps: std.ArrayList(EnvDep) = .empty;
    var lines = std.mem.splitScalar(u8, text, '\n');
    while (lines.next()) |raw| {
        const line = std.mem.trimEnd(u8, raw, "\r");
        if (std.mem.startsWith(u8, line, "# env-dep:")) {
            const parts = splitOnce(line["# env-dep:".len..], '=');
            // A later line for the same name wins, as in a Python dict.
            for (env_deps.items) |*e| {
                if (std.mem.eql(u8, e.name, parts[0])) {
                    e.value = parts[1];
                    break;
                }
            } else try env_deps.append(gpa, .{ .name = parts[0], .value = parts[1] });
            continue;
        }
        // A relative input such as "#hash.rs" also starts with '#'; only blank
        // lines are skipped here, and rule lines are recognised by their colon.
        if (line.len == 0) continue;
        // "path:" lines (no prerequisites) list every input file once. rustc
        // escapes only spaces, so a trailing "\:" is a file name that ends with
        // a backslash, and other backslashes belong to the name.
        if (std.mem.endsWith(u8, line, ":")) {
            try inputs.append(gpa, try std.mem.replaceOwned(u8, gpa, line[0 .. line.len - 1], "\\ ", " "));
        }
    }
    return .{ .inputs = try inputs.toOwnedSlice(gpa), .env_deps = try env_deps.toOwnedSlice(gpa) };
}

// ------------------------------------------------------------------ store

pub const Store = struct {
    gpa: Allocator,
    root: []const u8,

    pub fn path(s: Store, parts: []const []const u8) Allocator.Error![]const u8 {
        var all: std.ArrayList([]const u8) = .empty;
        try all.append(s.gpa, s.root);
        try all.appendSlice(s.gpa, parts);
        return std.fs.path.join(s.gpa, all.items);
    }

    pub fn open(gpa: Allocator, root: []const u8, create: bool) Error!Store {
        const s = Store{ .gpa = gpa, .root = root };
        if (!sys.exists(root)) {
            if (!create) return ineligible("no-store");
            try sys.mkdirAll(root, 0o700);
        }
        const info = try sys.lstat(root);
        // The store is per user: never trust or write a directory someone
        // else controls, and never let others read compiled code or keys.
        if (!info.isDir() or info.uid != sys.getuid() or info.mode & 0o077 != 0) return ineligible("unsafe-store");
        for ([_][]const u8{ "objects", "entries", "ident", "tmp", "quarantine", "log", "toolchains" }) |name| {
            try sys.mkdirOk(try s.path(&.{name}), 0o700);
        }
        const version = try s.path(&.{"VERSION"});
        if (!sys.exists(version)) {
            try s.writeAtomic(version, EXPECTED_VERSION ++ "\n", 0o600);
        } else {
            const text = try sys.readFile(gpa, version);
            if (!std.mem.eql(u8, std.mem.trim(u8, text, " \t\r\n"), EXPECTED_VERSION)) return ineligible("store-version");
        }
        return s;
    }

    /// Check a store the way `open` does, creating and writing nothing.
    pub fn inspect(gpa: Allocator, root: []const u8) Error!Store {
        const s = Store{ .gpa = gpa, .root = root };
        const info = sys.lstat(root) catch return ineligible("no-store");
        if (!info.isDir() or info.uid != sys.getuid() or info.mode & 0o077 != 0) return ineligible("unsafe-store");
        const text = sys.readFile(gpa, try s.path(&.{"VERSION"})) catch return ineligible("store-version");
        if (!std.mem.eql(u8, std.mem.trim(u8, text, " \t\r\n"), EXPECTED_VERSION)) return ineligible("store-version");
        return s;
    }

    /// Keep `prune` out while a unit is restored or stored, until the
    /// descriptor is closed: between a blob found present and the entry that
    /// names it, the blob looks unreferenced. Best effort: a restore without
    /// it still proves every blob and compiles if one is gone.
    pub fn hold(s: Store) ?c_int {
        const fd = sys.openRw(s.path(&.{PRUNE_LOCK}) catch return null, 0o600) catch return null;
        sys.flockShared(fd) catch {};
        return fd;
    }

    pub fn secret(s: Store) Error![32]u8 {
        const p = try s.path(&.{"secret"});
        if (!sys.exists(p)) {
            // Linked into place whole: a wrapper started beside this one
            // reads all of the first secret, never a file still empty.
            const tmp = try s.tmpPath("secret");
            defer sys.unlinkIfExists(tmp);
            const fd = try sys.createExcl(tmp, 0o600);
            {
                defer sys.close(fd);
                var raw: [32]u8 = undefined;
                sys.randomBytes(&raw);
                try sys.writeAll(fd, &raw);
                try sys.fsync(fd);
            }
            sys.link(tmp, p) catch |err| if (err != error.Exists) return err;
        }
        const data = try sys.readFile(s.gpa, p);
        if (data.len != 32) return ineligible("store-secret");
        return data[0..32].*;
    }

    pub fn objectPath(s: Store, digest: []const u8) Allocator.Error![]const u8 {
        return s.path(&.{ "objects", digest[0..2], digest });
    }

    pub fn entryDir(s: Store, key: []const u8) Allocator.Error![]const u8 {
        return s.path(&.{ "entries", key[0..2], key });
    }

    pub fn identPath(s: Store, digest: []const u8) Allocator.Error![]const u8 {
        return s.path(&.{ "ident", digest[0..2], digest });
    }

    pub fn tmpPath(s: Store, label: []const u8) Allocator.Error![]const u8 {
        const name = try std.fmt.allocPrint(s.gpa, "{s}.{d}.{s}", .{ label, sys.getpid(), sys.randomHex(6) });
        return s.path(&.{ "tmp", name });
    }

    pub fn quarantine(s: Store, file: []const u8, reason: []const u8) void {
        const name = std.fmt.allocPrint(s.gpa, "{d}-{s}-{s}", .{ @as(i64, @intFromFloat(@floor(sys.now()))), reason, sys.basename(file) }) catch return;
        const target = s.path(&.{ "quarantine", name }) catch return;
        // Another process may already have moved it.
        sys.rename(file, target) catch {};
    }

    /// Publish an immutable blob holding exactly `data` (hashed to
    /// `digest`); clone it from `source`, the descriptor `data` was read
    /// from, when the filesystem can.
    ///
    /// Large blobs are written compressed (zig/src/compress.zig) where the
    /// volume allows; the output is then replaced by a clone of the blob.
    ///
    /// Blobs are not fsynced: every restore and `verify` re-proves a blob's
    /// digest, so one torn by a crash is quarantined and the unit compiled.
    /// Entries, which name blobs, are still written durably.
    /// `created`, when given, receives a compressed blob's identity: its
    /// bytes were proven when it was written, so a clone of the same,
    /// unchanged inode needs no hash.
    pub fn putBlob(s: Store, data: []const u8, digest: []const u8, source: ?Source, created: ?*sys.Stat) Error![]const u8 {
        const final = try s.objectPath(digest);
        if (sys.exists(final)) return "present";
        try sys.mkdirOk(sys.dirname(final), 0o700);
        const tmp = try s.tmpPath(sys.basename(final));
        defer sys.unlinkIfExists(tmp);
        var method: []const u8 = "write";
        const compressed = try compress.create(s.gpa, tmp, data, 0o600, null);
        const cloned = if (compressed) false else if (source) |src| clone.cloneUnchanged(src.fd, src.before, tmp) catch |err| blk: {
            if (err != error.DigestMismatch) return err;
            // The blob must hold exactly the bytes that were hashed and
            // scanned. The source's ctime moved: ask the clone itself.
            break :blk clone.cloneHashed(src.fd, tmp, digest) catch |again| {
                if (again == error.DigestMismatch) return ineligible("output-changed");
                return again;
            };
        } else false;
        if (compressed) {
            method = "compress";
        } else if (cloned) {
            method = "clone";
        } else {
            const fd = try sys.createExcl(tmp, 0o600);
            defer sys.close(fd);
            try sys.writeAll(fd, data);
            if (source != null) method = "copy";
        }
        try sys.chmod(tmp, 0o444);
        try sys.rename(tmp, final);
        if (compressed) if (created) |out| {
            out.* = sys.lstat(final) catch return method;
        };
        return method;
    }

    pub fn log(s: Store, event: Value) Error!void {
        var line = try json.canonical(s.gpa, event);
        line = try std.mem.concat(s.gpa, u8, &.{ line, "\n" });
        const fd = try sys.openAppend(try s.path(&.{ "log", "events.jsonl" }), 0o600);
        defer sys.close(fd);
        try sys.writeAll(fd, line);
    }

    pub fn writeAtomic(s: Store, final: []const u8, data: []const u8, mode: u32) Error!void {
        const tmp = try s.tmpPath(sys.basename(final));
        defer sys.unlinkIfExists(tmp);
        const fd = try sys.createExcl(tmp, 0o600);
        {
            defer sys.close(fd);
            try sys.writeAll(fd, data);
            try sys.fsync(fd);
        }
        try sys.chmod(tmp, mode);
        try sys.rename(tmp, final);
        try sys.fsyncDir(sys.dirname(final));
    }
};

// ------------------------------------------------------------------ keys

fn cleanEnv(gpa: Allocator, env: sys.Env) Allocator.Error!sys.Env {
    var out: sys.Env = .{};
    var it = env.map.iterator();
    while (it.next()) |kv| if (!member(&VOLATILE_ENV, kv.key_ptr.*)) try out.put(gpa, kv.key_ptr.*, kv.value_ptr.*);
    return out;
}

/// rustc -vV plus the sysroot libraries, cached by the binary's identity.
pub fn toolchainId(store: Store, rustc_arg: []const u8, env: sys.Env) Error![]const u8 {
    const gpa = store.gpa;
    // Without rustup, Cargo hands the wrapper a bare "rustc" found on PATH.
    const rustc = sys.which(gpa, env, rustc_arg) orelse return error.NotFound;
    const info = try sys.stat(rustc);
    var probe = json.array(gpa);
    try json.push(&probe, json.str(try sys.realpath(gpa, rustc)));
    try json.push(&probe, json.int(info.size));
    try json.push(&probe, json.int(info.mtime_ns));
    try json.push(&probe, json.optStr(env.get("RUSTUP_TOOLCHAIN")));
    try json.push(&probe, json.optStr(env.get("RUSTUP_HOME")));
    const probe_key = try canonicalHash(gpa, probe);
    const cached = try store.path(&.{ "toolchains", try std.fmt.allocPrint(gpa, "{s}.json", .{probe_key}) });
    if (sys.readFile(gpa, cached)) |text| {
        if (json.parse(gpa, text)) |v| if (json.getStr(v, "id")) |id| return id else {} else |_| {}
    } else |_| {}
    const clean = try cleanEnv(gpa, env);
    const version = try runChecked(gpa, &.{ rustc, "-vV" }, clean);
    const sysroot = std.mem.trim(u8, try runChecked(gpa, &.{ rustc, "--print", "sysroot" }, clean), " \t\r\n");
    var dirs: std.ArrayList([]const u8) = .empty;
    const rustlib = try std.fs.path.join(gpa, &.{ sysroot, "lib", "rustlib" });
    if (sys.sortedListDir(gpa, rustlib)) |targets| {
        for (targets) |t| {
            const d = try std.fs.path.join(gpa, &.{ rustlib, t, "lib" });
            if (sys.isDir(d)) try dirs.append(gpa, d);
        } // glob("rustlib/*/lib") yields matches sorted by our sort below
    } else |_| {}
    try dirs.append(gpa, try std.fs.path.join(gpa, &.{ sysroot, "lib" }));
    var libs = json.array(gpa);
    for (dirs.items) |dir| {
        const names = sys.sortedListDir(gpa, dir) catch return error.Sys;
        for (names) |name| {
            const full = try std.fs.path.join(gpa, &.{ dir, name });
            const st = sys.stat(full) catch continue;
            if (!st.isReg()) continue;
            var row = json.array(gpa);
            try json.push(&row, json.str(full[sysroot.len + 1 ..]));
            try json.push(&row, json.int(st.size));
            try json.push(&row, json.int(st.mtime_ns));
            try json.push(&libs, row);
        }
    }
    var whole = json.object();
    try json.put(gpa, &whole, "version", json.str(version));
    try json.put(gpa, &whole, "sysroot", json.str(sysroot));
    try json.put(gpa, &whole, "libs", libs);
    const ident = try canonicalHash(gpa, whole);
    var record = json.object();
    try json.put(gpa, &record, "id", json.str(&ident));
    var first_line = std.mem.splitScalar(u8, version, '\n');
    try json.put(gpa, &record, "version", json.str(first_line.first()));
    try store.writeAtomic(cached, try json.canonical(gpa, record), 0o600);
    return gpa.dupe(u8, &ident);
}

fn runChecked(gpa: Allocator, argv: []const []const u8, env: sys.Env) Error![]const u8 {
    const out = try sys.run(gpa, argv, .{ .env = env });
    if (out.code != 0) return ineligible("toolchain-probe-failed");
    return out.stdout;
}

pub fn mac(gpa: Allocator, secret: [32]u8, value: []const u8) Allocator.Error![]const u8 {
    var out: [32]u8 = undefined;
    HmacSha256.create(&out, value, &secret);
    const hex = std.fmt.bytesToHex(out, .lower);
    return gpa.dupe(u8, hex[0..32]);
}

fn requireUtf8(s: []const u8) Error!void {
    // Python hashes str.encode(), which refuses undecodable bytes.
    if (!std.unicode.utf8ValidateSlice(s)) return ineligible("non-utf8");
}

fn macNormalized(gpa: Allocator, secret: [32]u8, value: []const u8, roots: Roots) Error![]const u8 {
    const n = try normalize(gpa, value, roots);
    try requireUtf8(n);
    return mac(gpa, secret, n);
}

fn envDigests(gpa: Allocator, env: sys.Env, roots: Roots, secret: [32]u8) Error!Value {
    var out = json.object();
    var it = env.map.iterator();
    while (it.next()) |kv| {
        if (isVolatile(kv.key_ptr.*)) continue;
        try requireUtf8(kv.key_ptr.*);
        try json.put(gpa, &out, kv.key_ptr.*, json.str(try macNormalized(gpa, secret, kv.value_ptr.*, roots)));
    }
    return out;
}

/// File digests: memoized per process by inode identity and, for large
/// files (rlibs, test binaries), shared between wrapper processes through
/// the store, so a dependency is hashed once per build and not once per
/// dependent.
pub const Hasher = struct {
    memo: std.AutoHashMapUnmanaged([4]i128, [64]u8) = .empty,
    shared: ?Shared = null,

    const Shared = struct { store: Store, secret: [32]u8 };
    // Below this, hashing the file costs less than reading a record.
    const SHARED_MIN = 256 << 10;

    pub fn file(h: *Hasher, gpa: Allocator, p: []const u8) Error![64]u8 {
        const st = try sys.stat(p);
        const id = [4]i128{ st.dev, st.ino, st.size, st.mtime_ns };
        if (h.memo.get(id)) |d| return d;
        const d = h.recall(gpa, p, st) orelse blk: {
            const fd = try sys.openRead(p, false);
            defer sys.close(fd);
            const before = try sys.fstat(fd);
            const digest = try clone.hashFd(fd);
            if (clone.unchanged(before, try sys.fstat(fd))) h.record(gpa, p, before, &digest);
            break :blk digest;
        };
        try h.memo.put(gpa, id, d);
        return d;
    }

    /// `p` was just written with bytes hashing to `digest`.
    pub fn remember(h: *Hasher, gpa: Allocator, p: []const u8, digest: []const u8) void {
        const st = sys.stat(p) catch return;
        h.record(gpa, p, st, digest);
    }

    // One record per path, holding the identity it was hashed at and MAC'd
    // with the store secret. Any write to the file changes its ctime, which
    // no user can set back, so a record for older contents never matches.
    fn recordPath(sh: Shared, gpa: Allocator, p: []const u8) Allocator.Error![]const u8 {
        const name = try mac(gpa, sh.secret, try std.mem.concat(gpa, u8, &.{ "digest-path\n", p }));
        // With `gpa`, not the store's: shareOutput records from worker threads.
        return std.fs.path.join(gpa, &.{ sh.store.root, "digests", name[0..2], name });
    }

    fn body(gpa: Allocator, p: []const u8, st: sys.Stat, digest: []const u8) Allocator.Error![]const u8 {
        return std.fmt.allocPrint(gpa, "{s}\n{d} {d} {d} {d} {d}\n{s}", .{ p, st.dev, st.ino, st.size, st.mtime_ns, st.ctime_ns, digest });
    }

    fn recall(h: *Hasher, gpa: Allocator, p: []const u8, st: sys.Stat) ?[64]u8 {
        const sh = h.shared orelse return null;
        if (st.size < SHARED_MIN) return null;
        const text = sys.readFile(gpa, recordPath(sh, gpa, p) catch return null) catch return null;
        const nl = std.mem.lastIndexOfScalar(u8, text, '\n') orelse return null;
        const stored = text[0..nl];
        if (stored.len < 64) return null;
        const digest = stored[stored.len - 64 ..];
        const expected = body(gpa, p, st, digest) catch return null;
        if (!std.mem.eql(u8, stored, expected)) return null;
        const tag = mac(gpa, sh.secret, expected) catch return null;
        if (!std.mem.eql(u8, std.mem.trim(u8, text[nl + 1 ..], " \r\n"), tag)) return null;
        return digest[0..64].*;
    }

    // Best effort, written in place: a lost, torn or interleaved record
    // fails its MAC and only costs a hash next time.
    fn record(h: *Hasher, gpa: Allocator, p: []const u8, st: sys.Stat, digest: []const u8) void {
        const sh = h.shared orelse return;
        if (st.size < SHARED_MIN or digest.len != 64) return;
        const final = recordPath(sh, gpa, p) catch return;
        const text = body(gpa, p, st, digest) catch return;
        const tag = mac(gpa, sh.secret, text) catch return;
        const line = std.mem.concat(gpa, u8, &.{ text, "\n", tag }) catch return;
        const fd = sys.openTruncate(final, 0o600) catch |err| blk: {
            if (err != error.NotFound) return;
            sys.mkdirAll(sys.dirname(final), 0o700) catch return;
            break :blk sys.openTruncate(final, 0o600) catch return;
        };
        defer sys.close(fd);
        sys.writeAll(fd, line) catch {};
    }
};

fn isHex64(s: []const u8) bool {
    if (s.len != 64) return false;
    for (s) |ch| if (!std.ascii.isDigit(ch) and !(ch >= 'a' and ch <= 'f')) return false;
    return true;
}

fn externIdentity(store: Store, hasher: *Hasher, p: []const u8) Error![]const u8 {
    const gpa = store.gpa;
    if (p.len == 0) return "sysroot";
    const digest = try hasher.file(gpa, p);
    // A proc-macro dylib embeds its build root, so its bytes differ per
    // worktree. Its recorded compile identity is what consumers depend on.
    const recorded_text = sys.readFile(gpa, try store.identPath(&digest)) catch
        return std.mem.concat(gpa, u8, &.{ "raw:", &digest });
    const recorded = std.mem.trim(u8, recorded_text, " \t\r\n");
    if (isHex64(recorded)) return std.mem.concat(gpa, u8, &.{ "ident:", recorded });
    return std.mem.concat(gpa, u8, &.{ "raw:", &digest });
}

pub const Key = struct { l1: [64]u8, dims: Value };

fn fileIdentity(gpa: Allocator, list: *Value, p: ?[]const u8) Allocator.Error!void {
    var row = json.array(gpa);
    const path = p orelse {
        try json.push(list, .null);
        return;
    };
    const real = sys.realpath(gpa, path) catch path;
    try json.push(&row, json.str(real));
    if (sys.stat(real)) |st| {
        try json.push(&row, json.int(st.size));
        try json.push(&row, json.int(st.mtime_ns));
    } else |_| try json.push(&row, .null);
    try json.push(list, row);
}

fn linkerArg(inv: *const Invocation) ?[]const u8 {
    var i: usize = 0;
    while (i < inv.args.len) : (i += 1) {
        const a = inv.args[i];
        const v = if ((std.mem.eql(u8, a, "-C") or std.mem.eql(u8, a, "--codegen")) and i + 1 < inv.args.len) inv.args[i + 1] else if (std.mem.startsWith(u8, a, "-C")) a[2..] else continue;
        if (std.mem.startsWith(u8, v, "linker=")) return v["linker=".len..];
    }
    return null;
}

/// What a linked unit's output depends on beyond rustc: the linker driver,
/// the linker and the SDK or C library, by path, size and mtime. Read from
/// the file system only (no xcrun), so every linked unit can afford it.
fn linkerIdentity(gpa: Allocator, inv: *const Invocation, env: sys.Env) Allocator.Error![]const u8 {
    var parts = json.array(gpa);
    const driver = linkerArg(inv) orelse "cc";
    try fileIdentity(gpa, &parts, sys.which(gpa, env, driver));
    if (sys.is_darwin) {
        const dev = env.get("DEVELOPER_DIR") orelse (sys.realpath(gpa, "/var/db/xcode_select_link") catch "/Library/Developer/CommandLineTools");
        try json.push(&parts, json.str(dev));
        for ([_][]const u8{ "usr/bin/ld", "Toolchains/XcodeDefault.xctoolchain/usr/bin/ld" }) |rel| {
            const ld = try std.fs.path.join(gpa, &.{ dev, rel });
            if (sys.exists(ld)) try fileIdentity(gpa, &parts, ld);
        }
        const sdk = env.get("SDKROOT") orelse blk: {
            for ([_][]const u8{ "SDKs/MacOSX.sdk", "Platforms/MacOSX.platform/Developer/SDKs/MacOSX.sdk" }) |rel| {
                const candidate = try std.fs.path.join(gpa, &.{ dev, rel });
                if (sys.exists(candidate)) break :blk candidate;
            }
            break :blk "";
        };
        try fileIdentity(gpa, &parts, if (sdk.len > 0) try std.fs.path.join(gpa, &.{ sdk, "SDKSettings.json" }) else null);
    } else {
        try fileIdentity(gpa, &parts, sys.which(gpa, env, "ld"));
        const arch = @tagName(@import("builtin").cpu.arch);
        for ([_][]const u8{ "/usr/lib/{s}-linux-gnu/libc.so.6", "/lib/{s}-linux-gnu/libc.so.6", "/usr/lib64/libc.so.6", "/lib/ld-musl-{s}.so.1" }) |pattern| {
            const candidate = try std.mem.replaceOwned(u8, gpa, pattern, "{s}", arch);
            if (sys.exists(candidate)) try fileIdentity(gpa, &parts, candidate);
        }
    }
    return gpa.dupe(u8, &try canonicalHash(gpa, parts));
}

pub fn computeKey(store: Store, inv: *const Invocation, env: sys.Env, cwd: []const u8, roots: Roots, secret: [32]u8, hasher: *Hasher) Error!Key {
    const gpa = store.gpa;
    var dims = json.object();
    try json.put(gpa, &dims, "schema", json.int(SCHEMA));
    try json.put(gpa, &dims, "toolchain", json.str(try toolchainId(store, inv.rustc, env)));
    var args = json.array(gpa);
    for (inv.args) |arg| try json.push(&args, json.str(try macNormalized(gpa, secret, arg, roots)));
    try json.put(gpa, &dims, "args", args);
    try json.put(gpa, &dims, "cwd", json.str(try macNormalized(gpa, secret, cwd, roots)));
    try json.put(gpa, &dims, "env", try envDigests(gpa, env, roots, secret));
    var externs = json.object();
    for (inv.externs.items, 0..) |e, i| {
        try requireUtf8(e.name);
        try json.put(gpa, &externs, try std.fmt.allocPrint(gpa, "{d}:{s}", .{ i, e.name }), json.str(try externIdentity(store, hasher, e.path)));
    }
    try json.put(gpa, &dims, "externs", externs);
    // Only where linked outputs are stored; an observed proc macro's key
    // stays the one scripts/slim_cache.py computes, so identities match.
    if (relocate and isLinked(inv)) try json.put(gpa, &dims, "linker", json.str(try linkerIdentity(gpa, inv, env)));
    return .{ .l1 = try canonicalHash(gpa, dims), .dims = dims };
}

/// Option names for each argument position, never option values.
pub fn argLabels(gpa: Allocator, args: []const []const u8) Allocator.Error!Value {
    var labels = json.array(gpa);
    var expect: ?[]const u8 = null;
    for (args) |arg| {
        if (expect) |opt| {
            const key = if (member(&.{ "-C", "--codegen", "-Z" }, opt)) splitOnce(arg, '=')[0] else "";
            const head = std.mem.trim(u8, try std.fmt.allocPrint(gpa, "{s} {s}", .{ opt, key }), " ");
            try json.push(&labels, json.str(try std.mem.concat(gpa, u8, &.{ head, "=..." })));
            expect = null;
        } else if (!std.mem.startsWith(u8, arg, "-")) {
            try json.push(&labels, json.str("(input)"));
        } else if (isValueOption(arg)) {
            try json.push(&labels, json.str(arg));
            expect = arg;
        } else if (arg.len > 2 and (std.mem.startsWith(u8, arg, "-C") or std.mem.startsWith(u8, arg, "-Z"))) {
            try json.push(&labels, json.str(try std.fmt.allocPrint(gpa, "{s} {s}=...", .{ arg[0..2], splitOnce(arg[2..], '=')[0] })));
        } else {
            const parts = splitOnce(arg, '=');
            try json.push(&labels, json.str(try std.mem.concat(gpa, u8, &.{ parts[0], if (parts[1] != null) "=..." else "" })));
        }
    }
    return labels;
}

fn prefix(s: []const u8, n: usize) []const u8 {
    return s[0..@min(s.len, n)];
}

/// Compact per-dimension digests for the event log (no raw values).
pub fn shortDims(gpa: Allocator, dims: Value) Allocator.Error!Value {
    var out = json.object();
    try json.put(gpa, &out, "toolchain", json.str(prefix(json.getStr(dims, "toolchain") orelse "", 16)));
    var args = json.array(gpa);
    if (json.get(dims, "args")) |a| if (a == .array) for (a.array.items) |item| {
        try json.push(&args, json.str(prefix(if (item == .string) item.string else "", 12)));
    };
    try json.put(gpa, &out, "args", args);
    try json.put(gpa, &out, "cwd", json.str(prefix(json.getStr(dims, "cwd") orelse "", 16)));
    inline for (.{ .{ "env", 12 }, .{ "externs", 24 } }) |spec| {
        var map = json.object();
        if (json.get(dims, spec[0])) |m| if (m == .object) {
            var it = m.object.iterator();
            while (it.next()) |kv| {
                const v = kv.value_ptr.*;
                try json.put(gpa, &map, kv.key_ptr.*, json.str(prefix(if (v == .string) v.string else "", spec[1])));
            }
        };
        try json.put(gpa, &out, spec[0], map);
    }
    return out;
}

// ------------------------------------------------------------------ lookup

pub const Kind = enum { pass, hit, miss, observe };

pub const Decision = struct {
    kind: Kind,
    reason: []const u8,
    inv: ?*Invocation = null,
    key: ?Key = null,
    roots: ?Roots = null,
    entry: ?Value = null,
    entry_path: ?[]const u8 = null,
    store: ?Store = null,
    secret: [32]u8 = @splat(0),
    hasher: ?*Hasher = null,
    /// The unit's outputs as rustc left them, when the store runs after the
    /// wrapper returned: anything that changed since is not stored.
    snapshot: ?*const Snapshot = null,
};

pub const Snapshot = std.StringHashMapUnmanaged(sys.Stat);

/// Names the file `cargo-slim` waits on: every store that outlives its
/// rustc wrapper holds a shared lock on it.
pub const PENDING_ENV = "CARGO_SLIM_PENDING";

/// The same file with the same bytes. Unlike `clone.unchanged` this lets
/// ctime move: Cargo hard-links or renames an output without writing it.
fn sameBytes(a: sys.Stat, b: sys.Stat) bool {
    return a.dev == b.dev and a.ino == b.ino and a.size == b.size and a.mtime_ns == b.mtime_ns;
}

fn unitLockPath(gpa: Allocator, d: Decision) Error![]const u8 {
    const inv = d.inv.?;
    const id = sha256Hex(try std.mem.concat(gpa, u8, &.{ inv.out_dir.?, "\x00", try inv.unit(gpa) }));
    return d.store.?.path(&.{ "tmp", try std.mem.concat(gpa, u8, &.{ "unit-", id[0..32], ".lock" }) });
}

pub const UnitLock = struct { fd: c_int, path: []const u8 };

/// Taken by a store that outlives its wrapper and held until it is done.
pub fn lockUnit(gpa: Allocator, d: Decision) Error!UnitLock {
    const p = try unitLockPath(gpa, d);
    const fd = try sys.openRw(p, 0o600);
    errdefer sys.close(fd);
    try sys.flockExclusiveNb(fd);
    return .{ .fd = fd, .path = p };
}

/// Wait for a store of this unit's previous compile that is still running
/// (an interrupted or overlapping build): it reads and replaces the files
/// this compile or restore is about to write.
pub fn awaitUnit(gpa: Allocator, d: Decision) void {
    if (d.store == null or d.inv == null or d.inv.?.out_dir == null) return;
    const fd = sys.openRead(unitLockPath(gpa, d) catch return, true) catch return;
    defer sys.close(fd);
    sys.flockShared(fd) catch {};
}

/// Identities of the files in the unit's output directory that carry its
/// name, taken right after rustc exits.
pub fn snapshot(gpa: Allocator, d: Decision) Error!Snapshot {
    const inv = d.inv.?;
    const out_dir = inv.out_dir.?;
    const stem = try inv.unit(gpa);
    const lib_stem = try std.mem.concat(gpa, u8, &.{ "lib", stem });
    var snap: Snapshot = .empty;
    for (try sys.listDir(gpa, out_dir)) |name| {
        if (!std.mem.startsWith(u8, name, stem) and !std.mem.startsWith(u8, name, lib_stem)) continue;
        const info = sys.lstat(try std.fs.path.join(gpa, &.{ out_dir, name })) catch continue;
        try snap.put(gpa, name, info);
    }
    return snap;
}

pub fn loadEntry(store: Store, p: []const u8) ?Value {
    const text = sys.readFile(store.gpa, p) catch |err| {
        if (err != error.NotFound) store.quarantine(p, "entry");
        return null;
    };
    const entry = json.parse(store.gpa, text) catch {
        store.quarantine(p, "entry");
        return null;
    };
    if (validEntry(entry)) return entry;
    store.quarantine(p, "entry");
    return null;
}

fn validEntry(entry: Value) bool {
    if (entry != .object) return false;
    const schema = json.get(entry, "schema") orelse return false;
    if (schema != .integer or schema.integer != SCHEMA) return false;
    const outputs = json.get(entry, "outputs") orelse return false;
    if (outputs != .array) return false;
    for (outputs.array.items) |o| {
        const name = json.getStr(o, "name") orelse return false;
        if (std.mem.indexOfScalar(u8, name, '/') != null) return false;
        const digest = json.getStr(o, "sha256") orelse return false;
        if (digest.len != 64) return false;
        // Restores read these; a malformed entry must not crash them.
        if (json.getInt(o, "mode") == null or (json.getInt(o, "size") orelse return false) < 0) return false;
    }
    return true;
}

/// null when the entry applies here, else the first mismatch reason.
fn matchEntry(gpa: Allocator, entry: Value, roots: Roots, env: sys.Env, secret: [32]u8) Error!?[]const u8 {
    if (json.get(entry, "pinned")) |pinned| if (pinned == .object) {
        var it = pinned.object.iterator();
        while (it.next()) |kv| {
            const here = roots.get(kv.key_ptr.*);
            const v = kv.value_ptr.*;
            if (here == null or v != .string or !std.mem.eql(u8, here.?, v.string))
                return try std.mem.concat(gpa, u8, &.{ "path-pinned:", kv.key_ptr.* });
        }
    };
    if (json.get(entry, "env_deps")) |deps| if (deps == .object) {
        var it = deps.object.iterator();
        while (it.next()) |kv| {
            const current: ?[]const u8 = if (env.get(kv.key_ptr.*)) |v| try macNormalized(gpa, secret, v, roots) else null;
            const expected = kv.value_ptr.*;
            const same = if (current) |cur| expected == .string and std.mem.eql(u8, cur, expected.string) else expected == .null;
            if (!same) return try std.mem.concat(gpa, u8, &.{ "env-dep-changed:", kv.key_ptr.* });
        }
    };
    const inputs = json.get(entry, "inputs") orelse return null;
    if (inputs != .array) return null;
    const jobs = try gpa.alloc(InputJob, inputs.array.items.len);
    for (inputs.array.items, jobs) |pair, *job| {
        if (pair != .array or pair.array.items.len != 2 or pair.array.items[0] != .string or pair.array.items[1] != .string)
            return "input-missing";
        job.* = .{ .path = renderBytes(gpa, pair.array.items[0].string, roots) catch return "input-missing" };
    }
    sys.forEachParallel(InputJob, jobs, hashInput);
    // In order, so the reason names the first input that differs.
    for (inputs.array.items, jobs) |pair, job| {
        const digest = job.digest orelse return "input-missing";
        if (!std.mem.eql(u8, &digest, pair.array.items[1].string)) return "input-changed";
    }
    return null;
}

/// A non-incremental proc macro: compiled normally, identity recorded.
fn observable(inv: *const Invocation) bool {
    if (inv.crate_types.items.len != 1 or !std.mem.eql(u8, inv.crate_types.items[0], "proc-macro")) return false;
    if (inv.incremental or inv.native or inv.extra.len == 0) return false;
    const out = inv.out_dir orelse return false;
    if (!std.fs.path.isAbsolute(out) or !hasEmit(inv, "dep-info")) return false;
    for (inv.emits.items) |e| if (std.mem.indexOfScalar(u8, e, '=') != null) return false;
    if (!sys.isFile(inv.input)) return false;
    for (inv.externs.items) |e| if (e.path.len > 0 and !sys.isFile(e.path)) return false;
    return true;
}

const Candidate = struct { path: []const u8, mtime_ns: i128 };

fn newerFirst(_: void, a: Candidate, b: Candidate) bool {
    return a.mtime_ns > b.mtime_ns;
}

const Prepared = struct {
    inv: ?*Invocation = null,
    mode: Kind = .miss,
    roots: Roots = undefined,
    store: Store = undefined,
    secret: [32]u8 = undefined,
    key: Key = undefined,
};

fn prepare(gpa: Allocator, argv: []const []const u8, env: sys.Env, cwd: []const u8, store_root: ?[]const u8, hasher: *Hasher, p: *Prepared) Error!void {
    p.inv = try parse(gpa, argv);
    checkEligible(p.inv.?) catch |err| {
        if (err != error.Ineligible or !std.mem.eql(u8, why, "linked-crate-type") or !observable(p.inv.?)) return err;
        p.mode = .observe;
    };
    p.roots = try localRoots(gpa, p.inv.?, env, cwd);
    p.store = try Store.open(gpa, store_root orelse try defaultStore(gpa, env), true);
    p.secret = try p.store.secret();
    hasher.shared = .{ .store = p.store, .secret = p.secret };
    p.key = try computeKey(p.store, p.inv.?, env, cwd, p.roots, p.secret, hasher);
}

pub fn decide(gpa: Allocator, argv: []const []const u8, env: sys.Env, cwd: []const u8, store_root: ?[]const u8) Error!Decision {
    if (env.get(DISABLE_ENV)) |v| if (std.mem.eql(u8, v, "off")) return .{ .kind = .pass, .reason = "disabled" };
    var prep: Prepared = .{};
    const hasher = try gpa.create(Hasher);
    hasher.* = .{};
    prepare(gpa, argv, env, cwd, store_root, hasher, &prep) catch |err| {
        if (err == error.Ineligible) return .{ .kind = .pass, .reason = why, .inv = prep.inv };
        return err;
    };
    const mode = prep.mode;
    const roots = prep.roots;
    const store = prep.store;
    const secret = prep.secret;
    const key = prep.key;
    const inv = prep.inv;
    var d = Decision{ .kind = mode, .reason = "proc-macro", .inv = inv, .key = key, .roots = roots, .store = store, .secret = secret, .hasher = hasher };
    if (mode == .observe) return d;
    const directory = try store.entryDir(&key.l1);
    var reason: []const u8 = "no-entry";
    var candidates: std.ArrayList(Candidate) = .empty;
    if (sys.listDir(gpa, directory)) |names| {
        for (names) |name| {
            if (!std.mem.endsWith(u8, name, ".json")) continue;
            const p = try std.fs.path.join(gpa, &.{ directory, name });
            const st = sys.stat(p) catch continue;
            try candidates.append(gpa, .{ .path = p, .mtime_ns = st.mtime_ns });
        }
    } else |_| {}
    std.mem.sort(Candidate, candidates.items, {}, newerFirst);
    for (candidates.items[0..@min(candidates.items.len, MAX_VARIANTS)]) |cand| {
        const entry = loadEntry(store, cand.path) orelse {
            reason = "corrupt-entry";
            continue;
        };
        const mismatch = matchEntry(gpa, entry, roots, env, secret) catch |err| {
            if (err == error.Ineligible) {
                reason = "input-missing";
                continue;
            }
            return err;
        };
        if (mismatch) |m| {
            reason = m;
            continue;
        }
        d.kind = .hit;
        d.reason = "match";
        d.entry = entry;
        d.entry_path = cand.path;
        return d;
    }
    d.kind = .miss;
    d.reason = reason;
    return d;
}

// ------------------------------------------------------------------ restore

pub const Restored = struct { bytes: u64 = 0, clone: u32 = 0, copy: u32 = 0 };

const Staged = struct {
    tmp: []const u8,
    final: []const u8,
    kind: []const u8,
    digest: []const u8,
    /// Created at `final`, which did not exist: nothing to rename, and
    /// removed again if the restore fails.
    direct: bool = false,

    fn placed(st: Staged) []const u8 {
        return if (st.direct) st.final else st.tmp;
    }
};

/// One store blob to clone (or copy) into place and verify.
const Job = struct {
    blob: []const u8,
    tmp: []const u8,
    final: []const u8,
    staged: usize,
    direct: bool = false,
    digest: []const u8,
    mode: u32,
    method: clone.Method = .copy,
    err: ?anyerror = null,
};

fn runJob(job: *Job) void {
    // A fresh inode (clone or copy), never a link to the store blob,
    // holding bytes proven to match the digest. Straight at its final name
    // when that is free (a fresh checkout): a rename costs as much as the
    // clone.
    job.direct = true;
    job.method = clone.materializeVerified(job.blob, job.final, job.digest, false) catch |first| blk: {
        job.direct = false;
        if (first != error.Exists) {
            job.err = first;
            return;
        }
        break :blk clone.materializeVerified(job.blob, job.tmp, job.digest, false) catch |err| {
            job.err = err;
            return;
        };
    };
    sys.chmod(if (job.direct) job.final else job.tmp, job.mode) catch |err| {
        job.err = err;
    };
}

const InputJob = struct { path: []const u8, digest: ?[64]u8 = null };

fn hashInput(job: *InputJob) void {
    job.digest = clone.hashFile(job.path, false) catch null;
}

fn removeStaleObjects(gpa: Allocator, inv: *const Invocation, kept: []const Staged) Error!void {
    const out_dir = inv.out_dir.?;
    const dot_stem = try std.mem.concat(gpa, u8, &.{ try inv.unit(gpa), "." });
    var names: std.StringHashMapUnmanaged(void) = .empty;
    for (kept) |st| try names.put(gpa, sys.basename(st.final), {});
    for (try sys.listDir(gpa, out_dir)) |name| {
        if (names.contains(name) or !std.mem.startsWith(u8, name, dot_stem)) continue;
        if (!std.mem.endsWith(u8, name, ".rcgu.o") and !std.mem.endsWith(u8, name, ".rcgu.dwo")) continue;
        sys.unlinkIfExists(try std.fs.path.join(gpa, &.{ out_dir, name }));
    }
}

/// The stored blob a rendered output was made from, still open.
const Base = struct { fd: c_int, before: sys.Stat, data: []const u8, fork: ?[]const u8 };

/// Create `dest` holding `rendered`. With a base, `dest` starts as a clone
/// of it and only the 4 KiB blocks that differ are written, so the rest
/// stays shared with the store. A compressed base would be expanded by the
/// first write, so `dest` is written compressed instead, reusing the base's
/// chunks that did not change.
fn writePatched(gpa: Allocator, dest: []const u8, rendered: []const u8, base: ?Base) (Error || clone.Error)!clone.Method {
    if (base) |b| if (b.fork) |fork| {
        if (try compress.create(gpa, dest, rendered, 0o600, .{ .data = b.data, .fork = fork })) return .clone;
    } else if (try clone.cloneUnchanged(b.fd, b.before, dest)) {
        errdefer sys.unlinkIfExists(dest);
        // The clone carries the blob's read-only mode.
        try sys.chmod(dest, 0o600);
        const fd = try sys.openWrite(dest);
        defer sys.close(fd);
        const block = 4096;
        var off: usize = 0;
        while (off < rendered.len) : (off += block) {
            const end = @min(off + block, rendered.len);
            if (end > b.data.len or !std.mem.eql(u8, b.data[off..end], rendered[off..end]))
                try sys.pwriteAll(fd, rendered[off..end], off);
        }
        if (rendered.len != b.data.len) try sys.ftruncate(fd, rendered.len);
        return .clone;
    };
    const fd = try sys.createExcl(dest, 0o600);
    errdefer sys.unlinkIfExists(dest);
    defer sys.close(fd);
    try sys.writeAll(fd, rendered);
    return .copy;
}

/// Materialize every output under temporary names, verify, then publish.
pub fn restore(gpa: Allocator, d: Decision, out_fd: c_int, err_fd: c_int) Error!Restored {
    const store = d.store.?;
    const held = store.hold();
    defer if (held) |fd| sys.close(fd);
    const entry = d.entry.?;
    const roots = d.roots.?;
    const out_dir = d.inv.?.out_dir.?;
    var staged: std.ArrayList(Staged) = .empty;
    defer for (staged.items) |s| sys.unlinkIfExists(s.placed());
    var result: Restored = .{};
    var jobs: std.ArrayList(Job) = .empty;
    for (json.get(entry, "outputs").?.array.items) |output| {
        const name = json.getStr(output, "name").?;
        const digest = json.getStr(output, "sha256").?;
        const final = try std.fs.path.join(gpa, &.{ out_dir, name });
        const tmp_name = try std.fmt.allocPrint(gpa, ".{s}.slim-{d}-{s}", .{ name, sys.getpid(), sys.randomHex(4) });
        const tmp = try std.fs.path.join(gpa, &.{ out_dir, tmp_name });
        const blob = try store.objectPath(digest);
        const mode: u32 = @intCast(json.getInt(output, "mode").? & 0o777);
        result.bytes += @intCast(json.getInt(output, "size").?);
        const template = json.truthy(json.get(output, "template"));
        const relocated = json.truthy(json.get(output, "macho"));
        var on_disk = digest;
        if (template or relocated) {
            const blob_fd = sys.openRead(blob, true) catch |err| {
                if (err == error.NotFound) return ineligible("missing-blob");
                return err;
            };
            defer sys.close(blob_fd);
            const before = try sys.fstat(blob_fd);
            const data = try sys.readFd(gpa, blob_fd);
            if (!std.mem.eql(u8, &sha256Hex(data), digest)) {
                store.quarantine(blob, "blob");
                return ineligible("corrupt-blob");
            }
            const rendered = if (template) try renderBytes(gpa, data, roots) else try renderMachO(gpa, data, roots);
            // Only a shared library is ever hashed again, as an extern.
            if (relocated) on_disk = if (std.mem.endsWith(u8, name, ".dylib") or std.mem.endsWith(u8, name, ".so"))
                try gpa.dupe(u8, &sha256Hex(rendered))
            else
                "";
            var st: Staged = .{ .tmp = tmp, .final = final, .kind = json.getStr(output, "kind") orelse "", .digest = on_disk, .direct = true };
            const base: ?Base = if (relocated) .{ .fd = blob_fd, .before = before, .data = data, .fork = try compress.readFork(gpa, blob_fd) } else null;
            const method = writePatched(gpa, final, rendered, base) catch |err| blk: {
                if (err == error.DigestMismatch) return ineligible("corrupt-blob");
                if (err != error.Exists) return err;
                st.direct = false;
                break :blk writePatched(gpa, tmp, rendered, base) catch |e| {
                    if (e == error.DigestMismatch) return ineligible("corrupt-blob");
                    return e;
                };
            };
            try staged.append(gpa, st);
            switch (method) {
                .clone => result.clone += 1,
                .copy => {},
            }
            try sys.chmod(st.placed(), mode);
        } else {
            try staged.append(gpa, .{ .tmp = tmp, .final = final, .kind = json.getStr(output, "kind") orelse "", .digest = on_disk });
            try jobs.append(gpa, .{ .blob = blob, .tmp = tmp, .final = final, .staged = staged.items.len - 1, .digest = digest, .mode = mode });
        }
    }
    sys.forEachParallel(Job, jobs.items, runJob);
    // Before any early return, so a failure removes what was placed.
    for (jobs.items) |job| staged.items[job.staged].direct = job.direct;
    for (jobs.items) |job| {
        if (job.err) |err| switch (err) {
            error.NotFound => return ineligible("missing-blob"),
            error.DigestMismatch => {
                store.quarantine(job.blob, "blob");
                return ineligible("corrupt-blob");
            },
            error.NoSpace => return ineligible("disk-full"),
            else => return @as(Error, @errorCast(err)),
        };
        switch (job.method) {
            .clone => result.clone += 1,
            .copy => result.copy += 1,
        }
    }
    // Fresh mtimes, in output order: Cargo compares dependency output
    // times, and a restored file must look exactly as new as a compiled one.
    for (staged.items) |st| try sys.touch(st.placed());
    var streams: [2]?[]const u8 = .{ null, null };
    inline for (.{ "stdout", "stderr" }, 0..) |name, i| {
        if (json.getStr(entry, name)) |digest| if (digest.len > 0) {
            const blob = try store.objectPath(digest);
            const data = sys.readFile(gpa, blob) catch |err| {
                if (err == error.NotFound) return ineligible("missing-blob");
                return err;
            };
            if (!std.mem.eql(u8, &sha256Hex(data), digest)) {
                store.quarantine(blob, "blob");
                return ineligible("corrupt-blob");
            }
            streams[i] = try renderBytes(gpa, data, roots);
        };
    }
    for (staged.items) |s| if (!s.direct) try sys.rename(s.tmp, s.final);
    // Restored over an earlier build of this unit: its other codegen-unit
    // objects are leftovers no binary of this build names, and they would
    // make the unit's next compile look stale to collect().
    for (staged.items) |st| if (!st.direct) {
        removeStaleObjects(gpa, d.inv.?, staged.items) catch {};
        break;
    };
    // Dependents hash these as externs: spare them the work.
    if (d.hasher) |h| for (staged.items) |s| {
        if (std.mem.eql(u8, s.kind, "link") or std.mem.eql(u8, s.kind, "metadata")) h.remember(gpa, s.final, s.digest);
    };
    staged.clearRetainingCapacity();
    if (streams[0]) |data| sys.writeAll(out_fd, data) catch {};
    if (streams[1]) |data| sys.writeAll(err_fd, data) catch {};
    return result;
}

// ------------------------------------------------------------------ insert

/// A stored Mach-O with this checkout's roots written back and re-signed.
fn renderMachO(gpa: Allocator, data: []const u8, roots: Roots) Error![]const u8 {
    var pairs: std.ArrayList(macho.Pair) = .empty;
    for (TOKENS) |token| {
        const present = macho.stringsContain(data, &.{token}) catch return ineligible("macho-layout");
        if (!present) continue;
        const root = roots.tokenRoot(token) orelse return ineligible("missing-root");
        try pairs.append(gpa, .{ .from = token, .to = root });
    }
    return macho.relocate(gpa, data, pairs.items) catch |err| {
        if (err == error.Unsupported) return ineligible("macho-layout");
        return error.OutOfMemory;
    };
}

/// An output still open, with its stat from before it was read.
pub const Source = struct { fd: c_int, before: sys.Stat };

/// The compiled file a blob was made from, to be replaced by a clone of it.
const Output = struct {
    path: []const u8,
    kind: []const u8,
    fd: c_int,
    before: sys.Stat,
    mode: u32,
    /// The file's own bytes when the blob holds tokens in their place.
    original: ?[]const u8 = null,
};

const Blob = struct { data: []const u8, source: ?Source, output: ?Output = null };

const Collected = struct {
    fds: std.ArrayList(c_int) = .empty,
    outputs: Value,
    blobs: std.StringArrayHashMapUnmanaged(Blob),
    pinned: Value,
    dep_info_digest: []const u8,
    /// Objects rustc left beside an archive that already holds them.
    redundant: std.ArrayList([]const u8) = .empty,
};

/// Read the unit's outputs after a successful compile.
fn collect(gpa: Allocator, d: Decision, started_ns: i128, c: *Collected) Error!void {
    c.* = .{ .outputs = json.array(gpa), .blobs = .empty, .pinned = json.object(), .dep_info_digest = "" };
    const inv = d.inv.?;
    const roots = d.roots.?;
    const out_dir = inv.out_dir.?;
    var names = try expectedOutputs(gpa, inv);
    const stem = try inv.unit(gpa);
    const dot_stem = try std.mem.concat(gpa, u8, &.{ stem, "." });
    const lib_stem = try std.mem.concat(gpa, u8, &.{ "lib", stem, "." });
    for (try sys.listDir(gpa, out_dir)) |name| {
        if (names.contains(name)) continue;
        if (!std.mem.startsWith(u8, name, dot_stem) and !std.mem.startsWith(u8, name, lib_stem)) continue;
        // With split-debuginfo=unpacked the objects stay beside the linked
        // artifact, whose debug map points at them: they are outputs too.
        if (std.mem.startsWith(u8, name, dot_stem) and (std.mem.endsWith(u8, name, ".rcgu.o") or std.mem.endsWith(u8, name, ".rcgu.dwo"))) {
            // Not so beside an rlib on macOS: the archive holds every object
            // whole, and the debug map of whatever links it names them as
            // its members. Nothing reads the loose copies.
            if (sys.is_darwin and !isLinked(inv) and std.mem.endsWith(u8, name, ".rcgu.o")) {
                try c.redundant.append(gpa, try std.fs.path.join(gpa, &.{ out_dir, name }));
                continue;
            }
            try names.put(gpa, name, "object");
        } else return ineligible("unexpected-outputs");
    }
    const sorted = try gpa.dupe([]const u8, names.keys());
    std.mem.sort([]const u8, sorted, {}, sys.lessThan);
    for (sorted) |name| {
        const kind = names.get(name).?;
        const p = try std.fs.path.join(gpa, &.{ out_dir, name });
        const info = sys.lstat(p) catch |err| {
            if (err == error.NotFound) return ineligible("missing-output");
            return err;
        };
        // Anything older than this compile is a leftover, not its output.
        // An incremental compile hard-links the codegen units it reuses
        // from its session: their mtime is old, but the new link sets
        // ctime, which no user can set back.
        const stale = @max(info.mtime_ns, info.ctime_ns) < started_ns - 50_000_000;
        // Codegen-unit names change between incremental compiles, so the
        // last compile's objects stay beside this one's; no binary of this
        // compile names them.
        if (stale and info.isReg() and std.mem.eql(u8, kind, "object")) continue;
        if (!info.isReg() or stale) return ineligible("stale-output");
        const fd = try sys.openRead(p, true);
        try c.fds.append(gpa, fd);
        const before = try sys.fstat(fd);
        // Stored after the wrapper returned: a later compile may be writing
        // here, and what gets stored must be what rustc left.
        if (d.snapshot) |snap| {
            const then = snap.get(name) orelse return ineligible("output-changed");
            if (!sameBytes(then, before)) return ineligible("output-changed");
        }
        var data = try sys.readFd(gpa, fd);
        if (!sameBytes(before, try sys.fstat(fd))) return ineligible("output-changed");
        const raw = data;
        var record = json.object();
        try json.put(gpa, &record, "name", json.str(name));
        try json.put(gpa, &record, "kind", json.str(kind));
        try json.put(gpa, &record, "mode", json.int(info.mode & 0o777));
        try json.put(gpa, &record, "size", json.int(data.len));
        const template = std.mem.eql(u8, kind, "dep-info");
        const relocated = std.mem.eql(u8, kind, "link") and isLinked(inv) and macho.isMachO(data);
        if (template) {
            data = @constCast(try templateBytes(gpa, data, roots));
            try json.put(gpa, &record, "template", .{ .bool = true });
        } else {
            if (relocated) {
                // The debug map names this checkout's objects: store tokens.
                if (macho.stringsContain(data, &TOKENS) catch return ineligible("macho-layout")) return ineligible("token-collision");
                var pairs: std.ArrayList(macho.Pair) = .empty;
                for (roots.ordered()) |maybe| if (maybe) |r| try pairs.append(gpa, .{ .from = r.path, .to = r.token });
                data = macho.relocate(gpa, data, pairs.items) catch |err| {
                    if (err == error.Unsupported) return ineligible("macho-layout");
                    return error.OutOfMemory;
                };
                try json.put(gpa, &record, "macho", .{ .bool = true });
            }
            for (roots.ordered()) |maybe| {
                const root = maybe orelse continue;
                // The artifact embeds this worktree's path: reuse it only at
                // the same path, never relocated.
                if (root.path.len > 0 and std.mem.indexOf(u8, data, root.path) != null)
                    try json.put(gpa, &c.pinned, root.name, json.str(root.path));
            }
        }
        const digest = try gpa.dupe(u8, &sha256Hex(data));
        try json.put(gpa, &record, "sha256", json.str(digest));
        try c.blobs.put(gpa, digest, .{
            .data = data,
            .source = if (template or relocated) null else .{ .fd = fd, .before = before },
            .output = if (template) null else .{ .path = p, .kind = kind, .fd = fd, .before = before, .mode = info.mode & 0o777, .original = if (relocated) raw else null },
        });
        // Dependents hash this output as an extern: spare them the work.
        if (!template and !relocated and !std.mem.eql(u8, kind, "dep-info")) if (d.hasher) |h| h.record(gpa, p, before, digest);
        if (template) c.dep_info_digest = digest;
        try json.push(&c.outputs, record);
    }
}

/// `since` is when the compile started: an input modified after that may
/// not be what rustc read, so its hash must not describe the outputs.
fn depInfoRecord(gpa: Allocator, d: Decision, text: []const u8, env: sys.Env, cwd: []const u8, since: ?i128) Error!struct { Value, Value } {
    const roots = d.roots.?;
    const info = try parseDepInfo(gpa, text);
    if (info.inputs.len == 0) return ineligible("empty-dep-info");
    var inputs = json.array(gpa);
    for (info.inputs) |raw| {
        const p = if (std.fs.path.isAbsolute(raw)) raw else try std.fs.path.join(gpa, &.{ cwd, raw });
        const n = try normalize(gpa, p, roots);
        try requireUtf8(n);
        if (since) |start| if ((try sys.stat(p)).mtime_ns >= start) return ineligible("input-modified");
        var pair = json.array(gpa);
        try json.push(&pair, json.str(n));
        try json.push(&pair, json.str(try gpa.dupe(u8, &try d.hasher.?.file(gpa, p))));
        try json.push(&inputs, pair);
    }
    var env_deps = json.object();
    for (info.env_deps) |dep| {
        try requireUtf8(dep.name);
        const v: Value = if (env.get(dep.name)) |cur| json.str(try macNormalized(gpa, d.secret, cur, roots)) else .null;
        try json.put(gpa, &env_deps, dep.name, v);
    }
    return .{ inputs, env_deps };
}

fn roundTo(x: f64, comptime places: comptime_int) f64 {
    const scale = std.math.pow(f64, 10, places);
    return @round(x * scale) / scale;
}

pub const Inserted = struct { variant: []const u8, pinned: [][]const u8, bytes: u64, methods: Value };

pub fn insert(gpa: Allocator, d: Decision, stdout: []const u8, stderr: []const u8, env: sys.Env, cwd: []const u8, started_ns: i128, rustc_ms: f64) Error!Inserted {
    const store = d.store.?;
    const held = store.hold();
    defer if (held) |fd| sys.close(fd);
    const roots = d.roots.?;
    const inv = d.inv.?;
    var c: Collected = undefined;
    collect(gpa, d, started_ns, &c) catch |err| {
        for (c.fds.items) |fd| sys.close(fd);
        return err;
    };
    defer for (c.fds.items) |fd| sys.close(fd);
    const text = try renderBytes(gpa, c.blobs.get(c.dep_info_digest).?.data, roots);
    const record = try depInfoRecord(gpa, d, text, env, cwd, started_ns);
    var stream_digests: [2]Value = .{ .null, .null };
    for ([_][]const u8{ stdout, stderr }, 0..) |data, i| {
        if (data.len == 0) continue;
        const templated = try templateBytes(gpa, data, roots);
        const digest = try gpa.dupe(u8, &sha256Hex(templated));
        stream_digests[i] = json.str(digest);
        try c.blobs.put(gpa, digest, .{ .data = templated, .source = null });
    }
    var methods = json.object();
    const jobs = try gpa.alloc(BlobJob, c.blobs.count());
    for (c.blobs.keys(), c.blobs.values(), jobs) |digest, blob, *job| job.* = .{ .store = store, .digest = digest, .blob = blob, .d = &d };
    // A unit can have hundreds of objects, each compressed and read back.
    sys.forEachParallel(BlobJob, jobs, putBlobJob);
    for (jobs) |job| {
        if (job.err) |err| return @as(Error, @errorCast(err));
        const prev = json.getInt(methods, job.method) orelse 0;
        try json.put(gpa, &methods, job.method, json.int(prev + 1));
    }
    var entry = json.object();
    try json.put(gpa, &entry, "schema", json.int(SCHEMA));
    try json.put(gpa, &entry, "l1", json.str(&d.key.?.l1));
    try json.put(gpa, &entry, "crate", json.str(inv.crate_name));
    try json.put(gpa, &entry, "extra", json.str(inv.extra));
    try json.put(gpa, &entry, "created", json.float(sys.now()));
    try json.put(gpa, &entry, "pinned", c.pinned);
    try json.put(gpa, &entry, "inputs", record[0]);
    try json.put(gpa, &entry, "env_deps", record[1]);
    try json.put(gpa, &entry, "outputs", c.outputs);
    try json.put(gpa, &entry, "stdout", stream_digests[0]);
    try json.put(gpa, &entry, "stderr", stream_digests[1]);
    try json.put(gpa, &entry, "dims", d.key.?.dims);
    try json.put(gpa, &entry, "rustc_ms", json.float(roundTo(rustc_ms, 1)));
    var variant_input = json.array(gpa);
    try json.push(&variant_input, c.pinned);
    try json.push(&variant_input, record[0]);
    try json.push(&variant_input, record[1]);
    const variant = try gpa.dupe(u8, (try canonicalHash(gpa, variant_input))[0..32]);
    const directory = try store.entryDir(&d.key.?.l1);
    try sys.mkdirAll(directory, 0o700);
    const file = try std.fs.path.join(gpa, &.{ directory, try std.mem.concat(gpa, u8, &.{ variant, ".json" }) });
    try store.writeAtomic(file, try json.canonical(gpa, entry), 0o600);
    // Before the session is compressed: an incremental compile links these
    // from it, and dropping a link moves the session file's ctime, which
    // compaction would take for a rewrite.
    for (c.redundant.items) |p| sys.unlinkIfExists(p);
    // Rustc's incremental session holds hard links of the objects just
    // replaced and other large files: share or compress them too.
    var compact: std.ArrayList(IncJob) = .empty;
    if (compress.enabled) for (incrementalFiles(gpa, inv, started_ns) catch &.{}) |f| {
        const owner = for (jobs) |*job| {
            const out = job.blob.output orelse continue;
            if (out.original == null and out.before.dev == f.stat.dev and out.before.ino == f.stat.ino) break job;
        } else null;
        if (owner) |job| try job.links.append(gpa, f.path) else try compact.append(gpa, .{ .path = f.path });
    };
    sys.forEachParallel(BlobJob, jobs, shareJob);
    sys.forEachParallel(IncJob, compact.items, compactJob);
    const pinned_names = try gpa.dupe([]const u8, c.pinned.object.keys());
    std.mem.sort([]const u8, pinned_names, {}, sys.lessThan);
    var total: u64 = 0;
    for (c.outputs.array.items) |o| total += @intCast(json.getInt(o, "size").?);
    return .{ .variant = variant, .pinned = @constCast(pinned_names), .bytes = total, .methods = methods };
}

const BlobJob = struct {
    store: Store,
    digest: []const u8,
    blob: Blob,
    d: *const Decision,
    method: []const u8 = "",
    /// Set when this job wrote the blob compressed.
    created: sys.Stat = undefined,
    /// Other names of the output's inode (rustc's incremental session).
    links: std.ArrayList([]const u8) = .empty,
    err: ?anyerror = null,
};

// Each job allocates from its own arena: the wrapper's is not thread-safe.
// Methods are static strings, so nothing a job returns outlives its arena.
fn putBlobJob(job: *BlobJob) void {
    var arena = std.heap.ArenaAllocator.init(std.heap.c_allocator);
    defer arena.deinit();
    var store = job.store;
    store.gpa = arena.allocator();
    job.method = store.putBlob(job.blob.data, job.digest, job.blob.source, &job.created) catch |err| {
        job.err = err;
        return;
    };
}

fn shareJob(job: *BlobJob) void {
    const out = job.blob.output orelse return;
    // A clone of the output already shares its blocks with the blob. So
    // does a codegen unit an incremental compile reused: rustc linked it
    // from its session, where an earlier store left a clone of the blob.
    if (std.mem.eql(u8, job.method, "clone") or compress.isCompressed(out.fd)) return;
    var arena = std.heap.ArenaAllocator.init(std.heap.c_allocator);
    defer arena.deinit();
    var d = job.d.*;
    var store = d.store.?;
    store.gpa = arena.allocator();
    d.store = store;
    const created: ?sys.Stat = if (std.mem.eql(u8, job.method, "compress")) job.created else null;
    shareOutput(arena.allocator(), d, job.digest, job.blob.data, out, created, job.links.items) catch {};
}

/// Replace a just-compiled output by a clone of its blob (compressed, or
/// stored earlier by another checkout), or for a relocated Mach-O by a
/// compressed copy reusing the blob's chunks, so the target directory and
/// the store share blocks. Best effort: any failure keeps rustc's file.
fn shareOutput(gpa: Allocator, d: Decision, digest: []const u8, data: []const u8, out: Output, created: ?sys.Stat, links: []const []const u8) Error!void {
    const blob = try d.store.?.objectPath(digest);
    const tmp = try siblingTmp(gpa, out.path);
    defer sys.unlinkIfExists(tmp);
    if (out.original) |original| {
        const fd = try sys.openRead(blob, true);
        defer sys.close(fd);
        const fork = try compress.readFork(gpa, fd) orelse return;
        if (!try compress.create(gpa, tmp, original, 0o600, .{ .data = data, .fork = fork })) return;
    } else if (created) |id| {
        // Written and read back by this process: still that inode, unchanged.
        const fd = try sys.openRead(blob, true);
        defer sys.close(fd);
        const now = try sys.fstat(fd);
        if (!clone.unchanged(id, now)) return;
        if (!try clone.cloneUnchanged(fd, now, tmp)) return;
    } else {
        const method = clone.materializeVerified(blob, tmp, digest, false) catch return;
        if (method != .clone) return;
    }
    try sys.chmod(tmp, out.mode);
    // Cargo compares output times: the replacement must look as old as rustc's file.
    try sys.setMtime(tmp, out.before.mtime_ns);
    if (!sameBytes(out.before, try sys.fstat(out.fd))) return;
    const link_tmps = try gpa.alloc([]const u8, links.len);
    var made: usize = 0;
    defer for (link_tmps[0..made]) |t| sys.unlinkIfExists(t);
    if (links.len > 0) {
        const fd = try sys.openRead(tmp, true);
        defer sys.close(fd);
        const st = try sys.fstat(fd);
        for (links, link_tmps) |link, *t| {
            t.* = try siblingTmp(gpa, link);
            if (!try clone.cloneUnchanged(fd, st, t.*)) return;
            made += 1;
            try sys.chmod(t.*, out.mode);
            try sys.setMtime(t.*, out.before.mtime_ns);
        }
    }
    if (!try exchange(tmp, out.path, out.before)) return;
    for (links, link_tmps) |link, t| _ = exchange(t, link, out.before) catch {};
    if (d.snapshot != null and std.mem.eql(u8, out.kind, "link")) shareUplifted(gpa, d, out, out.original orelse data) catch {};
    // Dependents hash this output as an extern: spare them the work.
    if (out.original == null and !std.mem.eql(u8, out.kind, "dep-info")) if (d.hasher) |h| h.remember(gpa, out.path, digest);
}

/// Put `replacement` at `path` if `path` still names the file that was
/// read. The two are swapped atomically and what came out is checked: when
/// a later compile replaced or rewrote the file in the meantime, the swap
/// is undone. Either way the displaced file ends up at `replacement`,
/// which the caller removes.
fn exchange(replacement: []const u8, path: []const u8, expected: sys.Stat) Error!bool {
    try sys.swap(replacement, path);
    const displaced = sys.lstat(replacement) catch return true;
    if (sameBytes(expected, displaced)) return true;
    try sys.swap(replacement, path);
    return false;
}

/// Cargo copies a finished unit's final artifact out of `deps/` (a clone
/// on macOS, a hard link elsewhere). When the store runs after the wrapper
/// returned, Cargo may have taken that copy from rustc's file, which would
/// then keep its blocks to itself: give the copy the shared ones too.
fn shareUplifted(gpa: Allocator, d: Decision, out: Output, bytes: []const u8) Error!void {
    // Cargo's layouts differ in how deep a unit's directory sits, but the
    // directory the copies land in is the one holding its lock file. With a
    // build directory apart from the target directory there is no finding it.
    var profile = d.inv.?.out_dir.?;
    for (0..5) |_| {
        profile = sys.dirname(profile);
        if (sys.exists(try std.fs.path.join(gpa, &.{ profile, ".cargo-lock" }))) break;
    } else return;
    const fd = try sys.openRead(out.path, true);
    defer sys.close(fd);
    const shared = try sys.fstat(fd);
    for ([_][]const u8{ profile, try std.fs.path.join(gpa, &.{ profile, "examples" }) }) |dir| for (sys.listDir(gpa, dir) catch continue) |name| {
        const p = try std.fs.path.join(gpa, &.{ dir, name });
        // Dot names are this store's own temporary files.
        if (name[0] == '.' or std.mem.eql(u8, p, out.path)) continue;
        const info = sys.lstat(p) catch continue;
        if (!info.isReg() or info.size != out.before.size or info.mtime_ns != out.before.mtime_ns) continue;
        if (info.ino == shared.ino and info.dev == shared.dev) continue;
        if (info.ino != out.before.ino or info.dev != out.before.dev) {
            const copy = sys.openRead(p, true) catch continue;
            defer sys.close(copy);
            if (!sameBytes(info, try sys.fstat(copy)) or compress.isCompressed(copy)) continue;
            if (!std.mem.eql(u8, try sys.readFd(gpa, copy), bytes)) continue;
        }
        const tmp = try siblingTmp(gpa, p);
        defer sys.unlinkIfExists(tmp);
        if (!try clone.cloneUnchanged(fd, shared, tmp)) return;
        try sys.chmod(tmp, info.mode & 0o777);
        try sys.setMtime(tmp, info.mtime_ns);
        _ = try exchange(tmp, p, info);
    };
}

pub fn siblingTmp(gpa: Allocator, p: []const u8) Allocator.Error![]const u8 {
    const dir = sys.dirname(p);
    return std.fmt.allocPrint(gpa, "{s}/.{s}.slim-{d}-{s}", .{ if (dir.len == 0) "." else dir, sys.basename(p), sys.getpid(), sys.randomHex(4) });
}

const IncFile = struct { path: []const u8, stat: sys.Stat };

/// Large files of the incremental sessions this compile wrote for the
/// unit's crate (`<incremental>/<crate>-<hash>/s-*/`).
fn incrementalFiles(gpa: Allocator, inv: *const Invocation, started_ns: i128) Error![]IncFile {
    var found: std.ArrayList(IncFile) = .empty;
    if (inv.incremental_dir.len == 0) return found.items;
    const crate_prefix = try std.mem.concat(gpa, u8, &.{ inv.crate_name, "-" });
    for (try sys.listDir(gpa, inv.incremental_dir)) |name| {
        if (!std.mem.startsWith(u8, name, crate_prefix)) continue;
        const crate_dir = try std.fs.path.join(gpa, &.{ inv.incremental_dir, name });
        for (sys.listDir(gpa, crate_dir) catch continue) |session| {
            // A "-working" session belongs to a compile that is still writing it.
            if (!std.mem.startsWith(u8, session, "s-") or std.mem.endsWith(u8, session, ".lock") or std.mem.endsWith(u8, session, "-working")) continue;
            const dir = try std.fs.path.join(gpa, &.{ crate_dir, session });
            const info = sys.lstat(dir) catch continue;
            if (!info.isDir() or info.mtime_ns < started_ns - 50_000_000) continue;
            for (sys.listDir(gpa, dir) catch continue) |file| {
                const p = try std.fs.path.join(gpa, &.{ dir, file });
                const st = sys.lstat(p) catch continue;
                if (st.isReg() and compress.wanted(st.size)) try found.append(gpa, .{ .path = p, .stat = st });
            }
        }
    }
    return found.items;
}

const IncJob = struct { path: []const u8 };

fn compactJob(job: *IncJob) void {
    var arena = std.heap.ArenaAllocator.init(std.heap.c_allocator);
    defer arena.deinit();
    compactInPlace(arena.allocator(), job.path) catch {};
}

/// Replace `p` by a compressed file with the same bytes, mode and times.
/// Rustc never writes a finished session's files again: the next session
/// links or copies them.
fn compactInPlace(gpa: Allocator, p: []const u8) Error!void {
    const fd = try sys.openRead(p, true);
    defer sys.close(fd);
    if (compress.isCompressed(fd)) return;
    const before = try sys.fstat(fd);
    const data = try sys.readFd(gpa, fd);
    const tmp = try siblingTmp(gpa, p);
    defer sys.unlinkIfExists(tmp);
    if (!try compress.create(gpa, tmp, data, 0o600, null)) return;
    try sys.chmod(tmp, before.mode & 0o777);
    try sys.setMtime(tmp, before.mtime_ns);
    if (!clone.unchanged(before, try sys.fstat(fd)) or (try sys.lstat(p)).ino != before.ino) return;
    try sys.rename(tmp, p);
}

/// Map a freshly linked proc macro's bytes to the identity of its inputs.
pub fn recordIdentity(gpa: Allocator, d: Decision, env: sys.Env, cwd: []const u8) Error![]const u8 {
    const inv = d.inv.?;
    const store = d.store.?;
    const out_dir = inv.out_dir.?;
    const stem = try inv.unit(gpa);
    const dep_info = try sys.readFile(gpa, try std.fs.path.join(gpa, &.{ out_dir, try std.mem.concat(gpa, u8, &.{ stem, ".d" }) }));
    const record = try depInfoRecord(gpa, d, dep_info, env, cwd, null);
    var parts = json.array(gpa);
    try json.push(&parts, json.str(&d.key.?.l1));
    try json.push(&parts, record[0]);
    try json.push(&parts, record[1]);
    const identity = try canonicalHash(gpa, parts);
    const lib_stem = try std.mem.concat(gpa, u8, &.{ "lib", stem, "." });
    const dll = try std.mem.concat(gpa, u8, &.{ stem, ".dll" });
    var recorded: usize = 0;
    for (try sys.listDir(gpa, out_dir)) |name| {
        const ext = std.fs.path.extension(name);
        const linked = (std.mem.startsWith(u8, name, lib_stem) and (std.mem.eql(u8, ext, ".dylib") or std.mem.eql(u8, ext, ".so"))) or
            std.mem.eql(u8, name, dll);
        if (!linked) continue;
        const digest = try d.hasher.?.file(gpa, try std.fs.path.join(gpa, &.{ out_dir, name }));
        const target = try store.identPath(&digest);
        try sys.mkdirOk(sys.dirname(target), 0o700);
        try store.writeAtomic(target, &identity, 0o444);
        recorded += 1;
    }
    if (recorded == 0) return ineligible("no-linked-output");
    return gpa.dupe(u8, identity[0..16]);
}

// ------------------------------------------------------------------ tests

test "parse and eligibility reasons" {
    var arena = std.heap.ArenaAllocator.init(std.testing.allocator);
    defer arena.deinit();
    const a = arena.allocator();
    try std.testing.expectError(error.Ineligible, parse(a, &.{ "/bin/cc", "x" }));
    try std.testing.expectEqualStrings("foreign-wrapper", why);
    try std.testing.expectError(error.Ineligible, parse(a, &.{ "rustc", "--weird=1", "lib.rs" }));
    try std.testing.expectEqualStrings("unknown-option:--weird", why);
    const inv = try parse(a, &.{ "rustc", "--crate-name", "dep", "--edition=2021", "src/lib.rs", "--crate-type", "lib", "--emit=dep-info,metadata,link", "-C", "extra-filename=-abc", "--out-dir", "/x/out", "-Cincremental=/x/inc", "--extern", "foo=/x/libfoo.rlib" });
    try std.testing.expectEqualStrings("dep", inv.crate_name);
    try std.testing.expectEqualStrings("-abc", inv.extra);
    try std.testing.expect(inv.incremental);
    try std.testing.expectEqual(@as(usize, 3), inv.emits.items.len);
    try std.testing.expectError(error.Ineligible, checkEligible(inv));
    try std.testing.expectEqualStrings("incremental", why);
}

test "entries with a size no file can have are not valid" {
    var arena = std.heap.ArenaAllocator.init(std.testing.allocator);
    defer arena.deinit();
    const a = arena.allocator();
    const digest: [64]u8 = @splat('a');
    inline for (.{ .{ "12", true }, .{ "0", true }, .{ "-1", false }, .{ "1e300", false }, .{ "\"12\"", false } }) |case| {
        const text = try std.fmt.allocPrint(a, "{{\"schema\":1,\"outputs\":[{{\"name\":\"libx.rlib\",\"sha256\":\"{s}\",\"mode\":420,\"size\":{s}}}]}}", .{ &digest, case[0] });
        try std.testing.expectEqual(case[1], validEntry(try json.parse(a, text)));
    }
}

test "templates round trip and refuse collisions" {
    var arena = std.heap.ArenaAllocator.init(std.testing.allocator);
    defer arena.deinit();
    const a = arena.allocator();
    const roots = Roots{ .build = "/w/target", .target = "/w/target/sub" };
    const t = try templateBytes(a, "/w/target/sub/x /w/target/y", roots);
    try std.testing.expectEqualStrings(TARGET_TOKEN ++ "/x " ++ BUILD_TOKEN ++ "/y", t);
    try std.testing.expectEqualStrings("/w/target/sub/x /w/target/y", try renderBytes(a, t, roots));
    try std.testing.expectError(error.Ineligible, templateBytes(a, BUILD_TOKEN, roots));
    try std.testing.expectError(error.Ineligible, renderBytes(a, TARGET_TOKEN, .{ .build = "/b" }));
    try std.testing.expectError(error.Ineligible, templateBytes(a, "x", .{ .build = "/b\"q" }));
}

test "dep-info parsing" {
    var arena = std.heap.ArenaAllocator.init(std.testing.allocator);
    defer arena.deinit();
    const info = try parseDepInfo(arena.allocator(), "/o/dep.d: src/lib.rs src/a\\ b.rs\n\nsrc/lib.rs:\nsrc/a\\ b.rs:\n\n# env-dep:FOO=bar\n# env-dep:BAZ\n");
    try std.testing.expectEqual(@as(usize, 2), info.inputs.len);
    try std.testing.expectEqualStrings("src/a b.rs", info.inputs[1]);
    try std.testing.expectEqualStrings("bar", info.env_deps[0].value.?);
    try std.testing.expect(info.env_deps[1].value == null);
}

test "dep-info keeps every input name as rustc writes it" {
    var arena = std.heap.ArenaAllocator.init(std.testing.allocator);
    defer arena.deinit();
    // As written by rustc 1.100: only spaces are escaped; backslashes, colons
    // and '#' are left as they are.
    const text = "lib.d: lib.rs #hash.rs w.rs\\ p\\ q.rs t\\.rs d\\\\x.rs r:s.rs b\\\\ c.rs\n\n" ++
        "lib.rs:\n#hash.rs:\nw.rs\\:\np\\ q.rs:\nt\\.rs:\nd\\\\x.rs:\nr:s.rs:\nb\\\\ c.rs:\n\n" ++
        "# env-dep:FOO=1\n";
    const info = try parseDepInfo(arena.allocator(), text);
    const want = [_][]const u8{ "lib.rs", "#hash.rs", "w.rs\\", "p q.rs", "t\\.rs", "d\\\\x.rs", "r:s.rs", "b\\ c.rs" };
    try std.testing.expectEqual(want.len, info.inputs.len);
    for (want, info.inputs) |w, got| try std.testing.expectEqualStrings(w, got);
}

test "arg labels never include values" {
    var arena = std.heap.ArenaAllocator.init(std.testing.allocator);
    defer arena.deinit();
    const a = arena.allocator();
    const labels = try argLabels(a, &.{ "--cfg", "feature=\"x\"", "-Cdebuginfo=2", "-C", "opt-level=3", "src/lib.rs", "--edition=2021", "-g" });
    const text = try json.canonical(a, labels);
    try std.testing.expectEqualStrings("[\"--cfg\",\"--cfg=...\",\"-C debuginfo=...\",\"-C\",\"-C opt-level=...\",\"(input)\",\"--edition=...\",\"-g\"]", text);
}

test "shared digests: recalled only for the same file contents and key" {
    var arena = std.heap.ArenaAllocator.init(std.testing.allocator);
    defer arena.deinit();
    const a = arena.allocator();
    const dir = try std.fmt.allocPrint(a, "/tmp/cargo-slim-zig-digest-{d}", .{sys.getpid()});
    defer sys.removeTree(a, dir) catch {};
    const store = try Store.open(a, try std.fs.path.join(a, &.{ dir, "store" }), true);
    const file = try std.fs.path.join(a, &.{ dir, "big.rlib" });
    const fd = try sys.createExcl(file, 0o644);
    const big = try a.alloc(u8, Hasher.SHARED_MIN);
    @memset(big, 'x');
    try sys.writeAll(fd, big);
    sys.close(fd);
    var first = Hasher{ .shared = .{ .store = store, .secret = try store.secret() } };
    const digest = try first.file(a, file);
    // Another process with the same secret finds the record.
    var second = Hasher{ .shared = first.shared };
    try std.testing.expectEqualStrings(&digest, &(second.recall(a, file, try sys.stat(file)).?));
    // A different secret (someone else's record) is not trusted.
    var other = Hasher{ .shared = .{ .store = store, .secret = @splat(7) } };
    try std.testing.expect(other.recall(a, file, try sys.stat(file)) == null);
    // Rewriting the file in place (same size) changes ctime: no recall.
    var buf: sys.Path = undefined;
    const again = std.c.open(try sys.z(file, &buf), .{ .ACCMODE = .WRONLY });
    try std.testing.expect(again >= 0);
    big[0] = 'y';
    try sys.writeAll(again, big);
    sys.close(again);
    try std.testing.expect(second.recall(a, file, try sys.stat(file)) == null);
}
