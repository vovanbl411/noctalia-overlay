import gzip
import hashlib
import io
import json
import stat
import subprocess
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parents[1] / "scripts"))
from overlay_policy import OverlayPolicyError
from prepare_release import verify_git_archive
from release_handoff import archive_integrity, read_artifact, sha256, verify_manifest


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
        self.archive = self.download / "candidate.zip"

    def write_zip(self, extras=(), special=None):
        with zipfile.ZipFile(self.archive, "w") as archive:
            archive.writestr("release.json", json.dumps({"base": "a" * 40}))
            info = zipfile.ZipInfo("Manifest")
            if special:
                info.external_attr = special << 16
            archive.writestr(info, b"manifest")
            for name in extras:
                archive.writestr(name, "unexpected")
        return sha256(self.archive.read_bytes())

    def test_artifact_digest_and_exact_files(self):
        digest = self.write_zip()
        self.assertEqual(read_artifact(self.download, digest), ({"base": "a" * 40}, b"manifest"))
        with self.assertRaisesRegex(OverlayPolicyError, "SHA256"):
            read_artifact(self.download, "0" * 64)

    def test_artifact_rejects_extra_path_or_symlink(self):
        for extra in ("../escape", "scripts/publish_release.py", "Manifest"):
            with self.subTest(extra=extra), self.assertRaises(OverlayPolicyError):
                read_artifact(self.download, self.write_zip((extra,)))
        with self.assertRaisesRegex(OverlayPolicyError, "entry"):
            read_artifact(self.download, self.write_zip(special=stat.S_IFLNK | 0o777))

    def test_manifest_binds_verified_source_and_retained_entry(self):
        archive = self.root / "archive"
        archive.write_bytes(b"checked source")
        integrity = archive_integrity(archive)
        self.assertEqual(integrity["sha512"], hashlib.sha512(b"checked source").hexdigest())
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
