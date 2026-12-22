"""Release-line config, drop-tag numbering, and target-commit anchoring."""
from __future__ import annotations

import json
from pathlib import Path
import re

from . import github_io

SEMVER_RE = re.compile(r"^(\d+)\.(\d+)\.(\d+)$")
RELEASE_LINE_RE = re.compile(r"^\d+\.\d+$")
LTS_BRANCH_RE = re.compile(r"^lts/(\d+\.\d+)$")
SWITCH_SNAPSHOT_PREFIX = "switch inter-module deps to snapshot"
PREPARE_NEXT_MSG = "[maven-release-plugin] prepare for next development iteration"


def read_release_line_file(path: Path) -> str:
    """Read the `YY.Q` release line from a JSON file containing `{"line": "YY.Q"}`."""
    if not path.is_file():
        raise ValueError(f"Release line file not found: {path}")
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise ValueError(f"Invalid JSON in {path}: {exc}") from exc
    if not isinstance(payload, dict) or not isinstance(payload.get("line"), str):
        raise ValueError(f"Missing string field 'line' in {path}; expected {{\"line\": \"YY.Q\"}}.")
    line = payload["line"].strip()
    if not RELEASE_LINE_RE.match(line):
        raise ValueError(f"Invalid release line {line!r} in {path}; expected YY.Q (for example, 27.1).")
    return line


def resolve_release_line(
    branch: str,
    *,
    release_line: str | None = None,
    release_line_file: Path | None = None,
    lts_release: bool = False,
) -> str:
    """Resolve the `YY.Q` release line for `main` or `lts/<YY.Q>`."""
    cleaned = branch.strip()
    lts_match = LTS_BRANCH_RE.match(cleaned)
    if lts_match:
        if lts_release:
            raise ValueError(f"--lts-release can only be used with --branch 'main', got {cleaned!r}.")
        branch_line = lts_match.group(1)
        if release_line is not None and release_line.strip() != branch_line:
            raise ValueError(
                f"--release-line {release_line!r} does not match --branch {cleaned!r} (expected {branch_line!r})."
            )
        return branch_line

    if cleaned != "main":
        raise ValueError(f"Unsupported --branch {cleaned!r}; expected 'main' or 'lts/YY.Q'.")

    if release_line is not None:
        candidate = release_line.strip()
        if not RELEASE_LINE_RE.match(candidate):
            raise ValueError(f"Invalid --release-line {release_line!r}; expected YY.Q (for example, 27.1).")
        return candidate
    if release_line_file is not None:
        return read_release_line_file(release_line_file)
    raise ValueError("Either --release-line or --release-line-file is required when --branch is 'main'.")


def resolve_drop_tag(
    repo: Path,
    branch: str,
    release_line: str,
    target_sha: str,
    *,
    lts_release: bool = False,
) -> str:
    """Return `<release_line>.0` when `lts_release` is set, or reuse/increment the branch drop tag for `target_sha`.

    Raises `ValueError` on `main` if `<release_line>.0` already exists on another commit (or on any
    commit when `lts_release` is `False`).
    """
    if lts_release:
        if branch != "main":
            raise ValueError(f"--lts-release can only be used with --branch 'main', got {branch!r}.")
        cut_tag = f"{release_line}.0"
        existing = github_io.run_cmd(
            ["git", "-C", str(repo), "rev-parse", "--verify", f"refs/tags/{cut_tag}^{{commit}}"],
            check=False,
        )
        if existing.returncode == 0 and existing.stdout.strip() != target_sha:
            raise ValueError(
                f"Tag {cut_tag!r} already points to {existing.stdout.strip()[:9]}, expected {target_sha[:9]}. "
                "Update .qubership/release-line.json before cutting the next quarterly release."
            )
        return cut_tag

    if branch == "main":
        cut_tag = f"{release_line}.0"
        existing_cut = github_io.run_cmd(
            ["git", "-C", str(repo), "rev-parse", "--verify", f"refs/tags/{cut_tag}^{{commit}}"],
            check=False,
        )
        if existing_cut.returncode == 0:
            raise ValueError(
                f"Tag {cut_tag!r} already exists ({existing_cut.stdout.strip()[:9]}). "
                "Update .qubership/release-line.json before releasing the next milestone on main."
            )
        tag_re = re.compile(rf"^{re.escape(release_line)}-M(\d+)$")
        fmt = f"{release_line}-M{{n}}"
    elif LTS_BRANCH_RE.match(branch):
        tag_re = re.compile(rf"^{re.escape(release_line)}\.(\d+)$")
        fmt = f"{release_line}.{{n}}"
    else:
        raise ValueError(f"Unsupported --branch {branch!r}; expected 'main' or 'lts/YY.Q'.")

    max_num = 0
    matching_same_commit: list[tuple[int, str]] = []
    for raw_tag in github_io.git(repo, "tag", "-l").splitlines():
        tag = raw_tag.strip()
        match = tag_re.match(tag)
        if not match:
            continue
        num = int(match.group(1))
        max_num = max(max_num, num)
        tag_sha = github_io.git(repo, "rev-parse", "--verify", f"refs/tags/{tag}^{{commit}}").strip()
        if tag_sha == target_sha:
            matching_same_commit.append((num, tag))

    if matching_same_commit:
        matching_same_commit.sort()
        return matching_same_commit[-1][1]
    return fmt.format(n=max_num + 1)


def resolve_drop_target_sha(
    repo: Path,
    ref: str,
    gavs: dict[tuple[str, str], str] | None = None,
) -> str:
    """Return the commit SHA the drop tag points to, anchored to the release train rather than later branch commits."""
    ref_sha = github_io.git(repo, "rev-parse", "--verify", f"{ref}^{{commit}}").strip()
    if gavs:
        # Anchor to the newest released module tag reachable from ref so commits merged after
        # maven-bulk-release-cli finishes cannot move the drop tag onto unreleased code.
        tag_shas: set[str] = set()
        for (_, artifact_id), version in gavs.items():
            if not SEMVER_RE.match(version):
                continue
            check = github_io.run_cmd(
                ["git", "-C", str(repo), "rev-parse", "--verify", f"refs/tags/{artifact_id}-{version}^{{commit}}"],
                check=False,
            )
            if check.returncode != 0:
                continue
            tag_sha = check.stdout.strip()
            ancestor = github_io.run_cmd(
                ["git", "-C", str(repo), "merge-base", "--is-ancestor", tag_sha, ref_sha],
                check=False,
            )
            if ancestor.returncode == 0:
                tag_shas.add(tag_sha)

        if tag_shas:
            prev_sha: str | None = None
            prev_subject = ""
            for line in github_io.git(repo, "log", "--first-parent", "--format=%H%x1f%s", ref_sha).splitlines():
                sha, subject = line.split("\x1f", 1)
                if sha in tag_shas:
                    if prev_sha is not None and prev_subject.strip() == PREPARE_NEXT_MSG:
                        return prev_sha
                    return sha
                prev_sha = sha
                prev_subject = subject
            raise ValueError(
                f"None of the released module tags from --gavs-file lie on the --first-parent history of {ref_sha[:9]}."
            )

    subject = github_io.git(repo, "show", "--no-patch", "--format=%s", ref_sha).strip()
    if subject.lower().startswith(SWITCH_SNAPSHOT_PREFIX):
        return github_io.git(repo, "rev-parse", "--verify", f"{ref_sha}^").strip()
    return ref_sha
