from __future__ import annotations

import importlib.util
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch


SCRIPT_PATH = Path(__file__).parents[1] / "scripts" / "prepare_release.py"
SPEC = importlib.util.spec_from_file_location("prepare_release", SCRIPT_PATH)
assert SPEC is not None and SPEC.loader is not None
PREPARE = importlib.util.module_from_spec(SPEC)
sys.modules[SPEC.name] = PREPARE
SPEC.loader.exec_module(PREPARE)


def create_overlay(root: Path) -> None:
    package_dir = root / "gui-apps" / "noctalia"
    package_dir.mkdir(parents=True)
    for version in ("5.0.1", "5.1.0"):
        (package_dir / f"noctalia-{version}.ebuild").write_text(
            f"# {version}\n", encoding="utf-8"
        )
    readme = "\n".join(
        (
            "<!-- noctalia-versions:start -->",
            "| `gui-apps/noctalia-5.1.0` | Current |",
            "| `gui-apps/noctalia-5.0.1` | Fallback |",
            "<!-- noctalia-versions:end -->",
        )
    )
    for readme_name in ("README.md", "README.en.md"):
        (root / readme_name).write_text(readme, encoding="utf-8")


class PrepareNoctaliaReleaseTests(unittest.TestCase):
    def setUp(self) -> None:
        self.directory = tempfile.TemporaryDirectory()
        self.root = Path(self.directory.name)
        create_overlay(self.root)

    def tearDown(self) -> None:
        self.directory.cleanup()

    def stable_filenames(self) -> list[str]:
        return sorted(path.name for path in (self.root / "gui-apps" / "noctalia").glob("*.ebuild"))

    def run_rotation_cli(self, *, dry_run: bool) -> tuple[dict[str, str], str]:
        output = self.root / "github-output"
        summary = self.root / "summary"
        arguments = [
            str(SCRIPT_PATH),
            "--repository-root", str(self.root),
            "--watch-result", str(self.root / "watch.json"),
            "--upstream-evidence", str(self.root / "upstream.json"),
            "--github-output", str(output),
            "--summary", str(summary),
        ]
        if dry_run:
            arguments.append("--dry-run")
        with patch.object(sys, "argv", arguments), patch.object(PREPARE, "inspect_upstream", return_value={"release": {"tag": "v5.2.0"}}):
            self.assertEqual(PREPARE.main(), 0)
        return dict(line.split("=", 1) for line in output.read_text().splitlines()), summary.read_text()

    def test_rotation_removes_oldest_and_retains_previous_current(self) -> None:
        outputs, summary = self.run_rotation_cli(dry_run=False)

        self.assertEqual(outputs, {
            "outcome": "prepared",
            "removed_version": "5.0.1",
            "fallback_version": "5.1.0",
            "candidate_version": "5.2.0",
        })
        self.assertIn("`prepared` — Completed rotation", summary)
        self.assertEqual(
            self.stable_filenames(), ["noctalia-5.1.0.ebuild", "noctalia-5.2.0.ebuild"]
        )
        self.assertEqual(
            (self.root / "gui-apps" / "noctalia" / "noctalia-5.2.0.ebuild").read_text(
                encoding="utf-8"
            ),
            "# 5.1.0\n",
        )
        self.assertIn("noctalia-5.2.0", (self.root / "README.md").read_text(encoding="utf-8"))
        self.assertIn("noctalia-5.1.0", (self.root / "README.md").read_text(encoding="utf-8"))
        english_readme = (self.root / "README.en.md").read_text(encoding="utf-8")
        self.assertIn("| Package | Purpose |", english_readme)
        self.assertIn("noctalia-5.2.0", english_readme)

    def test_dry_run_does_not_change_files(self) -> None:
        before = {
            path.relative_to(self.root): path.read_bytes()
            for path in self.root.rglob("*")
            if path.is_file()
        }

        outputs, summary = self.run_rotation_cli(dry_run=True)

        after = {
            path.relative_to(self.root): path.read_bytes()
            for path in self.root.rglob("*")
            if path.is_file() and path.name not in {"github-output", "summary", "upstream.json"}
        }
        self.assertEqual(outputs, {
            "outcome": "dry-run",
            "removed_version": "5.0.1",
            "fallback_version": "5.1.0",
            "candidate_version": "5.2.0",
        })
        self.assertIn("`dry-run` — Planned rotation (package files unchanged)", summary)
        self.assertEqual(after, before)

    def test_inspect_upstream_checks_exact_ids_and_packaging(self) -> None:
        sha, previous, tree1, tree2 = (letter * 40 for letter in "abcd")
        tag = "v5.2.0"
        watch = self.root / "watch.json"
        watch.write_text(json.dumps({"outcome": "release-available", "packaged_version": "5.1.0",
            "release": {"tag": tag, "version": [5, 2, 0],
                        "url": f"https://github.com/noctalia-dev/noctalia/releases/tag/{tag}",
                        "tag_object_sha": None, "target_commit_sha": sha}}))
        responses = [
            {"ref": "refs/tags/v5.2.0", "object": {"type": "commit", "sha": sha}},
            {"type": "file", "encoding": "base64", "content": "NS4yLjAK"},
            {"ref": "refs/tags/v5.1.0", "object": {"type": "commit", "sha": previous}},
            {"type": "file", "encoding": "base64", "content": "NS4xLjAK"},
            {"sha": previous, "tree": {"sha": tree1}},
            {"sha": tree1, "truncated": False, "tree": [{"path": "meson.build", "type": "blob", "sha": sha}]},
            {"sha": sha, "tree": {"sha": tree2}},
            {"sha": tree2, "truncated": False, "tree": [{"path": "meson.build", "type": "blob", "sha": previous}]},
        ]
        with patch.object(PREPARE, "gh_api", side_effect=responses) as api:
            evidence = PREPARE.inspect_upstream(self.root, watch)
        self.assertEqual(evidence["provenance"]["target_commit_sha"], sha)
        self.assertEqual(evidence["packaging_changes"]["meson.build"], "modified")
        self.assertIn(f"ref={sha}", api.call_args_list[1].args)

    def test_rejects_moved_tag(self) -> None:
        with patch.object(PREPARE, "gh_api", return_value={"ref": "refs/tags/v5.2.0",
             "object": {"type": "commit", "sha": "b" * 40}}):
            with self.assertRaisesRegex(PREPARE.OverlayPolicyError, "identity"):
                PREPARE.upstream_tag("v5.2.0", "a" * 40, None, compare_object=True)

    def test_verified_annotated_tag_requires_matching_signed_payload(self) -> None:
        sha, tag_sha = "a" * 40, "b" * 40
        ref = {"ref": "refs/tags/v5.2.0", "object": {"type": "tag", "sha": tag_sha}}
        annotated = {"sha": tag_sha, "tag": "v5.2.0", "object": {"type": "commit", "sha": sha},
                     "verification": {"verified": True, "reason": "valid", "verified_at": None,
                                      "signature": "-----BEGIN PGP SIGNATURE-----\n\nAQID\n-----END PGP SIGNATURE-----\n",
                                      "payload": f"object {sha}\ntype commit\ntag v5.2.0\n\nrelease"}}
        with patch.object(PREPARE, "gh_api", side_effect=[ref, annotated]):
            result = PREPARE.upstream_tag("v5.2.0", sha, tag_sha, compare_object=True)
        self.assertTrue(result["verification"]["verified"])
        annotated["verification"]["payload"] = "object wrong\ntype commit\ntag v5.2.0\n\nrelease"
        with patch.object(PREPARE, "gh_api", side_effect=[ref, annotated]):
            with self.assertRaisesRegex(PREPARE.OverlayPolicyError, "signature metadata"):
                PREPARE.upstream_tag("v5.2.0", sha, tag_sha, compare_object=True)

    def test_rejects_wrong_upstream_version(self) -> None:
        with patch.object(PREPARE, "gh_api", return_value={"type": "file", "encoding": "base64", "content": "NS4xLjAK"}):
            with self.assertRaisesRegex(PREPARE.OverlayPolicyError, "does not match"):
                PREPARE.upstream_version("a" * 40, (5, 2, 0))

    def test_second_run_is_up_to_date_after_rotation(self) -> None:
        PREPARE.prepare_release(self.root, (5, 2, 0), dry_run=False)

        result = PREPARE.prepare_release(self.root, (5, 2, 0), dry_run=False)

        self.assertEqual(result.outcome, "up-to-date")
        self.assertEqual(
            self.stable_filenames(), ["noctalia-5.1.0.ebuild", "noctalia-5.2.0.ebuild"]
        )
