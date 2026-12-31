# Dependency gate

## What it does

Go and Maven are separate workflows. A Go repository calls `.github/workflows/dependency-gate-go.yml`. A Maven repository calls `.github/workflows/maven-dependency-gate.yml`.

The Go workflow has two checks. **Dependency gate** decides whether a Go dependency change exposes a new API break. **Consumers** decides whether that change breaks a reference consumer. Automerge waits for both because `platformAutomerge` is false; neither verdict waits for the other.

The Maven workflow has one check. It installs the pull request and runs `mvn verify` of the Maven reference consumers. A failed verify fails the check.

The Go adapters write `findings.v1` and know nothing about levels or baselines. The gate applies the policy: the built-in catalog, `defaults.json`, then the optional repository file.

A new fail fails the check. The checks are not required. A red gate stops Renovate automerge and does not stop a person with merge rights. On the Go workflow, `dry-run` does not change the verdict. The summary and the comment add a warning and show the same findings, and the check stays green.

## Files

```
dependency-gate/
├── ci.py                # workflow steps that are not a single command
├── findings.py          # findings.v1 writer the adapters share
├── library.py           # Go library adapter (family-split, apidiff)
├── policy.py            # detect, evaluate: levels, baseline, verdict, report
├── defaults.json        # families, Go consumer tests
├── schemas/             # config.v1, findings.v1, report.v1
└── DESIGN.md
```

Repository names and module directories are `.github/repos.json`. That Go list is the release list: the libraries and services of the Go bulk release. `defaults.json` adds `tests`. The Maven workflow reads `maven.services` from the same file. `maven.libs` is the Java monorepo for the LTS report; the gate does not build it.

Schemas and defaults are the files next to `policy.py`. A revision of qubership-core-infra fixes the gate, the defaults and the contracts together.

## CLI

```
python3 dependency-gate/policy.py detect   -repo <dir> -consumer-lists <repos.json>
python3 dependency-gate/policy.py evaluate -repo <dir> -findings <dir> -out <dir> -consumer-lists <repos.json>
```

| Exit | Meaning |
|---|---|
| 0 | pass, warn, or dry-run |
| 1 | a new fail |
| 2 | the gate itself failed (bad flags, broken infra defaults, a report that does not match the schema) |

The Go workflow calls this CLI. `detect` prints whether Go has something to check, the modules, and the effective configuration. `-base` is the revision to compare with HEAD (default `HEAD^1` on a pull request; empty checks every manifest). `-consumers true|false` overrides reference consumers. The Maven workflow does not call `detect` or `evaluate`.

`evaluate` reads `.github/dependency-gate.json` when the file exists (`-config-rev` for a git revision; pull requests use `HEAD^1`). Without findings it still validates that configuration. `-expect name=<job result>` names an adapter that must have reported; `skipped: reason` records why a skipped job ran nothing. `-label` adds a pull request label (`labels.levels`). `-defaults` replaces the built-in defaults. `-comment` writes the Dependency gate comment (`<!-- dependency-gate -->`). `-comment-note` writes the Consumers comment (`<!-- dependency-gate-consumers -->`). `-dry-run` skips the failure. `-gate` is the version written to the report.

The verdict is fail when a new finding is fail, warn when a finding is warn and none is a new fail, otherwise pass. `counts` of fail, warn and info count new findings only. An allowed finding does not count. `off` drops the finding. `info` does not change the verdict. `warn` leaves the check green.

In GitHub Actions the job summary and the annotations are written on every run. A new fail is an error annotation; any other warn with a line is a warning. `-comment false` leaves both and does not post the sticky comment.

## Configuration

The Go workflow reads this configuration. The Maven workflow does not read `.github/dependency-gate.json` or `defaults.json`.

The common case has no `.github/dependency-gate.json`. Callers change the defaults they actually change with workflow `with` inputs. Defaults apply when an input is omitted: reference consumers on, dry-run off.

The caller workflow's `with` is the override. GitHub reads that workflow file from the branch that runs, not from the base of the pull request. A pull request that edits the caller workflow changes `consumers` and `dry-run` for that run. Previously the repository file was the override and a pull request read it from the base. That base-branch read is not how these overrides work.

The repository file, when a repository has one, is still read from the base on a pull request (`HEAD^1` of the merge commit). A pull request cannot add an ignore rule or lower a check in that file. A file the schema rejects is `config-invalid`: the file is ignored, the infra defaults apply, and the check fails. A `mode` field is not configuration and is rejected the same way. An `exceptions` array is rejected the same way.

Ignore rules stay in that file. Modules, exclude, check levels, families and label levels stay there too: they are not a few defaults. The file is not required.

Merge: objects merge by key and the repository wins; `families` merge by `name`; ignore rules add up, and each rule keeps its source. `locked` and the consumer list belong to infra. The workflow input `consumers` replaces a `consumers` value in the file, including `false`. Modules are repository-relative directories without commas or `..`; when set, nothing else of Go is checked. The report's `scope` and the job summary show that on every run.

| Field | What it changes |
|---|---|
| `ecosystems.go.modules` | only these directories |
| `ecosystems.go.exclude` | RE2 regexes of module directories to skip |
| `checks.<id>` | `fail`, `warn`, `info` or `off`. A locked check cannot be lowered, and it takes no ignore rules and no label levels. The defaults lock nothing. |
| `checks.<id>.ignore` | a matched finding is allowed and does not count. Needs `reason`. A value is exact, `*`, or `/RE2/` with an optional `i` flag, on `package`, `version`, `symbol`, `vuln`, `license` or `path`. `version` needs `package` and defaults to `*`. |

A finding level is the catalog default, then `checks.<id>`, then `ecosystems.<eco>.checks.<id>`, then the highest `labels.levels` of the pull request. Labels are read from the event; a label change applies from the next push. `config-invalid` and `tool-error` take no ignore rules and no label levels. A repository may only raise them. Raising `tool-error` makes a `go-consumers` failure fail the check. A repository cannot make a failed adapter pass.

On a pull request a head finding whose key is also on the base is `preexisting` and at most `warn`. The key is `ecosystem|check|package|version|symbol`, without locations, so moving code does not make a finding new. A different version of the same break is new.

## Checks

These checks belong to the Go workflow. The Maven workflow fails when install or `mvn verify` fails.

| Id | Default | Catches |
|---|---|---|
| `apidiff-exposed` | go fail | an incompatible dependency API visible in the module's exported API |
| `family-split` | go fail | modules of one family on different versions |
| `consumer-build` | fail | a reference consumer no longer builds |
| `consumer-test` | fail | a test of a reference consumer fails |
| `consumer-test-flaky` | go info | a Go test failed and passed on a rerun. The Go release dry-run does not emit it. |
| `config-invalid` | fail | the repository file is invalid |
| `tool-error` | fail; warn for `go-consumers` | an adapter failed or broke the contract |

The contracts are `schemas/findings.v1.json` and `schemas/report.v1.json`. A file that does not match, or an expected adapter that wrote nothing, is a `tool-error` of that adapter. A skipped job is not an error.

## Enabling the checks

No `paths` filter in the caller: a workflow that never starts gives Renovate no check to wait for.

**Go.** Caller repository, `.github/workflows/dependency-gate.yml`:

```yaml
jobs:
  dependency-gate:
    uses: Netcracker/qubership-core-infra/.github/workflows/dependency-gate-go.yml@<sha> # vX.Y.Z
```

This call, with no `with`, runs both Go checks. Reference consumers are on. A new fail fails the check.

**Dependency gate.** Go API breaks.

| When | What runs |
|---|---|
| `pull_request`, and `go.mod` or `go.sum` changed | `family-split` and `apidiff-exposed`, head and its base |
| `push`, `workflow_dispatch`, repository has Go | the same checks. There is no base, so every finding is new. |

**Consumers.** `pull_request` only. When the repository is in the Go release list, the check runs `go-bulk-release-cli --dryRun` for that list. The changed repository is checked out from the pull request branch, the others from `main`. Prepare builds and tests the changed repository and the repositories that depend on it. A working `main` is the prerequisite: a prepare failure is new. Push and the GitHub release stay off.

A Go repository outside the release list still publishes **Consumers**, with the reason that it is not in that list.

A service that nothing consumes:

```yaml
jobs:
  dependency-gate:
    uses: Netcracker/qubership-core-infra/.github/workflows/dependency-gate-go.yml@<sha> # vX.Y.Z
    with:
      consumers: false
```

**Dependency gate** still runs. **Consumers** does not.

To see a fail without failing the check:

```yaml
    with:
      dry-run: true
```

| Input | Default | Effect |
|---|---|---|
| `comment` | `true` | two sticky comments, never on a fork. **Dependency gate** (`<!-- dependency-gate -->`) is created when the change brings a new warn or fail. A later run deletes the previous comment and posts a new one, so it sits at the end of the thread. A later run with no new warn or fail does that only when a comment already exists. **Consumers** (`<!-- dependency-gate-consumers -->`) is its own comment: the fail fact and a link to the run. A later fail deletes the previous comment and posts a new one. A later run whose verdict is not fail deletes it. `false` leaves the job summary and the annotations. |
| `consumers` | `true` | `false` turns the Consumers check off. The list itself stays in `.github/repos.json`. |
| `dry-run` | `false` | a new fail does not fail the check. The summary and the comment add `Warning: dry run. The check stays green.` and show the same findings. |
| secret `MAVEN_TOKEN` | the workflow token | read-only token (`read:packages`) when the workflow token cannot read the release-cli package. |

**Maven.** Caller repository:

```yaml
jobs:
  maven-dependency-gate:
    uses: Netcracker/qubership-core-infra/.github/workflows/maven-dependency-gate.yml@<sha> # vX.Y.Z
    secrets:
      MAVEN_TOKEN: ${{ secrets.MAVEN_TOKEN }}
```

On a pull request, when `pom.xml` or `.mvn/` differs from `HEAD^1`, the workflow installs the library as `X.Y.Z-<branch>-SNAPSHOT` and runs `mvn verify -DskipITs` of `qubership-core-config-server` and `qubership-core-core-operator`. A consumer that does not reference this build is skipped. There is no base build: a failure is new. `consumers: false`, a non-pull-request event, or an unchanged pom finishes the check green. The workflow reads `maven.services` from `.github/repos.json`.

| Input | Default | Effect |
|---|---|---|
| `consumers` | `true` | `false` finishes the check green without building the consumers |
| `java-version` | `"21"` | JDK for the library build and the consumer builds |
| `maven-username` | the actor | GitHub Packages user of `MAVEN_TOKEN` |
| secret `MAVEN_TOKEN` | the workflow token | read-only token (`read:packages`) when the workflow token cannot read a package |

## Workflow

`.github/workflows/dependency-gate-go.yml` checks the caller out and calls actions. Go consumers are the release prepare of `go-bulk-release-cli --dryRun`. `dependency-gate/ci.py` holds the other steps that decide something: the snapshot suffix, the Go release repository list, the Maven service list, the findings file a crashed job still has to leave, and the calls to `policy.py`. `dependency-gate/library.py` is the Go library adapter: it runs `go` and `apidiff` and writes findings. `dependency-gate/findings.py` is how the adapters write findings.v1. `dependency-gate/policy.py` decides the level.

`.github/workflows/maven-dependency-gate.yml` reads `maven.services` from `.github/repos.json`, installs the snapshot with `ci.py maven-install`, and lets a non-zero `mvn verify` fail the consumer job. `.github/actions/use-java-libs` points the consumer at that snapshot.

`permissions` in the caller are the ceiling. The Go workflow narrows them per job: `contents: read` everywhere, `packages: read` for the release-cli download, `pull-requests: write` only for the comment. The Maven workflow uses `contents: read` and `packages: read`.
