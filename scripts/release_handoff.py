#!/usr/bin/env python3
"""Transfer only the generated Manifest and evidence; replay the rotation in Publish."""

from __future__ import annotations

import hashlib
import io
import json
import re
import stat
import subprocess
import zipfile
from pathlib import Path

from overlay_policy import OverlayPolicyError, parse_version, version_text

MANIFEST = Path("gui-apps/noctalia/Manifest")
ARCHIVE_LIMIT = 1024 * 1024
SHA = re.compile(r"[0-9a-f]{40}")
DIGEST = re.compile(r"[0-9a-f]{64}")


def require(condition: bool, message: str) -> None:
    if not condition:
        raise OverlayPolicyError(message)


def git(root: Path, *args: str, env: dict | None = None) -> bytes:
    result = subprocess.run(["git", "-C", str(root), *args], env=env, capture_output=True)
    require(result.returncode == 0, f"Git {args[0]} failed (exit {result.returncode}).")
    return result.stdout


def verify_checkout(root: Path, sha: str) -> None:
    require(bool(SHA.fullmatch(sha)), "Invalid base SHA.")
    require(git(root, "rev-parse", "HEAD").decode().strip() == sha, "Checkout differs from base.")
    require(not git(root, "status", "--porcelain", "--untracked-files=all"), "Checkout is not clean.")


def sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def canonical_version(tag: str) -> str:
    require(isinstance(tag, str) and tag.startswith("v"), "Invalid release tag.")
    version = version_text(parse_version(tag[1:]))
    require(tag == f"v{version}", "Invalid release tag.")
    return version


def ebuild(version: str) -> Path:
    return MANIFEST.parent / f"noctalia-{version}.ebuild"


def distfile(version: str) -> str:
    return f"noctalia-{version}.tar.gz"


def archive_integrity(path: Path) -> dict:
    with path.open("rb") as stream:
        hashes = {name: hashlib.new(name) for name in ("blake2b", "sha512")}
        size = 0
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            size += len(block)
            for digest in hashes.values():
                digest.update(block)
    return {"size": size, **{name: digest.hexdigest() for name, digest in hashes.items()}}


def manifest_entries(data: bytes) -> dict[str, str]:
    entries = {}
    for line in data.decode().splitlines():
        fields = line.split()
        require(len(fields) == 7 and fields[0] == "DIST" and fields[1] not in entries
                and re.fullmatch(r"[1-9][0-9]*", fields[2]) is not None
                and fields[3] == "BLAKE2B" and fields[5] == "SHA512"
                and all(re.fullmatch(r"[0-9a-f]{128}", fields[i]) for i in (4, 6)),
                "Invalid Manifest DIST entry.")
        entries[fields[1]] = line
    return entries


def verify_manifest(data: bytes, base: bytes, candidate: str, fallback: str, archive: dict) -> None:
    entries = manifest_entries(data)
    name, retained = distfile(candidate), distfile(fallback)
    require(set(entries) == {name, retained}, "Unexpected Manifest entry set.")
    expected = ["DIST", name, str(archive["size"]), "BLAKE2B", archive["blake2b"], "SHA512", archive["sha512"]]
    require(entries[name].split() == expected, "Manifest differs from verified archive.")
    require(entries[retained] == manifest_entries(base).get(retained), "Retained DIST changed.")


def candidate_hashes(root: Path, version: str) -> dict[str, str]:
    files = (Path("README.md"), Path("README.en.md"), MANIFEST, ebuild(version))
    for path in files:
        require(stat.S_ISREG((root / path).lstat().st_mode), f"Not a regular candidate file: {path}")
    return {str(path): sha256((root / path).read_bytes()) for path in files}


def read_artifact(download: Path, digest: str) -> tuple[dict, bytes]:
    require(stat.S_ISDIR(download.lstat().st_mode), "Artifact download is not a regular directory.")
    paths = list(download.iterdir())
    require(len(paths) == 1 and stat.S_ISREG(paths[0].lstat().st_mode), "Expected one regular artifact ZIP.")
    require(paths[0].stat().st_size <= ARCHIVE_LIMIT, "Artifact is too large.")
    data = paths[0].read_bytes()
    require(sha256(data) == digest, "Artifact SHA256 differs from upload.")
    # No extraction: read exactly two regular files as data, never execute artifact content.
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        entries = archive.infolist()
        require(len(entries) == 2 and {entry.filename for entry in entries} == {"release.json", "Manifest"},
                "Unexpected artifact paths.")
        for entry in entries:
            require(entry.orig_filename == entry.filename and not entry.is_dir()
                    and stat.S_IFMT(entry.external_attr >> 16) in (0, stat.S_IFREG)
                    and entry.file_size <= ARCHIVE_LIMIT, "Invalid artifact entry.")
        return json.loads(archive.read("release.json")), archive.read("Manifest")
