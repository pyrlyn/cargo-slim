//! Shared library of the Cargo Slim executables.
pub const sys = @import("sys.zig");
pub const json = @import("json.zig");
pub const clone = @import("clone.zig");
pub const cache = @import("cache.zig");

test {
    _ = sys;
    _ = json;
    _ = clone;
    _ = cache;
}
