// GitHub Actions workflow for cargo-slim CI.
// .github/workflows/ci.yml is generated from this file by ci/generate.py; never edit the YAML by
// hand. "python3 ci/generate.py --check" (also run by the ci-config job) fails when it is stale.
// Checks only: nothing here publishes, deploys or needs a secret. Free GitHub-hosted runners.
package ci

import (
	"list"
	"strings"
)

_miseVersion:  "2026.12.1"
_cacheVersion: "v1"

// Third-party actions pinned to a commit SHA (same pins as the other pyrlyn repositories).
_actions: {
	checkout: {repo: "actions/checkout", version: "v7.0.1", sha: "3d3c42e5aac5ba805825da76410c181273ba90b1"}
	mise:     {repo: "jdx/mise-action", version: "v5.5.0", sha: "7e2b3c3d1450331892809a84e22e30e3f52c1e92"}
}
_uses: {for k, a in _actions {(k): "\(a.repo)@\(a.sha)"}}

#Runner: "ubuntu-latest" | "macos-latest"
#Uses:   =~"^[A-Za-z0-9._-]+/[A-Za-z0-9._-]+(/[A-Za-z0-9._/-]+)?@[0-9a-f]{40}$"
#Step: {
	name:  string
	uses?: #Uses
	with?: [string]: string | bool | number
	run?:  string
	"if"?: string
	if (uses != _|_) {run?: _|_}
	if (run != _|_) {uses?: _|_}
}
#Job: {
	name:              string
	"runs-on":         #Runner | "${{ matrix.os }}"
	"timeout-minutes": int & >=1 & <=60
	strategy?: {
		"fail-fast": bool
		matrix: os: [#Runner, ...#Runner]
	}
	steps: [#Step, ...#Step]
}
#Workflow: {
	name: string
	// Never "push" and never "pull_request_target": checks run on pull requests into any base
	// branch (so stacked PRs are checked too) and on demand.
	on: {
		workflow_dispatch: {}
		pull_request:      {}
	}
	permissions: {contents: "read"}
	concurrency: {group: string, "cancel-in-progress": bool}
	env: [string]:  string
	jobs: [string]: #Job
}

_setup: {
	#tools: [string, ...string]
	steps: [#Step, ...#Step] & [
		{
			name: "Check out the proposed commit"
			uses: _uses.checkout
			with: {
				ref:                   "${{ github.event.pull_request.head.sha || github.sha }}"
				"persist-credentials": false
			}
		},
		{
			name: "Install mise \(_miseVersion) and \(strings.Join(#tools, ", "))"
			uses: _uses.mise
			with: {
				version:          _miseVersion
				install_args:     strings.Join(#tools, " ")
				cache_key_prefix: "mise-\(_cacheVersion)"
				cache_save_post:  true
			}
		},
	]
}

_hasTests: "hashFiles('tests/**/*.py') != ''"
_hasZig:   "hashFiles('zig/build.zig') != ''"

workflow: #Workflow & {
	name: "ci"
	concurrency: {
		group:                "ci-${{ github.event.pull_request.number || github.ref }}"
		"cancel-in-progress": true
	}
	env: {
		MISE_YES:                   "1"
		MISE_TRUSTED_CONFIG_PATHS:  "${{ github.workspace }}"
		MISE_AUTO_INSTALL:          "false"
		MISE_EXEC_AUTO_INSTALL:     "false"
		MISE_TASK_RUN_AUTO_INSTALL: "false"
	}
	jobs: {
		"ci-config": {
			name:              "ci-config"
			"runs-on":         "ubuntu-latest"
			"timeout-minutes": 10
			steps: list.Concat([(_setup & {#tools: ["cue", "python"]}).steps, [
				{
					name: "Check that the generated workflow is current"
					run:  "mise exec -- python3 ci/generate.py --check"
				},
			]])
		}
		"python-tests": {
			name:              "python-tests (${{ matrix.os }})"
			"runs-on":         "${{ matrix.os }}"
			"timeout-minutes": 30
			strategy: {
				"fail-fast": false
				matrix: os: ["ubuntu-latest", "macos-latest"]
			}
			steps: list.Concat([(_setup & {#tools: ["python"]}).steps, [
				{
					name: "Syntax-check the Python scripts"
					run:  "mise exec -- python3 -m compileall -q scripts"
				},
				{
					name: "Run the unit tests"
					"if": "${{ \(_hasTests) }}"
					run:  "mise exec -- python3 -m unittest discover -s tests -v"
				},
			]])
		}
		"zig": {
			name:              "zig (${{ matrix.os }})"
			"runs-on":         "${{ matrix.os }}"
			"timeout-minutes": 30
			strategy: {
				"fail-fast": false
				matrix: os: ["ubuntu-latest", "macos-latest"]
			}
			// The Zig port arrives on a later branch of the stack; the steps are skipped until zig/ exists.
			steps: list.Concat([(_setup & {#tools: ["zig"]}).steps, [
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
			]])
		}
	}
}
