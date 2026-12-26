// GitHub Actions workflows for cargo-slim CI.
// .github/workflows/ci.yml and ci-command.yml are generated from this file by ci/generate.py; never
// edit the YAML by hand. "python3 ci/generate.py --check" (also run by the ci-config job) fails
// when it is stale.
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
)

_miseVersion:  "2026.12.1"
_cacheVersion: "v1"

// Third-party actions pinned to a commit SHA (same pins as the other pyrlyn repositories).
_actions: {
	checkout: {repo: "actions/checkout", version: "v7.0.1", sha: "3d3c42e5aac5ba805825da76410c181273ba90b1"}
	mise:     {repo: "jdx/mise-action", version: "v5.5.0", sha: "7e2b3c3d1450331892809a84e22e30e3f52c1e92"}
}
_uses: {for k, a in _actions {(k): "\(a.repo)@\(a.sha)"}}

// Shared CI parts of https://github.com/pyrlyn/ci.
_ciRef: "6ef9d2e4bb1b1e1bcd3b33fad962d0de7e29d106"
_ci: {
	stopRun: "pyrlyn/ci/.github/actions/stop-run@\(_ciRef)"
	command: "pyrlyn/ci/.github/workflows/ci-command.yml@\(_ciRef)"
	report:  "pyrlyn/ci/.github/workflows/ci-report.yml@\(_ciRef)"
}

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
	"if"?:             string
	needs?:            [string, ...string]
	"runs-on":         #Runner
	"timeout-minutes": int & >=1 & <=60
	// actions: write lets a failed job stop the run.
	permissions?: {contents: "read", actions: "write"}
	steps:        [#Step, ...#Step]
}

// A job that calls a shared workflow.
#CallJob: {
	name?:  string
	"if"?:  string
	needs?: [string, ...string]
	permissions: [string]: "read" | "write"
	uses: #Uses
	with?: [string]: string
}
#Workflow: {
	name: string
	// Never "push" and never "pull_request_target": checks run on pull requests into any base
	// branch (so stacked PRs are checked too) and on demand.
	on: {
		workflow_dispatch: {}
		pull_request: types: ["opened", "reopened", "ready_for_review"]
	}
	permissions: {contents: "read"}
	concurrency: {group: string, "cancel-in-progress": bool}
	env: [string]:  string
	jobs: [string]: #Job | #CallJob
}

// The comment command. The shared workflow checks the author's access and never runs code of the
// pull request.
#CommandWorkflow: {
	name: string
	on: issue_comment: types: ["created"]
	permissions: {}
	concurrency: {group: string, "cancel-in-progress": bool}
	jobs: [string]: #CallJob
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

// For a job that has others beside it: its failure stops them too.
_stopPermissions: {contents: "read", actions: "write"}
_stop: {
	name: "Stop the run"
	"if": "failure()"
	uses: _ci.stopRun
}
_notDraft: "github.event_name != 'pull_request' || !github.event.pull_request.draft"

_pythonTests: {
	#os:               #Runner
	name:              "python-tests (\(#os))"
	"runs-on":         #os
	"timeout-minutes": 30
	permissions:       _stopPermissions
	steps: list.Concat([(_setup & {#tools: ["python"]}).steps, [
		{
			name: "Run the unit tests"
			"if": "${{ \(_hasTests) }}"
			run:  "mise exec -- python3 -m unittest discover -s tests -v"
		},
		_stop,
	]])
}
_zig: {
	#os:               #Runner
	name:              "zig (\(#os))"
	"runs-on":         #os
	"timeout-minutes": 30
	permissions:       _stopPermissions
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
		_stop,
	]])
}

_hasTests: "hashFiles('tests/**/*.py') != ''"
_hasZig:   "hashFiles('zig/build.zig') != ''"

workflow: #Workflow & {
	name: "ci"
	concurrency: {
		// A pull request and the manual runs on its branch share a group: a new run replaces the old one.
		group:                "ci-${{ github.event.pull_request.head.label || format('{0}:{1}', github.repository_owner, github.ref_name) }}"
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
			"if":              _notDraft
			"runs-on":         "ubuntu-latest"
			"timeout-minutes": 10
			permissions:       _stopPermissions
			steps: list.Concat([(_setup & {#tools: ["cue", "python"]}).steps, [
				{
					name: "Check that the generated workflow is current"
					run:  "mise exec -- python3 ci/generate.py --check"
				},
				_stop,
			]])
		}
		"python-syntax": {
			name:              "python-syntax"
			"if":              _notDraft
			"runs-on":         "ubuntu-latest"
			"timeout-minutes": 10
			permissions:       _stopPermissions
			steps: list.Concat([(_setup & {#tools: ["python"]}).steps, [
				{
					name: "Syntax-check the Python scripts"
					run:  "mise exec -- python3 -m compileall -q scripts"
				},
				_stop,
			]])
		}
		"python-tests-linux": _pythonTests & {#os: "ubuntu-latest", needs: _checks}
		"zig-linux":          _zig & {#os: "ubuntu-latest", needs: _checks}
		"python-tests-macos": _pythonTests & {#os: "macos-latest", needs: _linux}
		"zig-macos":          _zig & {#os: "macos-latest", needs: _linux}
		"manual-result": {
			name:  "manual result"
			needs: list.Concat([_checks, _linux, _macos])
			"if":  "always() && github.event_name == 'workflow_dispatch'"
			permissions: statuses: "write"
			uses: _ci.report
			with: needs: "${{ toJSON(needs) }}"
		}
	}
}

_checks: ["ci-config", "python-syntax"]
_linux:  ["python-tests-linux", "zig-linux"]
_macos:  ["python-tests-macos", "zig-macos"]

command: #CommandWorkflow & {
	name: "CI command"
	concurrency: {
		// One group per comment, so that a later comment never drops the command.
		group:                "ci-command-${{ github.event.comment.id }}"
		"cancel-in-progress": true
	}
	jobs: command: {
		permissions: {
			actions:         "write"
			contents:        "read"
			"pull-requests": "write"
			statuses:        "write"
		}
		uses: _ci.command
	}
}
