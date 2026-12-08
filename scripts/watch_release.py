#!/usr/bin/env python3
"""Discover a stable upstream release and report its immutable Git identity."""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
from pathlib import Path

from overlay_policy import OverlayPolicyError, parse_version, validate_overlay, version_text

UPSTREAM = "noctalia-dev/noctalia"
SHA = re.compile(r"[0-9a-f]{40}")
REPOSITORY = re.compile(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+")


def gh_api(endpoint: str, *fields: str, paginate: bool = False) -> object:
    """Run a read-only GitHub API request and reject errors or invalid JSON."""
    command = ["gh", "api", "--method", "GET", endpoint]
    if paginate:
        command.extend(("--paginate", "--slurp"))
    for field in fields:
        command.extend(("-f", field))
    try:
        result = subprocess.run(command, check=True, capture_output=True, text=True, timeout=30)
        return json.loads(result.stdout)
    except subprocess.CalledProcessError as error:
        raise ValueError(f"gh API request failed for {endpoint}: {error.stderr.strip()}") from error
    except (OSError, subprocess.TimeoutExpired, ValueError) as error:
        raise ValueError(f"gh API request failed for {endpoint}: {error}") from error


def resolve_tag(tag: str) -> dict:
    """Resolve one canonical release tag; signature policy belongs to Prepare."""
    ref = gh_api(f"repos/{UPSTREAM}/git/ref/tags/{tag}")
    if not isinstance(ref, dict) or ref.get("ref") != f"refs/tags/{tag}" or not isinstance(ref.get("object"), dict):
        raise ValueError("Upstream tag ref response is invalid.")
    obj = ref["object"]
    sha = obj.get("sha")
    if not isinstance(sha, str) or SHA.fullmatch(sha) is None:
        raise ValueError("Upstream tag SHA is invalid.")
    tag_sha = None
    verification = None
    if obj.get("type") == "tag":
        tag_sha = sha
        annotated = gh_api(f"repos/{UPSTREAM}/git/tags/{sha}")
        if not isinstance(annotated, dict) or annotated.get("sha") != sha or annotated.get("tag") != tag or not isinstance(annotated.get("object"), dict):
            raise ValueError("Upstream annotated tag response is invalid.")
        verification = annotated.get("verification")
        obj = annotated["object"]
        sha = obj.get("sha")
    if obj.get("type") != "commit" or not isinstance(sha, str) or SHA.fullmatch(sha) is None:
        raise ValueError("Upstream tag does not identify a commit.")

    return {"tag_object_sha": tag_sha, "target_commit_sha": sha, "verification": verification}


def watch(root: Path, repository: str, *, dry_run: bool) -> dict:
    if REPOSITORY.fullmatch(repository) is None:
        raise ValueError("GITHUB_REPOSITORY has an invalid format.")
    release = gh_api(f"repos/{UPSTREAM}/releases/latest")
    if not isinstance(release, dict) or release.get("draft") is not False or release.get("prerelease") is not False:
        raise ValueError("Latest upstream release response is invalid or not stable.")
    tag = release.get("tag_name")
    if not isinstance(tag, str) or not tag.startswith("v"):
        raise ValueError("Latest upstream release has an invalid tag.")
    version = parse_version(tag[1:])
    if tag != f"v{version_text(version)}" or release.get("html_url") != f"https://github.com/{UPSTREAM}/releases/tag/{tag}":
        raise ValueError("Latest upstream release has an invalid tag or URL.")

    identity = resolve_tag(tag)

    current = validate_overlay(root).current.version
    result = {
        "outcome": "up-to-date",
        "packaged_version": version_text(current),
        "release": {"tag": tag, "version": list(version), "url": release["html_url"],
                    "tag_object_sha": identity["tag_object_sha"],
                    "target_commit_sha": identity["target_commit_sha"]},
    }
    if version <= current:
        return result

    title = f"[release-bump] Noctalia {tag}"
    branch = f"automation/noctalia-{tag}"
    query = f'repo:{repository} is:pr is:open in:title "{title}"'
    search = gh_api("search/issues", f"q={query}", "per_page=1")
    if (not isinstance(search, dict) or search.get("incomplete_results") is not False
            or type(search.get("total_count")) is not int or search["total_count"] < 0
            or not isinstance(search.get("items"), list)
            or len(search["items"]) != min(search["total_count"], 1)
            or any(not isinstance(item, dict) or item.get("state") != "open"
                   or not isinstance(item.get("pull_request"), dict) for item in search["items"])):
        raise ValueError("GitHub pull request search response is incomplete or malformed.")
    owner = repository.split("/", 1)[0]
    pulls = gh_api(f"repos/{repository}/pulls", "state=open", f"head={owner}:{branch}", "per_page=100")
    if not isinstance(pulls, list) or len(pulls) >= 100:
        raise ValueError("GitHub exact-head pull request response is inconclusive.")
    for pull in pulls:
        if (not isinstance(pull, dict) or pull.get("state") != "open"
                or not isinstance(pull.get("head"), dict) or pull["head"].get("ref") != branch
                or not isinstance(pull["head"].get("repo"), dict)
                or pull["head"]["repo"].get("full_name") != repository):
            raise ValueError("GitHub exact-head pull request response is inconclusive.")
    result["outcome"] = "already-reported" if search["total_count"] or pulls else "dry-run" if dry_run else "release-available"
    return result


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--repository-root", type=Path, default=Path.cwd())
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--result-json", type=Path, required=True)
    parser.add_argument("--github-output", type=Path)
    parser.add_argument("--summary", type=Path)
    args = parser.parse_args()
    try:
        result = watch(args.repository_root, os.environ.get("GITHUB_REPOSITORY", ""), dry_run=args.dry_run)
        args.result_json.write_text(json.dumps(result, sort_keys=True) + "\n", encoding="utf-8")
        outcome, release = result["outcome"], result["release"]
        if args.github_output:
            with args.github_output.open("a", encoding="utf-8") as output:
                output.write(f"has_update={str(outcome in {'release-available', 'dry-run'}).lower()}\noutcome={outcome}\nrelease_tag={release['tag']}\n"
                             f"target_commit_sha={release['target_commit_sha']}\ntag_object_sha={release['tag_object_sha'] or ''}\n")
        if args.summary:
            with args.summary.open("a", encoding="utf-8") as summary:
                summary.write(f"## Noctalia release watcher\n\n- Packaged version: `{result['packaged_version']}`\n- Latest release: [`{release['tag']}`]({release['url']})\n- Target commit: `{release['target_commit_sha']}`\n- Result: `{outcome}`\n")
        print(f"Watcher result: {outcome}.")
        return 0
    except (OverlayPolicyError, ValueError, OSError) as error:
        print(f"Watcher error: {error}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
