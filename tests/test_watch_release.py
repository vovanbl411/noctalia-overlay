from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).parents[1] / "scripts"))
import watch_release as watcher


class WatcherTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        package = self.root / "gui-apps/noctalia"
        package.mkdir(parents=True)
        for version in ("5.0.0", "5.1.0"):
            (package / f"noctalia-{version}.ebuild").touch()
        for name in ("README.md", "README.en.md"):
            (self.root / name).write_text(
                '<!-- noctalia-versions:start -->\n`gui-apps/noctalia-5.1.0`\n'
                '`gui-apps/noctalia-5.0.0`\n<!-- noctalia-versions:end -->\n'
            )
        self.tag = "v5.2.0"
        self.commit = "a" * 40

    def responses(self, tag=None):
        tag = tag or self.tag
        return [
            {"tag_name": tag, "html_url": f"https://github.com/{watcher.UPSTREAM}/releases/tag/{tag}",
             "draft": False, "prerelease": False},
            {"ref": f"refs/tags/{tag}", "object": {"type": "commit", "sha": self.commit}},
            [[]],
        ]

    def test_up_to_date_skips_conflict_lookup(self):
        with patch.object(watcher, "gh_api", side_effect=self.responses("v5.1.0")[:2]) as api:
            result = watcher.watch(self.root, "owner/repo", dry_run=False)
        self.assertEqual(result["outcome"], "up-to-date")
        self.assertEqual(api.call_count, 2)
        self.assertEqual(result["release"]["target_commit_sha"], self.commit)

    def test_new_release_and_annotated_tag_identity(self):
        responses = self.responses()
        tag_sha = "b" * 40
        responses[1]["object"] = {"type": "tag", "sha": tag_sha}
        responses.insert(2, {"sha": tag_sha, "tag": self.tag,
                             "object": {"type": "commit", "sha": self.commit}})
        with patch.object(watcher, "gh_api", side_effect=responses):
            result = watcher.watch(self.root, "owner/repo", dry_run=False)
        self.assertEqual(result["outcome"], "release-available")
        self.assertEqual(result["release"]["tag_object_sha"], tag_sha)
        self.assertEqual(result["release"]["target_commit_sha"], self.commit)

    def test_conflicts_use_exact_title_or_own_branch_across_pages(self):
        def pull(title, branch, repo):
            return {"state": "open", "title": title, "head": {"ref": branch, "repo": {"full_name": repo}}}
        title = "[release-bump] Noctalia v5.2.0"
        branch = "automation/noctalia-v5.2.0"
        for pr, outcome in ((pull(title, branch, "fork/repo"), "already-reported"),
                            (pull(title, "other", "fork/repo"), "already-reported"),
                            (pull("other", branch, "owner/repo"), "already-reported"),
                            (pull("other", branch, "fork/repo"), "release-available"),
                            (pull(title + " suffix", "other", "fork/repo"), "release-available")):
            responses = self.responses()
            responses[2] = [[], [pr]]
            with self.subTest(pr=pr), patch.object(watcher, "gh_api", side_effect=responses) as api:
                self.assertEqual(watcher.watch(self.root, "owner/repo", dry_run=False)["outcome"], outcome)
            api.assert_any_call("repos/owner/repo/pulls", "state=open", "per_page=100", paginate=True)

    def test_invalid_pull_listing_and_api_error_fail_closed(self):
        for listing in (None, {}, [], [None], [[{"state": "open"}]],
                        [[{"state": "open", "title": "x", "head": {"ref": "x"}}]]):
            responses = self.responses()
            responses[2] = listing
            with self.subTest(listing=listing), patch.object(watcher, "gh_api", side_effect=responses), \
                 self.assertRaisesRegex(ValueError, "listing"):
                watcher.watch(self.root, "owner/repo", dry_run=False)
        with patch.object(watcher, "gh_api", side_effect=self.responses()[:2] + [ValueError("API failed")]), \
             self.assertRaisesRegex(ValueError, "API failed"):
            watcher.watch(self.root, "owner/repo", dry_run=False)

    def test_errors_are_not_reported_as_no_update(self):
        for response in ({"draft": True, "prerelease": False}, None):
            with self.subTest(response=response), patch.object(watcher, "gh_api", return_value=response):
                with self.assertRaises(ValueError):
                    watcher.watch(self.root, "owner/repo", dry_run=False)
        with patch("watch_release.subprocess.run", side_effect=subprocess.CalledProcessError(1, "gh", stderr="upstream failure")):
            with self.assertRaisesRegex(ValueError, "upstream failure"):
                watcher.watch(self.root, "owner/repo", dry_run=False)

    def test_invalid_identity_is_rejected(self):
        responses = self.responses()
        responses[1]["object"]["sha"] = "not-a-commit"
        with patch.object(watcher, "gh_api", side_effect=responses):
            with self.assertRaisesRegex(ValueError, "SHA"):
                watcher.watch(self.root, "owner/repo", dry_run=False)

    def test_cli_writes_workflow_outputs(self):
        result_file = self.root / "result.json"
        output_file = self.root / "output"
        summary_file = self.root / "summary"
        arguments = ["watch_release.py", "--repository-root", str(self.root), "--dry-run",
                     "--result-json", str(result_file), "--github-output", str(output_file),
                     "--summary", str(summary_file)]
        with patch.object(watcher, "gh_api", side_effect=self.responses()), \
             patch.object(sys, "argv", arguments), \
             patch.dict("os.environ", {"GITHUB_REPOSITORY": "owner/repo"}):
            self.assertEqual(watcher.main(), 0)
        self.assertEqual(json.loads(result_file.read_text())["release"]["target_commit_sha"], self.commit)
        self.assertIn("has_update=true\noutcome=dry-run\nrelease_tag=v5.2.0\n", output_file.read_text())
        self.assertIn(f"target_commit_sha={self.commit}\n", output_file.read_text())
        self.assertIn("tag_object_sha=\n", output_file.read_text())
        self.assertIn(self.commit, summary_file.read_text())

    def test_dry_run_uses_only_get_requests(self):
        responses = self.responses()
        calls = []
        def run(command, **kwargs):
            calls.append(command)
            return subprocess.CompletedProcess(command, 0, json.dumps(responses.pop(0)), "")
        with patch("watch_release.subprocess.run", side_effect=run):
            result = watcher.watch(self.root, "owner/repo", dry_run=True)
        self.assertEqual(result["outcome"], "dry-run")
        self.assertEqual(len(calls), 3)
        self.assertIn("--paginate", calls[-1])
        self.assertIn("--slurp", calls[-1])
        self.assertTrue(all(call[:4] == ["gh", "api", "--method", "GET"] for call in calls))


if __name__ == "__main__":
    unittest.main()
