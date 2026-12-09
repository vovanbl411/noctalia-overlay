#!/usr/bin/env python3
"""Prepare and validate one stable release in a disposable workspace."""
from __future__ import annotations

import argparse
import base64
import gzip
import json
import os
import shutil
import subprocess
import sys
import tarfile
import tempfile
import zlib
from dataclasses import dataclass
from pathlib import Path

from overlay_policy import OverlayPolicyError, Version, overlay_state, parse_version, update_readme_versions, validate_overlay, version_text
from release_handoff import MANIFEST, SHA, archive_integrity, canonical_version, distfile, ebuild, git, require, verify_candidate_index, verify_checkout, verify_manifest
from watch_release import UPSTREAM, gh_api, resolve_tag

SOURCE_URI = 'SRC_URI="https://github.com/noctalia-dev/noctalia/archive/v${PV}.tar.gz -> ${P}.tar.gz"'
PACKAGING_FILES = ("PACKAGING.md", "meson.build", "meson_options.txt")


@dataclass(frozen=True)
class Rotation:
    """The ebuild changes required to make a release candidate."""

    removed: Version
    fallback: Version
    candidate: Version
    source_ebuild: Path
    target_ebuild: Path


@dataclass(frozen=True)
class PrepareResult:
    """The outcome of preparing one release."""

    outcome: str
    rotation: Rotation | None = None


def plan_rotation(repository_root: Path, release_version: Version) -> Rotation | None:
    """Return the safe two-version rotation, or None when already packaged."""
    state = validate_overlay(repository_root)
    if release_version <= state.current.version:
        return None
    target = state.current.path.with_name(
        f"noctalia-{version_text(release_version)}.ebuild"
    )
    if target.exists():
        raise OverlayPolicyError(f"Target ebuild already exists: {target.name}.")
    return Rotation(
        removed=state.fallback.version,
        fallback=state.current.version,
        candidate=release_version,
        source_ebuild=state.current.path,
        target_ebuild=target,
    )


def prepare_release(
    repository_root: Path, release_version: Version, *, dry_run: bool
) -> PrepareResult:
    """Copy current, remove old fallback, and update README as one rotation."""
    rotation = plan_rotation(repository_root, release_version)
    if rotation is None:
        return PrepareResult("up-to-date")
    if dry_run:
        return PrepareResult("dry-run", rotation)

    # Сначала копируем ebuild: при ошибке подготовки overlay не останется с
    # единственным stable ebuild до удаления старого fallback.
    shutil.copy2(rotation.source_ebuild, rotation.target_ebuild)
    rotation.source_ebuild.with_name(
        f"noctalia-{version_text(rotation.removed)}.ebuild"
    ).unlink()
    state = overlay_state(repository_root)
    for readme_name in ("README.md", "README.en.md"):
        update_readme_versions(repository_root / readme_name, state)
    validate_overlay(repository_root)
    return PrepareResult("prepared", rotation)


def upstream_tag(tag: str, commit: str = "", tag_object: str = "") -> dict:
    canonical_version(tag)
    identity = resolve_tag(tag)
    if commit:
        require(identity["target_commit_sha"] == commit and (identity["tag_object_sha"] or "") == tag_object,
                "Upstream tag changed after discovery.")
    verification = identity.pop("verification")
    if identity["tag_object_sha"]:
        require(isinstance(verification, dict) and type(verification.get("verified")) is bool
                and isinstance(verification.get("reason"), str) and bool(verification["reason"]),
                "Invalid GitHub signature verification metadata.")
        verified, reason = verification["verified"], verification["reason"]
        require((verified and reason == "valid") or (not verified and reason not in {"valid", "not-applicable"}),
                "Inconsistent tag verification result.")
        if verified:
            payload = verification.get("payload")
            require(isinstance(payload, str) and payload.splitlines()[:3] == [
                f"object {identity['target_commit_sha']}", "type commit", f"tag {tag}"],
                "GitHub verified payload does not identify this tag and commit.")
    else:
        verified, reason = False, "not-applicable"
    return {"tag": tag, **identity, "signature_verified": verified, "verification_reason": reason}


def upstream_version(commit: str, version: str) -> None:
    payload = gh_api(f"repos/{UPSTREAM}/contents/VERSION", f"ref={commit}")
    require(isinstance(payload, dict) and payload.get("type") == "file" and payload.get("encoding") == "base64",
            "Invalid upstream VERSION response.")
    content = base64.b64decode("".join(payload["content"].split()), validate=True).decode()
    require(content in (version, version + "\n", version + "\r\n"), "Upstream VERSION differs from release.")


def packaging_blobs(commit: str) -> dict:
    obj = gh_api(f"repos/{UPSTREAM}/git/commits/{commit}")
    require(isinstance(obj, dict) and obj.get("sha") == commit, "Unexpected upstream commit.")
    tree = obj["tree"]["sha"]
    require(isinstance(tree, str) and SHA.fullmatch(tree) is not None, "Invalid tree SHA.")
    payload = gh_api(f"repos/{UPSTREAM}/git/trees/{tree}")
    require(isinstance(payload, dict) and payload.get("sha") == tree
            and payload.get("truncated") is False and isinstance(payload.get("tree"), list), "Incomplete upstream tree.")
    files = {}
    for entry in payload["tree"]:
        name = entry["path"]
        if name in PACKAGING_FILES:
            require(name not in files and entry["type"] == "blob" and SHA.fullmatch(entry["sha"]) is not None,
                    "Invalid packaging file identity.")
            files[name] = entry["sha"]
    return files


def inspect_upstream(tag: str, current: str, commit: str, tag_object: str) -> dict:
    release = gh_api(f"repos/{UPSTREAM}/releases/tags/{tag}")
    require(isinstance(release, dict) and release.get("tag_name") == tag
            and release.get("draft") is False and release.get("prerelease") is False,
            "Not a stable upstream release.")
    provenance = upstream_tag(tag, commit, tag_object)
    upstream_version(provenance["target_commit_sha"], canonical_version(tag))
    previous = upstream_tag(f"v{current}")
    upstream_version(previous["target_commit_sha"], current)
    before, after = packaging_blobs(previous["target_commit_sha"]), packaging_blobs(provenance["target_commit_sha"])
    changes = {name: "unchanged" if before.get(name) == after.get(name) else "modified" for name in PACKAGING_FILES}
    return {**provenance, "url": source_url(tag), "packaging_changes": changes}


def verify_git_archive(path: Path, commit: str) -> None:
    """Read the whole gzip and tar before accepting Git's early commit-ID result."""
    try:
        with tempfile.TemporaryFile() as tar, gzip.open(path, "rb") as compressed:
            shutil.copyfileobj(compressed, tar)
            tar.seek(0)
            with tarfile.open(fileobj=tar, mode="r:") as archive:
                initial_comment = archive.pax_headers.get("comment")
                for _member in archive:
                    pass
                final_comment = archive.pax_headers.get("comment")
                tar.seek(archive.offset)
                # tarfile can stop at an invalid header or EOF. Require the tar
                # terminator and zero-only padding beyond the last parsed member.
                if tar.read(1024) != bytes(1024) or any(
                    any(block) for block in iter(lambda: tar.read(65536), b"")
                ):
                    raise OverlayPolicyError("Source tar is incomplete or has invalid trailing data.")
            tar.seek(0)
            # Git intentionally reads only a prefix. A seekable file avoids SIGPIPE.
            result = subprocess.run(
                ["git", "get-tar-commit-id"], stdin=tar, capture_output=True, check=False
            )
    except (EOFError, OSError, tarfile.TarError, zlib.error) as error:
        raise OverlayPolicyError("Source gzip/tar integrity check failed.") from error
    if (
        result.returncode or result.stdout != (commit + "\n").encode("ascii")
        or initial_comment != commit or final_comment != commit
    ):
        raise OverlayPolicyError("Source tar commit ID is missing, malformed or different from discovery.")


def source_url(tag: str) -> str:
    return f"https://github.com/{UPSTREAM}/archive/{tag}.tar.gz"


def download_source(tag: str, commit: str, path: Path) -> dict:
    url = source_url(tag)
    result = subprocess.run(["curl", "--disable", "--fail", "--silent", "--show-error", "--location",
                             "--max-redirs", "3", "--proto", "=https", "--proto-redir", "=https",
                             "--max-time", "180", "--output", str(path), "--write-out", "%{url_effective}", url],
                            check=True, capture_output=True, text=True)
    require(result.stdout in {url, f"https://codeload.github.com/{UPSTREAM}/tar.gz/refs/tags/{tag}",
                              f"https://codeload.github.com/{UPSTREAM}/tar.gz/{tag}"}, "Unexpected archive URL.")
    verify_git_archive(path, commit)
    return archive_integrity(path)


def validate_candidate(workspace: Path, distdir: Path) -> None:
    # Do not pass the GitHub token or runner credentials to package tools.
    env = {key: os.environ[key] for key in ("PATH", "HOME", "USER", "LANG", "LC_ALL", "TMPDIR", "PYTHONDONTWRITEBYTECODE") if key in os.environ}
    subprocess.run(["pmaint", "sync", "--import-masters", "."], cwd=workspace, env=env, check=True)
    subprocess.run(["pkgdev", "manifest", "--distdir", str(distdir), "gui-apps/noctalia"], cwd=workspace, env=env, check=True)
    subprocess.run(["pkgcheck", "scan", "--exit"], cwd=workspace, env=env, check=True)


def prepare(root: Path, tag: str, commit: str, tag_object: str, dry_run: bool, env: dict) -> None:
    base = env["GITHUB_SHA"]
    verify_checkout(root, base)
    version = canonical_version(tag)
    state = validate_overlay(root)
    current = version_text(state.current.version)
    require(parse_version(version) > parse_version(current), "Release is not newer than the packaged version.")
    require(not tag_object or bool(commit), "Tag object requires an expected commit.")
    if "/release-watcher.yml@" in env.get("GITHUB_WORKFLOW_REF", ""):
        require(bool(commit), "Watcher must provide the expected commit.")
    source = inspect_upstream(tag, current, commit, tag_object)
    print(f"Candidate {tag} at {source['target_commit_sha']}; retain {current}")
    if dry_run:
        with Path(env["GITHUB_STEP_SUMMARY"]).open("a") as summary:
            print(f"Dry-run: remove {version_text(state.fallback.version)}, retain {current}, add {version}.", file=summary)
            print("Source archive, pkgcore validation, artifact and Publish: not run.", file=summary)
        return
    temp = Path(env["RUNNER_TEMP"])
    workspace = temp / "noctalia-overlay"
    # Check out the verified local commit without carrying the checkout's remote or credentials.
    subprocess.run(["git", "clone", "--no-local", "--no-checkout", str(root.resolve()), str(workspace)],
                   check=True, capture_output=True)
    git(workspace, "remote", "remove", "origin")
    git(workspace, "checkout", "--detach", base)
    verify_checkout(workspace, base)
    rotation = prepare_release(workspace, parse_version(version), dry_run=False).rotation
    require(rotation is not None, "Missing rotation.")
    require(SOURCE_URI in (workspace / ebuild(version)).read_text().splitlines(), "Unexpected SRC_URI.")
    git(workspace, "add", "-A", "--", ".", ":(exclude)metadata/md5-cache/**")
    rotation_tree = git(workspace, "write-tree").decode().strip()
    distdir = temp / "noctalia-distfiles"
    distdir.mkdir()
    path = distdir / distfile(version)
    integrity = download_source(tag, source["target_commit_sha"], path)
    validate_candidate(workspace, distdir)
    require(archive_integrity(path) == integrity, "Distfile changed during pkgcore checks.")
    verify_manifest((workspace / MANIFEST).read_bytes(), (root / MANIFEST).read_bytes(), version, current, integrity)
    # Validation may create metadata cache, but must not change the prepared files.
    for options in ((), ("--cached", rotation_tree)):
        changes = git(workspace, "diff", "--no-renames", "--name-status", "-z", *options, "--", ".",
                      ":(exclude)gui-apps/noctalia/Manifest", ":(exclude)metadata/md5-cache/**")
        if changes:
            entries = changes.split(b"\0")[:-1]
            raise OverlayPolicyError(f"Validation changed prepared paths and operations: {entries!r}.")
    git(workspace, "add", "-A", "--", ".", ":(exclude)metadata/md5-cache/**")
    tree = verify_candidate_index(workspace, version, version_text(state.fallback.version))
    validate_overlay(workspace)
    evidence = {"base": base, "tree": tree, "run": env["GITHUB_RUN_ID"],
                "attempt": env["GITHUB_RUN_ATTEMPT"], "tag": tag, "source": source}
    handoff = temp / "release-handoff"
    handoff.mkdir()
    (handoff / "release.json").write_text(json.dumps(evidence, indent=2) + "\n")
    (handoff / "candidate.patch").write_bytes(git(workspace, "diff", "--cached", "--binary", "--full-index", "--no-renames", "--no-ext-diff", "--no-textconv"))
    with Path(env["GITHUB_STEP_SUMMARY"]).open("a") as summary:
        summary.write(f"\nSource, rotation, Manifest and pkgcheck: passed.\n\n```json\n{json.dumps(evidence, indent=2)}\n```\n")


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--repository-root", type=Path, default=Path.cwd())
    parser.add_argument("--release-tag", required=True)
    parser.add_argument("--commit", default="")
    parser.add_argument("--tag-object", default="")
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()
    try:
        prepare(args.repository_root, args.release_tag, args.commit, args.tag_object, args.dry_run, dict(os.environ))
        return 0
    except (OverlayPolicyError, OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError) as error:
        print(f"Prepare failed: {error}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
