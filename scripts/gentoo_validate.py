#!/usr/bin/env python3
"""Run the candidate Gentoo checks in disposable containers."""

from __future__ import annotations

import os
import subprocess
import sys
import tempfile
from collections.abc import Mapping
from pathlib import Path


def validate(env: Mapping[str, str]) -> None:
    temp = Path(env["RUNNER_TEMP"])
    workspace = temp / "noctalia-overlay"
    if (workspace / ".git").exists() or (workspace / ".git").is_symlink():
        raise ValueError("Sanitized workspace contains .git.")
    fd, checks_name = tempfile.mkstemp(prefix="noctalia-gentoo-checks.", dir=temp)
    os.close(fd)
    checks = Path(checks_name)
    created = False
    try:
        subprocess.run(
            ["docker", "create", "--name", "noctalia-portage", env["GENTOO_PORTAGE_IMAGE"], "/bin/true"],
            check=True,
        )
        created = True
        subprocess.run(
            ["docker", "run", "--rm", "--volumes-from", "noctalia-portage",
             "--mount", f"type=bind,src={workspace},dst=/overlay",
             "--mount", f"type=bind,src={temp / 'noctalia-distfiles'},dst=/distfiles,readonly",
             "--mount", f"type=bind,src={checks},dst=/gentoo-checks",
             "--workdir", "/overlay", "--env", f"OVERLAY_GID={os.getgid()}",
             "--env", f"OVERLAY_UID={os.getuid()}", "--env", f"RELEASE_TAG={env['RELEASE_TAG']}",
             env["GENTOO_STAGE3_IMAGE"], "/bin/bash", "/overlay/scripts/gentoo_container_validate.sh"],
            check=True,
        )
    finally:
        try:
            with Path(env["GITHUB_STEP_SUMMARY"]).open("a", encoding="utf-8") as summary:
                summary.write(checks.read_text(encoding="utf-8"))
        finally:
            if created:
                subprocess.run(["docker", "rm", "-f", "noctalia-portage"],
                               stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=False)
            checks.unlink(missing_ok=True)


def main() -> int:
    try:
        validate(os.environ)
        return 0
    except (OSError, ValueError, KeyError, subprocess.CalledProcessError) as error:
        print(f"Gentoo validation error: {error}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
