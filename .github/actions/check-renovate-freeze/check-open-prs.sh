#!/usr/bin/env bash
set -euo pipefail

query='query($owner: String!, $name: String!, $endCursor: String) {
  repository(owner: $owner, name: $name) {
    pullRequests(states: OPEN, first: 100, after: $endCursor) {
      pageInfo { hasNextPage endCursor }
      nodes {
        url
        baseRefName
        title
        autoMergeRequest { enabledAt }
      }
    }
  }
}'

active_prs=()
IFS=',' read -ra repo_list <<< "${REPOSITORIES}"
for raw_repo in "${repo_list[@]}"; do
  repo="$(echo "${raw_repo}" | xargs)"
  if [ -z "${repo}" ]; then
    continue
  fi
  if [[ ! "${repo}" =~ ^[A-Za-z0-9._-]+/[A-Za-z0-9._-]+$ ]]; then
    echo "::error::Invalid repository identifier '${repo}' (expected owner/repo)"
    exit 1
  fi
  owner="${repo%%/*}"
  name="${repo#*/}"
  response="$(gh api graphql --paginate -f owner="${owner}" -f name="${name}" -f query="${query}")"
  if ! matches="$(jq -r --arg branch "${BRANCH}" '
    .data.repository.pullRequests.nodes[]
    | select(.autoMergeRequest != null)
    | select($branch == "" or .baseRefName == $branch)
    | "\(.url) [\(.baseRefName)] \(.title)"
  ' <<< "${response}")"; then
    echo "::error::Failed to parse open PRs for ${repo}"
    exit 1
  fi

  while IFS= read -r line; do
    if [ -n "${line}" ]; then
      active_prs+=("${line}")
    fi
  done <<< "${matches}"
done

if [ "${#active_prs[@]}" -gt 0 ]; then
  pr_list="$(printf '%s; ' "${active_prs[@]}")"
  {
    echo "problem<<EOF"
    echo "Open PRs with active GitHub auto-merge found (disable via 'gh pr merge <PR-URL> --disable-auto'): ${pr_list%; }"
    echo "EOF"
  } >> "${GITHUB_OUTPUT}"
else
  echo "No open PRs with active GitHub auto-merge found in: ${REPOSITORIES}${BRANCH:+ (branch: ${BRANCH})}."
  echo "problem=" >> "${GITHUB_OUTPUT}"
fi
