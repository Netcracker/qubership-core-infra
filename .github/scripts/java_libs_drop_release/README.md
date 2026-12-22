# Java Libs Code-Drop Release Publisher

Publishes one aggregated GitHub Release in `Netcracker/qubership-core-java-libs` for each non-dry-run execution of
`.github/workflows/maven-bulk-release-core-libs-monorepo.yml`.

## How It Works

1. **Preflight (`--preflight`)** — runs before `maven-bulk-release-cli`. Checks that `--branch` is `main` or
   `lts/YY.Q`, validates `--lts-release` (`main` only), reads `.qubership/release-line.json`, and fails on `main` if
   the quarterly cut tag `<YY.Q>.0` already exists on GitHub.
2. **Anchor target commit (`tagging.py`)** — locates the newest released module tag from `/tmp/gavs.txt` on
   `--first-parent` history (plus its immediate `[maven-release-plugin] prepare for next development iteration` commit
   when present), so later merges to the branch cannot move the drop tag.
3. **Select drop tag (`tagging.py`)** — computes the next tag for the branch and line (reusing an existing tag on the
   same target commit for idempotent retries).
4. **Build changelog (`changelog.py`)** — matches `/tmp/gavs.txt` against each module's root `pom.xml`, finds each
   module's previous tag via `git tag --merged <newTag>^{commit}^` with strict semver regex
   `^<rootArtifactId>-(\d+)\.(\d+)\.(\d+)$`, groups `--first-parent` commits excluding release-tool commits, and writes
   `body.md`.
5. **Tag and publish (`github_io.py`, `cli.py`)** — pushes the annotated drop tag and runs `gh release create` with
   `body.md`, `gavs.txt`, and `graph.dot`, passing `--latest=false` on `lts/**`.

## Tag Naming

| Branch | `ltsRelease` | Tag format | Marked `Latest` | Source of `YY.Q` |
| --- | --- | --- | --- | --- |
| `main` | `false` | `<YY.Q>-M<N>` (e.g. `27.1-M1`) | Yes (`--latest`) | `.qubership/release-line.json` |
| `main` | `true` | `<YY.Q>.0` (e.g. `27.1.0`) | Yes (`--latest`) | `.qubership/release-line.json` |
| `lts/YY.Q` | `false` | `<YY.Q>.<N>` (e.g. `26.4.1`) | No (`--latest=false`) | Branch name |

## Module Layout

- `cli.py` — CLI flags (`parse_args`), `run_preflight`, `run_publish`, `main`.
- `tagging.py` — release-line config parsing, target commit anchoring, and drop-tag selection.
- `changelog.py` — `gavs.txt` and `pom.xml` resolution, commit classification, and `body.md` rendering.
- `github_io.py` — `git` and `gh` subprocess helpers.
- `tests/` — unit and local-Git integration tests (`test_tagging.py`, `test_changelog.py`, `test_cli.py`).

## Local Dry-Run and Tests

Run the test suite from the repository root:

```bash
python3 -B -m unittest discover -s .github/scripts/java_libs_drop_release/tests -p "test_*.py" -v
```

Run a dry-run against a local full clone of `qubership-core-java-libs`:

```bash
PYTHONPATH=.github/scripts python3 -m java_libs_drop_release \
  --repo Netcracker/qubership-core-java-libs \
  --branch main \
  --clone-dir /path/to/qubership-core-java-libs \
  --gavs-file /path/to/gavs.txt \
  --release-line-file .qubership/release-line.json \
  --dry-run
```

## Recovery After Partial Failure

If `Publish code-drop GitHub Release` fails after `Run maven-bulk-release-cli` succeeds, do not click **Re-run job**
(that runs `maven-bulk-release-cli` again and publishes new module versions). Download `gavs.txt` and `graph.dot` from
the run's Actions artifacts, clone `qubership-core-java-libs` with full history and tags, and run (adding
`--lts-release` if the original run had `ltsRelease=true`):

```bash
GH_TOKEN=<token-with-contents-write> PYTHONPATH=.github/scripts python3 -m java_libs_drop_release \
  --repo Netcracker/qubership-core-java-libs \
  --branch <branch> \
  --clone-dir <full-clone-dir> \
  --gavs-file <gavs.txt> \
  --graph-file <graph.dot> \
  --release-line-file .qubership/release-line.json \
  --workflow-run-url <run-url>
```
