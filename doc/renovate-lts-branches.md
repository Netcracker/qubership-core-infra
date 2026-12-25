# Renovate for LTS branches

Renovate updates two kinds of versions in LTS branches, and each kind has its own configuration in `main`:

- Dependencies of the libraries. Renovate updates the branches that are listed in `renovate-branch-mapping.json`. The
  list is the same for all repositories that extend this file. A repository without one of the branches is not affected.
- Reference versions: the Spring and Quarkus versions in `dependencies/` of this repository. Renovate updates them in
  every `lts/<major>.<minor>` branch, connected or not. The rules are in `renovate-frameworks-config.json`.

Security updates of the reference versions and GitHub Actions in this repository are an exception to these rules:
Renovate can propose them in LTS branches without a wait, including minor and major versions.

## Connect an LTS branch

The steps use `lts/26.4` as an example. Keep the order: a link to a file that does not exist stops Renovate in every
repository that extends `renovate-branch-mapping.json`, including updates of `main`.

1. Create the `lts/26.4` branch in this repository, if it does not exist. Renovate starts to propose patch updates of
   its reference versions.
2. In that branch, set the reference versions to the versions that `lts/26.4` of
   [qubership-core-java-libs](https://github.com/Netcracker/qubership-core-java-libs) uses:

   - `spring.boot.version` and `spring-cloud.version` in `dependencies/spring-dependencies/pom.xml`
   - `quarkus.version` in `dependencies/quarkus-dependencies/pom.xml`

3. In the same branch, create `.github/config/renovate-exceptions.yml` with the version limits of this branch. If the
   file came from `main`, replace its content: the limits of `main` do not apply here. If there are no limits, the file
   still has to exist:

   ```yaml
   packageRules: []
   ```

   `allowedVersions` in this file replaces the "patch updates only" limit for the package, so specify the whole allowed
   range. For example, `/^3\.6\./` keeps the package on 3.6.x, while `!/^3\.6\.0$/` also allows 3.7.0.

4. Delete the files that Renovate no longer uses in this branch, if they are there: `.github/config/renovate.yml`,
   `.github/workflows/renovate.yml`, `renovate-core-config.json`, and `renovate-frameworks-config.json`.
5. Run the [Generate renovate config](https://github.com/Netcracker/qubership-core-infra/actions/workflows/renovate.yml)
   workflow from `main` with `branch` set to `lts/26.4` and `dry-run` selected. Check the rules in the `renovate-rules`
   artifact.
6. Run the workflow again without `dry-run`. It commits `renovate-rules.json` to `lts/26.4`.
7. Open a pull request to `main` that changes `renovate-branch-mapping.json`. Add `"lts/26.4"` to `baseBranchPatterns`
   and this rule to the end of `packageRules`:

   ```json
   {
     "matchBaseBranches": ["lts/26.4"],
     "extends": ["github>Netcracker/qubership-core-infra:renovate-rules#lts/26.4"]
   }
   ```

8. Merge the pull request only after the `Validate Renovate files` check passes. The check fails if a linked file does
   not exist.

## Update the rules of a connected branch

Run the workflow from `main` for the branch after any of these changes:

| Change | Run the workflow for |
| --- | --- |
| A reference version in `dependencies/` of a branch | That branch |
| `.github/config/renovate-exceptions.yml` of a branch | That branch |
| `.github/config/renovate-lts-common-rules.yml` in `main` | Every connected LTS branch |
| `.github/config/renovate-main-common-rules.yml` in `main` | `main` |

## Disconnect an LTS branch

1. Open a pull request to `main` that makes two changes:

   - In `renovate-branch-mapping.json`, remove the branch from `baseBranchPatterns`, together with its rule.
   - In `renovate-frameworks-config.json`, narrow the LTS pattern in `baseBranchPatterns` so that it does not match the
     branch. For example, `/^lts\\/2[6-9]\\.\\d+$/` excludes all `lts/25.x` branches. Skip this change if you delete the
     branch in this repository.

2. After the merge, close the Renovate pull requests to this branch that are still open, in the libraries and in this
   repository.

To connect the branch again, revert the change of the LTS pattern and start from step 5 of
[Connect an LTS branch](#connect-an-lts-branch).
