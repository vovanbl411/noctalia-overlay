import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).parents[1] / "scripts"))
import gentoo_validate as gentoo


class GentooValidateTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        (self.root / "noctalia-overlay").mkdir()
        self.summary = self.root / "summary"
        self.env = {"RUNNER_TEMP": str(self.root), "GITHUB_STEP_SUMMARY": str(self.summary),
                    "GENTOO_PORTAGE_IMAGE": "portage", "GENTOO_STAGE3_IMAGE": "stage3",
                    "RELEASE_TAG": "v1.2.3"}

    def test_success_runs_checks_and_removes_container(self) -> None:
        with patch.object(gentoo.subprocess, "run") as run:
            gentoo.validate(self.env)
        self.assertEqual([call.args[0][1] for call in run.call_args_list], ["create", "run", "rm"])
        self.assertTrue(run.call_args_list[1].kwargs["check"])
        self.assertEqual(list(self.root.glob("noctalia-gentoo-checks.*")), [])

    def test_failed_check_is_not_success_and_cleans_up(self) -> None:
        def execute(command, **kwargs):
            if command[1] == "run":
                checks = next(self.root.glob("noctalia-gentoo-checks.*"))
                checks.write_text("- pkgcheck scan: failed\n")
                raise subprocess.CalledProcessError(1, command)
        with patch.object(gentoo.subprocess, "run", side_effect=execute) as run:
            with self.assertRaises(subprocess.CalledProcessError):
                gentoo.validate(self.env)
        self.assertEqual(run.call_args_list[-1].args[0][1], "rm")
        self.assertIn("pkgcheck scan: failed", self.summary.read_text())
        self.assertEqual(list(self.root.glob("noctalia-gentoo-checks.*")), [])

    def test_cli_returns_failure_when_a_required_check_fails(self) -> None:
        with patch.object(gentoo, "validate", side_effect=subprocess.CalledProcessError(1, "docker")):
            self.assertEqual(gentoo.main(), 1)

    def test_git_workspace_is_rejected_before_container_creation(self) -> None:
        (self.root / "noctalia-overlay" / ".git").mkdir()
        with patch.object(gentoo.subprocess, "run") as run:
            with self.assertRaises(ValueError):
                gentoo.validate(self.env)
        run.assert_not_called()

    def test_create_failure_is_not_reported_as_success(self) -> None:
        with patch.object(gentoo.subprocess, "run", side_effect=subprocess.CalledProcessError(1, "docker")):
            with self.assertRaises(subprocess.CalledProcessError):
                gentoo.validate(self.env)
        self.assertNotIn("passed", self.summary.read_text())
        self.assertEqual(list(self.root.glob("noctalia-gentoo-checks.*")), [])


if __name__ == "__main__":
    unittest.main()
