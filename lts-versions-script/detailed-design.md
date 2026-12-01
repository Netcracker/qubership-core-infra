# LTS versions report: detailed design

This document describes how `lts-versions.py` collects versions and renders the report: the git commands it runs, the
parsing rules, the data passed to the templates, and the workflow that publishes the result. What the report shows and
how to run it is described in [the functional design](functional-design.md).

## Files

```text
lts-versions-script/
├── lts-versions.py           # single entry point
├── configs/
│   ├── java-libs-repos.txt       # Netcracker/repo lines for the Java Libs tab
│   ├── java-services-repos.txt   # Netcracker/repo lines for the Java Services tab
│   ├── go-libs-repos.txt         # Netcracker/repo lines for the Go Libs tab
│   └── go-services-repos.txt     # Netcracker/repo lines for the Go Services tab
├── report.html.j2            # top-level Jinja2 template: page shell and tabs
├── java-table.html.j2        # table of one Java tab
├── go-table.html.j2          # table of one Go tab
├── functional-design.md
└── detailed-design.md
```

The workflow lives in `.github/workflows/lts-versions-report.yml` at the repository root.

## Processing pipeline

`main()` runs the groups one after another, in a fixed order:

1. `collect_java()` for the Java Libs list file, then for the Java Services list file.
2. `collect_go()` for the Go Libs list file, then for the Go Services list file.
3. `write_errors_file()` writes the recorded collection errors to `errors.txt` (see
   [Collection errors](#collection-errors)).
4. `write_java_export_files()` and `write_go_export_files()` for every group that returned data.
5. `generate_html()` renders `report.html.j2` into the output path.

Each `collect_*` call returns a dictionary (see [Data passed to the templates](#data-passed-to-the-templates)) or
`None` when the group has no data. `main()` adds an `export_prefix` key to each non-empty result. When all four results
are `None`, the script prints `ERROR: no data collected from any repository.` and exits with code 1 before writing the
export files and the page.

Every git call except the clone in `_clone_repo()` goes through `git_text()` and `git_bytes()`, which run
`git -C <repo> ...` with `check=True` and `capture_output=True`. A failing command raises
`subprocess.CalledProcessError`, and its stderr is not printed. `ref_exists()` wraps `git rev-parse --verify` and is
cached with `lru_cache` per repository and ref.

## Java collection

### Cloning and git access

`collect_java()` clones the repositories of one list file in parallel into a temporary directory, the same way
`collect_go()` does (see [Cloning](#cloning)), and keeps the clones that succeeded in the order of the list file. A
failed clone prints `WARNING: failed to clone <org>/<repo>: exit code <n>`, and the repository is left out. The clones
have no working tree; everything is read from git objects.

For each repository and branch, two git processes read all the `pom.xml` files at once:

```text
git ls-tree -r --name-only <ref>     # all file paths at the ref
git archive <ref> <pom paths>        # one tar stream with the selected pom.xml files
```

### Branch discovery and ref resolution

`get_lts_branches()` runs `git branch -a --list '*lts/*'`, strips the `remotes/origin/` prefix, and keeps the names that
start with `lts/`. The Java columns are the sorted union of these names across the readable repositories of the list
file, so a branch appears even if no repository yields a version on it. When the union is empty,
`_collect_java_from_clones()` prints `No lts/* branches found in Java repos.` and returns `None`.

`get_ref()` resolves a branch by trying `origin/<branch>` and then `<branch>` with `git rev-parse`, and raises
`RuntimeError` when neither exists. The `main` column always reads the branch `main`; there is no fallback to `master`.

### Repository kind detection

`is_monorepo()` reads the `pom.xml` files one directory below the root of the branch being collected, with
`git archive`. If any of these files has its own version (`_has_own_version()`), the repository is a monorepo of
libraries on that branch; otherwise it is a single-product repository. The check runs for every branch separately.

`_has_own_version()` scans the file line by line, skips the `<parent>` block, and returns `True` on the first line that
holds both `<version>` and `</version>`. It returns `False` once it reaches `<dependencies>`, `<dependencyManagement>`,
`<build>`, `<profiles>`, or `<reporting>`.

### pom.xml parsing

The script parses `pom.xml` as plain text and expects each tag on one line, as `<tag>value</tag>`. `extract_field()`
implements three rules:

- **`artifactId`:** the first occurrence outside the `<parent>` block.
- **`version`:** the first occurrence outside the `<parent>` block. It is read only from the root `pom.xml` of a
  module.
- **`groupId`:** the first literal value outside the `<parent>` block, skipping values that contain `${`, read up to
  the first `<dependencies>`, `<build>`, `<profiles>`, or `<reporting>`. When there is none, the `<groupId>` inside
  `<parent>` is used.

A `pom.xml` without an `artifactId` is skipped. An artifact without a `groupId` is listed as its `artifactId` alone.
`_read_artifact()` reports both cases as problems of the branch (see [Collection errors](#collection-errors)).

### Monorepo collection

`_collect_monorepo()` selects every path that ends with `pom.xml` and contains a `/`, at any depth, so the root
`pom.xml` is excluded. The first path component is the module name, and every `pom.xml` under it adds an artifact to
that module. The module version comes from `<module>/pom.xml`.

### Single-product collection

`_collect_product()` selects the root `pom.xml` and the `pom.xml` files exactly one directory below it. The module name
is the name of the clone directory. The version comes from the root `pom.xml`, and every selected file adds an artifact.

### Version computation

A version counts only when it contains `-SNAPSHOT`; otherwise the module has no version on that branch, and
`_module_version()` reports a missing version or a version without `-SNAPSHOT` as a problem of the branch. For an LTS
branch, `released_version()` removes the `-SNAPSHOT` suffix, converts the part after the last dot with `int()`, and
decrements it: `X.Y.N-SNAPSHOT` becomes `X.Y.(N-1)`. With `N` equal to 0 the result is `X.Y.-1`, and a part that is not
a number raises `ValueError`. For `main`, `collect_java_branch()` is called with `raw_version=True` and keeps the
`-SNAPSHOT` string unchanged.

### Merging, ordering, and errors

For each branch, `_collect_java_from_clones()` merges the per-repository results into one dictionary keyed by module
name, so a later repository overwrites an earlier one with the same module name. Artifacts are accumulated across all
LTS branches and `main`, so a module row lists every artifact seen on any branch. The artifacts of each module are also
kept per branch and for `main`, and only those get the module's version in that column and in that export file.

`collect_java_branch()` returns the modules of the branch and the list of problems found while reading them.
`_collect_java_branch_or_record()` prints and records each problem (see [Collection errors](#collection-errors)). It
leaves the cells of that repository and branch empty in two cases. A missing branch raises `RuntimeError` in
`get_ref()` and is not an error. A git failure raises `subprocess.CalledProcessError`, prints
`WARNING: failed to read branch <branch> of <org>/<repo>`, and is recorded. Other exceptions are not caught: a version
that `released_version()` cannot convert raises `ValueError` and stops the script.

Before collecting, `_readable_java_repos()` lists the `lts/*` branches of every clone. A repository whose
`git branch` fails prints `WARNING: failed to read <org>/<repo>`, is recorded, and is left out.

An empty list file prints `No repos found in Java repos file.`, is recorded, and returns `None`.

Modules are ordered by the position of a repository with the same name in the list file. Modules whose name matches no
repository, such as the modules of a monorepo, come after them in the order they were first found. Artifacts within a
module are sorted alphabetically.

## Go collection

### Cloning

`collect_go()` clones the repositories of one list file with `_clone_repo()`, in parallel, with
`ThreadPoolExecutor(max_workers=8)`, into a temporary directory that is deleted when collection ends. Each clone
fetches history and tags with no working tree. File contents are left out of the clone, and git fetches the few it
needs, such as `go.mod`, on demand:

```text
git clone --filter=blob:none --no-checkout https://x-token-auth:<GH_TOKEN>@github.com/<org>/<repo>.git
```

The token is read from the `GH_TOKEN` environment variable. When it is empty, `main()` prints
`WARNING: GH_TOKEN not set; repo cloning may fail` and clones without a token. Java clones use the same token.

### Module discovery

`_collect_one_go_repo()` discovers modules separately on every ref it reports: `origin/<branch>` for each LTS branch,
and the main ref (`main_ref`), which is `origin/main`, or `origin/master` when `main` does not exist.

On each ref, `_find_go_modules()` lists all paths with `git ls-tree -r --name-only`, keeps every `go.mod` without
filtering, and sorts them by depth. For each one it reads the file with `git show <ref>:<path>` and takes the value of
the `module` directive. The subdirectory of the `go.mod` on that ref is used for tag matching on the same ref.

The modules of a repository are the union of the module paths found on all refs. A module path gets a version only on
the refs that declare it, so a path that changed between branches produces one entry per path. A repository with no
`go.mod` on any ref returns no entries and is left out of the tab.

### Tag selection

`_latest_semver_tag()` lists the tags reachable from a ref in descending version order:

```text
git tag --merged <ref> --sort=-version:refname
```

For a root module it returns the first tag that starts with `v` followed by a digit. For a module in `<subdir>`, it
returns the first tag that starts with `<subdir>/v` followed by a digit, with the `<subdir>/` prefix removed. A failing
`git tag` is not caught here: `_collect_one_go_repo()` records it as a failed read of that branch. With
the default git configuration, `version:refname` sorts a pre-release such as `v1.2.0-rc1` above `v1.2.0`, so a
pre-release tag can be selected.

`_collect_one_go_repo()` passes the major version of the module path to `_latest_semver_tag()`. `_module_major()`
reads it from a `/vN` suffix with `N` of 2 or more, and then only tags whose version part starts with `vN.` match. A
path without such a suffix gets no major version and matches any tag, so Go services whose paths have no suffix keep
their `v2.*` tags. When a module with a major version has no matching tag on a ref, its version on that ref is the
`NOT_PUBLISHED` placeholder, `not published yet`. A module without a major version and without a tag gets no version
on that ref.

The LTS branches of a repository are the ones `get_lts_branches()` finds in the clone, queried as `origin/<branch>`.
The `main` column uses the main ref.

### Merging, ordering, and errors

The Go columns are the sorted union of the branches on which at least one module has a tag. A branch with no matching
tag in any repository of the list file gets no column, even when some module has the `NOT_PUBLISHED` placeholder on it.

Repositories are ordered by their position in the list file. Modules within a repository are ordered by the depth of
their `go.mod`, then by the path of the `go.mod`, and then by module path. The `go.mod` location comes from the first
LTS branch in text order that declares the module, or from the main ref when no LTS branch does.

Versions are keyed by module path, so two repositories that declare the same module path overwrite each other's
versions.

A failed clone prints `WARNING: failed to clone <org>/<repo>: exit code <n>`, and any other exception while reading a
clone prints `WARNING: failed to collect data from <org>/<repo>: <error>`. An exception that escapes the worker prints
`WARNING: unexpected error for <org>/<repo>: <error>`. In each case the repository is left out and the failure is
recorded, as is a repository with no `go.mod` on any ref and an empty list file (see
[Collection errors](#collection-errors)).

`_find_go_modules()` and `_latest_semver_tag()` let a git failure through. `_collect_one_go_repo()` catches it for that
ref, prints `WARNING: failed to read branch <branch> of <org>/<repo>`, records it, and goes on with the other refs. The
failed ref contributes no module and no version, even for modules whose tag lookup succeeded. A repository whose refs
failed to read is not also recorded as having no `go.mod`.

## Collection errors

`record_error()` appends one line to a module-level list for each problem that loses data. Each line comes from a fixed
template that holds only the tab name, the repository, the branch, a `pom.xml` path, a module name, and a version, so
git error messages and the clone URL with the token never reach it:

| Situation | Line |
|-----------|------|
| A repository cannot be cloned | `<tab>: <org>/<repo>: failed to clone the repository` |
| git fails to read a branch of a repository | `<tab>: <org>/<repo>: failed to read branch <branch>` |
| A repository cannot be read after cloning: a Go repository, or `git branch` fails on a Java repository | `<tab>: <org>/<repo>: failed to read the repository` |
| A Java `pom.xml` has no `artifactId`; the artifact is left out | `<tab>: <org>/<repo>: branch <branch>: <path>: no artifactId in pom.xml` |
| A Java `pom.xml` has no `groupId`; the artifact is listed as its `artifactId` alone | `<tab>: <org>/<repo>: branch <branch>: <path>: no groupId in pom.xml` |
| A Java module has no root `pom.xml`, or its root `pom.xml` has an empty or no `<version>`; not recorded again when that `pom.xml` was already recorded for a missing `artifactId` | `<tab>: <org>/<repo>: branch <branch>: module <module>: no version found` |
| A Java module version has no `-SNAPSHOT` | `<tab>: <org>/<repo>: branch <branch>: module <module>: version <version> is not a -SNAPSHOT version` |
| A Go repository has no `go.mod` on any ref | `<tab>: <org>/<repo>: no go.mod found` |
| A list file has no repositories | `<tab>: no repositories in the config` |
| No cloned Java repository of a list file has an `lts/*` branch | `<tab>: no lts/* branches found` |

After collection, `main()` calls `write_errors_file()`. It writes the lines, sorted, to `errors.txt` in the directory of
the output HTML file, one per line, or deletes a leftover `errors.txt` when there are none. `generate_html()` reads
`errors.txt` and passes its lines to the template as `errors`.

## Data passed to the templates

`collect_java()` returns:

| Key             | Value |
|-----------------|-------|
| `branches`      | Sorted list of `lts/*` branch names. |
| `modules`       | Ordered list of module names. |
| `artifacts`     | Module name to sorted list of `groupId:artifactId`. |
| `versions`      | Branch name to a dictionary of module name to released version. |
| `main_versions` | Module name to the `-SNAPSHOT` version on `main`. |
| `branch_artifacts` | Branch name to a dictionary of module name to the set of `groupId:artifactId` on that branch. |
| `main_artifacts` | Module name to the set of `groupId:artifactId` on `main`. |
| `export_prefix` | `java_libs_` or `java_services_`, added by `main()`. |

`collect_go()` returns:

| Key             | Value |
|-----------------|-------|
| `branches`      | Sorted list of `lts/*` branch names. |
| `repos`         | Ordered list of repository names, without the organization. |
| `repo_modules`  | Repository name to the list of its module paths. |
| `versions`      | Branch name to a dictionary of module path to tag or `NOT_PUBLISHED`. |
| `main_versions` | Module path to the tag or `NOT_PUBLISHED` on the main ref. |
| `export_prefix` | `go_libs_` or `go_services_`, added by `main()`. |

## Export files

`write_java_export_files()` and `write_go_export_files()` write one file per LTS branch and one for `main` into the
directory of the output HTML file. The branch file name is `<export_prefix>` followed by the branch name with `/`
replaced by `_` and the `.txt` extension. The `main` file is `<export_prefix>main_snapshot.txt` for Java and
`<export_prefix>main.txt` for Go. The templates build the same names for the `↓ export` links.

Lines follow the module order of the table. A Java module contributes one `groupId:artifactId:version` line per
artifact listed for that branch in `branch_artifacts` or `main_artifacts`, and a Go module one `module/path@tag` line,
where the tag can be the `NOT_PUBLISHED` placeholder. Modules without a version are skipped. Every line, including the
last, ends with `\n`, and a list with no lines is an empty file.

## HTML rendering

`generate_html()` loads the templates from the script directory with `trim_blocks` and `lstrip_blocks` and passes the
four group dictionaries, any of which can be `None`, the generation time in UTC, the `NOT_PUBLISHED` placeholder as
`not_published`, and the lines of `errors.txt` as `errors`.

`report.html.j2` switches tabs with CSS only: one hidden radio input per tab and sibling selectors that show the
matching pane. The first tab with data is checked. When the page would have only one tab, the template renders its table
without the tab bar. `java-table.html.j2` and `go-table.html.j2` render one row per artifact or module and merge the
first cell of a module or repository with `rowspan`. `java-table.html.j2` shows the module version only for an artifact
present in `branch_artifacts` or `main_artifacts` for that column, and `—` for the rest. `go-table.html.j2` renders a
cell that holds `not_published` with the `unpub` class instead of the version badge. When `errors` is not empty,
`report.html.j2` adds a last tab, `Errors`, that shows the lines as preformatted text.

## Automation

The workflow `.github/workflows/lts-versions-report.yml` runs on the schedule `0 3 * * *` and on `workflow_dispatch`:

1. Checks out this repository into `infra`.
2. Installs `jinja2` and runs the script with all four list files and the output `_site/index.html`. The script
   clones the Java and Go repositories itself.
3. Deploys `_site/` with `peaceiris/actions-gh-pages` to the `lts-versions/` directory of the `gh-pages` branch, with
   `keep_files: false`. The action then runs `git rm -r` inside `lts-versions/` only, so files that the current run
   did not write, such as exports of a removed LTS branch, are deleted, and other content of the branch, such as
   `pr-report/`, stays.

The `GH_ACCESS_TOKEN` secret is passed to the script as `GH_TOKEN` and authenticates all clones.
The deployment uses the workflow's `GITHUB_TOKEN`.
