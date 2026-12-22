"""Shared Git repo and GitHub CLI test helpers."""
from __future__ import annotations

from pathlib import Path
import subprocess
import sys

SCRIPTS_DIR = Path(__file__).resolve().parents[2]
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))


def git(repo: Path, *args: str) -> str:
    result = subprocess.run(
        ["git", "-C", str(repo), *args],
        check=True,
        text=True,
        encoding="utf-8",
        capture_output=True,
    )
    return result.stdout.strip()


def init_repo(path: Path) -> None:
    path.mkdir(parents=True, exist_ok=True)
    git(path, "init", "-b", "main")
    git(path, "config", "user.name", "Test Author")
    git(path, "config", "user.email", "test@example.com")


def write_pom(
    repo: Path,
    folder: str,
    group_id: str,
    artifact_id: str,
    version: str,
    *,
    use_parent: bool = False,
) -> None:
    pom_path = repo / folder / "pom.xml"
    pom_path.parent.mkdir(parents=True, exist_ok=True)
    if use_parent:
        content = (
            '<project xmlns="http://maven.apache.org/POM/4.0.0">\n'
            "  <parent>\n"
            f"    <groupId>{group_id}</groupId>\n"
            "    <artifactId>root-parent</artifactId>\n"
            "    <version>1.0.0</version>\n"
            "  </parent>\n"
            f"  <artifactId>{artifact_id}</artifactId>\n"
            f"  <version>{version}</version>\n"
            "</project>\n"
        )
    else:
        content = (
            '<project xmlns="http://maven.apache.org/POM/4.0.0">\n'
            f"  <groupId>{group_id}</groupId>\n"
            f"  <artifactId>{artifact_id}</artifactId>\n"
            f"  <version>{version}</version>\n"
            "</project>\n"
        )
    pom_path.write_text(content, encoding="utf-8")


def commit(repo: Path, message: str, *, author: str | None = None, body: str | None = None) -> str:
    git(repo, "add", "-A")
    cmd = ["commit", "--allow-empty", "-m", message]
    if body:
        cmd.extend(["-m", body])
    if author:
        cmd.extend(["--author", author])
    git(repo, *cmd)
    return git(repo, "rev-parse", "HEAD")


def tag(repo: Path, name: str, *, annotated: bool = True) -> None:
    if annotated:
        git(repo, "tag", "-a", name, "-m", f"tag {name}")
    else:
        git(repo, "tag", name)


def make_gh_fake_run(
    calls: list[list[str]],
    *,
    view_returncode: int = 1,
    create_returncode: int = 0,
    create_stdout: str = "https://example/releases/tag\n",
    create_stderr: str = "",
    api_returncode: int = 1,
    api_stdout: str = '{"ref": "refs/tags/27.1.0"}\n',
    api_stderr: str = "gh: Not Found (HTTP 404)",
):
    def fake_run(cmd: list[str], **kwargs: object) -> subprocess.CompletedProcess[str]:
        if cmd[0] == "gh":
            calls.append(cmd)
            if cmd[:3] == ["gh", "release", "view"]:
                return subprocess.CompletedProcess(
                    cmd,
                    view_returncode,
                    "exists\n" if view_returncode == 0 else "",
                    "" if view_returncode == 0 else "not found",
                )
            if cmd[:2] == ["gh", "api"]:
                return subprocess.CompletedProcess(
                    cmd,
                    api_returncode,
                    api_stdout if api_returncode == 0 else "",
                    "" if api_returncode == 0 else api_stderr,
                )
            return subprocess.CompletedProcess(cmd, create_returncode, create_stdout, create_stderr)
        return subprocess.run(
            cmd,
            cwd=kwargs.get("cwd"),
            env=kwargs.get("env"),
            check=bool(kwargs.get("check", True)),
            text=True,
            encoding="utf-8",
            errors="replace",
            capture_output=True,
        )

    return fake_run
