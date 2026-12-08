#!/usr/bin/env python3
"""Shared checks for release candidates and their handoff."""

from __future__ import annotations

import hashlib
import json
import re
import stat
import subprocess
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


def verify_candidate_index(root: Path, version: str, removed: str) -> str:
    expected = {(b"M", b"README.md"), (b"M", b"README.en.md"),
                (b"M", str(MANIFEST).encode()), (b"A", str(ebuild(version)).encode()),
                (b"D", str(ebuild(removed)).encode())}
    entries = git(root, "diff", "--cached", "--no-renames", "--name-status", "-z").split(b"\0")
    require(entries[-1] == b"" and len(entries) == 2 * len(expected) + 1
            and set(zip(entries[::2], entries[1::2])) == expected, "Unexpected staged candidate changes.")
    git(root, "diff", "--cached", "--check")
    for status, name in expected:
        path = name.decode()
        if status == b"D":
            mode = git(root, "ls-tree", "HEAD", "--", path)
            require(mode.startswith(b"100644 blob "), "Unexpected base file mode.")
        else:
            mode = git(root, "ls-files", "--stage", "--", path)
            require(mode.startswith(b"100644 "), "Unexpected staged file mode.")
    return git(root, "write-tree").decode().strip()


def read_artifact(download: Path) -> tuple[dict, bytes]:
    require(stat.S_ISDIR(download.lstat().st_mode), "Artifact download is not a regular directory.")
    paths = {path.name: path for path in download.iterdir()}
    require(set(paths) == {"release.json", "candidate.patch"}, "Unexpected artifact paths.")
    for path in paths.values():
        require(stat.S_ISREG(path.lstat().st_mode) and path.stat().st_size <= ARCHIVE_LIMIT,
                "Invalid artifact file.")
    return json.loads(paths["release.json"].read_bytes()), paths["candidate.patch"].read_bytes()
