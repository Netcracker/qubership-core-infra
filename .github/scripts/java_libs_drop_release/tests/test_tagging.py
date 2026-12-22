"""Tests for release-line resolution, drop-tag numbering, and target-commit anchoring."""
from __future__ import annotations

from pathlib import Path
import tempfile
import unittest

import helpers
from java_libs_drop_release import github_io, tagging


class TaggingTests(unittest.TestCase):
    def test_resolve_release_line_for_main_and_lts(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            line_file = Path(tmp) / "release-line.json"
            line_file.write_text('{"line": "27.1", "baseline": "cut/26.4"}\n', encoding="utf-8")
            self.assertEqual(tagging.resolve_release_line("main", release_line_file=line_file), "27.1")
            self.assertEqual(tagging.resolve_release_line("main", release_line="27.2"), "27.2")
            # LTS branch always uses its own YY.Q even when main's release-line file is passed.
            self.assertEqual(tagging.resolve_release_line("lts/26.4", release_line_file=line_file), "26.4")

    def test_resolve_release_line_rejects_invalid_inputs(self) -> None:
        with self.assertRaisesRegex(ValueError, "Unsupported --branch"):
            tagging.resolve_release_line("feature/foo", release_line="27.1")
        with self.assertRaisesRegex(ValueError, "Invalid --release-line"):
            tagging.resolve_release_line("main", release_line="27.1.0")
        with self.assertRaisesRegex(ValueError, "Either --release-line or --release-line-file is required"):
            tagging.resolve_release_line("main")
        with self.assertRaisesRegex(ValueError, "does not match --branch"):
            tagging.resolve_release_line("lts/26.4", release_line="27.1")
        with self.assertRaisesRegex(ValueError, "--lts-release can only be used with --branch 'main'"):
            tagging.resolve_release_line("lts/26.4", lts_release=True)

    def test_read_release_line_file_rejects_missing_invalid_and_malformed(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            with self.assertRaisesRegex(ValueError, "Release line file not found"):
                tagging.read_release_line_file(tmp_path / "missing.json")

            bad_json = tmp_path / "bad.json"
            bad_json.write_text("{not json\n", encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "Invalid JSON"):
                tagging.read_release_line_file(bad_json)

            missing_field = tmp_path / "missing-field.json"
            missing_field.write_text('{"baseline": "cut/26.4"}\n', encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "Missing string field 'line'"):
                tagging.read_release_line_file(missing_field)

            malformed = tmp_path / "malformed.json"
            malformed.write_text('{"line": "27.1.0"}\n', encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "Invalid release line"):
                tagging.read_release_line_file(malformed)

    def test_resolve_drop_tag_increments_numerically_and_reuses_same_commit(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp) / "repo"
            helpers.init_repo(repo)
            first = helpers.commit(repo, "drop 1")
            self.assertEqual(tagging.resolve_drop_tag(repo, "main", "27.1", first), "27.1-M1")
            helpers.tag(repo, "27.1-M1")
            helpers.tag(repo, "27.1-M9")
            helpers.tag(repo, "27.1-M10")
            # Re-running on the same commit reuses the existing tag instead of bumping to M11.
            self.assertEqual(tagging.resolve_drop_tag(repo, "main", "27.1", first), "27.1-M10")

            second = helpers.commit(repo, "drop 2")
            self.assertEqual(tagging.resolve_drop_tag(repo, "main", "27.1", second), "27.1-M11")
            # Quarterly LTS cut on main produces YY.Q.0 and reuses it on the same commit.
            self.assertEqual(tagging.resolve_drop_tag(repo, "main", "27.1", second, lts_release=True), "27.1.0")
            helpers.tag(repo, "27.1.0")
            self.assertEqual(tagging.resolve_drop_tag(repo, "main", "27.1", second, lts_release=True), "27.1.0")

            # First hotfix on lts/27.1 after 27.1.0 becomes 27.1.1.
            third = helpers.commit(repo, "hotfix 1")
            self.assertEqual(tagging.resolve_drop_tag(repo, "lts/27.1", "27.1", third), "27.1.1")
            helpers.tag(repo, "27.1.1")
            fourth = helpers.commit(repo, "hotfix 2")
            self.assertEqual(tagging.resolve_drop_tag(repo, "lts/27.1", "27.1", fourth), "27.1.2")

            with self.assertRaisesRegex(ValueError, "Tag '27.1.0' already points to"):
                tagging.resolve_drop_tag(repo, "main", "27.1", third, lts_release=True)
            with self.assertRaisesRegex(ValueError, "Tag '27.1.0' already exists"):
                tagging.resolve_drop_tag(repo, "main", "27.1", third, lts_release=False)
            with self.assertRaisesRegex(ValueError, "--lts-release can only be used with --branch 'main'"):
                tagging.resolve_drop_tag(repo, "lts/27.1", "27.1", fourth, lts_release=True)

    def test_resolve_drop_target_sha_anchors_before_later_unreleased_commits(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp) / "repo"
            helpers.init_repo(repo)
            helpers.write_pom(repo, "mod", "com.example", "mod-root", "1.0.0-SNAPSHOT")
            tag_sha = helpers.commit(repo, "[maven-release-plugin] prepare release mod-root-1.0.0")
            helpers.tag(repo, "mod-root-1.0.0")
            release_head = helpers.commit(repo, "[maven-release-plugin] prepare for next development iteration")
            switch_sha = helpers.commit(repo, "switch inter-module deps to SNAPSHOT after release")
            helpers.commit(repo, "feat: merged after release while publish step cloned")

            gavs = {("com.example", "mod-root"): "1.0.0"}
            self.assertEqual(tagging.resolve_drop_target_sha(repo, "HEAD", gavs), release_head)
            # Without GAVs, switch-to-SNAPSHOT steps back to its parent commit.
            self.assertEqual(tagging.resolve_drop_target_sha(repo, switch_sha), release_head)

            # Negative control: a regular commit directly after the tag must not be included.
            helpers.git(repo, "checkout", "-b", "direct-after-tag", tag_sha)
            helpers.commit(repo, "feat: merged directly after tag")
            self.assertEqual(tagging.resolve_drop_target_sha(repo, "HEAD", gavs), tag_sha)

            # Tag reachable only through a second parent must fail instead of falling back to HEAD.
            helpers.git(repo, "checkout", "main")
            helpers.git(repo, "checkout", "-b", "side-release")
            helpers.commit(repo, "[maven-release-plugin] prepare release side-mod-2.0.0")
            helpers.tag(repo, "side-mod-2.0.0")
            helpers.git(repo, "checkout", "main")
            helpers.git(repo, "merge", "--no-ff", "side-release", "-m", "merge side release")
            with self.assertRaisesRegex(ValueError, "--first-parent history"):
                tagging.resolve_drop_target_sha(repo, "HEAD", {("com.example", "side-mod"): "2.0.0"})

    def test_existing_mismatched_local_tag_fails(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp) / "repo"
            helpers.init_repo(repo)
            helpers.commit(repo, "first")
            helpers.tag(repo, "27.1-M1")
            second = helpers.commit(repo, "second")
            with self.assertRaisesRegex(RuntimeError, "Local tag '27.1-M1' already points to"):
                github_io.ensure_and_push_tag(repo, "27.1-M1", second, "main")


if __name__ == "__main__":
    unittest.main()
