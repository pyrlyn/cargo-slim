//! Shared library of the Cargo Slim executables.
pub const sys = @import("sys.zig");
pub const json = @import("json.zig");
pub const clone = @import("clone.zig");
pub const compress = @import("compress.zig");
pub const cache = @import("cache.zig");
pub const native = @import("native.zig");
pub const macho = @import("macho.zig");
pub const doctor = @import("doctor.zig");
pub const scan = @import("scan.zig");
pub const timing = @import("timing.zig");

test {
    _ = sys;
    _ = json;
    _ = clone;
    _ = compress;
    _ = cache;
    _ = native;
    _ = macho;
    _ = doctor;
    _ = scan;
    _ = timing;
}
