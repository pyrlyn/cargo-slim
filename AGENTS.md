# AGENTS.md

If an AGENTS.md or CLAUDE.md exists higher in the tree, follow it too; on conflict, ask the creator.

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

- Every note starts with YAML frontmatter: `title` and `tags` (the repository name plus the note
  type: `moc`, `overview`, `architecture`, `module`, `guide`, `reference`, `spec`, `research` or
  `adr`).
- Link notes with wiki-links (`[[Note]]`, `[[Note#Heading]]`, `[[Note|text]]`) and embed with
  `![[file]]`. Use Markdown links only for URLs and for source files and folders.
- Every new note is linked from `docs/Home.md` or from a note it links to. No orphan notes and no
  broken wiki-links.
- `README.md`, `AGENTS.md`, `CONTRIBUTING.md`, the changelog and the plan files stay plain GitHub
  Markdown.
- A change that alters behavior a note describes updates that note in the same pull request.

## CI workflows

`.github/workflows/*.yml` are generated from the CUE package in `ci/cue`, which takes the shared
rules from [pyrlyn/ci](https://github.com/pyrlyn/ci). Edit the CUE, never the YAML:

```bash
bash ci/cue/gen.sh         # write the workflows
bash ci/cue/gen.sh check   # fail when they differ
bash ci/cue/gen.sh update  # take the newest pyrlyn/ci, then write them
```
