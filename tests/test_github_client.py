from __future__ import annotations

import sys
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).parents[1] / "scripts"))
import github_client as CLIENT


class GitHubPullRequestLookupTests(unittest.TestCase):
    def setUp(self) -> None:
        self.client = CLIENT.GitHubClient("test-token", "owner/repository")
        self.title = "[release-bump] Noctalia v5.2.0"
        self.branch = "automation/noctalia-v5.2.0"

    def test_empty_title_search_only_queries_search_endpoint(self) -> None:
        search = {"total_count": 0, "incomplete_results": False, "items": []}
        with patch.object(self.client, "_request_payload", return_value=search) as request:
            self.assertFalse(self.client.has_open_pull_request_matching_title(self.title))
        request.assert_called_once()
        self.assertTrue(request.call_args.args[0].startswith(CLIENT.SEARCH_API_URL + "?"))

    def test_incomplete_or_malformed_search_is_not_a_definitive_result(self) -> None:
        valid = {"total_count": 0, "incomplete_results": False, "items": []}
        for payload in (
            {},
            {**valid, "incomplete_results": True},
            {**valid, "incomplete_results": "false"},
            {**valid, "total_count": False},
            {**valid, "total_count": -1},
            {**valid, "total_count": 1},
            {**valid, "items": [{}]},
        ):
            with self.subTest(payload=payload):
                with patch.object(self.client, "_request_payload", return_value=payload) as request:
                    with self.assertRaisesRegex(CLIENT.WatcherError, "incomplete or malformed"):
                        self.client.has_open_pull_request_matching_title(self.title)
                request.assert_called_once()

    def test_malformed_exact_head_read_is_inconclusive(self) -> None:
        for result in ([{}], [None], [None] * 100):
            with self.subTest(result=result[:1], count=len(result)):
                with patch.object(self.client, "_request_payload", return_value=result):
                    with self.assertRaisesRegex(CLIENT.WatcherError, "exact-head.*inconclusive"):
                        self.client.pull_requests_for_head(self.branch)
