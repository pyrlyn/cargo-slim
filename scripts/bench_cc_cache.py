#!/usr/bin/env python3
"""Benchmark the C object cache against stock Cargo and Forge.

A vendored crate compiles generated C through the `cc` crate in its build
script, the way a `-sys` crate from the registry does. Each variant builds
one checkout cold and then a second checkout that shares its cache:

  stock       stock Cargo
  slim        cargo-slim --cache local --relocate
  slim-cc     cargo-slim --cache local --relocate --cc-cache
  forge       `forge build` from a Forge install (--forge-home), copied
              without its store so every run starts cold

Inputs are read only: an installed toolchain and a Cargo registry cache
holding the `cc` crate and its dependencies. Everything else lives under
--scratch and is removed afterwards.
"""
import argparse
import json
import os
from pathlib import Path
import resource
import shutil
import statistics
import subprocess
import sys
import tarfile
import tempfile
import time
from typing import Optional

VENDORED = ("cc", "shlex", "find-msvc-tools")
VARIANTS = ("stock", "slim", "slim-cc", "forge")
PHASES = ("cold", "second-checkout")


def c_source(index: int, functions: int) -> str:
    lines = ['#include <math.h>', '#include <stdio.h>', '#include <stdlib.h>', '#include <string.h>', '#include "gen.h"', ""]
    for j in range(functions):
        lines.append(f"static double f_{index}_{j}(double x, int n) {{\n"
                     f"    double a = x + {j};\n"
                     f"    for (int k = 0; k < n; k++) {{\n"
                     f"        a = a * 1.0001 + sin(a) * {j % 7 + 1};\n"
                     f"        if (a > GEN_LIMIT) a = fmod(a, {index + 97}.0);\n"
                     f"    }}\n"
                     f"    return a;\n"
                     f"}}")
    calls = "\n".join(f"    s += f_{index}_{j}(x, {j % 5 + 1});" for j in range(functions))
    lines.append(f"double gen_{index}(double x) {{\n    double s = 0;\n{calls}\n    return s;\n}}")
    return "\n".join(lines) + "\n"


def write_tree(root: Path, files: dict) -> None:
    for name, text in files.items():
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)


def make_inputs(base: Path, registry: Path, files: int, functions: int) -> None:
    vendor = base / "vendor"
    vendor.mkdir()
    for name in VENDORED:
        crates = sorted(p for p in registry.rglob(f"{name}-[0-9]*.crate"))
        if not crates:
            sys.exit(f"no {name} crate under {registry}")
        with tarfile.open(crates[-1]) as archive:
            # Regular files below the vendor directory, nothing else.
            for member in archive.getmembers():
                inside = vendor in (vendor / member.name).resolve().parents
                if not inside or not (member.isfile() or member.isdir()):
                    sys.exit(f"{crates[-1]}: unexpected entry {member.name}")
            archive.extractall(vendor)
    csys = {
        "Cargo.toml": '[package]\nname = "csys"\nversion = "0.1.0"\nedition = "2021"\nbuild = "build.rs"\nlinks = "gen"\n'
                      '[build-dependencies]\ncc = "1"\n',
        "build.rs": 'fn main() {\n'
                    '    println!("cargo::rerun-if-changed=c");\n'
                    '    let mut build = cc::Build::new();\n'
                    f'    for i in 0..{files} {{ build.file(format!("c/gen_{{i}}.c")); }}\n'
                    '    build.include("c").define("GEN_LIMIT", "1e6").warnings(false).compile("gen");\n'
                    '}\n',
        "c/gen.h": "".join(f"double gen_{i}(double x);\n" for i in range(files)),
        "src/lib.rs": 'extern "C" {\n' + "".join(f"    fn gen_{i}(x: f64) -> f64;\n" for i in range(files)) + "}\n"
                      "pub fn total() -> f64 {\n    let mut s = 0.0;\n"
                      + "".join(f"    s += unsafe {{ gen_{i}(1.5) }};\n" for i in range(files)) + "    s\n}\n",
    }
    for i in range(files):
        csys[f"c/gen_{i}.c"] = c_source(i, functions)
    write_tree(vendor / "csys-0.1.0", csys)
    for crate in vendor.iterdir():
        (crate / ".cargo-checksum.json").write_text('{"files":{}}')
    write_tree(base / "workspace", {
        "Cargo.toml": '[package]\nname = "app"\nversion = "0.1.0"\nedition = "2021"\n[dependencies]\ncsys = "0.1"\n',
        "src/main.rs": 'fn main() { println!("{:.6}", csys::total()); }\n',
        ".cargo/config.toml": '[source.crates-io]\nreplace-with = "vendored"\n'
                              f'[source.vendored]\ndirectory = "{vendor}"\n',
    })


def toolchain(pin: Optional[str]) -> tuple[str, str]:
    found = []
    for program in ("cargo", "rustc"):
        if pin is None:
            path = shutil.which(program)
            if not path:
                sys.exit(f"no {program} on PATH")
            found.append(path)
            continue
        out = subprocess.run(["rustup", "which", "--toolchain", pin, program], capture_output=True, text=True, check=True)
        found.append(out.stdout.strip())
    return found[0], found[1]


def timed(command: list, cwd: Path, env: dict) -> dict:
    before = resource.getrusage(resource.RUSAGE_CHILDREN)
    start = time.perf_counter()
    result = subprocess.run(command, cwd=cwd, env=env, capture_output=True, text=True)
    wall = time.perf_counter() - start
    after = resource.getrusage(resource.RUSAGE_CHILDREN)
    if result.returncode != 0:
        sys.exit(f"{' '.join(map(str, command))} failed:\n{result.stdout}{result.stderr}")
    return {"wall_s": round(wall, 3),
            "cpu_s": round(after.ru_utime + after.ru_stime - before.ru_utime - before.ru_stime, 3)}


def physical_bytes(store_tool: Path, scratch: Path, paths: list) -> int:
    # Clone-aware: blocks a checkout shares with a store count once.
    empty = scratch / "du-store"
    empty.mkdir(mode=0o700, exist_ok=True)
    out = subprocess.run([store_tool, "--store", empty, "du", *[p for p in paths if p.exists()]],
                         capture_output=True, text=True, check=True)
    report = json.loads(out.stdout)
    return sum(v["physical_bytes"] for k, v in report["paths"].items() if k != str(empty))


def run_variant(variant: str, base: Path, args, cargo: str, rustc: str) -> dict:
    run = base / f"run-{variant}"
    run.mkdir()
    checkouts = [run / "wt1", run / "wt2"]
    for wt in checkouts:
        shutil.copytree(base / "workspace", wt)
    env = {k: v for k, v in os.environ.items()
           if not k.startswith(("CARGO_", "RUSTC")) and k not in ("RUSTFLAGS", "RUSTDOCFLAGS", "RUSTUP_TOOLCHAIN", "CC", "CXX", "CFLAGS")}
    env.update(CARGO_HOME=str(run / "cargo-home"), CARGO_NET_OFFLINE="true", CARGO_BUILD_JOBS=str(args.jobs),
               RUSTC=rustc, CARGO_SLIM_SCAN_CHECK="0")
    store = None
    command = [cargo, "build", "--offline"]
    if variant == "forge":
        home = run / "forge-home"
        home.mkdir()
        for item in Path(args.forge_home).iterdir():
            if item.name in ("store", "cache"):
                continue
            (shutil.copytree if item.is_dir() else shutil.copy2)(item, home / item.name)
        env.update(FORGE_HOME=str(home), FORGE_CARGO=cargo)
        store = home
        command = [str(home / "bin" / "forge"), "build", "--offline"]
    elif variant != "stock":
        store = run / "store"
        env["CARGO_INCREMENTAL"] = "1"
        command = [str(Path(args.zig_bin) / "cargo-slim"), "--cargo", cargo, "--cache", "local", "--relocate",
                   *(["--cc-cache"] if variant == "slim-cc" else []), "--store", str(store), "--", "build", "--offline"]
    if variant == "stock":
        env["CARGO_INCREMENTAL"] = "1"
    phases = {}
    for phase, wt in zip(PHASES, checkouts):
        phases[phase] = timed(command, wt, env)
    outputs = [subprocess.run([wt / "target" / "debug" / "app"], capture_output=True, text=True, check=True).stdout
               for wt in checkouts]
    result = {"phases": phases, "outputs_equal": outputs[0] == outputs[1], "output": outputs[0].strip()}
    store_tool = Path(args.zig_bin) / "cargo-slim-store"
    result["physical_bytes"] = physical_bytes(store_tool, base, [wt / "target" for wt in checkouts] + ([store] if store else []))
    if store and variant != "forge":
        log = store / "log" / "events.jsonl"
        counts = {}
        for line in log.read_text().splitlines():
            event = json.loads(line)
            counts[event["result"]] = counts.get(event["result"], 0) + 1
        result["cache_events"] = counts
        # Stores finish in processes that outlive their wrapper: none is left.
        result["store_tmp_leftovers"] = len(list((store / "tmp").iterdir()))
    shutil.rmtree(run)
    return result


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--zig-bin", required=True, help="directory of the built Zig executables")
    parser.add_argument("--registry", required=True, help="Cargo registry cache holding cc, shlex and find-msvc-tools")
    parser.add_argument("--toolchain", help="installed rustup toolchain to pin (default: cargo and rustc on PATH)")
    parser.add_argument("--forge-home", help="a Forge install after `forge setup` (needed for the forge variant)")
    parser.add_argument("--variants", default="stock,slim,slim-cc")
    parser.add_argument("--files", type=int, default=24, help="generated C files")
    parser.add_argument("--functions", type=int, default=400, help="functions per C file")
    parser.add_argument("--repeats", type=int, default=3)
    parser.add_argument("--jobs", type=int, default=8)
    parser.add_argument("--scratch", help="parent of the temporary run directory")
    parser.add_argument("--output", required=True, help="JSON report to write")
    args = parser.parse_args()
    variants = args.variants.split(",")
    for v in variants:
        if v not in VARIANTS:
            parser.error(f"unknown variant {v}")
    if "forge" in variants and not args.forge_home:
        parser.error("forge needs --forge-home")
    args.zig_bin = str(Path(args.zig_bin).resolve())
    cargo, rustc = toolchain(args.toolchain)
    report = {"toolchain": subprocess.run([rustc, "-vV"], capture_output=True, text=True, check=True).stdout.splitlines()[0],
              "c_compiler": subprocess.run(["cc", "--version"], capture_output=True, text=True, check=True).stdout.splitlines()[0],
              "files": args.files, "functions": args.functions, "repeats": args.repeats, "jobs": args.jobs,
              "loadavg_start": os.getloadavg()[0], "runs": {v: [] for v in variants}}
    with tempfile.TemporaryDirectory(prefix="cargo-slim-cc-bench-", dir=args.scratch) as tmp:
        base = Path(tmp).resolve()
        make_inputs(base, Path(args.registry), args.files, args.functions)
        for repeat in range(args.repeats):
            # Interleaved, so a busy stretch on the host touches every variant.
            for variant in variants:
                report["runs"][variant].append(run_variant(variant, base, args, cargo, rustc))
                print(f"repeat {repeat + 1} {variant}: {report['runs'][variant][-1]['phases']}", file=sys.stderr)
    report["loadavg_end"] = os.getloadavg()[0]
    summary = {}
    for variant, runs in report["runs"].items():
        summary[variant] = {
            **{f"{phase}_{key}": statistics.median(r["phases"][phase][key] for r in runs)
               for phase in PHASES for key in ("wall_s", "cpu_s")},
            "physical_mb": round(statistics.median(r["physical_bytes"] for r in runs) / 1e6, 1),
            "outputs_equal": all(r["outputs_equal"] for r in runs),
        }
    outputs = {r["output"] for runs in report["runs"].values() for r in runs}
    report["summary"] = summary
    report["same_output_everywhere"] = len(outputs) == 1
    Path(args.output).write_text(json.dumps(report, indent=2) + "\n")
    print(json.dumps(summary, indent=2))


if __name__ == "__main__":
    main()
