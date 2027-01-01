"""Content-addressed store of completed rustc library units for stock Cargo.

Used through ``slim_rustc.py`` as Cargo's ``RUSTC_WRAPPER``. Cargo keeps its
own fingerprints, scheduling and freshness decisions; the wrapper only answers
"Cargo already decided to run rustc for this unit: were these exact inputs
compiled before?". Anything it cannot prove equal is compiled normally.

Eligible units are plain ``lib``/``rlib`` compiles without ``-C incremental``.
Incremental units, linked crate types (binaries, proc macros, tests) and
anything the parser does not understand are passed through unchanged, so
incremental state, debug maps and build-script behaviour stay stock.
"""
from __future__ import annotations

import contextlib
import errno
import fcntl
import hashlib
import hmac
import json
import os
from pathlib import Path
import stat
import sys
import time

import slim_clone

SCHEMA = 1
# Shared by restores and inserts, exclusive for `prune --apply`.
PRUNE_LOCK = "prune.lock"
STORE_ENV = "CARGO_SLIM_STORE"
DISABLE_ENV = "CARGO_SLIM_CACHE"
MAX_VARIANTS = 16
CHUNK = 1 << 20

# rustc options that consume a value, either as the next argument or inline.
VALUE_OPTIONS = {
    "--crate-name", "--edition", "--error-format", "--json", "--crate-type", "--emit",
    "--codegen", "--cfg", "--check-cfg", "--extern", "--out-dir", "--cap-lints",
    "--target", "--print", "--force-warn", "--sysroot", "--remap-path-prefix",
    "--diagnostic-width", "--color", "--allow", "--warn", "--deny", "--forbid",
    "--crate-attr", "--env-set", "--explain",
}
SHORT_VALUE_OPTIONS = {"-C", "-L", "-l", "-Z", "-A", "-W", "-D", "-F", "-o"}
FLAG_OPTIONS = {"-g", "-O", "--test", "--bench", "-v", "-vV", "--verbose", "-V", "--version", "-h", "--help"}
LIB_TYPES = {"lib", "rlib"}
EMIT_KINDS = {"dep-info", "metadata", "link"}

# Variables that differ between terminals or runs without changing rustc's
# output. Everything else in the environment is part of the key, hashed.
VOLATILE_ENV = {
    "CARGO_MAKEFLAGS", "MAKEFLAGS", "MFLAGS", "PWD", "OLDPWD", "SHLVL", "_",
    "TERM", "TERM_PROGRAM", "TERM_PROGRAM_VERSION", "TERM_SESSION_ID", "COLORTERM",
    "COLUMNS", "LINES", "TMPDIR", "SSH_AUTH_SOCK", "SSH_AGENT_PID", "SSH_CONNECTION",
    "SSH_CLIENT", "SSH_TTY", "DISPLAY", "WINDOWID", "ITERM_SESSION_ID",
    "__CF_USER_TEXT_ENCODING", "SECURITYSESSIONID", "LaunchInstanceID",
    "XPC_FLAGS", "XPC_SERVICE_NAME", "Apple_PubSub_Socket_Render",
    "RUSTC_WRAPPER", "RUSTC_WORKSPACE_WRAPPER",
}
# macOS strips DYLD_* from any process started through a system binary such
# as /usr/bin/env (SIP), so whether the wrapper sees them depends on how it
# was launched, not on rustc's inputs. rustc loads proc macros by absolute
# path, so the loader search path does not change its output.
VOLATILE_PREFIXES = ("CARGO_SLIM_", "DYLD_")
TOKENS = {"BUILD": "@@CARGO_SLIM_BUILD_ROOT@@", "TARGET": "@@CARGO_SLIM_TARGET_ROOT@@"}


class Ineligible(Exception):
    """The invocation is not provably cacheable; pass it to rustc untouched."""


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        while chunk := handle.read(CHUNK):
            digest.update(chunk)
    return digest.hexdigest()


def canonical(value) -> bytes:
    return json.dumps(value, sort_keys=True, separators=(",", ":")).encode()


def default_store() -> Path:
    if os.environ.get(STORE_ENV):
        return Path(os.environ[STORE_ENV])
    if sys.platform == "darwin":
        return Path.home() / "Library" / "Caches" / "cargo-slim" / "store-v1"
    base = os.environ.get("XDG_CACHE_HOME") or str(Path.home() / ".cache")
    return Path(base) / "cargo-slim" / "store-v1"


# ---------------------------------------------------------------- arguments

# Plain classes: the wrapper starts once per rustc call, and importing
# dataclasses/secrets costs more than the classes save.
class Invocation:
    def __init__(self, rustc: str, args: list[str]):
        self.rustc, self.args = rustc, args
        self.crate_name = self.extra = self.input = ""
        self.out_dir: Path | None = None
        self.target = ""
        self.crate_types: list[str] = []
        self.emits: list[str] = []
        self.externs: list[tuple[str, str]] = []
        self.incremental = self.test = self.native = False

    @property
    def unit(self) -> str:
        return self.crate_name + self.extra


def parse(argv: list[str]) -> Invocation:
    """Parse a rustc command line; raise Ineligible for anything uncertain."""
    if not argv or not Path(argv[0]).name.startswith("rustc"):
        raise Ineligible("foreign-wrapper")
    inv = Invocation(rustc=argv[0], args=list(argv[1:]))
    options: list[tuple[str, str | None]] = []
    positional: list[str] = []
    args = inv.args
    i = 0
    while i < len(args):
        arg = args[i]
        if arg.startswith("@"):
            raise Ineligible("argfile")
        if arg == "-":
            raise Ineligible("stdin-input")
        if not arg.startswith("-"):
            positional.append(arg)
        elif arg in FLAG_OPTIONS:
            options.append((arg, None))
        elif arg in VALUE_OPTIONS or arg in SHORT_VALUE_OPTIONS:
            if i + 1 == len(args):
                raise Ineligible("truncated-option")
            options.append((arg, args[i + 1]))
            i += 1
        elif arg.startswith("--") and "=" in arg and arg.split("=", 1)[0] in VALUE_OPTIONS:
            name, value = arg.split("=", 1)
            options.append((name, value))
        elif arg[:2] in SHORT_VALUE_OPTIONS and len(arg) > 2:
            options.append((arg[:2], arg[2:]))
        else:
            # Only the option name is reported; values may be sensitive.
            raise Ineligible("unknown-option:" + arg.split("=", 1)[0][:32])
        i += 1
    for name, value in options:
        if name == "--crate-name":
            inv.crate_name = value
        elif name == "--out-dir":
            inv.out_dir = Path(value)
        elif name == "--target":
            inv.target = value
        elif name == "--crate-type":
            inv.crate_types.extend(value.split(","))
        elif name == "--emit":
            inv.emits.extend(value.split(","))
        elif name in ("-C", "--codegen"):
            key = value.split("=", 1)[0]
            if key == "incremental":
                inv.incremental = True
            elif key == "extra-filename":
                inv.extra = value.split("=", 1)[1] if "=" in value else ""
        elif name == "--extern":
            extern_name, _, path = value.partition("=")
            inv.externs.append((extern_name, path))
        elif name == "--test":
            inv.test = True
        elif name in ("-l",) or (name == "-L" and not value.startswith("dependency=")):
            inv.native = True
        elif name in ("-o", "--print"):
            raise Ineligible("not-a-unit")
    if len(positional) != 1:
        raise Ineligible("not-a-unit")
    inv.input = positional[0]
    return inv


def check_eligible(inv: Invocation) -> None:
    # Most specific reason first, so diagnostics name the real cause.
    if inv.incremental:
        raise Ineligible("incremental")
    if inv.test or not inv.crate_types or not set(inv.crate_types) <= LIB_TYPES:
        raise Ineligible("linked-crate-type")
    if not inv.crate_name or inv.out_dir is None or not inv.extra:
        raise Ineligible("not-a-cargo-unit")
    if not inv.out_dir.is_absolute():
        raise Ineligible("relative-out-dir")
    if inv.native:
        raise Ineligible("native-link-inputs")
    kinds = set()
    for emit in inv.emits:
        if "=" in emit:
            raise Ineligible("emit-path")
        kinds.add(emit)
    if not kinds or not kinds <= EMIT_KINDS or "dep-info" not in kinds:
        raise Ineligible("emit-kinds")
    for _, path in inv.externs:
        if path and not Path(path).is_file():
            raise Ineligible("missing-extern")
    if not Path(inv.input).is_file():
        raise Ineligible("missing-input")


def expected_outputs(inv: Invocation) -> dict[str, str]:
    stem = inv.crate_name + inv.extra
    names = {}
    for kind in set(inv.emits):
        names[kind] = {"link": f"lib{stem}.rlib", "metadata": f"lib{stem}.rmeta", "dep-info": f"{stem}.d"}[kind]
    return names


def build_root(inv: Invocation) -> Path:
    """Cargo marks both target-dir and build-dir roots with CACHEDIR.TAG.

    With ``--target`` it also marks the directory of that target below them.
    The unit's host dependencies lie beside that directory, so the root is
    the one above it.
    """
    for parent in (inv.out_dir, *inv.out_dir.parents):
        if (parent / "CACHEDIR.TAG").is_file():
            above = parent.parent
            if parent.name == Path(inv.target.removesuffix(".json")).name and (above / "CACHEDIR.TAG").is_file():
                return above
            return parent
    raise Ineligible("unknown-build-root")


def local_roots(inv: Invocation, env: dict[str, str]) -> dict[str, str]:
    roots = {"BUILD": str(build_root(inv))}
    target = env.get("CARGO_TARGET_DIR")
    if target and os.path.isabs(target) and target != roots["BUILD"]:
        roots["TARGET"] = target.rstrip("/")
    return roots


def normalize(text: str, roots: dict[str, str]) -> str:
    for name, root in sorted(roots.items(), key=lambda item: -len(item[1])):
        text = text.replace(root, TOKENS[name])
    return text


def template_bytes(data: bytes, roots: dict[str, str]) -> bytes:
    """Replace local roots in rustc's text outputs (dep-info, JSON diagnostics)."""
    if any(token.encode() in data for token in TOKENS.values()):
        raise Ineligible("token-collision")
    for name, root in sorted(roots.items(), key=lambda item: -len(item[1])):
        # JSON diagnostics would carry an escaped spelling that a plain
        # substitution cannot restore exactly; such roots are not cached.
        if json.dumps(root)[1:-1] != root:
            raise Ineligible("escaped-root")
        data = data.replace(root.encode(), TOKENS[name].encode())
    return data


def render_bytes(data: bytes, roots: dict[str, str]) -> bytes:
    for name, token in TOKENS.items():
        if token.encode() in data:
            if name not in roots:
                raise Ineligible("missing-root")
            data = data.replace(token.encode(), roots[name].encode())
    return data


def parse_dep_info(text: str) -> tuple[list[str], dict[str, str | None]]:
    """Inputs and tracked environment variables from rustc's Makefile dep-info."""
    inputs: list[str] = []
    env_deps: dict[str, str | None] = {}
    for line in text.splitlines():
        if line.startswith("# env-dep:"):
            body = line[len("# env-dep:"):]
            name, sep, value = body.partition("=")
            env_deps[name] = value if sep else None
            continue
        # A relative input such as "#hash.rs" also starts with "#"; only blank
        # lines are skipped here, and rule lines are recognised by their colon.
        if not line:
            continue
        # "path:" lines (no prerequisites) list every input file once. rustc
        # escapes only spaces, so a trailing "\:" is a file name that ends
        # with a backslash, and other backslashes belong to the name.
        if line.endswith(":"):
            inputs.append(line[:-1].replace("\\ ", " "))
    return inputs, env_deps


# ---------------------------------------------------------------- store

class Store:
    def __init__(self, root: Path):
        self.root = root

    def open(self, create: bool = True) -> "Store":
        root = self.root
        if not root.exists():
            if not create:
                raise Ineligible("no-store")
            root.mkdir(parents=True, mode=0o700, exist_ok=True)
        info = root.lstat()
        # The store is per user: never trust or write a directory someone
        # else controls, and never let others read compiled code or keys.
        if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
            raise Ineligible("unsafe-store")
        for name in ("objects", "entries", "ident", "tmp", "quarantine", "log", "toolchains"):
            (root / name).mkdir(mode=0o700, exist_ok=True)
        version = root / "VERSION"
        if not version.exists():
            write_atomic(self, version, f"cargo-slim-store {SCHEMA}\n".encode(), 0o600)
        elif version.read_text().strip() != f"cargo-slim-store {SCHEMA}":
            raise Ineligible("store-version")
        return self

    def secret(self) -> bytes:
        path = self.root / "secret"
        if not path.exists():
            # Linked into place whole: a wrapper started beside this one
            # reads all of the first secret, never a file still empty.
            tmp = self.tmp_path("secret")
            try:
                with os.fdopen(os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "wb") as handle:
                    handle.write(os.urandom(32))
                    handle.flush()
                    os.fsync(handle.fileno())
                try:
                    os.link(tmp, path)
                except FileExistsError:
                    pass
            finally:
                tmp.unlink(missing_ok=True)
        data = path.read_bytes()
        if len(data) != 32:
            raise Ineligible("store-secret")
        return data

    @contextlib.contextmanager
    def hold(self):
        """Keep ``prune`` out while a unit is restored or stored.

        Between a blob found present and the entry that names it, the blob
        looks unreferenced. Best effort: a restore without it still proves
        every blob and compiles if one is gone.
        """
        fd = None
        try:
            fd = os.open(self.root / PRUNE_LOCK, os.O_RDWR | os.O_CREAT, 0o600)
            fcntl.flock(fd, fcntl.LOCK_SH)
        except OSError:
            pass
        try:
            yield
        finally:
            if fd is not None:
                os.close(fd)

    def object_path(self, digest: str) -> Path:
        return self.root / "objects" / digest[:2] / digest

    def entry_dir(self, key: str) -> Path:
        return self.root / "entries" / key[:2] / key

    def ident_path(self, digest: str) -> Path:
        return self.root / "ident" / digest[:2] / digest

    def tmp_path(self, label: str) -> Path:
        return self.root / "tmp" / f"{label}.{os.getpid()}.{os.urandom(6).hex()}"

    def quarantine(self, path: Path, reason: str) -> None:
        target = self.root / "quarantine" / f"{int(time.time())}-{reason}-{path.name}"
        try:
            os.replace(path, target)
        except FileNotFoundError:
            pass  # Another process already moved it.

    def put_blob(self, data: bytes, digest: str, source: Path | None = None) -> str:
        """Publish an immutable blob; clone it from source when possible."""
        final = self.object_path(digest)
        if final.exists():
            return "present"
        final.parent.mkdir(mode=0o700, exist_ok=True)
        if source is None:
            write_atomic(self, final, data, 0o444)
            return "write"
        tmp = self.tmp_path(final.name)
        try:
            # The blob must hold exactly the bytes that were hashed and scanned.
            try:
                method = slim_clone.materialize_verified(source, tmp, digest, durable=True)
            except slim_clone.DigestMismatch:
                raise Ineligible("output-changed") from None
            os.chmod(tmp, 0o444)
            os.replace(tmp, final)
            fsync_dir(final.parent)
            return method
        finally:
            if tmp.exists():
                tmp.unlink()

    def log(self, event: dict) -> None:
        line = (json.dumps(event, sort_keys=True, separators=(",", ":")) + "\n").encode()
        fd = os.open(self.root / "log" / "events.jsonl", os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o600)
        try:
            os.write(fd, line)
        finally:
            os.close(fd)


def fsync_dir(path: Path) -> None:
    fd = os.open(path, os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def write_atomic(store: Store, final: Path, data: bytes, mode: int) -> None:
    tmp = store.tmp_path(final.name)
    try:
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        os.chmod(tmp, mode)
        os.replace(tmp, final)
        fsync_dir(final.parent)
    finally:
        if tmp.exists():
            tmp.unlink()


# ---------------------------------------------------------------- keys

def toolchain_id(store: Store, rustc: str, env: dict[str, str]) -> str:
    """rustc -vV plus the sysroot libraries, cached by the binary's identity."""
    import shutil
    import subprocess

    # Without rustup, Cargo hands the wrapper a bare "rustc" found on PATH.
    found = rustc if os.sep in rustc else shutil.which(rustc, path=env.get("PATH"))
    if found is None:
        raise FileNotFoundError(rustc)
    rustc = found
    info = os.stat(rustc)
    probe_key = sha256_bytes(canonical([os.path.realpath(rustc), info.st_size, info.st_mtime_ns,
                                        env.get("RUSTUP_TOOLCHAIN"), env.get("RUSTUP_HOME")]))
    cached = store.root / "toolchains" / f"{probe_key}.json"
    try:
        return json.loads(cached.read_text())["id"]
    except (OSError, ValueError, KeyError):
        pass
    clean = {k: v for k, v in env.items() if k not in VOLATILE_ENV}
    version = subprocess.run([rustc, "-vV"], env=clean, capture_output=True, text=True, check=True).stdout
    sysroot = subprocess.run([rustc, "--print", "sysroot"], env=clean, capture_output=True,
                             text=True, check=True).stdout.strip()
    libs = []
    for directory in sorted(Path(sysroot, "lib").glob("rustlib/*/lib")) + [Path(sysroot, "lib")]:
        for entry in sorted(directory.iterdir()):
            if entry.is_file():
                st = entry.stat()
                libs.append([str(entry.relative_to(sysroot)), st.st_size, st.st_mtime_ns])
    ident = sha256_bytes(canonical({"version": version, "sysroot": sysroot, "libs": libs}))
    write_atomic(store, cached, canonical({"id": ident, "version": version.splitlines()[0]}), 0o600)
    return ident


def mac(secret: bytes, value: str | None) -> str | None:
    if value is None:
        return None
    return hmac.new(secret, value.encode(), hashlib.sha256).hexdigest()[:32]


def build_tag(secret: bytes, root: str) -> str:
    """Names a build root in the event log without its path."""
    return mac(secret, "build-root\n" + os.path.realpath(root))[:16]


def env_digests(env: dict[str, str], roots: dict[str, str], secret: bytes) -> dict[str, str]:
    return {name: mac(secret, normalize(value, roots)) for name, value in sorted(env.items())
            if name not in VOLATILE_ENV and not name.startswith(VOLATILE_PREFIXES)}


class Hasher:
    """Per-process file digest memo keyed by inode identity."""

    def __init__(self):
        self.memo: dict[tuple, str] = {}

    def file(self, path: Path) -> str:
        st = os.stat(path)
        identity = (st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns)
        if identity not in self.memo:
            self.memo[identity] = sha256_file(path)
        return self.memo[identity]


def extern_identity(store: Store, hasher: Hasher, path: str) -> str:
    if not path:
        return "sysroot"
    digest = hasher.file(Path(path))
    try:
        # A proc-macro dylib embeds its build root, so its bytes differ per
        # worktree. Its recorded compile identity is what consumers depend on.
        recorded = store.ident_path(digest).read_text().strip()
    except OSError:
        return "raw:" + digest
    if len(recorded) == 64 and all(c in "0123456789abcdef" for c in recorded):
        return "ident:" + recorded
    return "raw:" + digest


class Key:
    def __init__(self, l1: str, dims: dict):
        self.l1, self.dims = l1, dims


def compute_key(store: Store, inv: Invocation, env: dict[str, str], cwd: str,
                roots: dict[str, str], secret: bytes, hasher: Hasher) -> Key:
    dims = {
        "schema": SCHEMA,
        "toolchain": toolchain_id(store, inv.rustc, env),
        "args": [mac(secret, normalize(arg, roots)) for arg in inv.args],
        "cwd": mac(secret, normalize(cwd, roots)),
        "env": env_digests(env, roots, secret),
        "externs": {f"{i}:{name}": extern_identity(store, hasher, path)
                    for i, (name, path) in enumerate(inv.externs)},
    }
    return Key(l1=sha256_bytes(canonical(dims)), dims=dims)


def arg_labels(args: list[str]) -> list[str]:
    """Option names for each argument position, never option values."""
    labels, expect = [], None
    for arg in args:
        if expect is not None:
            key = arg.split("=", 1)[0] if expect in ("-C", "--codegen", "-Z") else ""
            labels.append(f"{expect} {key}".strip() + "=...")
            expect = None
        elif not arg.startswith("-"):
            labels.append("(input)")
        elif arg in VALUE_OPTIONS or arg in SHORT_VALUE_OPTIONS:
            labels.append(arg)
            expect = arg
        elif arg[:2] in ("-C", "-Z") and len(arg) > 2:
            labels.append(arg[:2] + " " + arg[2:].split("=", 1)[0] + "=...")
        else:
            labels.append(arg.split("=", 1)[0] + ("=..." if "=" in arg else ""))
    return labels


def short_dims(dims: dict) -> dict:
    """Compact per-dimension digests for the event log (no raw values)."""
    return {
        "toolchain": dims["toolchain"][:16],
        "args": [value[:12] for value in dims["args"]],
        "cwd": (dims["cwd"] or "")[:16],
        "env": {name: (value or "")[:12] for name, value in dims["env"].items()},
        "externs": {name: value[:24] for name, value in dims["externs"].items()},
    }


# ---------------------------------------------------------------- lookup

class Decision:
    def __init__(self, kind: str, reason: str, inv: Invocation | None = None, key: Key | None = None,
                 roots: dict | None = None, entry: dict | None = None, entry_path: Path | None = None,
                 store: "Store | None" = None, secret: bytes = b"", hasher: "Hasher | None" = None):
        self.kind = kind  # "pass", "hit", "miss" or "observe"
        self.reason = reason
        self.inv, self.key, self.roots = inv, key, roots
        self.entry, self.entry_path = entry, entry_path
        self.store, self.secret, self.hasher = store, secret, hasher


def resolve_input(text: str, roots: dict[str, str]) -> Path:
    return Path(render_bytes(text.encode(), roots).decode())


def load_entry(store: Store, path: Path) -> dict | None:
    try:
        entry = json.loads(path.read_text())
        if entry.get("schema") != SCHEMA or not isinstance(entry.get("outputs"), list):
            raise ValueError("schema")
        for output in entry["outputs"]:
            if not (isinstance(output.get("name"), str) and "/" not in output["name"]
                    and len(output.get("sha256", "")) == 64):
                raise ValueError("output")
        return entry
    except FileNotFoundError:
        return None
    except (OSError, ValueError, AttributeError, TypeError):
        store.quarantine(path, "entry")
        return None


def match_entry(entry: dict, roots: dict[str, str], env: dict[str, str], secret: bytes,
                hasher: Hasher) -> str | None:
    """None when the entry applies here, else the first mismatch reason."""
    for name, value in entry.get("pinned", {}).items():
        if roots.get(name) != value:
            return f"path-pinned:{name}"
    for name, expected in entry.get("env_deps", {}).items():
        current = env.get(name)
        if mac(secret, None if current is None else normalize(current, roots)) != expected:
            return f"env-dep-changed:{name}"
    for text, digest in entry.get("inputs", []):
        try:
            path = resolve_input(text, roots)
            if hasher.file(path) != digest:
                return "input-changed"
        except (OSError, Ineligible):
            return "input-missing"
    return None


def observable(inv: Invocation) -> bool:
    """A non-incremental proc macro: compiled normally, identity recorded."""
    return (inv.crate_types == ["proc-macro"] and not inv.incremental and not inv.native
            and bool(inv.extra) and inv.out_dir is not None and inv.out_dir.is_absolute()
            and "dep-info" in inv.emits and not any("=" in e for e in inv.emits)
            and Path(inv.input).is_file()
            and all(not path or Path(path).is_file() for _, path in inv.externs))


def decide(argv: list[str], env: dict[str, str], cwd: str, store_root: Path | None = None) -> Decision:
    if env.get(DISABLE_ENV) == "off":
        return Decision("pass", "disabled")
    inv = None
    try:
        inv = parse(argv)
        mode = "miss"
        try:
            check_eligible(inv)
        except Ineligible as why:
            if str(why) != "linked-crate-type" or not observable(inv):
                raise
            mode = "observe"
        roots = local_roots(inv, env)
        store = Store(store_root or default_store()).open()
        secret = store.secret()
        hasher = Hasher()
        key = compute_key(store, inv, env, cwd, roots, secret, hasher)
    except Ineligible as reason:
        return Decision("pass", str(reason), inv=inv)
    context = dict(inv=inv, key=key, roots=roots, store=store, secret=secret, hasher=hasher)
    if mode == "observe":
        return Decision("observe", "proc-macro", **context)
    directory = store.entry_dir(key.l1)
    reason = "no-entry"
    try:
        candidates = sorted(directory.glob("*.json"), key=lambda p: p.stat().st_mtime_ns, reverse=True)
    except OSError:
        candidates = []
    for path in candidates[:MAX_VARIANTS]:
        entry = load_entry(store, path)
        if entry is None:
            reason = "corrupt-entry"
            continue
        mismatch = match_entry(entry, roots, env, secret, hasher)
        if mismatch is None:
            return Decision("hit", "match", entry=entry, entry_path=path, **context)
        reason = mismatch
    return Decision("miss", reason, **context)


# ---------------------------------------------------------------- restore

def MATERIALIZE(source: Path, dest: Path, digest: str) -> str:
    # A fresh inode (clone or copy), never a link to the store blob, holding
    # bytes proven to match the digest.
    return slim_clone.materialize_verified(source, dest, digest)


def read_blob(store: Store, digest: str) -> bytes:
    blob = store.object_path(digest)
    try:
        data = blob.read_bytes()
    except FileNotFoundError:
        # A prune removed the unit after it was looked up.
        raise Ineligible("missing-blob") from None
    if sha256_bytes(data) != digest:
        store.quarantine(blob, "blob")
        raise Ineligible("corrupt-blob")
    return data


def restore(store: Store, decision: Decision, out=None, err=None) -> dict:
    """Materialize every output under temporary names, verify, then publish."""
    out = out or sys.stdout.buffer
    err = err or sys.stderr.buffer
    entry, roots, inv = decision.entry, decision.roots, decision.inv
    staged: list[tuple[Path, Path]] = []
    restored = 0
    methods: dict[str, int] = {}
    try:
        for output in entry["outputs"]:
            final = inv.out_dir / output["name"]
            tmp = inv.out_dir / f".{output['name']}.slim-{os.getpid()}-{os.urandom(4).hex()}"
            blob = store.object_path(output["sha256"])
            staged.append((tmp, final))
            if output.get("template"):
                data = read_blob(store, output["sha256"])
                with open(tmp, "xb") as handle:
                    handle.write(render_bytes(data, roots))
            else:
                try:
                    method = MATERIALIZE(blob, tmp, output["sha256"])
                except FileNotFoundError:
                    raise Ineligible("missing-blob") from None
                except slim_clone.DigestMismatch:
                    store.quarantine(blob, "blob")
                    raise Ineligible("corrupt-blob") from None
                except OSError as error:
                    if error.errno == errno.ENOSPC:
                        raise Ineligible("disk-full") from None
                    raise
                methods[method] = methods.get(method, 0) + 1
            os.chmod(tmp, output["mode"] & 0o777)
            # Fresh mtimes: Cargo compares dependency output times, and a
            # restored file must look exactly as new as a compiled one.
            os.utime(tmp)
            restored += output["size"]
        streams = {}
        for name in ("stdout", "stderr"):
            digest = entry.get(name)
            if digest:
                streams[name] = render_bytes(read_blob(store, digest), roots)
        for tmp, final in staged:
            os.replace(tmp, final)
        staged.clear()
    finally:
        for tmp, _ in staged:
            try:
                tmp.unlink()
            except FileNotFoundError:
                pass
    if "stdout" in streams:
        out.write(streams["stdout"])
        out.flush()
    if "stderr" in streams:
        err.write(streams["stderr"])
        err.flush()
    return {"bytes": restored, "methods": methods}


# ---------------------------------------------------------------- insert

def collect(decision: Decision, started_ns: int) -> tuple[list[dict], dict[str, bytes], dict[str, str]]:
    """Read the unit's outputs after a successful compile."""
    inv, roots = decision.inv, decision.roots
    expected = expected_outputs(inv)
    stem = inv.crate_name + inv.extra
    names = {name: kind for kind, name in expected.items()}
    for entry in inv.out_dir.iterdir():
        if entry.name in names or not entry.name.startswith((stem + ".", "lib" + stem + ".")):
            continue
        # With split-debuginfo=unpacked the objects stay beside the rlib and
        # the final binary's debug map points at them: they are outputs too.
        if entry.name.startswith(stem + ".") and entry.name.endswith((".rcgu.o", ".rcgu.dwo")):
            names[entry.name] = "object"
        else:
            raise Ineligible("unexpected-outputs")
    outputs, blobs = [], {}
    pinned = {}
    for name, kind in sorted(names.items()):
        path = inv.out_dir / name
        try:
            info = path.lstat()
        except FileNotFoundError:
            raise Ineligible("missing-output") from None
        # Anything older than this compile is a leftover, not its output.
        if not stat.S_ISREG(info.st_mode) or info.st_mtime_ns < started_ns - 50_000_000:
            raise Ineligible("stale-output")
        data = path.read_bytes()
        record = {"name": name, "kind": kind, "mode": info.st_mode & 0o777, "size": len(data)}
        if kind == "dep-info":
            data = template_bytes(data, roots)
            record["template"] = True
        else:
            for root_name, root in roots.items():
                if root.encode() in data:
                    # The artifact embeds this worktree's path: reuse it only
                    # at the same path, never relocated.
                    pinned[root_name] = root
        digest = sha256_bytes(data)
        record["sha256"] = digest
        blobs[digest] = (data, None if record.get("template") else path)
        outputs.append(record)
    return outputs, blobs, pinned


def dep_info_record(decision: Decision, text: str, env: dict[str, str], cwd: str) -> tuple[list, dict]:
    roots, secret, hasher = decision.roots, decision.secret, decision.hasher
    inputs_raw, env_deps_raw = parse_dep_info(text)
    if not inputs_raw:
        raise Ineligible("empty-dep-info")
    inputs = []
    for raw in inputs_raw:
        path = Path(raw)
        if not path.is_absolute():
            path = Path(cwd) / path
        inputs.append([normalize(str(path), roots), hasher.file(path)])
    env_deps = {name: mac(secret, None if env.get(name) is None else normalize(env[name], roots))
                for name in env_deps_raw}
    return inputs, env_deps


def insert(decision: Decision, stdout: bytes, stderr: bytes, env: dict[str, str], cwd: str,
           started_ns: int, rustc_ms: float) -> dict:
    store, inv, roots = decision.store, decision.inv, decision.roots
    outputs, blobs, pinned = collect(decision, started_ns)
    dep_info = next(o for o in outputs if o["kind"] == "dep-info")
    text = render_bytes(blobs[dep_info["sha256"]][0], roots).decode()
    inputs, env_deps = dep_info_record(decision, text, env, cwd)
    streams = {}
    for name, data in (("stdout", stdout), ("stderr", stderr)):
        streams[name] = None
        if data:
            data = template_bytes(data, roots)
            streams[name] = sha256_bytes(data)
            blobs[streams[name]] = (data, None)
    methods: dict[str, int] = {}
    for digest, (data, source) in blobs.items():
        method = store.put_blob(data, digest, source)
        methods[method] = methods.get(method, 0) + 1
    entry = {
        "schema": SCHEMA, "l1": decision.key.l1, "crate": inv.crate_name, "extra": inv.extra,
        "created": time.time(), "pinned": pinned, "inputs": inputs, "env_deps": env_deps,
        "outputs": outputs, "stdout": streams["stdout"], "stderr": streams["stderr"],
        "dims": decision.key.dims, "rustc_ms": round(rustc_ms, 1),
    }
    variant = sha256_bytes(canonical([pinned, inputs, env_deps]))[:32]
    directory = store.entry_dir(decision.key.l1)
    directory.mkdir(parents=True, mode=0o700, exist_ok=True)
    write_atomic(store, directory / f"{variant}.json", canonical(entry), 0o600)
    return {"variant": variant, "pinned": sorted(pinned), "bytes": sum(o["size"] for o in outputs),
            "methods": methods}


def record_identity(decision: Decision, env: dict[str, str], cwd: str) -> dict:
    """Map a freshly linked proc macro's bytes to the identity of its inputs."""
    inv, store = decision.inv, decision.store
    stem = inv.crate_name + inv.extra
    dep_info = (inv.out_dir / f"{stem}.d").read_text()
    inputs, env_deps = dep_info_record(decision, dep_info, env, cwd)
    identity = sha256_bytes(canonical([decision.key.l1, inputs, env_deps]))
    recorded = 0
    for path in inv.out_dir.iterdir():
        if path.name.startswith("lib" + stem + ".") and path.suffix in (".dylib", ".so") \
                or path.name == stem + ".dll":
            digest = decision.hasher.file(path)
            target = store.ident_path(digest)
            target.parent.mkdir(mode=0o700, exist_ok=True)
            write_atomic(store, target, identity.encode(), 0o444)
            recorded += 1
    if not recorded:
        raise Ineligible("no-linked-output")
    return {"identity": identity[:16]}
