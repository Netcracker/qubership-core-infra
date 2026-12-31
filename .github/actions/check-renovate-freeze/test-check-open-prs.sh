#!/usr/bin/env bash
set -euo pipefail

script_dir="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
target_script="${script_dir}/check-open-prs.sh"

tmp_dir="$(mktemp -d)"
trap 'rm -rf "${tmp_dir}"' EXIT

mkdir -p "${tmp_dir}/bin"
cat <<'EOF' > "${tmp_dir}/bin/gh"
#!/usr/bin/env bash
set -euo pipefail
if [[ " $* " != *" --paginate "* ]]; then
  echo "Expected gh api graphql --paginate" >&2
  exit 1
fi
printf '%s\n' "${FAKE_GH_RESPONSE}"
EOF
chmod +x "${tmp_dir}/bin/gh"

failures=0
case_failures=0

assert_eq() {
  local label="$1"
  local expected="$2"
  local actual="$3"
  if [ "${expected}" != "${actual}" ]; then
    printf 'FAIL [%s]: expected=%q actual=%q\n' "${label}" "${expected}" "${actual}" >&2
    case_failures=$((case_failures + 1))
  fi
}

assert_contains() {
  local label="$1"
  local needle="$2"
  local haystack="$3"
  if [[ "${haystack}" != *"${needle}"* ]]; then
    printf 'FAIL [%s]: expected substring=%q in actual=%q\n' "${label}" "${needle}" "${haystack}" >&2
    case_failures=$((case_failures + 1))
  fi
}

assert_not_contains() {
  local label="$1"
  local needle="$2"
  local haystack="$3"
  if [[ "${haystack}" == *"${needle}"* ]]; then
    printf 'FAIL [%s]: expected substring=%q to be absent from actual=%q\n' "${label}" "${needle}" "${haystack}" >&2
    case_failures=$((case_failures + 1))
  fi
}

run_case() {
  local name="$1"
  local fn="$2"
  case_failures=0
  "${fn}"
  if [ "${case_failures}" -eq 0 ]; then
    printf 'PASS: %s\n' "${name}"
  else
    printf 'FAIL: %s\n' "${name}" >&2
    failures=$((failures + 1))
  fi
}

invoke_script() {
  local response="$1"
  local branch="$2"
  local out_file="$3"
  local log_file="$4"
  set +e
  PATH="${tmp_dir}/bin:${PATH}" \
    FAKE_GH_RESPONSE="${response}" \
    REPOSITORIES="owner/repo" \
    BRANCH="${branch}" \
    GITHUB_OUTPUT="${out_file}" \
    bash "${target_script}" > "${log_file}" 2>&1
  local status=$?
  set -e
  return "${status}"
}

test_fails_when_jq_cannot_iterate_graphql_error_response() {
  local out_file="${tmp_dir}/out_jq_err"
  local log_file="${tmp_dir}/log_jq_err"
  : > "${out_file}"

  local status=0
  invoke_script '{"errors":[{"message":"API rate limit exceeded"}]}' "main" "${out_file}" "${log_file}" || status=$?

  local log output
  log="$(cat "${log_file}")"
  output="$(cat "${out_file}")"

  assert_eq "exit code on GraphQL error response" "1" "${status}"
  assert_contains "error annotation" "::error::Failed to parse open PRs for owner/repo" "${log}"
  assert_eq "GITHUB_OUTPUT remains empty on parse error" "" "${output}"
}

test_fails_when_jq_receives_malformed_json() {
  local out_file="${tmp_dir}/out_bad_json"
  local log_file="${tmp_dir}/log_bad_json"
  : > "${out_file}"

  local status=0
  invoke_script '{malformed json' "main" "${out_file}" "${log_file}" || status=$?

  local log output
  log="$(cat "${log_file}")"
  output="$(cat "${out_file}")"

  assert_eq "exit code on malformed JSON" "1" "${status}"
  assert_contains "error annotation" "::error::Failed to parse open PRs for owner/repo" "${log}"
  assert_eq "GITHUB_OUTPUT remains empty on malformed JSON" "" "${output}"
}

test_succeeds_when_open_prs_list_is_empty() {
  local out_file="${tmp_dir}/out_empty"
  local log_file="${tmp_dir}/log_empty"
  : > "${out_file}"

  local status=0
  invoke_script '{"data":{"repository":{"pullRequests":{"nodes":[]}}}}' "main" "${out_file}" "${log_file}" || status=$?

  local output
  output="$(cat "${out_file}")"

  assert_eq "exit code on valid empty PR list" "0" "${status}"
  assert_eq "GITHUB_OUTPUT problem is empty" "problem=" "${output}"
}

test_reports_only_auto_merge_pr_on_target_branch() {
  local out_file="${tmp_dir}/out_active"
  local log_file="${tmp_dir}/log_active"
  : > "${out_file}"

  local payload
  payload='{
    "data": {
      "repository": {
        "pullRequests": {
          "nodes": [
            {"url":"https://github.com/owner/repo/pull/1","baseRefName":"main","title":"chore: manual","autoMergeRequest":null},
            {"url":"https://github.com/owner/repo/pull/2","baseRefName":"lts/26.1","title":"chore: other branch","autoMergeRequest":{"enabledAt":"2026-01-01T00:00:00Z"}},
            {"url":"https://github.com/owner/repo/pull/3","baseRefName":"main","title":"chore: matching","autoMergeRequest":{"enabledAt":"2026-01-01T00:00:00Z"}}
          ]
        }
      }
    }
  }'

  local status=0
  invoke_script "${payload}" "main" "${out_file}" "${log_file}" || status=$?

  local output
  output="$(cat "${out_file}")"

  assert_eq "exit code when matching auto-merge PR found" "0" "${status}"
  assert_contains "hint includes PR-URL placeholder" "gh pr merge <PR-URL> --disable-auto" "${output}"
  assert_contains "matching PR reported" "https://github.com/owner/repo/pull/3 [main] chore: matching" "${output}"
  assert_not_contains "manual PR excluded" "pull/1" "${output}"
  assert_not_contains "other branch PR excluded" "pull/2" "${output}"
}

test_reports_auto_merge_pr_on_second_graphql_page() {
  local out_file="${tmp_dir}/out_paginated"
  local log_file="${tmp_dir}/log_paginated"
  : > "${out_file}"

  local payload
  payload='{"data":{"repository":{"pullRequests":{"nodes":[{"url":"https://github.com/owner/repo/pull/10","baseRefName":"main","title":"chore: page 1 manual","autoMergeRequest":null}]}}}}
{"data":{"repository":{"pullRequests":{"nodes":[{"url":"https://github.com/owner/repo/pull/11","baseRefName":"main","title":"chore: page 2 auto","autoMergeRequest":{"enabledAt":"2026-01-01T00:00:00Z"}}]}}}}'

  local status=0
  invoke_script "${payload}" "main" "${out_file}" "${log_file}" || status=$?

  local output
  output="$(cat "${out_file}")"

  assert_eq "exit code on paginated GraphQL response" "0" "${status}"
  assert_contains "second page PR reported" "https://github.com/owner/repo/pull/11 [main] chore: page 2 auto" "${output}"
  assert_not_contains "first page manual PR excluded" "pull/10" "${output}"
}

test_renovate_config_automerge_and_freeze_invariants() {
  local repo_root
  repo_root="$(cd "${script_dir}/../../.." && pwd)"

  local lts_rules="${repo_root}/renovate/lts/common-rules.json"
  local main_cfg="${repo_root}/renovate-core-config.json"
  local lts_cfg="${repo_root}/renovate-core-lts-config.json"

  local automerge_idx vuln_idx
  automerge_idx="$(jq '[.packageRules | to_entries[] | select(.value.matchManagers == ["maven"] and .value.matchUpdateTypes == ["minor", "patch"] and .value.automerge == true) | .key] | first // -1' "${lts_rules}")"
  vuln_idx="$(jq '[.packageRules | to_entries[] | select(.value.matchManagers == ["maven"] and .value.matchJsonata == ["isVulnerabilityAlert = true"] and .value.matchUpdateTypes == ["minor", "major"] and .value.automerge == false) | .key] | first // -1' "${lts_rules}")"

  assert_eq "LTS vulnerability rule overrides Maven automerge rule" "true" "$([ "${automerge_idx}" -ge 0 ] && [ "${vuln_idx}" -gt "${automerge_idx}" ] && echo true || echo false)"

  local main_last_extend lts_last_extend
  main_last_extend="$(jq -r '.packageRules[] | select(.matchBaseBranches? != null) | .extends[-1]' "${main_cfg}" | sort -u | tr '\n' ' ' | xargs)"
  lts_last_extend="$(jq -r '.packageRules[] | select(.matchBaseBranches? != null) | .extends[-1]' "${lts_cfg}" | sort -u | tr '\n' ' ' | xargs)"

  assert_eq "renovate-core-config branches end with automerge-freeze" "github>Netcracker/qubership-core-infra//renovate/automerge-freeze" "${main_last_extend}"
  assert_eq "renovate-core-lts-config branches end with automerge-freeze" "github>Netcracker/qubership-core-infra//renovate/automerge-freeze" "${lts_last_extend}"
}

run_case "fails when jq cannot iterate GraphQL error response" test_fails_when_jq_cannot_iterate_graphql_error_response
run_case "fails when jq receives malformed JSON" test_fails_when_jq_receives_malformed_json
run_case "succeeds when open PRs list is empty" test_succeeds_when_open_prs_list_is_empty
run_case "reports only auto-merge PR on target branch" test_reports_only_auto_merge_pr_on_target_branch
run_case "reports auto-merge PR on second GraphQL page" test_reports_auto_merge_pr_on_second_graphql_page
run_case "renovate config automerge and freeze ordering invariants hold" test_renovate_config_automerge_and_freeze_invariants

if [ "${failures}" -gt 0 ]; then
  printf '%d test(s) failed.\n' "${failures}" >&2
  exit 1
fi
printf 'All tests passed.\n'
