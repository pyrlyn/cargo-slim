#!/usr/bin/env -S python3 -I -S
"""Cargo ``RUSTC_WRAPPER`` for the Cargo Slim unit cache (see slim_cache.py).

Usage: RUSTC_WRAPPER=/path/to/slim_rustc.py cargo build
Set CARGO_SLIM_STORE to choose the store and CARGO_SLIM_CACHE=off to bypass.
"""
from __future__ import annotations

import os
import signal
import sys
import time

# -I drops the script directory from sys.path; add exactly that directory.
sys.path.insert(0, os.path.dirname(os.path.realpath(__file__)))
try:
    import slim_cache as cache
except Exception as error:  # noqa: BLE001 - a broken install must not break builds
    sys.stderr.write(f"cargo-slim: warning: cache unavailable, compiling normally: {error!r}\n")
    if len(sys.argv) > 1:
        os.execvp(sys.argv[1], sys.argv[1:])
    raise

QUIET_PASS = {"not-a-unit", "foreign-wrapper", "stdin-input", "disabled"}


def warn(message: str) -> None:
    # Fail open: a broken cache is reported and skipped, never fatal.
    sys.stderr.write(f"cargo-slim: warning: {message}\n")
    sys.stderr.flush()


def exec_rustc(argv: list[str]) -> None:
    # exec keeps every inherited descriptor, including Cargo's jobserver.
    os.execvp(argv[0], argv)


def compile_tee(argv: list[str]) -> tuple[int, bytes, bytes]:
    """Run rustc, forwarding its output line by line while recording it.

    Cargo starts dependents when rustc reports the .rmeta artifact on stderr,
    so output must not be held back until rustc exits.
    """
    import subprocess
    import threading

    proc = subprocess.Popen(argv, stdout=subprocess.PIPE, stderr=subprocess.PIPE, close_fds=False)
    captured = {"stdout": bytearray(), "stderr": bytearray()}

    def pump(source, sink, buffer):
        for line in iter(source.readline, b""):
            buffer += line
            sink.write(line)
            sink.flush()

    threads = [threading.Thread(target=pump, args=(proc.stdout, sys.stdout.buffer, captured["stdout"])),
               threading.Thread(target=pump, args=(proc.stderr, sys.stderr.buffer, captured["stderr"]))]

    def forward(signum, _frame):
        proc.send_signal(signum)

    previous = {sig: signal.signal(sig, forward) for sig in (signal.SIGTERM, signal.SIGHUP)}
    try:
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        code = proc.wait()
    finally:
        for sig, handler in previous.items():
            signal.signal(sig, handler)
    return code, bytes(captured["stdout"]), bytes(captured["stderr"])


def log(decision: cache.Decision, event: dict) -> None:
    store = decision.store
    if store is None:
        if decision.reason in QUIET_PASS:
            return
        try:
            store = cache.Store(cache.default_store()).open(create=False)
        except (cache.Ineligible, OSError):
            return
    try:
        store.log(event)
    except OSError:
        pass


def main(argv: list[str] | None = None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    if not argv:
        sys.stderr.write(__doc__)
        return 2
    env, cwd = dict(os.environ), os.getcwd()
    started, started_wall = time.perf_counter(), time.time()
    try:
        decision = cache.decide(argv, env, cwd)
    except Exception as error:  # noqa: BLE001 - any cache bug must not break the build
        warn(f"cache lookup failed, compiling normally: {error!r}")
        decision = cache.Decision("pass", "error")
    event = {"ts": round(started_wall, 3), "pid": os.getpid(), "result": decision.kind,
             "reason": decision.reason}
    if decision.inv is not None and decision.inv.crate_name:
        event.update(crate=decision.inv.crate_name, unit=decision.inv.unit,
                     package=env.get("CARGO_PKG_NAME"), version=env.get("CARGO_PKG_VERSION"))
    if decision.key is not None:
        event.update(l1=decision.key.l1[:16],
                     build=cache.build_tag(decision.secret, decision.roots["BUILD"]),
                     dims=cache.short_dims(decision.key.dims),
                     arg_labels=cache.arg_labels(decision.inv.args),
                     externs=[cache.normalize(path, decision.roots) for _, path in decision.inv.externs if path],
                     out_dir=cache.normalize(str(decision.inv.out_dir), decision.roots))
    if decision.kind == "pass":
        log(decision, event)
        exec_rustc(argv)
    if decision.kind == "hit":
        try:
            with decision.store.hold():
                restored = cache.restore(decision.store, decision)
        except cache.Ineligible as why:
            event.update(result="miss", reason=str(why))
        except Exception as error:  # noqa: BLE001
            warn(f"cache restore failed, compiling normally: {error!r}")
            event.update(result="miss", reason="restore-error")
        else:
            event.update(restored, wall_ms=round((time.perf_counter() - started) * 1000, 1),
                         variant=decision.entry_path.stem)
            log(decision, event)
            return 0
    started_ns = time.time_ns()
    rustc_start = time.perf_counter()
    code, stdout, stderr = compile_tee(argv)
    rustc_ms = (time.perf_counter() - rustc_start) * 1000
    event.update(code=code, rustc_ms=round(rustc_ms, 1))
    if code == 0:
        try:
            if decision.kind == "observe":
                event.update(cache.record_identity(decision, env, cwd))
            else:
                with decision.store.hold():
                    event.update(cache.insert(decision, stdout, stderr, env, cwd, started_ns, rustc_ms))
                event["stored"] = True
        except cache.Ineligible as why:
            event.update(stored=False, store_reason=str(why))
        except Exception as error:  # noqa: BLE001
            warn(f"could not store compiled unit: {error!r}")
            event.update(stored=False, store_reason="store-error")
    event["wall_ms"] = round((time.perf_counter() - started) * 1000, 1)
    log(decision, event)
    return code


if __name__ == "__main__":
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        sys.exit(130)
