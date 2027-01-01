// The CI workflow of cargo-slim. .github/workflows/ci.yml is generated from this file by
// `bash ci/cue/gen.sh`; never edit the YAML by hand. `gen.sh check` (also run by the ci-config job)
// fails when it is stale.
//
// Order: the checks, then the Linux tests, then macOS. A failed job stops the rest. A pull request
// starts CI once, when it is opened or marked ready for review; drafts and later pushes start
// nothing. Comment "/ci" or "run ci" on the pull request to run it for the last commit. GitHub does
// not count such a run on the pull request, so manual-result copies its result to the commit.
// Checks only: nothing here publishes, deploys or needs a secret. Free GitHub-hosted runners.
package ci

import (
	"list"
	"strings"

	"github.com/pyrlyn/ci/pipeline"
	shared "github.com/pyrlyn/ci/steps"
)

_miseVersion:  "2026.12.1"
_cacheVersion: "v1"

_setup: {
	#tools: [string, ...string]
	steps: [
		{
			name: "Check out the proposed commit"
			uses: shared.#Actions.checkout.ref
			with: {
				ref:                   "${{ github.event.pull_request.head.sha || github.sha }}"
				"persist-credentials": false
			}
		},
		{
			name: "Install mise \(_miseVersion) and \(strings.Join(#tools, ", "))"
			uses: shared.#Actions.mise.ref
			with: {
				version:          _miseVersion
				install_args:     strings.Join(#tools, " ")
				cache_key_prefix: "mise-\(_cacheVersion)"
				cache_save_post:  true
			}
		},
	]
}

_pythonTests: {
	#os:               string
	name:              "python-tests (\(#os))"
	"runs-on":         #os
	"timeout-minutes": 30
	permissions:       pipeline.#StopPermissions
	steps: list.Concat([(_setup & {#tools: ["python"]}).steps, [
		{
			name: "Run the unit tests"
			"if": "${{ \(_hasTests) }}"
			run:  "mise exec -- python3 -m unittest discover -s tests -v"
		},
		pipeline.#StopRun & {name: "Stop the run"},
	]])
}
_zig: {
	#os:               string
	name:              "zig (\(#os))"
	"runs-on":         #os
	"timeout-minutes": 30
	permissions:       pipeline.#StopPermissions
	// The Zig port arrives on a later branch of the stack; the steps are skipped until zig/ exists.
	steps: list.Concat([(_setup & {#tools: ["zig", "python"]}).steps, [
		{
			name: "Build the Zig port"
			"if": "${{ \(_hasZig) }}"
			run:  "cd zig && mise exec -- zig build"
		},
		{
			name: "Run the Zig tests"
			"if": "${{ \(_hasZig) }}"
			run:  "cd zig && mise exec -- zig build test"
		},
		// The python-tests jobs run the same suite against scripts/slim_store.py.
		{
			name: "Run the store tool tests against cargo-slim-store"
			"if": "${{ \(_hasZig) && \(_hasTests) }}"
			env: CARGO_SLIM_TEST_STORE_TOOL: "${{ github.workspace }}/zig/zig-out/bin/cargo-slim-store"
			run: "mise exec -- python3 -m unittest -v tests.test_slim_store"
		},
		pipeline.#StopRun & {name: "Stop the run"},
	]])
}

// The suites that build with an unpatched Cargo and the cache, in Python and in Zig. The hosted runner
// has rustup; the toolchains are pinned here because the tests build outside the repository.
_stockCargo: {
	#os:               string
	name:              "stock-cargo (\(#os))"
	"runs-on":         #os
	"timeout-minutes": 30
	permissions:       pipeline.#StopPermissions
	env: {
		CARGO_SLIM_RUN_STOCK_TEST:     "1"
		CARGO_SLIM_TEST_TOOLCHAIN:     "1.99.1"
		CARGO_SLIM_TEST_OLD_TOOLCHAIN: "1.99.0"
		CARGO_SLIM_TEST_TARGET:        "wasm32-unknown-unknown"
		CARGO_SLIM_ZIG_BIN:            "zig/zig-out/bin"
	}
	steps: list.Concat([(_setup & {#tools: ["python", "zig"]}).steps, [
		{
			name: "Install the Rust toolchains"
			run: """
				rustup toolchain install "$CARGO_SLIM_TEST_TOOLCHAIN" --profile minimal --target "$CARGO_SLIM_TEST_TARGET"
				rustup toolchain install "$CARGO_SLIM_TEST_OLD_TOOLCHAIN" --profile minimal
				"""
		},
		{
			name: "Build the Zig port"
			run:  "cd zig && mise exec -- zig build -Drelease"
		},
		{
			name: "Test the Python wrapper, and both wrappers on one store"
			run:  "mise exec -- python3 -m unittest -v tests.test_slim_cache_stock tests.test_zig_port"
		},
		{
			name: "Test the native wrapper"
			env: CARGO_SLIM_TEST_CLI: "${{ github.workspace }}/zig/zig-out/bin/cargo-slim"
			run: "mise exec -- python3 -m unittest -v tests.test_slim_cache_stock tests.test_relocate"
		},
		pipeline.#StopRun & {name: "Stop the run"},
	]])
}

_hasTests: "hashFiles('tests/**/*.py') != ''"
_hasZig:   "hashFiles('zig/build.zig') != ''"

workflows: ci: {
	name: "ci"
	// Never "push" and never "pull_request_target": checks run on pull requests into any base
	// branch (so stacked PRs are checked too) and on demand.
	on: {
		workflow_dispatch: {}
		pull_request: types: pipeline.#PullRequestTypes
	}
	permissions: contents: "read"
	concurrency: pipeline.#Concurrency
	env: {
		MISE_YES:                   "1"
		MISE_TRUSTED_CONFIG_PATHS:  "${{ github.workspace }}"
		MISE_AUTO_INSTALL:          "false"
		MISE_EXEC_AUTO_INSTALL:     "false"
		MISE_TASK_RUN_AUTO_INSTALL: "false"
	}
	jobs: {
		"ci-config": pipeline.#Generated & {#stopRun: true, name: "ci-config"}
		"python-syntax": {
			name:              "python-syntax"
			"if":              pipeline.#NotDraft
			"runs-on":         "ubuntu-latest"
			"timeout-minutes": 10
			permissions:       pipeline.#StopPermissions
			steps: list.Concat([(_setup & {#tools: ["python"]}).steps, [
				{
					name: "Syntax-check the Python scripts"
					run:  "mise exec -- python3 -m compileall -q scripts"
				},
				pipeline.#StopRun & {name: "Stop the run"},
			]])
		}
		"python-tests-linux": _pythonTests & {#os: "ubuntu-latest", needs: _checks}
		"zig-linux":          _zig & {#os: "ubuntu-latest", needs: _checks}
		"stock-cargo-linux":  _stockCargo & {#os: "ubuntu-latest", needs: _checks}
		"python-tests-macos": _pythonTests & {#os: "macos-latest", needs: _linux}
		"zig-macos":          _zig & {#os: "macos-latest", needs: _linux}
		"manual-result":      pipeline.#ManualResult & {needs: list.Concat([_checks, _linux, _macos])}
	}
}

_checks: ["ci-config", "python-syntax"]
_linux:  ["python-tests-linux", "zig-linux", "stock-cargo-linux"]
_macos:  ["python-tests-macos", "zig-macos"]
