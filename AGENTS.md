# AGENTS.md

If an AGENTS.md or CLAUDE.md exists higher in the tree, follow it too; on conflict, ask the creator.

## Organization rules

Follow the [pyrlyn organization rules](https://github.com/pyrlyn/.github/blob/main/docs/Home.md),
including the [Rust engineering profile](https://github.com/pyrlyn/.github/blob/main/docs/profiles/rust.md),
the [Zig engineering profile](https://github.com/pyrlyn/.github/blob/main/docs/profiles/zig.md)
and [CUE-generated CI profile](https://github.com/pyrlyn/.github/blob/main/docs/profiles/ci-cue.md).
Keep the repository-specific rules below; ask the creator about conflicts rather than overriding
mandatory organization rules.

## What this repo is

Cargo Slim is research tooling for faster Rust builds that use less disk. It holds a patch to
Cargo (D2: content-hash fingerprints and a hard-linked generation store), a cross-checkout unit
cache that runs on unmodified Cargo as a `RUSTC_WRAPPER` (Python reference in `scripts/`, native
Zig port in `zig/`), and the benchmark harnesses and measured reports behind both.

| Path | Role |
| --- | --- |
| `patches/` | D2 patches for rust-lang/cargo (nightly `ae8f06eb4` and `rust-1.100.0`) |
| `scripts/` | Python wrapper, unit cache, store tool, benchmark and experiment harnesses |
| `zig/` | Native `cargo-slim`, `cargo-slim-rustc`, `cargo-slim-cc`, `cargo-slim-store`, `cargo-slim-bench` |
| `tests/` | Python `unittest` suites for the scripts and the Zig binaries |
| `ci/` | CUE source and generator for `.github/workflows/ci.yml` |
| `docs/` | Design notes, measured reports and the roadmap |

## Documentation

Docs and specs are kept in Obsidian format. The repository root is the vault (`.obsidian/`);
notes live in `docs/` and start from `docs/Home.md`.

- Follow the [organization Markdown and Obsidian rules](https://github.com/pyrlyn/.github/blob/main/docs/markdown-vault.md).
- Link notes with wiki-links (`[[Note]]`, `[[Note#Heading]]`, `[[Note|text]]`) and embed with
  `![[file]]`. Use Markdown links only for URLs and for source files and folders.

## CI workflows

Use the repository's CUE package in `ci/cue` with shared rules from [pyrlyn/ci](https://github.com/pyrlyn/ci).
The generated outputs are `.github/workflows/*.yml`. The local commands are:

```bash
bash ci/cue/gen.sh         # write the workflows
bash ci/cue/gen.sh check   # fail when they differ
bash ci/cue/gen.sh update  # take the newest pyrlyn/ci, then write them
```
