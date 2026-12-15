# Backport merged pull requests

Apply one `backport:<branch>` label per destination to a pull request targeting
`main`. Use the exact branch name, for example `backport:lts/26.3`, `backport:26.4`
or `backport:release/2.5`. Create the labels in the repository as needed.
The backport action selects destinations directly from the current labels.

## Install

Add `.github/workflows/backport.yaml` to the consuming repository. Replace
`<commit-sha>` with the full commit SHA containing the reusable workflow.

```yaml
name: Backport

on:
  pull_request:
    types: [closed, labeled]
    branches: [main]

permissions:
  contents: write
  pull-requests: write

jobs:
  backport:
    uses: Netcracker/qubership-core-infra/.github/workflows/generic-backport.yaml@<commit-sha>
```

Under **Settings → Actions → General**, allow GitHub Actions to create pull
requests. The repository must allow the pinned actions and permit the workflow
to push `backport-*` branches. No personal token is required.

This caller is intended for same-repository PRs. Fork PR workflows can receive
a read-only token. Check [GitHub's token permissions](https://docs.github.com/en/actions/reference/workflows-and-actions/workflow-syntax#permissions)
before relying on backports from forks. CI on bot-created PRs may require
[workflow approval](https://docs.github.com/en/actions/how-tos/write-workflows/choose-when-workflows-run/trigger-a-workflow).

## Optional auto-merge

Auto-merge is off by default. To request squash auto-merge for new, non-draft
backports, add `with` to the caller job.

```yaml
jobs:
  backport:
    uses: Netcracker/qubership-core-infra/.github/workflows/generic-backport.yaml@<commit-sha>
    with:
      auto-merge: true
```

Enable **Allow auto-merge** and **Allow squash merging** in the consuming
repository. Configure required checks or reviews on the destination branches.
[GitHub auto-merge](https://docs.github.com/en/pull-requests/collaborating-with-pull-requests/incorporating-changes-from-a-pull-request/automatically-merging-a-pull-request)
waits for these requirements and is only available when a PR cannot merge
immediately. If GitHub declines the request, the action logs a warning and
leaves the PR open. A successful workflow run alone does not confirm auto-merge.
For a conflict draft, resolve the conflicts and enable auto-merge manually
after marking it ready for review.

## Behavior

- Before merge, add or remove labels to choose the targets. Closing without
  merging does nothing.
- After merge, add another label to request another backport. The workflow
  checks all current labels on each run and serializes runs per source PR.
- Each destination receives a separate PR from `backport-<number>-to-<branch>`.
  The action skips open PRs and empty cherry-picks. Remove a target label
  before closing an unwanted backport to prevent another attempt on later runs.
- The label pattern excludes `main`, and the action excludes the source head.
  A missing target fails the run. Check the source PR comments for details.
- A cherry-pick conflict creates a draft PR. Follow the instructions on that
  PR to resolve it. Review and merge each backport independently.
- The action posts a separate comment on the source PR for each successful
  or failed backport. Skipped targets produce no comment. Adding a label
  after merge leaves earlier comments unchanged.
