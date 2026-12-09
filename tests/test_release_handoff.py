import gzip
import hashlib
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).parents[1] / "scripts"))
from overlay_policy import OverlayPolicyError
from prepare_release import verify_git_archive
from release_handoff import archive_integrity, git, read_artifact, verify_manifest


def dist_line(version, integrity):
    return (f"DIST noctalia-{version}.tar.gz {integrity['size']} BLAKE2B "
            f"{integrity['blake2b']} SHA512 {integrity['sha512']}\n").encode()


class HandoffTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.download = self.root / "download"
        self.download.mkdir()
    def test_artifact_exact_files(self):
        (self.download / "release.json").write_text(json.dumps({"base": "a" * 40}))
        (self.download / "candidate.patch").write_bytes(b"patch")
        self.assertEqual(read_artifact(self.download), ({"base": "a" * 40}, b"patch"))
        (self.download / "extra").write_text("unexpected")
        with self.assertRaisesRegex(OverlayPolicyError, "paths"):
            read_artifact(self.download)
        (self.download / "extra").unlink()
        (self.download / "candidate.patch").unlink()
        (self.download / "candidate.patch").symlink_to(self.download / "release.json")
        with self.assertRaisesRegex(OverlayPolicyError, "file"):
            read_artifact(self.download)

    def test_git_failure_reports_safe_reason_without_credentials(self):
        stderr = b"fatal: Authentication failed for https://user:secret@example.invalid/\nAuthorization: Bearer secret\n"
        result = subprocess.CompletedProcess(["git"], 128, b"", stderr)
        with patch("release_handoff.subprocess.run", return_value=result):
            with self.assertRaises(OverlayPolicyError) as raised:
                git(self.root, "fetch", "origin")
        self.assertIn("authentication failed", str(raised.exception))
        self.assertNotIn("secret", str(raised.exception))
        self.assertNotIn("Authorization", str(raised.exception))

    def test_manifest_binds_verified_source_and_retained_entry(self):
        archive = self.root / "archive"
        archive.write_bytes(b"checked source")
        integrity = archive_integrity(archive)
        self.assertEqual(integrity["sha512"], hashlib.sha512(b"checked source").hexdigest())
        self.assertEqual(integrity["blake2b"], hashlib.blake2b(b"checked source").hexdigest())
        self.assertEqual(integrity["size"], len(b"checked source"))
        fallback = dist_line("5.6.0", {"size": 1, "blake2b": "a" * 128, "sha512": "b" * 128})
        candidate = dist_line("5.7.0", integrity)
        verify_manifest(fallback + candidate, fallback, "5.7.0", "5.6.0", integrity)
        for manifest in (candidate, fallback + candidate + candidate,
                         fallback + candidate.replace(b"5.7.0", b"5.8.0"),
                         fallback.replace(b" a", b" c", 1) + candidate,
                         fallback + candidate.replace(str(integrity["size"]).encode(), b"99", 1)):
            with self.subTest(manifest=manifest[:30]), self.assertRaises(OverlayPolicyError):
                verify_manifest(manifest, fallback, "5.7.0", "5.6.0", integrity)

    def test_source_archive_exact_commit_and_truncation(self):
        repo = self.root / "git"
        repo.mkdir()
        subprocess.run(["git", "init", "-q", str(repo)], check=True)
        (repo / "VERSION").write_text("5.7.0\n")
        subprocess.run(["git", "-C", str(repo), "add", "VERSION"], check=True)
        subprocess.run(["git", "-C", str(repo), "-c", "user.name=test", "-c", "user.email=test@example.invalid", "commit", "-qm", "source"], check=True)
        commit = subprocess.check_output(["git", "-C", str(repo), "rev-parse", "HEAD"]).decode().strip()
        tar = subprocess.check_output(["git", "-C", str(repo), "archive", "HEAD"])
        path = self.root / "source.tar.gz"
        path.write_bytes(gzip.compress(tar))
        verify_git_archive(path, commit)
        with self.assertRaises(OverlayPolicyError):
            verify_git_archive(path, "a" * 40)
        path.write_bytes(path.read_bytes()[:-10])
        with self.assertRaises(OverlayPolicyError):
            verify_git_archive(path, commit)
