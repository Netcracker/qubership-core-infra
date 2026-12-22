"""CLI argument parsing and top-level preflight/publish orchestration."""
from __future__ import annotations

import argparse
import os
from pathlib import Path
import sys
import tempfile

from . import changelog, github_io, tagging

REPO_DEFAULT = "Netcracker/qubership-core-java-libs"


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Publish an aggregated GitHub Release for a Java libs code drop.")
    parser.add_argument("--repo", default=REPO_DEFAULT)
    parser.add_argument("--branch", required=True)
    parser.add_argument("--clone-dir", type=Path)
    parser.add_argument("--gavs-file", type=Path)
    parser.add_argument("--graph-file", type=Path, help="Optional dependency graph DOT file to attach.")
    parser.add_argument("--release-line", help="Quarterly release line YY.Q for main (for example, 27.1).")
    parser.add_argument(
        "--release-line-file",
        type=Path,
        help='Path to JSON file containing {"line": "YY.Q"} for main.',
    )
    parser.add_argument(
        "--lts-release",
        action="store_true",
        help="Tag the quarterly LTS cut on main as <YY.Q>.0 instead of <YY.Q>-M<N>.",
    )
    parser.add_argument(
        "--preflight",
        action="store_true",
        help="Validate branch, release-line, and remote <YY.Q>.0 tag conflict before maven-bulk-release-cli runs.",
    )
    parser.add_argument("--ref", default="HEAD", help="Git ref of the finished release run.")
    parser.add_argument("--pom-folders", help="Comma-separated list of module folders to inspect.")
    parser.add_argument(
        "--output-dir",
        type=Path,
        default=Path(tempfile.gettempdir()) / "java-libs-drop-release",
    )
    parser.add_argument("--workflow-run-url")
    parser.add_argument("--token", default=os.environ.get("GH_TOKEN") or os.environ.get("GITHUB_TOKEN") or "")
    parser.add_argument("--dry-run", action="store_true")
    return parser.parse_args(argv)


def _write_step_summary(lines: list[str], url: str | None = None) -> None:
    step_summary = os.environ.get("GITHUB_STEP_SUMMARY")
    if not step_summary:
        return
    with open(step_summary, "a", encoding="utf-8") as handle:
        if lines:
            handle.write("## Java libs code-drop GitHub Release\n\n")
            handle.write("\n".join(f"- {line}" for line in lines))
            handle.write("\n")
        if url:
            handle.write(f"\n[View release]({url})\n")


def run_preflight(args: argparse.Namespace, branch: str, release_line: str) -> int:
    """Check that `<YY.Q>.0` does not already exist on GitHub when `branch` is `main`."""
    if branch == "main":
        cut_tag = f"{release_line}.0"
        if github_io.remote_tag_exists(args.repo, cut_tag, args.token):
            raise ValueError(
                f"Remote tag {cut_tag!r} already exists in {args.repo}. "
                "Update .qubership/release-line.json before releasing on main."
            )
    print(f"Preflight OK: branch={branch}, release_line={release_line}, lts_release={args.lts_release}")
    return 0


def run_publish(args: argparse.Namespace, branch: str, release_line: str) -> int:
    """Render `body.md`, and without `--dry-run` push the drop tag and create the GitHub Release."""
    if args.clone_dir is None:
        raise ValueError("--clone-dir is required unless --preflight is set.")
    if args.gavs_file is None:
        raise ValueError("--gavs-file is required unless --preflight is set.")
    if not (args.clone_dir / ".git").exists():
        raise ValueError(f"Clone directory is not a git repository: {args.clone_dir}")

    gavs = changelog.parse_gavs_file(args.gavs_file)
    assets = [args.gavs_file]
    if args.graph_file is not None:
        if not args.graph_file.is_file():
            raise ValueError(f"Graph file not found: {args.graph_file}")
        assets.append(args.graph_file)

    target_sha = tagging.resolve_drop_target_sha(args.clone_dir, args.ref, gavs)
    drop_tag = tagging.resolve_drop_tag(args.clone_dir, branch, release_line, target_sha, lts_release=args.lts_release)
    pom_folders = [item.strip() for item in args.pom_folders.split(",") if item.strip()] if args.pom_folders else None
    modules = changelog.resolve_module_releases(args.clone_dir, target_sha, gavs, pom_folders=pom_folders)

    workflow_run_url = args.workflow_run_url
    if not workflow_run_url:
        server, gh_repo, run_id = (
            os.environ.get("GITHUB_SERVER_URL"),
            os.environ.get("GITHUB_REPOSITORY"),
            os.environ.get("GITHUB_RUN_ID"),
        )
        if server and gh_repo and run_id:
            workflow_run_url = f"{server.rstrip('/')}/{gh_repo}/actions/runs/{run_id}"

    body = changelog.render_body(
        repo_slug=args.repo,
        branch=branch,
        drop_tag=drop_tag,
        modules=modules,
        workflow_run_url=workflow_run_url,
    )
    args.output_dir.mkdir(parents=True, exist_ok=True)
    body_path = args.output_dir / "body.md"
    body_path.write_text(body, encoding="utf-8")

    title = f"Core Java Libs {drop_tag}" if branch == "main" else f"Core Java Libs {drop_tag} ({branch})"
    summary_lines = [
        f"Drop tag: `{drop_tag}`",
        f"Title: {title}",
        f"Target SHA: `{target_sha}`",
        f"Modules: {len(modules)}",
        f"Mark as latest: {branch == 'main'}",
        f"Body file: `{body_path}`",
        f"Assets: {', '.join(f'`{asset.name}`' for asset in assets)}",
    ]
    print("\n".join(summary_lines))
    _write_step_summary(summary_lines)

    if args.dry_run:
        print("Dry run: drop tag and GitHub Release were not created.")
        return 0
    if not args.token:
        raise ValueError("GH_TOKEN or --token is required when --dry-run is not set.")
    if github_io.release_exists(args.repo, drop_tag, args.token):
        print(f"Release {drop_tag} already exists in {args.repo}; skipping create.")
        return 0

    github_io.ensure_and_push_tag(args.clone_dir, drop_tag, target_sha, branch)
    url = github_io.publish_release(
        repo_slug=args.repo,
        branch=branch,
        drop_tag=drop_tag,
        title=title,
        body_path=body_path,
        assets=assets,
        token=args.token,
    )
    print(url)
    _write_step_summary([], url=url)
    return 0


def main(argv: list[str] | None = None) -> int:
    try:
        args = parse_args(argv)
        branch = args.branch.strip()
        release_line = tagging.resolve_release_line(
            branch,
            release_line=args.release_line,
            release_line_file=args.release_line_file,
            lts_release=args.lts_release,
        )
        if args.preflight:
            return run_preflight(args, branch, release_line)
        return run_publish(args, branch, release_line)
    except (ValueError, RuntimeError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1
