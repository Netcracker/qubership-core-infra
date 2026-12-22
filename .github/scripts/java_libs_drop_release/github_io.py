"""Git and GitHub CLI subprocess wrappers."""
from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess

TAG_ACTOR_NAME = "github-actions[bot]"
TAG_ACTOR_EMAIL = "41898282+github-actions[bot]@users.noreply.github.com"


def run_cmd(
    cmd: list[str],
    *,
    cwd: Path | None = None,
    env: dict[str, str] | None = None,
    check: bool = True,
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        cmd,
        cwd=cwd,
        env=env,
        check=check,
        text=True,
        encoding="utf-8",
        errors="replace",
        capture_output=True,
    )


def git(repo: Path, *args: str) -> str:
    result = run_cmd(["git", "-C", str(repo), *args], check=False)
    if result.returncode != 0:
        detail = result.stderr.strip() or result.stdout.strip() or f"exit {result.returncode}"
        raise RuntimeError(f"git {' '.join(args)} failed in {repo}: {detail}")
    return result.stdout


def _gh_env(token: str) -> dict[str, str]:
    env = os.environ.copy()
    if token:
        env["GH_TOKEN"] = token
        env["GITHUB_TOKEN"] = token
    return env


def remote_tag_exists(repo_slug: str, tag: str, token: str) -> bool:
    """Return `True` if `refs/tags/<tag>` exists on GitHub for `repo_slug`."""
    result = run_cmd(
        ["gh", "api", f"repos/{repo_slug}/git/ref/tags/{tag}"],
        env=_gh_env(token),
        check=False,
    )
    if result.returncode == 0:
        expected_ref = f"refs/tags/{tag}"
        try:
            payload = json.loads(result.stdout)
        except json.JSONDecodeError as exc:
            raise RuntimeError(f"Unexpected JSON from gh api for tag {tag!r}: {exc}") from exc
        if isinstance(payload, dict):
            return payload.get("ref") == expected_ref
        if isinstance(payload, list):
            return any(isinstance(item, dict) and item.get("ref") == expected_ref for item in payload)
        return False
    detail = f"{result.stderr}\n{result.stdout}"
    if "404" in detail or "Not Found" in detail:
        return False
    raise RuntimeError(f"Failed to check remote tag {tag!r} in {repo_slug}: {detail.strip()}")


def release_exists(repo_slug: str, tag: str, token: str) -> bool:
    result = run_cmd(["gh", "release", "view", tag, "--repo", repo_slug], env=_gh_env(token), check=False)
    return result.returncode == 0


def ensure_and_push_tag(repo: Path, drop_tag: str, target_sha: str, branch: str) -> None:
    """Create `drop_tag` at `target_sha` when absent, verify it matches, and push it."""
    existing = run_cmd(
        ["git", "-C", str(repo), "rev-parse", "--verify", f"refs/tags/{drop_tag}^{{commit}}"],
        check=False,
    )
    if existing.returncode == 0:
        existing_sha = existing.stdout.strip()
        if existing_sha != target_sha:
            raise RuntimeError(
                f"Local tag {drop_tag!r} already points to {existing_sha[:9]}, expected {target_sha[:9]}."
            )
    else:
        git(
            repo,
            "-c",
            f"user.name={TAG_ACTOR_NAME}",
            "-c",
            f"user.email={TAG_ACTOR_EMAIL}",
            "tag",
            "-a",
            drop_tag,
            target_sha,
            "-m",
            f"Code drop {drop_tag} on {branch}",
        )
    git(repo, "push", "origin", f"refs/tags/{drop_tag}")


def publish_release(
    *,
    repo_slug: str,
    branch: str,
    drop_tag: str,
    title: str,
    body_path: Path,
    assets: list[Path],
    token: str,
) -> str:
    """Create the GitHub Release for `drop_tag`, attach `assets`, and return its URL."""
    cmd = [
        "gh",
        "release",
        "create",
        drop_tag,
        *(str(asset) for asset in assets),
        "--repo",
        repo_slug,
        "--title",
        title,
        "--notes-file",
        str(body_path),
        "--verify-tag",
        "--latest" if branch == "main" else "--latest=false",
    ]
    result = run_cmd(cmd, env=_gh_env(token), check=False)
    if result.returncode != 0:
        detail = result.stderr.strip() or result.stdout.strip() or f"exit {result.returncode}"
        raise RuntimeError(f"gh release create failed for {drop_tag}: {detail}")
    return result.stdout.strip() or f"https://github.com/{repo_slug}/releases/tag/{drop_tag}"
