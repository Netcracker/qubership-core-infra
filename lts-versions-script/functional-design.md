# LTS versions report: functional design

The LTS versions report is a web page with the versions of the Cloud Core libraries and services. For each LTS line, it
shows the latest released version of every library and service, and it also shows the versions on `main`. An LTS line
is a branch `lts/<version>`, such as `lts/26.4`, in the Cloud Core repositories.

How the script collects the data is described in [the detailed design](detailed-design.md).

## Output of a run

The report is built by the "LTS Versions Report" workflow in `Netcracker/qubership-core-infra`. It runs every night at
03:00 UTC and can also be started manually.

Each run publishes:

- the report page: [netcracker.github.io/qubership-core-infra/lts-versions][report];
- text files with version lists: one per LTS branch and one for `main`, for each tab of the report;
- when part of the data could not be collected, the file `errors.txt` and an **Errors** tab on the page (see
  [When data cannot be collected](#when-data-cannot-be-collected)).

A new run replaces the output of the previous one entirely: files it did not write are deleted. The page header shows
when the report was built: `Generated: YYYY-MM-DD HH:MM UTC`.

[report]: https://netcracker.github.io/qubership-core-infra/lts-versions/

## Repositories in the report

The report has four tabs with versions. The repositories of each tab are listed in a config, a text file in
`lts-versions-script/configs` of `qubership-core-infra`.

| Tab           | Shows               | Config                    |
|---------------|---------------------|---------------------------|
| Java Libs     | Java libraries      | `java-libs-repos.txt`     |
| Java Services | Java services       | `java-services-repos.txt` |
| Go Libs       | Go libraries        | `go-libs-repos.txt`       |
| Go Services   | Go services         | `go-services-repos.txt`   |

A config holds one repository per line, as `Netcracker/<repository name>`. Blank lines and lines that start with `#`
are ignored:

```text
# Go libraries
Netcracker/qubership-core-lib-go
Netcracker/qubership-core-lib-go-rest-utils
```

To add a repository to the report, add it to the config of its tab.

## Report table

Each tab holds one table:

- a row is a Java artifact (`groupId:artifactId`) or a Go module (the module path from `go.mod`);
- rows are grouped by Java module or by Go repository;
- columns are the LTS branches (`lts/25.3`, `lts/25.4`, and so on) and `main`.

A cell holds the version of the artifact or module on that branch. A dash `—` means that the branch has no such
artifact or module, or that its version could not be determined. When an error prevented it, the Errors tab gives the
reason.
The value `not published yet` appears only for Go modules and is described below.

The Java Libs table opens with the **Frameworks** rows, described in [Framework versions](#framework-versions).

## Unreleased commits

To help spot release-line drift (for example, a bugfix PR merged to an LTS branch or `main` that has not been released
yet), a cell with unreleased runtime commits is highlighted in orange and shows an inline `+N` badge next to the
version. Any branch column header (`lts/*` or `main`) that contains at least one module with unreleased commits is also
highlighted in orange with the count of affected modules next to the branch name.

- Hovering over the cell lists the unreleased commit subjects since the latest release tag (up to 20 commits).
- Clicking the `+N` badge opens the GitHub compare view between that release tag and the branch for modules at the
  repository root (single-product Java repositories and root modules of Go repositories, including multi-module Go
  repositories). For subdirectory modules (Java monorepo modules and Go subdirectory modules, where GitHub compare is
  repo-wide), it links directly to the commit when there is one unreleased commit, or opens an inline popover listing
  only the exact unreleased commits (each linking to its GitHub commit page, with a footer link to the date-filtered
  path history) when there are several.

Commits that only touch non-runtime files are ignored (all path checks are case-insensitive):

- **Directories at any depth:** `.github`, `.gitlab`, `.circleci`, `.vscode`, `.idea`, `.qubership`, `docs`, `doc`.
- **File extensions:** `.md`, `.mdx`, `.rst`, `.adoc`.
- **Filenames:** `.gitignore`, `.gitattributes`, `.editorconfig`, `.dockerignore`, `.travis.yml`, `Jenkinsfile`,
  `renovate.json`, `renovate.json5`, `.renovaterc`, `.renovaterc.json`, `CODEOWNERS`, `LICENSE`, `NOTICE`,
  `sonar-project.properties`, `codecov.yml`, `.codecov.yml`.
- **Filename prefixes:** `LICENSE.*`, `NOTICE.*`, `.markdownlint*`, `.yamllint*`, `.pre-commit-config*`, `.golangci*`,
  `.checkstyle*`, `.sonar*`.

Automated Maven release bookkeeping commits are also ignored:

- `[maven-release-plugin] prepare for next development iteration`
- `[maven-release-plugin] prepare release ...`
- `switch inter-module deps to SNAPSHOT after release`

The exported `.txt` version list files are unchanged and do not include unreleased counts.

## Which version is shown

### Java

The version comes from `pom.xml`.

- **LTS branch.** The latest released version of that LTS line. The `pom.xml` of an LTS branch always holds the next,
  not yet released version `X.Y.N-SNAPSHOT`, so the report shows `X.Y.(N-1)`: `25.3.3` for `25.3.4-SNAPSHOT`. The
  report computes this version and does not check that an artifact with it was published.
- **`main`.** The version from `pom.xml` on `main` as it stands, for example `26.1.0-SNAPSHOT`.

All artifacts of a module share one version. In `qubership-core-java-libs`, a module is a top-level directory with its
own version; in the service repositories, it is the whole repository.

### Go

The version is a git tag.

- **LTS branch.** The latest version tag on that branch, for example `v2.11.5`.
- **`main`.** The latest version tag on `main`. This is the latest release, not a version in development.

The module path comes from the `go.mod` of the branch the version is shown for. A move to a new major version changes
the path, for example from `.../v2` to `.../v3`. The module then has two rows: `.../v2` with the versions of the LTS
branches and `.../v3` with the version on `main`.

Until the new major version has a tag, such as `v3.0.0`, the `main` cell of the `.../v3` row shows `not published yet`.

## Framework versions

The Frameworks rows show the Spring Boot, Spring Framework, and Quarkus versions that the modules of
`qubership-core-java-libs` declare on each branch. For a module that declares no Spring Framework version, the report
takes the one its Spring Boot version manages.

A red cell needs attention:

- **A version:** the modules declare different versions of the framework. The cell shows the highest one, and its
  tooltip lists each version with its modules.
- **`unknown`:** the report could not look up the Spring Framework version of a Spring Boot version. The Errors tab
  names that Spring Boot version.

## Version list files

For each column of the table, a text file with the versions of that column is published. The `↓ export` link in the
column header points to it. The files are in the same directory as the page, for example
`https://netcracker.github.io/qubership-core-infra/lts-versions/java_libs_lts_25.3.txt`.

| Tab           | File for `lts/25.3`          | File for `main`                   |
|---------------|------------------------------|-----------------------------------|
| Java Libs     | `java_libs_lts_25.3.txt`     | `java_libs_main_snapshot.txt`     |
| Java Services | `java_services_lts_25.3.txt` | `java_services_main_snapshot.txt` |
| Go Libs       | `go_libs_lts_25.3.txt`       | `go_libs_main.txt`                |
| Go Services   | `go_services_lts_25.3.txt`   | `go_services_main.txt`            |

Line format:

- **Java:** `groupId:artifactId:version`, one line per artifact.
- **Go:** `<module path>@<tag>`, one line per module. When the cell shows `not published yet`, the line holds
  `not published yet` in place of the tag.

Artifacts and modules whose cell shows `—` are not in the file.

## When data cannot be collected

When a problem loses data (a repository, a branch, a whole config, a module version, or a single `pom.xml`), the report
is published without it, and the page gets an **Errors** tab with one line per problem:

```text
Go Libs: Netcracker/qubership-core-lib-go: failed to clone the repository
Java Libs: Netcracker/qubership-core-java-libs: failed to read branch lts/26.1
```

The same lines are published as `errors.txt` in the directory of the page. When nothing failed, there is neither a tab
nor a file.

When the script fails, the workflow fails too, and the page is not updated: it keeps the output of the last successful
run. This happens, for example, when no data could be collected for any tab.

## Running locally

The script needs Python 3.9 or later with the `jinja2` package, and `git`. It clones the repositories itself, with the
GitHub token from the `GH_TOKEN` environment variable. For the Spring Framework row, it also needs access to Maven
Central (`repo1.maven.org`).

```bash
pip install jinja2
GH_TOKEN=<token> python3 lts-versions.py _site/index.html \
  --java-libs-repos     configs/java-libs-repos.txt \
  --java-services-repos configs/java-services-repos.txt \
  --go-libs-repos       configs/go-libs-repos.txt \
  --go-services-repos   configs/go-services-repos.txt
```

| Argument | Purpose |
|----------|---------|
| `output` (positional) | Path of the report page, `versions-report.html` by default. The version list files are written to the same directory. |
| `--java-libs-repos`, `--java-services-repos`, `--go-libs-repos`, `--go-services-repos` | Configs of the tabs. A tab is built only when its config is given; at least one is required. |
