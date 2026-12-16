"""Time rust-analyzer builds, and source edit to a verified LSP answer, with
and without the unit cache, on stock Cargo or on ZRust's strict debug entry.

Each round takes fresh copies of one pinned rust-analyzer commit through
four steps per arm:

  clean       empty target directory and, with the cache, an empty store:
              nothing compiled exists anywhere
  new-target  the same checkout, its target directory deleted; with the
              cache, the store that `clean` filled
  edit        one changed line, rebuilt in place
  checkout    a second, unedited checkout with an empty target directory

An answer counts only if the server that Vim talked to reports the version
text this step built. The editor probe and the backend audit come from the
ZRust checkout, which is only read.
"""
import argparse
import io
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tarfile
import time

VERSION_RS = "crates/rust-analyzer/src/version.rs"
VERSION_LINE = 'write!(f, "{}", self.version)?;'
BUILD = ["build", "--offline", "--locked", "-p", "rust-analyzer", "--bin", "rust-analyzer",
         "--message-format=json-render-diagnostics"]


def environment(args) -> dict[str, str]:
    env = {k: v for k, v in os.environ.items() if not k.startswith(("ZRUST_", "CARGO_", "RUST"))}
    env.update(PATH=str(args.toolchain) + os.pathsep + env["PATH"], CARGO_HOME=str(args.cargo_home))
    if args.driver == "zrust":
        env.update(ZRUST_BACKEND_AUDIT="1", RUSTUP_TOOLCHAIN=args.toolchain.parent.name)
    return env


def command(args, store: Path | None) -> tuple[list[str], dict[str, str]]:
    """The build and the variables that put the cache into it."""
    if args.driver == "zrust":
        wrapper = {} if store is None else {"RUSTC_WRAPPER": str(args.slim / "cargo-slim-rustc"), "CARGO_SLIM_STORE": str(store)}
        return [str(args.zrust / "zig-out/bin/zrust"), "cargo", *BUILD], wrapper
    if store is None:
        return [str(args.toolchain / "cargo"), *BUILD], {}
    return [str(args.slim / "cargo-slim"), "--cache", "local", "--store", str(store), "--", *BUILD], {}


def events(store: Path | None) -> list[dict]:
    log = store / "log" / "events.jsonl" if store else None
    return [json.loads(line) for line in log.read_text().splitlines()] if log and log.exists() else []


def space(args, checkout: Path, store: Path | None) -> dict:
    command = [str(args.slim / "cargo-slim-store"), "--store", str(store or checkout / "no-store"), "report", "--json", str(checkout)]
    report = json.loads(subprocess.run(command, env=environment(args), check=True, capture_output=True).stdout)
    found = {"target": report["projects"][0]["target_dir"], "store": report["store"], "total": report["total"]}
    return {f"{name}_{kind}": v[f"{kind}_bytes"] for name, v in found.items() for kind in ("allocated", "physical")}


def step(args, checkout: Path, store: Path | None, marker: str, logs: Path) -> dict:
    import backend_audit
    import bench_lsp

    argv, extra = command(args, store)
    seen = len(events(store))
    logs.mkdir(parents=True)
    start = time.perf_counter()
    if marker:
        source = checkout / VERSION_RS
        text = source.read_text()
        assert text.count(VERSION_LINE) == 1
        source.write_text(text.replace(VERSION_LINE, VERSION_LINE.replace("{}", "{}" + marker)))
    with open(logs / "cargo.jsonl", "wb") as out, open(logs / "cargo.stderr", "wb") as err:
        subprocess.run(argv, cwd=checkout, env=environment(args) | extra, stdout=out, stderr=err, check=True)
    built = time.perf_counter()
    messages = [json.loads(line) for line in (logs / "cargo.jsonl").read_text().splitlines() if line.startswith("{")]
    artifacts = [m for m in messages if m["reason"] == "compiler-artifact"]
    binary = next(m["executable"] for m in artifacts if m["target"]["name"] == "rust-analyzer" and m["executable"])
    symbol = "probe_" + "".join(c if c.isalnum() else "_" for c in f"{logs.parent.name}_{logs.name}")
    _, _, answered, version = bench_lsp.probe(binary, args.out / "editor", marker, symbol, logs / "editor.log")
    units = sum(not m["fresh"] for m in artifacts)
    new = events(store)[seen:]
    results = {r: sum(e["result"] == r and bool(e.get("unit")) for e in new) for r in ("hit", "miss", "observe", "pass")}
    audit = backend_audit.summarize(backend_audit.read((logs / "cargo.stderr").read_text(errors="replace").splitlines()))
    reasons: dict[str, int] = {}
    for e in new:
        if e["result"] != "hit" and e.get("unit"):
            reasons[e["reason"]] = reasons.get(e["reason"], 0) + 1
    return dict(build_s=round(built - start, 2), lsp_s=round(answered - start, 2), units=units, compiled=units - results["hit"],
                **results, reasons=reasons, version=version, audit=audit, **space(args, checkout, store))


def checkout(args, path: Path) -> Path:
    path.mkdir(parents=True)
    with tarfile.open(fileobj=io.BytesIO(args.archive)) as archive:
        archive.extractall(path, filter="data")
    return path


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    for name, text in (("rust-analyzer", "git checkout of rust-analyzer"), ("zrust", "ZRust checkout with zig-out built"),
                       ("slim", "directory of the cargo-slim executables"), ("toolchain", "bin directory of the toolchain"),
                       ("cargo-home", "Cargo home with the locked dependencies fetched"), ("out", "new directory for everything")):
        parser.add_argument("--" + name, type=lambda p: Path(p).resolve(), required=True, help=text)
    parser.add_argument("--commit", required=True, help="full commit of rust-analyzer")
    parser.add_argument("--driver", choices=("cargo", "zrust"), default="cargo")
    parser.add_argument("--rounds", type=int, default=3)
    args = parser.parse_args()
    sys.path.insert(0, str(args.zrust / "scripts"))
    args.archive = subprocess.check_output(["git", "archive", "--format=tar", args.commit], cwd=args.rust_analyzer)
    args.out.mkdir()
    editor = args.out / "editor"
    editor.mkdir()
    (editor / "Cargo.toml").write_text('[package]\nname="probe"\nversion="0.1.0"\nedition="2024"\n[lib]\npath="probe.rs"\n')
    (editor / "probe.rs").write_text("fn old_on_disk() {}\n")
    with open(args.out / "rows.jsonl", "w") as rows:
        for number in range(1, args.rounds + 1):
            # Alternate, so drift of the machine does not favour one arm.
            for arm in ("without", "with") if number % 2 else ("with", "without"):
                base = args.out / f"{number}-{arm}"
                store = base / "store" if arm == "with" else None
                first, second = checkout(args, base / "first"), checkout(args, base / "second")
                for name, where, marker in (("clean", first, ""), ("new-target", first, ""), ("edit", first, f"-edit{number}"), ("checkout", second, "")):
                    if name == "new-target":
                        shutil.rmtree(first / "target")
                    row = dict(driver=args.driver, round=number, arm=arm, step=name, **step(args, where, store, marker, base / name))
                    rows.write(json.dumps(row, sort_keys=True) + "\n")
                    rows.flush()
                    print(*(f"{k}={row[k]}" for k in ("round", "arm", "step", "build_s", "lsp_s", "units", "compiled", "hit", "miss")), flush=True)
                # Some 3 GB each. The first round's stays for a look inside.
                shutil.rmtree(second / "target")
                if number > 1:
                    shutil.rmtree(first / "target")


if __name__ == "__main__":
    main()
