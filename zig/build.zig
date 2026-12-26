const std = @import("std");

pub fn build(b: *std.Build) void {
    const target = b.standardTargetOptions(.{});
    const optimize = b.standardOptimizeOption(.{ .preferred_optimize_mode = .ReleaseSafe });

    const slim = b.addModule("slim", .{
        .root_source_file = b.path("src/slim.zig"),
        .target = target,
        .optimize = optimize,
        .link_libc = true,
    });
    // Compression.framework's LZBITMAP encoder (zig/src/compress.zig).
    if (target.result.os.tag.isDarwin()) slim.linkSystemLibrary("compression", .{});

    const executables = [_]struct { name: []const u8, path: []const u8 }{
        .{ .name = "cargo-slim", .path = "src/cli.zig" },
        .{ .name = "cargo-slim-rustc", .path = "src/wrapper.zig" },
        .{ .name = "cargo-slim-cc", .path = "src/ccwrap.zig" },
        .{ .name = "cargo-slim-store", .path = "src/store_tool.zig" },
        .{ .name = "cargo-slim-bench", .path = "src/bench.zig" },
    };
    const test_step = b.step("test", "Run unit tests");
    for (executables) |spec| {
        const module = b.createModule(.{
            .root_source_file = b.path(spec.path),
            .target = target,
            .optimize = optimize,
            .link_libc = true,
            .imports = &.{.{ .name = "slim", .module = slim }},
        });
        b.installArtifact(b.addExecutable(.{ .name = spec.name, .root_module = module }));
        test_step.dependOn(&b.addRunArtifact(b.addTest(.{ .root_module = module })).step);
    }
    test_step.dependOn(&b.addRunArtifact(b.addTest(.{ .root_module = slim })).step);
}
