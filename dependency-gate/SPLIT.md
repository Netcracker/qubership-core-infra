# Split the dependency gate

The gate on this branch is one workflow, a Go policy binary, and four Python scripts. Go and Maven
share that workflow, `consumers.py`, and `ci.py`. Replace it with two workflows that share
`.github/repos.json` and nothing else.

A Go repository calls the Go workflow. A Java repository calls the Maven workflow. Renovate waits
for the check that the branch actually runs. The four Python files of the gate are deleted.
`.github/scripts/java-libs-versions.py` stays on the Maven side.

## Go

`.github/workflows/dependency-gate-go.yml` checks out the repository, installs Go `1.27.3` with
`GOTOOLCHAIN=local`, and runs one binary, `dependency-gate`.

The binary keeps the Go behavior of the current scripts:

- It finds modules the way `goModules` in `detect.go` does, and runs only when `go.mod` or `go.sum`
  differs from `HEAD^1`.
- It reports `family-split` for the families in `defaults.json`: bun, otel, k8s.io, testcontainers.
- It reports `apidiff-exposed` with the `apidiff` pin in `.github/actions/go-dep-check/action.yml`,
  `golang.org/x/exp/cmd/apidiff@v0.0.0-20260908205506-85c1c2202aba`.
- It plans consumers from the `go` key of `.github/repos.json` and the `extra` test-app modules in
  `defaults.json`.
- For each consumer it builds and vets base and head. When that consumer has tests, it runs
  `gotest.tools/gotestsum@v1.13.0` with `--rerun-fails=2`.
- A finding whose key `ecosystem|check|package|version|symbol` is already on the base is a warning.
  A new failure exits 1.
- `-dry-run` exits 0. The log still records the failure.

Workflow inputs are `consumers` (default true) and `dry-run` (default false). `consumers: false`
skips the consumer matrix.

Each consumer is another repository, so the workflow keeps a matrix and checks out one consumer
per cell. The cell runs `dependency-gate` for that module. The cell exit code is the result.
There is no findings upload, no `evaluate` job, and no pull request comment. A flake that passes
on rerun does not fail the cell. A crash fails the cell.

Two jobs always report a result, including when there is nothing to do. `go` runs the library
checks, or finishes green when `go.mod` and `go.sum` are unchanged. `consumers` runs the matrix,
or finishes green with the skip reason when the plan is empty or `consumers` is false. A red cell
fails `consumers`.

## Maven

`.github/workflows/maven-dependency-gate.yml` does not build `dependency-gate` and does not read
`defaults.json`. It detects pom changes with `git diff` against `HEAD^1` and reads
`maven.services` from `.github/repos.json` itself.

The workflow always starts, so Renovate has a check to wait for. It finishes green when
`consumers` is false, or when no `pom.xml` or `.mvn/` path differs from `HEAD^1`.

Otherwise it does what `ci.py` `maven-install` does now. It rewrites `X.Y.Z-SNAPSHOT` with the
suffix rules of `branch_suffix` in `ci.py` (`github.head_ref`, cut at 50 characters) and runs
`mvn -B -ntp -DskipTests install` into a local repository. Nothing is published. The tarball
keeps directories that contain `maven-metadata-local.xml`.

The matrix is the two services in `maven.services`:

- `Netcracker/qubership-core-core-operator`
- `Netcracker/qubership-core-config-server`

`maven.libs` (`Netcracker/qubership-core-java-libs`) is not a cell. The caller checkout is the
library under test.

Each cell checks out the consumer and runs `.github/actions/use-java-libs` with the tarball,
`poms: all`, and `strict: true`. That action calls `.github/scripts/java-libs-versions.py`.
`matched: false` skips the cell. Otherwise the cell runs `mvn -B -ntp verify -DskipITs`. A
non-zero exit fails the check. There is no base build, so a failure is new.

Inputs are `java-version` (default `"21"`), `maven-username` (empty means `github.actor`), and
`consumers` (default true). Secret `MAVEN_TOKEN` is optional and empty means `github.token`.
`.github/actions/maven-settings` stays. Job permissions are `contents: read` and `packages: read`.

The workflow has one job that always finishes, `maven`. It fails when install or any consumer
verify fails, and finishes green when the matrix is skipped.

## Files

Delete these. The combined workflow goes away. Callers on this branch are not on `main` yet.

- `dependency-gate/library.py`, `consumers.py`, `findings.py`, `ci.py`
- `dependency-gate/DESIGN.md`
- `dependency-gate/internal/render/`
- `dependency-gate/schemas/`
- `dependency-gate/internal/gate/testdata/repo/.github/dependency-gate.json`
- `.github/workflows/dependency-gate.yml`
- `.github/actions/go-dep-check/`
- `.github/actions/maven-consumer/` (its only step is `consumers.py check maven`)
- `.github/actions/gate-ci/` (`maven-plan`, `maven-install`, `adapter-error`)
- `.github/actions/dependency-gate/` (the wrapper around `detect` and `evaluate`)

The repository file and the policy around it go with the schemas: exceptions, label levels, locked
checks, ignore rules, and levels `off` and `info`. No caller has `.github/dependency-gate.json`.
The only copy is the testdata fixture above.

Move into the `dependency-gate` binary:

- `library.py` `library` (family-split and apidiff-exposed)
- `consumers.py` `plan_go` and `check_go`
- the Go half of `detect.go`

`detect.go` stops parsing `pom.xml` (`mavenRoots`, `pomModules`, and the `encoding/xml` import).
`catalog.go` and `consumers.go` stop mentioning Maven. The binary reads the `go` key of
`repos.json` only.

Keep, for Maven:

- `.github/scripts/java-libs-versions.py`
- `.github/actions/use-java-libs/`
- `.github/actions/maven-settings/`
- `.github/repos.json`, both the `go` key and the `maven` key

`dependency-gate/defaults.json` keeps Go families and Go consumers. Delete its `consumers.maven`
key. The Maven workflow does not read this file.

## Tests

Point these at the binary and keep them. They are the base comparison and the exit code:

- `TestBaseline` and `TestVerdictFailsTheCheck` in `dependency-gate/internal/gate/gate_test.go`
- `TestEvaluateLocal` in `dependency-gate/main_test.go`, without the `summary.md` and `comment.md`
  assertions

Delete these with the policy and the comment renderer:

- `TestFixturePolicy`, `TestLabelLevels`, `TestLockedCheck`, `TestExceptionsAreRejected`,
  `TestInfraExceptionsAreRejected`, `TestEcosystemLevels`, `TestEvaluatePullRequest`,
  `TestEvaluateComment`, `TestEvaluateLabelLevels`
- `dependency-gate/internal/render/render_test.go`

Port these off the Python scripts onto the binary:

- `TestFindingsScript`, `TestNewVetScript`, `TestPlanConsumers`, `TestConsumerCheckScript`,
  `TestValue`, `TestSub`, `TestFlaky` in `dependency-gate/main_test.go`

Maven cases leave with the pom parser: the `pom.xml` rows of `TestDetectEcosystems`, the
`maven-roots` assertion in `TestDetect`, the Maven count in `TestConsumerLists`, and
`TestAdapterOfSeveralEcosystems`. The Maven workflow has no Go test. A non-zero `mvn verify`
fails its job.

## Order

1. Add the two workflows and delete `.github/workflows/dependency-gate.yml`.
2. Move the Go commands into the binary and delete the four Python files.
3. Delete the policy, `internal/render`, `DESIGN.md`, and the actions in the delete list.

## Left alone

Renovate (`.github/config/renovate.yml` and `.github/workflows/renovate.yml`), `pr-report.py`, and
`lts-versions.py`.
