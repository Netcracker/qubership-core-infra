# LTS versions report: functional design

The LTS versions report is an HTML page that shows, for every library and service in its list files, the latest version
released from each `lts/*` branch and the version on `main`. Each column also has a text file with the same versions in
a form that a build or a release process can consume.

This document describes what the report contains and how to use it. How the script collects the data is described in
[the detailed design](detailed-design.md).

## Where to find the report

The report is published at [netcracker.github.io/qubership-core-infra/lts-versions][report], from the `lts-versions/`
directory of the `gh-pages` branch. The "LTS Versions Report" workflow of this repository regenerates it every night at
03:00 UTC, and it can also be started manually. Each run replaces the whole directory, so it holds only the page and
the export files of the latest run. The page header shows when the report was generated, as
`Generated: YYYY-MM-DD HH:MM UTC`.

[report]: https://netcracker.github.io/qubership-core-infra/lts-versions/

## Repositories in the report

The report covers four groups of repositories. Each group has its own list file in `configs/` and its own tab in
the report.

| Tab           | List file                 | Contents                     |
|---------------|---------------------------|------------------------------|
| Java Libs     | `java-libs-repos.txt`     | Maven library repositories   |
| Java Services | `java-services-repos.txt` | Maven service repositories   |
| Go Libs       | `go-libs-repos.txt`       | Go library repositories      |
| Go Services   | `go-services-repos.txt`   | Go service repositories      |

All list files share one format: one `Netcracker/<repository>` per line. Blank lines and lines that start with `#` are
ignored.

```text
# Go libraries
Netcracker/qubership-core-lib-go
Netcracker/qubership-core-lib-go-rest-utils
```

To add a repository to the report, append its line to the list file of the matching group. Java service repositories
and Go repositories appear in the order of the list file.

## Report layout

Each group with data gets a tab. A group that produced no data has no tab, and a report with a single tab shows no tab
bar. When data could not be collected, an Errors tab follows the others (see [Failures](#failures)).

Every tab has the same columns:

- the module (Java) or the repository (Go);
- the artifact as `groupId:artifactId` (Java) or the module path (Go);
- one column per `lts/*` branch, sorted as text, so `lts/25.10` comes before `lts/25.3`;
- a `main` column.

The set of LTS columns is the union across all repositories of the tab. A Java tab shows every `lts/*` branch that
exists in at least one of its repositories. A Go tab shows a branch when at least one of its modules has a release tag
on that branch; a `not published yet` cell alone does not add a column. A cell shows `—` when the repository has no
such branch, the Java artifact has no `pom.xml` on the branch, the branch does not declare that Go module path, or no
version could be determined on it. A Go module
path ending in `/vN` shows `not published yet` instead when it has no `vN.*` tag, as described under [Go](#go).

## What a version means

### Java

A Java tab has one row per Maven artifact found on any branch, grouped by module. A version belongs to the module: a
cell shows the module's version on that branch when the artifact has a `pom.xml` on the branch, and `—` otherwise.

- **LTS column.** The latest version released from that branch. An LTS branch always carries the next patch version in
  development, `X.Y.N-SNAPSHOT`, so the report shows `X.Y.(N-1)`: for `25.3.4-SNAPSHOT` on `lts/25.3`, it shows
  `25.3.3`. The version is derived from the branch and is not checked against published artifacts or tags. A branch
  whose version does not contain `-SNAPSHOT` shows `—`.
- **`main` column.** The `-SNAPSHOT` version on the `main` branch exactly as it stands, for example `26.1.0-SNAPSHOT`.
  Java repositories are always read from `main`, and a repository without it shows `—`.

The script decides what a module is from the layout of each repository on each branch, whichever list file names
it:

- **Repository of independently versioned libraries.** When the `pom.xml` of a top-level subdirectory declares its own
  version, every top-level subdirectory with a `pom.xml` is a separate module with its own version. Its artifacts are
  all the `pom.xml` files inside that subdirectory. `qubership-core-java-libs` has this layout.
- **Single-product repository.** Otherwise the whole repository is one module, named after the repository. The version
  comes from the root `pom.xml`, and the artifacts come from the root `pom.xml` and the `pom.xml` files one directory
  below it.

### Go

A Go tab has one row per Go module path, grouped by repository. A repository with several `go.mod` files shows one row
per module.

- **LTS column.** The highest tag reachable from that branch whose name is `v` followed by a digit. For a module path
  that ends in `/vN` with `N` of 2 or more, only tags `vN.*` count.
- **`main` column.** The same tag for `main`, or for `master` where the repository has no `main`. This is the latest
  tag, not a development version.

Tags are compared in git version order, in which a pre-release sorts above its release: `v1.2.0-rc1` is higher than
`v1.2.0`. A pre-release tag can therefore appear in a cell.

Each column takes its modules and their paths from the `go.mod` files of its own branch. When a module path differs
between branches, for example after a move from `.../v2` to `.../v3` on `main`, each path gets its own row, and a
cell of a branch that does not declare that path shows `—`. For a module in a subdirectory, the report uses tags of
the form `<subdirectory>/vX.Y.Z` and shows them as `vX.Y.Z`.

When a branch declares a module path ending in `/vN` but has no `vN.*` tag, the cell shows `not published yet`. This
happens after a major version bump, for example `.../v3` on `main` before `v3.0.0` is tagged. A module path without a
`/vN` suffix accepts tags of any major version, because Go services in the report tag `v2.*` releases on such paths.
When such a module has no tag on the branch, the cell shows `—`.

## Export files

Each version column header has an `↓ export` link to a text file with the versions of that column. The files are
written next to the report page.

| Tab           | File for `lts/25.3`          | File for `main`                   |
|---------------|------------------------------|-----------------------------------|
| Java Libs     | `java_libs_lts_25.3.txt`     | `java_libs_main_snapshot.txt`     |
| Java Services | `java_services_lts_25.3.txt` | `java_services_main_snapshot.txt` |
| Go Libs       | `go_libs_lts_25.3.txt`       | `go_libs_main.txt`                |
| Go Services   | `go_services_lts_25.3.txt`   | `go_services_main.txt`            |

A Java file has one `groupId:artifactId:version` line per artifact that has a `pom.xml` on that branch, with the
version of its module. A Go file has one `module/path@vX.Y.Z` line per module, and a module whose cell shows
`not published yet` gets the line `module/path@not published yet`. A row whose cell shows `—` has no line in the file.

## Running the report locally

The script needs Python 3.9 or later with the `jinja2` package, and `git` on the `PATH`. The script clones the
repositories itself and authenticates with the token in the `GH_TOKEN` environment variable.

```bash
pip install jinja2
GH_TOKEN=<token> python3 lts-versions.py _site/index.html \
  --java-libs-repos     configs/java-libs-repos.txt \
  --java-services-repos configs/java-services-repos.txt \
  --go-libs-repos       configs/go-libs-repos.txt \
  --go-services-repos   configs/go-services-repos.txt
```

| Argument                | Meaning |
|-------------------------|---------|
| `output` (positional)   | Path of the report page. Default: `versions-report.html`. Export files go to the same directory. |
| `--java-libs-repos`     | List file for the Java Libs tab. |
| `--java-services-repos` | List file for the Java Services tab. |
| `--go-libs-repos`       | List file for the Go Libs tab. |
| `--go-services-repos`   | List file for the Go Services tab. |

Pass at least one list file. Each list file adds its tab.

## Failures

When a problem loses data (a repository, a branch, a whole list file, a module version, or a single `pom.xml`), the
report is published without that data, and the page gets an **Errors** tab. The tab shows the lines of `errors.txt`,
which is published next to the page, one line per problem:

```text
Go Libs: Netcracker/qubership-core-lib-go: failed to clone the repository
Java Libs: Netcracker/qubership-core-java-libs: failed to read branch lts/26.1
```

The script writes these lines from fixed templates, so no git error message reaches the page. When nothing failed, there
is neither an Errors tab nor an `errors.txt`.

| Situation | Message in the workflow log | Result |
|-----------|-----------------------------|--------|
| No list file given | The usage line, then `lts-versions.py: error: specify at least one of --java-libs-repos, --java-services-repos, --go-libs-repos, --go-services-repos` | The script exits with code 2. |
| `GH_TOKEN` not set | `WARNING: GH_TOKEN not set; repo cloning may fail` | The script continues. |
| A repository cannot be cloned | `WARNING: failed to clone Netcracker/<repository>: exit code <n>` | The repository is left out of its tab and listed on the Errors tab. |
| A Go repository cannot be read after cloning | `WARNING: failed to collect data from Netcracker/<repository>: <error>` | The repository is left out of its tab and listed on the Errors tab. |
| A Go repository has no `go.mod` on any `lts/*` branch or on the branch the `main` column reads | none | The repository is left out of its tab and listed on the Errors tab. |
| A Java repository has no such branch | none | Its cells show `—`. |
| git fails to read a branch of a repository | `WARNING: failed to read branch <branch> of Netcracker/<repository>` | Its cells show `—`, and the branch is listed on the Errors tab. |
| A Java module has no version, or its version has no `-SNAPSHOT`, such as `3.0.2` on an LTS branch | `WARNING: Netcracker/<repository>: branch <branch>: module <module>: ...` | Its cell on that branch shows `—`, and the module is listed on the Errors tab. |
| A Java `pom.xml` has no `artifactId` or no `groupId` | `WARNING: Netcracker/<repository>: branch <branch>: <path>: no artifactId in pom.xml` (or `no groupId`) | Without `artifactId` the artifact is left out; without `groupId` it is listed as its `artifactId` alone. The file is listed on the Errors tab. |
| git fails to list the branches of a Java repository | `WARNING: failed to read Netcracker/<repository>` | The repository is left out of its tab and listed on the Errors tab. |
| A Java version whose last part is not a number, such as `1.0.Final-SNAPSHOT` on an LTS branch | A Python traceback ending in `ValueError` | The script stops and writes no report. |
| A list file has no repositories | `No repos found in Java repos file.` for a Java list file, none for a Go list file | The tab is not shown and the problem is listed on the Errors tab. |
| No Java repository of a list file has an `lts/*` branch | `No lts/* branches found in Java repos.` | The tab is not shown and the problem is listed on the Errors tab. |
| No data collected for any tab | `ERROR: no data collected from any repository.` | The script writes `errors.txt`, then exits with code 1 without writing the page or the export files. |
