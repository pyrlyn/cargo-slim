package ci

import (
	shared "github.com/pyrlyn/ci/steps"
)

workflows: release: {
	name: "Release"
	on: workflow_dispatch: inputs: {
		bump: {
			description: "Stable version bump"
			type:        "choice"
			options:     ["patch", "minor", "major"]
			default:     "patch"
			required:    true
		}
		publish: {
			description: "Publish on GitHub (unchecked performs a dry run)"
			type:        "boolean"
			default:     false
		}
	}
	permissions: contents: "read"
	concurrency: {
		group:                "cargo-slim-manual-release"
		"cancel-in-progress": false
	}
	jobs: {
		version: {
			if:        "github.ref_type == 'branch' && github.ref_name == github.event.repository.default_branch"
			"runs-on": "ubuntu-latest"
			outputs: version: "${{ steps.version.outputs.version }}"
			steps: [{
				uses: shared.#Actions.checkout.ref
				with: {
					"fetch-depth":         0
					"persist-credentials": false
				}
			}, {
				id: "version"
				env: BUMP: "${{ inputs.bump }}"
				run: """
					set -euo pipefail
					test "$(git rev-parse HEAD)" = "$GITHUB_SHA"
					version="$(git tag --list | python3 scripts/release-version.py "$BUMP")"
					echo "version=$version" >> "$GITHUB_OUTPUT"

					"""
			}]
		}
		package: {
			needs:             "version"
			"runs-on":         "${{ matrix.runner }}"
			"timeout-minutes": 30
			strategy: {
				"fail-fast": false
				matrix: include: [{
					runner:       "macos-15"
					architecture: "arm64"
					target:       "aarch64-apple-darwin"
				}, {
					runner:       "ubuntu-22.04"
					architecture: "x86_64"
					target:       "x86_64-unknown-linux-gnu"
				}]
			}
			env: {
				MISE_YES:                  "1"
				MISE_TRUSTED_CONFIG_PATHS: "${{ github.workspace }}"
				MISE_AUTO_INSTALL:         "false"
				MISE_EXEC_AUTO_INSTALL:    "false"
				VERSION:                   "${{ needs.version.outputs.version }}"
				ARCHITECTURE:              "${{ matrix.architecture }}"
				TARGET:                    "${{ matrix.target }}"
			}
			steps: [{
				uses: shared.#Actions.checkout.ref
				with: "persist-credentials": false
			}, {
				uses: shared.#Actions.mise.ref
				with: {
					version:      "2026.12.1"
					install_args: "zig"
				}
			}, {
				name:  "Build, test and package the native tools"
				shell: "bash"
				run: """
					set -euo pipefail
					test "$(git rev-parse HEAD)" = "$GITHUB_SHA"
					test "$(uname -m)" = "$ARCHITECTURE"
					(cd zig; mise exec -- zig build test; mise exec -- zig build -Drelease)
					name="cargo-slim-v$VERSION-$TARGET"
					stage="$(mktemp -d)"
					mkdir -p "$stage/$name/bin" dist
					for bin in cargo-slim cargo-slim-rustc cargo-slim-cc cargo-slim-store cargo-slim-bench; do
					  install -m 755 "zig/zig-out/bin/$bin" "$stage/$name/bin/$bin"
					done
					cp LICENSE README.md "$stage/$name/"
					tar -C "$stage" -czf "dist/$name.tar.gz" "$name"
					(cd dist; shasum -a 256 "$name.tar.gz" > "$name.tar.gz.sha256")

					"""
			}, {
				name:  "Verify actual extracted CLI and wrapper"
				shell: "bash"
				run: """
					set -euo pipefail
					name="cargo-slim-v$VERSION-$TARGET"
					(cd dist; shasum -a 256 -c "$name.tar.gz.sha256")
					work="$(mktemp -d)"
					tar -xzf "dist/$name.tar.gz" -C "$work"
					bin="$work/$name/bin"
					"$bin/cargo-slim" --help | grep -F 'usage: cargo-slim'
					"$bin/cargo-slim-store" --help | grep -F 'usage: cargo-slim-store'
					mkdir -p "$work/smoke/src"
					printf '[package]\\nname = "release-smoke"\\nversion = "0.1.0"\\nedition = "2021"\\n' > "$work/smoke/Cargo.toml"
					printf 'fn main() { println!("cargo-slim release smoke"); }\\n' > "$work/smoke/src/main.rs"
					cd "$work/smoke"
					env -u RUSTC_WRAPPER -u RUSTC_WORKSPACE_WRAPPER CARGO_NET_OFFLINE=true \\
					  "$bin/cargo-slim" --cache local --store "$work/store" -- build --offline
					test "$(./target/debug/release-smoke)" = 'cargo-slim release smoke'

					"""
			}, {
				uses: shared.#Actions.uploadArtifact.ref
				with: {
					name:                "cargo-slim-${{ matrix.target }}"
					path:                "dist/"
					"if-no-files-found": "error"
				}
			}]
		}
		verify: {
			needs:     ["version", "package"]
			"runs-on": "ubuntu-latest"
			env: VERSION: "${{ needs.version.outputs.version }}"
			steps: [{
				uses: shared.#Actions.downloadArtifact.ref
				with: {
					pattern:          "cargo-slim-*"
					"merge-multiple": true
					path:             "dist"
				}
			}, {
				run: """
					set -euo pipefail
					cd dist
					for target in aarch64-apple-darwin x86_64-unknown-linux-gnu; do
					  name="cargo-slim-v$VERSION-$target.tar.gz"
					  test -f "$name"
					  test "$(cat "$name.sha256")" = "$(sha256sum "$name")"
					done
					cat ./*.tar.gz.sha256 > SHA256SUMS
					test "$(wc -l < SHA256SUMS)" = 2
					sha256sum --check SHA256SUMS

					"""
			}, {
				uses: shared.#Actions.uploadArtifact.ref
				with: {
					name:                "cargo-slim-verified"
					path:                "dist/"
					"if-no-files-found": "error"
				}
			}]
		}
		publish: {
			if:        "inputs.publish"
			needs:     ["version", "verify"]
			"runs-on": "ubuntu-latest"
			permissions: contents: "write"
			env: {
				VERSION:        "${{ needs.version.outputs.version }}"
				DEFAULT_BRANCH: "${{ github.event.repository.default_branch }}"
				BUMP:           "${{ inputs.bump }}"
			}
			steps: [{
				uses: shared.#Actions.checkout.ref
				with: {
					"fetch-depth":         0
					"persist-credentials": false
				}
			}, {
				uses: shared.#Actions.downloadArtifact.ref
				with: {
					name: "cargo-slim-verified"
					path: "dist"
				}
			}, {
				env: GH_TOKEN: "${{ github.token }}"
				run: """
					set -euo pipefail
					test "$GITHUB_REF" = "refs/heads/$DEFAULT_BRANCH"
					test "$(git ls-remote origin "$GITHUB_REF" | cut -f1)" = "$GITHUB_SHA"
					git fetch --tags origin
					test "$(git tag --list | python3 scripts/release-version.py "$BUMP")" = "$VERSION"
					test -z "$(git ls-remote origin "refs/tags/v$VERSION")"
					(cd dist; sha256sum --check SHA256SUMS)
					gh release create "v$VERSION" --target "$GITHUB_SHA" --draft --generate-notes \\
					  dist/*.tar.gz dist/*.sha256 dist/SHA256SUMS
					gh release edit "v$VERSION" --draft=false
					test "$(gh api "repos/$GITHUB_REPOSITORY/commits/v$VERSION" --jq .sha)" = "$GITHUB_SHA"

					"""
			}]
		}
	}
}
