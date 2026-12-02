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

The Frameworks rows show the versions of Spring Boot, Spring Framework, and Quarkus that the libraries of each branch
are built with. The versions are read from the `pom.xml` files of the branch as it stands, so an LTS column shows the
framework versions of the next patch release of that LTS line.

A version counts when a parent, a dependency (including an imported BOM), or a plugin with one of these group IDs
declares it, as a literal or as a property defined in the same module. The `pom.xml` files under `src`, such as
integration-test projects, are not read.

| Row              | Group IDs |
|------------------|-----------|
| Spring Boot      | `org.springframework.boot` |
| Spring Framework | `org.springframework` |
| Quarkus          | `io.quarkus`, `io.quarkus.platform` |

A module that declares Spring Boot but not Spring Framework counts with the Spring Framework version that
`org.springframework.boot:spring-boot-dependencies` of that Spring Boot version manages, read from Maven Central.

Only repositories that are a set of libraries, like `qubership-core-java-libs`, are read, so the Java Services tab has
no Frameworks rows. A row is shown when at least one column has a version for it. The Frameworks rows are not in the
version list files.

When the modules of a branch declare more than one version of a framework, the cell shows the highest one and is red.
Its tooltip lists each version with the modules that declare it:

```text
4.1.2: core-internal-boms
4.1.1: core-springboot-starter
```

When the Spring Framework version cannot be read from Maven Central for a module that declares no Spring Framework
version, the Spring Framework cell of that column shows `—`, and the Errors tab gets a line such as:

```text
Java Libs: failed to read the Spring Framework version of Spring Boot 4.1.2
```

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
