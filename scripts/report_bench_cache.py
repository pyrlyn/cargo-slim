#!/usr/bin/env python3
"""Render a bench_cache.py JSON report as Markdown tables (deterministic)."""
from __future__ import annotations

import argparse
import json
from pathlib import Path


def cell(stat: dict, digits: int = 2) -> str:
    return f"{stat['median']:.{digits}f} ({stat['min']:.{digits}f}–{stat['max']:.{digits}f})"


def render(report: dict) -> str:
    env, summary = report["environment"], report["summary"]
    variants = [v for v in report["variants"] if v in summary]
    lines = [
        f"Host: {env['cpu']}, {env['ncpu']} CPUs, {env['platform']}; jobs={env['jobs']}; "
        f"load {tuple(round(x, 2) for x in env['load_avg_start'])} → {tuple(round(x, 2) for x in env['load_avg_end'])}.",
        f"Toolchain: {env['cargo']}; {env['rustc'].splitlines()[0] if env['rustc'] else ''}. "
        f"Tokio {env['tokio_revision'][:12]}, lock {env['lock_sha256'][:12]}, tests {', '.join(report['tests'])}.",
        f"Harness commit {env['harness_commit'][:12]}{' (dirty)' if env['harness_dirty'] else ''}; "
        f"{len(report['raw']) // max(len(variants), 1)} repeats, order alternated. Medians (min–max).",
        "",
        "### Time, CPU, memory",
        "",
        "| Phase | Variant | Wall s | CPU s | Critical path s | Max process RSS MB | Peak group RSS MB |",
        "|---|---|---|---|---|---|---|",
    ]
    for phase in report["phases"]:
        for variant in variants:
            p = summary[variant]["phases"][phase]
            lines.append(f"| {phase} | {variant} | {cell(p['wall_s'])} | {cell(p['cpu_s'])} | "
                         f"{cell(p['critical_path_s'])} | {cell(p['max_process_rss_mb'], 0)} | "
                         f"{cell(p['peak_group_rss_mb'], 0)} |")
    lines += ["", "### Storage after each phase (MB, decimal)", "",
              "| Phase | Variant | Checkout 1 target logical | Checkout 2 target logical | Store logical | "
              "All: logical | All: per-file allocated | All: clone-aware physical | Incremental (checkout 1) |",
              "|---|---|---|---|---|---|---|---|---|"]
    for phase in report["phases"]:
        for variant in variants:
            p = summary[variant]["phases"][phase]
            lines.append(f"| {phase} | {variant} | {p['checkout1_target_logical_mb']['median']:.1f} | "
                         f"{p['checkout2_target_logical_mb']['median']:.1f} | {p['store_logical_mb']['median']:.1f} | "
                         f"{p['union_logical_mb']['median']:.1f} | {p['union_allocated_mb']['median']:.1f} | "
                         f"{p['union_physical_mb']['median']:.1f} | {p['incremental_checkout1_mb']['median']:.1f} |")
    lines += ["", "### Cache events (last repeat)", "", "| Phase | Variant | Events |", "|---|---|---|"]
    for phase in report["phases"]:
        for variant in variants:
            events = summary[variant]["phases"][phase]["cache_events"]
            if events:
                lines.append(f"| {phase} | {variant} | "
                             + ", ".join(f"{k} {v}" for k, v in events.items()) + " |")
    lines += ["", "### Correctness", ""]
    same = summary["dependency_outputs_identical_across_variants"]
    lines.append("Dependency outputs identical across all variants and repeats: "
                 + ", ".join(f"{k} {'yes' if v else 'NO'}" for k, v in same.items()) + ".")
    for variant in variants:
        checks = summary[variant]["correctness"]
        maps = {json.dumps(c["debug_map"], sort_keys=True) for c in checks}
        lines.append(f"- {variant}: tests passed {summary[variant]['tests_passed']}; "
                     f"checkouts identical {sorted({c['checkouts_identical_dependencies'] for c in checks})}; "
                     f"debug map {sorted(maps)}"
                     + (f"; store verify {sorted({c['store_verify_ok'] for c in checks})}"
                        if "store_verify_ok" in checks[0] else ""))
    return "\n".join(lines) + "\n"


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("report", type=Path)
    args = parser.parse_args()
    print(render(json.loads(args.report.read_text())), end="")


if __name__ == "__main__":
    main()
