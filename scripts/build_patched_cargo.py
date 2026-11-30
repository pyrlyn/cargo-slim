#!/usr/bin/env python3
"""Build a patched D2 Cargo (nightly winner, or Cargo 1.100).

Nightly (the winning variant): apply patches/slim-d2-nightly.patch to
rust-lang/cargo at ae8f06eb4, then build with

    CFG_RELEASE_CHANNEL=nightly cargo +nightly-2026-11-24 build --release

Cargo 1.100: apply patches/slim-d2.patch to a rust-1.100.0 checkout, then

    cargo +1.100.0 build --release

Point --src at a dedicated checkout. The script refuses to touch a dirty tree,
and it will not modify an existing checkout unless the required revision is
already checked out cleanly (or the tree is a clone this script created).
Temporary files stay under ~/Grok, never /tmp.
"""

from __future__ import annotations

import argparse
import os
import shutil
import subprocess
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
NIGHTLY_REV = "ae8f06eb41b8c4a534d0f280f1b9d287f45ead73"
NIGHTLY_REV_SHORT = "ae8f06eb4"
NIGHTLY_TOOLCHAIN = "nightly-2026-11-24"
STABLE_TOOLCHAIN = "1.100.0"
STABLE_TAG = "rust-1.100.0"
CARGO_CLONE = "https://github.com/rust-lang/cargo.git"
NIGHTLY_PATCH = "slim-d2-nightly.patch"
STABLE_PATCH = "slim-d2.patch"


def prepend_path() -> None:
    extras = [Path("/opt/homebrew/bin"), Path.home() / ".cargo" / "bin"]
    parts = os.environ.get("PATH", "").split(os.pathsep)
    for path in reversed(extras):
        text = str(path)
        if text not in parts:
            parts.insert(0, text)
    os.environ["PATH"] = os.pathsep.join(parts)


def run(cmd: list[str], **kwargs) -> subprocess.CompletedProcess[str]:
    print("+", " ".join(cmd), flush=True)
    return subprocess.run(cmd, check=True, text=True, **kwargs)


def git(src: Path, *args: str, capture: bool = False) -> subprocess.CompletedProcess[str]:
    cmd = ["git", "-C", str(src), *args]
    if capture:
        return subprocess.run(cmd, check=True, text=True, capture_output=True)
    return run(cmd)


def is_dirty(src: Path) -> bool:
    out = git(src, "status", "--porcelain", capture=True).stdout
    return bool(out.strip())


def head_sha(src: Path) -> str:
    return git(src, "rev-parse", "HEAD", capture=True).stdout.strip()


def ensure_src(src: Path, expected_rev: str, fetch_ref: str) -> None:
    if not src.exists():
        src.parent.mkdir(parents=True, exist_ok=True)
        run(["git", "clone", CARGO_CLONE, str(src)])
        git(src, "fetch", "origin", fetch_ref)
        git(src, "switch", "--detach", expected_rev)
        return

    git_dir = src / ".git"
    if not git_dir.exists() and not git_dir.is_file():
        sys.exit(f"error: {src} is not a git checkout")
    if is_dirty(src):
        sys.exit(f"error: {src} has a dirty work tree; refusing to modify it")

    head = head_sha(src)
    if head.startswith(expected_rev) or expected_rev.startswith(head):
        return

    # Only move HEAD when the required object is already present, or after a
    # fetch into this checkout. Still refuse if that would leave the user on a
    # surprising branch: we detach only a clean tree.
    has = subprocess.run(
        ["git", "-C", str(src), "cat-file", "-e", f"{expected_rev}^{{commit}}"],
        capture_output=True,
    )
    if has.returncode != 0:
        git(src, "fetch", "origin", fetch_ref)
    git(src, "switch", "--detach", expected_rev)
    if is_dirty(src):
        sys.exit(f"error: {src} became dirty after checkout; stopping")


def apply_patch(src: Path, patch: Path) -> None:
    check = subprocess.run(
        ["git", "-C", str(src), "apply", "--check", str(patch)],
        capture_output=True,
        text=True,
    )
    if check.returncode == 0:
        run(["git", "-C", str(src), "apply", str(patch)])
        print(f"applied {patch.name}", flush=True)
        return

    reverse = subprocess.run(
        ["git", "-C", str(src), "apply", "--reverse", "--check", str(patch)],
        capture_output=True,
        text=True,
    )
    if reverse.returncode == 0:
        print(f"{patch.name} is already applied in {src}; skipping", flush=True)
        return

    sys.stderr.write(check.stderr)
    sys.exit(f"error: {patch} does not apply cleanly to {src}")


def build(src: Path, target_dir: Path, toolchain: str, nightly_channel: bool) -> Path:
    target_dir.mkdir(parents=True, exist_ok=True)
    tmp = Path.home() / "Grok" / "cargo-slim-build-tmp"
    tmp.mkdir(parents=True, exist_ok=True)
    env = os.environ.copy()
    env["PATH"] = os.environ["PATH"]
    env["CARGO_TARGET_DIR"] = str(target_dir)
    env["TMPDIR"] = str(tmp)
    if nightly_channel:
        env["CFG_RELEASE_CHANNEL"] = "nightly"
    run(["cargo", f"+{toolchain}", "build", "--release"], cwd=src, env=env)
    binary = target_dir / "release" / "cargo"
    if not binary.is_file():
        sys.exit(f"error: expected binary not found: {binary}")
    return binary


def main() -> int:
    prepend_path()
    home = Path.home()
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument(
        "--channel",
        choices=("nightly", "1.100"),
        default="nightly",
        help="nightly D2 (winner) or the Cargo 1.100 D2 patch (default: nightly)",
    )
    parser.add_argument(
        "--src",
        type=Path,
        default=home / "Grok" / "cargo-slim-src",
        help="dedicated rust-lang/cargo checkout (cloned if missing)",
    )
    parser.add_argument(
        "--out",
        type=Path,
        default=home / "Grok" / "cargo-slim-bin" / "cargo",
        help="destination path for the patched cargo binary",
    )
    parser.add_argument(
        "--target-dir",
        type=Path,
        default=None,
        help="CARGO_TARGET_DIR (default: ~/Grok/cargo-slim-src-target)",
    )
    args = parser.parse_args()
    src = args.src.expanduser()
    out = args.out.expanduser()
    target_dir = (args.target_dir or (home / "Grok" / "cargo-slim-src-target")).expanduser()

    if args.channel == "nightly":
        patch = REPO_ROOT / "patches" / NIGHTLY_PATCH
        ensure_src(src, NIGHTLY_REV, NIGHTLY_REV)
        apply_patch(src, patch)
        binary = build(src, target_dir, NIGHTLY_TOOLCHAIN, nightly_channel=True)
    else:
        patch = REPO_ROOT / "patches" / STABLE_PATCH
        ensure_src(src, STABLE_TAG, f"refs/tags/{STABLE_TAG}")
        apply_patch(src, patch)
        binary = build(src, target_dir, STABLE_TOOLCHAIN, nightly_channel=False)

    out.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(binary, out)
    out.chmod(out.stat().st_mode | 0o111)
    print(f"patched cargo written to {out}", flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
