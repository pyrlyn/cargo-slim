//! Shared library of the Cargo Slim executables.
pub const sys = @import("sys.zig");
pub const json = @import("json.zig");
pub const clone = @import("clone.zig");
pub const cache = @import("cache.zig");
pub const macho = @import("macho.zig");
pub const timing = @import("timing.zig");

test {
    _ = sys;
    _ = json;
    _ = clone;
    _ = cache;
    _ = macho;
    _ = timing;
}
