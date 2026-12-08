#!/usr/bin/env python3
"""Prepare a Noctalia release rotation without talking to GitHub."""

from __future__ import annotations

import argparse
import base64
import binascii
import json
import re
import shutil
import sys
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

SCRIPT_DIRECTORY = str(Path(__file__).parent)
if SCRIPT_DIRECTORY not in sys.path:
    sys.path.insert(0, SCRIPT_DIRECTORY)

from watch_release import gh_api, UPSTREAM, SHA

from overlay_policy import (
    OverlayPolicyError,
    Version,
    overlay_state,
    parse_version,
    update_readme_versions,
    validate_overlay,
    version_text,
)



def upstream_tag(tag: str, expected_commit: str | None = None,
                 expected_object: str | None = None, *, compare_object: bool = False) -> dict:
    """Resolve a tag again, retaining GitHub's signature verification metadata."""
    ref = gh_api(f"repos/{UPSTREAM}/git/ref/tags/{tag}")
    if not isinstance(ref, dict) or ref.get("ref") != f"refs/tags/{tag}" or not isinstance(ref.get("object"), dict):
        raise OverlayPolicyError("Invalid upstream tag ref.")
    obj = ref["object"]
    sha = obj.get("sha")
    if not isinstance(sha, str) or not SHA.fullmatch(sha):
        raise OverlayPolicyError("Invalid upstream tag SHA.")
    tag_sha = None
    verification = None
    if obj.get("type") == "tag":
        tag_sha = sha
        annotated = gh_api(f"repos/{UPSTREAM}/git/tags/{sha}")
        if (not isinstance(annotated, dict) or annotated.get("sha") != sha
                or annotated.get("tag") != tag or not isinstance(annotated.get("object"), dict)):
            raise OverlayPolicyError("Upstream annotated tag identity changed.")
        obj = annotated["object"]
        verification = annotated.get("verification")
        if (not isinstance(verification, dict) or type(verification.get("verified")) is not bool
                or not isinstance(verification.get("reason"), str) or not verification["reason"]
                or not {"signature", "payload", "verified_at"}.issubset(verification)):
            raise OverlayPolicyError("Invalid tag signature verification metadata.")
        for field in ("signature", "payload", "verified_at"):
            if verification[field] is not None and not isinstance(verification[field], str):
                raise OverlayPolicyError("Invalid tag signature verification metadata.")
        if verification["verified_at"] is not None:
            try:
                timestamp = datetime.fromisoformat(verification["verified_at"].replace("Z", "+00:00"))
                if timestamp.utcoffset() is None:
                    raise ValueError("Missing timezone")
            except ValueError as error:
                raise OverlayPolicyError("Invalid tag verification timestamp.") from error
        if verification["verified"]:
            payload = verification.get("payload")
            signature = verification.get("signature")
            if (verification["reason"] != "valid" or not isinstance(payload, str)
                    or payload.split("\n\n", 1)[0].splitlines()[:3] !=
                    [f"object {obj.get('sha')}", "type commit", f"tag {tag}"]
                    or not isinstance(signature, str)
                    or not signature.startswith("-----BEGIN PGP SIGNATURE-----")
                    or not signature.strip().endswith("-----END PGP SIGNATURE-----")):
                raise OverlayPolicyError("Verified tag signature metadata is inconsistent.")
            lines = signature.strip().replace("\r\n", "\n").splitlines()[1:-1]
            while lines and not lines[0]:
                lines.pop(0)
            if lines and ": " in lines[0]:
                try:
                    separator = lines.index("")
                except ValueError as error:
                    raise OverlayPolicyError("Malformed OpenPGP signature.") from error
                if any(not re.fullmatch(r"[A-Za-z0-9-]+: .+", line) for line in lines[:separator]):
                    raise OverlayPolicyError("Malformed OpenPGP signature.")
                lines = lines[separator + 1:]
            try:
                if lines and lines[-1].startswith("="):
                    if len(base64.b64decode(lines.pop()[1:], validate=True)) != 3:
                        raise ValueError("Invalid checksum")
                if not lines or any(not line for line in lines) or not base64.b64decode("".join(lines), validate=True):
                    raise ValueError("Empty signature")
            except (ValueError, binascii.Error) as error:
                raise OverlayPolicyError("Malformed OpenPGP signature.") from error
        elif verification["reason"] in {"valid", "not-applicable"}:
            raise OverlayPolicyError("Unverified tag signature metadata is inconsistent.")
        sha = obj.get("sha")
    if (obj.get("type") != "commit" or not isinstance(sha, str) or not SHA.fullmatch(sha)
            or (expected_commit is not None and sha != expected_commit)
            or (compare_object and tag_sha != expected_object)):
        raise OverlayPolicyError("Upstream tag no longer matches the discovered identity.")
    return {"tag": tag, "tag_object_sha": tag_sha, "target_commit_sha": sha,
            "verification": verification}


def upstream_version(commit: str, version: Version) -> None:
    payload = gh_api(f"repos/{UPSTREAM}/contents/VERSION", f"ref={commit}")
    if (not isinstance(payload, dict) or payload.get("type") != "file"
            or payload.get("encoding") != "base64" or not isinstance(payload.get("content"), str)):
        raise OverlayPolicyError("Upstream VERSION response is invalid.")
    try:
        content = base64.b64decode("".join(payload["content"].split()), validate=True).decode("utf-8")
    except (ValueError, binascii.Error, UnicodeError) as error:
        raise OverlayPolicyError("Upstream VERSION content is invalid.") from error
    if re.fullmatch(re.escape(version_text(version)) + r"(?:\r?\n)?", content) is None:
        raise OverlayPolicyError("Upstream VERSION does not match the release at the exact commit.")


def upstream_packaging(commit: str) -> dict[str, str | None]:
    payload = gh_api(f"repos/{UPSTREAM}/git/commits/{commit}")
    if not isinstance(payload, dict) or payload.get("sha") != commit:
        raise OverlayPolicyError("Upstream commit response does not match the requested SHA.")
    tree = payload.get("tree")
    sha = tree.get("sha") if isinstance(tree, dict) else None
    if not isinstance(sha, str) or not SHA.fullmatch(sha):
        raise OverlayPolicyError("Upstream commit tree response is invalid.")
    payload = gh_api(f"repos/{UPSTREAM}/git/trees/{sha}")
    if (not isinstance(payload, dict) or payload.get("sha") != sha
            or payload.get("truncated") is not False or not isinstance(payload.get("tree"), list)):
        raise OverlayPolicyError("Upstream packaging tree is incomplete.")
    files = {name: None for name in ("PACKAGING.md", "meson.build", "meson_options.txt")}
    seen = set()
    for item in payload["tree"]:
        if not isinstance(item, dict):
            raise OverlayPolicyError("Upstream packaging tree is invalid.")
        name = item.get("path")
        if isinstance(name, str) and name in files:
            if name in seen or item.get("type") != "blob" or not isinstance(item.get("sha"), str) or not SHA.fullmatch(item["sha"]):
                raise OverlayPolicyError("Upstream packaging file identity is invalid.")
            seen.add(name)
            files[name] = item["sha"]
    return files


def inspect_upstream(root: Path, watch_result: Path) -> dict:
    """Bind the discovered release and packaging comparison to immutable commits."""
    result = json.loads(watch_result.read_text(encoding="utf-8"))
    release = result.get("release") if isinstance(result, dict) else None
    if not isinstance(release, dict) or result.get("outcome") not in {"release-available", "dry-run"}:
        raise OverlayPolicyError("Watcher result does not identify a candidate.")
    tag, commit, tag_sha = release.get("tag"), release.get("target_commit_sha"), release.get("tag_object_sha")
    if not isinstance(tag, str) or not tag.startswith("v"):
        raise OverlayPolicyError("Invalid discovered release tag.")
    version = parse_version(tag[1:])
    current = validate_overlay(root).current.version
    if (tag != f"v{version_text(version)}" or version <= current
            or result.get("packaged_version") != version_text(current)
            or release.get("version") != list(version)
            or release.get("url") != f"https://github.com/{UPSTREAM}/releases/tag/{tag}"
            or not isinstance(commit, str) or not SHA.fullmatch(commit)
            or (tag_sha is not None and (not isinstance(tag_sha, str) or not SHA.fullmatch(tag_sha)))):
        raise OverlayPolicyError("Watcher release identity or packaged version is invalid.")
    provenance = upstream_tag(tag, commit, tag_sha, compare_object=True)
    upstream_version(commit, version)
    previous = upstream_tag(f"v{version_text(current)}")
    upstream_version(previous["target_commit_sha"], current)
    before = upstream_packaging(previous["target_commit_sha"])
    after = upstream_packaging(commit)
    changes = {name: "not present" if after[name] is None else
               "unchanged" if before[name] == after[name] else "modified" for name in before}
    return {"release": release, "provenance": provenance, "packaging_changes": changes}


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


def summary_lines(result: PrepareResult) -> tuple[str, ...]:
    """Return GitHub Step Summary lines for a prepared or dry-run rotation."""
    if result.rotation is None:
        return ("## Noctalia release preparation", "", "- Result: `up-to-date`")
    rotation = result.rotation
    description = (
        "Planned rotation (package files unchanged)"
        if result.outcome == "dry-run"
        else "Completed rotation"
    )
    return (
        "## Noctalia release preparation",
        "",
        f"- Result: `{result.outcome}` — {description}",
        f"- Old fallback: `{version_text(rotation.removed)}`",
        f"- Fallback after rotation: `{version_text(rotation.fallback)}`",
        f"- Candidate: `{version_text(rotation.candidate)}`",
    )


def write_github_output(path: Path, result: PrepareResult) -> None:
    """Write simple workflow outputs without exposing untrusted values to shell."""
    lines = [f"outcome={result.outcome}"]
    if result.rotation is not None:
        lines.extend(
            (
                f"removed_version={version_text(result.rotation.removed)}",
                f"fallback_version={version_text(result.rotation.fallback)}",
                f"candidate_version={version_text(result.rotation.candidate)}",
            )
        )
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--repository-root", type=Path, default=Path.cwd())
    parser.add_argument("--watch-result", type=Path, required=True)
    parser.add_argument("--upstream-evidence", type=Path, required=True)
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--github-output", type=Path)
    parser.add_argument("--summary", type=Path)
    args = parser.parse_args()

    try:
        evidence = inspect_upstream(args.repository_root, args.watch_result)
        tag = evidence["release"]["tag"]
        result = prepare_release(
            args.repository_root, parse_version(tag[1:]), dry_run=args.dry_run
        )
        args.upstream_evidence.write_text(
            json.dumps(evidence, sort_keys=True) + "\n", encoding="utf-8"
        )
        if args.github_output is not None:
            write_github_output(args.github_output, result)
        if args.summary is not None:
            with args.summary.open("a", encoding="utf-8") as summary:
                summary.write("\n".join(summary_lines(result)) + "\n")
        return 0
    except (OverlayPolicyError, ValueError, OSError) as error:
        print(f"Release preparation error: {error}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
