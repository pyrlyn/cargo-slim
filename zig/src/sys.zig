//! Thin libc layer. The cache needs descriptor-level control (O_NOFOLLOW,
//! pread, clone ioctls, ctime) that std.Io does not expose one to one, and
//! the Python version it replaces used the same calls through `os`.
const std = @import("std");
const builtin = @import("builtin");
const c = std.c;
const Allocator = std.mem.Allocator;

pub const is_darwin = builtin.os.tag.isDarwin();
pub const is_linux = builtin.os.tag == .linux;

pub const Error = error{ NotFound, Exists, NoSpace, Unsupported, Interrupted, Sys, NameTooLong };

/// errno of the last failed call, for messages.
pub var last_errno: c_int = 0;

fn errnoName(code: c_int) []const u8 {
    const e: c.E = @enumFromInt(code);
    return @tagName(e);
}

pub fn lastErrorName() []const u8 {
    return errnoName(last_errno);
}

fn eq(code: c_int, comptime name: []const u8) bool {
    if (!@hasField(c.E, name)) return false;
    return code == @intFromEnum(@field(c.E, name));
}

pub fn fail() Error {
    const code: c_int = @intFromEnum(c.errno(@as(c_int, -1)));
    return failCode(code);
}

pub fn failCode(code: c_int) Error {
    last_errno = code;
    if (eq(code, "NOENT")) return error.NotFound;
    if (eq(code, "EXIST")) return error.Exists;
    if (eq(code, "NOSPC")) return error.NoSpace;
    if (eq(code, "INTR")) return error.Interrupted;
    if (eq(code, "NOTSUP") or eq(code, "OPNOTSUPP") or eq(code, "XDEV") or eq(code, "NOSYS")) return error.Unsupported;
    return error.Sys;
}

/// The current errno as an integer.
pub fn errnoNow() c_int {
    return @intFromEnum(c.errno(@as(c_int, -1)));
}

pub fn isErrno(code: c_int, comptime name: []const u8) bool {
    return eq(code, name);
}

pub const Path = [std.posix.PATH_MAX - 1:0]u8;

pub fn z(path: []const u8, buf: *Path) Error![*:0]const u8 {
    if (path.len >= buf.len or std.mem.indexOfScalar(u8, path, 0) != null) return error.NameTooLong;
    @memcpy(buf[0..path.len], path);
    buf[path.len] = 0;
    return buf[0..path.len :0];
}

// ------------------------------------------------------------------ stat

pub const Stat = struct {
    mode: u32,
    uid: u32,
    dev: u64,
    ino: u64,
    size: u64,
    blocks: u64,
    mtime_ns: i128,
    ctime_ns: i128,
    nlink: u64 = 1,
    /// APFS transparent compression (UF_COMPRESSED); always false elsewhere.
    compressed: bool = false,

    pub fn isReg(s: Stat) bool {
        return s.mode & 0o170000 == 0o100000;
    }
    pub fn isDir(s: Stat) bool {
        return s.mode & 0o170000 == 0o040000;
    }
    pub fn isLink(s: Stat) bool {
        return s.mode & 0o170000 == 0o120000;
    }
    pub fn mtime(s: Stat) f64 {
        return @as(f64, @floatFromInt(s.mtime_ns)) / 1e9;
    }
};

fn ns(t: c.timespec) i128 {
    return @as(i128, t.sec) * 1_000_000_000 + t.nsec;
}

fn convert(st: c.Stat) Stat {
    const m = if (@hasField(c.Stat, "mtimespec")) st.mtimespec else st.mtim;
    const ct = if (@hasField(c.Stat, "ctimespec")) st.ctimespec else st.ctim;
    return .{
        .mode = @intCast(st.mode),
        .uid = @intCast(st.uid),
        .dev = @intCast(st.dev),
        .ino = @intCast(st.ino),
        .size = @intCast(st.size),
        .blocks = @intCast(st.blocks),
        .mtime_ns = ns(m),
        .ctime_ns = ns(ct),
        .nlink = @intCast(st.nlink),
        .compressed = if (@hasField(c.Stat, "flags")) st.flags & 0x20 != 0 else false,
    };
}

// std.c has no struct stat on Linux, only statx, so Linux goes through statx.
fn statxAt(dirfd: c_int, path: [*:0]const u8, flags: u32) Error!Stat {
    const linux = std.os.linux;
    var sx: linux.Statx = undefined;
    const basic_stats: u32 = 0x7ff;
    if (c.statx(dirfd, path, flags, @bitCast(basic_stats), &sx) != 0) return fail();
    const tsNs = struct {
        fn f(t: linux.statx_timestamp) i128 {
            return @as(i128, t.sec) * std.time.ns_per_s + t.nsec;
        }
    }.f;
    return .{
        .mode = sx.mode,
        .uid = sx.uid,
        .dev = (@as(u64, sx.dev_major) << 32) | sx.dev_minor,
        .ino = sx.ino,
        .size = sx.size,
        .blocks = sx.blocks,
        .mtime_ns = tsNs(sx.mtime),
        .ctime_ns = tsNs(sx.ctime),
        .nlink = sx.nlink,
    };
}

const at_empty_path = 0x1000;
const at_symlink_nofollow = 0x100;

pub fn fstat(fd: c_int) Error!Stat {
    if (builtin.os.tag == .linux) return statxAt(fd, "", at_empty_path);
    var st: c.Stat = undefined;
    if (c.fstat(fd, &st) != 0) return fail();
    return convert(st);
}

pub fn lstat(path: []const u8) Error!Stat {
    var buf: Path = undefined;
    if (builtin.os.tag == .linux) return statxAt(c.AT.FDCWD, try z(path, &buf), at_symlink_nofollow);
    var st: c.Stat = undefined;
    if (c.fstatat(c.AT.FDCWD, try z(path, &buf), &st, c.AT.SYMLINK_NOFOLLOW) != 0) return fail();
    return convert(st);
}

pub fn stat(path: []const u8) Error!Stat {
    var buf: Path = undefined;
    if (builtin.os.tag == .linux) return statxAt(c.AT.FDCWD, try z(path, &buf), 0);
    var st: c.Stat = undefined;
    if (c.fstatat(c.AT.FDCWD, try z(path, &buf), &st, 0) != 0) return fail();
    return convert(st);
}

pub fn exists(path: []const u8) bool {
    _ = stat(path) catch return false;
    return true;
}

pub fn isFile(path: []const u8) bool {
    const s = stat(path) catch return false;
    return s.isReg();
}

pub fn isDir(path: []const u8) bool {
    const s = stat(path) catch return false;
    return s.isDir();
}

// ------------------------------------------------------------------ files

pub fn openRead(path: []const u8, nofollow: bool) Error!c_int {
    var buf: Path = undefined;
    var flags: c.O = .{ .ACCMODE = .RDONLY };
    flags.NOFOLLOW = nofollow;
    flags.CLOEXEC = true;
    const fd = c.open(try z(path, &buf), flags);
    if (fd < 0) return fail();
    return fd;
}

/// A new file that must not exist yet (O_EXCL never follows a final symlink).
pub fn createExcl(path: []const u8, mode: u32) Error!c_int {
    var buf: Path = undefined;
    const flags: c.O = .{ .ACCMODE = .WRONLY, .CREAT = true, .EXCL = true, .CLOEXEC = true };
    const fd = c.open(try z(path, &buf), flags, @as(c.mode_t, @intCast(mode)));
    if (fd < 0) return fail();
    return fd;
}

/// Create or empty a regular file (never through a symlink) for writing.
pub fn openTruncate(path: []const u8, mode: u32) Error!c_int {
    var buf: Path = undefined;
    const flags: c.O = .{ .ACCMODE = .WRONLY, .CREAT = true, .TRUNC = true, .NOFOLLOW = true, .CLOEXEC = true };
    const fd = c.open(try z(path, &buf), flags, @as(c.mode_t, @intCast(mode)));
    if (fd < 0) return fail();
    return fd;
}

/// An existing regular file, for writing in place.
pub fn openWrite(path: []const u8) Error!c_int {
    var buf: Path = undefined;
    const flags: c.O = .{ .ACCMODE = .WRONLY, .NOFOLLOW = true, .CLOEXEC = true };
    const fd = c.open(try z(path, &buf), flags);
    if (fd < 0) return fail();
    return fd;
}

pub fn pwriteAll(fd: c_int, data: []const u8, offset: u64) Error!void {
    var done: usize = 0;
    while (done < data.len) {
        const n = c.pwrite(fd, data[done..].ptr, data.len - done, @intCast(offset + done));
        if (n < 0) {
            const err = fail();
            if (err == error.Interrupted) continue;
            return err;
        }
        done += @intCast(n);
    }
}

pub fn ftruncate(fd: c_int, len: u64) Error!void {
    if (c.ftruncate(fd, @intCast(len)) != 0) return fail();
}

pub fn openAppend(path: []const u8, mode: u32) Error!c_int {
    var buf: Path = undefined;
    const flags: c.O = .{ .ACCMODE = .WRONLY, .CREAT = true, .APPEND = true, .CLOEXEC = true };
    const fd = c.open(try z(path, &buf), flags, @as(c.mode_t, @intCast(mode)));
    if (fd < 0) return fail();
    return fd;
}

pub fn openRw(path: []const u8, mode: u32) Error!c_int {
    var buf: Path = undefined;
    const flags: c.O = .{ .ACCMODE = .RDWR, .CREAT = true, .CLOEXEC = true };
    const fd = c.open(try z(path, &buf), flags, @as(c.mode_t, @intCast(mode)));
    if (fd < 0) return fail();
    return fd;
}

pub fn close(fd: c_int) void {
    _ = c.close(fd);
}

pub fn pread(fd: c_int, buf: []u8, offset: u64) Error!usize {
    while (true) {
        const n = c.pread(fd, buf.ptr, buf.len, @intCast(offset));
        if (n >= 0) return @intCast(n);
        const err = fail();
        if (err != error.Interrupted) return err;
    }
}

pub fn read(fd: c_int, buf: []u8) Error!usize {
    while (true) {
        const n = c.read(fd, buf.ptr, buf.len);
        if (n >= 0) return @intCast(n);
        const err = fail();
        if (err != error.Interrupted) return err;
    }
}

pub fn writeAll(fd: c_int, data: []const u8) Error!void {
    var rest = data;
    while (rest.len > 0) {
        const n = c.write(fd, rest.ptr, rest.len);
        if (n < 0) {
            const err = fail();
            if (err == error.Interrupted) continue;
            return err;
        }
        rest = rest[@intCast(n)..];
    }
}

pub fn readFd(gpa: Allocator, fd: c_int) (Error || Allocator.Error)![]u8 {
    var list: std.ArrayList(u8) = .empty;
    errdefer list.deinit(gpa);
    var chunk: [1 << 16]u8 = undefined;
    while (true) {
        const n = try read(fd, &chunk);
        if (n == 0) break;
        try list.appendSlice(gpa, chunk[0..n]);
    }
    return list.toOwnedSlice(gpa);
}

/// Whole file, following symlinks (Python's Path.read_bytes).
pub fn readFile(gpa: Allocator, path: []const u8) (Error || Allocator.Error)![]u8 {
    const fd = try openRead(path, false);
    defer close(fd);
    return readFd(gpa, fd);
}

pub fn fsync(fd: c_int) Error!void {
    if (c.fsync(fd) != 0) return fail();
}

pub fn fsyncDir(path: []const u8) Error!void {
    const fd = try openRead(path, false);
    defer close(fd);
    try fsync(fd);
}

pub fn rename(old: []const u8, new: []const u8) Error!void {
    var a: Path = undefined;
    var b: Path = undefined;
    if (c.rename(try z(old, &a), try z(new, &b)) != 0) return fail();
}

pub fn link(old: []const u8, new: []const u8) Error!void {
    var a: Path = undefined;
    var b: Path = undefined;
    if (c.link(try z(old, &a), try z(new, &b)) != 0) return fail();
}

pub fn unlink(path: []const u8) Error!void {
    var buf: Path = undefined;
    if (c.unlink(try z(path, &buf)) != 0) return fail();
}

pub fn unlinkIfExists(path: []const u8) void {
    unlink(path) catch {};
}

pub fn rmdir(path: []const u8) Error!void {
    var buf: Path = undefined;
    if (c.rmdir(try z(path, &buf)) != 0) return fail();
}

pub fn mkdir(path: []const u8, mode: u32) Error!void {
    var buf: Path = undefined;
    if (c.mkdir(try z(path, &buf), @intCast(mode)) != 0) return fail();
}

/// mkdir with exist_ok: an existing directory is fine, anything else is not.
pub fn mkdirOk(path: []const u8, mode: u32) Error!void {
    mkdir(path, mode) catch |err| {
        if (err == error.Exists and isDir(path)) return;
        return err;
    };
}

/// mkdir -p: parents get the default mode, the last component gets `mode`.
pub fn mkdirAll(path: []const u8, mode: u32) Error!void {
    if (isDir(path)) return;
    const parent = std.fs.path.dirname(path);
    if (parent) |p| if (p.len > 0 and !isDir(p)) try mkdirAll(p, 0o777);
    try mkdirOk(path, mode);
}

pub fn chmod(path: []const u8, mode: u32) Error!void {
    var buf: Path = undefined;
    if (c.chmod(try z(path, &buf), @intCast(mode)) != 0) return fail();
}

/// Set access and modification time to now.
pub fn touch(path: []const u8) Error!void {
    var buf: Path = undefined;
    if (c.utimensat(c.AT.FDCWD, try z(path, &buf), null, 0) != 0) return fail();
}

/// Set both access and modification time to `mtime_ns`.
pub fn setMtime(path: []const u8, mtime_ns: i128) Error!void {
    var buf: Path = undefined;
    const ts = c.timespec{ .sec = @intCast(@divFloor(mtime_ns, std.time.ns_per_s)), .nsec = @intCast(@mod(mtime_ns, std.time.ns_per_s)) };
    const times = [2]c.timespec{ ts, ts };
    if (c.utimensat(c.AT.FDCWD, try z(path, &buf), &times, 0) != 0) return fail();
}

pub fn symlink(target: []const u8, path: []const u8) Error!void {
    var a: Path = undefined;
    var b: Path = undefined;
    if (c.symlink(try z(target, &a), try z(path, &b)) != 0) return fail();
}

extern "c" fn readlink(path: [*:0]const u8, buf: [*]u8, len: usize) isize;

pub fn readLink(gpa: Allocator, path: []const u8) (Error || Allocator.Error)![]u8 {
    var buf: Path = undefined;
    var out: [std.posix.PATH_MAX]u8 = undefined;
    const n = readlink(try z(path, &buf), &out, out.len);
    if (n < 0) return fail();
    return gpa.dupe(u8, out[0..@intCast(n)]);
}

extern "c" fn setenv(name: [*:0]const u8, value: [*:0]const u8, overwrite: c_int) c_int;

/// For the processes this one starts or becomes.
pub fn setEnv(gpa: Allocator, name: []const u8, value: []const u8) (Error || Allocator.Error)!void {
    if (setenv(try gpa.dupeSentinel(u8, name, 0), try gpa.dupeSentinel(u8, value, 0), 1) != 0) return fail();
}

pub fn realpath(gpa: Allocator, path: []const u8) (Error || Allocator.Error)![]u8 {
    var buf: Path = undefined;
    var out: [std.posix.PATH_MAX]u8 = undefined;
    const r = c.realpath(try z(path, &buf), &out) orelse return fail();
    return gpa.dupe(u8, std.mem.span(r));
}

pub fn getcwd(gpa: Allocator) (Error || Allocator.Error)![]u8 {
    var out: [std.posix.PATH_MAX]u8 = undefined;
    const r = c.getcwd(&out, out.len) orelse return fail();
    return gpa.dupe(u8, std.mem.sliceTo(@as([*:0]u8, @ptrCast(r)), 0));
}

/// Names in a directory (no "." or ".."), unsorted.
pub fn listDir(gpa: Allocator, path: []const u8) (Error || Allocator.Error)![][]u8 {
    var buf: Path = undefined;
    const dir = c.opendir(try z(path, &buf)) orelse return fail();
    defer _ = c.closedir(dir);
    var names: std.ArrayList([]u8) = .empty;
    while (c.readdir(dir)) |ent| {
        const name = std.mem.sliceTo(&ent.name, 0);
        if (std.mem.eql(u8, name, ".") or std.mem.eql(u8, name, "..")) continue;
        try names.append(gpa, try gpa.dupe(u8, name));
    }
    return names.toOwnedSlice(gpa);
}

pub fn sortedListDir(gpa: Allocator, path: []const u8) (Error || Allocator.Error)![][]u8 {
    const names = try listDir(gpa, path);
    std.mem.sort([]u8, names, {}, lessThan);
    return names;
}

pub fn lessThan(_: void, a: []const u8, b: []const u8) bool {
    return std.mem.order(u8, a, b) == .lt;
}

pub fn join(gpa: Allocator, parts: []const []const u8) Allocator.Error![]u8 {
    return std.fs.path.join(gpa, parts);
}

pub fn basename(path: []const u8) []const u8 {
    return std.fs.path.basename(path);
}

pub fn dirname(path: []const u8) []const u8 {
    return std.fs.path.dirname(path) orelse "";
}

// ------------------------------------------------------------------ misc

pub fn randomBytes(buf: []u8) void {
    if (is_linux) {
        var filled: usize = 0;
        while (filled < buf.len) {
            const n = c.getrandom(buf[filled..].ptr, buf.len - filled, 0);
            if (n > 0) filled += @intCast(n);
        }
    } else {
        c.arc4random_buf(buf.ptr, buf.len);
    }
}

pub fn randomHex(comptime bytes: usize) [bytes * 2]u8 {
    var raw: [bytes]u8 = undefined;
    randomBytes(&raw);
    return std.fmt.bytesToHex(raw, .lower);
}

/// Seconds since the epoch.
pub fn now() f64 {
    return @as(f64, @floatFromInt(nowNs())) / 1e9;
}

pub fn nowNs() i128 {
    var ts: c.timespec = undefined;
    _ = c.clock_gettime(.REALTIME, &ts);
    return ns(ts);
}

pub fn monotonicNs() i128 {
    var ts: c.timespec = undefined;
    _ = c.clock_gettime(.MONOTONIC, &ts);
    return ns(ts);
}

pub fn getpid() i32 {
    return @intCast(c.getpid());
}

pub fn getuid() u32 {
    return @intCast(c.getuid());
}

pub fn flockExclusiveNb(fd: c_int) Error!void {
    if (c.flock(fd, c.LOCK.EX | c.LOCK.NB) != 0) return fail();
}

pub fn flockShared(fd: c_int) Error!void {
    if (c.flock(fd, c.LOCK.SH) != 0) return fail();
}

const RENAME_SWAP: c_uint = 0x2;
extern "c" fn renamex_np(from: [*:0]const u8, to: [*:0]const u8, flags: c_uint) c_int;

/// Atomically exchange two paths on one volume.
pub fn swap(a: []const u8, b: []const u8) Error!void {
    var abuf: Path = undefined;
    var bbuf: Path = undefined;
    const az = try z(a, &abuf);
    const bz = try z(b, &bbuf);
    if (is_darwin) {
        if (renamex_np(az, bz, RENAME_SWAP) != 0) return fail();
        return;
    }
    if (is_linux) {
        const linux = std.os.linux;
        const rc = linux.renameat2(linux.AT.FDCWD, az, linux.AT.FDCWD, bz, .{ .EXCHANGE = true });
        const code = linux.errno(rc);
        if (code != .SUCCESS) return failCode(@intFromEnum(code));
        return;
    }
    return error.Unsupported;
}

/// User plus system CPU time this process has used, threads included.
pub fn selfCpuMs() f64 {
    var ru: c.rusage = undefined;
    if (c.getrusage(c.rusage.SELF, &ru) != 0) return 0;
    const us = (@as(f64, @floatFromInt(ru.utime.sec)) + @as(f64, @floatFromInt(ru.stime.sec))) * 1e6 +
        @as(f64, @floatFromInt(ru.utime.usec)) + @as(f64, @floatFromInt(ru.stime.usec));
    return us / 1e3;
}

/// Continue in a child that no longer holds this process's standard
/// streams (so whoever reads them sees them close when the parent exits).
/// Returns true in the child, false in the parent.
pub fn forkDetached() Error!bool {
    const pid = c.fork();
    if (pid < 0) return fail();
    if (pid > 0) return false;
    const fd = c.open("/dev/null", .{ .ACCMODE = .RDWR });
    if (fd >= 0) {
        _ = c.dup2(fd, 0);
        _ = c.dup2(fd, 1);
        _ = c.dup2(fd, 2);
        if (fd > 2) _ = c.close(fd);
    }
    return true;
}

pub fn exitNow(code: u8) noreturn {
    c._exit(code);
}

// ------------------------------------------------------------------ environment

pub const Env = struct {
    map: std.StringArrayHashMapUnmanaged([]const u8) = .empty,

    pub fn fromProcess(gpa: Allocator) Allocator.Error!Env {
        var env: Env = .{};
        var i: usize = 0;
        while (c.environ[i]) |entry| : (i += 1) {
            const text = std.mem.span(entry);
            const eq_at = std.mem.indexOfScalar(u8, text, '=') orelse continue;
            // First definition wins, like getenv(3).
            const res = try env.map.getOrPut(gpa, text[0..eq_at]);
            if (!res.found_existing) res.value_ptr.* = text[eq_at + 1 ..];
        }
        return env;
    }

    pub fn get(env: Env, name: []const u8) ?[]const u8 {
        return env.map.get(name);
    }

    pub fn put(env: *Env, gpa: Allocator, name: []const u8, value: []const u8) Allocator.Error!void {
        try env.map.put(gpa, name, value);
    }

    pub fn remove(env: *Env, name: []const u8) void {
        _ = env.map.orderedRemove(name);
    }

    pub fn clone(env: Env, gpa: Allocator) Allocator.Error!Env {
        return .{ .map = try env.map.clone(gpa) };
    }

    /// NAME=value strings for execve.
    pub fn block(env: Env, gpa: Allocator) Allocator.Error![:null]?[*:0]const u8 {
        const out = try gpa.allocSentinel(?[*:0]const u8, env.map.count(), null);
        var it = env.map.iterator();
        var i: usize = 0;
        while (it.next()) |kv| : (i += 1) {
            out[i] = try std.fmt.allocPrintSentinel(gpa, "{s}={s}", .{ kv.key_ptr.*, kv.value_ptr.* }, 0);
        }
        return out;
    }
};

pub fn argvZ(gpa: Allocator, argv: []const []const u8) Allocator.Error![:null]?[*:0]const u8 {
    const out = try gpa.allocSentinel(?[*:0]const u8, argv.len, null);
    for (argv, 0..) |arg, i| out[i] = try gpa.dupeSentinel(u8, arg, 0);
    return out;
}

extern "c" fn execvp(file: [*:0]const u8, argv: [*:null]const ?[*:0]const u8) c_int;

/// Replace this process; returns only on failure. Every inherited
/// descriptor stays open, including Cargo's jobserver.
pub fn exec(gpa: Allocator, argv: []const []const u8) (Error || Allocator.Error)!void {
    const args = try argvZ(gpa, argv);
    _ = execvp(args[0].?, args.ptr);
    return fail();
}

/// Search PATH like execvp for a program name without a slash.
pub fn which(gpa: Allocator, env: Env, name: []const u8) ?[]const u8 {
    if (std.mem.indexOfScalar(u8, name, '/') != null) return name;
    const path = env.get("PATH") orelse return null;
    var it = std.mem.splitScalar(u8, path, ':');
    while (it.next()) |dir| {
        const full = std.fs.path.join(gpa, &.{ if (dir.len == 0) "." else dir, name }) catch return null;
        const s = stat(full) catch continue;
        if (s.isReg() and s.mode & 0o111 != 0) return full;
    }
    return null;
}

pub const Child = struct {
    pid: c.pid_t,

    pub fn wait(child: Child) Error!u8 {
        var status: c_int = 0;
        while (c.waitpid(child.pid, &status, 0) < 0) {
            const err = fail();
            if (err != error.Interrupted) return err;
        }
        return exitCode(status);
    }
};

pub fn exitCode(status: c_int) u8 {
    const s: u32 = @bitCast(status);
    if (s & 0x7f == 0) return @intCast((s >> 8) & 0xff);
    // Killed by a signal: report it the way a shell does.
    return @intCast(128 + (s & 0x7f));
}

pub const SpawnOptions = struct {
    env: ?Env = null,
    cwd: ?[]const u8 = null,
    stdin_null: bool = false,
    stdout_fd: ?c_int = null,
    stderr_fd: ?c_int = null,
    new_session: bool = false,
};

/// fork + execvp. Descriptors not redirected are inherited.
pub fn spawn(gpa: Allocator, argv: []const []const u8, opts: SpawnOptions) (Error || Allocator.Error)!Child {
    const args = try argvZ(gpa, argv);
    const envp: ?[:null]?[*:0]const u8 = if (opts.env) |e| try e.block(gpa) else null;
    var cwd_buf: Path = undefined;
    const cwd_z: ?[*:0]const u8 = if (opts.cwd) |d| try z(d, &cwd_buf) else null;
    const pid = c.fork();
    if (pid < 0) return fail();
    if (pid == 0) {
        if (opts.new_session) _ = c.setsid();
        if (opts.stdin_null) {
            const fd = c.open("/dev/null", .{ .ACCMODE = .RDONLY });
            if (fd >= 0) _ = c.dup2(fd, 0);
        }
        if (opts.stdout_fd) |fd| _ = c.dup2(fd, 1);
        if (opts.stderr_fd) |fd| _ = c.dup2(fd, 2);
        if (cwd_z) |d| if (c.chdir(d) != 0) c._exit(127);
        if (envp) |e| c.environ = @ptrCast(e.ptr);
        _ = execvp(args[0].?, args.ptr);
        c._exit(127);
    }
    return .{ .pid = pid };
}

pub const Output = struct { code: u8, stdout: []u8, stderr: []u8 };

/// Run to completion, capturing stdout and stderr.
pub fn run(gpa: Allocator, argv: []const []const u8, opts: SpawnOptions) (Error || Allocator.Error)!Output {
    var o = opts;
    o.stdin_null = true;
    return collect(gpa, try start(gpa, argv, o), &.{ null, null });
}

var tee_child: c.pid_t = 0;

fn forwardSignal(sig: c.SIG) callconv(.c) void {
    if (tee_child > 0) _ = c.kill(tee_child, sig);
}

/// A compiler running in this process's place: its output is forwarded as
/// it arrives and recorded, and a signal sent to this process reaches it.
/// Cargo starts dependents when rustc reports the .rmeta artifact on
/// stderr, so output must not be held back until the compiler exits.
pub const Tee = struct {
    started: Started,
    old_term: c.Sigaction,
    old_hup: c.Sigaction,

    /// Forward what the compiler wrote meanwhile and writes from now on.
    pub fn finish(t: Tee, gpa: Allocator) (Error || Allocator.Error)!Output {
        defer {
            tee_child = 0;
            _ = c.sigaction(c.SIG.TERM, &t.old_term, null);
            _ = c.sigaction(c.SIG.HUP, &t.old_hup, null);
        }
        return collect(gpa, t.started, &.{ 1, 2 });
    }
};

pub fn startTee(gpa: Allocator, argv: []const []const u8) (Error || Allocator.Error)!Tee {
    var act = std.mem.zeroes(c.Sigaction);
    act.handler = .{ .handler = forwardSignal };
    var t: Tee = undefined;
    _ = c.sigaction(c.SIG.TERM, &act, &t.old_term);
    _ = c.sigaction(c.SIG.HUP, &act, &t.old_hup);
    t.started = start(gpa, argv, .{}) catch |err| {
        _ = c.sigaction(c.SIG.TERM, &t.old_term, null);
        _ = c.sigaction(c.SIG.HUP, &t.old_hup, null);
        return err;
    };
    tee_child = t.started.child.pid;
    return t;
}

pub fn runTee(gpa: Allocator, argv: []const []const u8) (Error || Allocator.Error)!Output {
    return (try startTee(gpa, argv)).finish(gpa);
}

const Started = struct { child: Child, out: c.fd_t, err: c.fd_t };

fn start(gpa: Allocator, argv: []const []const u8, opts: SpawnOptions) (Error || Allocator.Error)!Started {
    var out_pipe: [2]c.fd_t = undefined;
    var err_pipe: [2]c.fd_t = undefined;
    if (c.pipe(&out_pipe) != 0) return fail();
    if (c.pipe(&err_pipe) != 0) return fail();
    var o = opts;
    o.stdout_fd = out_pipe[1];
    o.stderr_fd = err_pipe[1];
    const child = spawn(gpa, argv, o) catch |err| {
        for ([_]c_int{ out_pipe[0], out_pipe[1], err_pipe[0], err_pipe[1] }) |fd| close(fd);
        return err;
    };
    close(out_pipe[1]);
    close(err_pipe[1]);
    return .{ .child = child, .out = out_pipe[0], .err = err_pipe[0] };
}

fn collect(gpa: Allocator, s: Started, sinks: []const ?c_int) (Error || Allocator.Error)!Output {
    var bufs = [2]std.ArrayList(u8){ .empty, .empty };
    try pump(gpa, &.{ s.out, s.err }, sinks, &bufs);
    close(s.out);
    close(s.err);
    const code = try s.child.wait();
    return .{ .code = code, .stdout = try bufs[0].toOwnedSlice(gpa), .stderr = try bufs[1].toOwnedSlice(gpa) };
}

/// Read every source until EOF, appending to `bufs` and, when a sink is
/// given, forwarding bytes as soon as they arrive.
pub fn pump(gpa: Allocator, sources: []const c_int, sinks: []const ?c_int, bufs: []std.ArrayList(u8)) (Error || Allocator.Error)!void {
    var fds: [4]c.pollfd = undefined;
    for (sources, 0..) |fd, i| fds[i] = .{ .fd = fd, .events = c.POLL.IN, .revents = 0 };
    var open: usize = sources.len;
    var chunk: [1 << 16]u8 = undefined;
    while (open > 0) {
        const n = c.poll(&fds, @intCast(sources.len), -1);
        if (n < 0) {
            const err = fail();
            if (err == error.Interrupted) continue;
            return err;
        }
        for (fds[0..sources.len], 0..) |*p, i| {
            if (p.fd < 0 or p.revents == 0) continue;
            const got = try read(p.fd, &chunk);
            if (got == 0) {
                p.fd = -1; // poll ignores negative descriptors
                open -= 1;
                continue;
            }
            try bufs[i].appendSlice(gpa, chunk[0..got]);
            if (sinks[i]) |sink| writeAll(sink, chunk[0..got]) catch {};
        }
    }
}

test "exit status decoding" {
    try std.testing.expectEqual(@as(u8, 3), exitCode(3 << 8));
    try std.testing.expectEqual(@as(u8, 137), exitCode(9));
}

extern "c" fn _NSGetExecutablePath(buf: [*]u8, size: *u32) c_int;

/// Absolute, symlink-resolved path of the running executable.
pub fn selfExe(gpa: Allocator) (Error || Allocator.Error)![]u8 {
    if (is_darwin) {
        var buf: [std.posix.PATH_MAX]u8 = undefined;
        var size: u32 = buf.len;
        if (_NSGetExecutablePath(&buf, &size) != 0) return error.NameTooLong;
        return realpath(gpa, std.mem.sliceTo(&buf, 0));
    }
    return realpath(gpa, "/proc/self/exe");
}

/// Remove a tree this program created, never following symlinks.
pub fn removeTree(gpa: Allocator, path: []const u8) (Error || Allocator.Error)!void {
    const info = lstat(path) catch |err| {
        if (err == error.NotFound) return;
        return err;
    };
    if (!info.isDir()) return unlink(path);
    for (try listDir(gpa, path)) |name| {
        const child = try std.fs.path.join(gpa, &.{ path, name });
        defer gpa.free(child);
        try removeTree(gpa, child);
    }
    try rmdir(path);
}

pub fn sleepMs(ms: u64) void {
    const ts = c.timespec{ .sec = @intCast(ms / 1000), .nsec = @intCast((ms % 1000) * 1_000_000) };
    _ = c.nanosleep(&ts, null);
}

extern "c" fn getloadavg(loadavg: [*]f64, nelem: c_int) c_int;

pub fn loadavg() [3]f64 {
    var out: [3]f64 = .{ 0, 0, 0 };
    _ = getloadavg(&out, 3);
    return out;
}

pub fn killGroup(pgid: c.pid_t, sig: c.SIG) void {
    _ = c.kill(-pgid, sig);
}

/// Exit code if the child finished, null while it runs.
pub fn tryWait(child: Child) Error!?u8 {
    var status: c_int = 0;
    const r = c.waitpid(child.pid, &status, 1); // WNOHANG
    if (r < 0) return fail();
    if (r == 0) return null;
    return exitCode(status);
}

/// Run `f` on every item, on up to 8 threads: a unit's outputs, inputs or
/// compression chunks, so large units stay off the critical path. `f` must
/// touch only its own item and allocate nothing.
pub fn forEachParallel(comptime T: type, items: []T, comptime f: fn (*T) void) void {
    const Pool = struct {
        fn worker(all: []T, next: *std.atomic.Value(usize)) void {
            while (true) {
                const i = next.fetchAdd(1, .monotonic);
                if (i >= all.len) return;
                f(&all[i]);
            }
        }
    };
    const per_thread = 16;
    const wanted = @min(8, (items.len + per_thread - 1) / per_thread);
    var threads: [8]?std.Thread = @splat(null);
    var next = std.atomic.Value(usize).init(0);
    // A thread that cannot start leaves its share to the others.
    if (wanted > 1) for (1..wanted) |t| {
        threads[t] = std.Thread.spawn(.{ .stack_size = 4 << 20 }, Pool.worker, .{ items, &next }) catch null;
    };
    Pool.worker(items, &next);
    for (threads) |t| if (t) |thread| thread.join();
}
