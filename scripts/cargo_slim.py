#!/usr/bin/env python3
"""Run stock Cargo (or an explicitly selected Cargo) with optional per-run debug policy
and an opt-in local unit cache shared between checkouts (see slim_cache.py)."""
from __future__ import annotations

import argparse
import os
from pathlib import Path
import re
import subprocess
import sys

import slim_cache

WRAPPER = Path(__file__).resolve().parent / "slim_rustc.py"

DEBUG = {"full": "2", "off": "0", "line-tables-only": '"line-tables-only"'}
DEFAULT_PROFILE = {
    "build": "dev", "check": "dev", "run": "dev", "rustc": "dev",
    "test": "test", "bench": "bench",
}


def debug_command(cargo: str, args: list[str], mode: str) -> list[str]:
    if not args:
        raise ValueError("provide a Cargo command after --")
    if mode == "inherit":
        return [cargo, *args]
    # rustup's +toolchain must precede the subcommand.
    offset = int(args[0].startswith("+"))
    if len(args) <= offset or args[offset] not in DEFAULT_PROFILE:
        raise ValueError("explicit debug mode requires build, check, run, rustc, test or bench as the first Cargo command")
    command = args[offset]
    marker = args.index("--") if "--" in args else len(args)
    options = args[offset + 1:marker]
    profile = None
    release = False
    i = 0
    while i < len(options):
        arg = options[i]
        if arg == "--release" or (re.fullmatch(r"-[qvr]+", arg) and "r" in arg):
            release = True
        elif arg == "--profile" or arg.startswith("--profile="):
            if profile is not None:
                raise ValueError("--profile specified more than once")
            if arg == "--profile":
                i += 1
                if i == len(options):
                    raise ValueError("--profile needs a value")
                profile = options[i]
            else:
                profile = arg.split("=", 1)[1]
        i += 1
    if profile is not None and release:
        raise ValueError("choose either --release or --profile")
    profile = profile if profile is not None else ("release" if release else DEFAULT_PROFILE[command])
    if not re.fullmatch(r"[A-Za-z0-9_-]+", profile):
        raise ValueError(f"invalid Cargo profile name: {profile!r}")
    # Cargo's CLI config overrides the selected profile's normal debug setting
    # for this invocation only. Preserve every other flag/environment setting.
    config = f"profile.{profile}.debug={DEBUG[mode]}"
    return [cargo, *args[:marker], "--config", config, *args[marker:]]


def cache_environment(env: dict[str, str], mode: str, store: str | None) -> dict[str, str]:
    if mode == "off":
        return env
    # Never silently replace another wrapper such as sccache.
    for name in ("RUSTC_WRAPPER", "RUSTC_WORKSPACE_WRAPPER"):
        if env.get(name):
            raise ValueError(f"{name} is already set; unset it to use --cache local")
    env = dict(env, RUSTC_WRAPPER=str(WRAPPER))
    if store:
        env["CARGO_SLIM_STORE"] = str(Path(store).resolve())
    return env


def zrust_command(exe: str, args: list[str], mode: str, cache_mode: str) -> list[str]:
    if not exe or not args:
        raise ValueError("--zrust requires an executable and a Cargo command")
    command = args[0]
    if command not in {"build", "run", "test", "bench", "prepare"}:
        raise ValueError("ZRust runs build, run, test, bench or prepare")
    if command == "prepare" and cache_mode != "local":
        raise ValueError("ZRust prepare needs --cache local")
    marker = args.index("--") if "--" in args else len(args)
    for arg in args[1:marker]:
        if arg.split("=", 1)[0] in {"--target-dir", "--build-dir", "--config"}:
            raise ValueError("--zrust owns build paths; set CARGO_TARGET_DIR for the parent")
    mapped = [("build" if command == "prepare" else command), *args[1:]]
    return [exe, "cargo", command, *debug_command(exe, mapped, mode)[2:]]


def zrust_environment(env: dict[str, str], mode: str, store: str | None) -> dict[str, str]:
    scoped = dict(env)
    for name in ("RUSTC_WRAPPER", "RUSTC_WORKSPACE_WRAPPER"):
        if env.get(name):
            raise ValueError(f"{name} is already set; unset it to use --zrust")
        scoped[name] = ""
    target = Path(env.get("CARGO_TARGET_DIR") or "target").resolve() / "cargo-slim-zrust"
    scoped["CARGO_TARGET_DIR"] = str(target)
    scoped["CARGO_BUILD_BUILD_DIR"] = str(target)
    scoped["ZRUST_CARGO_SETS"] = (
        str(Path(store or env.get("CARGO_SLIM_STORE") or slim_cache.default_store()).resolve() / "zrust-sets-v1")
        if mode == "local" else ""
    )
    return scoped


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    drivers = parser.add_mutually_exclusive_group()
    drivers.add_argument("--cargo", default="cargo", help="Cargo executable (default: stock cargo on PATH)")
    drivers.add_argument("--zrust", metavar="ZRUST", help="use the ZRust Cargo driver and its separate prepared sets")
    parser.add_argument("--debug", choices=("inherit", *DEBUG), default="inherit")
    parser.add_argument("--cache", choices=("off", "local"), default="off",
                        help="local: reuse completed library units across checkouts (default: off)")
    parser.add_argument("--store", help="cache store directory (default: per-user cache directory)")
    parser.add_argument("cargo_args", nargs=argparse.REMAINDER)
    args = parser.parse_args()
    forwarded = args.cargo_args
    if forwarded[:1] == ["--"]:
        forwarded = forwarded[1:]
    try:
        if args.zrust is not None:
            command = zrust_command(args.zrust, forwarded, args.debug, args.cache)
            env = zrust_environment(dict(os.environ), args.cache, args.store)
        else:
            command = debug_command(args.cargo, forwarded, args.debug)
            env = cache_environment(dict(os.environ), args.cache, args.store)
    except ValueError as error:
        parser.error(str(error))
    return subprocess.call(command, env=env)


if __name__ == "__main__":
    sys.exit(main())
