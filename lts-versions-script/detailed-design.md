# LTS versions report: detailed design

This document describes how `lts-versions-script/lts-versions.py` and the workflow that runs it work. It is meant for
those who change the script. What a reader of the report sees is described in
[the functional design](functional-design.md).

## Directory layout

```text
lts-versions-script/
├── lts-versions.py               # the script
├── configs/
│   ├── java-libs-repos.txt       # config of the Java Libs tab
│   ├── java-services-repos.txt   # config of the Java Services tab
│   ├── go-libs-repos.txt         # config of the Go Libs tab
│   └── go-services-repos.txt     # config of the Go Services tab
├── report.html.j2                # page template: header and tabs
├── java-table.html.j2            # table template of a Java tab
├── go-table.html.j2              # table template of a Go tab
├── tests/                        # unit and git-backed tests of the script
├── functional-design.md
└── detailed-design.md
```

The workflow that runs the script is `.github/workflows/lts-versions-report.yml`.

## Script flow

`main()` runs these steps in order:

1. Collects the data of the Java tabs: `collect_java()` for the Java Libs config, then for Java Services.
2. Collects the data of the Go tabs: `collect_go()` for the Go Libs config, then for Go Services.
3. Writes the collection errors to `errors.txt`: `write_errors_file()` (see [Collection errors](#collection-errors)).
4. Writes the version list files: `write_java_export_files()` and `write_go_export_files()`.
5. Builds the page from the templates: `generate_html()`.

`collect_java()` and `collect_go()` return a dictionary with the data of the tab (see
[Data passed to the templates](#data-passed-to-the-templates)) or `None`. `collect_java()` returns `None` when the
config is empty or no readable repository has an `lts/*` branch; `collect_go()` returns `None` when the config is
empty or no repository produced a module. A tab with `None` is not on the page. When every call returned `None`, the
script prints `ERROR: no data collected from any repository.` and exits with code 1 without writing the version list
files and the page.

Git commands other than `git clone` run through `git_text()` and `git_bytes()`: `git -C <repository> ...` with
`check=True` and `capture_output=True`. A failed command raises `subprocess.CalledProcessError`; the stderr of git is
not printed.

## Java collection

### Where the data comes from

`collect_java()` clones the repositories of the config the same way `collect_go()` does (see [Cloning](#cloning)): in
parallel, into a temporary directory, without a working tree. When a repository cannot be cloned, the script prints
`WARNING: failed to clone <org>/<repo>: exit code <n>` and skips it.

Branch files are read from git without switching branches: `git ls-tree` lists the files of the branch, and
`git archive` fetches the selected `pom.xml` files as one tar archive:

```text
git ls-tree -r --name-only <ref>    # files of the branch
git archive <ref> <pom.xml paths>   # the selected pom.xml files as one tar archive
```

### Branches

`get_lts_branches()` takes the `lts/*` branches from the output of `git branch -a --list '*lts/*'`. The columns of a
Java tab are the sorted union of these branches over all readable repositories of the config. When no repository has
an `lts/*` branch, the tab is not built, and the script prints `No lts/* branches found in Java repos.`.

`get_ref()` looks the branch up as `origin/<branch>`, then as `<branch>`. When the branch does not exist, the
repository has no data for that column. The `main` column is always read from the `main` branch.

### Repository layout

`is_monorepo()` tells two kinds of Java repositories apart:

- **A set of libraries**, like `qubership-core-java-libs`. It is detected when at least one `pom.xml` one level below
  the root of the branch has its own `<version>`, outside `<parent>` and before `<dependencies>`,
  `<dependencyManagement>`, `<build>`, `<profiles>`, or `<reporting>`. A module is a top-level directory; its artifacts
  are all `pom.xml` files inside it at any depth, and its version comes from `<directory>/pom.xml`
  (`_collect_monorepo()`).
- **A single product**, like the service repositories, is any other repository. The module is the whole repository and
  is named after it. The artifacts are the root `pom.xml` and the `pom.xml` files one level below; the version comes
  from the root `pom.xml` (`_collect_product()`).

The layout is decided for each branch separately: `is_monorepo()` reads these `pom.xml` files with `git archive`.

### pom.xml parsing

`extract_field()` parses `pom.xml` line by line, as text. A tag must sit on one line: `<tag>value</tag>`.

- `artifactId`: the first value outside `<parent>`. A file without `artifactId` is skipped and recorded as an error.
- `version`: the first value outside `<parent>`. It is read only from the root `pom.xml` of a module.
- `groupId`: the first value without `${` outside `<parent>`, before the first `<dependencies>`, `<build>`,
  `<profiles>`, or `<reporting>`. When there is none, the `groupId` from `<parent>` is used. An artifact without
  `groupId` is listed as its `artifactId` alone; this is recorded as an error too.

### Version

A version counts only when it contains `-SNAPSHOT`. A module without a version, or with a version without `-SNAPSHOT`,
is recorded as an error, and its cell stays empty. For an `lts/*` branch, `released_version()` drops `-SNAPSHOT` and
decreases the last part of the version by one: `25.3.4-SNAPSHOT` → `25.3.3`. The last part is parsed with `int()`, so
`X.Y.0-SNAPSHOT` gives `X.Y.-1`. For `main`, the version is taken as it stands.

### Framework versions

Only `_collect_monorepo()` reads framework versions; `_collect_product()` returns none, so a single product adds
nothing to the Frameworks rows. A framework version is the `<version>` of a `<parent>`, `<dependency>`, or `<plugin>`
whose `<groupId>` maps to a framework in `_FRAMEWORK_GROUPS`:

| Framework        | Group IDs |
|------------------|-----------|
| Spring Boot      | `org.springframework.boot` |
| Spring Framework | `org.springframework` |
| Quarkus          | `io.quarkus`, `io.quarkus.platform` |

Matching by coordinates rather than by property names catches versions set directly on a dependency, such as on
`lts/25.3` to `lts/26.2`. `read_pom_frameworks()` parses `pom.xml` as XML with `xml.etree.ElementTree`, unlike
`extract_field()`, and also returns the project properties. The `pom.xml` files under `src`, such as the
integration-test projects of `core-maven-plugins`, are test data and are not read.

`resolve_version()` replaces a `${name}` value with the property of the same `pom.xml` or, failing that, of any
`pom.xml` of the module. Nested references are not followed, and a value that does not resolve is recorded as a
problem. The result is what the branch declares, not what Maven resolves: a module that imports a released internal
BOM gets the versions of that release.

For each column, `with_derived_spring_framework()` gives each module that declares Spring Boot but no Spring Framework
the version that `spring-boot-dependencies` of its Spring Boot version manages. `spring_framework_version()` reads it
from Maven Central, making up to three attempts, and caches the result, a failure included, for the run. When a lookup
fails, Spring Framework is returned as unknown for the column.

`summarize_frameworks()` then builds one cell per framework from the modules of all repositories of the config. A
framework that is unknown for the column gets the cell `{'unknown': True}`, whatever the other modules declare. Any
other cell has:

- `version`: the highest version, compared by its numbers (`version_key()`);
- `conflict`: the modules declare more than one version;
- `tooltip`: one `<version>: <modules>` line per version, highest first.

### Unreleased commits

For each module and branch, the script checks whether runtime commits were merged after the latest release reachable
from that branch:

- **Release baseline:** `_latest_java_release_baseline()` looks up the latest release tag reachable from `<ref>` (from
  `git tag --merged <ref> --sort=-version:refname`). In a set of libraries, it matches `<root-artifactId>-<digit>*`; in
  a single product, it matches `v?<major>.<minor>*` (falling back to `<root-artifactId>-<digit>*`). When no matching tag
  exists (for example, after an `artifactId` rename), it falls back to the latest `[maven-release-plugin] prepare
  release` commit touching the module's root `pom.xml`.
- **Commit collection:** `unreleased_commits()` runs `git log --no-merges --name-only <baseline>..<ref>` (scoped to
  `<module>/` for a set of libraries). It drops automated Maven release bookkeeping commits
  (`is_release_bookkeeping()`: `[maven-release-plugin] prepare for next development iteration`, `[maven-release-plugin]
  prepare release `, and `switch inter-module deps to SNAPSHOT after release`) and commits whose changed files all match
  `is_non_runtime_path()` (case-insensitive match against `_NON_RUNTIME_DIRS` at any depth, `_NON_RUNTIME_EXTENSIONS`,
  `_NON_RUNTIME_FILES`, and `_NON_RUNTIME_PREFIXES`).
- **Summary:** `summarize_unreleased()` builds `{'count', 'tooltip', 'compare_url'}` when at least one runtime commit
  remains, or `None` otherwise. The tooltip lists up to 20 commits. For modules at the repository root (`subdir == ''`),
  `compare_url` points to `https://github.com/<org>/<repo>/compare/<baseline>...<branch>`. For subdirectory modules
  (`subdir != ''`, such as Java monorepo modules), a single commit points to `/commit/<sha>`, while multiple commits
  also populate `header` and `commits` (each linking to `/commit/<sha>`) for a native HTML popover, with `compare_url`
  pointing to `/commits/<branch>/<subdir>?since=<YYYY-MM-DD>` as the popover's footer link.

### Merging results and errors

The results of all repositories of the config go into one dictionary keyed by module name. When module names collide,
the repository listed lower in the config wins.

The rows of the table are all artifacts of the module from all branches. For each branch and for `main`, the script
also keeps which artifacts that branch has; only they get the module version in that column and in the version list
file.

`collect_java_branch()` returns the modules of the branch and the problems found while parsing `pom.xml`.
`_collect_java_branch_or_record()` prints and records each problem (see [Collection errors](#collection-errors)). A
missing branch (`RuntimeError` from `get_ref()`) is not an error: the cells stay empty and nothing is recorded. A git
failure (`CalledProcessError`) is recorded as `failed to read branch`, and the cells stay empty too. Other exceptions
stop the script. An empty config prints `No repos found in Java repos file.`, and the tab is not built.

Before collecting, `_readable_java_repos()` reads the `lts/*` branches of every clone. A repository whose `git branch`
fails is recorded as `failed to read the repository` and left out.

Modules follow the order of the repositories in the config. Modules whose name matches no repository (the modules of a
set of libraries) come after them, in the order they were found. Artifacts within a module are sorted alphabetically.

## Go collection

### Cloning

`collect_go()` clones the repositories of the config with `_clone_repo()`, up to eight at a time
(`ThreadPoolExecutor(max_workers=8)`), into a temporary directory that is deleted after collection.

```text
git clone --filter=blob:none --no-checkout https://x-token-auth:<GH_TOKEN>@github.com/<org>/<repo>.git
```

A clone has the history and the tags but no file contents: git fetches the files it needs, such as `go.mod`, on
demand. The token comes from the `GH_TOKEN` environment variable. When it is empty, the script prints
`WARNING: GH_TOKEN not set; repo cloning may fail` and clones without a token.

### Modules

`_collect_one_go_repo()` looks for modules on each branch separately: on each `lts/*` branch (`origin/<branch>`) and on
the branch of the `main` column. For `main`, it takes `origin/main`, or `origin/master` when `main` does not exist.

On each branch, `_find_go_modules()` finds all `go.mod` files (`git ls-tree -r --name-only`) and reads the `module`
directive of each (`git show <ref>:<path>`). There is no filtering: a `go.mod` in any subdirectory gives a module.

The modules of a repository are the union of the module paths of all branches. A version for a path is looked up only
on the branches that declare that path. So after a path change, for example from `.../v2` to `.../v3`, the module has
two rows. A repository without `go.mod` on any branch is not in the report.

### Tag selection

`_latest_semver_tag()` goes through the tags reachable from the branch, from the highest version down:

```text
git tag --merged <ref> --sort=-version:refname
```

and returns the first match:

- for a root module, a tag `v<digit>...`;
- for a module in the subdirectory `<subdir>`, a tag `<subdir>/v<digit>...`, without the `<subdir>/` prefix;
- when the module path ends in `/vN` with `N` of 2 or more, only `vN.*` versions match. `_module_major()` extracts `N`.

When a module with a `/vN` suffix has no matching tag, its version on that branch is `NOT_PUBLISHED`
(`not published yet`). A module without the suffix has no version in that case. A path without `/vN` accepts tags of
any major version, because Go services release `v2.*` tags on paths without a suffix.

### Unreleased commits

When `_latest_semver_tag()` finds a tag for a module on `<ref>`, `_collect_one_go_repo()` checks whether runtime commits
were merged after that tag:

- **Release baseline:** the tag returned by `_latest_semver_tag()`, prefixed with `<subdir>/` for a subdirectory module
  (for example, `control-plane/v2.17.0`). Modules with `NOT_PUBLISHED` or no tag have no baseline and are not flagged.
- **Commit collection:** `unreleased_commits()` runs `git log --no-merges --name-only <full_tag>..<ref>`, scoped to
  `<subdir>` when non-empty, and passes nested subdirectory modules of the same repository as `exclude_subdirs` so
  commits inside a nested module do not flag its parent module. It applies the same `is_release_bookkeeping()` and
  `is_non_runtime_path()` filters as Java collection.
- **Summary:** `summarize_unreleased()` builds `{'count', 'tooltip', 'compare_url'}` when at least one runtime commit
  remains, or `None` otherwise. For a root module (`subdir == ''`, including the root module of a multi-module Go
  repository), `compare_url` points to `https://github.com/<org>/<repo>/compare/<full_tag>...<branch>`. For a
  subdirectory module (`subdir != ''`), a single commit points to `/commit/<sha>`, while multiple commits populate
  `header` and `commits` for the native HTML popover, with `compare_url` pointing to
  `/commits/<branch>/<subdir>?since=<YYYY-MM-DD>`.

### Merging results and errors

The columns of a Go tab are the sorted union of the branches where at least one module has a tag. A branch that has
only `NOT_PUBLISHED` gets no column.

Repositories follow the order of the config. Modules within a repository are sorted by the depth of `go.mod`, then by
the path of `go.mod`, then by module path. Versions are keyed by module path, so the same path in two repositories
overwrites the versions.

Errors do not stop the script. In the first three cases below, the repository is left out of the report; in the
fourth, only one branch is lost:

- `WARNING: failed to clone <org>/<repo>: exit code <n>`: the clone failed;
- `WARNING: failed to collect data from <org>/<repo>: <error>`: reading the clone failed;
- `WARNING: unexpected error for <org>/<repo>: <error>`: an unexpected exception in a worker thread;
- `WARNING: failed to read branch <branch> of <org>/<repo>`: git failed to read one branch.

## Collection errors

When a problem loses part of the data, the script calls `record_error()` and adds a line built from a fixed template
to the error list. A line holds only the tab name, the repository, the branch, a `pom.xml` path, a module name, and a
version, so git error messages and the clone URL with the token never reach it.

| Situation | Line |
|-----------|------|
| A repository cannot be cloned | `<tab>: <org>/<repo>: failed to clone the repository` |
| A repository cannot be read after cloning: a Go repository, or `git branch` fails on a Java repository | `<tab>: <org>/<repo>: failed to read the repository` |
| git fails to read a branch of a repository (Java or Go) | `<tab>: <org>/<repo>: failed to read branch <branch>` |
| A Java `pom.xml` has no `artifactId`; the artifact is skipped | `<tab>: <org>/<repo>: branch <branch>: <path>: no artifactId in pom.xml` |
| A Java `pom.xml` has no `groupId`; the artifact is listed as its `artifactId` | `<tab>: <org>/<repo>: branch <branch>: <path>: no groupId in pom.xml` |
| A Java module has no root `pom.xml`, or its `<version>` is empty or missing; not recorded when that `pom.xml` was already recorded for a missing `artifactId` | `<tab>: <org>/<repo>: branch <branch>: module <module>: no version found` |
| A Java module version has no `-SNAPSHOT` | `<tab>: <org>/<repo>: branch <branch>: module <module>: version <version> is not a -SNAPSHOT version` |
| A Go repository has no `go.mod` on any branch | `<tab>: <org>/<repo>: no go.mod found` |
| The config of a tab is empty | `<tab>: no repositories in the config` |
| No cloned Java repository of a config has an `lts/*` branch | `<tab>: no lts/* branches found` |
| The Spring Framework version of a Spring Boot version cannot be read from Maven Central; recorded once per tab and Spring Boot version | `<tab>: failed to read the Spring Framework version of Spring Boot <version>` |
| A framework version in a `pom.xml` of a set of libraries does not resolve to a literal; the declaration is left out | `<tab>: <org>/<repo>: branch <branch>: <path>: cannot resolve the <framework> version <value>` |
| A `pom.xml` of a set of libraries is not valid XML; it adds no framework versions | `<tab>: <org>/<repo>: branch <branch>: <path>: cannot parse pom.xml` |

A missing branch is not an error: `get_ref()` reports it with `RuntimeError`, and the cells stay empty without a record.

In a Go repository, `_collect_one_go_repo()` catches a git failure while reading a branch: it records a line for that
branch and goes on with the others. Neither modules nor versions are taken from such a branch, even when a tag was
found for some modules. When at least one branch failed to read, the repository gets no `no go.mod found` line.

After collection, `main()` writes the list, sorted alphabetically, to `errors.txt` in the directory of the page, one
line per error. When there are no errors, the file is not written, and a file left from a previous run is deleted.
`generate_html()` reads `errors.txt` and, when it exists, adds an `Errors` tab with its lines to the page.

## Data passed to the templates

`collect_java()` returns a dictionary:

| Key | Value |
|-----|-------|
| `branches` | Sorted list of `lts/*` branches. |
| `modules` | Modules in output order. |
| `artifacts` | Module → sorted list of `groupId:artifactId` from all branches. |
| `versions` | Branch → dictionary of module → released version. |
| `main_versions` | Module → `-SNAPSHOT` version on `main`. |
| `branch_artifacts` | Branch → dictionary of module → set of `groupId:artifactId` on that branch. |
| `main_artifacts` | Module → set of `groupId:artifactId` on `main`. |
| `unreleased` | Branch → dictionary of module → unreleased summary (`count`, `tooltip`, `compare_url`). |
| `main_unreleased` | Module → unreleased summary on `main`. |
| `frameworks` | Branch → dictionary of framework name → Frameworks cell (see [Framework versions](#framework-versions)). |
| `main_frameworks` | Framework name → Frameworks cell on `main`. |
| `framework_rows` | Framework names with a cell in at least one column, in the order Spring Boot, Spring Framework, Quarkus. Empty when no repository of the config is a set of libraries. |
| `export_prefix` | `java_libs_` or `java_services_`, added by `main()`. |

`collect_go()` returns a dictionary:

| Key | Value |
|-----|-------|
| `branches` | Sorted list of `lts/*` branches. |
| `repos` | Repository names without the organization, in the order of the config. |
| `repo_modules` | Repository → list of its module paths. |
| `versions` | Branch → dictionary of module path → tag or `NOT_PUBLISHED`. |
| `main_versions` | Module path → tag or `NOT_PUBLISHED` on the branch of the `main` column. |
| `unreleased` | Branch → dictionary of module path → unreleased summary (`count`, `tooltip`, `compare_url`). |
| `main_unreleased` | Module path → unreleased summary on `main`. |
| `export_prefix` | `go_libs_` or `go_services_`, added by `main()`. |

## Version list files

`write_java_export_files()` and `write_go_export_files()` write the files to the directory of the page: one per
`lts/*` branch and one for `main`.

- File of a branch: `<export_prefix><branch>.txt`, with `/` in the branch name replaced by `_`, for example
  `java_libs_lts_25.3.txt`.
- File of `main`: `<export_prefix>main_snapshot.txt` for Java, `<export_prefix>main.txt` for Go.

The templates build the same names for the `↓ export` links.

Lines follow the order of the table:

- Java: `groupId:artifactId:version` for each artifact of the module that the branch has (`branch_artifacts` or
  `main_artifacts`);
- Go: `<module path>@<tag>`, where `not published yet` can stand in place of the tag.

Modules without a version are skipped. Every line, including the last, ends with a newline; when there are no lines,
the file is empty.

## HTML page

`generate_html()` renders `report.html.j2` with Jinja2, with `trim_blocks` and `lstrip_blocks`. The template receives
the data of the four tabs (`None` for a tab without data), the generation time in UTC, the `NOT_PUBLISHED` value as
`not_published`, and the lines of `errors.txt` as `errors`.

- `report.html.j2` holds the header and the tabs. The tabs switch without JavaScript, through hidden radio buttons and
  CSS selectors. The first tab with data is open on load. When the page has a single tab, no tab bar is shown. When
  `errors` is not empty, the last tab is Errors with these lines.
- `java-table.html.j2` and `go-table.html.j2` hold the tables. The first cell of a module or repository spans its rows
  with `rowspan`. The Java template shows the module version only for the artifacts the branch has, and `—` in the
  other cells. It opens the table with one row per entry of `framework_rows`, grouped as Frameworks. A cell with
  `unknown` shows `unknown` with the `unknown` class (red). A cell with `conflict` gets the `conflict` class (red) and
  its `tooltip` as the `title` attribute. Version cells with unreleased commits get the `unreleased` class (soft orange
  background), the commit list as `title`, and a clickable `+N` badge linking to GitHub's compare view for root modules,
  `/commit/<sha>` for a single commit in a subdirectory module, or a native HTML `popover` listing the exact per-commit
  links for multiple commits in a subdirectory module. Column headers whose branch has at least one unreleased module
  get the `unreleased-th` class and a count badge next to the branch name. The table header row and the leftmost
  Module/Repository column stay pinned while scrolling inside `.container`. The Go template
  shows `not published yet` with the `unpub` class (grey italics) in place of the usual version style.

## Workflow

`.github/workflows/lts-versions-report.yml` runs on a schedule (`0 3 * * *`) and manually (`workflow_dispatch`):

1. Checks out `qubership-core-infra` into the `infra` directory.
2. Installs `jinja2` and runs the script with all four configs from `lts-versions-script/configs/` and the output file
   `_site/index.html`. The script clones the Java and Go repositories itself.
3. Publishes `_site/` to the `lts-versions/` directory of the `gh-pages` branch with `peaceiris/actions-gh-pages` and
   `keep_files: false`. The action clears only `lts-versions/`, so files of earlier runs are deleted, and other
   directories of the branch, such as `pr-report/`, stay untouched.

The `GH_ACCESS_TOKEN` secret is passed to the script as `GH_TOKEN` and is used to clone all repositories. The
deployment uses the `GITHUB_TOKEN` of the workflow.

## Tests

The tests in `tests/` use `unittest` and need `git` and `jinja2`. They build small git repositories in a temporary
directory in place of the GitHub clones and replace the Maven Central lookup, so they run offline. The workflow does
not run them; run them from `lts-versions-script` after changing the script:

```bash
python3 -B -m unittest discover -s tests
```
