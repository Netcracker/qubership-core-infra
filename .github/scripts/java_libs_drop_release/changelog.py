"""Module discovery, commit classification, and release-body Markdown rendering."""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
import re
import xml.etree.ElementTree as ET

from . import github_io
from .tagging import SEMVER_RE, SWITCH_SNAPSHOT_PREFIX

TOOL_COMMIT_MARKERS = (
    "[maven-release-plugin]",
    "updating dependencies before release",
    SWITCH_SNAPSHOT_PREFIX,
)
CONVENTIONAL_RE = re.compile(r"^(?P<type>[A-Za-z]+)(?:\((?P<scope>[^)]+)\))?(?P<breaking>!)?:")
DEPS_SCOPE_RE = re.compile(r"^deps(?:-|$)", re.IGNORECASE)
BREAKING_FOOTER_RE = re.compile(r"^BREAKING[ -]CHANGE:", re.MULTILINE)
PR_REF_RE = re.compile(r"\(#(\d+)\)")

SECTION_ORDER = (
    ("breaking", "Breaking Changes"),
    ("feat", "Features"),
    ("fix", "Bug Fixes"),
    ("deps", "Dependencies"),
    ("other", "Other"),
)


@dataclass(frozen=True)
class Commit:
    """Commit metadata parsed from `git log`."""

    sha: str
    author_name: str
    author_email: str
    subject: str
    body: str


@dataclass(frozen=True)
class ModuleRelease:
    """Resolved release range and grouped commits for one monorepo module."""

    folder: str
    group_id: str
    artifact_id: str
    new_version: str
    new_tag: str
    prev_tag: str | None
    sha: str
    groups: dict[str, list[Commit]]

    @property
    def prev_version(self) -> str | None:
        return None if self.prev_tag is None else self.prev_tag.removeprefix(f"{self.artifact_id}-")

    @property
    def has_functional_changes(self) -> bool:
        return bool(self.groups["breaking"] or self.groups["feat"] or self.groups["fix"])

    @property
    def has_any_changes(self) -> bool:
        return any(self.groups.values())


def parse_gavs_file(gavs_file: Path) -> dict[tuple[str, str], str]:
    """Parse newline- or comma-separated `groupId:artifactId:version` entries."""
    if not gavs_file.is_file():
        raise ValueError(f"GAVs file not found: {gavs_file}")
    gavs: dict[tuple[str, str], str] = {}
    for raw_token in re.split(r"[\s,]+", gavs_file.read_text(encoding="utf-8")):
        token = raw_token.strip()
        if not token:
            continue
        parts = token.split(":")
        if len(parts) != 3 or not all(parts):
            raise ValueError(
                f"Invalid GAV entry {token!r} in {gavs_file}; expected groupId:artifactId:version."
            )
        gavs[(parts[0], parts[1])] = parts[2]
    if not gavs:
        raise ValueError(f"No GAV entries found in {gavs_file}.")
    return gavs


def parse_pom_ga(pom_xml: str, source: str) -> tuple[str, str]:
    """Extract `(groupId, artifactId)` from a root POM, falling back to `<parent>/<groupId>`."""
    try:
        root = ET.fromstring(pom_xml)
    except ET.ParseError as exc:
        raise ValueError(f"Invalid POM XML in {source}: {exc}") from exc

    def child_text(element: ET.Element, tag: str) -> str | None:
        for child in element:
            if child.tag.rsplit("}", 1)[-1] == tag and child.text and child.text.strip():
                return child.text.strip()
        return None

    artifact_id = child_text(root, "artifactId")
    group_id = child_text(root, "groupId")
    if group_id is None:
        for child in root:
            if child.tag.rsplit("}", 1)[-1] == "parent":
                group_id = child_text(child, "groupId")
                break
    if not group_id or not artifact_id:
        raise ValueError(f"Missing groupId or artifactId in {source}.")
    return group_id, artifact_id


def find_previous_tag(repo: Path, new_tag: str, artifact_id: str) -> str | None:
    """Return the highest `X.Y.Z` tag for `artifact_id` merged into `<newTag>^`, or `None`."""
    # Peel annotated Maven tags before taking first parent.
    parent_check = github_io.run_cmd(
        ["git", "-C", str(repo), "rev-parse", "--verify", f"{new_tag}^{{commit}}^"],
        check=False,
    )
    if parent_check.returncode != 0:
        return None
    parent_sha = parent_check.stdout.strip()
    tag_re = re.compile(rf"^{re.escape(artifact_id)}-(\d+)\.(\d+)\.(\d+)$")
    best: tuple[tuple[int, int, int], str] | None = None
    for tag in github_io.git(repo, "tag", "--merged", parent_sha).splitlines():
        match = tag_re.match(tag.strip())
        if not match:
            continue
        version = (int(match.group(1)), int(match.group(2)), int(match.group(3)))
        if best is None or version > best[0]:
            best = (version, tag.strip())
    return best[1] if best is not None else None


def is_tool_commit(subject: str) -> bool:
    lowered = subject.lower()
    return any(marker in lowered for marker in TOOL_COMMIT_MARKERS)


def classify_commit(commit: Commit) -> str:
    """Classify a non-tool commit into `breaking`, `feat`, `fix`, `deps`, or `other`."""
    match = CONVENTIONAL_RE.match(commit.subject)
    if (match and match.group("breaking")) or BREAKING_FOOTER_RE.search(commit.body):
        return "breaking"

    if "renovate[bot]" in commit.author_name.lower() or "renovate[bot]" in commit.author_email.lower():
        return "deps"

    if match:
        ctype = match.group("type").lower()
        scope = match.group("scope") or ""
        # Check dependency scopes before `fix` so `fix(deps):` stays under Dependencies.
        if ctype in {"chore", "fix", "build"} and DEPS_SCOPE_RE.match(scope):
            return "deps"
        if ctype == "feat":
            return "feat"
        if ctype in {"fix", "perf", "revert"}:
            return "fix"

    if commit.subject.lower().startswith("revert "):
        return "fix"
    return "other"


def collect_module_commits(repo: Path, prev_tag: str | None, new_tag: str, folder: str) -> dict[str, list[Commit]]:
    """Collect and classify `--first-parent` commits touching `folder` in `(prev_tag, new_tag]`."""
    rev_range = f"{prev_tag}..{new_tag}" if prev_tag else new_tag
    raw = github_io.git(
        repo,
        "log",
        "--first-parent",
        "--format=%H%x1f%an%x1f%ae%x1f%s%x1f%b%x1e",
        rev_range,
        "--",
        folder,
    )
    groups: dict[str, list[Commit]] = {key: [] for key, _ in SECTION_ORDER}
    for record in raw.split("\x1e"):
        cleaned = record.strip("\r\n")
        if not cleaned:
            continue
        fields = cleaned.split("\x1f", 4)
        if len(fields) != 5:
            continue
        commit = Commit(
            sha=fields[0].strip(),
            author_name=fields[1].strip(),
            author_email=fields[2].strip(),
            subject=fields[3].strip(),
            body=fields[4].strip(),
        )
        if not is_tool_commit(commit.subject):
            groups[classify_commit(commit)].append(commit)
    return groups


def resolve_module_releases(
    repo: Path,
    target_sha: str,
    gavs: dict[tuple[str, str], str],
    pom_folders: list[str] | None = None,
) -> list[ModuleRelease]:
    """Resolve all modules present in both `gavs` and `<folder>/pom.xml` at `target_sha`."""
    if pom_folders is not None:
        folders = sorted(pom_folders)
    else:
        paths = github_io.git(repo, "ls-tree", "-r", "--name-only", target_sha).splitlines()
        folders = sorted(p.split("/")[0] for p in paths if p.count("/") == 1 and p.endswith("/pom.xml"))

    releases: list[ModuleRelease] = []
    for folder in folders:
        pom_path = f"{folder}/pom.xml"
        pom_xml = github_io.git(repo, "show", f"{target_sha}:{pom_path}")
        group_id, artifact_id = parse_pom_ga(pom_xml, f"{target_sha}:{pom_path}")
        version = gavs.get((group_id, artifact_id))
        if version is None:
            continue
        if not SEMVER_RE.match(version):
            raise ValueError(
                f"Invalid release version {version!r} for {group_id}:{artifact_id} ({folder}); "
                "expected strict X.Y.Z."
            )
        new_tag = f"{artifact_id}-{version}"
        tag_check = github_io.run_cmd(
            ["git", "-C", str(repo), "rev-parse", "--verify", f"refs/tags/{new_tag}^{{commit}}"],
            check=False,
        )
        if tag_check.returncode != 0:
            raise ValueError(
                f"Expected release tag {new_tag!r} for {folder} ({group_id}:{artifact_id}) was not found."
            )
        tag_sha = tag_check.stdout.strip()
        ancestor = github_io.run_cmd(
            ["git", "-C", str(repo), "merge-base", "--is-ancestor", tag_sha, target_sha],
            check=False,
        )
        if ancestor.returncode != 0:
            raise ValueError(
                f"Release tag {new_tag!r} ({tag_sha[:9]}) is not an ancestor of drop target {target_sha[:9]}."
            )
        prev_tag = find_previous_tag(repo, new_tag, artifact_id)
        groups = collect_module_commits(repo, prev_tag, new_tag, folder)
        releases.append(
            ModuleRelease(
                folder=folder,
                group_id=group_id,
                artifact_id=artifact_id,
                new_version=version,
                new_tag=new_tag,
                prev_tag=prev_tag,
                sha=tag_sha,
                groups=groups,
            )
        )
    if not releases:
        raise ValueError(
            "No module root pom.xml coordinates matched the entries in --gavs-file "
            f"at {target_sha[:9]}."
        )
    return releases


def _format_commit(commit: Commit, repo_slug: str) -> str:
    subject = PR_REF_RE.sub(
        lambda m: f"([#{m.group(1)}](https://github.com/{repo_slug}/pull/{m.group(1)}))",
        commit.subject,
    )
    return f"- {subject} (`{commit.sha[:9]}`)"


def _format_summary_status(module: ModuleRelease) -> str:
    if module.has_functional_changes:
        parts = [f"{len(module.groups[k])} {k}" for k in ("breaking", "feat", "fix") if module.groups[k]]
        return ", ".join(parts)
    notes = []
    if module.groups["deps"]:
        n = len(module.groups["deps"])
        notes.append(f"{n} {'dep' if n == 1 else 'deps'}")
    if module.groups["other"]:
        notes.append(f"{len(module.groups['other'])} other")
    return f"No functional changes ({', '.join(notes)})" if notes else "No functional changes"


def render_body(
    *,
    repo_slug: str,
    branch: str,
    drop_tag: str,
    modules: list[ModuleRelease],
    workflow_run_url: str | None = None,
) -> str:
    """Render the GitHub Release Markdown body for a code drop."""
    lines = [f"Code drop of `{repo_slug.split('/')[-1]}` from `{branch}` (`{drop_tag}`)."]
    if workflow_run_url:
        lines.extend(["", f"Workflow run: {workflow_run_url}"])
    lines.extend(["", "| Module | Previous → New | Tag | Functional changes |", "| --- | --- | --- | --- |"])
    for module in modules:
        prev_label = f"`{module.prev_version}`" if module.prev_version else "initial"
        tag_link = f"[`{module.new_tag}`](https://github.com/{repo_slug}/tree/{module.new_tag})"
        lines.append(
            f"| `{module.folder}` | {prev_label} → `{module.new_version}` | {tag_link} | {_format_summary_status(module)} |"
        )

    modules_with_changes = [m for m in modules if m.has_any_changes]
    if not modules_with_changes:
        lines.extend(["", "No functional changes in any released module.", ""])
        return "\n".join(lines)

    lines.extend(["", "## Module changes"])
    for module in modules_with_changes:
        prev_label = f"`{module.prev_version}`" if module.prev_version else "initial"
        lines.extend(["", f"### `{module.folder}` ({prev_label} → `{module.new_version}`)"])
        if module.prev_tag:
            compare = f"{module.prev_tag}...{module.new_tag}"
            lines.extend(["", f"Compare: [`{compare}`](https://github.com/{repo_slug}/compare/{compare})"])
        if not module.has_functional_changes:
            lines.extend(["", "No functional changes."])
        for key, heading in SECTION_ORDER:
            commits = module.groups[key]
            if not commits:
                continue
            if key == "deps":
                lines.extend(["", "<details>", f"<summary>{heading} ({len(commits)})</summary>", ""])
                lines.extend(_format_commit(commit, repo_slug) for commit in commits)
                lines.extend(["", "</details>"])
            else:
                lines.extend(["", f"#### {heading}", ""])
                lines.extend(_format_commit(commit, repo_slug) for commit in commits)

    lines.append("")
    return "\n".join(lines)
