import base64
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).parents[1] / "scripts"))
import prepare_release as prepare
from overlay_policy import OverlayPolicyError
from release_handoff import MANIFEST, archive_integrity, git
from test_release_handoff import dist_line

REPO = Path(__file__).parents[1]
COMMIT = "a" * 40
TAG_OBJECT = "b" * 40


def copy_overlay(root):
    package = root / "gui-apps/noctalia"
    package.mkdir(parents=True)
    for version in ("5.5.0", "5.6.0"):
        (package / f"noctalia-{version}.ebuild").write_text(f"EAPI=8\n{prepare.SOURCE_URI}\n")
    (root / MANIFEST).write_bytes(b"".join(dist_line(version, {
        "size": 1, "blake2b": "a" * 128, "sha512": "b" * 128}) for version in ("5.5.0", "5.6.0")))
    for name in ("README.md", "README.en.md"):
        (root / name).write_text("<!-- noctalia-versions:start -->\n`gui-apps/noctalia-5.6.0`\n"
                                "`gui-apps/noctalia-5.5.0`\n<!-- noctalia-versions:end -->\n")
    (root / "scripts").mkdir()
    git(root, "init", "--object-format=sha1", "-q")
    git(root, "add", "-A")
    git(root, "-c", "user.name=test", "-c", "user.email=test@example.invalid", "commit", "-qm", "base")
    return git(root, "rev-parse", "HEAD").decode().strip()


def source_evidence():
    return {"tag": "v5.7.0", "target_commit_sha": COMMIT, "tag_object_sha": TAG_OBJECT,
            "signature_verified": True, "verification_reason": "valid", "url": prepare.source_url("v5.7.0"),
            "packaging_changes": dict.fromkeys(prepare.PACKAGING_FILES, "unchanged")}


class PrepareTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.temp = Path(temp.name)
        self.root = self.temp / "overlay"
        self.root.mkdir()
        self.base = copy_overlay(self.root)
        self.env = {"GITHUB_SHA": self.base, "RUNNER_TEMP": str(self.temp), "GITHUB_RUN_ID": "100",
                    "GITHUB_RUN_ATTEMPT": "1", "GITHUB_STEP_SUMMARY": str(self.temp / "summary")}

    def test_rotation_retains_old_current_updates_both_readmes(self):
        before = (self.root / "gui-apps/noctalia/noctalia-5.6.0.ebuild").read_bytes()
        result = prepare.prepare_release(self.root, (5, 7, 0), dry_run=False)
        self.assertEqual(result.outcome, "prepared")
        self.assertFalse((self.root / "gui-apps/noctalia/noctalia-5.5.0.ebuild").exists())
        self.assertEqual((self.root / "gui-apps/noctalia/noctalia-5.7.0.ebuild").read_bytes(), before)
        self.assertEqual((self.root / "gui-apps/noctalia/noctalia-5.6.0.ebuild").read_bytes(), before)
        for name in ("README.md", "README.en.md"):
            self.assertIn("noctalia-5.7.0", (self.root / name).read_text())
        self.assertEqual(prepare.prepare_release(self.root, (5, 7, 0), dry_run=False).outcome, "up-to-date")

    def test_dry_run_never_creates_workspace_or_artifact(self):
        with patch.object(prepare, "inspect_upstream", return_value=source_evidence()), \
             patch.object(prepare, "download_source") as download, patch.object(prepare, "validate_candidate") as gentoo:
            prepare.prepare(self.root, "v5.7.0", COMMIT, TAG_OBJECT, True, self.env)
        download.assert_not_called()
        gentoo.assert_not_called()
        self.assertFalse((self.temp / "noctalia-overlay").exists())
        self.assertFalse((self.temp / "release-handoff").exists())
        self.assertEqual(git(self.root, "status", "--porcelain"), b"")

    def test_moved_tag_and_invalid_version_fail(self):
        with patch.object(prepare, "resolve_tag", return_value={"target_commit_sha": "c" * 40, "tag_object_sha": TAG_OBJECT, "verification": {}}):
            with self.assertRaisesRegex(OverlayPolicyError, "changed"):
                prepare.upstream_tag("v5.7.0", COMMIT, TAG_OBJECT)
        with patch.object(prepare, "gh_api", return_value={"type": "file", "encoding": "base64", "content": base64.b64encode(b"5.6.0\n").decode()}):
            with self.assertRaisesRegex(OverlayPolicyError, "VERSION"):
                prepare.upstream_version(COMMIT, "5.7.0")

    def test_verified_signature_metadata_must_match_tag(self):
        verification = {"verified": True, "reason": "valid", "payload": f"object {COMMIT}\ntype commit\ntag v5.7.0\n"}
        identity = {"target_commit_sha": COMMIT, "tag_object_sha": TAG_OBJECT, "verification": verification}
        with patch.object(prepare, "resolve_tag", return_value=dict(identity)):
            self.assertTrue(prepare.upstream_tag("v5.7.0", COMMIT, TAG_OBJECT)["signature_verified"])
        verification["payload"] = "wrong"
        with patch.object(prepare, "resolve_tag", return_value=dict(identity)), self.assertRaises(OverlayPolicyError):
            prepare.upstream_tag("v5.7.0", COMMIT, TAG_OBJECT)

    def test_watcher_cannot_omit_expected_commit(self):
        with self.assertRaisesRegex(OverlayPolicyError, "Watcher must"):
            prepare.prepare(self.root, "v5.7.0", "", "", True,
                            {**self.env, "GITHUB_WORKFLOW_REF": "owner/repo/.github/workflows/release-watcher.yml@refs/heads/main"})

    def test_validation_commands_and_failures(self):
        workspace = self.temp / "candidate"
        distdir = self.temp / "distfiles"
        expected = [
            ["pmaint", "sync", "--import-masters", "."],
            ["pkgdev", "manifest", "--distdir", str(distdir), "gui-apps/noctalia"],
            ["pkgcheck", "scan", "--exit"],
        ]
        with patch.object(prepare.subprocess, "run") as run:
            prepare.validate_candidate(workspace, distdir)
        self.assertEqual([call.args[0] for call in run.call_args_list], expected)
        for call in run.call_args_list:
            self.assertEqual(call.kwargs["cwd"], workspace)
            self.assertTrue(call.kwargs["check"])
            self.assertNotIn("GH_TOKEN", call.kwargs["env"])
            self.assertNotIn("GITHUB_TOKEN", call.kwargs["env"])
        for index in range(len(expected)):
            with self.subTest(command=expected[index][0]), \
                 patch.object(prepare.subprocess, "run") as run:
                run.side_effect = [None] * index + [subprocess.CalledProcessError(1, expected[index])]
                with self.assertRaises(subprocess.CalledProcessError):
                    prepare.validate_candidate(workspace, distdir)
                self.assertEqual(run.call_count, index + 1)

    def test_changed_distfile_prevents_artifact(self):
        def download(tag, commit, path):
            path.write_bytes(b"verified")
            return archive_integrity(path)

        def tamper(workspace, distdir):
            (distdir / "noctalia-5.7.0.tar.gz").write_bytes(b"changed")

        with patch.object(prepare, "inspect_upstream", return_value=source_evidence()), \
             patch.object(prepare, "download_source", side_effect=download), \
             patch.object(prepare, "validate_candidate", side_effect=tamper):
            with self.assertRaisesRegex(OverlayPolicyError, "Distfile changed"):
                prepare.prepare(self.root, "v5.7.0", COMMIT, TAG_OBJECT, False, self.env)
        self.assertFalse((self.temp / "release-handoff").exists())

    def test_validation_cannot_stage_changes_to_prepared_files(self):
        def download(tag, commit, path):
            path.write_bytes(b"verified")
            return archive_integrity(path)

        def tamper(workspace, distdir):
            integrity = archive_integrity(distdir / "noctalia-5.7.0.tar.gz")
            fallback = (self.root / MANIFEST).read_bytes().splitlines(keepends=True)[1]
            (workspace / MANIFEST).write_bytes(fallback + dist_line("5.7.0", integrity))
            with (workspace / "README.md").open("a") as readme:
                readme.write("unexpected change\n")
            git(workspace, "add", "README.md")

        with patch.object(prepare, "inspect_upstream", return_value=source_evidence()), \
             patch.object(prepare, "download_source", side_effect=download), \
             patch.object(prepare, "validate_candidate", side_effect=tamper):
            with self.assertRaisesRegex(OverlayPolicyError, "README.md"):
                prepare.prepare(self.root, "v5.7.0", COMMIT, TAG_OBJECT, False, self.env)
        self.assertFalse((self.temp / "release-handoff").exists())

    def test_changed_fallback_manifest_prevents_artifact(self):
        def download(tag, commit, path):
            path.write_bytes(b"verified")
            return archive_integrity(path)

        def tamper(workspace, distdir):
            integrity = archive_integrity(distdir / "noctalia-5.7.0.tar.gz")
            fallback = (self.root / MANIFEST).read_bytes().splitlines(keepends=True)[1]
            (workspace / MANIFEST).write_bytes(fallback.replace(b" a", b" c", 1) + dist_line("5.7.0", integrity))

        with patch.object(prepare, "inspect_upstream", return_value=source_evidence()), \
             patch.object(prepare, "download_source", side_effect=download), \
             patch.object(prepare, "validate_candidate", side_effect=tamper):
            with self.assertRaisesRegex(OverlayPolicyError, "Retained DIST changed"):
                prepare.prepare(self.root, "v5.7.0", COMMIT, TAG_OBJECT, False, self.env)
        self.assertFalse((self.temp / "release-handoff").exists())

    def test_prepare_failure_creates_no_artifact(self):
        def download(tag, commit, path):
            path.write_bytes(b"source")
            return archive_integrity(path)
        with patch.object(prepare, "inspect_upstream", return_value=source_evidence()), \
             patch.object(prepare, "download_source", side_effect=download), \
             patch.object(prepare, "validate_candidate", side_effect=OverlayPolicyError("pkgcheck failed")):
            with self.assertRaisesRegex(OverlayPolicyError, "pkgcheck"):
                prepare.prepare(self.root, "v5.7.0", COMMIT, TAG_OBJECT, False, self.env)
        self.assertFalse((self.temp / "release-handoff").exists())
