# Go dependency check

Go library adapter of the dependency gate (job `go-library` of
[`.github/workflows/dependency-gate-go.yml`](../../workflows/dependency-gate-go.yml)). It only finds problems and writes
findings.v1 files; levels, ignore rules, the baseline and the report belong to the gate
([`dependency-gate`](../../../dependency-gate/DESIGN.md)). Module families come
from the gate configuration (`families` with `ecosystem: go` in the infra defaults). The gate is not a required check: a new fail stops
the Renovate automerge, and a person with merge rights can merge with a red gate.

## go-library (`dependency-gate/library.py`)

`library.py` reads `CONFIG`, `MODULES`, `REPO_DIR`, `BASE_REF`, `HEAD_REF` and `OUT_DIR`.
In CI `head` is the PR merge commit and `base` its first parent, so a stale PR is checked as it would be merged.
A module whose go.mod/go.sum did not change is skipped. Without a base (push, manual run) only the checks of one
revision run.

| Check | What it finds | Revisions |
|---|---|---|
| `family-split` | modules of a family (bun, otel v1, k8s.io staging, testcontainers) on different versions, indirect ones included | both |
| `apidiff-exposed` | apidiff of a dependency package the module imports (tests included) when that package's types appear in the module's exported API (`go doc -all`): one finding per changed top-level symbol our code references as `pkg.Symbol`, one (`pkg.*`) for the rest; a package apidiff cannot compare is a finding too (the change is unknown). A break that stays inside the module is not reported | head |

The gate marks a head finding whose key is also on base as already on the base branch (`preexisting`), so a split
or an exposed break that was already on the base branch does not block the change.

Go reference consumers are the repositories in the Go release list (`.github/repos.json`). The Consumers check runs
`go-bulk-release-cli --dryRun` for that list: the pull request branch of the changed repository, `main` of the others.
Prepare builds and tests the changed repository and the repositories that depend on it. Push and the GitHub release stay off.

## Run locally

```bash
CONFIG=$(python3 dependency-gate/policy.py detect -repo <lib> | jq -c .config) \
MODULES='["."]' REPO_DIR=<lib> BASE_REF=origin/main HEAD_REF=origin/renovate-main/go-minor OUT_DIR=/tmp/findings \
python3 dependency-gate/library.py
python3 dependency-gate/policy.py evaluate -repo <lib> -findings /tmp/findings
```

Needs `go` and `apidiff` in `$(go env GOPATH)/bin` (versions: see `action.yml`). `APIDIFF` overrides the apidiff binary. The example uses `jq` only to take `.config` from `detect`.
