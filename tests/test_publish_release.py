import json
import os
import subprocess
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).parents[1] / "scripts"))
import prepare_release as prepare
import publish_release as publish
from overlay_policy import OverlayPolicyError
from release_handoff import MANIFEST, archive_integrity, git, read_artifact, sha256
from test_prepare_release import COMMIT, TAG_OBJECT, copy_overlay, source_evidence
from test_release_handoff import dist_line

TAG = "v5.7.0"
BRANCH = f"automation/noctalia-{TAG}"
REF = f"refs/heads/{BRANCH}"


class PublishTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.temp = Path(temp.name)
        self.root = self.temp / "overlay"
        self.root.mkdir()
        self.base = copy_overlay(self.root)
        self.remote = self.temp / "remote.git"
        subprocess.run(["git", "init", "--bare", "-q", str(self.remote)], check=True)
        git(self.root, "remote", "add", "origin", str(self.remote))
        git(self.root, "push", "origin", "HEAD:refs/heads/main")
        git(self.root, "checkout", "--detach", self.base)
        self.env = {"GITHUB_SHA": self.base, "RUNNER_TEMP": str(self.temp), "GITHUB_RUN_ID": "100",
                    "GITHUB_RUN_ATTEMPT": "1", "GITHUB_STEP_SUMMARY": str(self.temp / "summary"),
                    "PREPARE_ATTEMPT": "1", "GITHUB_REPOSITORY": publish.REPOSITORY, "GITHUB_REF": publish.MAIN_REF,
                    "GITHUB_WORKFLOW_REF": f"{publish.REPOSITORY}/.github/workflows/release-watcher.yml@{publish.MAIN_REF}",
                    "GITHUB_EVENT_NAME": "schedule", "PREPARE_RESULT": "success", "DRY_RUN": "false",
                    "ARTIFACT_ID": "200", "RELEASE_TAG": TAG}

    def test_origin_matches_checkout_and_rejects_rewrites(self):
        correct = publish.REMOTE_URL.removesuffix(".git")
        for url in (correct, publish.REMOTE_URL):
            git(self.root, "remote", "set-url", "origin", url)
            publish.verify_origin(self.root, publish.REMOTE_URL, None)
        for url in ("https://github.com/other/repo", "https://user@github.com/vovanbl411/noctalia-overlay"):
            git(self.root, "remote", "set-url", "origin", url)
            with self.assertRaises(OverlayPolicyError):
                publish.verify_origin(self.root, publish.REMOTE_URL, None)
        git(self.root, "remote", "set-url", "origin", correct)
        git(self.root, "config", "url.https://evil.invalid/.insteadOf", correct)
        with self.assertRaises(OverlayPolicyError):
            publish.verify_origin(self.root, publish.REMOTE_URL, None)
        git(self.root, "config", "--unset", "url.https://evil.invalid/.insteadOf")
        git(self.root, "remote", "set-url", "origin", "https://evil.invalid/repo")
        git(self.root, "config", f"url.{correct}.insteadOf", "https://evil.invalid/repo")
        with self.assertRaises(OverlayPolicyError):
            publish.verify_origin(self.root, publish.REMOTE_URL, None)
        git(self.root, "config", "--unset", f"url.{correct}.insteadOf")
        git(self.root, "remote", "set-url", "origin", correct)
        git(self.root, "remote", "set-url", "--add", "--push", "origin", correct)
        git(self.root, "remote", "set-url", "--add", "--push", "origin", publish.REMOTE_URL)
        with self.assertRaises(OverlayPolicyError):
            publish.verify_origin(self.root, publish.REMOTE_URL, None)

    def make_artifact(self):
        def download(tag, commit, path):
            path.write_bytes(b"verified source bytes")
            return archive_integrity(path)

        def gentoo(env):
            workspace = self.temp / "noctalia-overlay"
            self.assertFalse((workspace / ".git").exists())
            integrity = archive_integrity(self.temp / "noctalia-distfiles/noctalia-5.7.0.tar.gz")
            fallback = (self.root / MANIFEST).read_bytes().splitlines(keepends=True)[1]
            (workspace / MANIFEST).write_bytes(fallback + dist_line("5.7.0", integrity))

        with patch.object(prepare, "inspect_upstream", return_value=source_evidence()), \
             patch.object(prepare, "download_source", side_effect=download), patch.object(prepare, "validate_gentoo", side_effect=gentoo):
            prepare.prepare(self.root, TAG, COMMIT, TAG_OBJECT, False, self.env)
        self.assertEqual(git(self.root, "status", "--porcelain"), b"")
        artifact = self.temp / "release-handoff"
        download_dir = self.temp / "download"
        download_dir.mkdir()
        path = download_dir / "handoff.zip"
        with zipfile.ZipFile(path, "w") as archive:
            for file in artifact.iterdir():
                archive.write(file, file.name)
        self.env["ARTIFACT_DIGEST"] = sha256(path.read_bytes())
        return read_artifact(download_dir, self.env["ARTIFACT_DIGEST"])

    def stage(self, evidence, manifest):
        provenance = {key: value for key, value in source_evidence().items() if key not in {"url", "packaging_changes"}}
        with patch.object(publish, "upstream_tag", return_value=provenance):
            return publish.stage_candidate(self.root, evidence, manifest, self.env)

    def test_preflight_validates_original_attempt_not_current_attempt(self):
        env = {**self.env, "GITHUB_RUN_ATTEMPT": "2", "ARTIFACT_DIGEST": "a" * 64}
        jobs = {"total_count": 1, "jobs": [{"name": "Update / Prepare", "head_sha": self.base,
                                             "run_id": 100, "run_attempt": 1, "conclusion": "success"}]}
        artifact = {"id": 200, "name": "release-handoff-100-1", "digest": "sha256:" + "a" * 64,
                    "expired": False, "workflow_run": {"id": 100, "head_sha": self.base, "head_branch": "main"}}
        with patch.object(publish, "verify_origin"), patch.object(publish, "gh_api", side_effect=[jobs, artifact]) as api:
            publish.publication_preflight(self.root, env, None)
        self.assertIn("/attempts/1/jobs", api.call_args_list[0].args[0])
        for changed in ({"expired": True}, {"name": "release-handoff-100-2"}, {"digest": "sha256:" + "b" * 64}):
            with self.subTest(changed=changed), patch.object(publish, "verify_origin"), \
                 patch.object(publish, "gh_api", side_effect=[jobs, {**artifact, **changed}]), self.assertRaises(OverlayPolicyError):
                publish.publication_preflight(self.root, env, None)
        jobs["jobs"][0]["conclusion"] = "failure"
        with patch.object(publish, "verify_origin"), patch.object(publish, "gh_api", return_value=jobs), self.assertRaises(OverlayPolicyError):
            publish.publication_preflight(self.root, env, None)

    def test_dry_run_and_untrusted_context_rejected(self):
        for changed in ({"DRY_RUN": "true"}, {"GITHUB_REF": "refs/heads/feature"},
                        {"PREPARE_RESULT": "failure"}, {"GITHUB_WORKFLOW_REF": "untrusted"}):
            with self.subTest(changed=changed), patch.object(publish, "gh_api") as api, self.assertRaises(OverlayPolicyError):
                publish.publication_preflight(self.root, {**self.env, **changed}, None)
            api.assert_not_called()

    def test_candidate_replay_rejects_changed_hash(self):
        evidence, manifest = self.make_artifact()
        evidence["files"]["README.md"] = "0" * 64
        with self.assertRaisesRegex(OverlayPolicyError, "Replayed candidate"):
            self.stage(evidence, manifest)
        self.assertIsNone(publish.remote_ref(self.root, REF, None))

    def test_stale_base_and_conflict_do_not_create_branch(self):
        evidence, manifest = self.make_artifact()
        tag, tree = self.stage(evidence, manifest)
        with patch.object(publish, "pull_requests", return_value=([], [{"title": "conflict"}])):
            with self.assertRaisesRegex(OverlayPolicyError, "conflicts"):
                publish.publish_candidate(self.root, tag, tree, evidence, None)
        with self.assertRaisesRegex(OverlayPolicyError, "Remote main differs"):
            publish.publish_candidate(self.root, tag, tree, {**evidence, "base": "c" * 40}, None)
        self.assertIsNone(publish.remote_ref(self.root, REF, None))

    def test_prepare_publish_and_retry_after_branch_creation(self):
        evidence, manifest = self.make_artifact()
        tag, tree = self.stage(evidence, manifest)
        real_run = subprocess.run
        prs = []
        def run(command, *args, **kwargs):
            if command[:3] == ["gh", "pr", "create"]:
                raise subprocess.CalledProcessError(1, command)
            return real_run(command, *args, **kwargs)
        with patch.object(publish, "pull_requests", return_value=([], [])), patch.object(publish.subprocess, "run", side_effect=run):
            with self.assertRaises(subprocess.CalledProcessError):
                publish.publish_candidate(self.root, tag, tree, evidence, None)
        head = publish.remote_ref(self.root, REF, None)
        self.assertIsNotNone(head)
        # A fresh checkout of the same original SHA replays the same tree; no Prepare rerun.
        git(self.root, "checkout", "--detach", self.base)
        self.env["GITHUB_RUN_ATTEMPT"] = "2"
        tag, new_tree = self.stage(evidence, manifest)
        self.assertEqual(tree, new_tree)
        def retry(command, *args, **kwargs):
            if command[:3] == ["gh", "pr", "create"]:
                self.assertIn("--draft", command)
                self.assertEqual(command[command.index("--head") + 1], BRANCH)
                prs.append({"state": "open", "draft": True, "head": {"sha": head},
                            "base": {"ref": "main", "sha": self.base, "repo": {"full_name": publish.REPOSITORY}},
                            "html_url": "https://github.com/example/repo/pull/1"})
                return subprocess.CompletedProcess(command, 0, "", "")
            return real_run(command, *args, **kwargs)
        with patch.object(publish, "pull_requests", side_effect=lambda *args: (list(prs), [])), \
             patch.object(publish.subprocess, "run", side_effect=retry):
            self.assertEqual(publish.publish_candidate(self.root, tag, tree, evidence, None), prs[0]["html_url"])
            self.assertEqual(publish.publish_candidate(self.root, tag, tree, evidence, None), prs[0]["html_url"])
        self.assertEqual(len(prs), 1)
        self.assertEqual(publish.remote_ref(self.root, REF, None), head)
        self.assertEqual(publish.remote_ref(self.root, publish.MAIN_REF, None), self.base)
