"""Tests for GAV/POM parsing, previous-tag lookup, commit classification, and Markdown rendering."""
from __future__ import annotations

from pathlib import Path
import tempfile
import unittest

import helpers
from java_libs_drop_release import changelog


class ChangelogTests(unittest.TestCase):
    def test_parse_gavs_file_accepts_newlines_and_commas(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            gavs_path = Path(tmp) / "gavs.txt"
            gavs_path.write_text(
                "com.example:lib-a:1.2.3\n\ncom.example:lib-b:4.5.6, com.example:lib-c:7.8.9\n",
                encoding="utf-8",
            )
            self.assertEqual(
                changelog.parse_gavs_file(gavs_path),
                {
                    ("com.example", "lib-a"): "1.2.3",
                    ("com.example", "lib-b"): "4.5.6",
                    ("com.example", "lib-c"): "7.8.9",
                },
            )

    def test_parse_gavs_file_rejects_malformed_and_empty(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            bad = Path(tmp) / "bad.txt"
            bad.write_text("com.example:missing-version\n", encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "Invalid GAV entry"):
                changelog.parse_gavs_file(bad)

            empty = Path(tmp) / "empty.txt"
            empty.write_text("  \n, \n", encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "No GAV entries found"):
                changelog.parse_gavs_file(empty)

    def test_parse_pom_ga_handles_parent_group_id_fallback(self) -> None:
        pom = (
            '<project xmlns="http://maven.apache.org/POM/4.0.0">'
            "<parent><groupId>com.example.parent</groupId><artifactId>p</artifactId></parent>"
            "<artifactId>child-root</artifactId>"
            "</project>"
        )
        self.assertEqual(changelog.parse_pom_ga(pom, "child/pom.xml"), ("com.example.parent", "child-root"))

    def test_tool_commits_are_excluded_and_regular_commits_are_kept(self) -> None:
        for subject in (
            "[maven-release-plugin] prepare release maas-client-parent-12.4.4",
            "[maven-release-plugin] prepare for next development iteration",
            "updating dependencies before release",
            "switch inter-module deps to SNAPSHOT after release",
        ):
            self.assertTrue(changelog.is_tool_commit(subject), subject)

        for subject in (
            "fix: prepare release notes formatting",
            "feat: add snapshot fallback support",
            "chore(deps): update maven (#224)",
        ):
            self.assertFalse(changelog.is_tool_commit(subject), subject)

    def test_classify_commit_covers_all_groups_and_precedence(self) -> None:
        cases = [
            ("breaking bang", "feat(api)!: drop v1 endpoint", "", "Dev <d@e>", "breaking"),
            ("breaking footer", "chore: tighten contract", "BREAKING CHANGE: removed flag", "Dev <d@e>", "breaking"),
            ("breaking deps", "fix(deps)!: upgrade jackson to 3.x", "", "Dev <d@e>", "breaking"),
            ("feature", "feat: add m2m fallback", "", "Dev <d@e>", "feat"),
            ("fix", "fix(client): close watch stream", "", "Dev <d@e>", "fix"),
            ("perf", "perf: reuse buffer", "", "Dev <d@e>", "fix"),
            ("cc revert", "revert: restore timeout", "", "Dev <d@e>", "fix"),
            ("git revert", 'Revert "fix: custom auth header"', "", "Dev <d@e>", "fix"),
            ("chore deps", "chore(deps): update maven (#224)", "", "Dev <d@e>", "deps"),
            ("fix deps", "fix(deps): bump lz4-java (#218)", "", "Dev <d@e>", "deps"),
            ("build deps", "build(deps): update plugin", "", "Dev <d@e>", "deps"),
            (
                "renovate author",
                "Update workflow digest",
                "",
                "renovate[bot] <29139614+renovate[bot]@users.noreply.github.com>",
                "deps",
            ),
            ("other", "docs: clarify acl mode", "", "Dev <d@e>", "other"),
            ("plain chore", "chore: bump minor version", "", "Dev <d@e>", "other"),
        ]
        for label, subject, body, author, expected in cases:
            with self.subTest(case=label):
                name, email = author.split(" <", 1)
                commit = changelog.Commit("abcdef123456", name, email.rstrip(">"), subject, body)
                self.assertEqual(changelog.classify_commit(commit), expected)

    def test_render_body_all_sections_and_all_empty_drop(self) -> None:
        empty_module = changelog.ModuleRelease(
            folder="core-empty",
            group_id="com.example",
            artifact_id="core-empty",
            new_version="1.0.1",
            new_tag="core-empty-1.0.1",
            prev_tag="core-empty-1.0.0",
            sha="111111111111",
            groups={key: [] for key, _ in changelog.SECTION_ORDER},
        )
        empty_body = changelog.render_body(
            repo_slug="Netcracker/qubership-core-java-libs",
            branch="main",
            drop_tag="27.1-M1",
            modules=[empty_module],
        )
        self.assertIn("No functional changes in any released module.", empty_body)
        self.assertNotIn("## Module changes", empty_body)

        rich_module = changelog.ModuleRelease(
            folder="core-rich",
            group_id="com.example",
            artifact_id="core-rich",
            new_version="2.0.0",
            new_tag="core-rich-2.0.0",
            prev_tag="core-rich-1.0.0",
            sha="222222222222",
            groups={
                "breaking": [changelog.Commit("aaaaaaaaaaaa", "Dev", "d@e", "feat!: remove old api", "")],
                "feat": [changelog.Commit("bbbbbbbbbbbb", "Dev", "d@e", "feat: add new api", "")],
                "fix": [],
                "deps": [],
                "other": [changelog.Commit("cccccccccccc", "Dev", "d@e", "docs: update readme", "")],
            },
        )
        rich_body = changelog.render_body(
            repo_slug="Netcracker/qubership-core-java-libs",
            branch="main",
            drop_tag="27.1-M2",
            modules=[rich_module],
        )
        self.assertIn("1 breaking, 1 feat", rich_body)
        self.assertIn("#### Breaking Changes", rich_body)
        self.assertIn("#### Features", rich_body)
        self.assertIn("#### Other", rich_body)

    def test_previous_tag_strict_regex_and_numeric_semver(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp) / "repo"
            helpers.init_repo(repo)
            helpers.write_pom(repo, "mod", "com.example", "blue-green-state-monitor-java", "2.2.9-SNAPSHOT")
            helpers.commit(repo, "init")
            helpers.tag(repo, "blue-green-state-monitor-java-2.2.9")
            helpers.commit(repo, "quarkus release")
            helpers.tag(repo, "blue-green-state-monitor-java-quarkus-parent-4.1.7")
            helpers.commit(repo, "bump 2.2.10")
            helpers.tag(repo, "blue-green-state-monitor-java-2.2.10")
            helpers.commit(repo, "next release")
            helpers.tag(repo, "blue-green-state-monitor-java-2.2.11")

            self.assertEqual(
                changelog.find_previous_tag(
                    repo,
                    "blue-green-state-monitor-java-2.2.11",
                    "blue-green-state-monitor-java",
                ),
                "blue-green-state-monitor-java-2.2.10",
            )

    def test_previous_tag_ignores_unmerged_higher_tag(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp) / "repo"
            helpers.init_repo(repo)
            helpers.write_pom(repo, "mod", "com.example", "lib", "1.0.0-SNAPSHOT")
            helpers.commit(repo, "release 1.0.0")
            helpers.tag(repo, "lib-1.0.0")
            helpers.git(repo, "checkout", "-b", "side")
            helpers.commit(repo, "release 9.9.9 on side")
            helpers.tag(repo, "lib-9.9.9")
            helpers.git(repo, "checkout", "main")
            helpers.commit(repo, "release 1.0.1")
            helpers.tag(repo, "lib-1.0.1")

            self.assertEqual(changelog.find_previous_tag(repo, "lib-1.0.1", "lib"), "lib-1.0.0")

    def test_resolve_module_releases_rejects_invalid_partitions(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp) / "repo"
            helpers.init_repo(repo)
            helpers.write_pom(repo, "mod", "com.example", "mod-root", "1.0.0-SNAPSHOT")
            base = helpers.commit(repo, "init")

            with self.assertRaisesRegex(ValueError, "expected strict X.Y.Z"):
                changelog.resolve_module_releases(repo, base, {("com.example", "mod-root"): "1.0.0-SNAPSHOT"})

            with self.assertRaisesRegex(ValueError, "was not found"):
                changelog.resolve_module_releases(repo, base, {("com.example", "mod-root"): "1.0.0"})

            helpers.git(repo, "checkout", "-b", "other")
            helpers.commit(repo, "side release")
            helpers.tag(repo, "mod-root-1.0.0")
            helpers.git(repo, "checkout", "main")
            with self.assertRaisesRegex(ValueError, "is not an ancestor"):
                changelog.resolve_module_releases(repo, base, {("com.example", "mod-root"): "1.0.0"})

            with self.assertRaisesRegex(ValueError, "No module root pom.xml coordinates matched"):
                changelog.resolve_module_releases(repo, base, {("com.example", "unknown-artifact"): "1.0.0"})


if __name__ == "__main__":
    unittest.main()
