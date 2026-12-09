#!/usr/bin/env python3
"""Shared checks for release candidates and their handoff."""

from __future__ import annotations

import hashlib
import json
import os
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


def git(root: Path, *args: str, env: dict | None = None, input: bytes | None = None) -> bytes:
    result = subprocess.run(["git", "-C", str(root), *args], env=env, input=input, capture_output=True)
    if result.returncode:
        output = (result.stdout + b"\n" + result.stderr).decode("utf-8", errors="replace").lower()
        reasons = ("non-fast-forward", "fetch first", "authentication failed", "permission denied",
                   "could not read from remote repository", "not a git repository", "invalid object name",
                   "bad revision", "does not exist", "already exists", "patch does not apply",
                   "patch failed", "corrupt patch", "does not match index", "trailing whitespace",
                   "failed to push some refs", "connection refused", "could not resolve host")
        reason = next((item for item in reasons if item in output), "details suppressed")
        raise OverlayPolicyError(f"Git {args[0]} failed (exit {result.returncode}): {reason}.")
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
        size = os.fstat(stream.fileno()).st_size
        hashes = {}
        for name in ("blake2b", "sha512"):
            stream.seek(0)
            hashes[name] = hashlib.file_digest(stream, name).hexdigest()
    return {"size": size, **hashes}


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
    actual = set(zip(entries[::2], entries[1::2]))
    if entries[-1] != b"" or len(entries) != 2 * len(expected) + 1 or actual != expected:
        missing = sorted(expected - actual)
        unexpected = sorted(actual - expected)
        raise OverlayPolicyError(f"Unexpected staged candidate changes: missing {missing!r}; unexpected {unexpected!r}.")
    git(root, "diff", "--cached", "--check")
    for status, name in expected:
        path = name.decode()
        if status == b"D":
            mode = git(root, "ls-tree", "HEAD", "--", path)
            require(mode.startswith(b"100644 blob "), f"Unexpected base file mode: {path} (D).")
        else:
            mode = git(root, "ls-files", "--stage", "--", path)
            require(mode.startswith(b"100644 "), f"Unexpected staged file mode: {path} ({status.decode()}).")
    return git(root, "write-tree").decode().strip()


def read_artifact(download: Path) -> tuple[dict, bytes]:
    require(stat.S_ISDIR(download.lstat().st_mode), "Artifact download is not a regular directory.")
    paths = {path.name: path for path in download.iterdir()}
    require(set(paths) == {"release.json", "candidate.patch"}, "Unexpected artifact paths.")
    for path in paths.values():
        require(stat.S_ISREG(path.lstat().st_mode) and path.stat().st_size <= ARCHIVE_LIMIT,
                "Invalid artifact file.")
    return json.loads(paths["release.json"].read_bytes()), paths["candidate.patch"].read_bytes()
