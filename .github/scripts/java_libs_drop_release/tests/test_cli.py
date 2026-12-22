"""End-to-end CLI, preflight, and GitHub publication tests."""
from __future__ import annotations

import contextlib
import io
from pathlib import Path
import tempfile
import unittest
from unittest import mock

import helpers
from java_libs_drop_release import changelog, cli, github_io, tagging


class CliTests(unittest.TestCase):
    def test_dry_run_end_to_end_and_first_parent_filtering(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            repo = tmp_path / "java-libs"
            helpers.init_repo(repo)
            helpers.write_pom(repo, "maas-client", "com.example", "maas-client-parent", "12.4.4-SNAPSHOT")
            helpers.write_pom(repo, "core-utils", "com.example", "core-utils-aggregator", "3.2.7-SNAPSHOT", use_parent=True)
            helpers.write_pom(repo, "core-empty", "com.example", "core-empty", "1.0.0-SNAPSHOT")
            helpers.commit(repo, "[maven-release-plugin] prepare release maas-client-parent-12.4.3")
            helpers.tag(repo, "maas-client-parent-12.4.3")
            helpers.tag(repo, "core-utils-aggregator-3.2.6")

            # Second-parent commit must stay excluded by --first-parent.
            helpers.git(repo, "checkout", "-b", "feature-branch")
            (repo / "maas-client" / "side.txt").write_text("side\n", encoding="utf-8")
            helpers.commit(repo, "feat: hidden branch commit")
            helpers.git(repo, "checkout", "main")
            helpers.git(repo, "merge", "--no-ff", "feature-branch", "-m", "fix: merged auth fix (#226)")

            (repo / "core-utils" / "pom.xml").write_text(
                (repo / "core-utils" / "pom.xml").read_text(encoding="utf-8") + "<!-- dep -->\n",
                encoding="utf-8",
            )
            helpers.commit(
                repo,
                "chore(deps): update maven (#224)",
                author="renovate[bot] <29139614+renovate[bot]@users.noreply.github.com>",
            )
            helpers.commit(repo, "updating dependencies before release")
            helpers.commit(repo, "[maven-release-plugin] prepare release maas-client-parent-12.4.4")
            helpers.tag(repo, "maas-client-parent-12.4.4")
            helpers.commit(repo, "[maven-release-plugin] prepare release core-utils-aggregator-3.2.7")
            helpers.tag(repo, "core-utils-aggregator-3.2.7")
            helpers.commit(repo, "[maven-release-plugin] prepare release core-empty-1.0.0")
            helpers.tag(repo, "core-empty-1.0.0")
            release_head = helpers.commit(repo, "[maven-release-plugin] prepare for next development iteration")
            helpers.commit(repo, "switch inter-module deps to SNAPSHOT after release")

            gavs_file = tmp_path / "gavs.txt"
            gavs_file.write_text(
                "\n".join(
                    [
                        "com.example:maas-client-parent:12.4.4",
                        "com.example:maas-client-sub:12.4.4",
                        "com.example:core-utils-aggregator:3.2.7",
                        "com.example:core-empty:1.0.0",
                    ]
                )
                + "\n",
                encoding="utf-8",
            )
            line_file = tmp_path / "release-line.json"
            line_file.write_text('{"line": "27.1"}\n', encoding="utf-8")
            out_dir = tmp_path / "out"
            rc = cli.main(
                [
                    "--repo",
                    "Netcracker/qubership-core-java-libs",
                    "--branch",
                    " main ",
                    "--clone-dir",
                    str(repo),
                    "--gavs-file",
                    str(gavs_file),
                    "--release-line-file",
                    str(line_file),
                    "--workflow-run-url",
                    "https://github.com/Netcracker/qubership-core-infra/actions/runs/999",
                    "--output-dir",
                    str(out_dir),
                    "--dry-run",
                ]
            )
            self.assertEqual(rc, 0)
            self.assertEqual(helpers.git(repo, "tag", "-l", "27.1-*"), "")

            body = (out_dir / "body.md").read_text(encoding="utf-8")
            self.assertIn("`27.1-M1`", body)
            self.assertIn("Workflow run: https://github.com/Netcracker/qubership-core-infra/actions/runs/999", body)
            self.assertIn("fix: merged auth fix ([#226](https://github.com/Netcracker/qubership-core-java-libs/pull/226))", body)
            self.assertNotIn("hidden branch commit", body)
            self.assertNotIn("updating dependencies before release", body)
            self.assertIn("<details>\n<summary>Dependencies (1)</summary>", body)
            self.assertIn("| `core-utils` | `3.2.6` → `3.2.7` |", body)
            self.assertIn("No functional changes (1 dep)", body)
            self.assertIn("| `core-empty` | initial → `1.0.0` |", body)
            self.assertNotIn("### `core-empty`", body)
            self.assertNotIn("maas-client-sub", body)
            self.assertEqual([p.name for p in out_dir.iterdir()], ["body.md"])
            gavs = changelog.parse_gavs_file(gavs_file)
            self.assertEqual(tagging.resolve_drop_target_sha(repo, "HEAD", gavs), release_head)

    def test_publish_pushes_drop_tag_and_sets_latest_false_for_lts(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            remote = tmp_path / "remote.git"
            remote.mkdir()
            helpers.git(remote, "init", "--bare")

            repo = tmp_path / "java-libs"
            helpers.init_repo(repo)
            helpers.git(repo, "remote", "add", "origin", str(remote))
            helpers.write_pom(repo, "dbaas-client", "com.example", "dbaas-client-root", "9.2.8-SNAPSHOT")
            helpers.commit(repo, "[maven-release-plugin] prepare release dbaas-client-root-9.2.7")
            helpers.tag(repo, "dbaas-client-root-9.2.7")
            helpers.git(repo, "checkout", "-b", "lts/26.4")
            helpers.commit(repo, "fix: hotfix")
            helpers.commit(repo, "[maven-release-plugin] prepare release dbaas-client-root-9.2.8")
            helpers.tag(repo, "dbaas-client-root-9.2.8")
            target_sha = helpers.commit(repo, "[maven-release-plugin] prepare for next development iteration")

            gavs_file = tmp_path / "gavs.txt"
            gavs_file.write_text("com.example:dbaas-client-root:9.2.8\n", encoding="utf-8")
            graph_file = tmp_path / "graph.dot"
            graph_file.write_text("digraph {}\n", encoding="utf-8")
            line_file = tmp_path / "release-line.json"
            line_file.write_text('{"line": "27.1"}\n', encoding="utf-8")
            out_dir = tmp_path / "out"
            calls: list[list[str]] = []

            with mock.patch.object(
                github_io,
                "run_cmd",
                side_effect=helpers.make_gh_fake_run(calls, create_stdout="https://example/releases/26.4.1\n"),
            ):
                rc = cli.main(
                    [
                        "--repo",
                        "Netcracker/qubership-core-java-libs",
                        "--branch",
                        "lts/26.4",
                        "--clone-dir",
                        str(repo),
                        "--gavs-file",
                        str(gavs_file),
                        "--graph-file",
                        str(graph_file),
                        "--release-line-file",
                        str(line_file),
                        "--output-dir",
                        str(out_dir),
                        "--token",
                        "dummy-token",
                    ]
                )

            self.assertEqual(rc, 0)
            pushed_sha = helpers.git(remote, "rev-parse", "refs/tags/26.4.1^{commit}")
            self.assertEqual(pushed_sha, target_sha)
            create_cmd = next(cmd for cmd in calls if cmd[:3] == ["gh", "release", "create"])
            self.assertEqual(create_cmd[3], "26.4.1")
            self.assertIn("--latest=false", create_cmd)
            self.assertIn("--verify-tag", create_cmd)
            self.assertIn(str(gavs_file), create_cmd)
            self.assertIn(str(graph_file), create_cmd)
            self.assertIn(str(out_dir / "body.md"), create_cmd)

    def test_skips_tag_push_and_create_when_release_exists(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            remote = tmp_path / "remote.git"
            remote.mkdir()
            helpers.git(remote, "init", "--bare")

            repo = tmp_path / "java-libs"
            helpers.init_repo(repo)
            helpers.git(repo, "remote", "add", "origin", str(remote))
            helpers.write_pom(repo, "dbaas-client", "com.example", "dbaas-client-root", "9.2.8-SNAPSHOT")
            helpers.commit(repo, "[maven-release-plugin] prepare release dbaas-client-root-9.2.8")
            helpers.tag(repo, "dbaas-client-root-9.2.8")

            gavs_file = tmp_path / "gavs.txt"
            gavs_file.write_text("com.example:dbaas-client-root:9.2.8\n", encoding="utf-8")
            out_dir = tmp_path / "out"
            calls: list[list[str]] = []

            with mock.patch.object(github_io, "run_cmd", side_effect=helpers.make_gh_fake_run(calls, view_returncode=0)):
                rc = cli.main(
                    [
                        "--branch",
                        "main",
                        "--clone-dir",
                        str(repo),
                        "--gavs-file",
                        str(gavs_file),
                        "--release-line",
                        "27.1",
                        "--output-dir",
                        str(out_dir),
                        "--token",
                        "dummy-token",
                    ]
                )

            self.assertEqual(rc, 0)
            self.assertEqual([cmd[:3] for cmd in calls], [["gh", "release", "view"]])
            self.assertEqual(helpers.git(remote, "tag", "-l"), "")

    def test_main_release_passes_latest_and_handles_create_failure(self) -> None:
        calls: list[list[str]] = []
        with tempfile.TemporaryDirectory() as tmp:
            body_path = Path(tmp) / "body.md"
            gavs_path = Path(tmp) / "gavs.txt"
            graph_path = Path(tmp) / "graph.dot"
            body_path.write_text("body\n", encoding="utf-8")
            gavs_path.write_text("com.example:lib:1.0.0\n", encoding="utf-8")
            graph_path.write_text("digraph {}\n", encoding="utf-8")
            with mock.patch.object(
                github_io,
                "run_cmd",
                side_effect=helpers.make_gh_fake_run(calls, create_stdout="https://example/release\n"),
            ):
                github_io.publish_release(
                    repo_slug="Netcracker/qubership-core-java-libs",
                    branch="main",
                    drop_tag="27.1-M1",
                    title="Core Java Libs 27.1-M1",
                    body_path=body_path,
                    assets=[gavs_path, graph_path],
                    token="dummy-token",
                )

            self.assertIn("--latest", calls[0])
            self.assertNotIn("--latest=false", calls[0])
            self.assertIn(str(gavs_path), calls[0])
            self.assertIn(str(graph_path), calls[0])

            with mock.patch.object(
                github_io,
                "run_cmd",
                side_effect=helpers.make_gh_fake_run([], create_returncode=1, create_stderr="HTTP 422 validation failed"),
            ):
                with self.assertRaisesRegex(RuntimeError, "gh release create failed for 27.1-M1.*HTTP 422"):
                    github_io.publish_release(
                        repo_slug="Netcracker/qubership-core-java-libs",
                        branch="main",
                        drop_tag="27.1-M1",
                        title="Core Java Libs 27.1-M1",
                        body_path=body_path,
                        assets=[gavs_path],
                        token="dummy-token",
                    )

    def test_missing_graph_file_and_missing_token_fail(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            repo = tmp_path / "repo"
            helpers.init_repo(repo)
            helpers.write_pom(repo, "mod", "com.example", "lib", "1.0.0-SNAPSHOT")
            helpers.commit(repo, "init")
            helpers.tag(repo, "lib-1.0.0")
            gavs_file = tmp_path / "gavs.txt"
            gavs_file.write_text("com.example:lib:1.0.0\n", encoding="utf-8")

            stderr = io.StringIO()
            with contextlib.redirect_stderr(stderr):
                rc = cli.main(
                    [
                        "--branch",
                        "main",
                        "--clone-dir",
                        str(repo),
                        "--gavs-file",
                        str(gavs_file),
                        "--graph-file",
                        str(tmp_path / "missing.dot"),
                        "--release-line",
                        "27.1",
                        "--dry-run",
                    ]
                )
            self.assertEqual(rc, 1)
            self.assertIn("Graph file not found", stderr.getvalue())

            stderr = io.StringIO()
            with mock.patch.dict(cli.os.environ, {"GH_TOKEN": "", "GITHUB_TOKEN": ""}):
                with contextlib.redirect_stderr(stderr):
                    rc = cli.main(
                        [
                            "--branch",
                            "main",
                            "--clone-dir",
                            str(repo),
                            "--gavs-file",
                            str(gavs_file),
                            "--release-line",
                            "27.1",
                            "--output-dir",
                            str(tmp_path / "out"),
                            "--token",
                            "",
                        ]
                    )
            self.assertEqual(rc, 1)
            self.assertIn("GH_TOKEN or --token is required", stderr.getvalue())

    def test_preflight_validates_branch_and_remote_cut_tag(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            line_file = Path(tmp) / "release-line.json"
            line_file.write_text('{"line": "27.1"}\n', encoding="utf-8")

            # Negative control: lts/<YY.Q> preflight must not query gh api even when <YY.Q>.0 exists.
            lts_calls: list[list[str]] = []
            with mock.patch.object(github_io, "run_cmd", side_effect=helpers.make_gh_fake_run(lts_calls, api_returncode=0)):
                self.assertEqual(
                    cli.main(["--preflight", "--branch", "lts/26.4", "--release-line-file", str(line_file)]),
                    0,
                )
            self.assertEqual(lts_calls, [])

            # Non-LTS main drop is also blocked when <YY.Q>.0 already exists remotely.
            stderr = io.StringIO()
            with mock.patch.object(github_io, "run_cmd", side_effect=helpers.make_gh_fake_run([], api_returncode=0)):
                with contextlib.redirect_stderr(stderr):
                    rc = cli.main(["--preflight", "--branch", "main", "--release-line-file", str(line_file)])
            self.assertEqual(rc, 1)
            self.assertIn("Remote tag '27.1.0' already exists", stderr.getvalue())

            calls: list[list[str]] = []
            with mock.patch.object(github_io, "run_cmd", side_effect=helpers.make_gh_fake_run(calls, api_returncode=1)):
                self.assertEqual(
                    cli.main(["--preflight", "--branch", "main", "--release-line-file", str(line_file), "--lts-release"]),
                    0,
                )
            self.assertIn("repos/Netcracker/qubership-core-java-libs/git/ref/tags/27.1.0", calls[0])

            # Prefix-matching tag list (HTTP 200 array without exact ref) must not trigger a conflict.
            with mock.patch.object(
                github_io,
                "run_cmd",
                side_effect=helpers.make_gh_fake_run([], api_returncode=0, api_stdout='[{"ref": "refs/tags/27.1.0-rc1"}]\n'),
            ):
                self.assertEqual(
                    cli.main(["--preflight", "--branch", "main", "--release-line-file", str(line_file), "--lts-release"]),
                    0,
                )

            stderr = io.StringIO()
            with mock.patch.object(
                github_io,
                "run_cmd",
                side_effect=helpers.make_gh_fake_run([], api_returncode=1, api_stderr="gh: Internal Server Error (HTTP 500)"),
            ):
                with contextlib.redirect_stderr(stderr):
                    rc = cli.main(
                        ["--preflight", "--branch", "main", "--release-line-file", str(line_file), "--lts-release"]
                    )
            self.assertEqual(rc, 1)
            self.assertIn("Failed to check remote tag '27.1.0'", stderr.getvalue())

            stderr = io.StringIO()
            with contextlib.redirect_stderr(stderr):
                rc = cli.main(
                    ["--preflight", "--branch", "lts/26.4", "--release-line-file", str(line_file), "--lts-release"]
                )
            self.assertEqual(rc, 1)
            self.assertIn("--lts-release can only be used with --branch 'main'", stderr.getvalue())


if __name__ == "__main__":
    unittest.main()
